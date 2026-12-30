"""
extract.py - give parameters, get EVERY value of each from the whole PDF, with page and evidence.

Run:
  python extract.py data\\my.pdf "sucrose net weight"
  python extract.py data\\my.pdf "sucrose net weight" "batch number" "start date"
  python extract.py data\\my.pdf --excel data\\params_input.xlsx
Output: output\\<pdf or excel name>_values.xlsx
  Parameter | Value | PDF page no | Remark (evidence)       one row per value
  yellow = please check (remark says why), red = not found
How it works: core/extract_all.py  (expand -> find -> filter -> read -> check)
"""
import argparse
import json
import re
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

import config
from core.document import Document
from core.excel_io import read_parameters
from core.extract_all import expand_parameters, extract_all
from core.llm import make_llm
from core.refsearch import page_ranges
from core.semantic import make_reranker
from core.tracing import init_tracing, note, trace_run, traced

REVIEW = PatternFill("solid", fgColor="FFF2CC")
MISSING = PatternFill("solid", fgColor="F8CBAD")


def clean(name):
    """'Duration (calculated)' -> 'Duration'"""
    for m in config.CALCULATED_MARKERS:
        name = re.sub(re.escape(m), "", name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()


def value_text(v):
    unit = (v.get("unit") or "").strip()
    return f"{v['value']} {unit}" if unit and unit.lower() not in v["value"].lower() else v["value"]


def remark(v):
    """'Co-sifting II - "Start Time (Hour)=09:27*" (handwritten) - check: ...'"""
    evidence = re.sub(r"^p\.\d+\s*[\w.]*\s*:?\s*", "", v["source_text"])
    parts = [f"{v['where']} - \"{evidence}\"" if v.get("where") else f"\"{evidence}\""]
    if v["handwritten"]:
        parts.append("(handwritten)")
    if v["status"] != "found":
        parts.append("- check: " + (v["note"] or "please verify"))
    return " ".join(parts)


def write_excel(rows, results, out):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Values"
    ws.append(["Parameter", "Value", "PDF page no", "Remark (evidence)"])
    for k, w in enumerate([34, 22, 12, 110], start=1):
        ws.cell(1, k).font = Font(bold=True)
        ws.column_dimensions[openpyxl.utils.get_column_letter(k)].width = w
    for name in rows:
        r = results[clean(name)]
        if not r["values"]:
            ws.append([name, "not found", "", f"no value found ({r['found']} places searched, "
                                                f"{r['sent']} read by the LLM)"])
            for c in ws[ws.max_row]:
                c.fill = MISSING
            continue
        for v in r["values"]:
            ws.append([name, value_text(v), page_ranges(v["pages"]), remark(v)])
            ws.cell(ws.max_row, 4).alignment = Alignment(wrap_text=True, vertical="top")
            if v["status"] != "found":
                for c in ws[ws.max_row]:
                    c.fill = REVIEW
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(out)


@traced("extract", as_type="agent")
def run(doc, llm, reranker, terms):
    expansions = expand_parameters(llm, terms, config.CACHE_DIR / "wordings.json") \
        if config.EXTRACT_EXPAND else {}
    vectors = doc.vectors                                      # None if embeddings are off
    settings = {"min_score": config.EXTRACT_MIN_SCORE, "key_share": config.EXTRACT_KEY_SHARE,
                "neighbor_rows": config.EXTRACT_NEIGHBOR_ROWS, "sem_min": config.EXTRACT_SEM_MIN,
                "sem_top": config.EXTRACT_SEM_TOP, "rerank_min": config.EXTRACT_RERANK_MIN,
                "keep_keyword": config.EXTRACT_KEEP_KEYWORD, "min_keep": config.EXTRACT_MIN_KEEP,
                "per_call": config.EXTRACT_SOURCES_PER_CALL, "min_conf": config.ANSWER_MIN_CONFIDENCE}
    results = {}
    for t in terms:
        print(f"\n{t}")
        results[t] = extract_all(doc.searcher, llm, t, expansion=expansions.get(t),
                                 synonyms=config.SEARCH_SYNONYMS, vectors=vectors,
                                 reranker=reranker, settings=settings)
    note(metadata={"parameters": len(terms),
                   "values": sum(len(r["values"]) for r in results.values()), **llm.usage})
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Every value of a parameter from the whole PDF")
    ap.add_argument("pdf")
    ap.add_argument("terms", nargs="*", help="parameter(s) to extract")
    ap.add_argument("--excel", help="Excel list of parameters (same formats as run_excel.py)")
    ap.add_argument("--out", help="output Excel (default output/<name>_values.xlsx)")
    args = ap.parse_args()

    rows = list(args.terms)                                  # what the user asked, in order
    if args.excel:
        rows += [p.name for p in read_parameters(args.excel, sheet=config.EXCEL_SHEET,
                                                 columns=config.EXCEL_COLUMNS,
                                                 calculated_markers=config.CALCULATED_MARKERS)]
    rows = [r.strip() for r in rows if r.strip()]
    if not rows:
        ap.error("give a parameter, or --excel file.xlsx")
    terms = list(dict.fromkeys(clean(r) for r in rows))      # each different name extracted once

    init_tracing(config.TRACING_ENABLED)
    doc = Document(args.pdf, config)
    if not doc.ingested:
        print("Preparing the PDF (Azure DI runs only if needed) ...")
        doc.ingest()
    llm = make_llm(config)
    if llm is None:
        raise SystemExit("No LLM configured - set VLLM_BASE_URL / VLLM_MODEL in .env")
    reranker = make_reranker(config)
    print(f"Meaning search: {config.EMBED_BACKEND or 'none'}   |   filter (reranker): "
          f"{config.RERANK_BACKEND or 'none'}   |   LLM: {config.VLLM_MODEL}")

    with trace_run("extract", session_id=config.TRACE_SESSION, tags=["extract"],
                   metadata={"document": doc.pdf.name, "parameters": len(terms)}):
        results = run(doc, llm, reranker, terms)

    print("\n" + "=" * 100)
    for t in terms:
        r = results[t]
        print(f"\n{t}   ->  {len(r['values'])} value(s)   ({r['found']} places found, {r['sent']} read)")
        for v in r["values"]:
            flag = "" if v["status"] == "found" else "   [check]"
            print(f"   p.{page_ranges(v['pages']):10} {value_text(v):18} {v['where'][:40]}{flag}")
        if not r["values"]:
            print("   not found")

    name = Path(args.excel).stem if args.excel else doc.pdf.stem
    out = Path(args.out) if args.out else config.OUTPUT_DIR / f"{name}_values.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_excel(rows, results, out)
    (doc.dir / "last_extract.json").write_text(json.dumps(results, indent=1, ensure_ascii=False,
                                                          default=str), encoding="utf-8")
    u = llm.usage
    print(f"\nLLM calls: {u['calls']}, tokens in/out: {u['input_tokens']}/{u['output_tokens']}")
    print(f"Saved -> {out}")
