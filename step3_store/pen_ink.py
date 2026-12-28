"""Step 3: the pen lines of a page, from the ink itself. No LLM.

  blue pen    clearly bluer than the paper or the grey around it: print, borders and shading are not in this picture at all
  faint pen   a clear piece is followed in its own direction with a lower limit, also over gaps where print covers it
  black pen   same colour as the print: only lines that run slanted to the printed borders of this page count"""
import math
from functools import lru_cache

import cv2
import numpy as np

from step1_page.render import page_image
from step3_store import pen_trace

DPI = 200
GAP, CONE = 34, 3.0                                          # 0-1000: longest gap in one line; how far (pixels) beside its direction the ink may lie
SHORT, LONG = 22, 60                                         # 0-1000: a clear piece to start from; a black line


def _masks(im):
    """-> (clear blue ink, faint blue ink)"""
    lab = cv2.cvtColor(im, cv2.COLOR_RGB2LAB)
    h, w = lab.shape[:2]
    around = cv2.resize(cv2.medianBlur(cv2.resize(lab, (w // 6, h // 6), interpolation=cv2.INTER_AREA), 27), (w, h)).astype(np.float32)
    d = around - cv2.GaussianBlur(lab.astype(np.float32), (0, 0), 0.9)
    return (d[:, :, 2] > 9) & (d[:, :, 0] > 6), (d[:, :, 2] > 4) & (d[:, :, 0] > 2)


def _straight(xs, ys):
    """Points -> (x0, y0, x1, y1) of the line through them when they lie on one, else None."""
    p = np.column_stack([xs, ys]).astype(np.float32)
    vx, vy, x, y = cv2.fitLine(p, cv2.DIST_L2, 0, 0.01, 0.01).ravel()
    t, off = (p[:, 0] - x) * vx + (p[:, 1] - y) * vy, np.abs((p[:, 0] - x) * vy - (p[:, 1] - y) * vx)
    size = t.max() - t.min()
    if np.percentile(off, 95) > max(4, 0.05 * size):
        return None
    a, b = (x + vx * t.min(), y + vy * t.min()), (x + vx * t.max(), y + vy * t.max())
    return (*a, *b) if a[1] <= b[1] else (*b, *a)


def _pieces(clear, least):
    n, lab, st, _ = cv2.connectedComponentsWithStats(clear.astype(np.uint8), connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = st[i]
        size = math.hypot(w, h)
        if size < least or area > 9 * size:
            continue
        ys, xs = np.nonzero(lab[y:y + h, x:x + w] == i)
        q = _straight(xs + x, ys + y)
        if q:
            out.append(q)
    return out


def _on(clear, q):
    """Part of the piece that lies on clear ink."""
    n = max(8, int(math.hypot(q[2] - q[0], q[3] - q[1]) / 4))
    xs, ys = np.linspace(q[0], q[2], n).astype(int), np.linspace(q[1], q[3], n).astype(int)
    h, w = clear.shape
    return np.mean([clear[max(0, y - 4):y + 5, max(0, x - 4):x + 5].any() for x, y in zip(xs, ys) if 0 <= x < w and 0 <= y < h] or [0])


def _go(ink, x, y, angle, gap):
    """Follows the ink from one end -> its last point. A jump over a gap counts only when the ink goes on behind it (not one dot of a printed border)."""
    h, w = ink.shape
    last, miss, step = (x, y), 0, 4
    sure, hits = last, 9
    for _ in range(1200):
        if miss * step > gap:
            break
        x, y = x + step * math.cos(angle), y + step * math.sin(angle)
        r = CONE + 0.12 * miss * step                        # after a gap a bent line lies a little beside
        a, b, c, d = int(max(0, x - r)), int(max(0, y - r)), int(x + r + 1), int(y + r + 1)
        if not (0 <= x < w and 0 <= y < h):
            break
        ys, xs = np.nonzero(ink[b:d, a:c])
        if len(xs) < 3:
            miss, hits = miss + 1, 0 if miss * step >= 8 else hits
            continue
        nx, ny = a + xs.mean(), b + ys.mean()
        if (nx - last[0]) * math.cos(angle) + (ny - last[1]) * math.sin(angle) < 1.5:       # no step forward: the ink ends here
            miss, hits = miss + 1, 0 if miss * step >= 8 else hits
            continue
        turn = math.atan2(ny - last[1], nx - last[0]) - angle
        turn = (turn + math.pi) % (2 * math.pi) - math.pi
        if math.hypot(nx - last[0], ny - last[1]) >= 6 and abs(turn) < 0.9:
            angle += 0.3 * turn
        x, y, last, miss, hits = nx, ny, (nx, ny), 0, hits + 1
        if hits >= 4:
            sure = last
    return sure


def _whole(clear, faint, q, gap):
    a = math.atan2(q[3] - q[1], q[2] - q[0])
    s, e = _go(clear, q[0], q[1], a + math.pi, gap), _go(clear, q[2], q[3], a, gap)
    a = math.atan2(e[1] - s[1], e[0] - s[0])
    s, e = _go(faint, *s, a + math.pi, gap), _go(faint, *e, a, gap)
    return (*s, *e) if s[1] <= e[1] else (*e, *s)


def _black(im):
    """Flat but slanted black lines (steep ones come from step 1): the printed borders are taken out, what is left must be long, thin, closed and not parallel to them."""
    gray = cv2.cvtColor(im, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    dark = cv2.adaptiveThreshold(cv2.GaussianBlur(gray, (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 14)
    flat = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, w // 9), np.uint8))
    borders = cv2.HoughLinesP(flat, 1, np.pi / 720, 200, minLineLength=w // 4, maxLineGap=20)
    tilt = float(np.median([math.degrees(math.atan2(q[3] - q[1], q[2] - q[0])) for q in borders.reshape(-1, 4)])) if borders is not None else 0.0
    dark = cv2.subtract(dark, cv2.dilate(flat, np.ones((3, 1), np.uint8)))
    small = np.zeros_like(dark)                              # only strokes that go on for a while in one flat direction: letters are gone
    for a in np.arange(-30, 30.1, 2.5):
        k = np.zeros((2 * (R := 24) + 1, 2 * R + 1), np.uint8)
        cv2.line(k, (0, int(round(R - R * math.tan(math.radians(a))))), (2 * R, int(round(R + R * math.tan(math.radians(a))))), 1, 1)
        small |= cv2.morphologyEx(dark, cv2.MORPH_OPEN, k)
    found = cv2.HoughLinesP(small, 1, np.pi / 720, 60, minLineLength=int(LONG * w / 1000), maxLineGap=14)
    out = []
    for q in sorted(found.reshape(-1, 4).tolist() if found is not None else [], key=lambda q: -math.hypot(q[2] - q[0], q[3] - q[1])):
        a = math.degrees(math.atan2(q[3] - q[1], q[2] - q[0])) - tilt
        if not 1.0 <= abs(a) <= 32:
            continue
        n = int(math.hypot(q[2] - q[0], q[3] - q[1]) / 3)
        xs, ys = np.linspace(q[0], q[2], n).astype(int), np.linspace(q[1], q[3], n).astype(int)
        at = lambda d: dark[np.clip(ys + d, 0, h - 1), xs] > 0
        if (at(0) | at(1) | at(-1)).mean() < 0.85 or (at(7) | at(-7)).mean() > 0.35:      # closed, and free paper on both sides: no row of letters
            continue
        if any(abs((q[0] + q[2]) / 2 - (k[0] + k[2]) / 2) < w / 12 and abs((q[1] + q[3]) / 2 - (k[1] + k[3]) / 2) < 14 for k in out):
            continue
        out.append(q if q[1] <= q[3] else [q[2], q[3], q[0], q[1]])
    return out


def lines(pdf, r):
    return _lines(str(pdf), r["page"], r["turn"], tuple(map(tuple, r["strikes"])))


@lru_cache(4)
def _lines(pdf, page, turn, strikes):
    """All long pen lines of the upright page -> [(x0, y0, x1, y1, "blue" | "black")], 0-1000, start on top."""
    im = np.ascontiguousarray(np.rot90(page_image(pdf, page, DPI), turn))
    h, w = im.shape[:2]
    clear, faint = _masks(im)
    known = [(q[0] * w / 1000, q[1] * h / 1000, q[2] * w / 1000, q[3] * h / 1000) for q in strikes]
    size = lambda q: math.hypot((q[2] - q[0]) * 1000 / w, (q[3] - q[1]) * 1000 / h)
    starts = sorted(_pieces(clear, SHORT * min(h, w) / 1000) + [q for q in known if _on(clear, q) >= 0.6], key=size, reverse=True)
    out = []
    for kind, qs in (("blue", starts), ("black", _black(im))):
        for q in qs:
            if any(_near(q, k, 9 if kind == "blue" else 14) for k, _ in out):         # a part of a line that is known already
                continue
            q = _whole(clear, faint, q, GAP * h / 1000) if kind == "blue" else tuple(q)
            if size(q) >= 40 and not any(_near(q, k, 9) for k, _ in out):
                out = [(k, o) for k, o in out if not _near(k, q, 9)] + [(q, kind)]
    paper = float(np.percentile(im[h // 10:h * 9 // 10, w // 10:w * 9 // 10].min(axis=2), 80))
    for q in known:                                          # a steep black line of step 1: followed as before
        if _on(clear, q) < 0.6 and size(q) >= 40 and abs(q[3] - q[1]) >= 0.35 * abs(q[2] - q[0]):
            q = pen_trace.whole(im, [v * 1000 / s for v, s in zip(q, (w, h, w, h))], paper)
            q = tuple(v * s / 1000 for v, s in zip(q, (w, h, w, h)))
            if not any(_near(q, k, 14) for k, _ in out):
                out.append((q, "black"))
    return [(*(round(v * 1000 / s, 1) for v, s in zip(q, (w, h, w, h))), kind) for q, kind in out]


def _near(q, k, far):
    """Both ends of q lie on the line k."""
    dx, dy = k[2] - k[0], k[3] - k[1]
    n = dx * dx + dy * dy or 1
    def off(x, y):
        t = min(1, max(0, ((x - k[0]) * dx + (y - k[1]) * dy) / n))
        return math.hypot(x - k[0] - t * dx, y - k[1] - t * dy)
    return off(q[0], q[1]) <= far and off(q[2], q[3]) <= far
