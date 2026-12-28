"""The name or initials written in every sign cell: one small Qwen question per page. rules/attendance.py finds the person by it (P5).
Saved in sign_names.json."""
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from step2_read.clean import DATE
from step2_read.images import _jpg

VERSION = "1"
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "confirm" / "sign_names.txt"
PER_PICTURE = 16


def signed_cells(read):
    """Cells the first reading calls signed and dated: 's 05/11/31' -> [box]."""
    return [n["box"] for n in read.get("N", []) if re.match(r"s\b", n["value"].strip()) and DATE.search(n["value"])]


def one_page(qwen, pdf, r, read):
    from step3_store.merge import picture
    from step4_confirm.second_look import _frame, _lines, _sheet, _tile
    t, boxes = time.time(), signed_cells(read)
    if not boxes:
        return {"names": [], "seconds": 0}
    im = picture(pdf, r)
    tiles = [_tile(_frame(im, b, 8, 7), n, 150, 700) for n, b in enumerate(boxes, 1)]
    sheets = [_jpg(_sheet(tiles[i:i + PER_PICTURE])) for i in range(0, len(tiles), PER_PICTURE)]
    numbers = range(1, len(boxes) + 1)
    answer, _, _ = qwen.ask(sheets, PROMPT.read_text(encoding="utf-8").replace("{numbers}", ", ".join(map(str, numbers))), 1500)
    names = {n: DATE.sub("", v).strip(" -") for n, v in _lines(answer, set(numbers)).items()}
    return {"names": [[boxes[n - 1], v] for n, v in names.items() if re.search("[A-Za-z]", v)], "asked": len(boxes), "seconds": round(time.time() - t, 1)}


def run(pdf, step1, step2, cache_dir, at_once=8, progress=print):
    """-> {page: [[box, name], ...]}"""
    from step2_read.run import Qwen
    file = Path(cache_dir) / "sign_names.json"
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    full = [p for p, r in step2.items() if r["mode"] == "full" and r.get("read")]
    keys = {p: hashlib.sha1(f"{VERSION}|{PROMPT.read_text(encoding='utf-8')}|{signed_cells(step2[p]['read'])}".encode()).hexdigest()[:12] for p in full}
    todo = [p for p in full if saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        qwen, t = Qwen(), time.time()

        def one(p):
            try:
                return p, {"key": keys[p], **one_page(qwen, pdf, step1[p], step2[p]["read"])}
            except Exception as e:                           # not saved: asked again next time
                print(f"  ! page {p}: sign names not read: {type(e).__name__}: {e}"[:200])
                return p, None
        with ThreadPoolExecutor(at_once) as pool:
            saved.update({str(p): v for p, v in pool.map(one, todo) if v})
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Sign names: {len(todo)} page(s) in {time.time() - t:.0f}s")
    return {p: saved.get(str(p), {}).get("names", []) for p in full}
