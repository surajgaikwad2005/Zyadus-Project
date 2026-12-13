"""P8 blanks - one focused look per page (prompts/blank_check.txt).

1. ONE Claude call per page: full page + zoom of the top half + zoom of the bottom half. Claude only REPORTS the
   strike lines (what each one covers) and every place to fill that has nothing written inside its own box.
2. Python DECIDES (user's rules):
     a strike line covers it             -> struck     (a line covers only what it reaches)
     NA in the same row                  -> struck
     a reference note ('Print attached') -> struck
     otherwise                           -> BLANK      (writing OUTSIDE the box does not count; low confidence ->
                                                        check by hand)
3. The highlight box is found by Python: printed label / row / column words (OCR) + the printed table lines.
"""
import difflib
import hashlib
import json
import re

import cv2
import numpy as np
import pymupdf
import pytesseract

from page_reader import ocr, parse_json

ZOOM_DPI = 220
SIGN_WORDS = re.compile(r"(?i)\bby\b|sign|signature")
WORD_DPI = 200
REF_NOTE = re.compile(r"(?i)print\s*-?\s*(out)?\s*attach|attached\s*print|refer\s*(the\s*)?print|see\s*attach|"
                      r"refer\s*(to\s*)?(page|annex|attach)")


def _tok(text):
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def clean_row(text):
    """'6 - Weight of coated tablets' -> 'Weight of coated tablets' (a row number Claude puts in front is not printed
    in the label, and a bare number would match any digit on the page)."""
    return re.sub(r"^\s*\d{1,3}\s*[-.):]\s*", "", str(text or "")).strip()


def _row_name(p):
    return re.sub(r"[^a-z0-9]", "", clean_row(p.get("row")).lower())[:30]


def _part(p):
    """'left' / 'right' for one of two tables printed side by side, else '' (full width)."""
    v = str((p or {}).get("part") or "").strip().lower()
    return v if v in ("left", "right") else ""


def _key(p):
    return tuple(re.sub(r"[^a-z0-9]", "", str(p.get(k) or "").lower())
                 for k in ("table", "label", "row", "row_no", "column")) + (_part(p),)


