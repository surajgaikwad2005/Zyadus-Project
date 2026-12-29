"""Step 1 for a whole PDF: python -m step1_page.run "file.pdf" [--pages 1-20] [--reader adi|tesseract]

One process per CPU core, each page drawn once, one OCR per page. The result is saved (output/cache/<pdf>/step1.json): a second
run of the same PDF reads it back. No LLM call. The printed words come from Tesseract, or from Azure (config.ini, [step1] reader = adi)."""
import argparse
import hashlib
import json
import os
import re
import shutil
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, as_completed, wait
from pathlib import Path

VERSION = "27"                                               # change it when a rule of step 1 changes: saved results are then redone
ADI_VERSION = "7"                                            # the same for the rules that only work on ADI words (adi.py)
BATCH = re.compile(r"(?i)\bbatch\s*(?:no|number|n0)\b\.?\s*[:;.\-]?\s*([A-Z]{1,3}\s?[0-9OISB]{4,8})\b")
LABEL_TITLE = re.compile(r"(?i)^\W*(\w+\s+){0,2}label\b(?!.*(record|reconcil|issu|check|sheet|report))")      # a label on an annexure form
PAGE = re.compile(r"(?i)\bpage\s*(?:no\.?)?\s*[:;]?\s*(\d{1,3})\s*(?:of|0f)\s*(\d{1,3})")


CODE = re.compile(r"[A-Z]{1,3}[0-9OISB]{4,8}")


def batch_no(known, text):
    """The code after 'Batch No.', or printed below / right of the word 'Batch' in a title block."""
    m = BATCH.search(text)
    if m:
        return m.group(1).replace(" ", "")
    codes = [(t.strip(".,:;|"), b) for t, b in known if CODE.fullmatch(t.strip(".,:;|"))]
    near = [(abs(c[1] - b[1]) + abs(c[0] - b[0]), t) for w, b in known if re.match("(?i)batch$", w)
            for t, c in codes if -8 <= c[1] - b[1] <= 35 and -20 <= c[0] - b[0] <= 200]
    return min(near)[1] if near else ""


def plain(v):
    """A NumPy value (yes / no, number, list) as a normal one: JSON cannot save the others."""
    if hasattr(v, "tolist"):
        return v.tolist()
    raise TypeError(f"{type(v).__name__} cannot be saved")


