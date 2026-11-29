"""P11 BMR side - one focused look at BMR pages that name an equipment ID (prompts/equip_step.txt).
Each equipment step (ID, recipe, start / end, speed, run time) is stored in memory; the machine printouts found on
any later page are matched to it by equipment ID (rules_check.printout_end)."""
import hashlib
import json
import re

import pymupdf

from page_reader import parse_json

ZOOM_DPI = 220
EQUIP_ID = re.compile(r"\b[A-Z]{2}\s*/\s*[A-Z]{2,4}\s*/\s*[A-Z0-9]{2,6}\s*/\s*\d{3,4}\s*/\s*\d{2,4}\b")


def has_equipment_id(rec):
    return bool(EQUIP_ID.search(str((rec.get("ocr") or {}).get("text") or "")))


class EquipStepReader:
    def __init__(self, reader, base_dir, cfg):
        self.reader = reader
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "equip_step.txt").read_text(encoding="utf-8")
        self.key = hashlib.sha1(f"{reader.model}|{self.prompt}".encode()).hexdigest()[:12]

    def check(self, rec):
        """-> list of equipment steps of this page, or None (no answer)."""
        page = rec["page_no"]
        cache = self.reader.cache_dir / f"p11_{page:04d}.json"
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
            ans = parse_json(self.reader.ask(imgs, self.prompt, 4000))
            if not isinstance(ans, dict):
                return None                                       # not cached: tried again next run
            cache.write_text(json.dumps({"key": self.key, "answer": ans}, ensure_ascii=False), encoding="utf-8")
        return [{**s, "page": page} for s in ans.get("equipment_steps") or []
                if isinstance(s, dict) and str(s.get("equipment_id") or "").strip()]
