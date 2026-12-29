"""Step 3: strike-off shown by the pen line itself, also when nobody could read the "NA". No LLM.

  rows      a row without any entry, and the pen line runs through two or more of its boxes: its empty boxes are struck off
  chains    line - NA - line - sign with gaps, also from one column on into the next: the rows from the start of the line to the sign
Only empty boxes are marked. A row with a handwritten entry is never touched, nor are the rows above and below the line."""
import math
import re

import cv2
import numpy as np

from step3_store import blanks, merge, pen_ink

WEAK = re.compile(r"(?i)\W*[vx1l]?\W*")                      # "v" for a badly read NA
LONG = 60                                                    # 0-1000: the longest piece of a strike-off


def _word(k):
    return bool(re.search("[A-Za-z]{3}", k["print"]))


def _na(k):
    return k["na"] or k["n"] is not None and bool(re.match(r"(?i)\W*n\s*[./]?\s*a\b", str(k["first"] or "")))


def _signed(k):
    v = k["value"] or ""
    return merge.is_sign(k) or bool(merge.DATE_ONLY.fullmatch(v) or re.match(r"s\b", v) and merge.DATE.search(v))


def _printed(k):
    """The value is only the print of the form."""
    v = merge.norm(k["value"])
    return bool(v) and v in merge.norm(k["print"] + k["ocr"])


def _empty(k):
    return k["value"] in ("", "-", "X") and not _word(k) and not k["grey"] and not (k["n"] is None and k["ink"] and re.search("[A-Za-z0-9]{2}", k["print"]))


def _rows(cells):
    seen, out = set(), []
    for c in cells:
        if id(c) not in seen:
            line = sorted([c] + merge.row(cells, c), key=lambda k: k["box"][0])
            seen.add(id(c))
            out.append(line)
    return out


def _entry(line, few=False):
    """Something is written in this row that is no NA, line, sign or date. few = a single "v" may be the badly read NA."""
    got = [k for k in line if k["n"] is not None and k["value"] not in ("", "-", "X") and not _na(k) and not _signed(k) and not _printed(k)]
    if few and len(got) == 1 and WEAK.fullmatch(got[0]["value"]):
        return False
    return bool(got)


def _line_in(k, im):
    """The pen line runs through this box (no print, no logo)."""
    if k["n"] is not None and k["value"] == "-" and _word(k):            # through a printed label
        return blanks._flat(None, k, im)
    if _word(k) or k["dots"] and k["ink"]:
        return False
    if _na(k) or k["value"] == "X":
        return True
    return k["ink"] and k["value"] in ("", "-") and (not blanks.no_pen(im, k["box"]) or _start(im, k["box"]))


def _start(im, b):
    """The line starts or ends close to the border of this box: a flat stroke of a coloured pen. (Letters that hang down from the row above are not flat.)"""
    t = blanks._inside(im, b)
    if t.shape[0] < 6 or t.shape[1] < 25:
        return False
    blue = t[:, :, 2]
    pen = ((np.median(blue) - blue > 22) & (blue - t[:, :, 0] > 28)).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(pen, connectivity=8)
    return any(cw >= 0.15 * t.shape[1] and cw >= 3 * ch for x, y, cw, ch, a in st[1:])


def rows(cells, im):
    for line in _rows(cells):
        free = [k for k in line if _empty(k) and not k["struck"]]
        if not free or len(line) < 3:
            continue
        pen = [k for k in line if _line_in(k, im)]
        if len(pen) < 2 and not (pen and any(_signed(k) and k["n"] is not None for k in line)):
            continue
        if _entry(line, few=len(pen) >= 3):
            # printed numbers that OCR could not read look like entries: then the line itself has to be seen in the box
            through = [k for k in free if len(pen) >= 3 and k["n"] is None and blanks._flat(None, k, im)]
        else:
            through = free
            if len(pen) < 2 and not any(blanks._flat(None, k, im) for k in free):
                continue
        for k in through:
            k["struck"] = True


def _groups(lines):
    """Pieces of one strike-off (line - NA and sign - line) from top to bottom -> [[pieces]]."""
    out = []
    for q in sorted(lines, key=lambda q: q[1]):
        last = next((c for c in out if -60 <= q[0] - c[-1][2] <= 110 and -60 <= q[1] - c[-1][3] <= 140 and q[3] > c[-1][3]), None)
        if last:
            last.append(q)
        else:
            out.append([q])
    return [c for c in out if any(math.hypot(q[2] - q[0], q[3] - q[1]) >= LONG for q in c)]


def _in_rows(k, y0, y1):
    """The box lies between the start and the end of the line."""
    edge = 0.3 * (k["box"][3] - k["box"][1])
    return k["box"][3] - edge >= y0 and k["box"][1] + edge <= y1


