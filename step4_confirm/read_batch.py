"""The batch number of an annexure (P17), read again from an enlarged cut-out: only on pages where the first reading is another number than the
one of this PDF. Qwen is not told what is expected. Saved in batch_no.json."""
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

VERSION = "1"
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "confirm" / "batch_no.txt"
CUTS = ((8, 14, 330, 34), (30, 26, 480, 60))                 # left, above, right, below the label (0-1000): close, and with more around it


def in_doubt(step1, step2):
    """-> {page: box of the label 'Batch No.' or of the number} of the pages to look at."""
    from rules.p17_linkage import _norm_batch, numbers, same_batch
    from step1_page.batch_no import fields
    from step2_read.plan import main_batch, written_cells
    ref, out = main_batch(step1), {}
    for p, r in step1.items():
        if not ref or r["type"] in ("label", "printout") or r["type"] in ("bmr", "bpr") and (r["record_no"] or r["batch_no"]) or step2.get(p, {}).get("mode") != "full":
            continue
        line = next((x.split("|")[1] for x in (step2[p].get("answer") or "").splitlines() if x.startswith("B|")), "")
        own, other = fields(r["words"])
        if not own and not other:                            # OCR did not read the label: the box in which Qwen read this number
            cells = written_cells(r)
            own = [cells[int(m[1]) - 1] for x in step2[p]["answer"].splitlines() if (m := re.match(r"N\|(\d+)\|(.*)", x)) and line and _norm_batch(line) == _norm_batch(m[2]) and 0 < int(m[1]) <= len(cells)]
        if own and re.search(r"\d", line) and _norm_batch(ref) not in _norm_batch(line) and not any(same_batch(v, ref) for v in [line, *numbers(line)]):
            out[p] = own[0]
    return out


def run(pdf, step1, step2, cache_dir, at_once=8, progress=print):
    """-> {page: [two readings]}"""
    from step2_read.images import _jpg
    from step2_read.run import Qwen
    from step1_page.render import page_image
    from step4_confirm.second_look import _tile
    import numpy as np
    file, prompt = Path(cache_dir) / "batch_no.json", PROMPT.read_text(encoding="utf-8")
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    places = in_doubt(step1, step2)
    keys = {p: hashlib.sha1(f"{VERSION}|{prompt}|{b}|{step1[p]['turn']}".encode()).hexdigest()[:12] for p, b in places.items()}
    todo = [p for p in places if saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        qwen, t = Qwen(), time.time()

        def one(p):
            try:
                im, said = np.ascontiguousarray(np.rot90(page_image(str(pdf), p, 300), step1[p]["turn"])), []
                (h, w), (x0, y0, x1, y1) = im.shape[:2], places[p]
                for left, up, right, down in CUTS:
                    cut = im[int(max(0, y0 - up) * h / 1000):int(min(1000, y1 + down) * h / 1000), int(max(0, x0 - left) * w / 1000):int(min(1000, x1 + right) * w / 1000)]
                    said.append((qwen.ask([_jpg(_tile(cut, "", 300, 1500))], prompt, 40)[0].strip().splitlines() or [""])[0].strip(" `."))
                return p, {"key": keys[p], "read": said}
            except Exception as e:                           # not saved: asked again next time
                print(f"  ! page {p}: batch number not read again: {type(e).__name__}: {e}"[:200])
                return p, None
        with ThreadPoolExecutor(at_once) as pool:
            saved.update({str(p): v for p, v in pool.map(one, todo) if v})
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Batch numbers: {len(todo)} page(s) in {time.time() - t:.0f}s")
    return {p: saved[str(p)]["read"] for p in places if saved.get(str(p), {}).get("key") == keys[p]}


def add(step1, read):
    """Step 1 results with the readings added (a copy: the saved step 1 stays as it is)."""
    return {**step1, **{p: {**step1[p], "batch_read": v} for p, v in read.items()}}
