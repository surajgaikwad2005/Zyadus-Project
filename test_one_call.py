"""
test_one_call.py  --  test: ONE LLM call reads the page + applies rules P1-P15 -> highlighted PDF.

The existing pipeline reads each page in TWO LLM calls (read_as_is + read_page).
This script replaces them with ONE call that returns both the plain-text copy AND
the structured JSON in a single response. Everything else (P1, P13, P7/P8/P15 focused
checks, rules, verify, highlighted PDF) is imported from the existing code unchanged.

Usage
-----
  python test_one_call.py input/bmr.pdf --page 10
  python test_one_call.py input/bmr.pdf --pages 1-5,10,15

Output
------
  output/<stem>_one_call_highlighted.pdf
  output/<stem>_one_call_findings.json

Delete those two files if the test is not useful.
"""
import argparse
import configparser
import json
import re
import sys
import time
from pathlib import Path

import pymupdf

# ── project root on sys.path so imports work ─────────────────────────────────
BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import report
import rules_check
import tracing
from memory import Memory
from page_reader import PageReader, pick_batch_ref, parse_json


# ═══════════════════════════════════════════════════════════════════════════════
# ONE-CALL PROMPT  (replaces read_as_is + read_page)
# ═══════════════════════════════════════════════════════════════════════════════
ONE_CALL_PROMPT = """\
You are reading ONE scanned page of a pharmaceutical batch manufacturing record (BMR).
Your job: return ONE JSON object that contains BOTH a plain-text copy of the page AND
the full structured extraction the review rules need.

Printed header read by OCR (may help): {header}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 1 — SCAN FOR STRIKE-OFF LINES FIRST
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Before copying anything: look over the WHOLE page for hand-drawn strike-off lines
(pen, usually blue), long straight or slightly curved lines marking tables "not
applicable". They often end with "NA" and a sign/date. ONE line often runs through
SEVERAL tables one under another. Find where each line starts and ends and every
table it passes through.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 2 — COPY THE PAGE  (goes into "page_text")
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Copy every row and cell of the page, top to bottom, left to right.
Use these marks inside the cell / line where they apply:

  [EMPTY]                         cell / field has NO ink at all
  [SIGNED: <initials> <date>]     any handwriting in a sign box; include the date
                                  written IN the same box, e.g. [SIGNED: Roh 20/06/24]
  [EMPTY - PAIR FILLED]           empty half of a Min/Max or Initial/Final pair
  [EMPTY - TABLE STRUCK]          empty cell in a table whose empty part is struck off
  [TABLE STRUCK: <how>]           written on the table heading when the whole empty
                                  part is covered by a strike line
  [WHOLE FORM STRUCK: <how>]      whole page / form is struck off
  [STRUCK: <what and how>]        a hand-drawn strike-off; write what it covers
  [ONE SIGN FOR ROWS a-b: ...]    one signature written across several rows
  [OVERWRITTEN: <new> over <old>] value written on top of an old value
  [CORRECTED: <old> struck, <new> written, sign/date: ...]
  [*]                             asterisk written next to a value

End the copy with THESE TWO BLOCKS (always, even if nothing is struck):

STRIKE MAP:
- WHOLE PAGE STRUCK: yes / no
- <table title> | STRUCK | <how>
- <table title> | COLUMNS STRUCK: <column names> | <how>
- <table title> | ROWS STRUCK: <row names> | <how>
- <table title> | OPEN

REAL BLANKS:
- <table title> | <row> | <column>   (only truly empty cells in OPEN parts)
- none   (if there are none)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 3 — FILL THE JSON FORM  (reading rules)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Use your page copy and the images to fill every field below.

sign_boxes: EVERY place a person must sign (Done by, Checked by, Verified by,
Reviewed by, Performed by, Recorded by, Approved by, Sign/Date).
  - signed = true for ANY pen ink in the box; false only for completely empty.
  - date = the date written IN the same box, digit by digit (dd/mm/yy). "" if none.
  - struck_off = true when the box is under a strike line or marked NA.
  - date_field = true if the form prints "Date" or "Sign/Date" for this box.
  - row_used = true if other cells of this row have entries.
  - ONE signature across multiple rows signs ALL those rows (signed=true for each).

readings: every measured / observed value (temperature, RH, DP, RPM, weight …).
  - ONE entry per written value.
  - limit = the EXACT printed limit for that parameter, copied character by character.
    "" if no limit is printed. NEVER invent a limit.
  - value = handwritten value exactly as written (keep minus sign, decimals).

calculations: any formula result on the page.
  - formula = the printed formula exactly as written.
  - inputs = every symbol with its value from the page.
  - written_result = the handwritten answer, digit by digit.

hold_times: only "Hold Time Period Verification" tables.
  - recorded = handwritten hold time; limit = printed "Standard Period".

tables: one entry per table / form block.
  - struck_off = true if the strike line covers the whole empty part.
  - struck_columns / struck_rows = only partially-struck columns / rows.
  - Copy the STRIKE MAP exactly: STRUCK -> struck_off=true; never change it.

blanks: cells / sections that should be filled but are completely empty AND not
  struck off. NEVER: header rows, sign boxes, struck tables, printed text,
  cells with any writing, paired empties when the other pair member is filled.

page_type values: product_info | bmr_step | dispensing | review_sheet |
  signature_log | equipment_printout | sampling | line_clearance |
  cleaning_checklist | polybag_record | qms_tracker | doc_review_sheet |
  attachment_summary | label | coa | other

RETURN ONLY the JSON below — no other text, no markdown fences.
Put your complete page copy (STEP 2 output) as the value of "page_text".

{
 "page_text": "<complete plain-text copy with marks and STRIKE MAP>",
 "page_type": "",
 "stage": "Dispensing | Granulation | Compression | Coating | Inspection | Packing | none",
 "section": "",
 "page_label": {"x": 0, "y": 0, "doc": ""},
 "batch_no": "",
 "key_dates": {
   "mfg_date": "", "exp_date": "", "commencement_date": "", "completion_date": "",
   "completion_sign_dates": [], "completion_field": false, "completion_bbox": [], "mfg_bbox": []
 },
 "steps": [{"name": "", "lot": "", "date": "", "start": "", "end": "", "mixes_materials": false, "bbox": []}],
 "readings": [{"name": "", "row": "", "limit": "", "value": "", "unit": "", "kind": "environment", "bbox": []}],
 "sign_boxes": [{"label": "", "section": "", "row": "", "signed": true, "struck_off": false,
                 "name": "", "date": "", "date_field": true, "row_date": "", "row_used": true, "bbox": []}],
 "tables": [{"title": "", "struck_off": false, "struck_columns": [], "struck_rows": [], "strike": "", "bbox": []}],
 "page_struck": false,
 "blanks": [{"field": "", "section": "", "table": "", "bbox": [], "section_bbox": []}],
 "corrections": [{"field": "", "issue": "", "seen": "", "bbox": []}],
 "calculations": [{"label": "", "result_name": "", "formula": "",
                   "inputs": [{"symbol": "", "means": "", "value": "", "source": ""}],
                   "written_result": "", "formula_printed": true, "limit": "", "bbox": []}],
 "variables": [{"name": "", "value": ""}],
 "hold_times": [{"label": "", "from_date": "", "to_date": "", "recorded": "", "limit": "", "bbox": []}],
 "yields": [{"label": "", "value": "", "limit": "", "bbox": []}],
 "materials": [{"name": "", "retest_or_expiry_date": "", "date_used": "", "bbox": []}],
 "balances": [{"id": "", "calibration_due": "", "date_used": "", "bbox": []}],
 "review": {
   "heading": "", "stage": "", "production_review_signed": false, "production_review_date": "",
   "qa_review_signed": false, "qa_review_date": "", "released_signed": false, "release_date": "",
   "released_to": "", "decision": "", "review_sheet_attached": "", "review_sheet_ref": "",
   "struck_off": false, "bbox": []
 },
 "signature_log": {
   "title": "", "area": "", "columns": [], "has_activity_column": false, "table_bbox": [],
   "rows": [{"emp_id": "", "name": "", "department": "", "date": "", "activity": "", "specimen_bbox": []}]
 },
 "printout": {
   "report": "", "equipment_id": "", "batch_no": "", "product": "", "start": "", "end": "",
   "set_time_min": "", "set_speed_rpm": "", "print_interval_min": "", "rows": [], "alarms": []
 },
 "qms": {"events_mentioned": false, "events": [], "numbers": []},
 "doc_review": [],
 "polybag_rows": []
}
"""


