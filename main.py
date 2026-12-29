"""BMR review agent.

    python main.py input/E309373.pdf                  whole PDF
    python main.py input/E309373.pdf --pages 1-20     some pages
    python main.py "input/MB03936 1.pdf"              file name with a space -> quotes

1. read_pdf      -> one record per page: OCR + OpenCV, one Qwen call per page, a second look only at pages with an error
2. apply_rules   -> the rules of rules/ on these records, page by page and at the end
3. report        -> Excel, Word, highlighted PDF, findings for the web page
The same pipeline is used by the API (app.py) through review().
"""
import argparse
import configparser
import json
import time
from datetime import datetime
from pathlib import Path

import pymupdf

import report
import tracing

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


def load_rules(cfg, doc_type):
    """Rules of this document type: BMR -> [paths] rules, BPR -> [paths] bpr_rules."""
    key = "bpr_rules" if doc_type == "bpr" else "rules"
    rules = json.loads((BASE / cfg.get("paths", key)).read_text(encoding="utf-8"))["rules"]
    import severity
    severity.apply(rules)                       # severities from rules/severity.yaml (business can change them)
    rules = [r for r in rules if r.get("enabled", True)]    # "enabled": false in the JSON = rule switched off
    for r in rules:                                         # P8: blank detection by image check or by the LLM
        if r["check"] == "no_blanks":
            r.setdefault("params", {})["source"] = cfg.get("run", "blank_detection", fallback="opencv")
        if r["check"] == "batch_same":                      # P1: header area height (highlight in the PDF)
            r.setdefault("params", {})["header_height"] = cfg.getint("run", "header_height", fallback=450)
    return rules


def _tokens():
    """Real token count of this review for Langfuse: the sum over all Qwen calls, as reported by the Qwen server."""
    from step2_read.run import MODEL, Used
    return {"model": MODEL[0], "calls": Used.calls, "input": Used.tokens_in, "output": Used.tokens_out}


def review(*args, **kwargs):
    """Review one BMR PDF (see _review). The Langfuse trace of the run is closed also when the review fails."""
    try:
        return _review(*args, **kwargs)
    except Exception as e:
        tracing.end_run(error=f"{type(e).__name__}: {e}", tokens=_tokens())
        raise


def _review(pdf, pages=None, config=None, out_dir=None, progress=print, doc_type="auto"):
    """Review one BMR / BPR PDF. Returns {"xlsx", "docx", "pdf", "findings", "dropped", "rules", "time"}.
    doc_type: 'auto' (from the page headers), 'bmr' or 'bpr' - picks the rule set.
    progress(text) is called with status lines (console print, or the API's job status)."""
    import read_pdf
    from step2_read.run import Used
    Used.reset()
    from step3_store import apply_rules
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(config or BASE / "config.ini", encoding="utf-8")
    out_dir = Path(out_dir or BASE / cfg.get("paths", "output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf, t0 = Path(pdf), time.time()
    with pymupdf.open(pdf) as doc:
        total = len(doc)
    numbers = parse_pages(pages, total)
    if not numbers:
        raise ValueError(f"No such pages: the PDF has {total} page(s)")
    stem = pdf.stem.replace(" ", "_")
    tracing.start_run(cfg, pdf.name, f"{len(numbers)} of {total}", total)   # Langfuse ([run] langfuse), else no-op

    progress(f"[1/4] Reading {len(numbers)} of {total} pages ...")
    records, failed = read_pdf.read(pdf, numbers, BASE / cfg.get("paths", "output") / "cache" / stem, progress, cfg, doc_type, total)

    progress("[4/4] Final check of rules and signatures ...")
    res = apply_rules.apply(pdf, records, total, cfg, doc_type, print)
    findings, dropped = res["errors"], res["by_hand"]
    if failed:                                  # never silent: these pages were not checked
        print(f"      ! NOT READ by the AI, please check by hand: page {', '.join(map(str, sorted(failed)))}")
        print("\n".join(f"  ! page {p}: {why}" for p, why in sorted(failed.items())))

    progress("[4/4] Marking the errors on the pages ...")
    apply_rules.turn_back(findings + dropped, records)

    progress("[4/4] Creating the report and the highlighted PDF ...")
    meta = {"pages": f"{len(numbers)} of {total}" + (" (partial run)" if len(numbers) < total else ""), "llm": cfg.get("llm", "model"),
            "time": f"{time.time() - t0:.0f}s", "reviewed_at": datetime.now().strftime("%d-%m-%Y %H:%M"), "not_read": sorted(failed),
            "doc_type": res["doc_type"], **batch_info(records, res["batch"])}
    xlsx, docx, marked = (out_dir / f"{stem}_review.xlsx", out_dir / f"{stem}_review.docx", out_dir / f"{stem}_highlighted.pdf")
    report.write_excel(xlsx, pdf.name, records, findings, res["status"], dropped, meta)
    report.write_word(docx, pdf.name, findings, res["status"], dropped, meta)
    boxes = report.write_pdf(marked, pdf, findings)   # errors only (user 2026-12-03: no 'Check by hand' marks)
    findings_json = out_dir / f"{stem}_findings.json"                  # for the web page (list + viewer)
    report.write_json(findings_json, findings, dropped, {**meta, "file": pdf.name, "total_pages": total})
    counts = {}
    for s in res["status"]:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    tracing.end_run({"errors": len(findings), "check_by_hand": len(dropped), "time_s": round(time.time() - t0)}, tokens=_tokens())
    return {"xlsx": xlsx, "docx": docx, "pdf": marked, "json": findings_json, "highlights": boxes, "findings": len(findings),
            "dropped": len(dropped), "rules": counts, "time": round(time.time() - t0), "not_read": sorted(failed)}


def main():
    ap = argparse.ArgumentParser(description="Review a scanned BMR PDF against the BMR review rules.")
    ap.add_argument("pdf")
    ap.add_argument("--pages", help="e.g. 1-20 or 5,9,20-25")
    ap.add_argument("--config", default=str(BASE / "config.ini"))
    ap.add_argument("--doc-type", choices=("auto", "bmr", "bpr"), default="auto",
                    help="rule set: auto (from the page headers), bmr or bpr")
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

    res = review(pdf, args.pages, args.config, progress=show, doc_type=args.doc_type)
    print(f"\nDone in {res['time']}s")
    print(f"  Findings : {res['findings']} (+ {res['dropped']} to check by hand)")
    print(f"  Rules    : {res['rules']}")
    print(f"  Excel    : {res['xlsx']}")
    print(f"  Word     : {res['docx']}")
    print(f"  PDF      : {res['pdf']} ({res['highlights']} highlights)")


if __name__ == "__main__":
    main()
