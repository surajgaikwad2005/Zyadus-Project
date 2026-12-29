"""Strike lines on the page image (OpenCV, no LLM) and how much of the page they strike off: none | part | full."""
import re

import cv2
import numpy as np


def _black_ink(px, bg):
    """Dark strokes of any colour without the printed straight lines, letters and shading dots: a black pen line."""
    dark = ((bg.min(axis=2) - px.min(axis=2)) > 45).astype(np.uint8)
    h, w = dark.shape
    for k in ((w // 28, 1), (1, h // 75)):                  # printed horizontal / vertical table lines
        dark &= 1 - cv2.dilate(cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((k[1], k[0]), np.uint8)), np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    keep = np.maximum(st[:, cv2.CC_STAT_WIDTH], st[:, cv2.CC_STAT_HEIGHT]) >= w // 45      # longer than a letter
    keep[0] = False
    return keep[lab].astype(np.uint8) * 255


def background(rgb):
    """Paper / shading around each pixel, worked out at half size: same picture, a fraction of the time."""
    h, w = rgb.shape[:2]
    small = cv2.medianBlur(cv2.resize(rgb, (w // 2, h // 2), interpolation=cv2.INTER_AREA), 15)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def blue_ink(rgb, bg, words):
    """Blue pen strokes only -> image. Many scanners give black print a blue tint, so the limit comes from the page itself:
    a stroke is pen when it is clearly bluer than the print OCR has read on this page."""
    h, w = rgb.shape[:2]
    px, bg = rgb.astype(np.int16), bg.astype(np.int16)
    blue = (px[..., 2] - px[..., 0]) - (bg[..., 2] - bg[..., 0])
    dark = bg[..., 0] - px[..., 0] > 28
    read, printed = np.zeros((h, w), bool), np.zeros((h, w), bool)
    for t, b, c in words:
        if c >= 80:
            box = np.s_[b[1] * h // 1000:b[3] * h // 1000 + 1, b[0] * w // 1000:b[2] * w // 1000 + 1]
            read[box] = True
            if re.search("[A-Za-z]{3}", t):                  # a clearly read word is print; NA, OK, numbers can be handwriting
                printed[box] = True
    print_blue = blue[read & dark]
    limit = max(20, np.percentile(print_blue, 98)) if len(print_blue) > 2000 else 45
    n, lab, st, _ = cv2.connectedComponentsWithStats((dark & (blue > 12)).astype(np.uint8), connectivity=8)
    strong = np.bincount(lab[dark & (blue > limit)], minlength=n)
    keep = strong >= np.maximum(6, 0.2 * st[:, cv2.CC_STAT_AREA])
    keep &= np.bincount(lab[printed], minlength=n) < 0.7 * st[:, cv2.CC_STAT_AREA]
    keep[0] = False
    return keep[lab].astype(np.uint8) * 255


def clean_strikes(ink, lines, cells=()):
    """The lines that are one pen stroke with free paper beside it. A row or column of handwriting (dates, signatures, stamps)
    can look like a long line too, but there most of the line has other ink next to it. An upright line on the edge of table cells is
    the table's own border. ink = strike_lines(...)[1], cells = find_cells.table_cells."""
    h, w = ink.shape
    out = []
    for q in lines:
        x = (q[0] + q[2]) / 2
        edge = sorted((max(c[1], q[1]), min(c[3], q[3])) for c in cells if min(abs(x - c[0]), abs(x - c[2])) <= 6)
        end = on_edge = 0
        for a, b in edge:                                    # height of the line that runs along cell edges
            on_edge += max(0, b - max(a, end))
            end = max(end, b)
        if abs(q[2] - q[0]) <= 8 and on_edge >= 0.5 * (q[3] - q[1]):
            continue
        x0, y0, x1, y1 = q[0] * w / 1000, q[1] * h / 1000, q[2] * w / 1000, q[3] * h / 1000
        n = max(2, int(np.hypot(x1 - x0, y1 - y0)))
        t = np.linspace(0, 1, n)
        beside = np.arange(-12, 13)[:, None]                 # 12 pixels to both sides of the line
        xs = (x0 + t * (x1 - x0) - (y1 - y0) / n * beside).astype(int).clip(0, w - 1)
        ys = (y0 + t * (y1 - y0) + (x1 - x0) / n * beside).astype(int).clip(0, h - 1)
        near = ink[ys, xs] > 0
        there, crowded = near[6:19].any(0).mean(), (near.sum(0) > 7).mean()
        if there >= 0.6 and crowded <= 0.15 or there >= 0.95 and crowded <= 0.3:
            out.append(q)
    return out


def strike_lines(rgb, min_len=55, min_angle=3.5, bg=None):
    """Long slanted pen lines (0-1000), faint ones too -> ([(x0, y0, x1, y1)], pen ink image), y0 <= y1. Printed lines, vertical and
    horizontal ones are left out (such a strike is ink inside the cells it crosses). bg: background() when already known."""
    px = rgb.astype(np.int16)
    bg = (cv2.medianBlur(rgb, 31) if bg is None else bg).astype(np.int16)    # paper / shading / watermark around each pixel
    blue = (px[..., 2] - px[..., 0]) - (bg[..., 2] - bg[..., 0])
    ink = ((bg[..., 0] - px[..., 0] > 28) & (blue > 12)).astype(np.uint8) * 255
    ink |= _black_ink(px, bg)
    h, w = ink.shape
    segs = cv2.HoughLinesP(ink, 1, np.pi / 360, threshold=50, minLineLength=int(w * min_len / 1000), maxLineGap=int(w * 0.015))
    near, out = cv2.dilate(ink, np.ones((5, 5), np.uint8)) > 0, []

    def inked(x0, y0, x1, y1):
        n = int(max(abs(x1 - x0), abs(y1 - y0), 1))
        xs, ys = np.linspace(x0, x1, n).astype(int).clip(0, w - 1), np.linspace(y0, y1, n).astype(int).clip(0, h - 1)
        return near[ys, xs].mean() >= 0.75
    for x0, y0, x1, y1 in ([] if segs is None else sorted(segs.reshape(-1, 4).tolist(), key=lambda q: -np.hypot(q[2] - q[0], q[3] - q[1]))):
        if y0 > y1:
            x0, y0, x1, y1 = x1, y1, x0, y0
        ang = np.degrees(np.arctan2(y1 - y0, x1 - x0))       # 0-180, 90 = vertical
        if min(ang, 180 - ang, abs(ang - 90)) < min_angle or not inked(x0, y0, x1, y1):
            continue
        for g in out:                                       # a piece of a line already found: one longer line
            new = [*(g[:2] if g[1] <= y0 else (x0, y0)), *(g[2:4] if g[3] >= y1 else (x1, y1))]
            if abs(ang - g[4]) <= 6 and inked(*new) and abs(np.degrees(np.arctan2(new[3] - new[1], new[2] - new[0])) - g[4]) <= 4:
                g[:4] = new
                break
        else:
            out.append([x0, y0, x1, y1, ang])
    return [(a * 1000 / w, b * 1000 / h, c * 1000 / w, d * 1000 / h) for a, b, c, d, _ in out], ink


def vertical_strikes(ink, min_len=120):
    """Pen strokes drawn straight down over many rows (0-1000): strike_lines leaves vertical lines out.
    ink = blue_ink."""
    h, w = ink.shape
    run = cv2.morphologyEx(cv2.dilate(ink, np.ones((1, 5), np.uint8)), cv2.MORPH_OPEN, np.ones((int(h * min_len / 1000), 1), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(run, connectivity=8)
    return [((x + cw / 2) * 1000 / w, y * 1000 / h, (x + cw / 2) * 1000 / w, (y + ch) * 1000 / h)
            for x, y, cw, ch, _ in st[1:n] if cw <= w * 0.03]


def long_strikes(lines, min_height=60, min_len=200, top=130, bottom=930):
    """Lines that strike off a table or more: tall ones, and long flat ones across a table. Short ones strike one entry."""
    return [q for q in lines if (q[3] - q[1] >= min_height or np.hypot(q[2] - q[0], q[3] - q[1]) >= min_len)
            and top < (q[1] + q[3]) / 2 < bottom]


def struck_share(lines, words, top=130, bottom=930):
    """Part of the page's printed rows (header / footer left out) that lie between the ends of a strike line, 0-1. lines = long_strikes."""
    rows = sorted({round((b[1] + b[3]) / 20) * 10 for _, b in words if top < (b[1] + b[3]) / 2 < bottom})
    spans = [(y0 - 5, y1 + 5) for _, y0, _, y1 in lines]
    return sum(any(a <= y <= b for a, b in spans) for y in rows) / len(rows) if rows else 0.0


def written_away(blue, lines, away=70, top=130, bottom=930):
    """Number of blue pen strokes far from every long strike line: entries filled in on the page. NA, sign and date stand at
    the strike line itself, so they do not count."""
    h, w = blue.shape
    n, _, st, mid = cv2.connectedComponentsWithStats(blue, connectivity=8)
    big = np.maximum(st[:, cv2.CC_STAT_WIDTH], st[:, cv2.CC_STAT_HEIGHT]) >= w // 100
    big[0] = False
    pts = mid[big] * [1000 / w, 1000 / h]
    pts = pts[(pts[:, 1] > top) & (pts[:, 1] < bottom)]
    near = np.zeros(len(pts), bool)
    for x0, y0, x1, y1 in lines:
        d = np.array([x1 - x0, y1 - y0], float)
        k = (((pts - [x0, y0]) @ d) / (d @ d)).clip(0, 1)[:, None]
        near |= np.hypot(*(pts - ([x0, y0] + k * d)).T) <= away
    return int((~near).sum())


def written_above(blue, lines, header=175):
    """Number of blue pen strokes between the page header and the start of the first strike line: rows filled in before the
    rest of the page was struck off ('OK' in the first row)."""
    if not lines:
        return 0
    h, w = blue.shape
    n, _, st, mid = cv2.connectedComponentsWithStats(blue, connectivity=8)
    big = np.maximum(st[1:n, cv2.CC_STAT_WIDTH], st[1:n, cv2.CC_STAT_HEIGHT]) >= w // 100
    y = mid[1:n, 1] * 1000 / h
    return int((big & (y > header) & (y < min(q[1] for q in lines) - 3)).sum())


def struck(share, away, lines, above=0):
    """-> (state, sure). away = written_away: a page with entries of its own is never wholly struck off.
    above = written_above. A strike that starts far below the header is not sure: a row above it may be filled in black."""
    if share >= 0.65 and away <= 25 and above < 2:
        return "full", bool(share >= 0.7 and away <= 8 and min(q[1] for q in lines) <= 290)            # not sure: asked once more
    return ("part", True) if lines else ("none", True)