# ═══════════════════════════════════════════════════════════════════════════════
# PageReader subclass: override part_b with a single LLM call
# ═══════════════════════════════════════════════════════════════════════════════
class OneCallPageReader(PageReader):
    """Same as PageReader except part_b reads the page in ONE call instead of two."""

    def __init__(self, cfg, base_dir, pdf_path, use_llm=True):
        super().__init__(cfg, base_dir, pdf_path, use_llm)
        # override the cache key so one-call results are stored separately
        import hashlib
        self.key = hashlib.sha1(
            f"one_call_v1|{cfg.get('run', 'prompt_version')}|{self.model}|{ONE_CALL_PROMPT}".encode()
        ).hexdigest()[:12]

    def part_b(self, page_no, header, printed=False):
        """ONE LLM call: returns a JSON with page_text embedded (no separate read_as_is call)."""
        hint = ", ".join(f"{k}={v}" for k, v in header.items() if v) or "not readable"
        prompt = ONE_CALL_PROMPT.replace("{header}", hint)

        full = self.image(page_no, self.image_dpi)
        # send top + bottom halves as extra detail (same as the two-step does for read_page)
        dpi = self.cfg.getint("llm", "half_dpi", fallback=200)
        images = [
            ("text", "IMAGE 1 — FULL PAGE (use this for bbox values 0-1000):"), full,
            ("text", "IMAGE 2 — TOP HALF (more detail):"),
            self.crop(page_no, [0, 0, 1000, 540], pad=0, dpi=dpi),
            ("text", "IMAGE 3 — BOTTOM HALF (more detail):"),
            self.crop(page_no, [0, 460, 1000, 1000], pad=0, dpi=dpi),
        ]

        answer = None
        for _ in range(2):          # one retry if JSON is broken
            answer = self.ask(images, prompt, self.cfg.getint("llm", "max_tokens"))
            form = parse_json(answer)
            if form is not None:
                return form

        if self.client and answer:
            (self.cache_dir / f"page_{page_no:04d}_one_call_bad.txt").write_text(
                answer or "", encoding="utf-8"
            )
        return None


