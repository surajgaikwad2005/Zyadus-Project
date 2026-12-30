"""
doc_agent/web_api.py - "Selective search" in the BMR Review web page.

The user opens Selective search on the start page, uploads a PDF (the same upload as the review:
POST /inspect) and gets the parameters of the reference Excel (doc_agent/templates/, e.g.
BMR_selective_extraction_guidance), all selected; fields can be unselected or added. From each
Excel row the agent reads the parameter, its stage, unit, reference PDF page(s) and BMR section -
NEVER the Value column (answer key).

  REFERENCE PAGES (core/guided.py)   each parameter is read on its reference page(s), with its
  stage + section telling which entry of the page it is. All places on those pages that hold the
  value are listed, the best first. Only the value of a key-value pair is kept, never the key.
  Calculated parameters carry the written values they were worked out from ("inputs", boxed too).
  Fields typed by the user (no reference page) are searched in the whole PDF (core/extract_all.py).

The user then reviews each parameter in the web page (correct / wrong / edit / pick another
value / under review) and exports the Excel: ONE sheet, the reference sheet in the same layout
with its colour coding removed, its Value column filled with the reviewed values, plus a
"Confidence" column and a "Review" column (filled, highlighted, only for values left under review).

Mounted by app.py:  from doc_agent.web_api import router;  app.include_router(router)

    POST /extract/prepare/{job_id}         right after the upload: cached -> {"state": "ready", "cached": true}
                                           (skipped); else Azure DI + map + index start -> {"state": "running"}
    GET  /extract/prepare/{job_id}         {"state": none | queued | running | ready | error, "message", "cached"}
    GET  /extract/templates                reference Excels -> [{id, name, fields}]
    GET  /extract/templates/{id}/fields    its rows (for the field picker): [{id, name, stage, pages, section}]
    POST /extract/start/{job_id}           form: template, fields (optional JSON list of row ids "r22" /
                                           names, or {id?, name, pages?, section?} - page(s) and section
                                           set by the user replace the reference ones), whole ("1" = also list every value in the whole PDF,
                                           off by default) -> {"xid"}
    GET  /extract/status/{xid}             {"state": queued | running | partial | done | error, "message"}
                                           partial = reference pages done (can be reviewed), whole PDF running
    GET  /extract/result/{xid}             items (+ values, boxes 0-1000), whole-PDF values, review
    POST /extract/review/{xid}             JSON {item, decision: correct|wrong|edited|review|null, vid?, value?}
                                           review = keep the suggested value, still under review
    GET  /extract/pdf/{xid}                the PDF for the viewer
    GET  /extract/download/{xid}           the reviewed Excel (built at download time; 409 until every
                                           parameter is reviewed)
    GET  /extract/recent                   last searches

    GET  /extract/costs                    cost ledger: Azure pages + LLM tokens, in USD (config.ini [costs])
    GET  /extract/cache                    PDFs already read by Azure

Azure DI reads a PDF once; the result is cached in doc_agent/cache/<pdf>/, found again by the
PDF's SHA-256 (source.json, core/doc_cache.py) - the same PDF uploaded again, under any name, costs
nothing on Azure: only the LLM part runs.
"""
import json
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, Form
from fastapi.responses import FileResponse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:                     # doc_agent's modules: config, core.*, extract
    sys.path.insert(0, str(HERE))
if str(HERE.parent) not in sys.path:              # app_errors.py (error codes shared with app.py)
    sys.path.append(str(HERE.parent))

from app_errors import AppError, job_error        # noqa: E402

import config                                     # noqa: E402  (doc_agent/config.py)
import extract as cli                             # noqa: E402  clean(), value_text()
from core import cost                             # noqa: E402
from core.doc_cache import list_cached            # noqa: E402
from core.document import Document, safe_name     # noqa: E402
from core.extract_all import expand_parameters, extract_all   # noqa: E402
from core.guided import guided_extract, parse_pages, read_reference, strip_key   # noqa: E402
from core.integrity import check_values                                          # noqa: E402
from core.llm import make_llm                     # noqa: E402
from core.refsearch import page_ranges            # noqa: E402
from core.semantic import make_reranker           # noqa: E402
from core.tracing import init_tracing, trace_run  # noqa: E402

APP_JOBS = HERE.parent / "output" / "jobs"        # where the web page's /inspect saves the PDF
TEMPLATES = HERE / "templates"                    # one reference Excel per document type
RUNS = HERE / "output" / "web"                    # one folder per search: result.json, review.json, Excel
RUNS.mkdir(parents=True, exist_ok=True)

router = APIRouter(prefix="/extract", tags=["Search fields"])
RUNNER = ThreadPoolExecutor(max_workers=1)        # one search at a time (the LLM is the bottleneck)
PREP = ThreadPoolExecutor(max_workers=1)          # one PDF processed (Azure DI + index) at a time, right after upload
runs, lock = {}, threading.Lock()
preps = {}                                        # job_id -> {state, message, cached, azure_pages, azure_usd}
_tracing = {"on": None}