def one_page(job):
    pdf, page_no, pictures, reader = job
    os.environ["OMP_THREAD_LIMIT"] = "1"                    # one core per Tesseract: many pages at once is faster than many cores on one
    import cv2
    import numpy as np
    from step1_page import batch_no as sharp
    from step1_page import adi, circles, covered, find_calc, find_cells, find_ink, find_strikes, join_cells, ocr, page_type, pen_lines, record_no, render, roles, shading, titles
    cv2.setNumThreads(1)
    rgb = render.page_image(pdf, page_no)
    kept = adi.saved(pdf, page_no) if reader == "adi" else None
    azure = adi.to_step1(kept["result"]) if kept else None
    words, turn = (azure["words"], azure["turn"]) if azure else ocr.read_words(rgb)       # printed words only: later steps take them as print
    if turn:
        rgb = np.ascontiguousarray(np.rot90(rgb, turn))
    bg = find_strikes.background(rgb)
    lines, pen = find_strikes.strike_lines(rgb, bg=bg)
    blue = find_strikes.blue_ink(rgb, bg, words)
    lines += find_strikes.vertical_strikes(blue)
    known = [(t, b) for t, b, c in words if c >= 30]
    text = " ".join(t for t, _ in known)
    long = find_strikes.long_strikes(lines)
    share = find_strikes.struck_share(long, known)
    away = find_strikes.written_away(blue, long)
    state, state_sure = find_strikes.struck(share, away, long, find_strikes.written_above(blue, long))
    marks = find_ink.pen_marks(rgb, bg, words, blue)
    hand, hand_sure = find_ink.handwriting(marks, state != "none")
    if azure and state == "none" and hand != bool(azure["hand"]):               # OpenCV and ADI do not agree: not sure, and never skipped as printed
        hand, hand_sure = True, False
    cells, info, rings, drawn = find_cells.table_cells(rgb, raw=True, tall=400), [], [], []
    if azure:                                               # the boxes are the ones of OpenCV; ADI gives the words, headings and what is written by hand
        drawn = pen_lines.pen_lines(rgb, bg, words, cells)
        cells, info = join_cells.opencv_only(cells, azure)
    clean = find_strikes.clean_strikes(pen | blue, find_strikes.long_strikes(lines), cells)
    written = find_ink.written_cells(rgb, bg, words, cells, marks, clean)
    kind = page_type.page_type(known)
    head_all = []
    if not kind["sure"] and not azure:                      # title not clear: the title block is read once more
        head_all = ocr.read_header(rgb)
        head = [(t, b) for t, b, c in head_all if c >= 30]
        end = max([b[3] for _, b in head], default=0)
        kind = page_type.page_type(head + [(t, b) for t, b in known if b[1] >= end])
    if azure:                                               # handwriting ADI read in a cell counts too
        if kind["type"] in ("bmr", "bpr", "annexure"):
            rings = circles.circled(rgb, words)                                   # a circled choice ("Production / (QA)") is an entry
            if rings and not hand:
                hand, hand_sure = True, False
            words, azure["hand"] = adi.handwritten(azure, cells)
        middle = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for t, b, c in azure["hand"] if re.search(r"\w", t)]
        middle += [((o["box"][0] + o["box"][2]) / 2, (o["box"][1] + o["box"][3]) / 2) for o in rings]
        written = sorted({*written, *(i for i, q in enumerate(cells) if any(q[0] <= x <= q[2] and q[1] <= y <= q[3] for x, y in middle))})
    if state == "full":
        calc, calc_sure, calc_why = False, state_sure, "page struck off"
    else:
        calc, calc_sure, calc_why = find_calc.calculation(find_calc.text_lines(known), find_calc.readable(text), kind["type"])
    number = PAGE.search(" ".join(t for t, b, c in words if b[1] < 230)) or PAGE.search(text)     # the header first, not a sentence
    title = titles.full_title([(t, b) for t, b, c in head_all or words if c >= 10], kind)
    if kind["type"] == "annexure" and LABEL_TITLE.search(title):
        kind = {**kind, "type": "label"}
    struck_by, look, batch = [], [[True, False, False]] * len(cells), adi.batch_no(words) if azure else batch_no(known, text)
    places = sharp.labels(words) or sharp.labels(head_all) if kind["type"] in ("bmr", "bpr") and not (azure and batch) else []       # P1 checks these pages: the number is read once more, sharper
    title_block, record, page_of = kind["type"] in ("bmr", "bpr"), "", []
    if azure:
        record, page_of, number = adi.record_no(words) if title_block else "", adi.page_of(words), None
        title_block = title_block and not (record and page_of)                  # nothing missing: no second read
    if title_block or hand or not hand_sure:
        fine = render.page_image(pdf, page_no, render.PICTURE_DPI)
    if title_block:                                         # P15: the number of the record and of the page, sharper too
        again = record_no.read(np.ascontiguousarray(np.rot90(fine, turn)), words)
        record, page_of = record or again[0], page_of or again[1]
    if places:
        batch = sharp.read(np.ascontiguousarray(np.rot90(fine, turn)), places) or batch
    top_no = ""
    if kind["type"] not in ("label", "printout") and not (kind["type"] in ("bmr", "bpr") and (record or batch)) and (hand or not hand_sure):      # P17: the number printed alone at the top of an issued form
        top_no = sharp.top_number(np.ascontiguousarray(np.rot90(fine, turn)), words)
    if hand or not hand_sure:                               # pages for Qwen: one sharp picture for all later steps, and which cells are empty / shaded
        if pictures:
            cv2.imencode(".jpg", fine[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tofile(str(Path(pictures) / f"{page_no}.jpg"))
        fine = np.ascontiguousarray(np.rot90(fine, turn))
        look = [[bool(v) for v in find_ink.look_at(fine, c)] for c in cells]
        if azure and cells:                                 # grey / struck off by a pen line: yes, no or "?" (Qwen decides in the call of the page)
            grey = shading.shaded(fine, cells)
            cover, groups = covered.covered(rgb, bg, words, cells, drawn, [q["table"] for q in info], azure["hand"])
            info = [{**q, "grey": g, "covered": c} for q, g, c in zip(info, grey, cover)]
            info = [{**q, **v} for q, v in zip(info, roles.roles(cells, info, words, azure["hand"], set(written), rings, look))]      # what each cell is for
            struck_by = [{**g, "lines": [drawn[i] for i in g["lines"]]} for g in groups]
    return {"page": page_no, "reader": "adi" if azure else "tesseract", "type": kind["type"], "type_sure": kind["sure"], "type_why": kind["why"], "title": title,
            "signature_log": titles.signature_log(known, kind["type"]), "turn": turn,
            "batch_no": batch, "top_no": top_no, "record_no": record, "page_x_of_y": page_of or ([int(v) for v in number.groups()] if number else []),
            "handwriting": hand, "handwriting_sure": hand_sure, "printed_only": not hand, "pen_marks": marks, "struck": state, "struck_sure": state_sure,
            "struck_share": round(share, 2), "written_away": away, "strikes": [[round(v) for v in ln] for ln in lines],
            "calculation": calc, "calculation_sure": calc_sure, "calculation_why": calc_why, "cells": cells, "look": look, "written_cells": written,
            **({"cell_info": info, "circled": rings, "pen_lines": drawn, "struck_by": struck_by} if azure else {}),
            "clean_strikes": [[round(v) for v in ln] for ln in clean], "words": words}


def safe_page(job):
    """one_page, tried twice: when memory is short PyMuPDF fails, so the PDF is closed (frees its memory) and opened again.
    -> the result, or {"page", "failed": reason} as plain text (an error of PyMuPDF itself cannot be sent to the main program)."""
    import gc
    from step1_page import render
    why = ""
    for wait_seconds in (0, 3):
        time.sleep(wait_seconds)
        try:
            return one_page(job)
        except Exception as e:
            why = f"{type(e).__name__}: {e}"[:300]
        finally:
            render.forget()
        render.close()
        gc.collect()
    return {"page": job[1], "failed": why}


def workers(size=0):
    """One per core (two left for the rest of the computer), fewer when memory is short: about 0.35 GB each, a little more for a big PDF
    (size in bytes; the pictures of a page are given back after every page). Then 1.5 GB stay free for the other programs."""
    n = max(1, (os.cpu_count() or 4) - 2)
    try:
        import psutil
        free = psutil.virtual_memory().available - (1.5e9 if size else 0)
        n = min(n, max(2, int(free / (0.35e9 + 0.25 * size))))
    except ImportError:
        n = min(n, 4)
    return n


def _pages(pdf, todo, pictures, reader, send, progress, pool):
    """The result of every page, in any order. Azure is asked for several pages at once; a page goes to a core as soon as its answer is there."""
    jobs = [(pdf, p, pictures, reader) for p in todo]
    if reader != "adi":
        yield from pool.map(safe_page, jobs)
        return
    from step1_page import adi, render
    missing, off = [j for j in jobs if not adi.saved(pdf, j[1])], []
    if missing and send:
        import httpx
        try:
            endpoint, key = adi.settings()
        except adi.Refused as e:
            off.append(str(e))

        def ask(client, job):
            if not off:
                try:
                    adi.fetch(client, endpoint, key, pdf, job[1])
                except adi.Refused as e:
                    off.append(str(e))
                except Exception as e:                      # this page only: Tesseract reads it
                    progress(f"ADI: page {job[1]} not read ({type(e).__name__}: {e}) - Tesseract is used")
            return job
        first = [pool.submit(safe_page, j) for j in jobs if j not in missing]
        with httpx.Client(timeout=60, follow_redirects=False) as client, ThreadPoolExecutor(adi.AT_ONCE) as threads:
            asks = {threads.submit(ask, client, j) for j in missing}
            waiting, first = asks | set(first), []
            while waiting:                                  # a finished page is given back at once, also while Azure still reads others
                ready, waiting = wait(waiting, return_when=FIRST_COMPLETED)
                for f in ready:
                    if f in asks:
                        waiting.add(pool.submit(safe_page, f.result()))
                    else:
                        yield f.result()
        render.close()
        if off:
            progress(f"ADI: not used - {off[0]}. Tesseract is used for the pages without an ADI answer")
    else:
        first = [pool.submit(safe_page, j) for j in jobs]
    for f in as_completed(first):
        yield f.result()


def run(pdf, pages=None, cache_dir=None, progress=print, pictures=None, reader=None, send=True, each=False):
    """-> {page number: result}. cache_dir: where step1.json is kept (None = nothing saved).
    pictures = folder for the page pictures of the later steps (None = they draw the pages themselves).
    each = True: the result of a page is also put into the folder pictures as soon as it is ready, with the line "READY <page>".
    reader = "adi" / "tesseract" (None = config.ini). send = False: only ADI answers that are already saved, nothing goes to Azure."""
    import pymupdf
    from step1_page import adi
    reader = reader or adi.reader()
    pdf = str(pdf)
    size = os.path.getsize(pdf)
    with pymupdf.open(pdf) as doc:
        pages = list(pages or range(1, len(doc) + 1))
    key = hashlib.sha1((f"{VERSION}|{size}" + (f"|adi{ADI_VERSION}" if reader == "adi" else "")).encode()).hexdigest()[:12]
    file = Path(cache_dir) / ("step1_adi.json" if reader == "adi" else "step1.json") if cache_dir else None
    done = {}
    if file and file.exists():
        old = json.loads(file.read_text(encoding="utf-8"))
        done = {int(k): v for k, v in old["pages"].items()} if old.get("key") == key else {}
        if reader == "adi" and send:                        # pages ADI could not read last time get another try
            done = {p: r for p, r in done.items() if r["reader"] == "adi"}
    parts = file.parent / "step1_parts" / key if file else None                # every finished page, until all are done: a stopped run goes on from here
    for part in parts.glob("*.json") if parts and parts.exists() else ():
        r = json.loads(part.read_text(encoding="utf-8"))
        if reader != "adi" or r["reader"] == "adi" or not send:
            done.setdefault(r["page"], r)
    todo = [p for p in pages if p not in done]
    if todo:
        n, t, before, failed = min(workers(size), len(todo)), time.time(), len(done), []
        progress(f"Step 1: {len(todo)} page(s), {n} at a time ...")

        def keep(r):
            done[r["page"]] = r
            text = json.dumps(r, ensure_ascii=False, default=plain)
            if parts:
                parts.mkdir(parents=True, exist_ok=True)
                new = parts / f"{r['page']}.new"
                new.write_text(text, encoding="utf-8")
                os.replace(new, parts / f"{r['page']}.json")                    # never half a file
            if each and pictures:
                (Path(pictures) / f"step1_{r['page']}.json").write_text(text, encoding="utf-8")
                progress(f"READY {r['page']}")
            progress(f"{len(done) - before}/{len(todo)} pages read")
        with ProcessPoolExecutor(n) as pool:
            for r in _pages(pdf, todo, pictures, reader, send, progress, pool):
                failed.append(r) if "failed" in r else keep(r)
        for r in failed:                                    # a last try, one page alone: now the memory of the others is free
            with ProcessPoolExecutor(1) as pool:
                again = pool.submit(safe_page, (pdf, r["page"], pictures, reader)).result()
            if "failed" in again:
                raise RuntimeError(f"page {r['page']} could not be read: {again['failed']}")
            keep(again)
        progress(f"Step 1: done in {time.time() - t:.0f}s")
    if file and (todo or parts.exists()):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"key": key, "pages": done}, ensure_ascii=False, default=plain), encoding="utf-8")
        shutil.rmtree(parts.parent, ignore_errors=True)                         # all in one file now
    return {p: done[p] for p in pages}


