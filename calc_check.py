"""P7 calculations - one focused look per page (prompts/calc_check.txt).

1. ONE Claude call per page: full page + zoom of the top half + zoom of the bottom half. Claude only READS: the
   numbers, each calculation's formula, its inputs (value + where read) and the written result.
2. Python DECIDES (rules_check.calculations): puts the values into the formula, computes, compares.
The calculations replace the ones from the general page read (rec["llm"]["calculations"]).
"""
import difflib
import hashlib
import re
import json

import pymupdf

from page_reader import parse_json

ZOOM_DPI = 220
BOX_HALF = 15          # fallback strip around near_y (0-1000) when the reader gives no result_box


def to_rule_calc(c):
    """calc_check answer -> the calculation format rules_check.calculations reads."""
    y = c.get("near_y")
    out = {**c, "row_label": str(c.get("label") or ""),
           "inputs": [{**i, "means": i.get("read_from") or "",
                       # a handwritten '00' / 'oo' read as '∞' or letters: zero
                       **({"value": "0"} if re.fullmatch(r"\s*[oO∞°]+\s*", str(i.get("value") or "")) else {})}
                      for i in c.get("inputs") or [] if isinstance(i, dict)],
           "label": " ".join(x for x in (str(c.get("label") or ""), f"({c['column']})" if c.get("column") else "")
                             if x).strip()}
    b = c.get("result_box")
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and \
            0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000 and b[3] - b[1] <= 150:
        out["bbox"] = [max(0, b[0] - 5), max(0, b[1] - 5), min(1000, b[2] + 5), min(1000, b[3] + 5)]
    elif isinstance(y, (int, float)):
        out["bbox"] = [0, max(0, y - BOX_HALF), 1000, min(1000, y + BOX_HALF)]
    return out


LOOKALIKE = {"I": "[I1l|!]", "O": "[O0]", "S": "[S5]", "Z": "[Z2]", "B": "[B8]"}


def _tok(text):
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def lines_between(lines, x_from, x_to, y):
    """Printed vertical table lines crossing height y between x_from and x_to (pieces at one x counted once)."""
    xs = sorted(x for x, a, b in (lines or {}).get("v", []) if x_from < x < x_to and a - 8 <= y <= b + 8)
    return sum(1 for i, x in enumerate(xs) if i == 0 or x - xs[i - 1] > 4)


