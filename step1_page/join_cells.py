"""One list of cells from OpenCV and ADI (no LLM). OpenCV gives the exact borders, ADI the row, column and headings. Where they do not
agree the picture decides: is a line printed there?

    a letter taken for a border ("K|g")          the two parts are joined
    a pen line taken for a border                joined, when the row is not cut there in the other columns
    a big box beside several rows                 stays one box, as OpenCV found it
    a cell only ADI has                          added, not sure"""
import cv2
import numpy as np

from step1_page.find_cells import tables

SAME = 0.6                                                  # overlap of two boxes that are the same cell
LINE = 0.85                                                 # a printed border is dark over this part of its length
EDGE = 25                                                   # narrower empty cells of ADI at the edge of a table are no cells


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _shared(a, b):
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _same(a, b):
    s = _shared(a, b)
    return s / (_area(a) + _area(b) - s) if s else 0.0


def dark_print(rgb):
    """Dark points of the page, without blue pen."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    dark = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    dark[(rgb[..., 2].astype(int) - rgb[..., 0].astype(int)) > 60] = 0
    return dark


def line_share(dark, at, start, end, upright, near=4):
    """How much of a border is really printed (0-1). at = its place (0-1000), start..end = its length; upright = a line from top to bottom."""
    img = dark if upright else dark.T
    h, w = img.shape
    a, b = int(start * h / 1000) + 2, int(end * h / 1000) - 2
    x0, x1 = max(0, int((at - near) * w / 1000)), int((at + near) * w / 1000) + 1
    part = img[a:b, x0:x1]
    if part.shape[0] < 6 or part.shape[1] < 3:
        return 0.0
    part = np.maximum(np.maximum(part[:, :-2], part[:, 1:-1]), part[:, 2:])                  # 3 points wide: a tilted line
    return float(part.mean(axis=0).max())


def _border(dark, words, x, y0, y1, adi=()):
    """Is a border printed at x? It runs from the line above the row to the line below it. In a row no higher than its text a line inside a printed word is a letter;
    at the edge of a word ("|Kg") it is a border only when it goes on in the row above or below or ADI has a border there."""
    h, w = dark.shape
    a, b, c = int(y0 * h / 1000), int(y1 * h / 1000) + 1, int(x * w / 1000)
    reach = max(3, int(0.003 * w))
    part = dark[max(0, a):b, max(0, c - reach - 1):c + reach + 2]
    if part.shape[0] < 6 or part.shape[1] < 3:
        return False
    part = np.maximum(np.maximum(part[:, :-2], part[:, 1:-1]), part[:, 2:])
    end = max(3, part.shape[0] // 5)
    full = (part.mean(axis=0) >= LINE) & (part[:end].mean(axis=0) >= 0.7) & (part[-end:].mean(axis=0) >= 0.7)
    more = max(8, 0.7 * (y1 - y0))
    for k in np.flatnonzero(full):
        at = (max(0, c - reach - 1) + 1 + k) * 1000 / w
        hit = [q for _, q in words if q[0] - 1.5 <= at <= q[2] + 1.5 and min(y1, q[3]) - max(y0, q[1]) >= 0.5 * (q[3] - q[1]) and y1 - y0 < 1.15 * (q[3] - q[1])]
        if not hit:
            return True
        if all(at <= q[0] + 2 or at >= q[2] - 1 for q in hit) and (
                any(abs(e - at) <= 5 and c["box"][1] < (y0 + y1) / 2 < c["box"][3] for c in adi for e in (c["box"][0], c["box"][2]))
                or max(line_share(dark, at, y0 - more, y0, True, 1), line_share(dark, at, y1, y1 + more, True, 1)) >= LINE):
            return True
    return False


def _open(dark, words, adi, x0, x1, y0, y1):
    """No border between x0 and x1."""
    step = 2.0
    return not any(_border(dark, words, x, y0, y1, adi) for x in np.arange(x0, x1 + step, step))


def _letters(cells, dark, adi, words):
    """A cell cut at a letter ("K|g") or at a handwritten stroke is made whole: no border is printed at the cut and ADI has none there."""
    out = sorted((list(q) for q in cells), key=lambda q: q[0])
    k = 0
    while k < len(out):
        a = out[k]
        k += 1
        for q in out:
            if q is a or not -1 <= q[0] - a[2] <= EDGE or abs(q[1] - a[1]) > 6 or abs(q[3] - a[3]) > 6:
                continue
            top, low = max(a[1], q[1]), min(a[3], q[3])
            edge = any(min(abs(x - a[2]), abs(x - q[0])) <= 6 and min(low, c["box"][3]) - max(top, c["box"][1]) >= 0.5 * (low - top) for c in adi for x in (c["box"][0], c["box"][2]))
            one = any(_shared(p, c["box"]) >= 0.8 * _area(p) and _shared(r, c["box"]) >= 0.8 * _area(r) for c in adi for p, r in ((a, q),))
            if (one or not edge) and low - top >= 6 and _open(dark, words, adi, a[2] - 1, q[0] + 1, top, low):
                a[:] = [a[0], min(a[1], q[1]), q[2], max(a[3], q[3])]
                out = [o for o in out if o is not q]
                k = 0
                break
    for c in adi:                                           # a lost piece was too narrow for a cell of its own: up to the edge ADI saw
        b = c["box"]
        parts = sorted((q for q in out if _shared(q, b) >= 0.8 * _area(q) and q[3] - q[1] >= 0.6 * (b[3] - b[1])), key=lambda q: q[0])
        if not parts:
            continue
        for q, side, edge in ((parts[0], 0, b[0]), (parts[-1], 2, b[2])):
            step = -1 if side == 0 else 1
            if (edge - q[side]) * step <= 6:
                continue
            walk = np.arange(q[side], edge + 6 * step, step)                      # outwards up to the first real border
            stop = next((x for x in walk if _border(dark, words, x, q[1], q[3], adi)), None)
            if stop is None or (stop - q[side]) * step <= 4:
                continue
            strip = [stop, q[1], q[0], q[3]] if side == 0 else [q[2], q[1], stop, q[3]]
            if not any(o is not q and _shared(o, strip) > 0.3 * _area(strip) for o in out):
                q[side] = float(stop - 2 * step) if side == 0 else float(stop)
    return out


def _tone(rgb, dark, y, x0, x1):
    """How blue the line at y is (median of its dark points), None = no line."""
    h, w = dark.shape
    cut = np.s_[max(0, int((y - 4) * h / 1000)):int((y + 4) * h / 1000) + 1, int(x0 * w / 1000) + 3:int(x1 * w / 1000) - 3]
    part, px = dark[cut], rgb[cut].astype(int)
    return float(np.median((px[..., 2] - px[..., 0])[part > 0])) if part.sum() >= 20 else None


def _pen_lines(cells, rgb, dark, adi):
    """A cell cut by a pen line is made whole: ADI has no border there and the other columns of the row are not cut there, or the line
    is bluer than the printed lines of the page."""
    out = [list(q) for q in cells]
    ends = [y for c in adi for y in (c["box"][1], c["box"][3])]
    tones = [t for q in out if (t := _tone(rgb, dark, q[3], q[0], q[2])) is not None]
    usual, k = (float(np.median(tones)) if tones else 0.0), 0
    while k < len(out):
        a = out[k]
        b = next((q for q in out if q is not a and -1 <= q[1] - a[3] <= 8 and abs(q[0] - a[0]) <= 6 and abs(q[2] - a[2]) <= 6), None)
        k += 1
        if b is None:
            continue
        y = (a[3] + b[1]) / 2
        whole = [min(a[0], b[0]), a[1], max(a[2], b[2]), b[3]]
        known = any(abs(c["box"][3] - y) <= 5 and min(c["box"][2], whole[2]) - max(c["box"][0], whole[0]) >= 0.5 * (whole[2] - whole[0]) for c in adi)
        one = any(c["box"][1] < y - 6 and c["box"][3] > y + 6 and _shared(whole, c["box"]) >= 0.7 * _area(whole) for c in adi)
        row = [q for q in out if q is not a and q is not b and (q[1] < y - 6 and q[3] > y + 6 or abs(q[3] - y) <= 5) and (abs(q[0] - whole[2]) <= 260 or abs(q[2] - whole[0]) <= 260)]
        cut = [q for q in row if abs(q[3] - y) <= 5]
        tone = _tone(rgb, dark, y, whole[0], whole[2])
        if not known and (one and len(cut) <= 0.5 * len(row) or tone is not None and tone > usual + 18 or line_share(dark, y, whole[0], whole[2], False) < 0.5):
            a[:] = whole
            out.remove(b)
            k = 0
    return out


def _rows(cells, dark, adi):
    """Cuts a cell that holds two rows: ADI or most other columns of the table have a border there, and the line is printed."""
    out = []
    for q in cells:
        inner = [(c["box"][3], 1) for c in adi if _shared(q, c["box"]) >= 0.8 * _area(c["box"]) and c["box"][2] - c["box"][0] >= 0.7 * (q[2] - q[0])]
        near = [o for o in cells if o is not q and min(abs(o[0] - q[2]), abs(o[2] - q[0])) <= 8]
        inner += [(o[3], 0) for o in near]
        top = q[1]
        for y, _ in sorted(inner):
            if y - top >= 8 and q[3] - y >= 8 and line_share(dark, y, q[0], q[2], False) >= 0.75:
                out.append([q[0], top, q[2], round(y - 0.5, 1)])
                top = round(y + 1.5, 1)
        out.append([q[0], top, q[2], q[3]])
    return out


def _bands(starts, gap):
    """Values that belong together -> the start of every group."""
    out = []
    for v in sorted(starts):
        if not out or v - out[-1][-1] > gap:
            out.append([v])
        else:
            out[-1].append(v)
    return [sum(g) / len(g) for g in out]


def _grid(cells, tilt):
    """Table, row and column of every cell, counted from the borders themselves (0, 1, ...); rows / cols = how many it covers."""
    of, out = tables(cells), [None] * len(cells)
    for n in set(of):
        mine = [i for i in range(len(cells)) if of[i] == n]
        level = lambda i, y: cells[i][y] - tilt * (cells[i][0] + cells[i][2]) / 2                   # as if the page were straight
        tops, lefts = _bands([level(i, 1) for i in mine], 4), _bands([cells[i][0] for i in mine], 5)
        for i in mine:
            row = min(range(len(tops)), key=lambda k: abs(tops[k] - level(i, 1)))
            col = min(range(len(lefts)), key=lambda k: abs(lefts[k] - cells[i][0]))
            out[i] = {"table": n, "row": row, "col": col, "rows": max(1, sum(tops[row] - 1 <= t < level(i, 3) - 5 for t in tops)),
                      "cols": max(1, sum(lefts[col] - 1 <= x < cells[i][2] - 6 for x in lefts))}
    return out


def opencv_only(cells, azure):
    """The boxes of OpenCV exactly as they are, as in Tesseract mode -> (cells, info) in the format of join(). ADI adds, joins and cuts no box:
    it only says which of them it knows too, and which one is a heading."""
    own, adi = [[round(float(v), 1) for v in q] for q in cells], azure["cells"]
    info = _grid(own, azure["tilt"]) if own else []
    for q, k in zip(own, info):
        c = max(adi, key=lambda c: _same(q, c["box"]), default=None)
        same = c is not None and _same(q, c["box"]) >= SAME
        pen = any(q[0] <= (b[0] + b[2]) / 2 <= q[2] and q[1] <= (b[1] + b[3]) / 2 <= q[3] for t, b, _ in azure["hand"])
        k.update(head=bool(same and c["kind"] != "content" and not pen), sure=same, **{"from": "both" if same else "opencv"})
    return own, info


def join(rgb, cells, azure):
    """cells = find_cells of OpenCV, azure = adi.to_step1 (upright page) -> (cells, info); info[i] says about cells[i]:
    table, row, col, rows, cols (from the borders), head (ADI calls it a heading and nothing is written in it),
    sure (OpenCV and ADI have the same cell), from (both | opencv | adi | joined)."""
    adi, dark = azure["cells"], dark_print(rgb)
    own = _pen_lines(_letters(cells, dark, adi, [(t, b) for t, b, *_ in azure["words"]]), rgb, dark, adi)      # _rows is not used: it cut one big box (one signature for all rows) in two
    before, middle = {tuple(q) for q in cells}, lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    found = [("both" if any(_same(q, c["box"]) >= SAME for c in adi) else "opencv") if tuple(q) in before else "joined" for q in own]
    for c in adi:                                           # cells OpenCV does not have; narrow empty ones at the edge of a table are none
        b = c["box"]
        if sum(_shared(b, q) for q in own) < 0.3 * _area(b) and (c["text"].strip() or b[2] - b[0] >= EDGE):
            own.append(list(b))
            found.append("adi")
    order = sorted(range(len(own)), key=lambda i: (own[i][1], own[i][0]))
    own, found = [[round(float(v), 1) for v in own[i]] for i in order], [found[i] for i in order]
    info = _grid(own, azure["tilt"])
    for q, k, f in zip(own, info, found):
        c = max(adi, key=lambda c: _same(q, c["box"]), default=None)
        same = c is not None and _same(q, c["box"]) >= SAME
        pen = any(q[0] <= middle(b)[0] <= q[2] and q[1] <= middle(b)[1] <= q[3] for t, b, _ in azure["hand"])
        k.update(head=bool(same and c["kind"] != "content" and not pen), sure=same and f != "adi", **{"from": f})
    return own, info
