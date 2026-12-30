"""
ingest.py - prepare a PDF once: Azure DI (OCR, tables, handwriting) ->
document map -> search index. Everything is saved in cache/<pdf name>/.

Run:
  python ingest.py data\\my_document.pdf            build what is missing
  python ingest.py data\\my_document.pdf --force    rebuild map + index (Azure chunks are reused)
After this, use ask.py or run_excel.py on the same PDF - no Azure cost again.
"""
import argparse

import config
from core.doc_map import print_map
from core.document import Document
from core.tracing import init_tracing, note, trace_run, traced


@traced("ingest")
def run(pdf, force):
    doc = Document(pdf, config).ingest(force=force)
    note(metadata={"pages": doc.doc_map["pages"], "segments": len(doc.doc_map["segments"]),
                   "index_records": len(doc.records)})
    return doc


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Prepare a PDF (Azure DI + map + search index)")
    ap.add_argument("pdf", help="path to the PDF")
    ap.add_argument("--force", action="store_true", help="rebuild map and index")
    args = ap.parse_args()

    init_tracing(config.TRACING_ENABLED)
    with trace_run("ingest", session_id=config.TRACE_SESSION, tags=["ingest"],
                   metadata={"document": args.pdf}):
        doc = run(args.pdf, args.force)
    print()
    print_map(doc.doc_map)
    print(f"\nReady. Cache: {doc.dir}")
