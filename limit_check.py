"""P6 parameters within limit - one focused look per page (prompts/limit_check.txt).
Claude only READS each printed limit and each written value; Python compares (rules_check.parameters_in_limit).
A time parameter with Start / End times gets one more reading: the real duration End - Start."""
import hashlib
import json
import re

import pymupdf

from page_reader import parse_json
from rules_check import clock_minutes, time_unit

ZOOM_DPI = 220


def _box(b):
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and \
            0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000 and b[3] - b[1] <= 150:
        return [max(0, b[0] - 5), max(0, b[1] - 5), min(1000, b[2] + 5), min(1000, b[3] + 5)]
    return None


LIMIT_WORD = re.compile(r"(?i)limit|nmt|nlt|not\s*(more|less)|target|max|min|±|\+/-|approx|standard|"
                        r"\d\s*(-|to)\s*-?\d")
TEMP = re.compile(r"°|\bdeg|\bc\b|celsius|temp", re.I)
OTHER = re.compile(r"(?i)cfm|rpm|pa(scal)?\b|kg|mg|%|min|sec|hour|hrs?\b|day|amp|\ba\b")


def plausible(r):
    """Python guard against a value paired with a limit that is not its own (the reader's typical mistake)."""
    lim, val, name = (str(r.get(k) or "") for k in ("limit", "value", "name"))
    if not LIMIT_WORD.search(lim):
        return False                                    # bare number ('15.00', '138.00 Kg'): a value, not a limit
    if clock_minutes(val) is not None and time_unit(lim):
        return False                                    # clock time (18:36) vs a duration limit: no relation
    v_temp = bool(TEMP.search(f"{val} {r.get('unit') or ''} {name}"))
    l_temp = bool(TEMP.search(lim)) and not OTHER.search(re.sub(r"(?i)°\s*c", "", lim))
    if l_temp and not v_temp:
        return False                                    # temperature limit on a flow / speed / weight / time
    return True


def to_readings(ans):
    out = []
    for r in ans.get("readings") or []:
        if not isinstance(r, dict) or not str(r.get("limit") or "").strip() or not plausible(r):
            continue
        r = {**r, "bbox": _box(r.get("value_box"))}
        out.append(r)
        s, e = clock_minutes(r.get("start")), clock_minutes(r.get("end"))
        unit = time_unit(r.get("limit"))                          # minutes per unit of the limit (None = not time)
        if s is not None and e is not None and unit:
            mins = (e - s) % 1440
            out.append({**r, "name": f"{r.get('name')} (End - Start)",
                        "value": f"{mins / unit:g}", "unit": "",
                        "evidence_note": f"Start {r.get('start')} - End {r.get('end')} = {mins} min"})
    return out


class LimitChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "limit_check.txt").read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        """-> readings in the format rules_check.parameters_in_limit reads, or None (no answer)."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p6_{page:04d}.json"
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
            ans = parse_json(self.reader.ask(imgs, self.prompt, 8000))
            if not isinstance(ans, dict):
                return None                                       # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        return to_readings(ans)
