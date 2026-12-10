"""BMR review agent - page by page.

    python main.py input/E309373.pdf                  whole PDF
    python main.py input/E309373.pdf --pages 1-20     some pages
    python main.py "input/MB03936 1.pdf"              file name with a space -> quotes
    python main.py input/E309373.pdf --no-llm         Python checks only

For every page, in page order:
    page_reader  -> page record (Part A: OCR printed text, Part B: Claude page copy + page form)
    rules_check  -> page rules + rules that compare with earlier pages (memory)
    memory       -> updated with this page
After the last page: end rules, second look on findings (verify), report (Excel, Word, highlighted PDF).
The same pipeline is used by the API (app.py) through review().
"""
import argparse
import configparser
import json
from datetime import datetime
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

import report
import rules_check
import tracing
from memory import Memory
from page_reader import PageReader, pick_batch_ref

BASE = Path(__file__).resolve().parent


def parse_pages(spec, total):
    if not spec:
        return list(range(1, total + 1))
    pages = set()
    for part in str(spec).split(","):
        a, _, b = part.strip().partition("-")
        pages.update(range(int(a), int(b or a) + 1))
    return sorted(p for p in pages if 1 <= p <= total)


def batch_info(records, batch_ref=None):
    """Product / batch no. / BMR no. for the report: the value read most often in the BMR page headers (P15)."""
    from collections import Counter
    out = {"batch_no": batch_ref or ""}
    for key in ("product", "batch_no", "bmr_no"):
        vals = Counter(str(r["p15"].get(key) or "").strip() for r in records
                       if isinstance(r.get("p15"), dict) and r["p15"].get("is_bmr_page"))
        vals.pop("", None)
        if vals and not out.get(key):
            out[key] = vals.most_common(1)[0][0]
    return out


def review(*args, **kwargs):
    """Review one BMR PDF (see _review). The Langfuse trace of the run is closed also when the review fails."""
    try:
        return _review(*args, **kwargs)
    except Exception as e:
        tracing.end_run(error=f"{type(e).__name__}: {e}")
        raise


