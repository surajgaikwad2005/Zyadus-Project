"""Long lines drawn with a pen: slanted, flat, upright, slightly curved, blue or black (OpenCV, no LLM).

Every line is compared with the printed lines of the same page. A printed line runs along the table (same direction as the page's own
borders), is straight, black, and lies on a cell border. A pen line has another direction, is not quite straight, or has another colour.
One weak sign only: "sure" is False and nobody guesses. Pieces broken by NA, a signature or a table border are joined."""
import re

import cv2
import numpy as np

DARK = 14                                                   # darker than the paper around it (0-255); a faint pen has about 20
PIECE = 14                                                  # shortest piece of a line (points at 150 dpi)
SHORT = 0.055                                               # of the page width: shorter is a letter, a tick or a signature
SMALL, WIDE = 0.02, 0.13                                    # of the page width: a break by a table border / by NA, signature, date
AWAY = 2.5                                                  # degrees away from the print: certainly no printed line
BENT = 0.8                                                  # points beside its own straight line: not printed


def _pieces(dark):
    """Straight pieces of all strokes: rows of (x0, y0, x1, y1)."""
    seg = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(255 - np.clip(dark * 4, 0, 255).astype(np.uint8))[0]
    if seg is None:
        return np.zeros((0, 4))
    seg = seg.reshape(-1, 4).astype(float)
    return seg[np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1]) >= PIECE]


def _angle(s):
    return np.degrees(np.arctan2(s[..., 3] - s[..., 1], s[..., 2] - s[..., 0])) % 180


def _off(angle, tilt):
    """Degrees between a line and the nearest printed direction (across or down)."""
    a = (angle - tilt) % 90
    return np.minimum(a, 90 - a)


def _tilt(seg, w):
    """Direction of the page's own printed lines, in degrees (0 = exactly level)."""
    long = seg[np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1]) >= w * 0.08]
    a = (_angle(long) + 45) % 90 - 45
    a = a[np.abs(a) <= 3]
    return float(np.median(a)) if len(a) >= 4 else 0.0


def _chains(seg, w):
    """Pieces that continue each other, joined to long lines -> list of point rows [(x, y), ...]."""
    length = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    angle, free, out = _angle(seg), np.ones(len(seg), bool), []
    ends = seg.reshape(-1, 2, 2)
    for k in np.argsort(-length):
        if not free[k] or length[k] < 1.5 * PIECE:
            continue
        free[k] = False
        line = [ends[k][0], ends[k][1]]
        for turn in range(2):                               # to one side, then to the other
            line = line[::-1]
            while True:
                tip = line[-1]
                back = next((p for p in reversed(line[:-1]) if np.hypot(*(tip - p)) >= 3 * PIECE), line[0])
                way = (tip - back) / max(1e-6, np.hypot(*(tip - back)))
                a = np.degrees(np.arctan2(way[1], way[0])) % 180
                bend = np.abs((angle - a + 90) % 180 - 90)
                to = ends - tip
                on, side = to @ way, np.abs(to @ np.array([-way[1], way[0]]))
                first, last = on.argmin(1), on.argmax(1)
                r = np.arange(len(seg))
                gap, beside, reach = on[r, first], side[r, first], on[r, last]
                small = (gap <= SMALL * w) & (bend <= 9) & (beside <= 3 + 0.08 * np.maximum(gap, 0))
                whole = sum(np.hypot(*(p - q)) for p, q in zip(line, line[1:]))
                wide = (gap <= min(WIDE * w, 1.5 * whole)) & (bend <= np.where(gap <= 0.08 * w, 11, 6)) & (beside <= 4 + 0.09 * np.maximum(gap, 0)) & (length >= 2 * PIECE)
                good = free & (gap > -1.5 * PIECE) & (reach > 5) & (small | wide)
                if not good.any():
                    break
                j = np.where(good, np.maximum(gap, 0) + 3 * beside, np.inf).argmin()
                free[j] = False
                line.append(ends[j][last[j]])
        d = np.array(line)
        for p, q in zip(d, d[1:]):                          # the other edge of the same stroke, and small pieces on it
            v = q - p
            n = max(1e-6, np.hypot(*v))
            mid = ends.mean(1) - p
            free &= ~((np.abs(mid @ np.array([-v[1], v[0]]) / n) <= 5) & (mid @ v / n >= -3) & (mid @ v / n <= n + 3) & (np.abs((angle - np.degrees(np.arctan2(v[1], v[0])) + 90) % 180 - 90) <= 12))
        out.append(d)
    return out