def row_anchor(bc, label, result_name, words, near_y, lines=None, value_x=None, label_x=()):
    """The printed row label of a calculation on the page image -> its box (0-1000), or None.
    1. its formula marker ('(I=' of 'Addition Time (I= H-G)'): short, read well by OCR, and tells apart a label
       printed twice ('Addition Time (F=E-D)' / 'Addition Time (I=H-G)')
    2. the label words; when the copy found is far from the reader's row (a flow-chart box 'Total Granulation Time'
       beside the table, the real label's first word not read), the label without its first word.
    label_x: left edges of row labels already found on this page (the stage column of the table).
    -> (box, how): how = 'mark' / 'whole' (all label words read there) / 'part' / 'word', box None = not found."""
    name = re.sub(r"[^A-Za-z]", "", str(result_name or "")).upper()
    if name and len(name) <= 2 and re.search(rf"\(\s*{re.escape(name)}\s*=", str(label or ""), re.I):
        letter = "".join(LOOKALIKE.get(ch, re.escape(ch)) for ch in name)
        marks = [b for t, b in words if re.match(rf"^\(?\s*{letter}\s*=", t)]
        if marks:
            return min(marks, key=lambda b: abs((b[1] + b[3]) / 2 - (near_y if near_y is not None else 500))), "mark"
    # 'Drying 40 Minutes (A) – Total Drying Time' = group cell – row: the row is the last part (the group cell is
    # tall, spans several rows - its middle row, e.g. 'Bed Temp.', is not the result's row)
    row_txt = re.split(r"\s+[–—-]\s+", str(label or ""))[-1]
    text = re.sub(r"\([^)]*\)", "", row_txt).strip()                   # 'Total Granulation Time'
    def beside(b):              # a row label sits in the cell next to the value columns, not across the page
        return value_x is None or (b[2] < value_x and value_x - b[2] <= 300
                                   and lines_between(lines, b[2], value_x, (b[1] + b[3]) / 2) <= 2)
    hit = bc.find(text, words, near_y) if text else None
    def whole(b):               # every label word read inside the found box (not 'Drying Time' for 'Total Drying Time')
        got = [g for t, bb in words if bb[0] >= b[0] - 3 and bb[2] <= b[2] + 3 and bb[1] >= b[1] - 3 and bb[3] <= b[3] + 3
               for g in _tok(t)]
        return all(any(difflib.SequenceMatcher(None, w, g).ratio() >= 0.8 for g in got) for w in _tok(text))
    hit = hit if hit and (whole(hit) or beside(hit)) else None
    far = lambda h: near_y is not None and abs((h[1] + h[3]) / 2 - near_y) > 120
    if (not hit or far(hit)) and len(text.split()) > 2:
        # a flow-chart box with the same words beside the table, or the label's first word not read
        alt = bc.find(" ".join(text.split()[1:]), words, near_y)
        if alt and beside(alt) and (not hit or abs((alt[1] + alt[3]) / 2 - near_y) < abs((hit[1] + hit[3]) / 2 - near_y)):
            hit = alt
    if near_y is None or (hit and not far(hit)):
        return hit, ("whole" if hit and whole(hit) else "part")
    # OCR read only one word of the row label ('Dry' of 'Total Drying Time', 'Total' not read): accepted close to
    # the reader's row and only in the cell next to the value columns (at most 2 table lines between it and the
    # value) - never a word of a flow-chart box at the left of the page. Nothing found -> no box (never a far guess
    # on another row, e.g. the same label of another drying stage).
    def in_stage_col(b):        # left-aligned with the row labels already found ('Cooking' = handwritten 'Coating')
        return any(abs(b[0] - x) <= 12 for x in label_x)

    def same_word(tok, w, b):
        r = difflib.SequenceMatcher(None, tok, w).ratio()
        return r >= 0.8 or (len(tok) >= 3 and w.startswith(tok)) or (r >= 0.7 and tok[:2] == w[:2] and in_stage_col(b))
    for w in sorted({t for t in re.findall(r"[a-z]{4,}", text.lower())}, key=len, reverse=True):
        near = [b for t, b in words if abs((b[1] + b[3]) / 2 - near_y) <= 40 and _tok(t) and same_word(_tok(t)[0], w, b)
                and (beside(b) or in_stage_col(b))]
        if near:
            return min(near, key=lambda b: abs((b[1] + b[3]) / 2 - near_y)), "word"
    return None, ""


def next_row(lines, row_box):
    """The table row just below row_box, from the printed horizontal lines through the row label -> box or None."""
    xl, yc = (row_box[0] + row_box[2]) / 2, (row_box[1] + row_box[3]) / 2
    ys = sorted({round(y, 1) for y, a, b in (lines or {}).get("h", []) if a - 3 <= xl <= b + 3})
    below = [y for y in ys if y > yc + 1]
    if len(below) < 2 or below[1] - below[0] > 80 or below[0] - yc > 60:
        return None
    return [row_box[0], below[0] + 2, row_box[2], below[1] - 2]


class CalcChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "calc_check.txt").read_text(encoding="utf-8")
        self.effort = cfg.get("llm", "calc_effort", fallback="").strip() or None      # empty = [llm] effort
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}|{self.effort or ''}|v1".encode()).hexdigest()[:12]

    def check(self, rec):
        """-> list of calculations (rules_check format). Only Claude's raw answer is cached (per prompt)."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p7_{page:04d}.json"
        old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        ans = old.get("answer") if old.get("key") == self.key else None
        if ans is None:
            pg = pymupdf.open(self.reader.pdf_path)[page - 1]
            W, H = pg.rect.width, pg.rect.height
            imgs = [("text", "Image 1 - the full page:"), self.reader.image(page, self.reader.image_dpi),
                    ("text", "Image 2 - ZOOM of the top half:"),
                    self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, 0, W, H * 0.55)),
                    ("text", "Image 3 - ZOOM of the bottom half:"),
                    self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, H * 0.45, W, H))]
            ans = parse_json(self.reader.ask(imgs, self.prompt, 16000, effort=self.effort))
            if ans is None:
                return None                                        # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        calcs = [to_rule_calc(c) for c in ans.get("calculations") or [] if isinstance(c, dict)]
        self.place(page, calcs)
        return calcs

    def place(self, page, calcs):
        """Box of each written result from OCR words + printed table lines (row label x lot column), like the
        blank check - Claude's own pixel box (result_box) often lands one row off, so it is only the fallback."""
        if not calcs:
            return
        try:
            from blank_check import BlankChecker, table_bands
            bc = BlankChecker.__new__(BlankChecker)
            bc.reader = self.reader
            words, lines, rgb = bc.layout(page)
            bc._bands = table_bands([c.get("table") for c in calcs], words)
        except Exception as e:                                  # placing is a help, never a blocker
            print(f"  ! calc box placing failed on page {page}: {e}")
            return
        def setup(c):
            p = {"kind": "cell", "table": c.get("table") or "", "part": c.get("part") or "",
                 "row": c.get("row_label") or str(c.get("label") or "").split(f"({c.get('column')})")[0].strip(),
                 "column": c.get("column") or "", "near_y": c.get("near_y")}
            if p["part"] == "full":
                p["part"] = ""
            band = bc._bands.get(p["table"])
            ws = [(t, b) for t, b in words if not band or band[0] - 5 <= (b[1] + b[3]) / 2 <= band[1]]
            rb = c.get("result_box")
            value_x = rb[0] if isinstance(rb, list) and len(rb) == 4 and isinstance(rb[0], (int, float)) else None
            return p, band, ws, value_x
        # pass 1: rows found from the reader's rough height; the rows found by their marker / every label word tell
        # how far off the reader's heights are on this page (often a steady shift of 2-3 rows)
        first = []
        for c in calcs:
            p, band, ws, value_x = setup(c)
            first.append(row_anchor(bc, p["row"], c.get("result_name"), ws, c.get("near_y"), lines, value_x))
        sure = [(b, c.get("near_y")) for (b, how), c in zip(first, calcs)
                if b and how in ("mark", "whole") and isinstance(c.get("near_y"), (int, float))]
        shifts = sorted((b[1] + b[3]) / 2 - y for b, y in sure)
        shift = shifts[len(shifts) // 2] if len(shifts) >= 3 else 0
        label_x = [b[0] for b, how in first if b and how == "whole"]
        prev = None                                     # (row text, row box) of the calculation just above
        for c, (row_box, how) in zip(calcs, first):
            p, band, ws, value_x = setup(c)
            row_y = c.get("near_y")                     # where to look for the row label (reader's rough guess)
            if abs(shift) > 15 and row_y is not None:   # pass 2: again from the corrected height
                row_y = row_y + shift
                row_box, how = row_anchor(bc, p["row"], c.get("result_name"), ws, row_y, lines, value_x, label_x)
            stage = re.sub(r"\([^)]*\)", "", re.split(r"\s+[–—-]\s+", p["row"])[-1]).strip().lower()
            y0 = c.get("near_y")
            if not row_box and prev and prev[0] == stage and isinstance(y0, (int, float)) and \
                    isinstance(prev[2], (int, float)) and 0 < y0 - prev[2] <= 45:
                row_box = next_row(lines, prev[1])      # 'Coating (Lot-B)', 'Coating (Lot-C)': the next table row
            prev = (stage, row_box, y0) if row_box else None
            if row_box:
                row_y = (row_box[1] + row_box[3]) / 2
            # 1. header-cell match, both ways round: lots as columns (row = label) or stages as rows
            #    (row = 'Dispensing', column = 'Quantity Destroyed (B+C)') - the better match wins
            got = []
            for r_txt, c_txt in ((p["row"], p["column"]), (p["column"], p["row"])):
                if not row_box:
                    continue                            # row label not found near the reader's row: no guess
                try:
                    box, score = bc.grid_cell(r_txt, c_txt, words, lines, band, row_y,
                                              row_box if r_txt == p["row"] else None)
                except Exception:
                    box, score = None, 0
                if box:
                    got.append((score, box))
            if got:
                c["bbox"], c["box_from"] = [round(v, 1) for v in max(got)[1]], "ocr+lines"
                continue
            # 2. no table: 'printed label = handwritten value' line - the pen ink right after the '='
            try:
                box = bc.label_value(p["row"], words, rgb, row_y)
            except Exception:
                box = None
            if box:
                c["bbox"], c["box_from"] = [round(v, 1) for v in box], "ocr+ink"
                continue
            # 3. the blank check's locator; only a cell bounded by printed lines counts as exact
            try:
                box, how = bc.locate(p, words, lines, band)
            except Exception:
                continue
            if how in ("ocr+lines", "ocr") and box:
                c["bbox"], c["box_from"] = [round(v, 1) for v in box], how