def _same_table(a, b):
    a, b = re.sub(r"[^a-z0-9]", "", str(a or "").lower()), re.sub(r"[^a-z0-9]", "", str(b or "").lower())
    return bool(a and b) and (a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def spread_strikes(places, strikes, slack=8):
    """A strike line covers whole rows of the tables it runs through: a listed place of a covered table that lies
    inside the line's rows (y_from - y_to) is struck too - e.g. a sign column the reader left out. Places of other
    tables, or outside those rows, are not touched (a line covers only what it reaches)."""
    for s in strikes:
        # rows / columns of its table it covers (row_no as in the table copy) - firmer than rough y positions
        r0, r1 = s.get("row_no_from"), s.get("row_no_to")
        if isinstance(r0, int) and isinstance(r1, int) and r0 > 0 and r1 > 0:
            cols = {re.sub(r"[^a-z0-9]", "", str(c).lower()) for c in s.get("columns") or [] if str(c).strip()}
            for p in places:
                n = p.get("row_no")
                col = re.sub(r"[^a-z0-9]", "", str(p.get("column") or "").lower())
                if isinstance(n, int) and min(r0, r1) <= n <= max(r0, r1) and \
                        any(_same_table(t, p.get("table")) for t in s.get("tables") or []) and \
                        not (_part(s) and _part(p) and _part(s) != _part(p)) and (not cols or col in cols) and \
                        str(s.get("id")) not in map(str, p.get("strike_ids") or []):
                    p["strike_ids"] = list(p.get("strike_ids") or []) + [s.get("id")]
                    p["strike_from"] = f"rows {r0}-{r1} of strike line {s.get('id')}"
        lo, hi = s.get("y_from"), s.get("y_to")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
            continue
        lo, hi = min(lo, hi) - slack, max(lo, hi) + slack
        # the line STARTS at a listed field ('from': 'ID No. line of the second block'): that field and the fields
        # between it and the line's rows (e.g. 'Cleaning Start / End Time' under it) are reached by the line
        start = str(s.get("from") or "").lower()
        hit = [p for p in places if p.get("kind") == "field" and isinstance(p.get("near_y"), (int, float))
               and len(re.sub(r"[^a-z0-9]", "", str(p.get("label") or "").lower())) >= 3
               and re.sub(r"[^a-z0-9]", "", str(p.get("label") or "").lower()) in re.sub(r"[^a-z0-9]", "", start)]
        if hit:
            y0 = min(p["near_y"] for p in hit)
            for p in places:
                y = p.get("near_y")
                if p.get("kind") == "field" and isinstance(y, (int, float)) and y0 - slack <= y <= lo + slack and \
                        str(s.get("id")) not in map(str, p.get("strike_ids") or []):
                    p["strike_ids"] = list(p.get("strike_ids") or []) + [s.get("id")]
                    p["strike_from"] = f"between the start of strike line {s.get('id')} and its rows"
        diagonal = str(s.get("type") or "").lower() in ("diagonal", "z", "cross")
        vcols = {re.sub(r"[^a-z0-9]", "", str(c).lower()) for c in s.get("columns") or [] if str(c).strip()} \
            if str(s.get("type") or "").lower() == "vertical" else set()
        # tables named in 'tables' OR in the traced 'path' (Claude sometimes lists a block only in the path)
        named = list(s.get("tables") or []) + [str(x) for x in s.get("path") or []]
        for p in places:
            if _part(s) and _part(p) and _part(s) != _part(p):
                continue                                                # a line in the right table never covers the left
            if vcols and re.sub(r"[^a-z0-9]", "", str(p.get("column") or "").lower()) not in vcols:
                continue                                                # a vertical line covers its own column only
            y = p.get("near_y")
            # a diagonal covers every form field (ID No., Product:, Start Time ...) inside its height, whatever block
            # name Claude gave it - fields sit one under another, so the line's height decides
            free = diagonal and (not str(p.get("table") or "").strip() or p.get("kind") == "field")
            pad = 30 if free else 0
            if isinstance(y, (int, float)) and lo - pad <= y <= hi + pad and \
                    str(s.get("id")) not in map(str, p.get("strike_ids") or []) \
                    and (free or any(_same_table(t, p.get("table")) or (tk and tk in re.sub(r"[^a-z0-9]", "", t.lower()))
                                     for t in named
                                     for tk in [re.sub(r"[^a-z0-9]", "", str(p.get("table") or "").lower())[:12]])):
                p["strike_ids"] = list(p.get("strike_ids") or []) + [s.get("id")]
                p["strike_from"] = f"inside the rows of strike line {s.get('id')}"


def cell_pixels(rgb, box):
    """What the exact cell holds, from its pixels: 'ink' (blue pen strokes inside), 'shaded' (printed grey fill =
    not meant to be filled), else 'empty'. Borders are cut off first."""
    if rgb is None:
        return "empty"
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = (int(box[0] * w / 1000), int(box[1] * h / 1000), int(box[2] * w / 1000), int(box[3] * h / 1000))
    cut = max(3, int(0.12 * min(x1 - x0, y1 - y0)))
    cell = rgb[y0 + cut:y1 - cut, x0 + cut:x1 - cut]
    if cell.size == 0 or cell.shape[0] < 4 or cell.shape[1] < 4:
        return "empty"
    r, g, b = (cell[..., i].astype(np.int16) for i in range(3))
    ink = (b - r > 60) & (r < 120)                             # dark blue pen strokes
    dark = ((r + g + b) / 3 < 185) & ~ink                      # halftone dots, any hue (the blue watermark tints
    if dark.mean() > 0.07:                                     # them, so hue is ignored); an empty white cell is
        return "shaded"                                        # <= 0.03, light grey shading ~0.18 (faint scans
    #                                                            ~0.08), dark ~0.4
    if ink.mean() > 0.02:
        return "ink"
    return "empty"


def on_header(p, words):
    """True when the place's box holds the printed words of its own column header (the header cell was boxed,
    not a cell under it)."""
    box, want = p.get("bbox"), [t for t in _tok(p.get("column")) if len(t) > 2]
    if not box or not want or p.get("kind") != "cell":
        return False
    inside = {g for t, b in words if box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
              for g in _tok(t)}
    return sum(1 for t in want if t in inside) >= max(1, (len(want) + 1) // 2)


def pen_ink(rgb, box, min_share=0.004):
    """True when the cell holds any pen stroke - also a small / faint one (a sign, initials). Borders are cut off,
    the watermark's tiny halftone dots are dropped (pen_array keeps only connected strokes)."""
    if rgb is None or not box:
        return False
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = (int(box[0] * w / 1000), int(box[1] * h / 1000), int(box[2] * w / 1000), int(box[3] * h / 1000))
    cut = max(2, int(0.08 * min(x1 - x0, y1 - y0)))
    cell = rgb[y0 + cut:y1 - cut, x0 + cut:x1 - cut]
    if cell.size == 0 or cell.shape[0] < 4 or cell.shape[1] < 4:
        return False
    return float((pen_array(cell) == 0).mean()) >= min_share


def strip_grey(rgb, box, lines):
    """Box is a full-width row strip (the exact cell was not found): split it at the printed vertical table lines,
    leave out the first part (the row label) and call it grey only when every remaining part is shaded."""
    if rgb is None or not box:
        return False
    x0, y0, x1, y1 = box
    yc = (y0 + y1) / 2
    xs = sorted({round(v[0]) for v in (lines or {}).get("v", []) if v[1] - 5 <= yc <= v[2] + 5 and x0 < v[0] < x1})
    # only between the table's own outer lines (page margins left out); [1:] = without the row label
    parts = [(a, b) for a, b in zip(xs, xs[1:]) if b - a >= 30][1:]
    return bool(parts) and all(cell_pixels(rgb, [a, y0, b, y1]) == "shaded" for a, b in parts)


def table_bands(titles, words):
    """Printed table titles -> {title: (y0, y1)}: from the title's OCR line down to the next found title (or the
    page end). The best-matching OCR line wins, so 'LOT-B: ...' is told apart from 'LOT-A: ...'."""
    lines = []                                                 # OCR words -> text lines (by vertical position)
    for t, b in sorted(words, key=lambda w: (w[1][1] + w[1][3]) / 2):
        yc = (b[1] + b[3]) / 2
        if lines and abs(yc - lines[-1]["y"]) <= 6:
            lines[-1]["w"].append((b[0], t))
        else:
            lines.append({"y": yc, "top": b[1], "w": [(b[0], t)]})
    lines = [(" ".join(t for _, t in sorted(ln["w"])), ln["top"]) for ln in lines]
    found = {}
    for title in {str(t or "") for t in titles if str(t or "").strip()}:
        want = _tok(title)[:8]
        best = None
        for text, y in lines:
            got = set(_tok(text))      # word tokens: OCR splits / doubles words, but 'a' vs 'b' in LOT-A / LOT-B stays
            if not got:
                continue
            s = sum(1 for t in want if t in got or (len(t) > 4 and any(
                difflib.SequenceMatcher(None, t, g).ratio() >= 0.85 for g in got))) / max(1, len(want))
            if s >= 0.6 and (best is None or s > best[0] + 0.001):
                best = (s, y)
        if best:
            found[title] = best[1]
    ys = sorted(set(found.values()))
    return {t: (y, next((v for v in ys if v > y + 5), 1000)) for t, y in found.items()}


def _jpeg(img):
    import base64
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return base64.b64encode(buf.tobytes()).decode()


def close_up(pdf_path, page_no, box, dpi=170, above=220, below=220):
    """Close-up around a place (0-1000 box): full page width, from `above` over to `below` under the box; the place
    marked with a red rectangle. -> (photo b64, pen-only b64)."""
    pg = pymupdf.open(pdf_path)[page_no - 1]
    W, H = pg.rect.width, pg.rect.height
    y0, y1 = max(0, box[1] - above), min(1000, box[3] + below)
    clip = pymupdf.Rect(0, H * y0 / 1000, W, H * y1 / 1000)
    pix = pg.get_pixmap(dpi=dpi, clip=clip)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    pen = pen_array(rgb)
    sx, sy = pix.width / 1000, pix.height / (y1 - y0)
    p0 = (int(box[0] * sx), int((box[1] - y0) * sy))
    p1 = (int(box[2] * sx), int((box[3] - y0) * sy))
    photo = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    pen = cv2.cvtColor(pen, cv2.COLOR_GRAY2BGR)
    for img in (photo, pen):
        cv2.rectangle(img, p0, p1, (0, 0, 255), 3)
    return _jpeg(photo), _jpeg(pen)


def pen_array(rgb):
    """RGB page image -> grey image with only the pen ink (black) and the printed table lines (light grey)."""
    rgb = rgb.astype(np.int16)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    # blue pen: blue well above red AND green (the watermark on grey shading is teal-grey: blue only a bit above green)
    ink = (b - r > 45) & (r < 140) & (b - g > 35)
    gray = (r + g + b) // 3
    dark = (gray < 110) & ~ink
    h, w = gray.shape
    # the watermark's halftone = many tiny separate dots; pen strokes are connected -> drop tiny blobs
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    min_area = max(6, int(w * h / 1_500_000 * 25))                    # ~25 px on a full page at 150 dpi
    keep = np.zeros(n, bool)
    keep[1:] = (stats[1:, cv2.CC_STAT_AREA] >= min_area) | \
               (np.maximum(stats[1:, cv2.CC_STAT_WIDTH], stats[1:, cv2.CC_STAT_HEIGHT]) >= 12)
    ink = keep[lab]
    hor = cv2.morphologyEx(dark.astype(np.uint8) * 255, cv2.MORPH_OPEN,
                           cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, w // 30), 1)))
    ver = cv2.morphologyEx(dark.astype(np.uint8) * 255, cv2.MORPH_OPEN,
                           cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 60))))
    out = np.full(gray.shape, 255, np.uint8)
    out[(hor > 0) | (ver > 0)] = 200                                 # printed grid: light grey
    out[cv2.dilate(ink.astype(np.uint8), np.ones((2, 2), np.uint8)) > 0] = 0   # pen: black, a bit thicker
    return out


def refine_strikes(pdf_path, page_no, strikes, dpi=100):
    """Claude often misjudges where a long diagonal strike line starts / ends. Measure it: find long straight pen
    lines on the pen-only image and stretch each reported diagonal to the full height of the pen line(s) it lies on
    (y_from / y_to in 0-1000). Lines Claude did not report are not added."""
    diag = [s for s in strikes if str(s.get("type") or "").lower() in ("diagonal", "z", "cross")
            and isinstance(s.get("y_from"), (int, float)) and isinstance(s.get("y_to"), (int, float))]
    if not diag:
        return
    pix = pymupdf.open(pdf_path)[page_no - 1].get_pixmap(dpi=dpi)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    ink = (pen_array(rgb) == 0).astype(np.uint8) * 255
    h, w = ink.shape
    segs = cv2.HoughLinesP(ink, 1, np.pi / 180, threshold=40, minLineLength=int(h * 0.06), maxLineGap=int(h * 0.02))
    if segs is None:
        return
    lines = []
    for x0, y0, x1, y1 in segs.reshape(-1, 4).tolist():
        if abs(y1 - y0) < 1:
            continue
        ang = np.degrees(np.arctan2(abs(y1 - y0), abs(x1 - x0)))
        if 15 <= ang <= 85:                                     # slanted pen stroke, not a table rule
            if y0 > y1:
                x0, y0, x1, y1 = x1, y1, x0, y0
            lines.append((x0 * 1000 / w, y0 * 1000 / h, x1 * 1000 / w, y1 * 1000 / h))
    for s in diag:
        lo, hi = min(s["y_from"], s["y_to"]), max(s["y_from"], s["y_to"])
        # pen lines overlapping the reported span, then any line that continues them (touches the grown span and
        # runs the same way), so a line broken by table borders counts as one
        group = [ln for ln in lines if ln[1] <= hi and ln[3] >= lo]
        if not group:
            continue
        slope = np.sign(sum((ln[2] - ln[0]) for ln in group))
        group = [ln for ln in group if np.sign(ln[2] - ln[0]) == slope]
        grown = True
        while grown and group:
            g0, g1 = min(ln[1] for ln in group), max(ln[3] for ln in group)
            more = [ln for ln in lines if ln not in group and np.sign(ln[2] - ln[0]) == slope
                    and ln[1] <= g1 + 25 and ln[3] >= g0 - 25]
            group += more
            grown = bool(more)
        if group:
            s["y_from"] = round(min(lo, min(ln[1] for ln in group)))
            s["y_to"] = round(max(hi, max(ln[3] for ln in group)))
            s["measured"] = True