def _review(pdf, pages=None, config=None, out_dir=None, use_llm=True, progress=print):
    """Review one BMR PDF. Returns {"xlsx", "docx", "pdf", "findings", "dropped", "rules", "time"}.
    progress(text) is called with status lines (console print, or the API's job status)."""
    from verify import Verifier
    cfg = configparser.ConfigParser()
    cfg.read(config or BASE / "config.ini", encoding="utf-8")
    rules = json.loads((BASE / cfg.get("paths", "rules")).read_text(encoding="utf-8"))["rules"]
    import severity
    severity.apply(rules)                       # severities from rules/severity.yaml (business can change them)
    rules = [r for r in rules if r.get("enabled", True)]    # "enabled": false in the JSON = rule switched off
    for r in rules:                                         # P8: blank detection by image check or by the LLM
        if r["check"] == "no_blanks":
            r.setdefault("params", {})["source"] = cfg.get("run", "blank_detection", fallback="opencv")
        if r["check"] == "batch_same":                      # P1: header area height (highlight in the PDF)
            r.setdefault("params", {})["header_height"] = cfg.getint("run", "header_height", fallback=450)
    out_dir = Path(out_dir or BASE / cfg.get("paths", "output"))
    out_dir.mkdir(parents=True, exist_ok=True)

    pdf = Path(pdf)
    total = len(pymupdf.open(pdf))
    numbers = parse_pages(pages, total)
    t0 = time.time()
    workers = cfg.getint("run", "workers")
    tracing.start_run(cfg, pdf.name, f"{len(numbers)} of {total}", total)   # Langfuse ([run] langfuse), else no-op

    reader = PageReader(cfg, BASE, pdf, use_llm=use_llm)
    llm_on = reader.client is not None
    progress(f"LLM: {cfg.get('llm', 'model')} @ {reader.client.base_url}" if llm_on else f"LLM: off ({reader.llm_error})")

    # read pages (many at the same time), then review them one by one in page order
    progress(f"[1/4] Reading {len(numbers)} of {total} pages ...")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        records = []
        for i, rec in enumerate(pool.map(reader.read, numbers), 1):
            records.append(rec)
            progress(f"      {i}/{len(numbers)} pages read ({time.time() - t0:.0f}s)")

    # P1: the batch number of this PDF is decided once (file name, else most pages), then searched on every page
    batch_ref, batch_src = pick_batch_ref(pdf.name, records)
    progress(f"      P1: batch number {batch_ref or '?'} (from {batch_src})")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rec, res in zip(records, pool.map(lambda r: reader.header_batch(r, batch_ref), records)):
            rec["p1"] = res

    # P13: focused correction / overwriting check on every page with handwriting
    if llm_on and cfg.getboolean("run", "check_corrections", fallback=True):
        todo = [r for r in records if rules_check.has_handwriting(r)]       # printouts / printed pages: skipped
        progress(f"      P13: checking {len(todo)} page(s) for overwriting / corrections ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(reader.find_corrections, todo)):
                rec["p13"] = res

    # P8: blank check block by block (prompts/blank_check.txt); Python decides blank / filled / struck
    if llm_on and cfg.get("run", "blank_detection", fallback="") == "blank_check":
        from blank_check import BlankChecker
        checker = BlankChecker(reader, BASE, cfg)
        todo = [r for r in records if (r.get("llm") or {}).get("page_type") != "equipment_printout"
                and not (r.get("llm") or {}).get("page_struck")]
        progress(f"      P8: blank check on {len(todo)} of {len(records)} page(s) (printouts / struck pages skipped) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(checker.check, todo)):
                rec["p8"] = res

    # P3: completion date - focused look at the BMR first / last page only (prompts/completion_check.txt)
    if llm_on and cfg.get("run", "completion_detection", fallback="") == "completion_check":
        from completion_check import CompletionChecker
        cc = CompletionChecker(reader, BASE, cfg)

        def first_or_last(r):
            xy = rules_check.bmr_page(r)
            return bool(xy and (xy[0] == 1 or xy[0] == xy[1])) or \
                (r.get("llm") or {}).get("page_type") == "product_info"
        todo = [r for r in records if first_or_last(r)]
        progress(f"      P3: completion check on {len(todo)} page(s) (BMR first / last page) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(cc.check, todo)):
                rec["p3"] = res

    # P6: parameters within limit - focused reading of every limit + value (prompts/limit_check.txt)
    if llm_on and cfg.get("run", "limit_detection", fallback="") == "limit_check":
        from limit_check import LimitChecker
        lc = LimitChecker(reader, BASE, cfg)
        todo = [r for r in records if rules_check.has_handwriting(r) and isinstance(r.get("llm"), dict)
                and not r["llm"].get("page_struck")]
        progress(f"      P6: limit check on {len(todo)} of {len(records)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(lc.check, todo)):
                if res is not None:                             # no answer: keep the page read's readings
                    rec["llm"]["readings"] = res

    # P10: hold time - focused reading of hold time tables (prompts/hold_check.txt), only pages the page read flagged
    if llm_on and cfg.get("run", "hold_detection", fallback="") == "hold_check":
        from hold_check import HoldChecker
        hc = HoldChecker(reader, BASE, cfg)
        todo = [r for r in records if isinstance(r.get("llm"), dict) and (r["llm"].get("hold_times") or re.search(
            r"(?i)hold\s*time", str((r.get("ocr") or {}).get("text") or "")))]
        progress(f"      P10: hold time check on {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(hc.check, todo)):
                if res is not None:                             # no answer: keep the page read's hold times
                    rec["llm"]["hold_times"] = res

    # P11: record every BMR equipment step (ID, start / end, speed, time) - printouts are matched to it later
    if llm_on and cfg.get("run", "equip_detection", fallback="") == "equip_step":
        from equip_step import EquipStepReader, has_equipment_id
        er = EquipStepReader(reader, BASE, cfg)
        todo = [r for r in records if has_equipment_id(r) and not rules_check.is_printout(r)]
        progress(f"      P11: equipment step record on {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(er.check, todo)):
                rec["equip_steps"] = res or []

    # P14: timed activities in printed order per lot (prompts/sequence_check.txt); Python checks the sequence
    if llm_on and cfg.get("run", "sequence_detection", fallback="") == "sequence_check":
        from sequence_check import SequenceChecker
        sc = SequenceChecker(reader, BASE, cfg)
        todo = [r for r in records if rules_check.has_handwriting(r) and not rules_check.is_printout(r)
                and isinstance(r.get("llm"), dict) and not r["llm"].get("page_struck")]
        progress(f"      P14: sequence check on {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(sc.check, todo)):
                if res is not None:                             # no answer: keep the page read's steps
                    rec["seq_events"] = res

    # P15: header / footer of every page - BMR page?, BMR no., page X of Y (prompts/page_header.txt)
    if llm_on and cfg.get("run", "page_detection", fallback="") == "page_header":
        from page_header import PageHeaderReader
        ph = PageHeaderReader(reader, BASE, cfg)
        progress(f"      P15: header / footer page numbers on {len(records)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(records, pool.map(ph.check, records)):
                rec["p15"] = res
        for rec in records:                                 # no answer (rate limit / bad JSON): one more try, alone
            if not isinstance(rec["p15"], dict):
                rec["p15"] = ph.check(rec)
                rec["p15_failed"] = not isinstance(rec["p15"], dict)   # P15: a gap here -> check by hand, not error

    # P5: sign boxes of BMR pages only (header title block; uses the P15 header reading when it ran) are checked
    # against the latest signature log before the page
    p5 = next((r for r in rules if r["check"] == "signature_log"), None)
    assignments, logs = rules_check.p5_assignments(records) if p5 else ({}, {})
    for rec in records:
        rec["p5_boxes"] = [{"index": i, "log_page": lp, "log": logs[lp], "all": logs.get(0)}
                           for lp, idx in assignments.get(rec["page_no"], {}).items() for i in idx]
    # P5 (optional, [run] signature_match): box signature vs the specimen signatures of its department (SigNet,
    # no Claude call). Off -> not loaded, P5 exactly as before. Only ever adds 'Check by hand' items.
    if p5 and cfg.getboolean("run", "signature_match", fallback=False):
        progress("      P5: signature match against the signature log specimens ...")
        import signature_match
        signature_match.run(cfg, BASE, str(pdf), records,
                            lambda box, rows: [r for r in rows if rules_check.person_depts(r) & rules_check.box_depts(box)],
                            {lp: lg for lp, lg in logs.items() if lp})

    # P7: calculation check page by page (prompts/calc_check.txt); Python does the arithmetic
    if llm_on and cfg.get("run", "calc_detection", fallback="") == "calc_check":
        from calc_check import CalcChecker
        calc = CalcChecker(reader, BASE, cfg)
        todo = [r for r in records if rules_check.has_handwriting(r)
                and (r.get("llm") or {}).get("page_type") != "equipment_printout"
                and not (r.get("llm") or {}).get("page_struck")]
        progress(f"      P7: calculation check on {len(todo)} of {len(records)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(calc.check, todo)):
                if res is not None:                                  # no answer: keep the page read's calculations
                    rec.setdefault("llm", {})["calculations"] = res

    progress("[2/4] Checking rules page by page ...")
    mem = Memory(total, partial=len(numbers) < total)
    findings = []
    for rec in records:
        findings += rules_check.check_page(rec, mem, rules)
    findings += rules_check.check_end(mem, rules)

    dropped = list(mem.dropped)
    if llm_on and cfg.getboolean("run", "verify_findings"):
        progress(f"[3/4] Second look on {sum(1 for f in findings if f.get('verify'))} findings ...")
        findings, more = Verifier(cfg, BASE, reader).run(findings)
        dropped += more
    else:
        progress("[3/4] Second look skipped")
    findings = rules_check.merge_repeats(findings)                    # same error, same person / box, one page -> one
    findings += rules_check.release_decisions(findings, mem, rules)

    progress("[4/4] Writing report ...")
    status = rules_check.rule_status(rules, findings, mem, llm_on)
    stem = pdf.stem.replace(" ", "_")
    meta = {"pages": f"{len(numbers)} of {total}" + (" (partial run)" if mem.partial else ""),
            "llm": f"{cfg.get('llm', 'model')}" if llm_on else f"off ({reader.llm_error})",
            "time": f"{time.time() - t0:.0f}s", "reviewed_at": datetime.now().strftime("%d-%m-%Y %H:%M"),
            **batch_info(records, batch_ref)}
    xlsx, docx, marked = (out_dir / f"{stem}_review.xlsx", out_dir / f"{stem}_review.docx",
                          out_dir / f"{stem}_highlighted.pdf")
    report.write_excel(xlsx, pdf.name, records, findings, status, dropped, meta)
    report.write_word(docx, pdf.name, findings, status, dropped, meta)
    boxes = report.write_pdf(marked, pdf, findings)   # errors only (user 2026-12-03: no 'Check by hand' marks)
    findings_json = out_dir / f"{stem}_findings.json"                  # for the web page (list + viewer)
    report.write_json(findings_json, findings, dropped, {**meta, "file": pdf.name, "total_pages": total})
    counts = {}
    for s in status:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    tracing.end_run({"errors": sum(1 for f in findings if f.get("kind", "error") == "error"),
                     "check_by_hand": len(dropped), "time_s": round(time.time() - t0)})
    return {"xlsx": xlsx, "docx": docx, "pdf": marked, "json": findings_json, "highlights": boxes,
            "findings": len(findings),
            "dropped": len(dropped), "rules": counts, "time": round(time.time() - t0)}


def main():
    ap = argparse.ArgumentParser(description="Review a scanned BMR PDF against the BMR review rules.")
    ap.add_argument("pdf")
    ap.add_argument("--pages", help="e.g. 1-20 or 5,9,20-25")
    ap.add_argument("--no-llm", action="store_true", help="no LLM: only printed-text checks")
    ap.add_argument("--config", default=str(BASE / "config.ini"))
    args = ap.parse_args()

    pdf = Path(args.pdf)
    if not pdf.exists() and pdf.with_name(pdf.name + ".pdf").exists():
        pdf = pdf.with_name(pdf.name + ".pdf")                  # ".pdf" left out in the command
    if not pdf.exists():
        raise SystemExit(f"PDF not found: {pdf}\nFiles in input/: " +
                         ", ".join(p.name for p in sorted((BASE / "input").glob("*.pdf"))))

    last = {"n": None}

    def show(text):                                           # console: page counter every 10 pages only
        if "pages read" in text:
            done, _, rest = text.strip().partition("/")
            total = rest.split(" ")[0]
            if int(done) % 10 and done != total:
                return
        print(text)

    res = review(pdf, args.pages, args.config, use_llm=not args.no_llm, progress=show)
    print(f"\nDone in {res['time']}s")
    print(f"  Findings : {res['findings']} (dropped by second look: {res['dropped']})")
    print(f"  Rules    : {res['rules']}")
    print(f"  Excel    : {res['xlsx']}")
    print(f"  Word     : {res['docx']}")
    print(f"  PDF      : {res['pdf']} ({res['highlights']} highlights)")


if __name__ == "__main__":
    main()
