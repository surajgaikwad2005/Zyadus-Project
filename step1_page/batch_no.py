"""The printed batch number beside, below or above the label 'Batch No.', read once more from a sharp picture (no Qwen).

In the normal OCR of the page the first letters of a bold number run together ('ZE' is read as '7'). Here only the number is cut out,
its characters are moved a little apart, and it is read twice. It counts only when both readings are the same."""
import re

import cv2
import numpy as np
import pytesseract

CODE = re.compile(r"[A-Z]{1,3}\d{4,8}")
OTHER = re.compile(r"(?i)^\W*(previous|prev|last)\b")                       # 'Previous Batch No.' is the number of another batch
ABOVE, BELOW, RIGHT = 32, 36, 260                                           # how far from the label, in 1/1000 of the page


def labels(words):
    """Boxes [x0, y0, x1, y1] of 'Batch No.' / 'Batch Number' on the page."""
    out = []
    for t, b, c in words:
        if c < 30 or not re.match(r"(?i)^\W*batch\W*$", t):
            continue
        line = [w for w in words if abs(w[1][1] - b[1]) <= 10]
        after = [w[1] for w in line if re.match(r"(?i)^\W*(no|n0|number|num)\b", w[0]) and 0 <= w[1][0] - b[2] <= 25]
        if after and not any(OTHER.match(w[0]) and 0 <= b[0] - w[1][2] <= 25 for w in line):
            out.append([b[0], min(b[1], after[0][1]), after[0][2], max(b[3], after[0][3])])
    return out


def fields(words):
    """The fields 'Batch No.' of a form -> (its own ones, those in a row 'Previous Product ... Batch No.': the number of another batch).
    The lines at the foot of the page do not count."""
    before = [b for t, b, c in words if OTHER.match(t)]
    own, other = [], []
    for x in labels(words):
        if x[1] < 850:
            (other if any(abs(b[1] - x[1]) <= 12 and b[0] < x[0] for b in before) else own).append(x)
    return own, other


def _runs(gray, high):
    """Groups of characters that stand on one line close together: [[(x, y, w, h, number)]], and the picture of the numbers."""
    dark = (gray < np.percentile(gray, 90) - 75).astype(np.uint8)
    _, lab, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    chars = sorted((int(x), int(y), int(w), int(h), i) for i, (x, y, w, h, area) in enumerate(st) if i and 0.5 * high <= h <= 2 * high and w <= 2.2 * high and area > 25)
    runs = []
    for c in chars:
        for run in runs:
            p = run[-1]
            if c[0] - p[0] - p[2] <= 0.6 * high and abs(c[1] + c[3] - p[1] - p[3]) <= 0.35 * high and abs(c[3] - p[3]) <= 0.4 * high:
                run.append(c)
                break
        else:
            runs.append([c])
    return [r for r in runs if 5 <= len(r) <= 12], lab