def main():
    ap = argparse.ArgumentParser(description="Step 1: page type, handwriting, strike-off, cells - no LLM")
    ap.add_argument("pdf")
    ap.add_argument("--pages", help="e.g. 1-20 or 5,9,20-25")
    ap.add_argument("--cache", help="used by read_pdf.py: folder for step1.json, no table is printed")
    ap.add_argument("--pictures", help="used by read_pdf.py: folder for the page pictures")
    ap.add_argument("--each", action="store_true", help="used by read_pdf.py: tells which page is ready")
    ap.add_argument("--reader", choices=("adi", "tesseract"), help="who reads the printed words (default: config.ini)")
    ap.add_argument("--saved-only", action="store_true", help="adi: only answers that are already saved, nothing is sent to Azure")
    a = ap.parse_args()
    pages = [n for part in (a.pages or "").split(",") if part
             for n in range(int(part.split("-")[0]), int(part.split("-")[-1]) + 1)]
    if a.cache:
        run(a.pdf, pages, a.cache, lambda text: print(text, flush=True), a.pictures, a.reader, not a.saved_only, a.each)
        return
    res = run(a.pdf, pages, Path(__file__).resolve().parent.parent / "output" / "cache" / Path(a.pdf).stem.replace(" ", "_"), reader=a.reader, send=not a.saved_only)
    mark = lambda sure: "" if sure else " ?"
    yes = lambda v, sure=True: ("yes" if v else "no") + mark(sure)
    print(f"{'page':>4}  {'type':<14}{'handwriting':<13}{'fully printed':<15}{'struck off':<12}{'signature log':<15}{'calculation':<13}{'cells':>5}  "
          f"{'batch no.':<11}{'why this type (title line)':<62}why calculation")
    for p, r in res.items():
        print(f"{p:>4}  {r['type'] + mark(r['type_sure']):<14}{yes(r['handwriting'], r['handwriting_sure']):<13}{yes(r['printed_only'], r['handwriting_sure'] or r['handwriting']):<15}"
              f"{r['struck'] + mark(r['struck_sure']):<12}{yes(r['signature_log']):<15}{yes(r['calculation'], r['calculation_sure']):<13}"
              f"{len(r['cells']):>5}  {r['batch_no']:<11}{r['title'][:60]:<62}{r['calculation_why'] if r['calculation'] else ''}")


if __name__ == "__main__":
    main()
