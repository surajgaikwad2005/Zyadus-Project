"""Step 3: the results of steps 1, 2 and 4 -> one record per page in the format of the files in rules/. No Qwen call, nothing is judged.

python -m step3_store.run "file.pdf" [--pages 1-16]        makes output/cache/<pdf>/step3.json and applies all rules"""
import argparse
import hashlib
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

VERSION = "1"
ROOT = Path(__file__).resolve().parent.parent


def p7_rule():
    rules = json.loads((ROOT / "rules" / "final_rules.json").read_text(encoding="utf-8"))["rules"]
    return next(r for r in rules if r["check"] == "calculations")


def one_page(job):
    """-> record of one page. "by_hand" = boxes whose value is not sure: a finding there is a 'check by hand', no error."""
    pdf, r, step2, look, headings, names, people, rule = job
    from step2_read import clean, plan
    from step2_read.run import parse
    from step3_store import merge, to_calculations, to_corrections, to_log, to_others, to_signs, to_tables
    full = step2.get("mode") == "full" and step2.get("answer")
    read = clean.clean(parse(step2["answer"], plan.written_cells(r)), r) if full else {}
    small = parse(step2.get("answer") or "", []) if step2.get("mode") == "small" else {}
    words = [(t, b, c) for t, b, c in r["words"]]
    if full:
        pg = {**merge.page(pdf, r, read, look or {}, headings or ()), "pdf": pdf}
    else:
        pg = {"no": r["page"], "cells": [], "lines": merge.lines(words), "sections": [], "stage_lines": [], "r": r, "read": {}, "look": {}}
    pg["names"] = {tuple(b): n for b, n in names or ()}                   # the name written in a sign cell
    pg["asked"] = step2.get("asked") or ()
    log, log_cells, u0 = to_log.signature_log(pg, people or ())
    boxes, u1 = to_signs.sign_boxes(pg, log_cells)
    calcs, u2 = to_calculations.calculations(pg, rule)
    values, u3 = to_tables.readings(pg)
    fixed, u4 = to_corrections.corrections(pg)
    dates, u5 = to_others.key_dates(pg)
    steps, events, machine, u6 = to_others.steps(pg)
    hold, u7 = to_others.hold_times(pg)
    review, u8 = to_others.review(pg)
    cleared, u9 = to_others.clearance(pg) if full else (None, [])
    head, text = to_others.header(pg), "\n".join(t for t, _ in pg["lines"])
    kind = to_others.page_type(pg)
    strike = (small.get("F") or [{}])[0]
    b = (read.get("B") or small.get("B") or [{}])[0].get("batch_no", "") or (small.get("U") or [{}])[0].get("batch_no", "")
    said = b.strip().lower() if b.strip().lower() in ("?", "empty") else ""         # the field cannot be read / nothing is in it
    b = "" if said else b
    asked = to_others.batches(pg, r, b)
    number = to_others.none("" if asked["only_previous"] else r["batch_no"] or to_others.none(b)) or r.get("top_no", "")
    stage = next((s for s in (to_others.stage_name(x) for x in reversed(pg["stage_lines"])) if s), "none")
    return {"page_no": r["page"], "read_by": step2.get("mode", "skip"), "turn": r["turn"], "codes": to_others.codes(r), "label": r["type"] == "label",
            "ocr": {"text": text, "header": {"batch_no": r["batch_no"] or None, "bmr_no": head["bmr_no"] or None, "page_x": head["header_page"]["x"] or None, "page_y": head["header_page"]["y"] or None},
                    "blank_cells": [], "blank_version": 2, "printout_text": text if r["type"] == "printout" else None},
            "llm": {"page_type": kind, "title": r["title"], "stage": stage, "section": pg["sections"][0][0] if pg["sections"] else r["title"], "page_label": {**head["header_page"], "doc": head["bmr_no"]},
                    "batch_no": number, "key_dates": dates, "steps": steps, "readings": values, "sign_boxes": boxes, "tables": to_signs.tables(pg),
                    "page_struck": to_others.yes(strike.get("whole_page")) and to_others.yes(strike.get("na")), "blanks": [], "corrections": [], "calculations": calcs, "variables": [], "hold_times": hold, "yields": [],
                    "materials": [], "balances": [], "review": review, "signature_log": log, "printout": to_others.printout(pg), "qms": to_others.events(pg), "doc_review": [], "polybag_rows": to_others.polybag_rows(pg),
                    "page_text": to_others.page_text(pg) if full else to_others.annexure_line(text)},
            "b_line": to_others.none(b), "b_said": said, "p8": {"places": to_signs.places(pg, log_cells), "strikes": []}, "p13": fixed, "p15": head, "clearance": cleared, "batches": asked, "seq_events": events, "equip_steps": machine,
            "by_hand": [x for u in (u0, u1, u2, u3, u4, u5, u6, u7, u8, u9) for x in u if x]}


