"""P10 hold time - one focused look per page (prompts/hold_check.txt).
Claude only READS the hold time table; Python checks period <= standard period (rules_check.hold_time)."""
import hashlib
import json

import pymupdf

from page_reader import parse_json

ZOOM_DPI = 220


def _box(b):
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and \
            0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000 and b[3] - b[1] <= 150:
        return [max(0, b[0] - 5), max(0, b[1] - 5), min(1000, b[2] + 5), min(1000, b[3] + 5)]
    return None


class HoldChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "hold_check.txt").read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        """-> hold_times in the format rules_check.hold_time reads, or None (no answer)."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p10_{page:04d}.json"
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
            ans = parse_json(self.reader.ask(imgs, self.prompt, 3000))
            if not isinstance(ans, dict):
                return None                                       # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        return [{**h, "bbox": _box(h.get("value_box"))} for h in ans.get("hold_times") or [] if isinstance(h, dict)]
