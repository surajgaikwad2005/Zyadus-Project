"""P15 sequence - one focused look per BMR page (prompts/sequence_check.txt).
Claude lists every timed activity in printed order (step, lot, date, start, end); Python checks the sequence across
pages per lot (rules_check.sequence_events)."""
import hashlib
import json

import pymupdf

from page_reader import parse_json

ZOOM_DPI = 220


class SequenceChecker:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "sequence_check.txt").read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        """-> list of events of this page (printed order), or None (no answer)."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p15_{page:04d}.json"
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
            ans = parse_json(self.reader.ask(imgs, self.prompt, 5000))
            if not isinstance(ans, dict):
                return None                                       # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        ev = [e for e in ans.get("events") or [] if isinstance(e, dict)]
        return sorted(ev, key=lambda e: e.get("order") if isinstance(e.get("order"), (int, float)) else 0)
