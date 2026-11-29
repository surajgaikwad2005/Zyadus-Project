"""P7 calculations - one focused look per page (prompts/calc_check.txt).

1. ONE Claude call per page: full page + zoom of the top half + zoom of the bottom half. Claude only READS: the
   numbers, each calculation's formula, its inputs (value + where read) and the written result.
2. Python DECIDES (rules_check.calculations): puts the values into the formula, computes, compares.
The calculations replace the ones from the general page read (rec["llm"]["calculations"]).
"""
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
           "inputs": [{**i, "means": i.get("read_from") or ""} for i in c.get("inputs") or [] if isinstance(i, dict)],
           "label": " ".join(x for x in (str(c.get("label") or ""), f"({c['column']})" if c.get("column") else "")
                             if x).strip()}
    b = c.get("result_box")
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and \
            0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000 and b[3] - b[1] <= 150:
        out["bbox"] = [max(0, b[0] - 5), max(0, b[1] - 5), min(1000, b[2] + 5), min(1000, b[3] + 5)]
    elif isinstance(y, (int, float)):
        out["bbox"] = [0, max(0, y - BOX_HALF), 1000, min(1000, y + BOX_HALF)]
    return out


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
            words, lines, _ = bc.layout(page)
            bc._bands = table_bands([c.get("table") for c in calcs], words)
        except Exception as e:                                  # placing is a help, never a blocker
            print(f"  ! calc box placing failed on page {page}: {e}")
            return
        for c in calcs:
            p = {"kind": "cell", "table": c.get("table") or "", "part": c.get("part") or "",
                 "row": c.get("row_label") or str(c.get("label") or "").split(f"({c.get('column')})")[0].strip(),
                 "column": c.get("column") or "", "near_y": c.get("near_y")}
            if p["part"] == "full":
                p["part"] = ""
            band = bc._bands.get(p["table"])
            name = re.sub(r"[^A-Za-z]", "", str(c.get("result_name") or ""))
            if p["row"] and name and len(name) <= 2:
                # same label printed twice ('Addition Time (F=E-D)' / 'Addition Time (I=H-G)'): the copy whose
                # printed letters start with this result's letter ('F=')
                ws = [(t, b) for t, b in words if not band or band[0] - 5 <= (b[1] + b[3]) / 2 <= band[1]]
                hits = bc.find(p["row"], ws, None, every=True) or []
                if len(hits) > 1:
                    for k, h in enumerate(hits, 1):
                        yc = (h[1] + h[3]) / 2
                        tail = "".join(t for t, b in sorted(ws, key=lambda w: w[1][0])
                                       if abs((b[1] + b[3]) / 2 - yc) <= 8 and h[2] - 2 <= b[0] <= h[2] + 120)
                        if re.search(rf"\(?{name}\s*=", tail):
                            p["dup_idx"] = k
                            break
            try:
                box, how = bc.locate(p, words, lines, band)
            except Exception:
                continue
            if how in ("ocr+lines", "ocr") and box:
                c["bbox"], c["box_from"] = [round(v, 1) for v in box], how