# ------------------------------------------------------------------ reference Excels
def _templates():
    """templates/*.xlsx -> [{id, name, path}]; names from templates/templates.json if given."""
    try:
        labels = json.loads((TEMPLATES / "templates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        labels = {}
    out = []
    for p in sorted(TEMPLATES.glob("*.xlsx")):
        if p.name.startswith("~$"):               # Excel's lock file while the workbook is open
            continue
        out.append({"id": p.name, "name": labels.get(p.name) or p.stem.replace("_", " "), "path": p})
    return out


def _template(tpl_id):
    return next((t for t in _templates() if t["id"] == tpl_id), None)


def _items(xlsx):
    """Reference rows (parameter, stage, unit, pages, section) - never the values."""
    return read_reference(xlsx, config.EXCEL_SHEET, config.EXCEL_COLUMNS, config.CALCULATED_MARKERS, cli.clean)


@router.get("/templates")
def templates():
    out = []
    for t in _templates():
        try:
            n = len(_items(t["path"]))
        except Exception:                         # a broken Excel is listed, not fatal
            n = 0
        out.append({"id": t["id"], "name": t["name"], "fields": n})
    return out


@router.get("/templates/{tpl_id}/fields")
def template_fields(tpl_id: str):
    """The rows of one reference Excel - for the field picker on the start page."""
    tpl = _template(tpl_id)
    if tpl is None:
        raise AppError("SS-401")
    return [{"id": it["id"], "name": it["name"], "stage": it["stage"], "pages": page_ranges(it["pages"]),
             "section": it["section"], "critical": bool(it.get("critical"))} for it in _items(tpl["path"])]


def _pick_items(tpl, chosen):
    """
    Rows to search: all, or the chosen ones. Each chosen entry is a row id ('r22') / name, or an object
    {id?, name, pages?, section?}: the page(s) and BMR section the user set in the web page replace the
    reference ones. Names not in the list are added fields: searched on their pages if given, else the whole PDF.
    """
    items = _items(tpl["path"]) if tpl else []
    if chosen is None:
        return items
    by_id = {it["id"]: it for it in items}
    out, seen, n = [], set(), 0
    for c in chosen:
        over = c if isinstance(c, dict) else {}
        key_in = over.get("id") or over.get("name") or ("" if over else c)
        c = re.sub(r"\s+", " ", str(key_in or "")).strip()[:120]
        if c in by_id:
            hits = [by_id[c]]
        else:
            hits = [it for it in items if it["name"].lower() == c.lower()]
        if not hits and cli.clean(c):              # typed by the user: no reference row
            n += 1
            hits = [{"id": f"c{n}", "row": None, "stage": "Added fields", "name": c, "term": cli.clean(c),
                     "unit": "", "pages": [], "section": "", "handwritten": False, "calculated": False,
                     "custom": True}]
        for it in hits:
            if "pages" in over or "section" in over:   # set by the user: replaces the reference
                it = dict(it)
                if "pages" in over:
                    it["pages"] = parse_pages(str(over.get("pages") or ""))
                if "section" in over:
                    it["section"] = re.sub(r"\s+", " ", str(over.get("section") or "")).strip()[:160]
                it["ref_edited"] = not it.get("custom")
            if "critical" in over:                     # critical flag set / cleared in the web page (OC-04)
                it = dict(it, critical=bool(over.get("critical")))
            key = it["id"] if not it.get("custom") else "c:" + it["term"].lower()
            if key not in seen:
                seen.add(key)
                out.append(it)
    return out


# ------------------------------------------------------------------ the search (background)
def _set(xid, **kw):
    with lock:
        runs.setdefault(xid, {}).update(kw)


def _norm_box(box, size, pad=4):
    """Azure units -> [x0, y0, x1, y1] in 0..1000 of the page (as the review's error boxes)."""
    if not box or not size or not size[0] or not size[1]:
        return None
    w, h = size
    x0, y0, x1, y1 = box[0] / w * 1000, box[1] / h * 1000, box[2] / w * 1000, box[3] / h * 1000
    return [round(max(0, x0 - pad), 1), round(max(0, y0 - pad), 1),
            round(min(1000, x1 + pad), 1), round(min(1000, y1 + pad), 1)]


def _evidence(v):
    """'p.12 4.3 [..]: Start Time=09:27* || same line: ...' -> the text without the page prefix."""
    return re.sub(r"^p\.\d+\s*[\w.]*\s*(\[[^\]]*\])?\s*:?\s*", "", v.get("source_text") or "")


def _vdict(v, vid, sizes, ref_pages=None):
    page = v.get("page") or (v.get("pages") or [None])[0]
    pages = v.get("pages") or [page]
    conf = v.get("confidence")
    inputs = [{"value": x["value"], "page": x["page"], "bbox": _norm_box(x.get("box"), sizes.get(x["page"])),
               "confidence": round(x["confidence"], 3) if isinstance(x.get("confidence"), (int, float)) else None}
              for x in v.get("inputs") or []]
    return {"id": vid, "value": v["value"], "text": cli.value_text(v), "unit": v.get("unit"),
            "page": page, "pages": pages, "pages_text": page_ranges(pages),
            "label": v.get("label") or "", "where": v.get("where") or "", "section": v.get("section") or "",
            "evidence": _evidence(v), "handwritten": bool(v.get("handwritten")),
            "confidence": round(conf, 3) if isinstance(conf, (int, float)) else None,
            "status": v.get("status") or "found", "note": v.get("note") or "", "calc": v.get("calc") or "",
            "best": bool(v.get("best")), "on_ref": (page in ref_pages) if ref_pages else None,
            "bbox": _norm_box(v.get("box"), sizes.get(page)),
            "integrity": v.get("integrity"),           # OC-05: overwritten / struck / scribbled (core/integrity.py)
            "inputs": [x for x in inputs if x["bbox"]]}   # calculated: the written values it was worked out from


def _values_only(item, values):
    """Key-value pairs: keep only the value ('Batch No.: A2283' -> 'A2283'); a value that is the key itself goes."""
    out = []
    for v in values:
        val = strip_key(v.get("value"), [item["term"], item["name"]], [v.get("label")])
        if val:
            out.append(dict(v, value=val))
    return out


def _status(values):
    return "found" if any(x["status"] == "found" for x in values) else "needs_review" if values else "not_found"


def _settings():
    return {"min_score": config.EXTRACT_MIN_SCORE, "key_share": config.EXTRACT_KEY_SHARE,
            "neighbor_rows": config.EXTRACT_NEIGHBOR_ROWS, "sem_min": config.EXTRACT_SEM_MIN,
            "sem_top": config.EXTRACT_SEM_TOP, "rerank_min": config.EXTRACT_RERANK_MIN,
            "keep_keyword": config.EXTRACT_KEEP_KEYWORD, "min_keep": config.EXTRACT_MIN_KEEP,
            "per_call": config.EXTRACT_SOURCES_PER_CALL, "min_conf": config.ANSWER_REVIEW_BELOW}


def _write_result(folder, meta, items, whole):
    (folder / "result.json").write_text(json.dumps({"meta": meta, "items": items, "whole": whole},
                                                   ensure_ascii=False, indent=1), encoding="utf-8")
    _save_meta(folder, meta)


def _run(xid, pdf, items, folder, whole_pdf, prep=None):
    t0 = time.time()
    _set(xid, state="running", message="Starting ...")
    try:
        _set(xid, message="Checking whether this PDF was read before ...")
        doc = Document(pdf, config)                    # cache folder found by the PDF's SHA-256
        azure_cached = doc.di_path.exists()
        if prep:                                       # processed right after upload: carry its Azure cost over
            azure_cached = bool(prep.get("azure_cached"))
            doc.azure_pages_sent = prep.get("azure_pages") or 0
            doc.azure_usd = prep.get("azure_usd") or 0.0
        if not doc.ingested:
            _set(xid, message="Reading the PDF (Azure Document Intelligence, first time for this PDF) ..."
                 if not azure_cached else "Preparing the search index (pages read earlier) ...")
            doc.ingest(log=lambda s: (print(s), _ui_message(s) and _set(xid, message=_ui_message(s))))
        else:
            print(f"[extract {xid}] {pdf.name}: cached in {doc.dir.name} - Azure skipped")

        llm = make_llm(config)
        if llm is None:
            raise RuntimeError("No LLM configured - set VLLM_BASE_URL / VLLM_MODEL in doc_agent/.env")
        if _tracing["on"] is None:
            _tracing["on"] = init_tracing(config.TRACING_ENABLED)
        sizes, settings = doc.page_sizes, _settings()
        meta = _meta(folder)

        with trace_run("extract_web", session_id=config.TRACE_SESSION, tags=["extract", "web"],
                       metadata={"document": pdf.name, "parameters": len(items), "whole": whole_pdf}):
            # other ways each parameter may be written (one small LLM call per 10 names, cached)
            expansions = {}
            if config.EXTRACT_EXPAND:
                _set(xid, message="Finding how each field may be written ...")
                terms = list(dict.fromkeys(it["term"] for it in items))
                expansions = expand_parameters(llm, terms, Path(config.CACHE_DIR) / "wordings.json")

            # ---- 1. reference pages
            guided = guided_extract(
                doc.searcher, llm,
                [dict(it, wordings=(expansions.get(it["term"]) or {}).get("wordings") or [])
                 for it in items if it.get("pages")],
                min_conf=config.ANSWER_REVIEW_BELOW,
                progress=lambda k, n, what: _set(xid, message=f"Reference pages - step {k} of {n}: {what}"))

            # parameters without a reference page (typed by the user): whole PDF, also for sheet 1
            free = [it for it in items if not it.get("pages")]
            whole_raw = {}
            reranker = make_reranker(config) if free or whole_pdf else None

            def whole(term):
                key = term.lower()
                if key not in whole_raw:
                    whole_raw[key] = extract_all(doc.searcher, llm, term, expansion=expansions.get(term),
                                                 synonyms=config.SEARCH_SYNONYMS, vectors=doc.vectors,
                                                 reranker=reranker, settings=settings)
                return whole_raw[key]

            for k, it in enumerate(free, start=1):
                _set(xid, message=f"Field without a reference page {k} of {len(free)}: {it['term']} (whole PDF)")
                r = whole(it["term"])
                guided[it["id"]] = {"values": [dict(v, best=(j == 0)) for j, v in enumerate(_values_only(it, r["values"]))],
                                    "pages_read": [], "note": "no reference page - searched the whole PDF"}

            # OC-05: each handwritten best value looked at for overwriting / strike-through (cached per value)
            if config.INTEGRITY_CHECK:
                _set(xid, message="Checking handwritten values for overwriting / strike-through ...")
                try:
                    check_values(llm, pdf, sizes, [g["values"][0] for g in guided.values() if g["values"]], doc.dir,
                                 batch=config.INTEGRITY_BATCH, min_confidence=config.INTEGRITY_MIN_CONFIDENCE)
                except Exception as e:                 # never stops the search: the values stay as they are
                    print(f"overwrite check failed: {e}")

            out_items = []
            for it in items:
                g = guided.get(it["id"]) or {"values": [], "pages_read": [], "note": ""}
                ref = set(it.get("pages") or [])
                values = [_vdict(v, f"{it['id']}.{j}", sizes, ref) for j, v in enumerate(g["values"], start=1)]
                critical = bool(it.get("critical"))
                if critical and values:                # OC-04: a person checks it, whatever the confidence
                    best = next((v for v in values if v["best"]), values[0])
                    best["status"] = "needs_review"
                    best["note"] = "; ".join(filter(None, [best["note"], "critical field - check it one by one"]))
                out_items.append({
                    "id": it["id"], "row": it.get("row"), "stage": it.get("stage") or "", "name": it["name"],
                    "term": it["term"], "unit_ref": it.get("unit") or "", "pages_ref": it.get("pages") or [],
                    "pages_ref_text": page_ranges(it.get("pages") or []), "section_ref": it.get("section") or "",
                    "calculated": bool(it.get("calculated")), "custom": bool(it.get("custom")),
                    "ref_edited": bool(it.get("ref_edited")), "critical": critical,
                    "pages_read": sorted(set(g["pages_read"])), "note": g["note"],
                    "status": "needs_review" if critical and values else _status(values), "values": values})

            counts = {s: sum(1 for x in out_items if x["status"] == s) for s in ("found", "needs_review", "not_found")}
            meta.update({"counts": counts, "values": sum(len(x["values"]) for x in out_items),
                         "total_pages": meta.get("total_pages") or len(sizes), "whole": whole_pdf,
                         "whole_state": "running" if whole_pdf else "off", "time_ref_s": round(time.time() - t0)})

            # ---- 2. whole PDF (sheet 2) - the reference result can already be reviewed meanwhile
            whole_out = {}
            if whole_pdf:
                meta["state"] = "partial"
                _write_result(folder, meta, out_items, whole_out)
                _set(xid, state="partial", message="Reference pages done - now searching the whole PDF ...")
                terms = list(dict.fromkeys(it["term"] for it in items))
                for k, t in enumerate(terms, start=1):
                    _set(xid, message=f"Whole PDF - field {k} of {len(terms)}: {t}", done=k - 1, total=len(terms))
                    print(f"\n[extract {xid}] whole PDF: {t}")
                    whole(t)
                for k, t in enumerate(terms, start=1):
                    r = whole_raw[t.lower()]
                    it = next(x for x in items if x["term"] == t)
                    whole_out[t.lower()] = {"term": t, "found": r["found"], "sent": r["sent"],
                                            "values": [_vdict(v, f"W{k}.{j}", sizes)
                                                       for j, v in enumerate(_values_only(it, r["values"]), start=1)]}

        meta.update({"state": "done", "whole_state": "done" if whole_pdf else "off",
                     "time_s": round(time.time() - t0), "llm": dict(llm.usage),
                     "cost": _run_cost(xid, doc, llm, azure_cached),
                     "finished": datetime.now().isoformat(timespec="seconds")})
        _write_result(folder, meta, out_items, whole_out)
        _set(xid, state="done", message=f"Done in {meta['time_s']}s - {counts['found']} of {len(out_items)} "
                                        f"parameters found on their reference pages")
    except Exception as e:                            # shown on the web page instead of a silent failure
        import traceback
        traceback.print_exc()
        meta = _meta(folder)
        if meta.get("state") == "partial":             # reference result stays usable
            meta.update({"state": "done", "whole_state": "error", "error": f"{type(e).__name__}: {e}"})
            _save_meta(folder, meta)
            res = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            _write_result(folder, meta, res["items"], res.get("whole") or {})
            code, text = job_error("JOB-603", e)
            _set(xid, state="done", message=text, code=code)
            return
        code, text = job_error("JOB-602", e)
        _set(xid, state="error", message=text, code=code)
        meta.update({"state": "error", "error": text, "error_code": code})
        _save_meta(folder, meta)


def _run_cost(xid, doc, llm, azure_cached):
    """This search's cost: Azure pages billed now (0 when cached) + LLM tokens; LLM part written to the ledger."""
    u = llm.usage
    llm_usd = cost.llm_usd(config, u["input_tokens"], u["output_tokens"])
    cost.record(config, kind="llm", doc=(doc.sha256 or "")[:16], file=doc.pdf.name, run=xid, model=llm.model,
                calls=u["calls"], input_tokens=u["input_tokens"], output_tokens=u["output_tokens"],
                usd=round(llm_usd, 5))
    # cost is not shown on the web page - printed here, in the server console
    print(f"[cost {xid}] {doc.pdf.name}: Azure {doc.azure_pages_sent} page(s) ${doc.azure_usd:.4f}"
          f"{' (processed earlier)' if azure_cached and not doc.azure_pages_sent else ''} | "
          f"LLM {u['calls']} call(s), {u['input_tokens']:,} in + {u['output_tokens']:,} out tokens ${llm_usd:.4f} | "
          f"total ${doc.azure_usd + llm_usd:.4f}")
    return {"azure_cached": azure_cached, "azure_pages": doc.azure_pages_sent,
            "azure_usd": round(doc.azure_usd, 4), "llm_calls": u["calls"],
            "llm_tokens": u["input_tokens"] + u["output_tokens"], "llm_usd": round(llm_usd, 4),
            "total_usd": round(doc.azure_usd + llm_usd, 4)}


def _ui_message(s):
    """A progress line for the web page - cost lines ('... billed this run, about $1.23') stay in the console."""
    s = str(s).strip()
    return None if ("$" in s or "billed" in s.lower()) else s[:200]


def _meta(folder):
    try:
        return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_meta(folder, meta):
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def _review(folder):
    try:
        return json.loads((folder / "review.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _folder(xid):
    if not re.fullmatch(r"[0-9a-f]{12}", xid or ""):
        raise AppError("SS-402")
    folder = RUNS / xid
    if not folder.is_dir():
        raise AppError("SS-402")
    return folder


def _source_pdf(job_id):
    """The PDF the page uploaded with /inspect (output/jobs/<job_id>/<name>.pdf)."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        raise AppError("UP-103")
    pdfs = [p for p in (APP_JOBS / job_id).glob("*.pdf")
            if not re.search(r"_(highlighted|reviewed)\.pdf$", p.name, re.I)]
    if not pdfs:
        raise AppError("UP-103")
    return pdfs[0]


def _load_result(folder):
    data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    if "items" not in data:                            # searches made before reference pages were used
        data["items"] = [{"id": f["id"], "row": None, "stage": f.get("stage") or "", "name": f["name"],
                          "term": f.get("term") or f["name"], "unit_ref": "", "pages_ref": [], "pages_ref_text": "",
                          "section_ref": "", "calculated": False, "custom": True, "pages_read": [],
                          "note": "older search - whole PDF", "status": f["status"],
                          "values": [dict(v, best=(j == 0), text=v["value"]) for j, v in enumerate(f["values"])]}
                         for f in data.pop("fields", [])]
        data["whole"] = {}
    return data


# ------------------------------------------------------------------ the reviewed Excel
def _final(item, review, values_by_id):
    """(value text, page, confidence, review text, evidence) of one parameter after the user's review."""
    r = review.get(item["id"]) or {}
    d = r.get("decision")
    best = next((v for v in item["values"] if v.get("best")), item["values"][0] if item["values"] else None)
    chosen = values_by_id.get(r.get("vid")) or best
    if d == "edited":
        return (r.get("value") or "", r.get("page") or (chosen or {}).get("page"), None, "Edited by reviewer",
                ("was: " + chosen["text"]) if chosen else "")
    if d == "wrong":
        return ("", None, None, "Wrong - no correct value", "")
    if d == "review":                                  # suggested value kept, still to be confirmed
        return ((chosen or {}).get("value", ""), (chosen or {}).get("page"), (chosen or {}).get("confidence"),
                "Under review", (chosen or {}).get("evidence", ""))
    if chosen is None:
        return ("", None, None, "Not found", item.get("note") or "not found on the reference page(s)")
    ev = chosen["evidence"]
    notes = [n for n in (chosen.get("note") or "").split("; ") if n]
    if chosen.get("calc") and not any(n.startswith("calculated:") for n in notes):
        notes.insert(0, "calculated: " + chosen["calc"])
    if notes:
        ev += "  (" + "; ".join(notes) + ")"
    text = "Correct (confirmed)" if d == "correct" else "Not reviewed"
    if d == "correct" and chosen is not best:
        text = "Correct (another value chosen)"
    return (chosen["value"], chosen["page"], chosen.get("confidence"), text, ev)


def _cell_value(text):
    """'104.278' -> (104.278, '0.000'); '30' -> (30, '0'); anything else stays text."""
    t = str(text).strip()
    if re.fullmatch(r"-?\d+", t):
        return int(t), "0"
    if re.fullmatch(r"-?\d+\.\d+", t):
        return float(t), "0." + "0" * len(t.split(".")[1])
    return t, None


_STATUS_TEXT = {"Correct (confirmed)": "Accepted", "Correct (another value chosen)": "Accepted (other value)",
                "Edited by reviewer": "Edited", "Wrong - no correct value": "Wrong - no value",
                "Not found": "Not found", "Under review": "Under review", "Not reviewed": "Not reviewed"}


def _export(folder, data, review, tpl_path):
    """
    One sheet: the reference sheet (same layout), its Value column filled with the reviewed values
    (the answer key is cleared first) and two more columns after Section:
      Confidence  the confidence of each value
      Review      the review status of every row: Accepted / Accepted (other value) / Edited /
                  Wrong - no value / Not found / Under review (highlighted); a critical field
                  gets "Critical · " in front (always checked one by one)
    Row 1 (inserted above everything): "Reviewer | <name>" - once for the sheet, not per parameter.
    Page / section the user changed before the search are written in their columns too.
    The template's colour coding (row fills + their legend) is removed; header / title rows keep their look.
    """
    import copy

    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    review_fill = PatternFill("solid", fgColor="FFC000")      # the one colour in the export: values under review
    review_font = Font(bold=True, color="3D2C00")

    items = data["items"]
    values_by_id = {v["id"]: v for it in items for v in it["values"]}
    values_by_id.update({v["id"]: v for w in (data.get("whole") or {}).values() for v in w["values"]})
    by_row = {it["row"]: it for it in items if it.get("row")}

    if tpl_path and Path(tpl_path).is_file():
        wb = openpyxl.load_workbook(tpl_path)
        sheet = next((it.get("sheet") for it in _items(tpl_path)), None)
        ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
        for other in [s for s in wb.worksheets if s is not ws]:
            wb.remove(other)
        refs = _items(tpl_path)
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Values"
        ws.append(["Parameter", "Value", "Unit", "PDF page", "Section"])
        refs = []

    ins = 6                                            # Confidence (F), Review (G), Reviewer (H) after the Section column
    header_rows = sorted({_header_row(ws, r["row"]) for r in refs} - {None}) or [1]
    title_rows = {m.min_row for m in ws.merged_cells.ranges if m.min_col == 1}   # stage titles (Dispensing, ...)

    # no colour coding: data cells lose their fill; anything right of the table (the colour legend) goes
    for row in ws.iter_rows():
        for c in row:
            if c.column >= ins:
                c.value = None
                c.fill = PatternFill()
            elif c.row not in header_rows and c.row not in title_rows:
                c.fill = PatternFill()

    ws.insert_cols(ins, 2)
    ws.column_dimensions[get_column_letter(ins)].width = 13
    ws.column_dimensions[get_column_letter(ins + 1)].width = 16
    for hr in header_rows:                             # same look as the template's header cells
        src = ws.cell(hr, ins - 1)
        for k, name in enumerate(("Confidence", "Review")):
            c = ws.cell(hr, ins + k, name)
            c.font, c.fill, c.border, c.alignment = (copy.copy(src.font), copy.copy(src.fill),
                                                     copy.copy(src.border), copy.copy(src.alignment))

    def fill_row(row, vcol, item):
        val, _page, conf, rtext, _ev = _final(item, review, values_by_id)
        if item.get("unit_ref"):                       # '5 min' / '28.12 Kg' -> 5 / 28.12: the unit has its own column
            m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[A-Za-z%][A-Za-z%./ ]{0,9}[,.]?\s*", str(val))
            if m:
                val = m.group(1)
        cell = ws.cell(row, vcol)
        v, fmt = _cell_value(val) if val != "" else (None, None)
        cell.value = v
        if fmt:
            cell.number_format = fmt
        elif v is not None:
            cell.number_format = "@"
        cc = ws.cell(row, ins, round(conf * 100) / 100 if isinstance(conf, (int, float)) and val != "" else None)
        cc.number_format = "0%"
        rc = ws.cell(row, ins + 1)
        src = ws.cell(row, ins - 1)                    # borders / font like the row's Section cell
        for c in (cc, rc):
            c.border, c.font, c.alignment = copy.copy(src.border), copy.copy(src.font), copy.copy(src.alignment)
        crit = "Critical" if item.get("critical") else ""   # OC-04: checked one by one by the reviewer
        status = _STATUS_TEXT.get(rtext, rtext)        # every row gets its review status
        rc.value = f"{crit} · {status[0].lower() + status[1:]}" if crit else status
        if rtext == "Under review":
            rc.fill, rc.font = review_fill, review_font

    for ref in refs:                                   # every reference row: answer key removed, then filled
        vcol = ref["cols"].get("value")
        if not vcol:
            continue
        ws.cell(ref["row"], vcol).value = None
        item = by_row.get(ref["row"])
        if item:
            fill_row(ref["row"], vcol, item)
            if item.get("ref_edited"):                 # page / section changed by the user before the search
                pcol, scol = ref["cols"].get("page"), ref["cols"].get("section")
                if pcol:
                    p = item.get("pages_ref_text") or ""
                    ws.cell(ref["row"], pcol).value = int(p) if p.isdigit() else (p or None)
                if scol:
                    ws.cell(ref["row"], scol).value = item.get("section_ref") or None
    extra = [it for it in items if not it.get("row")]  # fields added by the user: below the sheet
    if extra:
        r0 = ws.max_row + 2
        ws.cell(r0, 1, "Added fields").font = Font(bold=True)
        ws.append(["Parameter", "Value", "Unit", "PDF page", "Section", "Confidence", "Review"])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
        for it in extra:
            ws.append([it["name"], None, "", it.get("pages_ref_text") or "whole PDF", it.get("section_ref") or ""])
            fill_row(ws.max_row, 2, it)

    _reviewer_row(ws, _reviewers(folder, review))
    out = folder / f"{safe_name(Path(data['meta'].get('file') or 'result').stem)}_reviewed.xlsx"
    wb.save(out)
    return out


def _reviewer_row(ws, name):
    """OC-07: the reviewer is per sheet, not per parameter - one row at the very top, the parameters below.
    openpyxl's insert_rows moves cells (with their style) but not merged ranges / row heights: shifted here."""
    from openpyxl.styles import Font
    merged = [m.coord for m in ws.merged_cells.ranges]
    for m in merged:
        ws.unmerge_cells(m)
    heights = {r: d.height for r, d in ws.row_dimensions.items() if d.height}
    ws.insert_rows(1)
    for m in merged:
        a, b = m.split(":")
        ws.merge_cells(f"{_row_shift(a)}:{_row_shift(b)}")
    for r in heights:
        ws.row_dimensions[r].height = None
    for r, h in heights.items():
        ws.row_dimensions[r + 1].height = h
    ws.cell(1, 1, "Reviewer").font = Font(bold=True)
    ws.cell(1, 2, name or None).font = Font(bold=True)


def _row_shift(ref, by=1):
    m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
    return f"{m.group(1)}{int(m.group(2)) + by}"


def _reviewers(folder, review):
    """Who reviewed this sheet: the names on the current decisions (normally one), in order of first decision."""
    current = {e.get("by") for e in review.values() if isinstance(e, dict) and e.get("by")}
    order = [e.get("by") for e in _review_log(folder)] + sorted(current)
    return ", ".join(dict.fromkeys(n for n in order if n in current))


def _header_row(ws, row):
    """The 'Parameter | Value ...' row above a parameter row."""
    for r in range(row - 1, 0, -1):
        if str(ws.cell(r, 1).value or "").strip().lower() in config.EXCEL_COLUMNS.get("parameter", ["parameter"]):
            return r
    return None


# ------------------------------------------------------------------ processing right after upload
def _set_prep(job_id, **kw):
    with lock:
        preps.setdefault(job_id, {}).update(kw)


def _prepare(job_id, pdf):
    """Background: Azure DI (only if not cached) -> document map -> search index, for the PDF just uploaded."""
    _set_prep(job_id, state="running", message="Checking whether this PDF was processed before ...")
    try:
        doc = Document(pdf, config)                    # cache folder found by the PDF's SHA-256
        azure_cached = doc.di_path.exists()
        if doc.ingested:                               # another upload got there first
            _set_prep(job_id, state="ready", cached=True, azure_cached=True, azure_pages=0, azure_usd=0.0,
                      message="Already processed - ready to search")
            return
        _set_prep(job_id, message="Preparing the search index (pages read earlier) ..." if azure_cached
                  else "Reading the PDF (Azure Document Intelligence, first time for this PDF) ...")
        doc.ingest(log=lambda s: (print(s), _ui_message(s) and _set_prep(job_id, message=_ui_message(s))))
        print(f"[cost prepare {job_id}] {pdf.name}: Azure {doc.azure_pages_sent} page(s) ${doc.azure_usd:.4f}"
              f"{' (pages read earlier)' if azure_cached else ''}")
        _set_prep(job_id, state="ready", cached=False, azure_cached=azure_cached,
                  azure_pages=doc.azure_pages_sent, azure_usd=doc.azure_usd,
                  message="Processed - ready to search")
    except Exception as e:
        import traceback
        traceback.print_exc()
        code, text = job_error("JOB-605", e)
        _set_prep(job_id, state="error", message=text, code=code)


@router.post("/prepare/{job_id}")
def prepare(job_id: str):
    """Step 1b, right after /inspect: is this PDF already processed (cache found by its SHA-256)?
    Yes -> {"state": "ready", "cached": true} at once (Azure skipped). No -> Azure DI + map + index start in the
    background: {"state": "running"}; follow it with GET /extract/prepare/{job_id}."""
    pdf = _source_pdf(job_id)
    with lock:
        cur = dict(preps.get(job_id) or {})
    if cur.get("state") in ("queued", "running", "ready"):
        return {"job_id": job_id, **cur}
    try:
        doc = Document(pdf, config)
        ingested = doc.ingested
    except Exception as e:
        code, text = job_error("JOB-605", e)
        _set_prep(job_id, state="error", message=text, code=code)
        return {"job_id": job_id, **preps[job_id]}
    if ingested:
        print(f"[prepare {job_id}] {pdf.name}: cached in {doc.dir.name} - processing skipped")
        _set_prep(job_id, state="ready", cached=True, azure_cached=True, azure_pages=0, azure_usd=0.0,
                  message="Already processed - ready to search", folder=doc.dir.name)
    else:
        _set_prep(job_id, state="queued", cached=False, message="Waiting to process the PDF ...")
        PREP.submit(_prepare, job_id, pdf)
    with lock:
        return {"job_id": job_id, **preps[job_id]}


@router.get("/prepare/{job_id}")
def prepare_status(job_id: str):
    """{"state": none | queued | running | ready | error, "message", "cached"} of the PDF processing."""
    _source_pdf(job_id)                                # 404 (UP-103) if the upload is gone
    with lock:
        cur = dict(preps.get(job_id) or {})
    return {"job_id": job_id, **(cur or {"state": "none", "message": "Not processed yet"})}


# ------------------------------------------------------------------ endpoints
@router.post("/start/{job_id}")
def start(job_id: str, template: str = Form(""), fields: str = Form(""), whole: str = Form("0")):
    """fields (optional): JSON list of row ids ('r22') or names - only these are searched (quick tests).
    Names not in the list are searched in the whole PDF. whole='1': also list every value of each
    parameter in the whole PDF (shown in the web page as 'elsewhere in the PDF'; slower)."""
    pdf = _source_pdf(job_id)
    tpls = _templates()
    tpl = next((t for t in tpls if t["id"] == template), None) or (tpls[0] if tpls and not template else None)
    chosen = None
    if fields.strip():
        try:
            chosen = json.loads(fields)
            assert isinstance(chosen, list)
        except (ValueError, AssertionError):
            raise AppError("SS-403")
    if tpl is None and not chosen:
        raise AppError("SS-404" if tpls else "SS-405")
    picked = _pick_items(tpl, chosen)
    if not picked:
        raise AppError("SS-406")
    if len(picked) > 400:
        raise AppError("SS-407")
    whole_pdf = whole.strip() not in ("0", "false", "")
    every = tpl is not None and len(picked) == len(_items(tpl["path"])) and not any(it.get("custom") for it in picked)
    label = (tpl["name"] if tpl else "Custom fields") if every else \
        f"{len(picked)} selected field{'s' if len(picked) != 1 else ''}" + (f" ({tpl['name']})" if tpl else "")
    try:
        import pymupdf
        with pymupdf.open(pdf) as d:
            total = d.page_count
    except Exception:
        raise AppError("UP-102")
    beyond = [it["name"] for it in picked if any(p > total for p in it.get("pages") or [])]
    if beyond:
        raise AppError("SS-408", total=total, names=", ".join(beyond[:5]))
    xid = uuid.uuid4().hex[:12]
    folder = RUNS / xid
    folder.mkdir(parents=True)
    meta = {"xid": xid, "job_id": job_id, "file": pdf.name, "src": str(pdf), "template": tpl["id"] if tpl else "",
            "template_name": label, "fields_asked": [it["name"] for it in picked], "total_pages": total,
            "whole": whole_pdf, "state": "queued", "created": datetime.now().isoformat(timespec="seconds")}
    _save_meta(folder, meta)
    _set(xid, state="queued", message="Waiting to start ...", file=pdf.name)
    with lock:
        prep = dict(preps[job_id]) if (preps.get(job_id) or {}).get("state") == "ready" else None
    RUNNER.submit(_run, xid, pdf, picked, folder, whole_pdf, prep)
    return {"xid": xid, "file": pdf.name, "template": label, "fields": len(picked), "total_pages": total,
            "whole": whole_pdf}


@router.get("/status/{xid}")
def status(xid: str):
    folder = _folder(xid)
    with lock:
        run = dict(runs.get(xid) or {})
    if not run:                                       # finished before a server restart
        meta = _meta(folder)
        st = meta.get("state")
        run = {"state": "done" if st in ("done", "partial") else "error",
               "message": meta.get("error") or ("Done" if st == "done" else
                                                "Whole-PDF search stopped (server restarted)" if st == "partial"
                                                else "Stopped (server restarted)"),
               "file": meta.get("file")}
        if run["state"] == "error":
            run["code"] = meta.get("error_code") or "JOB-604"
    return {"xid": xid, **run}


@router.get("/result/{xid}")
def result(xid: str):
    folder = _folder(xid)
    if not (folder / "result.json").exists():
        raise AppError("SS-409")
    data = _load_result(folder)
    data["review"] = _review(folder)
    with lock:
        live = (runs.get(xid) or {}).get("state")
    if live is None and data["meta"].get("state") == "partial":     # server restarted during the whole-PDF part
        data["meta"]["whole_state"] = "error"
    return data


def _review_entry(body):
    """(item id, entry or None) from one decision {item, decision: correct | wrong | edited | review | null, vid?, value?, page?}."""
    item, decision = str(body.get("item") or ""), body.get("decision")
    if not re.fullmatch(r"[rc]\d{1,5}", item):
        raise AppError("PR-501")
    if decision not in (None, "correct", "wrong", "edited", "review"):
        raise AppError("PR-502")
    if decision is None:
        return item, None
    entry = {"decision": decision, "at": datetime.now().isoformat(timespec="seconds")}
    if body.get("vid"):
        entry["vid"] = re.sub(r"[^\w.]", "", str(body["vid"]))[:20]
    if decision == "edited":
        entry["value"] = str(body.get("value") or "").strip()[:200]
        if not entry["value"]:
            raise AppError("PR-503")
        try:
            entry["page"] = int(body["page"]) if body.get("page") not in (None, "") else None
        except (TypeError, ValueError):
            raise AppError("PR-504")
    return item, entry


@router.post("/review/{xid}")
def review(xid: str, body: dict = Body(...)):
    """A reviewer decision {by, item, decision, vid?, value?, page?} - or several: {by, "bulk": [decision, ...]}.
    by = the reviewer's name (required). Each change is also appended to review_log.jsonl (audit trail)."""
    folder = _folder(xid)
    by = re.sub(r"\s+", " ", str(body.get("by") or "")).strip()[:60]   # OC-07: who decided
    if not by:
        raise AppError("PR-507")
    bulk = isinstance(body.get("bulk"), list)
    entries = [_review_entry(b) for b in (body["bulk"] if bulk else [body])]
    for _item, e in entries:
        if e:
            e["by"] = by
            if bulk:
                e["bulk"] = True
    if bulk:                                           # OC-04: a critical field is confirmed one by one
        crit = {it["id"]: it["name"] for it in _load_result(folder)["items"] if it.get("critical")}
        hit = [crit[i] for i, e in entries if i in crit and e and e["decision"] == "correct"]
        if hit:
            raise AppError("PR-506", names=", ".join(hit[:5]))
    now = datetime.now().isoformat(timespec="seconds")
    with lock:
        rev = _review(folder)
        log = []
        for item, entry in entries:
            before = rev.get(item) or {}
            if entry is None:
                rev.pop(item, None)
            else:
                rev[item] = entry
            # OC-07: every change is appended, nothing is overwritten (who, when, what, what it was before)
            log.append({"at": now, "by": by, "item": item, "decision": (entry or {}).get("decision") or "cleared",
                        "vid": (entry or {}).get("vid"), "value": (entry or {}).get("value"),
                        "page": (entry or {}).get("page"), "bulk": bulk,
                        "before": before.get("decision"), "before_value": before.get("value"),
                        "before_by": before.get("by")})
        (folder / "review.json").write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")
        with open(folder / "review_log.jsonl", "a", encoding="utf-8") as f:
            for line in log:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return {"ok": True, "review": rev}


def _review_log(folder):
    """The append-only decision history of a run (oldest first)."""
    p = folder / "review_log.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                                   # a half-written line (crash) is skipped, not fatal
    return out


@router.get("/pdf/{xid}")
def pdf(xid: str):
    src = Path(_meta(_folder(xid)).get("src") or "")
    if not src.name or not src.is_file():
        raise AppError("SS-410")
    # no-store: the viewer reads the PDF in parts (same as /view in app.py)
    return FileResponse(src, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{src.name}"', "Cache-Control": "no-store"})


@router.get("/download/{xid}")
def download(xid: str):
    """The filled reference Excel - only once every parameter is reviewed (correct, edited, wrong or under review)."""
    folder = _folder(xid)
    if not (folder / "result.json").exists():
        raise AppError("SS-409")
    data = _load_result(folder)
    tpl = _template(data["meta"].get("template") or "")
    with lock:
        rev = _review(folder)
    left = sum(1 for it in data["items"] if not (rev.get(it["id"]) or {}).get("decision"))
    if left:
        raise AppError("PR-505", left=left)
    out = _export(folder, data, rev, tpl["path"] if tpl else None)
    return FileResponse(out, filename=out.name, headers={"Cache-Control": "no-store"},
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/costs")
def costs(since: str = ""):
    """Cost ledger summary (cache/costs.jsonl): Azure pages + USD, LLM tokens + USD - overall and per PDF.
    since: optional 'YYYY-MM-DD'. Prices: config.ini [costs]."""
    if since and not re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", since):
        since = ""
    return cost.summary(config, since or None)


@router.get("/cache")
def cached_documents():
    """PDFs already read by Azure (a new upload of any of them skips Azure)."""
    return list_cached(config.CACHE_DIR)


@router.get("/recent")
def recent(limit: int = 5):
    done = sorted(RUNS.glob("*/result.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:max(1, limit)]
    out = []
    for p in done:
        meta = _meta(p.parent)
        c = meta.get("counts") or {}
        out.append({"xid": p.parent.name, "file": meta.get("file", ""), "template": meta.get("template_name", ""),
                    "created": meta.get("finished") or meta.get("created", ""),
                    "found": c.get("found", 0), "fields": sum(c.values()) if c else 0})
    return out
