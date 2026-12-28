"""Printed choices with a pen circle around them ("Production / (QA)"), from the picture and the word boxes (no LLM).

From the middle of the words we look outwards in all directions. A circle is a pen stroke on nearly every side, close to the words.
It may be open, blue or black. Table lines, letters and grey shading are taken out first."""
import re

import cv2
import numpy as np

RAYS = 48
AROUND = 0.78                                               # ink on this share of all sides
MOST, HIGHER = 0.55, 1.15                                   # the largest stroke: share of the sides, height against the text
QUARTER = 0.4                                               # and on this share of every quarter


def _ink(rgb, parts, size):
    """Pen strokes longer than a letter: no table lines, no printed letters (blue pen on top of them stays), no grey shading."""
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    dark = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, 14)
    blue = dark & ((rgb[..., 2].astype(int) - rgb[..., 0].astype(int)) > 45).astype(np.uint8)
    rect = lambda a, b: cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, int(a)), max(1, int(b))))
    lines = cv2.morphologyEx(dark, cv2.MORPH_OPEN, rect(w / 14, 1)) | cv2.morphologyEx(dark, cv2.MORPH_OPEN, rect(1, 2.5 * size))
    ink = dark & (1 - cv2.dilate(lines, np.ones((3, 3), np.uint8)))
    for _, b, *_ in parts:
        dx, dy = min(0.5 * size, 0.2 * (b[2] - b[0])), 0.22 * (b[3] - b[1])      # the box may hold the sides of the circle
        ink[int(b[1] + dy):int(b[3] - dy), int(b[0] + dx):int(b[2] - dx)] = 0
    ink |= blue
    ink |= cv2.morphologyEx(ink, cv2.MORPH_CLOSE, rect(1, 11)) & cv2.dilate(lines, np.ones((3, 3), np.uint8))      # a stroke goes on across a table line
    n, label, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = st[:, 4] >= 12
    keep[0] = False
    ink = cv2.morphologyEx(keep[label].astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, label, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = np.hypot(st[:, 2], st[:, 3]) >= 1.4 * size
    keep[0] = False
    return np.where(keep[label], label, 0), st


def _around(ink, strokes, box):
    """Share of the sides with a stroke, the worst quarter, and the uneven distance (0 = the same on all sides)."""
    h, w = ink.shape
    x0, y0, x1, y1 = box
    cx, cy, a, b = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    turn = (np.arange(RAYS) + 0.5) * 2 * np.pi / RAYS
    out = np.arange(-0.25, 1.0, 0.04)[:, None]                                    # 0 = at the words, 1 = one text height further
    xs = np.clip((cx + (a + out * 2 * b) * np.cos(turn)).astype(int), 0, w - 1)
    ys = np.clip((cy + b * (1 + out * 1.6) * np.sin(turn)).astype(int), 0, h - 1)
    seen = ink[ys, xs]
    for k in np.unique(seen[seen > 0]):                                           # one stroke makes most of the circle and is higher than the text
        if (seen == k).any(axis=0).mean() >= MOST and strokes[k, 3] >= HIGHER * (y1 - y0):
            near = strokes[k, 2] <= 2 * (x1 - x0) + 2 * (y1 - y0) and strokes[k, 3] <= 3.5 * (y1 - y0)       # not a long line that passes by
            break
    else:
        return 0.0, 0.0, 9.0, False
    hit = seen > 0
    side = hit.any(axis=0)
    return float(side.mean()), float(side.reshape(4, -1).mean(axis=1).min()), float(np.std(hit.argmax(axis=0)[side]) * 0.04) if side.any() else 9.0, near


def _pieces(words):
    """Every word and its parts between "/" as (text, box, "/" before, "/" after)."""
    for i, (t, b, *_) in enumerate(words):
        cuts = [m.span() for m in re.finditer(r"[^/]+", t)] if "/" in t.strip("/") else [(0, len(t))]
        for a, e in cuts:
            text = t[a:e].strip("():,. ")
            if sum(c.isalnum() for c in text) >= 2:
                k = (b[2] - b[0]) / len(t)
                before = a > 0 or t.startswith("/") or i > 0 and words[i - 1][0].endswith("/")
                after = e < len(t) or t.endswith("/") or i + 1 < len(words) and words[i + 1][0].startswith("/")
                yield text, [b[0] + a * k, b[1], b[0] + e * k, b[3]], before, after


def circled(rgb, words):
    """words = [text, box, ...] printed, in reading order -> [{"text", "box"}] of the choices with a circle (0-1000).
    A choice stands next to a "/"; without one (the circle can hide it) the circle must be nearly complete."""
    h, w = rgb.shape[:2]
    parts = [(t, (b[0] * w / 1000, b[1] * h / 1000, b[2] * w / 1000, b[3] * h / 1000), f, g) for t, b, f, g in _pieces(words)]
    if not parts:
        return []
    size = float(np.median([b[3] - b[1] for _, b, *_ in parts]))
    parts.sort(key=lambda p: p[1][0])
    (ink, strokes), found = _ink(rgb, parts, size), []
    for t, b, first, last_ in parts:
        if b[3] - b[1] > 2.2 * size:
            continue
        group = [(t, b, first, last_)]
        while group:
            box = (min(g[1][0] for g in group), min(g[1][1] for g in group), max(g[1][2] for g in group), max(g[1][3] for g in group))
            share, worst, uneven, near = _around(ink, strokes, box)
            if share >= AROUND and worst >= QUARTER and any(c.isalpha() for g in group for c in g[0]) and (first or group[-1][3] or near and share >= 0.9 and worst >= 0.7):
                found.append((len(group) + share - uneven, " ".join(g[0] for g in group), box))
            last = group[-1][1]
            follow = next((q for q in parts for c in (q[1],) if -2 <= c[0] - last[2] <= 1.2 * size and abs((c[1] + c[3]) - (last[1] + last[3])) <= 0.8 * size), None)
            if follow is None or len(group) == 6:
                break
            group.append(follow)
    out, words_ = [], [(b[0], b[2], b[1]) for _, b, *_ in words]
    for score, text, b in sorted(found, key=lambda f: -f[0]):
        box = [round(b[0] * 1000 / w, 1), round(b[1] * 1000 / h, 1), round(b[2] * 1000 / w, 1), round(b[3] * 1000 / h, 1)]
        if not any(min(box[2], o["box"][2]) > max(box[0], o["box"][0]) and min(box[3], o["box"][3]) > max(box[1], o["box"][1]) for o in out):
            whole = next((o for o in out if any(x0 - 1 <= min(box[0], o["box"][0]) and max(box[2], o["box"][2]) <= x1 + 1 and abs(y - box[1]) < 1 and abs(y - o["box"][1]) < 1 for x0, x1, y in words_)), None)
            if whole:                                       # two parts of one word ("ZB/MC/..."): one circle
                whole["text"] = "/".join(q for _, q in sorted([(whole["box"][0], whole["text"]), (box[0], text)]))
                whole["box"] = [min(whole["box"][0], box[0]), box[1], max(whole["box"][2], box[2]), box[3]]
                continue
            out.append({"text": text, "box": box, "score": round(score, 2)})
    return out
