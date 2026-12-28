"""Printed headings that OCR read badly (shaded cells, watermark): one small Qwen question per page. The rules need them: the limit of a
column (P6), who has to sign (P2, P5). Saved in headings.json."""
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from step2_read import plan
from step2_read.images import _jpg

VERSION = "1"
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "confirm" / "headings.txt"
CHECK = re.compile(r"(?i)limit|\bN[ML][TI1]|temp|humid|\bRH\b|\bDP\b|pascal|°|pressure")
LONGEST, PER_PICTURE, MOST = 110, 20, 60


def badly_read(r, read):
    """Printed cells whose text OCR did not read for sure -> [box]."""
    entry = {tuple(n["box"]) for n in read.get("N", []) if n["value"] not in ("-", "")}
    out = []
    for c in r["cells"]:
        if c[3] <= plan.HEADER or tuple(c) in entry or c[2] - c[0] < 20 or c[3] - c[1] < 9:
            continue
        words = [(t, s) for t, b, s in r["words"] if c[0] <= (b[0] + b[2]) / 2 <= c[2] and c[1] <= (b[1] + b[3]) / 2 <= c[3]]
        text = " ".join(t for t, _ in words)
        if len(text) <= LONGEST and (not re.search("[A-Za-z]{3}", text) or np.mean([s for _, s in words]) < 88 or CHECK.search(text)):
            out.append(list(c))
    return out


def one_page(qwen, pdf, r, read):
    from step3_store.merge import picture
    from step4_confirm.second_look import _frame, _lines, _sheet, _tile
    t, ink = time.time(), {tuple(c): v[0] for c, v in zip(r["cells"], r["look"])}
    boxes = [b for b in badly_read(r, read) if ink[tuple(b)]][:MOST]
    if not boxes:
        return {"texts": [], "seconds": 0}
    im = picture(pdf, r)
    tiles = [_tile(_frame(im, b, 1, 1), n, min(190, max(70, 5 * (b[3] - b[1]))), 900) for n, b in enumerate(boxes, 1)]
    sheets = [_jpg(_sheet(tiles[i:i + PER_PICTURE])) for i in range(0, len(tiles), PER_PICTURE)]
    numbers = range(1, len(boxes) + 1)
    answer, _, _ = qwen.ask(sheets, PROMPT.read_text(encoding="utf-8").replace("{numbers}", ", ".join(map(str, numbers))), 3000)
    texts = _lines(answer, set(numbers))
    return {"texts": [[boxes[n - 1], v] for n, v in texts.items() if v.strip() != "-"], "asked": len(boxes), "seconds": round(time.time() - t, 1)}


def run(pdf, step1, step2, cache_dir, again=False, at_once=8, progress=print):
    """-> {page: [[box, printed text], ...]}"""
    from step2_read.run import Qwen
    file = Path(cache_dir) / "headings.json"
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    key = lambda p: hashlib.sha1(f"{VERSION}|{PROMPT.read_text(encoding='utf-8')}|{step2[p]['answer']}|{step1[p]['cells']}".encode()).hexdigest()[:12]
    full = [p for p, r in step2.items() if r["mode"] == "full" and r.get("read")]
    keys = {p: key(p) for p in full}
    todo = [p for p in full if again or saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        qwen, t = Qwen(), time.time()

        def one(p):
            try:
                return p, {"key": keys[p], **one_page(qwen, pdf, step1[p], step2[p]["read"])}
            except Exception as e:                           # not saved: asked again next time
                progress(f"  page {p}: headings failed: {type(e).__name__}: {e}"[:200])
                return p, None
        with ThreadPoolExecutor(at_once) as pool:
            saved.update({str(p): v for p, v in pool.map(one, todo) if v})
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Headings: {len(todo)} page(s) in {time.time() - t:.0f}s")
    return {p: saved.get(str(p), {}).get("texts", []) for p in full}
