"""Step 3: the real start and end of a long pen line. No LLM.

Step 1 finds a line as a straight piece and often stops early (at a bend, at a table border). Here the ink itself is followed from both ends of
the piece, step by step, as long as the same pen colour goes on in about the same direction."""
import math

import numpy as np

STEP, MISS, TURN = 5, 5, 38                                  # pixels at 150 dpi, empty steps allowed, degrees per step


def _colour(im, p, q):
    """The colour of the pen along the piece: the darkest pixel across the line at each place."""
    h, w = im.shape[:2]
    n = max(8, int(math.hypot(q[0] - p[0], q[1] - p[1]) / 6))
    got = []
    for i in range(n + 1):
        x, y = int(p[0] + (q[0] - p[0]) * i / n), int(p[1] + (q[1] - p[1]) * i / n)
        t = im[max(0, y - 4):y + 5, max(0, x - 4):x + 5].reshape(-1, 3)
        if len(t):
            got.append(t[t.sum(axis=1).argmin()])
    return np.median(np.array(got), axis=0) if got else np.array([60, 60, 120])


def _follow(im, start, angle, pen, paper):
    """From one end outwards -> the last point where the ink goes on."""
    h, w = im.shape[:2]
    (x, y), last, miss = start, start, 0
    need = 0.45 * (paper - pen.min())
    for _ in range(400):
        best = None
        for turn in range(-TURN, TURN + 1, 6):
            a = math.radians(angle + turn)
            u, v = int(round(x + STEP * math.cos(a))), int(round(y + STEP * math.sin(a)))
            if not (1 <= u < w - 1 and 1 <= v < h - 1):
                continue
            px = im[v, u].astype(float)
            dark = paper - px.min()
            if dark < need or np.abs((px - px.mean()) - (pen - pen.mean())).max() > 32:          # too light, or another colour (print, border)
                continue
            score = dark - 1.2 * abs(turn)
            if best is None or score > best[0]:
                best = (score, turn, u, v)
        if best:
            angle, x, y, miss = angle + 0.35 * best[1], best[2], best[3], 0
            last = (x, y)
        else:
            miss += 1
            if miss > MISS:
                break
            x, y = x + STEP * math.cos(math.radians(angle)), y + STEP * math.sin(math.radians(angle))
    return last


def whole(im, piece, paper):
    """piece = [x0, y0, x1, y1] in 0-1000 -> the same line with its real ends, 0-1000, start on top."""
    h, w = im.shape[:2]
    p, q = (piece[0] * w / 1000, piece[1] * h / 1000), (piece[2] * w / 1000, piece[3] * h / 1000)
    if p[1] > q[1]:
        p, q = q, p
    pen = _colour(im, p, q)
    a = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0]))
    s, e = _follow(im, p, a + 180, pen, paper), _follow(im, q, a, pen, paper)
    top, low = min(p[1], s[1]), max(q[1], e[1])
    return [round(v) for v in (s[0] * 1000 / w, top * 1000 / h, e[0] * 1000 / w, low * 1000 / h)]