def long_pen_lines(rgb, min_span=45):
    """Long straight pen strokes on the page (0-1000 coords) that run DOWN the page over several rows (vertical or
    slanted strike lines): vertical extent >= min_span (about 2-3 table rows). Handwritten values and signatures are
    never that tall, so these are strike lines."""
    if rgb is None:
        return []
    ink = (pen_array(rgb) == 0).astype(np.uint8) * 255
    h, w = ink.shape
    segs = cv2.HoughLinesP(ink, 1, np.pi / 180, threshold=30, minLineLength=int(h * min_span / 1000),
                           maxLineGap=int(h * 0.015))
    out = []
    for x0, y0, x1, y1 in ([] if segs is None else segs.reshape(-1, 4).tolist()):
        if abs(y1 - y0) * 1000 / h >= min_span:
            if y0 > y1:
                x0, y0, x1, y1 = x1, y1, x0, y0
            out.append((x0 * 1000 / w, y0 * 1000 / h, x1 * 1000 / w, y1 * 1000 / h))
    return out


def crossed_by_line(box, lines, pad=2):
    """A long pen line passes through the cell: at the cell's vertical middle the line is inside the cell's width."""
    if not box or not lines:
        return False
    x0, y0, x1, y1 = box
    yc = (y0 + y1) / 2
    for lx0, ly0, lx1, ly1 in lines:
        if not ly0 - pad <= yc <= ly1 + pad:
            continue
        x = lx0 if ly1 == ly0 else lx0 + (lx1 - lx0) * (yc - ly0) / (ly1 - ly0)
        if x0 + pad <= x <= x1 - pad:
            return True
    return False


BATCH_TOKEN = re.compile(r"^[A-Z]{1,3}\d{4,7}$")          # batch number shape, e.g. ZE30006, E309373


def batch_on_top(words, top=250):
    """A batch-number-like word (OCR) in the top part of the page (0-1000), inside or outside the header box."""
    return any(b[1] < top and BATCH_TOKEN.match(re.sub(r"[^A-Za-z0-9]", "", t).upper()) for t, b in words)


MANDATORY_CHECKS = ("no_ink", "no_print", "white", "no_line", "row_in_use")   # prompts/blank_check.txt rule M2


def beside_strike(p, strikes, slack=8, end_slack=200, long_line=200):
    """Strict mode: a strike line of the same table runs through the place's rows (in this or the next column) -
    the line may cover this cell too (one long line read as pieces, cut at a section heading) -> not sure."""
    y = p.get("near_y")
    if not isinstance(y, (int, float)):
        return False
    from rules_check import diagonal_span
    span = diagonal_span(strikes)
    if span and span[0] - slack <= y <= span[1] + slack:
        return True                                     # in a gap between pieces of one long strike line
    for s in strikes or []:                             # near the END of a long diagonal (a whole form struck): the
        lo, hi = s.get("y_from"), s.get("y_to")         # reader often sees the line start too low / stop too high
        if str(s.get("type") or "").lower() in ("diagonal", "z", "cross") and \
                isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and abs(hi - lo) >= long_line and \
                min(lo, hi) - end_slack <= y <= max(lo, hi) + end_slack:
            return True
    for s in strikes or []:
        lo, hi = s.get("y_from"), s.get("y_to")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and \
                min(lo, hi) - slack <= y <= max(lo, hi) + slack and \
                not (_part(s) and _part(p) and _part(s) != _part(p)) and \
                any(_same_table(t, p.get("table")) for t in list(s.get("tables") or []) + list(s.get("path") or [])):
            return True
    return False


def under_diagonal(box, lines, min_dx=100, min_dy=150):
    """A long DIAGONAL pen line (strike of a whole table / block) runs past the cell's rows: the cell's table part is
    struck even when the line does not touch this cell (it crosses the row in another column)."""
    if not box or not lines:
        return False
    yc = (box[1] + box[3]) / 2
    return any(abs(lx1 - lx0) >= min_dx and ly1 - ly0 >= min_dy and ly0 <= yc <= ly1 for lx0, ly0, lx1, ly1 in lines)


def printed_inside(box, words, min_letters=3):
    """Printed words (OCR) sit inside the cell, e.g. 'Complies / Does not comply', 'available' -> not an empty field."""
    if not box:
        return False
    return any(box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
               and len(re.sub(r"[^A-Za-z]", "", t)) >= min_letters for t, b in words)


def pen_image(pdf_path, page_no, dpi=130):
    """The page with ONLY the handwriting (dark blue / black pen) kept in black, the printed table lines kept in
    light grey for orientation, and everything else (print text, grey shading, light watermark) removed - so long
    thin strike lines stand out. -> base64 JPEG."""
    pix = pymupdf.open(pdf_path)[page_no - 1].get_pixmap(dpi=dpi)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    return _jpeg(pen_array(rgb))


def decide(p, strikes, note=False):
    """struck / blank / check - the user's P8 rules (listed places have nothing written inside their box)."""
    if p.get("strike_ids") or p.get("na_in_row") is True or note:
        return "struck"
    if str(p.get("confidence") or "").lower() == "low":
        return "check"
    return "blank"


class BlankChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        # llm = Claude decides the blanks (prompts/blank_decide.txt), Python only places the boxes
        # python = Claude reports places, Python applies strike / NA / note rules (prompts/blank_check.txt)
        self.mode = cfg.get("run", "blank_decide", fallback="python").strip().lower()
        name = "blank_decide.txt" if self.mode == "llm" else "blank_check.txt"
        self.prompt = (base_dir / cfg.get("paths", "prompts") / name).read_text(encoding="utf-8")
        self.effort = cfg.get("llm", "blank_effort", fallback="").strip() or None     # empty = [llm] effort
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}|{self.effort or ''}|v3-pen2".encode()).hexdigest()[:12]
        # close-up second look: one small call per candidate blank (the place cropped, red box drawn on it)
        self.closeup = cfg.getboolean("run", "blank_closeup", fallback=True)
        self.strict = cfg.getboolean("run", "blank_strict", fallback=True)      # blank only when 100 % sure
        self.end_slack = cfg.getint("run", "strike_end_slack", fallback=200)     # strict: near a long line's end
        cp = base_dir / cfg.get("paths", "prompts") / "blank_closeup.txt"
        self.closeup_prompt = cp.read_text(encoding="utf-8") if cp.exists() else ""
        self.closeup = self.closeup and bool(self.closeup_prompt)

    def look_closer(self, page, places):
        """Every place still decided 'blank' (with a box) gets a close-up look: Sonnet judges ONE red box on a crop
        (photo + pen-only), like a reviewer looking at one spot. Only 'empty' stays a blank; filled / struck / grey /
        printed / not a place drop it; unsure -> check by hand. Answers cached per page (prompt + box)."""
        todo = [p for p in places if p.get("decision") == "blank" and p.get("bbox")]
        if not todo:
            return
        cache = self.reader.cache_dir / f"p8c_{page:04d}.json"
        try:
            done = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        except ValueError:
            done = {}
        ck = hashlib.sha1(f"{self.reader.model}|{self.closeup_prompt}".encode()).hexdigest()[:10]
        for p in todo:
            what = " / ".join(str(x).strip() for x in (p.get("kind"), p.get("table"), p.get("label"), p.get("row"),
                                                        p.get("column")) if str(x or "").strip())
            k = f"{ck}|{[round(v) for v in p['bbox']]}|{what}"
            ans = done.get(k)
            if ans is None:
                try:
                    photo, pen = close_up(self.reader.pdf_path, page, p["bbox"], dpi=170, above=300, below=300)
                except Exception as e:
                    print(f"  ! close-up failed on page {page}: {e}")
                    continue
                ans = parse_json(self.reader.ask(
                    [("text", "Image 1 - close-up (place in the RED rectangle):"), photo,
                     ("text", "Image 2 - pen only:"), pen],
                    self.closeup_prompt.replace("{place}", what or "a box to fill"), 600, effort="low"))
                if not isinstance(ans, dict):
                    if self.strict:
                        p["decision"], p["check_why"] = "check", "close-up look gave no answer"
                    continue                                   # no answer: keep the first decision, try next run
                done[k] = ans
                cache.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            state = str(ans.get("state") or "").strip().lower()
            p["closeup"] = {"state": state, "seen": ans.get("seen", ""), "confidence": ans.get("confidence", "")}
            if state == "empty":
                if str(ans.get("confidence") or "").lower() != "high":
                    p["decision"], p["check_why"] = "check", "close-up look unsure"
            elif self.strict and state not in ("filled", "struck", "grey", "printed", "not_a_place"):
                p["decision"], p["check_why"] = "check", "close-up answer unclear"
            elif state in ("filled", "struck", "grey", "printed", "not_a_place"):
                p["decision"] = {"filled": "signed" if p.get("kind") == "sign" else "filled",
                                 "not_a_place": "printed"}.get(state, state)

    def check(self, rec):
        """-> {"places": [...listed places, decided, blanks with bbox...], "strikes": [...]}.
        Only Claude's raw answer is cached (per prompt); the Python decisions / boxes are redone every run."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p8_{page:04d}.json"
        old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        ans = old.get("answer") if old.get("key") == self.key else None
        if ans is None and old.get("key") == self.key and "places" in old:      # older cache format: reuse it
            ans = {"strikes": old.get("strikes") or [], "places": old["places"]}  # (old format)
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        if ans is None:
            pg = pymupdf.open(self.reader.pdf_path)[page - 1]
            W, H = pg.rect.width, pg.rect.height
            imgs = [("text", "Image 1 - the full page:"), self.reader.image(page, self.reader.image_dpi),
                    ("text", "Image 2 - ZOOM of the top half:"),
                    self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, 0, W, H * 0.55)),
                    ("text", "Image 3 - ZOOM of the bottom half:"),
                    self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, H * 0.45, W, H))]
            imgs += [("text", "Image 4 - PEN ONLY (handwriting in black, printed table lines in light grey):"),
                     pen_image(self.reader.pdf_path, page)]
            ans = parse_json(self.reader.ask(imgs, self.prompt, 16000, effort=self.effort))
            if ans is None:
                return {"places": [], "strikes": [], "error": "no answer"}    # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        ans = json.loads(json.dumps(ans))                                      # never touch the cache
        strikes = [s for s in ans.get("strikes") or [] if isinstance(s, dict)]
        # Claude reports the places (prompt); Python applies the rules (strike / NA in row / note) and places the box
        places, seen = [], set()
        llm = self.mode == "llm"
        for p in (ans.get("blanks") if llm else ans.get("places")) or []:
            if isinstance(p, dict) and _key(p) not in seen:
                seen.add(_key(p))
                places.append(p)
        # the table copy is the full row-by-row reading: every EMPTY cell in it is a place, also when Claude left it
        # out of "places" (the copy goes row by row, so it skips less)
        # only tables Claude itself listed places in: a form block copied as a 'table' gets made-up columns
        listed = {_key(q)[0] for q in places}
        # strict mode: only places Claude listed WITH its five mandatory checks count - no extra places from the copy
        for t in [] if (llm or self.strict) else ans.get("table_copy") or []:   # llm mode: Claude's list decides
            if not isinstance(t, dict) or _key({"table": t.get("table")})[0] not in listed:
                continue
            for r in t.get("rows") or []:
                cells = r.get("cells") if isinstance(r, dict) else None
                if not isinstance(cells, dict):
                    continue
                na = any(re.fullmatch(r"(?i)\s*(na|n/a|-+)\s*", str(v)) for v in cells.values())
                for col, v in cells.items():
                    if str(v).strip().upper() != "EMPTY":
                        continue
                    p = {"kind": "cell", "table": t.get("table") or "", "part": _part(t), "label": "",
                         "row": r.get("row") or "",
                         "row_no": r.get("row_no") or 0, "column": col, "outside_text": "", "strike_ids": [],
                         "na_in_row": na, "near_y": None, "confidence": "high", "from_copy": True,
                         "col_from_right": len(cells) - list(cells).index(col)}     # 1 = last column
                    if _key(p) not in seen and not any(
                            _key(q)[0] == _key(p)[0] and _part(q) == _part(p) and _key(q)[4] in (_key(p)[4], "")
                            and _row_name(q) in (_row_name(p), "") and (_row_name(q) or _key(q)[1] ==
                                                                         re.sub(r"[^a-z0-9]", "", _row_name(p)))
                            for q in places):
                        seen.add(_key(p))
                        places.append(p)
        # a group heading row ('7') followed by its sub-rows ('7 - (A) ...', '7 (B) ...') has no cells of its own
        heads = set()
        for t in ans.get("table_copy") or []:
            labels = [str(r.get("row") or "").strip() for r in (t.get("rows") or []) if isinstance(r, dict)] \
                if isinstance(t, dict) else []
            for lab in labels:
                if re.fullmatch(r"\d{1,3}", lab) and any(re.match(rf"{lab}\s*[-.(]\s*\S", o) for o in labels if o != lab):
                    heads.add((_key({"table": t.get("table")})[0], lab))
        places = [p for p in places if (_key(p)[0], str(p.get("row") or "").strip()) not in heads]
        # position of each row among the table's real rows (heading rows left out) - used to find a cell by
        # counting the column's printed row lines when its row label cannot be found on the page
        order = {}
        for t in ans.get("table_copy") or []:
            if not isinstance(t, dict):
                continue
            tk = _key({"table": t.get("table")})[0]
            labels = [str(r.get("row") or "").strip() for r in (t.get("rows") or []) if isinstance(r, dict)]
            real = [lab for lab in labels if (tk, lab) not in heads]
            for i, lab in enumerate(real, 1):
                if lab:                                  # rows without a printed label: their row_no counts
                    order.setdefault((tk, lab), i)
        for p in places:
            idx = order.get((_key(p)[0], str(p.get("row") or "").strip()))
            if idx:
                p["cell_idx"] = idx
        # the same row label printed several times in one table ('Start Time' in 3 drying blocks): which one it is
        for t in ans.get("table_copy") or []:
            if not isinstance(t, dict):
                continue
            seen_lab = {}
            for r in t.get("rows") or []:
                if not isinstance(r, dict):
                    continue
                lab = _row_name(r)
                seen_lab[lab] = seen_lab.get(lab, 0) + 1
                for p in places:
                    if _key(p)[0] == _key({"table": t.get("table")})[0] and \
                            _part(p) == _part(t) and p.get("row_no") == r.get("row_no") and _row_name(p) == lab:
                        p["dup_idx"] = seen_lab[lab]
            for p in places:                     # only labels that really repeat need the occurrence number
                if p.get("dup_idx") and seen_lab.get(_row_name(p), 0) < 2 and \
                        _key(p)[0] == _key({"table": t.get("table")})[0]:
                    p.pop("dup_idx")
        if not llm:
            try:
                refine_strikes(self.reader.pdf_path, page, strikes)
            except Exception as e:                                  # measuring is a help, never a blocker
                print(f"  ! strike measuring failed on page {page}: {e}")
            spread_strikes(places, strikes)
        notes = set() if llm else {_key(p)[0] for p in places if REF_NOTE.search(str(p.get("outside_text") or ""))}
        words, lines, rgb = self.layout(page) if places else ([], {"h": [], "v": []}, None)
        bands = self._bands = table_bands([p.get("table") for p in places], words)
        try:
            pen_lines = long_pen_lines(rgb) if places else []
        except Exception as e:                                  # measuring is a help, never a blocker
            print(f"  ! pen line measuring failed on page {page}: {e}")
            pen_lines = []
        for p in places:
            p["decision"] = decide(p, strikes, _key(p)[0] in notes and _key(p)[0] != "")
            if p["decision"] in ("blank", "check"):
                band = bands.get(str(p.get("table") or ""))
                p["table_y"] = band
                p["bbox"], p["box_from"] = self.locate(p, words, lines, band)
                sign_place = p.get("kind") == "sign" or SIGN_WORDS.search(
                    str(p.get("column") or "") if p.get("kind") == "cell" else str(p.get("label") or ""))
                # a data cell whose exact cell was not found (only a rough strip at near_y) or whose box sits on its own
                # printed column header is not a reliable blank: the grey / ink checks would measure the wrong spot
                # (note rows under a table, white space, header cells) -> check by hand, never an error
                if not sign_place and p["decision"] == "blank" and (
                        str(p.get("box_from") or "").startswith("near_y") or on_header(p, words)):
                    p["decision"], p["check_why"] = "check", "position of the cell not found exactly"
                # a sign place measured as a whole-row strip (its own cell was not found - e.g. the sign column is ONE
                # merged cell over several equipment rows, signed once): the strip is not that cell -> check by hand
                elif sign_place and p["decision"] == "blank" and p.get("bbox") and p["bbox"][2] - p["bbox"][0] >= 800:
                    p["decision"], p["check_why"] = "check", "sign cell not found exactly (whole-row strip)"
                # user rule: an empty GREY shaded cell is not a blank - checked on the pixels, the LLM is not steady
                # on grey; sign boxes are never skipped for grey
                own = str(p.get("column") or "") if p.get("kind") == "cell" else str(p.get("label") or "")
                strip = p.get("bbox") and p["bbox"][2] - p["bbox"][0] >= 800       # fallback: whole row width
                if p.get("kind") == "cell" and not SIGN_WORDS.search(own) and p.get("bbox") and (
                        strip_grey(rgb, p["bbox"], lines) if strip else cell_pixels(rgb, p["bbox"]) == "shaded"):
                    p["decision"] = "grey"
                # a long vertical / slanted pen line runs through the cell = struck off (the reader often misses it
                # or splits one long line into pieces)
                elif crossed_by_line(p.get("bbox"), pen_lines):
                    p["decision"], p["strike_from"] = "struck", "long pen line through the cell (measured)"
                # user rule: ANY pen mark in a sign box (small / faint stroke, initials, a squiggle) = signed - measured
                # on the exact cell only (found by OCR + table lines), never on a rough strip
                elif (p.get("kind") == "sign" or SIGN_WORDS.search(own)) and p.get("box_from") == "ocr+lines" \
                        and pen_ink(rgb, p["bbox"]):
                    p["decision"] = "signed"
                # (switched off 2026-11-29, user: the header 'Batch No.' box is judged on its own - a batch number
                #  written above the header does not fill it)
                # elif p["decision"] == "blank" and re.search(r"(?i)batch\s*(no|number)", f"{p.get('label')} {own}") \
                #         and batch_on_top(words):
                #     p["decision"] = "filled"
                # STRICT mode (user rule: report a blank only when 100 % sure) - every doubt drops the blank
                elif self.strict and p["decision"] == "blank":
                    if under_diagonal(p.get("bbox"), pen_lines):
                        p["decision"], p["strike_from"] = "struck", "long diagonal line across the table (measured)"
                    elif p.get("box_from") == "ocr+lines" and printed_inside(p["bbox"], words):
                        p["decision"] = "printed"
                    elif p.get("box_from") == "ocr+lines" and pen_ink(rgb, p["bbox"]):
                        p["decision"] = "filled"                    # a digit / text / stroke is in the cell
                    elif beside_strike(p, strikes, end_slack=self.end_slack):
                        p["decision"], p["check_why"] = "check", "a strike line runs through the same rows"
                    elif str(p.get("confidence") or "").lower() != "high" or p.get("box_from") != "ocr+lines":
                        p["decision"], p["check_why"] = "check", "not sure it is empty"
                    elif not all((p.get("checks") or {}).get(k) is True for k in MANDATORY_CHECKS
                                 if not (k == "white" and sign_place)):
                        p["decision"], p["check_why"] = "check", "mandatory checks not all passed"
        if self.closeup:
            self.look_closer(page, places)
        for p in places:
            p["row"] = clean_row(p.get("row"))                 # report shows the printed label only
        return {"key": self.key, "strikes": strikes, "places": places}

    # ------------------------------------------------------------ where is the place? (no LLM pixels)
    def layout(self, page_no):
        """OCR words [(text, box)] and printed table lines {'h': [(y, x0, x1)], 'v': [(x, y0, y1)]} in 0-1000."""
        pix = pymupdf.open(self.reader.pdf_path)[page_no - 1].get_pixmap(dpi=WORD_DPI)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape
        k = max(1.0, max(h, w) / 3500)             # ocr() shrinks very large images: scale its boxes back
        sx, sy = 1000 / w, 1000 / h
        words = []
        # plain + blurred (the blur removes the grey halftone of shaded header cells, so their words are found)
        for img in (gray, cv2.threshold(cv2.GaussianBlur(gray, (5, 5), 0), 140, 255, cv2.THRESH_BINARY)[1]):
            data = ocr(pytesseract.image_to_data, img, config="--psm 11", output_type=pytesseract.Output.DICT)
            words += [(t.strip(), [data["left"][i] * k * sx, data["top"][i] * k * sy, (data["left"][i] + data["width"][i]) * k * sx,
                                   (data["top"][i] + data["height"][i]) * k * sy])
                      for i, t in enumerate(data["text"]) if t.strip() and float(data["conf"][i]) >= 40]
        uniq = []                                  # the 2 passes find most words twice: keep one of each
        for t, b in words:
            if not any(t == t2 and abs(b[0] - b2[0]) < 6 and abs(b[1] - b2[1]) < 6 for t2, b2 in uniq):
                uniq.append((t, b))
        words = uniq
        # printed lines are dark grey / black (blue pen strokes are left out)
        dark = ((gray < 110) & (np.abs(rgb[..., 2].astype(int) - rgb[..., 0].astype(int)) < 40)).astype(np.uint8) * 255
        hor = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 30), 1)))
        ver = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 80))))
        hl = [((y + ch / 2) * sy, x * sx, (x + cw) * sx) for c in cv2.findContours(hor, cv2.RETR_EXTERNAL,
              cv2.CHAIN_APPROX_SIMPLE)[0] for x, y, cw, ch in [cv2.boundingRect(c)]]
        vl = [((x + cw / 2) * sx, y * sy, (y + ch) * sy) for c in cv2.findContours(ver, cv2.RETR_EXTERNAL,
              cv2.CHAIN_APPROX_SIMPLE)[0] for x, y, cw, ch in [cv2.boundingRect(c)]]
        return words, {"h": hl, "v": vl}, rgb

    @staticmethod
    def find(text, words, y_hint=None, span=90, above=False, every=False):
        """Box of the printed phrase (a run of OCR words on one line), the match nearest to y_hint.
        above=True: a column header - the nearest match ABOVE y_hint (headers sit at the top of the table)."""
        want = [t for t in _tok(text) if len(t) > 1 or t.isdigit()][:5]
        if not want:
            return None
        # the reader's near_y is only rough (can be 150+ off): search the whole page, use it to break ties
        cand = [(t, b) for t, b in words if not (above and y_hint is not None) or (b[1] + b[3]) / 2 <= y_hint + 15]
        found = []
        for i, (t, b) in enumerate(cand):
            got = _tok(t)
            if not got or difflib.SequenceMatcher(None, got[0], want[0]).ratio() < 0.8:
                continue
            box, n, last = list(b), 1, list(b)
            for _ in range(len(want)):                       # next word: right of the last one on the same line,
                nxt = None                                   # or at the start of the next line (2-line headers)
                for t2, b2 in cand:
                    if n >= len(want):
                        break
                    same = abs((b2[1] + b2[3]) / 2 - (last[1] + last[3]) / 2) <= 8 and last[2] - 2 < b2[0] <= last[2] + 60
                    below = 6 < (b2[1] + b2[3]) / 2 - (last[1] + last[3]) / 2 <= 24 and box[0] - 40 <= b2[0] <= box[2]
                    g2 = _tok(t2)
                    if (same or below) and g2 and difflib.SequenceMatcher(None, g2[0], want[n]).ratio() >= 0.8:
                        nxt = b2
                        break
                if nxt is None:
                    break
                box = [min(box[0], nxt[0]), min(box[1], nxt[1]), max(box[2], nxt[2]), max(box[3], nxt[3])]
                last, n = nxt, n + 1
            if n == len(want) or n >= 2:
                found.append((n, box))
        if not found:
            return None
        top = max(n for n, _ in found)                          # most words of the phrase matched first
        found = [b for n, b in found if n == top]
        if every:                                               # every match, top to bottom (one per line)
            out = []
            for b in sorted(found, key=lambda b: b[1]):
                if not out or b[1] - out[-1][1] > 6:
                    out.append(b)
            return out
        return min(found, key=lambda b: abs((b[1] + b[3]) / 2 - y_hint) if y_hint is not None else b[1])

    @staticmethod
    def split_x(vl, band=None):
        """x (0-1000) between two side-by-side tables: the printed vertical line nearest the page middle that runs
        through the table's rows; the middle itself when none is found."""
        y0, y1 = band if band else (0, 1000)
        near = [x for x, a, b in vl if 380 <= x <= 620 and b >= y0 and a <= y1 and b - a > 20]
        return min(near, key=lambda x: abs(x - 500)) if near else 500

    def grid_cell(self, row_text, col_text, words, lines, band=None, y_hint=None, row_box=None):
        """Cell of a table from the page image only: the row by its printed label (OCR), the column by comparing the
        OCR text inside each HEADER CELL (between two printed vertical lines) with the wanted header - so a header
        phrase OCR chained across two columns ('Left over Quantity' + 'Destroyed By') cannot pick the wrong one.
        -> ([x0, y0, x1, y1] in 0-1000, score 0-1) or (None, 0)."""
        words_in = [(t, b) for t, b in words if not band or band[0] - 5 <= (b[1] + b[3]) / 2 <= band[1]]
        want = _tok(col_text)                                   # one letter counts: 'Lot-A' vs 'Lot-B'
        # row_box: the row already found by the caller (e.g. by its '(I=' formula marker)
        row = row_box or (self.find(clean_row(row_text), words_in, y_hint) if clean_row(row_text) else None)
        if not row or not want:
            return None, 0
        yc = (row[1] + row[3]) / 2
        # printed vertical lines: segments at one x (a line broken by handwriting / a stamp) are one line
        groups = []
        for x, a, b in sorted(lines["v"]):
            if groups and x - groups[-1][0] <= 4:
                groups[-1][1].append((a, b))
            else:
                groups.append([x, [(a, b)]])

        def crosses(spans, y, gap=12):
            return any(a - gap <= y <= b + gap for a, b in spans)
        xs = [x for x, spans in groups if crosses(spans, yc)]

        def pick(reach):
            """Best column whose cells between 'reach' above the row and the row hold the wanted header words."""
            top = max(band[0] if band else 0, row[1] - reach)
            best, second = (0, None), 0
            for xa, xb in zip(xs, xs[1:]):
                if xb - xa < 12:
                    continue
                got = [t for w, b in words_in if xa < (b[0] + b[2]) / 2 < xb and top <= (b[1] + b[3]) / 2 < row[1] - 2
                       for t in _tok(w)]
                if not got:
                    continue
                hit = sum(1 for t in want if any(difflib.SequenceMatcher(None, t, g).ratio() >= 0.8 for g in got))
                extra = sum(1 for g in got if not any(difflib.SequenceMatcher(None, t, g).ratio() >= 0.8 for t in want))
                score = hit / len(want) - 0.05 * min(extra, 6)
                if score > best[0]:
                    best, second = (score, (xa, xb)), best[0]
                elif score > second:
                    second = score
            if best[1] is None or best[0] < 0.6 or best[0] - second < 0.15:  # not found / two columns look alike
                return None
            return best
        # header rows just above this row; a tall table ('Lot-A | Lot-B' printed once at its top, rows far below):
        # look up to the table top
        best = pick(160) or pick(700)
        if not best:
            return None, 0
        xa, xb = best[1]
        xc, xl = (xa + xb) / 2, (row[0] + row[2]) / 2
        # row lines through this column, and through the row label (rows run across the table); a tilted scan's
        # line pieces are moved to their height at this column
        slope = self.skew(lines["h"])
        ys = sorted({y + slope * (xc - (a + b) / 2) for y, a, b in lines["h"]
                     if a - 3 <= xc <= b + 3 or a - 3 <= xl <= b + 3})
        t = max([y for y in ys if y < yc - 1], default=None)
        b = min([y for y in ys if y > yc + 1], default=None)
        if t is None or b is None or b - t > 80 or t < row[1] - 30 or b > row[3] + 30:
            return None, 0
        return [xa, t, xb, b], best[0]

    def label_value(self, label, words, rgb, y_hint=None, reach=320):
        """'Total Quantity of polybag destroyed (B+C) = 46' (a printed label, '=', a handwritten value - no table):
        the box of the pen ink right after the label's '='. -> [x0, y0, x1, y1] in 0-1000, or None."""
        if rgb is None:
            return None
        lab = self.find(clean_row(label), words, y_hint)
        if not lab:
            return None
        yc, end, eq = (lab[1] + lab[3]) / 2, lab[2], False
        for t, b in sorted(words, key=lambda w: w[1][0]):        # rest of the printed label on the same line
            if b[0] >= end - 2 and b[0] - end <= 40 and abs((b[1] + b[3]) / 2 - yc) <= 8:
                # the '=' that ends the label ('(B+C) =', '(B+C)='), never one inside a formula ('(F=E-D)')
                end, eq = b[2], eq or t.strip().endswith("=")
                if eq:
                    break
        if not eq:
            return None                                          # not a 'label = value' line
        h, w = rgb.shape[:2]
        half = max(12, (lab[3] - lab[1]) * 1.2)                  # handwriting is taller than the print
        y0, y1 = max(0, yc - half), min(1000, yc + half)
        x0, x1 = end + 2, min(1000, end + reach)
        px = [int(y0 * h / 1000), int(y1 * h / 1000), int(x0 * w / 1000), int(x1 * w / 1000)]
        ink = pen_array(rgb[px[0]:px[1], px[2]:px[3]]) == 0
        if not ink.any():
            return None
        cols = np.flatnonzero(ink.any(axis=0))
        gap = int(40 * w / 1000)                                 # the value ends at a wide empty gap
        last = cols[0]
        for c in cols[1:]:
            if c - last > gap:
                break
            last = c
        rows = np.flatnonzero(ink[:, cols[0]:last + 1].any(axis=1))
        to_x = lambda c: (px[2] + c) * 1000 / w
        to_y = lambda r: (px[0] + r) * 1000 / h
        return [float(max(0, to_x(cols[0]) - 6)), float(max(0, to_y(rows[0]) - 4)), float(min(1000, to_x(last) + 6)),
                float(min(1000, to_y(rows[-1]) + 4))]                # plain floats: written to findings JSON

    @staticmethod
    def skew(hl):
        """Tilt of the scan (dy per dx, 0-1000 units) from pieces of the same printed row line: two pieces far
        apart at almost the same height. 0 when it cannot be measured."""
        mids = [((a + b) / 2, y) for y, a, b in hl if b - a >= 20]
        s = [(y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(mids) for x2, y2 in mids[i + 1:]
             if abs(x2 - x1) > 100 and abs(y2 - y1) < 8 and abs((y2 - y1) / (x2 - x1)) < 0.02]
        return float(np.median(s)) if len(s) >= 5 else 0.0

    def locate(self, p, words, lines, band=None):
        """Cell of row x column, or the empty space right of a field label. Falls back to a strip at near_y.
        band = (y0, y1) of the place's own table (from its printed title): row / label words are searched only
        there, so repeated tables (LOT-A / LOT-B / LOT-C) each get their own cell."""
        y_hint = p.get("near_y") if isinstance(p.get("near_y"), (int, float)) else None
        if band:
            words_in = [(t, b) for t, b in words if band[0] - 5 <= (b[1] + b[3]) / 2 <= band[1]]
            if y_hint is None or not band[0] - 5 <= y_hint <= band[1]:
                y_hint = (band[0] + band[1]) / 2
        else:
            words_in = words
        hl = sorted({round(y) for y, a, b in lines["h"]})
        hl = [y for i, y in enumerate(hl) if i == 0 or y - hl[i - 1] > 4]          # one line drawn thick = one
        vl = lines["v"]
        if _part(p):
            # one of two tables side by side: search only its own half (same column names exist in both halves)
            split = self.split_x(vl, band)
            mine = (lambda x: x < split) if _part(p) == "left" else (lambda x: x > split)
            words_in = [(t, b) for t, b in words_in if mine((b[0] + b[2]) / 2)]
            vl = [v for v in vl if mine(v[0]) or abs(v[0] - split) < 3]
            lines = {"h": [(y, max(a, split) if _part(p) == "right" else a, min(b, split) if _part(p) == "left" else b)
                           for y, a, b in lines["h"] if (a < split if _part(p) == "left" else b > split)],
                     "v": vl}

        def side(xc, yc):
            left = max([x for x, a, b in vl if x < xc - 2 and a - 3 <= yc <= b + 3], default=None)
            right = min([x for x, a, b in vl if x > xc + 2 and a - 3 <= yc <= b + 3], default=None)
            return left, right

        def rows_around(yc, xc=None):
            """Row lines above / below yc - only lines that run through column x (other columns have other rows)."""
            ys = hl if xc is None else [y for y, a, b in lines["h"] if a - 3 <= xc + 12 and b + 3 >= xc - 12]
            return max([y for y in ys if y < yc - 1], default=None), min([y for y in ys if y > yc + 1], default=None)

        rname = clean_row(p.get("row"))
        bare = bool(re.fullmatch(r"\d{1,3}", rname))     # row given only by its Sr. No. -> counted, not searched
        if bare:
            # row given only by its Sr. No. ('6'): the number printed in the table's FIRST column (left-most match),
            # never any other '6' on the page
            nums = [b for t, b in words_in if re.sub(r"[^0-9]", "", t) == rname and re.fullmatch(r"\W*\d{1,3}\W*", t)]
            row = None
            if nums:
                left = min(b[0] for b in nums)
                near = [b for b in nums if b[0] <= left + 25]
                row = min(near, key=lambda b: abs((b[1] + b[3]) / 2 - y_hint) if y_hint is not None else b[1])
        elif rname and isinstance(p.get("dup_idx"), int):
            # label printed several times in this table: the n-th one from the top
            hits = self.find(rname, words_in, y_hint, every=True) or []
            if len(hits) >= p["dup_idx"]:
                row = hits[p["dup_idx"] - 1]
            elif isinstance(p.get("near_y"), (int, float)):     # OCR missed that copy of the label: the reader's
                row = [0, p["near_y"] - 2, 0, p["near_y"] + 2]  # rough row position, never another copy's row
            else:
                row = None
        else:
            row = self.find(rname, words_in, y_hint) if rname else None
        lab = self.find(p.get("label"), words_in, y_hint) if p.get("label") else None
        if band and p.get("row") and not row and not lab:
            # repeated table whose row label OCR missed: same row in a copy of the table, shifted to this copy
            other = self.find(p.get("row"), words, None)
            src = next((b for b in getattr(self, "_bands", {}).values() if other and b != band
                        and b[0] - 5 <= (other[1] + other[3]) / 2 <= b[1]), None)
            if src:
                dy = band[0] - src[0]
                row = [other[0], other[1] + dy, other[2], other[3] + dy]
        ref = row or lab
        ry = (ref[1] + ref[3]) / 2 if ref else (band[1] if band else y_hint)    # no row label: header anywhere
        #                                                                          in the table (row_no counts)
        if bare and band:     # row counted from the header: take the header at the TOP of the table
            col = self.find(p.get("column"), words_in, band[0]) if p.get("column") else None
        else:
            col = self.find(p.get("column"), words_in, ry, above=True) if p.get("column") else None
        if col:
            xc = (col[0] + col[2]) / 2
            yc = None
            n = p.get("cell_idx") if isinstance(p.get("cell_idx"), int) else (
                p.get("row_no") if isinstance(p.get("row_no"), int) else 0)
            if ref and not bare:
                yc = ry
            elif n > 0:                          # row known only by number: count this column's printed row lines
                ys = sorted({round(y) for y, a, b in lines["h"] if a <= col[2] and b >= col[0] and y > (col[1] + col[3]) / 2
                             and (not band or y <= band[1] + 5)})
                below = [y for i, y in enumerate(ys) if i == 0 or y - ys[i - 1] > 4]   # row lines of THIS column
                if len(below) > n:
                    yc = (below[n - 1] + below[n]) / 2
            elif ref:
                yc = ry
            if yc is not None:
                (l, r), (t, b) = side(xc, yc), rows_around(yc, xc)
                if None not in (l, r, t, b):
                    return [l + 1, t + 1, r - 1, b - 1], "ocr+lines"
                return [col[0] - 5, yc - 8, col[2] + 5, yc + 8], "ocr"
        if ref and not col and isinstance(p.get("col_from_right"), int) and p["col_from_right"] > 0:
            # column header not readable by OCR (e.g. on grey): count the cell borders of this row from the right
            # (merged label cells are on the left, so counting from the right stays right)
            yc = ry
            # column borders of the whole table (cells of a row can be merged, so use every border in the table),
            # table width = its widest row line (the page frame lies outside it)
            y_lo, y_hi = band if band else (yc - 150, yc + 150)
            widest = max([(b - a, a, b) for y, a, b in lines["h"] if y_lo - 5 <= y <= y_hi and a <= ref[0] <= b],
                         default=(0, 0, 1000))
            xs = sorted(x for x, a, b in vl if b >= y_lo and a <= y_hi and widest[1] - 5 <= x <= widest[2] + 5)
            xs = [x for i, x in enumerate(xs) if i == 0 or x - xs[i - 1] > 8]
            k = p["col_from_right"]
            if len(xs) > k:
                (t, b) = rows_around(yc, (ref[0] + ref[2]) / 2)        # row borders along the printed row label
                if None not in (t, b):
                    return [xs[-k - 1] + 1, t + 1, xs[-k] - 1, b - 1], "ocr+lines"
        if lab:                                                                 # form field: space right of label
            yc = (lab[1] + lab[3]) / 2
            (l, r), (t, b) = side(lab[2] + 3, yc), rows_around(yc, lab[2] + 10)
            x0 = max(lab[2] + 2, l or 0)
            nxt = min([wb[0] for _, wb in words if wb[0] > lab[2] + 4 and abs((wb[1] + wb[3]) / 2 - yc) < 6],
                      default=1000)
            x1 = min(r or 1000, nxt - 2, x0 + 300)
            return [x0, (t + 1) if t is not None and yc - t < 30 else lab[1] - 3, max(x1, x0 + 30),
                    (b - 1) if b is not None and b - yc < 30 else lab[3] + 3], "ocr+lines" if r else "ocr"
        y = y_hint if y_hint is not None else 500
        # no label / cell found: fit the box to the drawn row at near_y (row lines above / below, table width),
        # never a strip across the whole page
        t, b = rows_around(y)
        if t is not None and b is not None and b - t < 60:
            spans = [(a, e) for yy, a, e in lines["h"] if abs(yy - t) < 4 or abs(yy - b) < 4]
            if spans:
                x0, x1 = min(a for a, _ in spans), max(e for _, e in spans)
                if x1 - x0 > 30:
                    return [x0 + 1, t + 1, x1 - 1, b - 1], "near_y+lines"
        return [20, max(0, y - 15), 980, min(1000, y + 15)], "near_y"


# ================================================================ P5 / P16: highlight box from the page image
SNAP_RULES = ("P1", "P5", "P16")
BATCH_LABEL = re.compile(r"(?i)^(batch|b\.?|lot|no\.?|no:|number|#|:|\.)$")


def _batch_box(code, words):
    """P1 mismatch: box of the written batch number (OCR word, look-alikes allowed) + its 'Batch No.' label just left
    of it on the same line. The top-most match: the header comes first. None when OCR does not see the number."""
    want = re.sub(r"[^A-Z0-9]", "", str(code).upper())
    if len(want) < 4:
        return None
    hits = []
    for t, b in words:
        got = re.sub(r"[^A-Z0-9]", "", t.upper())
        if len(got) >= 4 and (want in got or got in want and len(got) >= len(want) - 2
                              or difflib.SequenceMatcher(None, got, want).ratio() >= 0.85):
            hits.append(list(b))
    if not hits:
        return None
    box = min(hits, key=lambda b: (b[1], b[0]))
    mid = (box[1] + box[3]) / 2
    while True:                                         # walk left over 'Batch' 'No.' ':' on the same line
        left = [b for t, b in words if BATCH_LABEL.match(t.strip()) and abs((b[1] + b[3]) / 2 - mid) <= 10
                and box[0] - 60 <= b[2] <= box[0] + 2 and b[0] < box[0]]
        if not left:
            break
        b = max(left, key=lambda b: b[0])
        box = [b[0], min(box[1], b[1]), box[2], max(box[3], b[3])]
    return [box[0] - 4, box[1] - 4, box[2] + 4, box[3] + 4]
_NUM_ROW = re.compile(r"^\s*\d{1,3}(\.\d{1,3})*\s*$")


def _number_box(text, words, near):
    """Checkpoint number printed in the table's first column ('3.32'): left-most matches, the one nearest to near."""
    want = text.strip()
    hits = [b for t, b in words if re.sub(r"[^0-9.]", "", t).strip(".") == want]
    if not hits:
        return None
    left = min(b[0] for b in hits)
    hits = [b for b in hits if b[0] <= left + 25]
    return min(hits, key=lambda b: abs((b[1] + b[3]) / 2 - near) if near is not None else b[1])


def _row_lines(lines, min_len=100):
    """Printed row lines as (y, x0, x1, inked length): a scanned line comes in many short pieces at about one height
    (broken by stamps / the grey background) - pieces within 4 units of height are one line."""
    out = []
    for y, a, e in sorted(lines["h"]):
        if out and y - out[-1][0] <= 4:
            g = out[-1]
            out[-1] = (g[0], min(g[1], a), max(g[2], e), g[3] + (e - a))
        else:
            out.append((y, a, e, e - a))
    return [g for g in out if g[3] >= min_len]


def _row_box(lab, lines):
    """The table row holding the printed text lab: the row lines just above / below its middle (handwriting makes
    the text taller than the row, so never its edges), from the cell border left of the text to the row's right end
    (so the label and the place signed / written right of it)."""
    yc = (lab[1] + lab[3]) / 2
    rows = _row_lines(lines)
    top = max([g for g in rows if g[0] < yc - 1], default=None, key=lambda g: g[0])
    bot = min([g for g in rows if g[0] > yc + 1], default=None, key=lambda g: g[0])
    if top is None or bot is None or bot[0] - top[0] > 120:
        return None
    left = max([x for x, a, e in lines["v"] if x < lab[0] + 2 and a - 3 <= yc <= e + 3], default=None)
    right = max(top[2], bot[2])
    if left is None or right - left < 30:
        return None
    return [left + 1, top[0] + 1, right - 1, bot[0] - 1]


def _has_ink(rgb, words, box, min_px=250):
    """Handwriting inside box (0-1000): dark pixels that are neither printed words (OCR, print is short - a tall
    'word' is handwriting OCR misread) nor printed table lines. Pen colour does not help: dark-blue pens look black
    and print on the blue watermark looks blue."""
    if rgb is None:
        return True
    h, w = rgb.shape[:2]
    y0, y1, x0, x1 = int(box[1] * h / 1000), int(box[3] * h / 1000), int(box[0] * w / 1000), int(box[2] * w / 1000)
    if y1 - y0 < 3 or x1 - x0 < 3:
        return False
    dark = (cv2.cvtColor(np.ascontiguousarray(rgb[y0:y1, x0:x1]), cv2.COLOR_RGB2GRAY) < 140).astype(np.uint8)
    hh, ww = dark.shape
    ruled = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, ww // 8), 1))) |         cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, hh // 2))))
    dark[ruled > 0] = 0
    for _, b in words:
        if b[3] - b[1] <= 18:
            a0, a1 = int(b[1] * h / 1000) - y0 - 3, int(b[3] * h / 1000) - y0 + 3
            c0, c1 = int(b[0] * w / 1000) - x0 - 3, int(b[2] * w / 1000) - x0 + 3
            dark[max(0, a0):max(0, a1), max(0, c0):max(0, c1)] = 0
    return int(dark.sum()) >= min_px


def _sign_cell(lab, box, lines, rgb, words):
    """A signature with its caption printed BELOW it ('Checked By (Quality Assurance)' under the sign): no ink right of
    the caption -> the caption's cell plus the row above it, when the signature is there."""
    if _has_ink(rgb, words, [lab[2] + 3, box[1], box[2], box[3]]):
        return box                                            # 'Released By | signature': signed in the same row
    yc, xc = (lab[1] + lab[3]) / 2, (lab[0] + lab[2]) / 2
    left = max([x for x, a, e in lines["v"] if x < lab[0] + 2 and a - 3 <= yc <= e + 3], default=None)
    right = min([x for x, a, e in lines["v"] if x > lab[2] - 2 and a - 3 <= yc <= e + 3], default=None)
    above = max([g[0] for g in _row_lines(lines) if g[0] < box[1] - 6], default=None)
    if None in (left, right, above) or box[1] - above > 150:
        return box
    cell = [left + 1, above + 1, right - 1, box[3]]
    return cell if _has_ink(rgb, words, [cell[0], cell[1], cell[2], box[1]]) else box


def _snap_one(bc, hint, words, lines, near, rgb=None, signed=False):
    label, row = str(hint.get("label") or "").strip(), str(hint.get("row") or "").strip()
    numeric = bool(_NUM_ROW.match(row))
    if label and row and not numeric and _tok(label) != _tok(row):
        box, _ = bc.grid_cell(row, label, words, lines, None, near)      # table: row label x column header
        if box:
            return box
    if row:
        lab = _number_box(row, words, near) if numeric else bc.find(clean_row(row), words, near)
        box = _row_box(lab, lines) if lab else None
        if box:
            return _sign_cell(lab, box, lines, rgb, words) if signed and not numeric else box
    if label:
        lab = bc.find(clean_row(label), words, near)
        box = _row_box(lab, lines) if lab else None
        # with a row given the label is a column header: its row is the header, not the signed row - only when it is
        # the reader's own row
        if box and (not row or near is None or abs((box[1] + box[3]) / 2 - near) <= 40):
            return _sign_cell(lab, box, lines, rgb, words) if signed else box
    return None


def snap_findings(reader, findings):
    """P5 / P16 boxes from the page image: the reader's own box is often a row off. The printed row / label (OCR)
    and the table lines give the exact row or cell; nothing found -> the reader's box stays."""
    todo = {}
    for f in findings:
        if f.get("rule_id") in SNAP_RULES and f.get("locate") and isinstance(f.get("page"), int):
            todo.setdefault(f["page"], []).append(f)
    if not todo:
        return 0
    bc = BlankChecker.__new__(BlankChecker)
    bc.reader = reader
    done = 0
    for page, fs in todo.items():
        try:
            words, lines, rgb = bc.layout(page)
        except Exception as e:                                          # placing is a help, never a blocker
            print(f"  ! P5/P16 box placing failed on page {page}: {e}")
            continue
        for f in fs:
            b = f.get("bbox")
            near = (b[1] + b[3]) / 2 if b else None
            try:
                if f["locate"].get("batch"):                             # P1: the wrong batch number itself
                    box = _batch_box(f["locate"]["batch"], words)
                else:   # P5 is about a signature that is there: the box must hold its ink
                    box = _snap_one(bc, f["locate"], words, lines, near, rgb, f["rule_id"] == "P5")
            except Exception:
                box = None
            if box:
                f["bbox"], f["box_from"] = [round(float(v), 1) for v in box], "ocr+lines"
                done += 1
    return done