def _follow(line, dark, other):
    """The stroke itself, point by point -> (points, is there ink, is there other ink beside it)."""
    h, w = dark.shape
    pts, normal = [], []
    for p, q in zip(line, line[1:]):
        n = np.hypot(*(q - p))
        if n >= 1:
            pts.append(p + np.arange(0, n, 1)[:, None] / n * (q - p))
            normal.append(np.repeat([[-(q - p)[1] / n, (q - p)[0] / n]], len(pts[-1]), 0))
    pts, normal = np.concatenate(pts), np.concatenate(normal)
    off = np.arange(-12, 13)
    x = np.rint(pts[:, :1] + normal[:, :1] * off).astype(int).clip(0, w - 1)
    y = np.rint(pts[:, 1:] + normal[:, 1:] * off).astype(int).clip(0, h - 1)
    v = dark[y, x].astype(float)
    v[v < DARK] = 0
    hand = v * (other[y, x] == 0)                           # printed words and borders beside the line do not count
    core = v[:, 8:17]
    there = core.max(1) > 0
    shift = np.where(there, (core * off[8:17]).sum(1) / np.maximum(core.sum(1), 1), 0)
    return pts + normal * shift[:, None], there, (hand[:, :6] > 0).any(1) | (hand[:, 19:] > 0).any(1), np.stack([y, x], -1)


def without(rgb, bg, lines):
    """The page without its pen lines (printed borders stay): an NA line must not cut the cells it crosses."""
    h, w = rgb.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    for q in lines:
        if q["sure"]:
            cv2.polylines(mask, [np.rint(np.array(q["points"]) * [w / 1000, h / 1000]).astype(np.int32)], False, 1, 9)
    dark = (np.clip((bg.astype(np.int16) - rgb).max(axis=2), 0, 255) > 40).astype(np.uint8)
    for k in ((60, 1), (1, 60)):
        mask &= 1 - cv2.dilate(cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((k[1], k[0]), np.uint8)), np.ones((3, 3), np.uint8))
    out = rgb.copy()
    out[mask > 0] = bg[mask > 0]
    return out


