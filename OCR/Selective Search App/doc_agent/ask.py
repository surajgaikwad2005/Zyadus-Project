"""
ask.py - ask any question about a PDF; get EVERY occurrence of the answer
with page and evidence.

Run:
  python ask.py data\\my_document.pdf "Who is the manufacturer of the blender?"
  python ask.py data\\my_document.pdf "Start time"
  python ask.py data\\my_document.pdf "Start time" --stage "Co-sift III"
  python ask.py data\\my_document.pdf                      (interactive: type questions)
  add --show-sources to see exactly what the LLM was given
The PDF is ingested automatically the first time (Azure DI runs once).
"""
import argparse

import config
from core.answer import _source_text, answer_questions, gather_sources
from core.document import Document
from core.llm import make_llm
from core.tracing import init_tracing, note, trace_run, traced


def show(r):
    print(f"\nQ: {r['question']}" + (f"   (stage: {r['stage']})" if r["stage"] else ""))
    occ = r["occurrences"]
    if not occ:
        print(f"A: (not found)   {r['note']}")
        return
    print(f"A: {len(occ)} occurrence(s)   [{r['status']}]")
    for k, o in enumerate(occ, start=1):
        unit = f" {o['unit']}" if o["unit"] else ""
        print(f"  {k}) {o['value']}{unit}   page {o['page']} | {o['where'] or o['section'][:40]}"
              f"   [{o['status']}]")
        hw = " | handwritten" if o["handwritten"] else ""
        conf = f" | OCR {o['confidence']:.2f}" if isinstance(o["confidence"], float) else ""
        print(f"     source: {o['source_text'][:180]}{hw}{conf}")
        if o["note"]:
            print(f"     note: {o['note']}")


@traced("ask", as_type="agent")
def ask(doc, llm, question, stage=None, show_sources=False):
    if show_sources:
        print("\nsources given to the LLM:")
        for rec, same in gather_sources(doc.searcher, question, stage, config.ANSWER_TOP_K,
                                        config.ANSWER_NEIGHBOR_ROWS):
            print("  -", _source_text(rec, same)[:200])
    r = answer_questions([{"id": "Q", "question": question, "stage": stage or ""}], doc.searcher, llm,
                         top_k=config.ANSWER_TOP_K, neighbor_rows=config.ANSWER_NEIGHBOR_ROWS,
                         batch_size=1, min_conf=config.ANSWER_MIN_CONFIDENCE, log=lambda *_: None)["Q"]
    note(metadata={"status": r["status"], "occurrences": len(r["occurrences"])})
    return r


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Ask questions about a PDF")
    ap.add_argument("pdf")
    ap.add_argument("question", nargs="?", help="leave out for interactive mode")
    ap.add_argument("--stage", help="optional context, e.g. a section or stage name")
    ap.add_argument("--show-sources", action="store_true")
    args = ap.parse_args()

    init_tracing(config.TRACING_ENABLED)
    doc = Document(args.pdf, config)
    if not doc.ingested:
        print("First time for this PDF - preparing it (Azure DI runs once) ...")
        doc.ingest()
    llm = make_llm(config)
    if llm is None:
        print("Note: no LLM configured (.env VLLM_*) - only the best search hits are listed.")

    while True:
        question = args.question or input("\nQuestion (empty = quit): ").strip()
        if not question:
            break
        with trace_run("ask", session_id=config.TRACE_SESSION, tags=["ask"],
                       metadata={"document": doc.pdf.name}):
            show(ask(doc, llm, question, args.stage, args.show_sources))
        if args.question:                     # one question given on the command line
            break
    if llm:
        u = llm.usage
        print(f"\nLLM calls: {u['calls']}, tokens in/out: {u['input_tokens']}/{u['output_tokens']}")
