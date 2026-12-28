"""Printed text with positions (Tesseract). A sideways scan is turned upright first."""
import re
import shutil
from pathlib import Path

import cv2
import numpy as np
import pytesseract

pytesseract.pytesseract.tesseract_cmd = shutil.which("tesseract") or str(Path.home() / "AppData/Local/Tesseract-OCR/tesseract.exe")
SURE = 60                                                   # Tesseract confidence of a word that counts
MAX_SIDE = 2600                                             # pixels: a bigger page costs time and reads no better


def _clean(gray):
    """The page for OCR: the dots of grey shaded cells smoothed away, paper white, table lines removed. Without it Tesseract
    skips most of the print in shaded cells."""
    h, w = gray.shape
    soft = cv2.GaussianBlur(gray, (0, 0), 1.0)
    paper = cv2.resize(cv2.medianBlur(cv2.resize(soft, (w // 2, h // 2), interpolation=cv2.INTER_AREA), 21), (w, h))
    out = cv2.normalize(255 - cv2.subtract(paper, soft), None, 0, 255, cv2.NORM_MINMAX)
    out[out > 200] = 255
    dark = cv2.adaptiveThreshold(cv2.GaussianBlur(gray, (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    for k in ((w // 20, 1), (1, w // 20)):
        line = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((k[1], k[0]), np.uint8))
        out[cv2.dilate(line, np.ones((3, 3), np.uint8)) > 0] = 255
    return out


def _words(gray):
    gray = _clean(gray)
    h, w = gray.shape
    d = pytesseract.image_to_data(gray, config="--oem 1 --psm 6", output_type=pytesseract.Output.DICT)
    out = []
    for t, c, x, y, cw, ch in zip(d["text"], d["conf"], d["left"], d["top"], d["width"], d["height"]):
        if t.strip():
            out.append((t.strip(), [round(x * 1000 / w), round(y * 1000 / h), round((x + cw) * 1000 / w), round((y + ch) * 1000 / h)],
                        int(float(c))))
    return out


def read_header(rgb, part=0.24):
    """The title block once more on its own: OCR often skips the text of a boxed header. rgb = upright page."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    gray = gray[:int(gray.shape[0] * part)]
    return [(t, [b[0], round(b[1] * part), b[2], round(b[3] * part)], c) for t, b, c in _words(gray)]


def _real(words):
    """Number of clearly read normal words."""
    return sum(1 for t, _, c in words if c >= SURE and re.fullmatch(r"[A-Za-z]{4,}[.,:;]?", t))


def _is_sideways(gray):
    """Text lines run up / down: the ink changes more from column to column than from row to row."""
    small = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    ink = (small < small.mean() - 40).astype(np.float32)
    for k in ((small.shape[1] // 20, 1), (1, small.shape[0] // 20)):              # table lines say nothing about the text
        ink -= cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((k[1], k[0]), np.uint8))
    rows, cols = ink.mean(axis=1), ink.mean(axis=0)
    return np.abs(np.diff(cols)).mean() > np.abs(np.diff(rows)).mean()


def _darker(gray):
    """Faint print made stronger (local contrast): only for pages where OCR reads almost nothing."""
    return cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)


def _letters(words):
    """Letters and digits in clearly read words: more only in the direction in which the page can be read."""
    return sum(len(t) for t, _, c in words if c >= SURE and re.fullmatch(r"[\w./:%()-]{3,}", t))


def _best_turn(letters):
    """letters = _letters for 0, 1, 2, 3 quarter turns -> the turn that makes the page upright. Turned only when one direction is clearly
    the best (3 times as many letters as any other): a photo or a page without print stays as it is."""
    best = max(range(4), key=lambda t: letters[t])
    return best if letters[best] >= 30 and all(letters[best] >= 3 * n for t, n in enumerate(letters) if t != best) else 0


def _share(words):
    """Part of the words that is read clearly: about 0.7 on an upright form, below 0.3 on one that stands on its head (there OCR still
    "reads" some words by chance)."""
    long = [c for t, _, c in words if len(t) >= 3]
    return sum(c >= SURE for c in long) / max(1, len(long))


def _head_up(gray, words, turn):
    """words = the page read in this turn. Badly read: the same page on its head as well, the clearly better one counts."""
    if _share(words) >= 0.5:
        return words, turn
    other = _words(np.ascontiguousarray(np.rot90(gray, turn + 2)))
    return (other, (turn + 2) % 4) if _letters(other) >= 2 * _letters(words) and _share(other) > _share(words) else (words, turn)


def read_words(rgb):
    """-> (words [(text, [x0, y0, x1, y1] 0-1000, confidence)], quarter turns that make the page upright; 2 = it was upside down)."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    k = MAX_SIDE / max(gray.shape)
    if k < 1:
        gray = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    turned = lambda im, turn: np.ascontiguousarray(np.rot90(im, turn)) if turn else im
    if not _is_sideways(gray):
        words = _words(gray)
        if _real(words) >= 12:
            return _head_up(gray, words, 0)
    else:
        for turn in (3, 1):
            words = _words(turned(gray, turn))
            if _real(words) >= 25:                          # clearly upright now
                return _head_up(gray, words, turn)
    dark = _darker(gray)                                    # few words: faint print, upside down or a photo -> all four directions
    found = [_words(turned(dark, turn)) for turn in range(4)]
    turn = _best_turn([_letters(w) for w in found])
    return max(found[turn], _words(turned(gray, turn)), key=_letters), turn
