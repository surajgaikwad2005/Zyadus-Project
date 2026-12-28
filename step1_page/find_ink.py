"""Printed only, or handwriting on the page? (OpenCV + OCR positions, no LLM)"""
import re

import cv2
import numpy as np


# words of printed headings that nobody writes into a form by hand
HEADING = re.compile(r"(?i)record(ed)?\b|reviewed|released|verified|checked|sign.?/?.?dat|limit|quantity|employee|specimen|equipment|criteria|vendor|material")


def pen_marks(rgb, bg, words, blue):
    """Marks that are no print -> [(x0, y0, x1, y1, clear) in 0-1000]. A dark mark counts when OCR did not read it, it is no table line,
    border or punch hole, and it is taller than the page's print or stands alone: letters that OCR lost inside a printed line
    are as high as their neighbours. clear = blue pen, or taller than print as a signature is.
    bg = find_strikes.background, blue = find_strikes.blue_ink."""
    h, w = rgb.shape[:2]
    dark = ((bg.min(axis=2).astype(np.int16) - rgb.min(axis=2)) > 45).astype(np.uint8)
    for size, thick in (((w // 28, 1), (1, 3)), ((1, h // 60), (3, 1))):                 # (width, height) of a line / tilted lines
        line = cv2.morphologyEx(cv2.dilate(dark, np.ones((thick[1], thick[0]), np.uint8)), cv2.MORPH_OPEN, np.ones((size[1], size[0]), np.uint8))
        dark &= 1 - cv2.dilate(line, np.ones((3, 3), np.uint8))
    print_words = [b for t, b, c in words if c >= 50 and any(ch.isalnum() for ch in t)]
    read = np.zeros((h, w), np.uint8)
    for b in print_words:
        read[max(0, b[1] * h // 1000 - 4):b[3] * h // 1000 + 6, max(0, b[0] * w // 1000 - 4):b[2] * w // 1000 + 6] = 1
    box = np.array(print_words, float).reshape(-1, 4)
    high = np.median(box[:, 3] - box[:, 1]) if len(box) else 10
    n, lab, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    inside = np.bincount(lab[read > 0], minlength=n)
    pen = np.bincount(lab[blue > 0], minlength=n)
    out = []
    for i in range(1, n):
        x, y, cw, ch, area = st[i]
        if max(cw, ch) < w * 0.014 or min(cw, ch) < 5 or inside[i] >= 0.5 * area:
            continue
        x0, y0, x1, y1 = x * 1000 / w, y * 1000 / h, (x + cw) * 1000 / w, (y + ch) * 1000 / h
        is_blue = pen[i] >= 0.3 * area                       # a blue tick beside a printed value counts too
        if x1 < (75 if is_blue else 90) or x0 > 975 or y1 < 12 or y0 > 985:       # punch holes, scan edges
            continue
        if y1 - y0 <= 1.6 * high and len(box) and not is_blue:               # as high as print: is there a printed word beside it?
            beside = (np.minimum(box[:, 3], y1) - np.maximum(box[:, 1], y0) >= 0.5 * min(high, y1 - y0)) & \
                     (np.maximum(box[:, 0] - x1, x0 - box[:, 2]) <= 25)
            if beside.any():
                continue
        clear = y1 - y0 > 1.6 * high or is_blue
        out.append((round(x0), round(y0), round(x1), round(y1), bool(clear)))
    return out


def written_cells(rgb, bg, words, cells, marks, strikes):
    """Numbers (0, 1, ...) of the cells with handwriting in them. Pen = clearly bluer than the print of this page, also when OCR could
    read it. Black pen = a mark of pen_marks, or ink of which OCR reads nothing for sure. Strike lines do not count."""
    h, w = rgb.shape[:2]
    px, paper = rgb.astype(np.int16), bg.astype(np.int16)
    dark = (paper.min(axis=2) - px.min(axis=2)) > 45
    blue = (px[..., 2] - px[..., 0]) - (paper[..., 2] - paper[..., 0])
    read = np.zeros((h, w), bool)
    for t, b, c in words:
        if c >= 80:
            read[b[1] * h // 1000:b[3] * h // 1000 + 1, b[0] * w // 1000:b[2] * w // 1000 + 1] = True
    printed = blue[read & dark]
    limit = max(30, np.median(printed) + 35) if len(printed) > 500 else 45
    line = np.zeros((h, w), np.uint8)
    for q in strikes:
        cv2.line(line, (int(q[0] * w / 1000), int(q[1] * h / 1000)), (int(q[2] * w / 1000), int(q[3] * h / 1000)), 1, 13)
    free = line == 0
    mid = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    out = []
    for i, (x0, y0, x1, y1) in enumerate(cells):
        part = np.s_[int(y0 * h / 1000) + 3:int(y1 * h / 1000) - 3, int(x0 * w / 1000) + 3:int(x1 * w / 1000) - 3]
        within = lambda b: x0 <= mid(b)[0] <= x1 and y0 <= mid(b)[1] <= y1
        ink = dark[part] & free[part]
        found = (ink & (blue[part] > limit)).sum() >= 25
        if not found:
            inside = [m for m in marks if m[4] and within(m)]
            found = any(free[int(m[1] * h / 1000):int(m[3] * h / 1000) + 1, int(m[0] * w / 1000):int(m[2] * w / 1000) + 1].mean() > 0.8 for m in inside)
        if not found:
            text = [(t, c) for t, b, c in words if within(b) and any(ch.isalnum() for ch in t)]
            heading = any(c >= 33 and HEADING.search(t) for t, c in text)                    # a printed heading that OCR read badly
            found = ink.sum() >= 60 and max((c for t, c in text), default=0) < 70 and not heading
        if found:
            out.append(i)
    return out


def handwriting(marks, struck=False):
    """-> (yes / no, sure). 'no' = not one tall or blue mark on the page. Marks in the top strip alone can be a logo: not sure."""
    if struck:                                              # a strike line is pen
        return True, True
    clear = [m for m in marks if m[4]]
    if not clear:
        return False, len(marks) <= 12
    return True, sum(m[1] > 110 for m in clear) >= 2


def look_at(im, c):
    """(has ink, is grey, only dots) of a cell. Ink = pen or print inside its borders; grey = shaded: not meant to be filled in;
    only dots = no ink, or nothing but marks smaller than a letter (dots of the background print)."""
    h, w = im.shape[:2]
    x0, y0, x1, y1 = (int(v) for v in (c[0] * w / 1000 + 9, c[1] * h / 1000 + 8, c[2] * w / 1000 - 8, c[3] * h / 1000 - 7))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return True, False, False
    cut = im[y0:y1, x0:x1]
    # shading is printed as fine dots: the blue channel is restless everywhere in the cell (paper and the blue watermark are smooth there)
    blue = cut[:, :, 2].astype(np.float32)
    rest = blue - cv2.GaussianBlur(blue, (0, 0), 5)
    parts = [p.std() for half in np.array_split(rest, 2) for p in np.array_split(half, 6, axis=1) if p.size]
    grey = float(np.percentile(parts, 35)) > 5
    soft = cv2.GaussianBlur(cut, (0, 0), 1.6).min(axis=2).astype(int)
    dark = (soft < np.percentile(soft, 60) - 45).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(dark)
    ink = [s for s in stats[1:] if s[4] >= 40 and max(s[2], s[3]) >= 12]
    return bool(ink), grey, all(max(s[2], s[3]) <= 18 and s[4] <= 100 for s in ink)