def _flat_group(chain):
    return abs(chain[-1][3] - chain[0][1]) < 0.35 * abs(chain[-1][2] - chain[0][0])


def _one_line(chain):
    """Three or more pieces that lie on one long slanted line: a strike-off with its NA and sign in the gaps, also when nobody could read the "NA"."""
    (x0, y0), (x1, y1) = chain[0][:2], chain[-1][2:]
    if len(chain) < 3 or abs(x1 - x0) < 300 or not _flat_group(chain):
        return False
    return all(abs(y0 + (x - x0) * (y1 - y0) / (x1 - x0) - y) <= 10 for q in chain for x, y in (q[:2], q[2:]))


def _in_margin(cells, q):
    """The stroke lies completely left or right of the boxes at its height: a sign in the margin, no part of an NA line in the table."""
    beside = [k["box"] for k in cells if k["box"][1] <= max(q[1], q[3]) and k["box"][3] >= min(q[1], q[3])]
    return bool(beside) and (min(q[0], q[2]) >= max(b[2] for b in beside) or max(q[0], q[2]) <= min(b[0] for b in beside))


def chains(cells, lines):
    """lines = [(x0, y0, x1, y1, pen)]; pieces of two pens are never one line."""
    lines = [q for q in lines if not _in_margin(cells, q)]
    for chain in [c for pen in ("blue", "black") for c in _groups([q[:4] for q in lines if q[4] == pen])]:
        x, y0, y1, flat = chain[-1][2], chain[0][1], max(q[3] for q in chain), _flat_group(chain)
        x0, x1 = min(min(q[0], q[2]) for q in chain), max(max(q[0], q[2]) for q in chain)
        note = [k for k in cells if _na(k) and _in_rows(k, y0 - 10, y1 + 40) and k["box"][2] > x0 - 15 and k["box"][0] < x1 + 60]         # its "NA"
        sure = bool(note) or _one_line(chain)
        if not sure and (flat or y1 - y0 < 150):
            continue
        for k in sorted(cells, key=lambda k: k["box"][1]):              # the sign that ends the line: the only writing in its row, right below the end
            b = k["box"]
            if k["n"] is not None and k["value"] not in ("", "-", "X") and b[1] <= y1 + 40 and b[3] > y1 and b[0] - 50 <= x <= b[2] + 50 and \
                    not _entry([q for q in merge.row(cells, k)]):
                y1 = b[3]
                break
        if note:                                                        # the line can stop at its NA
            y1, x1 = max([y1] + [k["box"][3] for k in note if k["box"][1] <= y1 + 5]), max([x1] + [k["box"][2] for k in note if k["box"][0] <= x1 + 30])
        for line in _rows(cells):
            here = [k for k in line if _in_rows(k, y0, y1)]
            if not here:
                continue
            ends = [k for k in line if k["box"][3] >= y1 - 1 and k["n"] is not None and k["box"][0] - 50 <= x <= k["box"][2] + 50]     # the sign itself
            tall = lambda k: k["box"][3] - k["box"][1] > 3 * min(q["box"][3] - q["box"][1] for q in here)          # a box over many rows says nothing about this one
            used = _entry([k for k in line if not any(k is e for e in ends) and not tall(k)])
            if used and not sure:
                continue
            hit = [k for k in here if _empty(k) and min(k["box"][2], x1 + 15) - max(k["box"][0], x0 - 15) > (0.5 * (k["box"][2] - k["box"][0]) if used else 5)]
            if used:                                                    # only some columns are struck off: nothing may be filled in between
                hit = [k for k in hit if not any(q["n"] is not None and q["value"] not in ("", "-", "X") and not _na(q) and not _signed(q) and
                                                 min(q["box"][2], k["box"][2]) - max(q["box"][0], k["box"][0]) > 5 and _in_rows(q, y0, y1) for q in cells)]
            if flat and hit:                                            # a flat line starts and ends a little inside: the empty boxes beside go with it
                order = sorted(line, key=lambda k: k["box"][0])
                for way in (order, order[::-1]):
                    go = False
                    for k in way:
                        go = _empty(k) and (go or any(k is q for q in hit))
                        if go and _in_rows(k, y0, y1) and not any(k is q for q in hit):
                            hit.append(k)
            for k in hit:
                k["struck"] = True


def mark(pdf, r, cells):
    """Sets "struck" in the cells. -> the page picture for the later checks (None when it was not needed)."""
    if not any(_empty(k) and not k["struck"] for k in cells) or not any(k["n"] is not None for k in cells):
        return None
    page = blanks.shades(pdf, r)
    rows(cells, page[0])
    chains(cells, pen_ink.lines(pdf, r))
    return page
