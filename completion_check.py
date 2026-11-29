"""P3 date of completion - one focused look at the BMR first / last page (prompts/completion_check.txt).
Claude only REPORTS the page numbers and dates; Python compares them (rules_check.completion_date / completion_end)."""
import hashlib
import json

import pymupdf

from page_reader import parse_json

ZOOM_DPI = 220


class CompletionChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "completion_check.txt").read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p3_{page:04d}.json"
        if cache.exists():
            old = json.loads(cache.read_text(encoding="utf-8"))
            if old.get("key") == self.key:
                return old["answer"]
        pg = pymupdf.open(self.reader.pdf_path)[page - 1]
        W, H = pg.rect.width, pg.rect.height
        imgs = [("text", "Image 1 - the full page:"), self.reader.image(page, self.reader.image_dpi),
                ("text", "Image 2 - ZOOM of the top half:"),
                self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, 0, W, H * 0.55)),
                ("text", "Image 3 - ZOOM of the bottom half:"),
                self.reader.image(page, ZOOM_DPI, pymupdf.Rect(0, H * 0.45, W, H))]
        ans = parse_json(self.reader.ask(imgs, self.prompt, 3000))
        if not isinstance(ans, dict):
            return None                                     # not cached: tried again next run
        cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        return ans
