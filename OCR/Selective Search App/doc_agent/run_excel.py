"""
run_excel.py - find every parameter of an Excel list in a PDF: ALL occurrences,
each with value, page and evidence.

Input Excel: either
  * a plain list - one parameter name per row in column A, or
  * blocks with a stage title above a "Parameter | Value | ..." header row
Run:
  python run_excel.py data\\my_document.pdf data\\params.xlsx
  python run_excel.py data\\my_document.pdf data\\params.xlsx --out output\\result.xlsx
Output (default): output\\<excel name>_results.xlsx
  Results          one row per parameter: values, pages, where, evidence, status
  All occurrences  one row per occurrence
  Document map     segments of the PDF
The PDF is ingested automatically the first time (Azure DI runs once).
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

import config
from core.answer import answer_questions
from core.document import Document
from core.excel_io import read_parameters
from core.excel_out import write_workbook
from core.llm import make_llm
from core.tracing import init_tracing, note, trace_run, traced


def search_text(name, markers):
    """'Duration (calculated)' -> 'Duration' (the marker is not part of the field name)."""
    for m in markers:
        name = re.sub(re.escape(m), "", name, flags=re.I)
    return name.strip() or name


@traced("run_excel", as_type="agent")
def run(doc, xlsx, out_path, llm):
    params = read_parameters(xlsx, sheet=config.EXCEL_SHEET, columns=config.EXCEL_COLUMNS,
                             calculated_markers=config.CALCULATED_MARKERS)
    uniq = len({(p.name.lower(), p.stage.lower()) for p in params})
    print(f"{len(params)} parameters ({uniq} different) from {Path(xlsx).name}")

    questions = [{"id": p.id, "question": search_text(p.name, config.CALCULATED_MARKERS),
                  "stage": p.stage} for p in params]
    results = answer_questions(questions, doc.searcher, llm, top_k=config.ANSWER_TOP_K,
                               neighbor_rows=config.ANSWER_NEIGHBOR_ROWS,
                               batch_size=config.ANSWER_BATCH_SIZE,
                               min_conf=config.ANSWER_MIN_CONFIDENCE)
    for p in params:                                   # calculated fields are usually not written
        if p.is_calculated and not results[p.id]["occurrences"]:
            results[p.id] = {**results[p.id], "note": "calculated field - not written in the document"}

    write_workbook(params, results, out_path, doc_map=doc.doc_map, source_name=doc.pdf.name)
    counts = Counter(r["status"] for r in results.values())
    note(metadata={"parameters": len(params), "different": uniq, **counts,
                   "occurrences": sum(len(r["occurrences"]) for r in results.values()),
                   **(llm.usage if llm else {})})
    return params, results, counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Find every parameter of an Excel list in a PDF")
    ap.add_argument("pdf")
    ap.add_argument("excel")
    ap.add_argument("--out", help="output file (default: output/<excel>_results.xlsx)")
    args = ap.parse_args()

    out = Path(args.out) if args.out else config.OUTPUT_DIR / f"{Path(args.excel).stem}_results.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)

    init_tracing(config.TRACING_ENABLED)
    doc = Document(args.pdf, config)
    if not doc.ingested:
        print("First time for this PDF - preparing it (Azure DI runs once) ...")
        doc.ingest()
    llm = make_llm(config)
    if llm is None:
        print("Note: no LLM configured (.env VLLM_*) - only the best search hits are listed.")

    with trace_run("run_excel", session_id=config.TRACE_SESSION, tags=["run_excel"],
                   metadata={"document": doc.pdf.name, "excel": Path(args.excel).name}):
        params, results, counts = run(doc, args.excel, out, llm)

    print(f"\n{'ID':5} {'PARAMETER':36} {'#':>2}  VALUES (page)")
    print("-" * 110)
    for p in params:
        r = results[p.id]
        vals = ", ".join(f"{o['value']} (p{o['page'] or '?'}{'' if o['status'] == 'found' else ' ?'})"
                         for o in r["occurrences"]) or f"- [{r['status']}]"
        print(f"{p.id:5} {p.name[:36]:36} {len(r['occurrences']):>2}  {vals[:64]}")
    print("\n" + ", ".join(f"{k}: {v}" for k, v in counts.most_common())
          + "   ('?' = occurrence needs review)")
    if llm:
        u = llm.usage
        print(f"LLM calls: {u['calls']}, tokens in/out: {u['input_tokens']}/{u['output_tokens']}")
    (doc.dir / "last_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False),
                                               encoding="utf-8")
    print(f"Saved -> {out}")
