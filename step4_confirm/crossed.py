"""Is there a short line through the writing of a cell? (OpenCV, no LLM) Only picks cells to ask about: Qwen confirms."""
import cv2
import numpy as np


def crossed_out(cut):
    """cut = RGB picture of one cell (300 dpi, printed border already cut off) -> width of the longest short line (pixels) that has pen
    strokes above AND below it, 0 = none. A dash, a minus or the line under a signature has nothing on one side."""
    bg = cv2.medianBlur(cv2.resize(cut, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA), 31)
    bg = cv2.resize(bg, (cut.shape[1], cut.shape[0])).astype(np.int16)
    ink = ((bg.min(axis=2) - cut.min(axis=2).astype(np.int16)) > 45).astype(np.uint8)
    h, w = ink.shape
    best = 0
    for slope in (-0.12, -0.06, 0, 0.06, 0.12):              # a pen line is never quite level: the picture is sheared a little
        move = np.float32([[1, 0, 0], [slope, 1, -slope * w / 2]])
        best = max(best, _level_line(cv2.warpAffine(ink, move, (w, h), flags=cv2.INTER_NEAREST)))
    return best


def _level_line(ink):
    h, w = ink.shape
    thick = cv2.dilate(ink, np.ones((5, 1), np.uint8))
    line = cv2.morphologyEx(thick, cv2.MORPH_OPEN, np.ones((1, 30), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(line, connectivity=8)
    best = 0
    for x, y, cw, ch, area in st[1:n]:
        if cw > 0.7 * w or ch > 26:                          # an underline of the whole cell, a blot
            continue
        up, down = ink[max(0, y - 14):max(0, y - 2), x:x + cw], ink[y + ch + 2:y + ch + 14, x:x + cw]
        if min(up.shape[0], down.shape[0]) < 6:
            continue
        # columns with ink directly above / below: a real strike runs through the middle of 1 or more digits
        if min(up.any(axis=0).mean(), down.any(axis=0).mean()) >= 0.15:
            best = max(best, int(cw))
    return best