# ═══════════════════════════════════════════════════════════════════════════════
# Pipeline helpers (mirrors main._review but for a few pages)
# ═══════════════════════════════════════════════════════════════════════════════
def parse_pages(spec, total):
    if not spec:
        return list(range(1, total + 1))
    pages = set()
    for part in str(spec).split(","):
        a, _, b = part.strip().partition("-")
        pages.update(range(int(a), int(b or a) + 1))
    return sorted(p for p in pages if 1 <= p <= total)


def run_test(pdf_path, page_spec, config_path=None, out_dir=None):
    cfg = configparser.ConfigParser()
    cfg.read(config_path or BASE / "config.ini", encoding="utf-8")

    rules = json.loads((BASE / cfg.get("paths", "rules")).read_text(encoding="utf-8"))["rules"]
    import severity
    severity.apply(rules)
    rules = [r for r in rules if r.get("enabled", True)]
    for r in rules:
        if r["check"] == "no_blanks":
            r.setdefault("params", {})["source"] = cfg.get("run", "blank_detection", fallback="opencv")
        if r["check"] == "batch_same":
            r.setdefault("params", {})["header_height"] = cfg.getint("run", "header_height", fallback=450)

    pdf_path = Path(pdf_path)
    total = len(pymupdf.open(pdf_path))
    numbers = parse_pages(page_spec, total)
    workers = cfg.getint("run", "workers")

    out_dir = Path(out_dir or BASE / cfg.get("paths", "output"))
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"PDF  : {pdf_path.name}  ({total} pages total)")
    print(f"Pages: {numbers}")
    print(f"Mode : ONE-CALL page reading")

    # ── read pages with the new one-call reader ───────────────────────────────
    reader = OneCallPageReader(cfg, BASE, pdf_path)
    if reader.client:
        print(f"LLM  : {cfg.get('llm', 'model')}")
    else:
        print(f"LLM  : off ({reader.llm_error})")

    t0 = time.time()
    from concurrent.futures import ThreadPoolExecutor
    print(f"\n[1/4] Reading {len(numbers)} page(s) ...")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        records = list(pool.map(reader.read, numbers))
    for rec in records:
        print(f"      page {rec['page_no']:>3}  "
              f"page_type={((rec.get('llm') or {}).get('page_type') or 'unknown'):<20}  "
              f"sign_boxes={len((rec.get('llm') or {}).get('sign_boxes') or []):>3}  "
              f"readings={len((rec.get('llm') or {}).get('readings') or []):>3}")

    # ── P1: batch number ──────────────────────────────────────────────────────
    batch_ref, batch_src = pick_batch_ref(pdf_path.name, records)
    print(f"      P1 batch: {batch_ref or '?'} (from {batch_src})")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rec, res in zip(records, pool.map(lambda r: reader.header_batch(r, batch_ref), records)):
            rec["p1"] = res

    # ── P13: corrections ──────────────────────────────────────────────────────
    if reader.client and cfg.getboolean("run", "check_corrections", fallback=True):
        todo = [r for r in records if rules_check.has_handwriting(r)]
        print(f"      P13: {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(reader.find_corrections, todo)):
                rec["p13"] = res

    # ── P8: blank check ───────────────────────────────────────────────────────
    if reader.client and cfg.get("run", "blank_detection", fallback="") == "blank_check":
        from blank_check import BlankChecker
        checker = BlankChecker(reader, BASE, cfg)
        todo = [r for r in records
                if (r.get("llm") or {}).get("page_type") != "equipment_printout"
                and not (r.get("llm") or {}).get("page_struck")]
        print(f"      P8: blank check on {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(checker.check, todo)):
                rec["p8"] = res

    # ── P7: calculation check ─────────────────────────────────────────────────
    if reader.client and cfg.get("run", "calc_detection", fallback="") == "calc_check":
        from calc_check import CalcChecker
        calc = CalcChecker(reader, BASE, cfg)
        todo = [r for r in records
                if rules_check.has_handwriting(r)
                and (r.get("llm") or {}).get("page_type") != "equipment_printout"
                and not (r.get("llm") or {}).get("page_struck")]
        print(f"      P7: calc check on {len(todo)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(todo, pool.map(calc.check, todo)):
                if res is not None:
                    rec.setdefault("llm", {})["calculations"] = res

    # ── P15: page header ──────────────────────────────────────────────────────
    if reader.client and cfg.get("run", "page_detection", fallback="") == "page_header":
        from page_header import PageHeaderReader
        ph = PageHeaderReader(reader, BASE, cfg)
        print(f"      P15: header on {len(records)} page(s) ...")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec, res in zip(records, pool.map(ph.check, records)):
                rec["p15"] = res
        for rec in records:
            if not isinstance(rec["p15"], dict):
                rec["p15"] = ph.check(rec)

    # ── P5: signature log assignments ─────────────────────────────────────────
    p5 = next((r for r in rules if r["check"] == "signature_log"), None)
    assignments, logs = rules_check.p5_assignments(records) if p5 else ({}, {})
    for rec in records:
        rec["p5_boxes"] = [
            {"index": i, "log_page": lp, "log": logs[lp], "all": logs.get(0)}
            for lp, idx in assignments.get(rec["page_no"], {}).items() for i in idx
        ]

    # ── apply rules ───────────────────────────────────────────────────────────
    print("\n[2/4] Applying rules ...")
    mem = Memory(total, partial=len(numbers) < total)
    findings = []
    for rec in records:
        page_findings = rules_check.check_page(rec, mem, rules)
        findings += page_findings
        if page_findings:
            print(f"      page {rec['page_no']:>3}: {len(page_findings)} finding(s)")
    findings += rules_check.check_end(mem, rules)

    dropped = list(mem.dropped)

    # ── verify (second look) ──────────────────────────────────────────────────
    if reader.client and cfg.getboolean("run", "verify_findings"):
        from verify import Verifier
        n_verify = sum(1 for f in findings if f.get("verify"))
        print(f"\n[3/4] Second look on {n_verify} finding(s) ...")
        findings, more = Verifier(cfg, BASE, reader).run(findings)
        dropped += more
    else:
        print("\n[3/4] Second look skipped (LLM off or verify_findings=false)")

    findings = rules_check.merge_repeats(findings)
    findings += rules_check.release_decisions(findings, mem, rules)

    # ── report ────────────────────────────────────────────────────────────────
    print("\n[4/4] Writing output ...")
    stem = pdf_path.stem.replace(" ", "_")
    marked = out_dir / f"{stem}_one_call_highlighted.pdf"
    findings_json = out_dir / f"{stem}_one_call_findings.json"

    boxes = report.write_pdf(marked, pdf_path, findings)

    elapsed = round(time.time() - t0)
    meta = {
        "pages": f"{len(numbers)} of {total} (one-call test)",
        "llm": cfg.get("llm", "model") if reader.client else "off",
        "time": f"{elapsed}s",
        "mode": "one_call",
    }
    report.write_json(findings_json, findings, dropped, {**meta, "file": pdf_path.name, "total_pages": total})

    print(f"\nDone in {elapsed}s")
    print(f"  Findings : {len(findings)}  (dropped: {len(dropped)})")
    print(f"  PDF      : {marked}  ({boxes} highlights)")
    print(f"  JSON     : {findings_json}")
    print("\nCompare findings count + PDF highlights with the normal run.")
    print("Delete test output with:  del output\\*_one_call*")
    return {"findings": len(findings), "dropped": len(dropped), "pdf": marked, "json": findings_json}


# ═══════════════════════════════════════════════════════════════════════════════
# ▼▼▼  EDIT THESE TWO LINES TO CHANGE THE PDF AND PAGES  ▼▼▼
# ═══════════════════════════════════════════════════════════════════════════════

TEST_PDF   = BASE / "output/jobs/1e387bb2869c/bmr- Fosfomycin Tromethamine Granules - ZE40012.pdf"
TEST_PAGES = "25"          # single page: "10"  |  range: "1-5"  |  list: "1,5,10-15"  |  all: None

# ═══════════════════════════════════════════════════════════════════════════════
# CLI  (also works: python test_one_call.py path/to/bmr.pdf --page 10)
# ═══════════════════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser(
        description="One-call page reading test: reads page(s) with ONE LLM call and applies P1-P15 rules."
    )
    ap.add_argument("pdf",    nargs="?", help="Path to the BMR PDF  (default: TEST_PDF above)")
    ap.add_argument("--page",  type=int, help="Single page number (e.g. --page 10)")
    ap.add_argument("--pages", help="Page range (e.g. --pages 1-5 or --pages 1,5,10-15)")
    ap.add_argument("--config", default=str(BASE / "config.ini"))
    ap.add_argument("--out", default=None, help="Output directory (default: output/)")
    args = ap.parse_args()

    pdf = Path(args.pdf) if args.pdf else Path(TEST_PDF)
    if not pdf.exists():
        sys.exit(f"PDF not found: {pdf}")

    # CLI args override the hardcoded defaults above
    if args.page:
        page_spec = str(args.page)
    elif args.pages:
        page_spec = args.pages
    else:
        page_spec = TEST_PAGES          # use the hardcoded value

    run_test(pdf, page_spec, args.config, args.out)


if __name__ == "__main__":
    main()
