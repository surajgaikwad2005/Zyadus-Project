"""Reads one PDF. ONE Qwen call per page; only pages where the rules find an error are looked at again. Returns one record per page.

    1. step1_page     OCR + OpenCV, no AI: page type, cells, handwriting, strikes      (own process: many pages at the same time)
    2. step2_read     one Qwen call per page that needs it
    3. step4_confirm  small questions, only where OCR / OpenCV is in doubt: a line through a value, the title block, the batch number of an annexure, the signature log,
                      the names in the sign cells (only when this batch has an attendance sheet)
    4. step3_store + rules/   first round of the rules, no AI
    5. step4_confirm  the deep second look: the pages with an error, and the few pages other pages are compared with. Then step 3 again.
    6. step4_confirm/check_errors.py   the errors that are left (only some rules): Qwen gets the error with its reason and says what it sees"""
import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _step1(pdf, numbers, cache, pictures, progress, ready=None):
    """Step 1 in its own program: its worker processes then start without loading the web app. ready(result) is called for every page that is done."""
    from step1_page import run as step1
    call = subprocess.Popen([sys.executable, "-m", "step1_page.run", str(pdf), "--pages", ",".join(map(str, numbers)), "--cache", str(cache), "--pictures", str(pictures)] + (["--each"] if ready else []),
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    last = []
    for line in call.stdout:
        if ready and line.startswith("READY "):
            ready(json.loads((Path(pictures) / f"step1_{int(line.split()[1])}.json").read_text(encoding="utf-8")))
            continue
        last = (last + [line.rstrip()])[-15:]
        if "pages read" in line or line.startswith("ADI:"):
            progress(line.strip())
    if call.wait():
        raise RuntimeError("Step 1 failed:\n" + "\n".join(last))
    return step1.run(pdf, numbers, cache, lambda text: None, send=False)                    # reads the saved result back


class Status:
    """The text under the progress bar while the pages are read: pages scanned (step 1) and pages with handwriting read (step 2)."""

    def __init__(self, show, total):
        self.show, self.total, self.scanned, self.read, self.note = show, total, 0, 0, ""

    def step1(self, line):
        """A line of step 1: "380/573 pages read" (only the pages that were not saved yet are counted there)."""
        m = re.match(r"(\d+)/(\d+) pages read", line)
        if m:
            self.scanned = self.total - int(m[2]) + int(m[1])
        elif line.startswith("ADI: not used"):
            self.note = " \u00b7 Azure reading is not available, the pages are read on this PC"
            print(line)
        else:
            print(line)
        self.tell()

    def step2(self, read, of=0):
        self.read = read
        self.tell(of)

    def tell(self, of=0):
        self.show(f"[1/4] Pages scanned: {self.scanned} of {self.total} \u00b7 Handwriting read: {self.read}{f' of {of}' if of else ''} pages{self.note}")


def _attendance(step1, cfg):
    """True = this batch has an attendance sheet: only then the names in the sign cells are needed."""
    from step3_store import apply_rules
    batch = Counter(r["batch_no"] for r in step1.values() if r["type"] in ("bmr", "bpr") and r["batch_no"]).most_common(1)
    if cfg is None or not batch:
        return True                                                             # not known: better one question more
    return apply_rules._attendance(cfg, batch[0][0], lambda text: None) is not None


def _result(pdf, records, total, cfg, doc_type):
    """The rules on these records, for a look in between: the records stay as they are."""
    from step3_store import apply_rules
    first = copy.deepcopy(cfg)
    if first is not None:
        first.set("run", "signature_match", "false")                            # comes with the last round
    return apply_rules.apply(pdf, copy.deepcopy(records), total, first, doc_type)


def _to_look_at(pdf, records, total, cfg, doc_type):
    """Pages with an error in this round, and the pages others are compared with: signature log, product information."""
    found = _result(pdf, records, total, cfg, doc_type)["errors"]
    pages = {p for f in found for p in (f["page"] if isinstance(f["page"], list) else [f["page"]]) if isinstance(p, int)}
    return pages | {r["page_no"] for r in records if r["llm"]["page_type"] == "product_info" or r["llm"]["signature_log"].get("rows")}


def read(pdf, numbers, cache, progress=print, cfg=None, doc_type="auto", total=None):
    """-> (records in page order, {page: why} of pages Qwen could not read)."""
    from step1_page import render
    from step2_read import run as step2_run
    from step3_store import run as step3_run
    from step4_confirm import check_errors, headings, read_batch, read_header, read_log, second_look, sign_names
    pdf, cache = Path(pdf).resolve(), Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    pictures, quiet, t = Path(tempfile.mkdtemp(prefix="bmr_pages_")), lambda text: None, time.time()
    took = lambda: f"({time.time() - t:.0f}s)"
    early, status = None, Status(progress, len(numbers))
    try:
        if cfg is not None and cfg.getboolean("run", "overlap", fallback=False):        # Qwen starts while step 1 still works
            early = step2_run.Early(pdf, cache)
            render.saved[str(pdf)] = pictures
        def scanned(line):
            if early:
                status.read = early.count()
            status.step1(line)
        step1 = _step1(pdf, numbers, cache, pictures, scanned, early and early.add)
        render.saved[str(pdf)] = pictures
        status.scanned = len(numbers)
        print(f"      Step 1 done {took()}")
        if early:
            while early.count() < len(early.jobs):
                status.step2(early.count())
                time.sleep(1)
            n = early.finish()
            print(f"      Read by Qwen at the same time: {n} page(s) {took()}" + (f" - stopped: {early.off}" if early.off else ""))
        step2 = step2_run.run(pdf, step1, cache, progress=quiet, tick=status.step2)
        failed = {p: r["error"] for p, r in step2.items() if r.get("error")}
        if failed:                                                              # connection dropped: these pages once more
            step2.update(step2_run.run(pdf, step1, cache, list(failed), progress=quiet))
            failed = {p: r["error"] for p, r in step2.items() if r.get("error")}
        asked = [p for p, r in step2.items() if r["mode"] != "skip"]
        if asked and len(failed) == len(asked):
            raise RuntimeError(f"Qwen could not read any page: {next(iter(failed.values()))}")
        print(f"      Step 2 done: {len(asked)} page(s) read by Qwen {took()}")
        progress("[2/4] Checking page headers, batch number and signature log ...")

        def twice(pages, **how):                                                # a page whose question failed is asked once more
            res = second_look.run(pdf, step1, pages, cache, progress=quiet, **how)
            if any(r.get("error") for r in res.values()):
                res = second_look.run(pdf, step1, pages, cache, progress=quiet, **how)
            failed.update({p: "second look: " + r["error"] for p, r in res.items() if r.get("error")})
            return res
        with ThreadPoolExecutor(5) as pool:
            look = pool.submit(twice, step2, deep=False)
            names = pool.submit(sign_names.run, pdf, step1, step2, cache, progress=quiet) if _attendance(step1, cfg) else None
            logs = pool.submit(read_log.run, pdf, step1, step2, cache, progress=quiet)
            heads = pool.submit(read_header.run, pdf, step1, cache, progress=quiet)
            numbers_again = pool.submit(read_batch.run, pdf, step1, step2, cache, progress=quiet)
            small, names, logs, known = look.result(), names.result() if names else {}, logs.result(), read_header.add(step1, heads.result())
            known = read_batch.add(known, numbers_again.result())
        print(f"      Lines through values, signature log, page headers done {took()}")
        progress("[2/4] Checking the rules on all pages ...")
        looks, printed, done = dict(small), {}, set()
        store = lambda: step3_run.run(pdf, known, step2, looks, printed, cache, progress=quiet, names=names, logs=logs)
        records = store()
        for _ in range(3):                                                      # mostly one round: a new value can bring an error on another page
            pages = _to_look_at(pdf, records, total or len(numbers), cfg, doc_type) - done
            again = {p: step2[p] for p in sorted(pages) if step2.get(p, {}).get("mode") == "full"}
            done |= pages
            if not again:
                break
            progress(f"[3/4] Checking {len(again)} page{'s' if len(again) > 1 else ''} with possible errors again ...")
            with ThreadPoolExecutor(2) as pool:
                look, texts = pool.submit(twice, again, small=small), pool.submit(headings.run, pdf, step1, again, cache, progress=quiet)
                looks.update({p: r for p, r in look.result().items() if not r.get("error")})
                printed.update(texts.result())
            print(f"      Second look at {len(again)} page(s) with an error done {took()}")
            records = store()
        progress("[3/4] Confirming the errors ...")
        now = _result(pdf, records, total or len(numbers), cfg, doc_type)
        try:
            gone, values = check_errors.final(pdf, known, step2, looks, now["errors"], now["batch"], cache, progress=quiet)
        except Exception as e:                                                  # Qwen does not answer: all errors stay
            gone, values = {}, {}
            print(f"      Errors not checked by Qwen: {type(e).__name__}: {e}"[:200])
        if values:
            looks = check_errors.with_values(looks, values)
            records = store()
        for rec in records:
            rec["no_errors"] = gone.get(rec["page_no"], [])
        print(f"      Errors checked: {sum(map(len, gone.values()))} removed, {sum(map(len, values.values()))} value(s) read again {took()}")
        print(f"      Step 3 done: records for the rules {took()}")
        return records, failed
    finally:
        if early:
            early.stop()
        render.saved.pop(str(pdf), None)
        render.close()
        shutil.rmtree(pictures, ignore_errors=True)                             # only the pictures made above
