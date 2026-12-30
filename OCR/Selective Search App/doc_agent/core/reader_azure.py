"""
core/reader_azure.py - read a PDF with Azure Document Intelligence.

Flow:  big PDF -> small chunk PDFs (core/pdf_chunks.py)
       -> each chunk sent to Azure ONCE, answer saved per chunk
       -> all chunk answers merged into one result (core/di_merge.py)

If the run stops half-way (network error), just run again: chunks that are
already saved are NOT sent again (no double cost).
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential

from core.di_merge import merge_results
from core.pdf_chunks import make_chunks
from core.tracing import note, traced


@traced("azure_di.chunk", as_type="tool")
def analyze_chunk(client, chunk_file, model, features, locale=None):
    """Send ONE small PDF to Azure and return its answer as a dict."""
    t0 = time.time()
    with open(chunk_file, "rb") as f:
        poller = client.begin_analyze_document(
            model,
            body=f,
            features=features or None,
            locale=locale or None,          # language hint, e.g. "en-IN"; empty = Azure detects it
            # Offsets count characters the way Python does, so
            # result["content"][offset:offset+length] is exact.
            string_index_type="unicodeCodePoint",
            connection_timeout=60,          # seconds to connect
            read_timeout=600,               # seconds to wait for a response
        )
        result = poller.result().as_dict()
    note(metadata={"chunk": Path(chunk_file).name,
                   "pages_analysed": len(result.get("pages") or []),
                   "seconds": round(time.time() - t0, 1)})
    return result


@traced("azure_di.analyze_document", as_type="chain")
def analyze_document(pdf_path, endpoint, key, model="prebuilt-layout", pages=None,
                     features=None, chunk_pages=5, work_dir="cache", locale=None,
                     parallel=4, on_sent=None, log=print):
    """
    parallel: chunks in flight at once (Azure S0 allows 15 analyze requests / second by default).
    on_sent(chunk_name, pages_billed): called after each chunk Azure actually analysed (not for
    reused answers) - used to write the cost ledger.
    """
    if not endpoint or not key:
        raise ValueError("AZURE_DI_ENDPOINT / AZURE_DI_KEY missing - check your .env file")
    if not Path(pdf_path).exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}\n"
                                f"Put the file in the data folder, or fix 'pdf_file' in config.ini.")

    work_dir = Path(work_dir)
    chunks = make_chunks(pdf_path, pages, chunk_pages, work_dir / "chunks")
    total_pages = sum(len(c["pages"]) for c in chunks)
    print(f"{Path(pdf_path).name}: {total_pages} page(s) in {len(chunks)} chunk(s) "
          f"of up to {chunk_pages} pages")

    client = DocumentIntelligenceClient(endpoint=endpoint, credential=AzureKeyCredential(key))
    # one answers folder per feature set: answers WITH keyValuePairs are not mixed
    # with older answers without it (and old answers stay reusable)
    # (and a language hint gives its own folder too)
    answers_dir = work_dir / ("di_chunks" + ("_" + "_".join(sorted(features)) if features else "")
                              + (f"_loc-{locale}" if locale else ""))
    answers_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    answer_of = {i: answers_dir / (c["file"].stem + ".json") for i, c in enumerate(chunks)}
    todo = [i for i in answer_of if not answer_of[i].exists()]
    reused = len(chunks) - len(todo)
    if reused:
        log(f"Azure: {reused} of {len(chunks)} chunk(s) already read earlier - reused, not paid again")
    if todo:
        log(f"Azure: sending {len(todo)} chunk(s), {parallel} at a time ...")

    sent, done, failed = 0, 0, []
    counter = threading.Lock()

    def work(i):
        nonlocal sent, done
        c = chunks[i]
        t = time.time()
        result = analyze_chunk(client, c["file"], model, features, locale)
        answer_of[i].write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        billed = len(result.get("pages") or []) or len(c["pages"])
        if on_sent:
            on_sent(c["file"].name, billed)
        with counter:
            sent += billed
            done += 1
            k = done
        eta = (time.time() - t0) / k * (len(todo) - k)
        log(f"Azure [{k}/{len(todo)}] pages {c['pages'][0]}-{c['pages'][-1]} read in {time.time() - t:.0f}s"
            + (f" - about {eta / 60:.0f} min left" if k < len(todo) else ""))

    if todo:
        with ThreadPoolExecutor(max_workers=max(1, int(parallel or 1))) as pool:
            futures = {pool.submit(work, i): i for i in todo}
            for fut in as_completed(futures):
                try:
                    fut.result()
                except Exception as e:                 # the others keep running; their answers are saved
                    c = chunks[futures[fut]]
                    failed.append(f"pages {c['pages'][0]}-{c['pages'][-1]}: {type(e).__name__}: {e}")
        if failed:
            raise RuntimeError(f"{len(failed)} chunk(s) failed (run again - the {len(todo) - len(failed)} finished "
                               f"chunk(s) are kept and will not be re-sent):\n  " + "\n  ".join(failed[:5]))

    parts = [(json.loads(answer_of[i].read_text(encoding="utf-8")), c["pages"]) for i, c in enumerate(chunks)]
    merged = merge_results(parts)
    merged["_docAgent"] = {"source": Path(pdf_path).name, "pages": pages or "all",
                           "chunk_pages": chunk_pages, "features": sorted(features or []), "locale": locale or ""}
    note(metadata={"file": Path(pdf_path).name, "pages_total": total_pages,
                   "pages_sent_to_azure_now": sent, "chunks": len(chunks),
                   "seconds": round(time.time() - t0, 1)})
    log(f"Merged {len(parts)} chunk(s): {len(merged.get('pages', []))} pages, "
        f"{len(merged.get('tables', []))} tables. Sent to Azure this run: {sent} page(s).")
    return merged


def save_result(result, out_path):
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def load_result(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