def _read(gray, lab, run, high, apart):
    """The characters of one group on clean paper, moved apart by 'apart' character heights -> text."""
    paper, top, end = float(np.percentile(gray, 90)), min(c[1] for c in run), max(c[1] + c[3] for c in run)
    parts, last = [], None
    for x, y, w, h, n in run:
        own = cv2.dilate((lab[top:end, x:x + w] == n).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        gap = int((max(0, x - last) if last is not None else 0) + apart * high)
        parts += [np.full((end - top, gap), paper, np.float32), np.where(own, gray[top:end, x:x + w], paper).astype(np.float32)]
        last = x + w
    f = 36 / high
    out = cv2.resize(np.hstack(parts).astype(np.uint8), None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
    out = cv2.copyMakeBorder(out, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=int(paper))
    return re.sub(r"[\s.,:;|'\"]", "", pytesseract.image_to_string(out, config="--oem 1 --psm 7"))


def read(rgb, places):
    """rgb = sharp upright page (300 dpi), places = labels(words) -> the batch number, "" = nothing both readings agree on."""
    gray, best = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), []
    h, w = gray.shape
    high = 0.0105 * max(h, w)                                               # height of a capital letter in the title block
    for x0, y0, x1, y1 in places:
        left, top = max(0, int((x0 - 5) * w / 1000)), max(0, int((y0 - ABOVE) * h / 1000))
        cut = gray[top:int((y1 + BELOW) * h / 1000), left:int(min(1000, x1 + RIGHT) * w / 1000)]
        if min(cut.shape) < 20:
            continue
        runs, lab = _runs(cut, high)
        for run in runs:
            x, y = (left + run[0][0]) * 1000 / w, (top + run[0][1] + run[0][3] / 2) * 1000 / h
            far = abs(y - (y0 + y1) / 2) * 3 + max(0, x - x1)               # the same line first, then below / above
            best.append((far, cut, lab, run))
    for _, cut, lab, run in sorted(best, key=lambda b: b[0])[:6]:
        first = _read(cut, lab, run, high, 0)
        if CODE.fullmatch(first) and _read(cut, lab, run, high, 0.2) == first:
            return first
    return ""


SURE_WORD = 60
TOP = 0.16                                                                  # the part of the page where the number of the issued form is printed


def _without_lines(gray, both):
    """The frame line of the form often runs through the number: long lines are taken out, but not where a character touches
    them (both = True: only where a character goes through them)."""
    dark = (gray < np.percentile(gray, 90) - 60).astype(np.uint8)
    w = gray.shape[1]
    line = cv2.morphologyEx(cv2.dilate(dark, np.ones((3, 1), np.uint8)), cv2.MORPH_OPEN, np.ones((1, w // 14), np.uint8)) & dark
    rest, near = dark & ~line, max(3, w // 500)
    above = cv2.dilate(rest, np.vstack([np.ones((near, 1), np.uint8), np.zeros((near + 1, 1), np.uint8)]), anchor=(0, near))
    below = cv2.dilate(rest, np.vstack([np.zeros((near + 1, 1), np.uint8), np.ones((near, 1), np.uint8)]), anchor=(0, near))
    out = gray.copy()
    out[(cv2.dilate(line, np.ones((3, 3), np.uint8)) > 0) & ~((above > 0) & (below > 0) if both else (above > 0) | (below > 0))] = int(np.percentile(gray, 90))
    return out


def top_number(rgb, words):
    """The batch number printed alone at the top of an issued form, without a label. rgb = sharp upright page (300 dpi), words = words of the
    page. "" = none that two readings agree on."""
    h, w = rgb.shape[:2]
    cut = cv2.cvtColor(rgb[:int(h * (TOP if h > w else 1.4 * TOP))], cv2.COLOR_RGB2GRAY)
    if min(cut.shape) < 40:
        return ""
    done = set()
    for picture in (cut, _without_lines(cut, False), _without_lines(cut, True)):
        for high in (0.0105 * max(h, w), 0.0085 * max(h, w)):
            runs, lab = _runs(picture, high)
            for run in runs:
                x, y, end = run[0][0] * 1000 / w, (run[0][1] + run[0][3] / 2) * 1000 / h, (run[-1][0] + run[-1][2]) * 1000 / w
                line = [(t, b, c) for t, b, c in words if b[1] - 3 <= y <= b[3] + 3]
                if any(c >= SURE_WORD and re.search(r"\w{2}", t) and (0 <= x - b[2] <= 30 or 0 <= b[0] - end <= 30) for t, b, c in line):
                    continue                                                # part of a line of text, or it has a label
                if any(b[0] < end and x < b[2] and (t.count("-") > 1 or c >= SURE_WORD and not re.search(r"\d", t)) for t, b, c in line):
                    continue                                                # a longer code (SOP no.) or a normal word
                key = tuple((c[0], c[1], c[2], c[3]) for c in run)
                if key in done:                                             # the same characters as in the picture before
                    continue
                done.add(key)
                first = _read(picture, lab, run, high, 0)
                if CODE.fullmatch(first) and _read(picture, lab, run, high, 0.2) == first:
                    return first
    return ""
