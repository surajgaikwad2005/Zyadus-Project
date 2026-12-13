"""P15 - header / footer of every page (prompts/page_header.txt): is it a BMR page, BMR no., 'Page X of Y' in the
header and in the footer. Only the two strips are sent (cheap). Python counts the BMR pages (rules_check.all_pages)."""
import hashlib
import json

import pymupdf

from page_reader import parse_json

DPI = 200


class PageHeaderReader:
    def __init__(self, reader, base_dir, cfg, prompt="page_header.txt"):
        self.reader = reader                            # prompt: page_header.txt (BMR) | page_header_bpr.txt (BPR)
        self.prompt = (base_dir / cfg.get("paths", "prompts") / prompt).read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p15_{page:04d}.json"
        old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        if old.get("key") == self.key:
            return old["answer"]
        pg = pymupdf.open(self.reader.pdf_path)[page - 1]
        W, H = pg.rect.width, pg.rect.height
        imgs = [("text", "Image 1 - header strip:"), self.reader.image(page, DPI, pymupdf.Rect(0, 0, W, H * 0.2)),
                ("text", "Image 2 - footer strip:"), self.reader.image(page, DPI, pymupdf.Rect(0, H * 0.88, W, H))]
        ans = parse_json(self.reader.ask(imgs, self.prompt, 800))
        if not isinstance(ans, dict):
            return None                                       # not cached: tried again next run
        cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        return ans
