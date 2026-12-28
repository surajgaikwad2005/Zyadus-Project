"""Step 3, last check for P2 / P8: is this empty box really a place somebody had to fill in? No LLM.

A box is NO blank when it is
  no field    a serial number or row label, a heading row, the rest of a printed or filled cell, a shaded box, a printed dash
  covered     the pen line (NA) runs over its row
A pen line covers only the rows it runs through: empty fields above it stay blanks."""
import re

import cv2
import numpy as np

from step3_store import merge, pen_ink

SERIAL = re.compile(r"(?i)^\W*(s|sr|serial)\W*n(o|umber|os)?\W*$")
DPI = 150
DARK = 40                                                    # so much darker than the paper = printed grey. Less is scan tint or the logo: tested, real fields go up to 22


def shades(pdf, r):
    """The upright page as (pixels, brightness of its paper), for the boxes that look empty."""
    from step1_page.render import page_image
    im = np.ascontiguousarray(np.rot90(page_image(str(pdf), r["page"], DPI), r["turn"]))
    h, w = im.shape[:2]
    return im, float(np.percentile(im[h // 10:h * 9 // 10, w // 10:w * 9 // 10].min(axis=2), 80))


def _inside(im, b):
    h, w = im.shape[:2]
    return im[int(b[1] * h / 1000) + 3:int(b[3] * h / 1000) - 3, int(b[0] * w / 1000) + 3:int(b[2] * w / 1000) - 3].astype(int)


def no_pen(im, b):
    """Is there surely nothing written in this box? Compared in the blue channel: the blue logo is as light there as the paper, pen and print are not.
    Faint strokes count as written. Marks along the edge only are table lines or print of the row above."""
    blue = _inside(im, b)[:, :, 2]
    h, w = blue.shape
    if h < 10 or w < 25:
        return False                                         # too small to tell
    dark = (np.median(blue) - blue > 22).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    return not any(a >= 6 and y + ch > 0.3 * h and y < 0.7 * h and x + cw > 4 and x < w - 4 for x, y, cw, ch, a in st[1:])


def _border(im, x, y0, y1):
    """How much of this side of a box is a printed line: 0-1. Pen strokes, letters and coloured stamps are none."""
    h, w = im.shape[:2]
    a, b, m = int(y0 * h / 1000) + 3, int(y1 * h / 1000) - 3, int(x * w / 1000)
    t = im[a:b, max(0, m - 7):m + 8].astype(int)
    if t.shape[0] < 5 or t.shape[1] < 3:
        return 1.0
    low, wide = t.min(axis=2), t.max(axis=2) - t.min(axis=2)
    dark = (low < np.median(low.max(axis=1)) - 45) & (wide < 55)
    side = [dark[:, max(0, i - 1):i + 2].any(axis=1).mean() for i in range(dark.shape[1])]      # one straight line, a little tilted at most
    return float(max(side))


def _piece(pg, c, im):
    """A side of the box is no printed line, and the box beside it is filled or printed: both are one box. The same when both stand under
    one heading, and no box of another row ends there."""
    b, table = c["box"], [k for k in pg["cells"] if k["table"] == c["table"]]
    over = [k for k in table if k["n"] is None and k["print"] and k["print"] in (c["above"], c["head"]) and k["box"][3] <= b[1] + 6 and k["box"][0] - 8 <= b[0] and b[2] <= k["box"][2] + 8]
    head = max(over, key=lambda k: k["box"][3])["box"] if over else None
    line = merge.row(pg["cells"], c)
    for k in line:
        filled = _pen(k) or k["ink"] or re.search(r"[A-Za-z0-9]", k["print"])
        x = b[0] if abs(b[0] - k["box"][2]) <= 8 else b[2] if abs(k["box"][0] - b[2]) <= 8 else None
        if head and filled and x is not None and head[0] - 8 <= min(b[0], k["box"][0]) and max(b[2], k["box"][2]) <= head[2] + 8 and \
                not any(abs(e - x) <= 8 for q in table if q is not c and not any(q is m for m in line) for e in (q["box"][0], q["box"][2])):
            return True
    h, w = im.shape[:2]
    left = max((k["box"][2] for k in line if k["box"][2] <= b[0] + 8), default=None)
    if left is not None and 8 < b[0] - left <= 40 and _border(im, b[0], b[1], b[3]) < 0.95:              # print between the last box and this one, as in "Kg"
        t = im[int(b[1] * h / 1000) + 4:int(b[3] * h / 1000) - 4, int(left * w / 1000) + 5:int(b[0] * w / 1000) - 1].min(axis=2)
        if t.size and (t < 120).mean() > 0.03:
            return True
    for k in line:
        for x, gap in ((b[0], b[0] - k["box"][2]), (b[2], k["box"][0] - b[2])):
            if abs(gap) <= 8 and (_pen(k) or k["ink"] or re.search(r"[A-Za-z0-9]", k["print"])) and _border(im, x, b[1], b[3]) < 0.5:
                return True
    return False


def _blue(im, b, y):
    """Pen colour along a flat edge of a box: how much bluer than black its darkest pixels are (None = no line there)."""
    h, w = im.shape[:2]
    m = int(y * h / 1000)
    t = im[max(0, m - 5):m + 6, int(b[0] * w / 1000) + 5:int(b[2] * w / 1000) - 5].astype(int)
    if t.shape[0] < 5 or t.shape[1] < 8:
        return None
    at = t.sum(axis=2).argmin(axis=0)
    px = t[at, np.arange(t.shape[1])]
    dark = px.min(axis=1) < 170
    return float(np.median(px[dark, 2] - px[dark, 0])) if dark.mean() >= 0.7 else None


def _flat(pg, c, im):
    """A thin pen line from left to right in this row, longer than a word or a signature. A pen line can also have been taken for the upper
    or lower border of the box: then this border is blue and the other one is printed."""
    b = c["box"]
    top, low = _blue(im, b, b[1]), _blue(im, b, b[3])
    if top is not None and low is not None and (top >= 30 > low + 18 or low >= 30 > top + 18):
        return True
    h, w = im.shape[:2]
    y0, y1 = int(b[1] * h / 1000) + 4, int(b[3] * h / 1000) - 4
    t = im[max(0, y0):y1].astype(int)
    if t.shape[0] < 6:
        return False
    pen = ((t[:, :, 2] - t[:, :, 0] > 28) & (t.min(axis=2) < 185)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(pen, np.ones((3, 7), np.uint8)), connectivity=8)
    if any(st[i][2] >= 0.07 * w and np.median((lab[:, st[i][0]:st[i][0] + st[i][2]] == i).sum(axis=0)) <= 8 for i in range(1, n)):
        return True
    return _black(im, b, y0, y1)


def _black(im, b, y0, y1):
    """The same with a black pen, inside this box: from one side to the other. A printed line to write on ("______") is as straight as a ruler,
    a line drawn by hand is not."""
    w = im.shape[1]
    t = im[max(0, y0):y1, int(b[0] * w / 1000) + 5:int(b[2] * w / 1000) - 5].astype(int)
    if t.shape[0] < 12 or t.shape[1] < 40:
        return False
    pen = ((t.max(axis=2) - t.min(axis=2) < 40) & (t.min(axis=2) < 120)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(pen, connectivity=8)
    for i in range(1, n):
        x, wide = st[i][0], st[i][2]
        if wide < 0.8 * t.shape[1]:
            continue
        own = lab[:, x:x + wide] == i
        thick, at = own.sum(axis=0), np.arange(wide)
        middle = (own * np.arange(t.shape[0])[:, None]).sum(axis=0) / np.maximum(thick, 1)
        slope, start = np.polyfit(at, middle, 1)
        if np.median(thick) <= 6 and (np.abs(middle - slope * at - start).max() >= 2.5 or abs(slope) * wide >= 6):
            return True
    return False


def _slanted(pg, c, page):
    """A long slanted pen line, followed to its real ends, runs through this row."""
    if "lines_seen" not in pg:
        pg["lines_seen"] = [q[:4] for q in pen_ink.lines(pg["pdf"], pg["r"])
                            if ((q[2] - q[0]) ** 2 + (q[3] - q[1]) ** 2) ** 0.5 >= 150 and abs(q[3] - q[1]) >= 40]
        chains = []
        for q in sorted(pg["lines_seen"], key=lambda q: q[1]):             # line - NA and sign - line: one line
            last = next((k for k in chains if abs(k[2] - q[0]) <= 120 and -20 <= q[1] - k[3] <= 110), None)
            if last:
                last[2:] = [q[2], max(q[3], last[3])]
            else:
                chains.append(list(q))
        pg["lines_seen"] = chains
    a, b = c["box"][1], c["box"][3]
    return any(min(b, q[3]) - max(a, q[1]) >= 0.4 * (b - a) for q in pg["lines_seen"])


def _pen(k):
    return k["n"] is not None and k["value"] not in ("", "-")


def _mark(k):
    """Pen in this cell, also when Qwen gave it no value."""
    return _pen(k) or k["ink"] or k["na"]


def _stands(t):
    """A dash, a tick or faint writing in the middle of the box (table lines and print beside the box touch its edge)."""
    top = t.min(axis=2)
    dark = (np.median(top) - top > 18).astype(np.uint8)
    h, w = dark.shape
    n, _, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    return any(a >= 9 and x > 0 and y > 0 and x + cw < w and y + ch < h and 0.12 * w < x + cw / 2 < 0.88 * w for x, y, cw, ch, a in st[1:])


def _words(k):
    return bool(re.search(r"[A-Za-z]{2}", k["print"]))


def _half(pg, c):
    """One box that was cut in two (by a pen stroke): in the other rows both halves are one box, and the other half is filled."""
    b, table = c["box"], [k for k in pg["cells"] if k["table"] == c["table"] and k is not c]
    for k in merge.row(pg["cells"], c):
        if not (_pen(k) or _words(k)) or min(abs(k["box"][0] - b[2]), abs(b[0] - k["box"][2])) > 8:
            continue
        x0, x1, cut = min(b[0], k["box"][0]), max(b[2], k["box"][2]), b[2] if k["box"][0] >= b[2] - 8 else b[0]
        whole = sum(abs(q["box"][0] - x0) <= 8 and abs(q["box"][2] - x1) <= 8 for q in table)
        halves = sum(q is not k and min(abs(q["box"][0] - cut), abs(q["box"][2] - cut)) <= 8 for q in table)
        if whole >= 3 and halves <= 0.2 * whole:
            return True
    return False


def _names(pg, c):
    """The other boxes of this column carry printed names (a "Total" row under a list, a printed table that goes on from the page before)."""
    b = c["box"]
    wide = b[2] - b[0]
    column = [k for k in pg["cells"] if k is not c and k["table"] == c["table"] and abs((k["box"][0] + k["box"][2] - b[0] - b[2]) / 2) <= 12 and abs(k["box"][2] - k["box"][0] - wide) <= 0.12 * wide]
    if any(_pen(k) or k["na"] or k["struck"] or k["ink"] and not k["print"] for k in column):
        return False
    printed = [k for k in column if re.search(r"\w", k["print"])]
    return len(printed) >= 4 and len(printed) >= 0.8 * len(column) and sum(bool(re.search("[A-Za-z]{3}", k["print"])) for k in printed) >= 2


def _beside_headings(pg, c, column):
    """The empty rest of a row of small headings ("RHS | Time |      "): under each heading stands a box to fill in."""
    if column or c["left"].rstrip(" .").endswith(":") or merge.BY.search(c["left"]):
        return False
    line = [k for k in merge.row(pg["cells"], c) if k["box"][2] <= c["box"][0] + 8 and k["print"]]
    heads = [k for k in line if k["n"] is None and re.search("[A-Za-z]{3}", k["print"]) and len(k["print"].split()) <= 3 and not k["print"].rstrip().endswith(":")]
    under = lambda k: any(q["table"] == k["table"] and not _words(q) and abs(q["box"][0] - k["box"][0]) <= 8 and abs(q["box"][2] - k["box"][2]) <= 8 and -6 <= q["box"][1] - k["box"][3] <= 8 for q in pg["cells"])
    return len(heads) >= 2 and len(heads) == len(line) and all(map(under, heads))


def _entry_below(pg, c):
    """The entry of this field stands right below in the same small frame: the box below is filled and has no printed label of its own."""
    b, high = c["box"], c["box"][3] - c["box"][1]
    left = lambda k: next((q for q in merge.row(pg["cells"], k) if abs(q["box"][2] - k["box"][0]) <= 8), None)
    label = left(c)
    if high > 30 or not label or not _words(label) or _pen(label):
        return False
    for k in pg["cells"]:
        if k["table"] == c["table"] and abs(k["box"][0] - b[0]) <= 8 and abs(k["box"][2] - b[2]) <= 8 and -6 <= k["box"][1] - b[3] <= 8 and _pen(k) and k["box"][3] - k["box"][1] <= 1.6 * high:
            beside = left(k)
            return bool(beside) and _pen(beside) and abs(beside["box"][0] - label["box"][0]) <= 8
    return False


REFER = re.compile(r"(?i)\W*ref+er\b")


def _referred(pg, c):
    """ "Refer attached printout" / "Refer page no. ..." is written instead of the values: it stands for the empty boxes of its row, and for the
    block of boxes that belongs to one printed label. A printed heading in between (Min / Max) ends the block."""
    b, wide = c["box"], c["box"][2] - c["box"][0]
    middle = lambda k: (k["box"][1] + k["box"][3]) / 2
    notes = [k for k in pg["cells"] if k["table"] == c["table"] and k["n"] is not None and any(REFER.match(str(v or "")) for v in (k["value"], k["first"]))]
    for note in notes:
        q = note["box"]
        if q[1] <= middle(c) <= q[3]:
            between = [k for k in merge.row(pg["cells"], c) if min(b[2], q[2]) - 4 <= k["box"][0] and k["box"][2] <= max(b[0], q[0]) + 4]
            if q[2] <= b[0] + 8 and len(note["value"].split()) >= 3 and all(k["value"] in ("", "-", "X") for k in between):
                return True
        if abs((q[0] + q[2] - b[0] - b[2]) / 2) > 1.3 * max(wide, q[2] - q[0]):
            continue
        y0, y1 = min(b[1], q[1]), max(b[3], q[3])
        label = any(_words(k) and k["n"] is None and k["box"][2] <= min(b[0], q[0]) + 8 and k["box"][1] <= y0 + 8 and k["box"][3] >= y1 - 8 and k["box"][3] - k["box"][1] >= 2.5 * (b[3] - b[1]) for k in pg["cells"] if k["table"] == c["table"])
        ended = any(k["n"] is None and re.search("[A-Za-z]{3}", k["print"]) and k["box"][0] < b[2] - 5 and k["box"][2] > b[0] + 5 and min(middle(c), middle(note)) < middle(k) < max(middle(c), middle(note)) for k in pg["cells"] if k is not c and k is not note)
        if label and not ended:
            return True
    return False


def why_not(pg, c, column, page):
    """"" = a real blank, else the reason why it is none. page = shades(...)."""
    cells, b = pg["cells"], c["box"]
    line = sorted(merge.row(cells, c), key=lambda k: k["box"][0])
    table = [k for k in cells if k["table"] == c["table"]]
    before = [k for k in line if k["box"][2] <= b[0] + 8]
    same_column = lambda k: abs(k["box"][0] - b[0]) <= 8 and abs(k["box"][2] - b[2]) <= 8
    t = _inside(page[0], b)
    if t.size >= 90:
        red, green, blue = np.median(t.reshape(-1, 3), axis=0)
        if page[1] - min(red, green, blue) >= DARK and abs(green - red) <= 7:      # the logo behind the table is blue: green is far above red there
            return "shaded"
        if column and _stands(t):
            return "something stands in it"
    if b[2] - b[0] < 20 or b[3] - b[1] < 9:
        return "piece of a box"
    if _half(pg, c) or _entry_below(pg, c):
        return "piece of a box"
    if _names(pg, c):
        return "printed column"
    if _beside_headings(pg, c, column):
        return "heading row"
    if _referred(pg, c):
        return "refer"
    if any(SERIAL.match(x) for x in (column, c["above"], c["head"])):
        return "serial number"
    if not before and any(_words(k) for k in line) and not any(_pen(k) and same_column(k) for k in table):
        return "row label"
    others = [k for k in table if k is not c and same_column(k) and k["box"][1] > c["box"][3] - 6 or k is not c and same_column(k) and k["box"][3] < b[1] + 6 and k["print"] != column]
    if column and sum(bool(re.search(r"\w", k["print"])) for k in others) >= 2 and not any(_mark(k) or k["struck"] for k in others):
        return "printed column"
    used = [k for k in line if _pen(k) and not k["na"] and not k["struck"]]
    words = [k for k in line if _words(k)]
    if column and not used and words and all(len(k["print"].split()) <= 8 for k in words) and not any(k["print"].rstrip().endswith(":") and k is before[-1] and not c["above"] for k in words if before):
        text = " ".join(k["print"] for k in line)
        if re.match(r"\W*\d{1,2}\.0\b", text) or len(words) == 1 and (words[0]["print"].isupper() or words[0]["print"].rstrip().endswith(":")) and c["above"]:
            return "heading row"
    numbered = any(re.fullmatch(r"\d{1,2}\.0", w) and q[2] < b[0] and b[1] <= (q[1] + q[3]) / 2 <= b[3] for w, q, _ in pg["r"]["words"])
    if not used and numbered and len(words) == 1 and words[0]["print"].rstrip().endswith(":") and not merge.BY.search(words[0]["print"]):
        return "heading row"
    heads = [k for k in table if k["n"] is None and _words(k) and k["box"][3] <= b[1] + 6 and k["box"][0] <= b[0] + 6 and k["box"][2] >= b[2] - 6]
    near = before[-1] if before and abs(before[-1]["box"][2] - b[0]) <= 8 else None
    head = max(heads, key=lambda k: k["box"][3]) if heads else None
    if column and head and near and (_words(near) or _pen(near)) and head["box"][0] <= near["box"][0] + 8 and head["box"][2] - head["box"][0] > 1.3 * (b[2] - b[0]):
        return "rest of a cell"
    if _piece(pg, c, page[0]):
        return "piece of a box"
    if _slanted(pg, c, page) or not merge._used(cells, c, dates=False) and _flat(pg, c, page[0]):
        return "struck off"                                            # a struck box beside it or a line that only touches the row is no proof
    return ""