def run(pdf, step1, step2, step4, headings, cache_dir, progress=print, names=None, logs=None):
    """-> [record of every page of step2], in page order. Saved in step3.json; a page is made again only when something before it changed."""
    from step1_page.run import workers
    names, logs = names or {}, logs or {}
    file, rule = Path(cache_dir) / "step3.json", p7_rule()
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    code = "".join(p.read_text(encoding="utf-8") for p in [*sorted(Path(__file__).parent.glob("*.py")), ROOT / "step4_confirm" / "second_look.py", ROOT / "step2_read" / "clean.py", ROOT / "step2_read" / "plan.py", ROOT / "step2_read" / "outcome.py"])
    key = lambda p: hashlib.sha1(json.dumps([VERSION, code, step1[p], step2[p].get("answer"), step4.get(p, {}).get("cells"), step4.get(p, {}).get("changes"), headings.get(p), names.get(p), logs.get(p)]).encode()).hexdigest()[:12]
    keys = {p: key(p) for p in step2}
    todo = [p for p in step2 if saved.get(str(p), {}).get("key") != keys[p]]
    if todo:
        t = time.time()
        with ThreadPoolExecutor(min(workers(), len(todo))) as pool:
            for p, rec in zip(todo, pool.map(one_page, [(str(pdf), step1[p], {k: v for k, v in step2[p].items() if k != "read"}, step4.get(p), headings.get(p), names.get(p), logs.get(p), rule) for p in todo])):
                saved[str(p)] = {"key": keys[p], "record": rec}
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        progress(f"Step 3: {len(todo)} page(s) in {time.time() - t:.0f}s")
    records = [saved[str(p)]["record"] for p in sorted(step2)]
    _same_numbers(records)
    return records


def _same_numbers(records):
    """The BMR no. of one series 'Page X of Y' is the same on every page: a badly read one (one or two signs off) gets the usual one."""
    series = {}
    for r in records:
        series.setdefault(r["p15"]["header_page"]["y"], Counter())[r["p15"]["bmr_no"]] += 1
    for r in records:
        seen = series[r["p15"]["header_page"]["y"]]
        seen.pop("", None)
        if r["p15"]["is_bmr_page"] and seen:
            usual, n = seen.most_common(1)[0]
            if n >= 2 and (not r["p15"]["bmr_no"] or SequenceMatcher(None, usual, r["p15"]["bmr_no"]).ratio() >= 0.85):
                r["p15"]["bmr_no"] = r["llm"]["page_label"]["doc"] = r["ocr"]["header"]["bmr_no"] = usual


def main():
    from step1_page import run as step1_run
    from step2_read import run as step2_run
    from step3_store import apply_rules
    from step4_confirm import headings, read_log, second_look, sign_names
    ap = argparse.ArgumentParser(description="Step 3: records for the rules, and the result of all rules")
    ap.add_argument("pdf")
    ap.add_argument("--pages", help="e.g. 1-16 or 5,9,20-25")
    a = ap.parse_args()
    cache = ROOT / "output" / "cache" / Path(a.pdf).stem.replace(" ", "_")
    step1 = step1_run.run(a.pdf, None, cache)
    pages = [n for part in (a.pages or "").split(",") if part for n in range(int(part.split("-")[0]), int(part.split("-")[-1]) + 1)]
    step2 = step2_run.run(a.pdf, step1, cache, [p for p in pages if p in step1] or None)
    step4 = second_look.run(a.pdf, step1, step2, cache)
    printed = headings.run(a.pdf, step1, step2, cache)
    records = run(a.pdf, step1, step2, step4, printed, cache, names=sign_names.run(a.pdf, step1, step2, cache), logs=read_log.run(a.pdf, step1, step2, cache))
    apply_rules.show(apply_rules.apply(a.pdf, records, len(step1)))


if __name__ == "__main__":
    main()
