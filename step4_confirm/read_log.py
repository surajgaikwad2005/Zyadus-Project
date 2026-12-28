"""The signature log read as ONE table: step 1 says which page has a log, Qwen gets the picture of the whole table and writes one line
per person. No numbered cells, so a value cannot slip into the next cell or get lost because OCR took it for print. Saved in signature_log.json."""
import hashlib
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

VERSION = "1"
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "confirm" / "signature_log.txt"
FIELDS = ("emp_id", "name", "department", "date", "activity")
HEADING = re.compile(r"(?i)\bemp(loyee|\.)?\b|specimen|department|activity|performed")


def log_box(r):
    """The table with the headings of a signature log (its title line included), else the whole page below the page header."""
    from step1_page.find_cells import tables
    from step2_read import plan
    boxes = [c for c in r["cells"] if c[3] > plan.HEADER]
    table_of, votes = tables(boxes), Counter()
    for t, b, _ in r["words"]:
        if HEADING.search(t):
            x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            votes.update(table_of[i] for i, c in enumerate(boxes) if c[0] <= x <= c[2] and c[1] <= y <= c[3])
    if not votes or votes.most_common(1)[0][1] < 2:
        return [0, plan.HEADER, 1000, 1000]
    mine = [c for i, c in enumerate(boxes) if table_of[i] == votes.most_common(1)[0][0]]
    return [max(0, min(c[0] for c in mine) - 12), max(0, min(c[1] for c in mine) - 6), min(1000, max(c[2] for c in mine) + 25), min(1000, max(c[3] for c in mine) + 6)]


def parse(answer):
    """-> [{"emp_id", "name", "department", "date", "activity"}]; "?" (not readable) stays, "-" (nothing written) is empty."""
    out = []
    for line in answer.splitlines():
        v = [x.strip() for x in line.strip().strip("`|").split("|")]
        if len(v) != len(FIELDS) or not re.search(r"\w", v[0] + v[1]) or HEADING.search(v[0]):
            continue
        row = {k: "" if x in ("-", "--") else x for k, x in zip(FIELDS, v)}
        digits = re.sub(r"[\s/|.,-]", "", row["emp_id"])                 # "406/12": a stroke of the writing read as a sign
        row["emp_id"] = digits if digits.isdigit() else row["emp_id"]
        if row not in out:
            out.append(row)
    return out


def run(pdf, step1, step2, cache_dir, at_once=5, progress=print):
    """-> {page: [person, ...]} of the pages with a signature log."""
    from step2_read.images import _jpg
    from step2_read.run import Qwen
    from step3_store.merge import picture
    file, prompt = Path(cache_dir) / "signature_log.json", PROMPT.read_text(encoding="utf-8")
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    title = lambda p: any(re.search(r"(?i)signature\s*log", t.get("title", "")) for t in (step2[p].get("read") or {}).get("T", []))
    pages = [p for p, r in step2.items() if r["mode"] == "full" and (step1[p]["signature_log"] or title(p))]
    boxes = {p: log_box(step1[p]) for p in pages}
    keys = {p: hashlib.sha1(f"{VERSION}|{prompt}|{boxes[p]}".encode()).hexdigest()[:12] for p in pages}
    todo = [p for p in pages if saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        qwen, t = Qwen(), time.time()

        def one(p):
            try:
                im, b = picture(pdf, step1[p]), boxes[p]
                h, w = im.shape[:2]
                cut = im[int(b[1] * h / 1000):int(b[3] * h / 1000), int(b[0] * w / 1000):int(b[2] * w / 1000)]
                answer, end, _ = qwen.ask([_jpg(cut)], prompt, 2500)
                return p, {"key": keys[p], "answer": answer} if end != "length" else None
            except Exception as e:                           # not saved: asked again next time; the numbered cells are used instead
                print(f"  ! page {p}: signature log not read: {type(e).__name__}: {e}"[:200])
                return p, None
        with ThreadPoolExecutor(at_once) as pool:
            saved.update({str(p): v for p, v in pool.map(one, todo) if v})
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Signature log: {len(todo)} page(s) in {time.time() - t:.0f}s")
    return {p: parse(saved[str(p)]["answer"]) for p in pages if saved.get(str(p), {}).get("key") == keys[p]}
