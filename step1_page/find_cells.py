"""Printed table cells from the page image (OpenCV, no LLM)."""
import cv2
import numpy as np


def table_cells(rgb, raw=False, tall=160):
    """Page image -> printed table cells [x0, y0, x1, y1] (0-1000). Faint, tilted and broken lines included: every
    pixel darker than its surroundings counts, only long straight runs stay, small gaps along a line are closed.
    raw: only the cells as printed (a tall merged cell stays one cell), nothing split or added.
    tall: highest cell (0-1000), larger for a merged signature column."""
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    pen = (rgb[..., 2].astype(int) - rgb[..., 0].astype(int)) > 70                  # blue pen strokes are no lines
    dark = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    dark[pen] = 0
    rect = lambda a, b: cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, int(a)), max(1, int(b))))
    hor = cv2.morphologyEx(cv2.dilate(dark, rect(1, 3)), cv2.MORPH_OPEN, rect(w / 28, 1))     # 3 high: tilted line
    ver = cv2.morphologyEx(cv2.dilate(dark, rect(3, 1)), cv2.MORPH_OPEN, rect(1, h / 75))
    hor = cv2.morphologyEx(cv2.dilate(hor, rect(1, 3)), cv2.MORPH_CLOSE, rect(w / 60, 1))
    ver = cv2.morphologyEx(cv2.dilate(ver, rect(3, 1)), cv2.MORPH_CLOSE, rect(1, h / 90))
    grid = cv2.dilate(hor, rect(w / 200, 1)) | cv2.dilate(ver, rect(1, h / 280))               # corners joined
    n, _, st, _ = cv2.connectedComponentsWithStats((grid == 0).astype(np.uint8), connectivity=4)
    out = []
    for x, y, cw, ch, area in st[1:n]:
        x0, y0, x1, y1 = x * 1000 / w, y * 1000 / h, (x + cw) * 1000 / w, (y + ch) * 1000 / h
        if x1 - x0 >= 15 and 7 <= y1 - y0 <= (tall if x1 - x0 <= 250 else 160) and x1 - x0 <= 900 and area >= 0.7 * cw * ch:
            out.append([round(float(v), 1) for v in (x0, y0, x1, y1)])
    if not raw:
        out = _fill_gaps(_split_rows(out))
    return sorted(out, key=lambda b: (round(b[1] / 6), b[0]))


def _split_rows(cells):
    """A faint row line missed in some columns joins 2 cells: split where most of the table's other columns have it."""
    out = []
    for c in cells:
        cuts = []
        for y in sorted({b[3] for b in cells if c[1] + 7 < b[3] < c[3] - 7}):
            if cuts and y - cuts[-1] < 7:
                continue
            ends = sum(b[2] - b[0] for b in cells if abs(b[3] - y) <= 7)          # (7: tilted scan) width with a line at this height
            runs = sum(b[2] - b[0] for b in cells if b[1] < y - 8 and b[3] > y + 8)   # width without
            if ends > 1.5 * runs:
                cuts.append(y)
        ys = [c[1], *cuts, c[3]]
        out += [[c[0], a, c[2], b] for a, b in zip(ys, ys[1:])]
    return out


def _fill_gaps(cells):
    """A cell whose printed border has a gap is not found on its own: added where its row (3+ cells) and its column
    (3+ cells) are both known."""
    mid = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    rows, cols = [], []
    for c in cells:                                             # same row: heights overlap; tilt -> compare neighbours
        for g in rows:
            if abs(mid(g[-1])[1] - mid(c)[1]) <= 7 and abs((g[-1][3] - g[-1][1]) - (c[3] - c[1])) <= 8:
                g.append(c)
                break
        else:
            rows.append([c])
        for g in cols:
            if abs(g[0][0] - c[0]) <= 6 and abs(g[0][2] - c[2]) <= 6:
                g.append(c)
                break
        else:
            cols.append([c])
    out = list(cells)
    for g in (g for g in rows if len(g) >= 3):
        for h in (h for h in cols if len(h) >= 3):
            x0, x1 = h[0][0], h[0][2]
            if x0 < min(b[0] for b in g) - 5 or x1 > max(b[2] for b in g) + 5:
                continue                                        # outside this row
            by = min(g, key=lambda b: abs(mid(b)[0] - (x0 + x1) / 2))
            if min(abs(mid(b)[1] - mid(by)[1]) for b in h) > 90:
                continue                                        # a column of another table
            new = [x0, by[1], x1, by[3]]
            if not any(min(new[2], b[2]) - max(x0, b[0]) > 5 and min(new[3], b[3]) - max(new[1], b[1]) > 5 for b in out):
                out.append(new)
    return out


def tables(cells, gap=6):
    """Cells -> table number of each cell (cells that touch belong together)."""
    group = list(range(len(cells)))

    def root(i):
        while group[i] != i:
            i = group[i]
        return i
    for i, a in enumerate(cells):
        for j in range(i):
            b = cells[j]
            if a[0] <= b[2] + gap and b[0] <= a[2] + gap and a[1] <= b[3] + gap and b[1] <= a[3] + gap:
                group[root(i)] = root(j)
    return [root(i) for i in range(len(cells))]