def pen_lines(rgb, bg, words, cells):
    """-> [{"points": [[x, y], ...] (0-1000), "sure": bool, "why": str}], longest first. rgb = the upright page at 150 dpi,
    bg = find_strikes.background(rgb), words = printed words [(text, box, conf)], cells = table cells."""
    h, w = rgb.shape[:2]
    px, back = rgb.astype(np.int16), bg.astype(np.int16)
    dark = np.clip((back - px).max(axis=2), 0, 255)
    blue = (px[..., 2] - px[..., 0]) - (back[..., 2] - back[..., 0])
    seg = _pieces(cv2.GaussianBlur(dark.astype(np.uint8), (3, 3), 0).astype(np.int16))
    if not len(seg):
        return []
    tilt, scale = _tilt(seg, w), np.array([1000 / w, 1000 / h])
    word = np.zeros((h, w), np.uint8)
    for t, b, c in words:
        if c >= 60 and len(re.sub(r"[\W_]", "", t)) >= 2:            # a dash can be the pen line itself
            word[int(b[1] * h / 1000):int(b[3] * h / 1000) + 1, int(b[0] * w / 1000):int(b[2] * w / 1000) + 1] = 1
    edge = np.zeros((h, w), np.uint8)
    for c in cells:
        cv2.rectangle(edge, (int(c[0] * w / 1000), int(c[1] * h / 1000)), (int(c[2] * w / 1000), int(c[3] * h / 1000)), 1, 7)
    at = lambda m, p: m[np.rint(p[:, 1]).astype(int).clip(0, h - 1), np.rint(p[:, 0]).astype(int).clip(0, w - 1)] > 0
    long = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    level = _off(_angle(seg), tilt) <= 0.5
    ink_blue = blue[(dark > 40) & (word > 0)]                # print can look blue too: the limit comes from the page
    limit = max(18, float(np.percentile(ink_blue, 90))) if len(ink_blue) > 1000 else 40
    share = np.array([at(edge, p).mean() for p in (np.linspace(s[:2], s[2:], 15) for s in seg)])
    inside = np.array([at(word, p).mean() for p in (np.linspace(s[:2], s[2:], 9) for s in seg)])
    printed = level & (share >= 0.7) | (inside >= 0.9) & (long < w * 0.05)
    other = cv2.dilate(word, np.ones((5, 5), np.uint8)) | edge
    for s in seg[level & (long >= w * 0.05)]:
        cv2.line(other, tuple(int(v) for v in s[:2]), tuple(int(v) for v in s[2:]), 1, 5)
    table = np.zeros((h, w), np.uint8)
    for c in cells:
        table[int(c[1] * h / 1000):int(c[3] * h / 1000) + 1, int(c[0] * w / 1000):int(c[2] * w / 1000) + 1] = 1
    out = []
    for line in _chains(seg[~printed], w):
        size = np.hypot(*(line[-1] - line[0]))
        if size < SHORT * w:
            continue
        pts, there, near, where = _follow(line, dark, other)
        stroke = there.mean() >= 0.95 and size >= 0.15 * w                         # so long without a break: never a row of letters
        if there.mean() < 0.5 or near[there].mean() > 0.55 and not stroke:
            continue
        off = float(_off(_angle(np.array([*line[0], *line[-1]])), tilt))
        good = pts[there]
        way = (line[-1] - line[0]) / size
        t, s = (good - line[0]) @ way, (good - line[0]) @ np.array([-way[1], way[0]])
        soft = np.convolve(s, np.ones(9) / 9, "valid") if len(s) > 30 else s
        bent = float(np.std(soft - np.polyval(np.polyfit(t[4:len(soft) + 4], soft, 1), t[4:len(soft) + 4]))) if len(s) > 30 else 0.0
        colour = float(np.median(blue[where[there][:, 10:15, 0], where[there][:, 10:15, 1]].max(1)))
        border = at(edge, good).mean()
        signs = [n for n, v in (("direction", off > 0.8), ("not straight", bent > BENT), ("colour", colour > limit)) if v]
        strong = colour > limit + 15
        if not strong and size < 0.12 * w and at(word, good).mean() > 0.6:
            continue                                        # the feet of a printed word
        if not strong:                                      # black or nearly: the page's own print is excluded first
            if max(good[:, 0].max(), w - good[:, 0].min(), good[:, 1].max(), h - good[:, 1].min()) <= 0.03 * w or border > 0.8 and off <= 2 * AWAY:
                continue                                    # edge of the scan, or along a border
            if off <= AWAY and ("direction" not in signs and "not straight" not in signs or border > 0.4 or at(table, good).mean() < 0.8):
                continue
        elif off <= AWAY and border > 0.9 and bent <= BENT:
            continue
        sure = (off > AWAY or strong) and (stroke or near[there].mean() <= 0.4)
        keep = [line[0]]
        for p in line[1:]:
            if np.hypot(*(p - keep[-1])) >= 20 or p is line[-1]:
                keep.append(p)
        out.append((size, {"points": [[round(float(v), 1) for v in p * scale] for p in keep], "sure": bool(sure),
                           "why": f"off {off:.1f} bent {bent:.1f} blue {colour:.0f}/{limit:.0f} ink {there.mean():.2f} near {near[there].mean():.2f} border {border:.2f}"}))
    return [r for _, r in sorted(out, key=lambda q: -q[0])]
