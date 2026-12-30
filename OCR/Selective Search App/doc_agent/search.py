"""
search.py - REFERENCE SEARCH: every place a term appears in the document,
scored and sorted. No LLM, no Azure call (uses the ingested index).

Run:
  python search.py data\\my.pdf "batch number"
  python search.py data\\my.pdf "batch number" "start date" "process order number"
  python search.py data\\my.pdf --terms data\\terms.xlsx           (one term per row, column A)
Options:
  --min-score 0.25   lower = more results (fewer misses, more noise)
  --highlight        also write a PDF with every hit boxed in colour (only hit pages)
  --full-pdf         highlighted PDF keeps ALL pages (bigger file)
  --no-values        don't search the values found next to labels
  --show 30          how many results to print per term (Excel always has all)
Output: output\\<pdf>_search.xlsx  (sheets "References" and "Summary")
        with --terms: output\\<excel>_search.xlsx, plus a first sheet "Parameters" =
        your input rows in the same order with the result beside each one
"""
import argparse
import re
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font

import config
from core.document import Document
from core.excel_io import read_parameters
from core.highlight import make_highlighted_pdf
from core.refsearch import find_references, page_ranges
from core.tracing import init_tracing, note, trace_run, traced


def clean_term(name):
    """'Duration (calculated)' -> 'Duration' (markers from config.ini [excel] calculated_markers)."""
    for m in config.CALCULATED_MARKERS:
        name = re.sub(re.escape(m), "", name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()


def write_parameters_sheet(wb, params, results, infos):
    """One row per row of the input Excel, in the same order, with the search result beside it."""
    ws = wb.create_sheet("Parameters", 0)
    head = ["Sr", "Stage", "Parameter (as in input)", "Searched as", "References", "Pages",
            "Value(s) next to label", "Best reference (page)", "Best reference text", "Score", "Note"]
    ws.append(head)
    for k, w in enumerate([5, 18, 34, 30, 11, 30, 22, 16, 70, 7, 34], start=1):
        ws.cell(1, k).font = Font(bold=True)
        ws.column_dimensions[openpyxl.utils.get_column_letter(k)].width = w
    for n, p in enumerate(params, start=1):
        term = clean_term(p.name)
        groups, info = results.get(term, []), infos.get(term, {"values": []})
        pages = sorted({pg for g in groups for pg in g["pages"]})
        best = groups[0] if groups else None
        note = []
        if p.is_calculated:
            note.append("calculated field - may not be written in the document")
        if not groups:
            note.append("no reference found")
        ws.append([n, p.stage, p.name, term, len(groups), page_ranges(pages),
                   ", ".join(info["values"]),
                   page_ranges(best["pages"]) if best else "",
                   best["text"] if best else "", best["score"] if best else "", "; ".join(note)])
        ws.cell(ws.max_row, 9).alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def write_excel(results, infos, out_path, source, params=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "References"
    head = ["Term", "Rank", "Score", "Pages", "Count", "Match", "Matched text / value", "Text",
            "Same line", "Section", "Segment", "Handwritten", "OCR conf."]
    ws.append(head)
    for k, w in enumerate([24, 6, 7, 14, 7, 10, 22, 70, 40, 30, 9, 11, 9], start=1):
        ws.cell(1, k).font = Font(bold=True)
        ws.column_dimensions[openpyxl.utils.get_column_letter(k)].width = w
    for term, groups in results.items():
        for rank, g in enumerate(groups, start=1):
            conf = g["conf"]
            ws.append([term, rank, g["score"], page_ranges(g["pages"]), len(g["pages"]), g["match"],
                       g["matched"], g["text"], g["same_line"], g["section"], g["segment"],
                       "yes" if g["handwritten"] else "", round(conf, 2) if isinstance(conf, float) else conf])
            ws.cell(ws.max_row, 8).alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    wsum = wb.create_sheet("Summary")
    wsum.append(["Term", "References", "Pages", "Searched as", "Values also searched", "Document"])
    for k, w in enumerate([24, 11, 60, 50, 30, 40], start=1):
        wsum.cell(1, k).font = Font(bold=True)
        wsum.column_dimensions[openpyxl.utils.get_column_letter(k)].width = w
    for term, groups in results.items():
        pages = sorted({p for g in groups for p in g["pages"]})
        wsum.append([term, len(groups), page_ranges(pages), ", ".join(infos[term]["searched"]),
                     ", ".join(infos[term]["values"]), source])
    if params:
        write_parameters_sheet(wb, params, results, infos)
    wb.save(out_path)


@traced("reference_search")
def run(doc, terms, min_score, values):
    results, infos = {}, {}
    for term in terms:
        groups, info = find_references(doc.searcher, term, synonyms=config.SEARCH_SYNONYMS,
                                       min_score=min_score, propagate_values=values,
                                       strong_score=config.REF_STRONG_SCORE,
                                       max_values=config.REF_MAX_VALUES)
        results[term], infos[term] = groups, info
    note(metadata={"terms": len(terms), "references": sum(len(g) for g in results.values())})
    return results, infos


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Find every reference to terms in a PDF")
    ap.add_argument("pdf")
    ap.add_argument("terms", nargs="*", help="one or more search terms")
    ap.add_argument("--terms", dest="terms_file", help="Excel with one term per row (column A)")
    ap.add_argument("--min-score", type=float, default=None)
    ap.add_argument("--highlight", action="store_true")
    ap.add_argument("--full-pdf", action="store_true")
    ap.add_argument("--no-values", action="store_true")
    ap.add_argument("--show", type=int, default=25)
    ap.add_argument("--out", help="Excel output (default output/<pdf>_search.xlsx)")
    args = ap.parse_args()

    terms, params = list(args.terms), []
    if args.terms_file:
        params = read_parameters(args.terms_file, sheet=config.EXCEL_SHEET, columns=config.EXCEL_COLUMNS,
                                 calculated_markers=config.CALCULATED_MARKERS)
        terms += [clean_term(p.name) for p in params]
    terms = list(dict.fromkeys(t.strip() for t in terms if t.strip()))   # repeated names searched once
    if not terms:
        ap.error("give at least one term, or --terms file.xlsx")

    init_tracing(config.TRACING_ENABLED)
    doc = Document(args.pdf, config)
    if not doc.ingested:
        print("First time for this PDF - preparing it (Azure DI runs once) ...")
        doc.ingest()
    min_score = args.min_score if args.min_score is not None else config.REF_MIN_SCORE

    with trace_run("search", session_id=config.TRACE_SESSION, tags=["search"],
                   metadata={"document": doc.pdf.name}):
        results, infos = run(doc, terms, min_score, not args.no_values)

    for term, groups in results.items():
        info = infos[term]
        pages = sorted({p for g in groups for p in g["pages"]})
        print(f"\nSEARCH: {term}   ({len(groups)} references on {len(pages)} pages)")
        if len(info["searched"]) > 1:
            print(f"  also searched: {', '.join(info['searched'][1:])}")
        if info["values"]:
            print(f"  values found next to the label, also searched: {', '.join(info['values'])}")
        print(f"  {'score':>5}  {'pages':14} {'match':8} text")
        for g in groups[:args.show]:
            hw = " (handwritten)" if g["handwritten"] else ""
            same = f"  || {g['same_line'][:40]}" if g["same_line"] else ""
            print(f"  {g['score']:5.2f}  {page_ranges(g['pages'])[:14]:14} {g['match'][:8]:8} "
                  f"{g['text'][:70]}{same}{hw}")
        if len(groups) > args.show:
            print(f"  ... {len(groups) - args.show} more in the Excel file")

    if args.out:
        out = Path(args.out)
    elif args.terms_file:
        out = config.OUTPUT_DIR / f"{Path(args.terms_file).stem}_search.xlsx"
    else:
        out = config.OUTPUT_DIR / f"{doc.pdf.stem}_search.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_excel(results, infos, out, doc.pdf.name, params)
    print(f"\nSaved -> {out}")

    if args.highlight:
        hp = out.with_name(f"{doc.pdf.stem}_search_highlighted.pdf")
        n = make_highlighted_pdf(doc.pdf, doc.page_sizes, results, hp, full=args.full_pdf)
        print(f"Highlighted PDF ({n} boxes) -> {hp}")
