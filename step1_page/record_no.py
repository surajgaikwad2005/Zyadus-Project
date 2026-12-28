"""The printed 'BMR No.' / 'BPR No.' and 'Page X of Y' of the title block, read once more from a sharp picture (no Qwen).

In the normal OCR of the page the thin '/' of the number is often lost or read as another sign ('BMRVZB/E,0471-00'). Here only the
box behind the label is cut out and read at different sizes. A reading counts only when two of them are the same."""
import re

import cv2
import numpy as np
import pytesseract

NUMBER = re.compile(r"B[MP]R/[A-Z0-9/\-]{4,}[A-Z0-9]")
PAGE = re.compile(r"(?i)page\W*(\d{1,3})\s*(?:of|0f)\s*(\d{1,3})(?!\d)")
SIZES = (0.8, 1.2, 1.7)
HEADER, LONGEST = 230, 230                                                  # title block and longest number, in 1/1000 of the page


def _line(words, b):
    return [w for w in words if abs(w[1][1] - b[1]) < 8]


def number_place(words):
    """Box behind the label 'BMR No.', up to the next label of the line."""
    for t, b, c in words:
        if b[1] < HEADER and re.match(r"(?i)^\W*n[o0]\W*$", t) and any(re.match(r"(?i)^\W*[BE][MPH]R\W*$", w[0]) and 0 <= b[0] - w[1][2] < 20 for w in _line(words, b)):
            after = [w[1][0] for w in _line(words, b) if w[1][0] > b[2] + 60 and re.match(r"(?i)^\W*(product|code|market|page)", w[0])]
            return [b[2] + 1, b[1] - 5, min(after + [b[2] + LONGEST]) - 1, b[3] + 5]
    return None


def page_place(words):
    """Box from the word 'Page' to the end of the title block."""
    for t, b, c in words:
        if b[1] < HEADER and re.match(r"(?i)^\W*page", t):
            return [b[0] - 6, b[1] - 6, min(1000, b[0] + 170), b[3] + 6]
    return None


def _agreed(gray, place, value):
    """value(text) of two readings that are the same, None = no two are."""
    h, w = gray.shape
    x0, y0, x1, y1 = place
    cut = gray[max(0, int(y0 * h / 1000)):int(y1 * h / 1000), max(0, int(x0 * w / 1000)):int(x1 * w / 1000)]
    if min(cut.shape) < 12:
        return None
    paper, seen = int(np.percentile(cut, 90)), []
    for f in SIZES:
        im = cv2.resize(cut, None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
        im = cv2.copyMakeBorder(im, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=paper)
        v = value(pytesseract.image_to_string(im, config="--oem 1 --psm 7"))
        if v and v in seen:
            return v
        seen.append(v)
    return None


def _number(text):
    v = re.sub(r"[^A-Z0-9/\-,:.]", "", text.upper()).strip(":.,-")
    return v if NUMBER.fullmatch(v) else None


def _page(text):
    m = PAGE.search(text)
    return [int(m.group(1)), int(m.group(2))] if m and 0 < int(m.group(1)) <= int(m.group(2)) else None


def read(rgb, words):
    """rgb = sharp upright page (300 dpi) -> (record number or "", [page, total] or [])."""
    gray, a, b = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), number_place(words), page_place(words)
    return (_agreed(gray, a, _number) if a else None) or "", (_agreed(gray, b, _page) if b else None) or []
