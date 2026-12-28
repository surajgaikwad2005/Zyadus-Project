"""BMR no. and "Page X of Y" of the title block (P15): OCR reads them on every page, Qwen only looks at the pages where OCR is in doubt.
In doubt = nothing read, another BMR no. than the other pages of the same total, a page number that is there twice, header and footer
differ, or a page that lies where a BMR page is missing. Qwen is not told what is expected. Saved in page_header.json."""
import hashlib
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

VERSION = "1"
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "confirm" / "page_header.txt"
STRIP, LONGEST_GAP = 200, 6                                  # height of the header strip (0-1000); more pages than this between two BMR pages: annexures


def in_doubt(heads):
    """heads = {page: header read by OCR} of the whole PDF -> [page] Qwen has to look at."""
    mine = {p: (h["bmr_no"], h["header_page"]["x"], h["header_page"]["y"]) for p, h in heads.items() if h["is_bmr_page"]}
    out = {p for p, (no, x, y) in mine.items() if not no or not x}
    numbers, places = {}, {}
    for p, (no, x, y) in mine.items():
        foot = heads[p]["footer_page"]
        if x and foot["y"] == y and foot["x"] != x:
            out.add(p)
        if x:
            places.setdefault(y, {}).setdefault(x, []).append(p)
            if no:
                numbers.setdefault(y, Counter())[no] += 1
    usual_total = Counter(y for _, x, y in mine.values() if x).most_common(1)
    for p, (no, x, y) in mine.items():
        if no and x:
            usual, n = numbers[y].most_common(1)[0]
            if no != usual and numbers[y][no] <= max(2, n // 5):             # a second real BMR in the PDF has many pages
                out.add(p)
            if y != usual_total[0][0] and len(places[y]) <= 2:               # the total misread
                out.add(p)
    for y, at in places.items():
        out.update(p for ps in at.values() if len(ps) > 1 for p in ps)
        if len(at) < 3:
            continue
        for x in set(range(1, y + 1)) - set(at):                             # a page is missing: which pages lie in its place?
            before = [p for k, ps in at.items() if k < x for p in ps]
            after = [p for k, ps in at.items() if k > x for p in ps]
            if before and after:
                between = [p for p in heads if max(before) < p < min(after)]
                out.update(between if len(between) <= LONGEST_GAP else [])
    return sorted(out)


def parse(answer):
    """-> {"record": "BMR" | "BPR" | "NO", "number", "page", "total"} or None. The names of the values, on one line or four, are allowed.
    A page number is used only when both numbers are read."""
    values = [re.sub(r"(?i)^(record|number|page|total)\s*:?\s*|[\s`<>]", "", v).upper() for v in re.split(r"[|\n]", answer)]
    values = [v for v in values if v]
    if not values or values[0] not in ("BMR", "BPR", "NO"):
        return None
    number = values[1] if len(values) > 1 and re.fullmatch(r"B[MP]R[A-Z0-9/\-]{5,}", values[1]) else ""
    page, total = (int(v) if v.isdigit() else 0 for v in (["", ""] + values[1:])[-2:])
    ok = 0 < page <= total
    return {"record": values[0], "number": number, "page": page if ok else 0, "total": total if ok else 0}


def run(pdf, step1, cache_dir, at_once=8, progress=print):
    """-> {page: answer} of the pages in doubt."""
    from step2_read.images import _jpg
    from step2_read.run import Qwen
    from step3_store import merge, to_others
    file, prompt = Path(cache_dir) / "page_header.json", PROMPT.read_text(encoding="utf-8")
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    heads = {p: to_others.header({"r": r, "lines": merge.lines([(t, b, c) for t, b, c in r["words"]])}) for p, r in step1.items()}
    pages = in_doubt(heads)
    keys = {p: hashlib.sha1(f"{VERSION}|{prompt}|{step1[p]['turn']}".encode()).hexdigest()[:12] for p in pages}
    todo = [p for p in pages if saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        qwen, t = Qwen(), time.time()

        def one(p):
            try:
                im = merge.picture(pdf, step1[p])
                answer, _, _ = qwen.ask([_jpg(im[:im.shape[0] * STRIP // 1000])], prompt, 100)
                return p, {"key": keys[p], "answer": answer}
            except Exception as e:                           # not saved: asked again next time; the OCR reading stays
                print(f"  ! page {p}: page header not read: {type(e).__name__}: {e}"[:200])
                return p, None
        with ThreadPoolExecutor(at_once) as pool:
            saved.update({str(p): v for p, v in pool.map(one, todo) if v})
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Page headers: {len(todo)} page(s) in {time.time() - t:.0f}s")
    read = {p: parse(saved[str(p)]["answer"]) for p in pages if saved.get(str(p), {}).get("key") == keys[p]}
    return {p: v for p, v in read.items() if v}


def add(step1, read):
    """Step 1 results with Qwen's reading of the header added (a copy: the saved step 1 stays as it is)."""
    return {**step1, **{p: {**step1[p], "header_read": v} for p, v in read.items()}}
