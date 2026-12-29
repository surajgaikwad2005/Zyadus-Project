"""BMR review API (FastAPI) + the web page (frontend/index.html).

Run:   python app.py      (or: uvicorn app:app --host 0.0.0.0 --port 8000)
Open:  http://localhost:8000          (web page)
       http://localhost:8000/docs     (API docs / test)

    POST /upload                    PDF file (+ optional pages "1-30")  -> {"job_id"}   review starts in the background
    GET  /status/{job_id}           {"state": queued | running | done | error, "message", "result"}
    GET  /download/{job_id}/pdf     highlighted PDF
    GET  /download/{job_id}/doc     Word report (Page No. | Rule | Error | Reason)
    GET  /view/{job_id}/pdf         highlighted PDF shown in the page (no download)
    GET  /findings/{job_id}         errors (with their box on the page) + the reviewer's decisions
    POST /decision/{job_id}/{fid}   reviewer: {"status": cleared | confirmed | open, "reason", "comment"}
    POST /inspect                   web page step 1: PDF -> {"job_id", "total_pages"} (no review yet)
    POST /start/{job_id}            web page step 2: start the review (+ optional pages)
    GET  /rules                     active rules (cards on the start page) + custom rules
    POST /rules                     add a custom rule {"name", "description"} (rules/custom_rules.json)
    DELETE /rules/{rule_id}         remove a custom rule
    GET  /recent                    last finished reviews
"""
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import severity
from main import BASE, parse_pages, review

JOBS_DIR = BASE / "output" / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
RUNNER = ThreadPoolExecutor(max_workers=1)          # one review at a time (each review already uses many workers)
jobs, lock = {}, threading.Lock()

app = FastAPI(title="BMR Review Agent", version="1.0")
class FreshStatic(StaticFiles):
    """style.css / app.js: the browser always asks again (it gets '304 not changed' when nothing changed), so a
    page never mixes a new page with an old cached style or script."""
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", FreshStatic(directory=BASE / "frontend"), name="static")   # style.css, app.js


def _set(job_id, **kw):
    with lock:
        jobs[job_id].update(kw)


def _run(job_id, pdf, pages):
    _set(job_id, state="running", message="Starting ...")
    try:
        res = review(pdf, pages, out_dir=JOBS_DIR / job_id, progress=lambda text: _set(job_id, message=text.strip()))
        open_errors = res["findings"]
        try:                                        # errors cleared in an earlier review of this PDF stay cleared
            data = json.loads(Path(res["json"]).read_text(encoding="utf-8"))
            if _new_style(data):
                open_errors = _apply_remembered(Path(res["json"]).parent, data)
        except Exception as e:                      # a help, never a blocker
            print(f"  ! remembered decisions not applied: {e}")
        took = f"{round(res['time'] / 60)} min" if res["time"] >= 90 else f"{res['time']} s"
        missed = res.get("not_read") or []                # never silent: these pages were not checked
        missed = f" \u00b7 {len(missed)} page(s) could not be read, please check by hand: page {', '.join(map(str, missed))}" if missed else ""
        _set(job_id, state="done", message=f"Done in {took} - {open_errors} error{'' if open_errors == 1 else 's'} found{missed}",
             result={"findings": open_errors, "time_s": res["time"], "pdf": str(res["pdf"]),
                     "doc": str(res["docx"]), "json": str(res.get("json") or ""), "src": str(pdf)})
    except Exception as e:                           # shown on the web page instead of a silent failure
        import traceback
        tb = traceback.format_exc()
        print(tb)                                    # full traceback in the server console and in the job folder
        try:
            (JOBS_DIR / job_id / "error.txt").write_text(tb, encoding="utf-8")
        except OSError:
            pass
        _set(job_id, state="error", message=f"{type(e).__name__}: {e}")


@app.post("/client-log")
async def client_log(request: Request):
    """Viewer diagnostics from the browser (PDF opened / page drawn / errors) -> output/client_log.txt."""
    try:
        line = (await request.body()).decode("utf-8", "replace")[:2000]
        log = JOBS_DIR.parent / "client_log.txt"
        if log.exists() and log.stat().st_size > 2_000_000:
            log.unlink()                                # keep it small
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%H:%M:%S} {line}\n")
    except Exception:
        pass
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def home():
    # no-cache: the browser always takes the latest page (and with it the latest ?v= style / script links)
    return HTMLResponse((BASE / "frontend" / "index.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-cache"})


@app.post("/upload")
async def upload(file: UploadFile = File(...), pages: str = Form("")):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Please upload a PDF file")
    pages = pages.strip()
    if pages and not re.fullmatch(r"\d+(-\d+)?(\s*,\s*\d+(-\d+)?)*", pages):
        raise HTTPException(400, "Pages must look like 1-30 or 5,9,20-25")
    job_id = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=True)
    pdf = folder / Path(file.filename).name                 # keep the name: P1 reads the batch no. from it
    pdf.write_bytes(await file.read())
    with lock:
        jobs[job_id] = {"state": "queued", "message": "Waiting to start ...", "file": file.filename,
                        "pages": pages or "all", "created": datetime.now().isoformat(timespec="seconds"),
                        "result": None}
    RUNNER.submit(_run, job_id, pdf, pages or None)
    return {"job_id": job_id, "file": file.filename, "pages": pages or "all"}


def _page_check(pages, total):
    """'1-30, 45' -> error text if a page is outside 1..total, else None."""
    for a, b in re.findall(r"(\d+)(?:-(\d+))?", pages or ""):
        lo, hi = int(a), int(b or a)
        if lo < 1 or hi > total or lo > hi:
            return f"Pages must be between 1 and {total}"
    return None


@app.post("/inspect")
async def inspect(file: UploadFile = File(...)):
    """Step 1 on the page: save the chosen PDF and tell its page count (so the user sees it before the review).
    The review then starts from this saved file - no second upload."""
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Please upload a PDF file")
    job_id = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=True)
    pdf = folder / Path(file.filename).name                 # keep the name: P1 reads the batch no. from it
    pdf.write_bytes(await file.read())
    try:
        import pymupdf
        with pymupdf.open(pdf) as doc:
            total = doc.page_count
    except Exception:
        raise HTTPException(400, "This PDF cannot be opened")
    with lock:
        jobs[job_id] = {"state": "ready", "message": "Ready to review", "file": file.filename, "pages": "all",
                        "total_pages": total, "pdf_path": str(pdf),
                        "created": datetime.now().isoformat(timespec="seconds"), "result": None}
    return {"job_id": job_id, "file": file.filename, "total_pages": total}


@app.post("/start/{job_id}")
def start(job_id: str, pages: str = Form("")):
    """Step 2: start the review of a PDF sent with /inspect."""
    with lock:
        job = jobs.get(job_id)
    if not job or job["state"] != "ready":
        raise HTTPException(404, "Choose the PDF again")
    pages = pages.strip()
    if pages and not re.fullmatch(r"\d+(-\d+)?(\s*,\s*\d+(-\d+)?)*", pages):
        raise HTTPException(400, "Pages must look like 1-30 or 5,9,20-25")
    bad = _page_check(pages, job["total_pages"])
    if bad:
        raise HTTPException(400, bad)
    _set(job_id, state="queued", message="Waiting to start ...", pages=pages or "all")
    RUNNER.submit(_run, job_id, Path(job["pdf_path"]), pages or None)
    return {"job_id": job_id, "file": job["file"], "pages": pages or "all", "total_pages": job["total_pages"]}


CUSTOM_RULES = BASE / "rules" / "custom_rules.json"   # rules added from the web page (name + description only)
rules_lock = threading.Lock()


def _custom_rules():
    if not CUSTOM_RULES.exists():
        return []
    try:
        return json.loads(CUSTOM_RULES.read_text(encoding="utf-8")).get("rules", [])
    except (OSError, ValueError):
        return []


def _save_custom_rules(rules):
    tmp = CUSTOM_RULES.with_suffix(".tmp")
    tmp.write_text(json.dumps({"title": "Custom rules added from the web page", "rules": rules},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CUSTOM_RULES)


class NewRule(BaseModel):
    name: str
    description: str = ""
    severity: str = "Major"


SEVERITIES = ("Critical", "Major", "Minor")
RULES_FILE = BASE / "rules" / "final_rules.json"


def _rule_info():
    """rule id -> {rule text, source (SOP clause)} of the built-in rules and the custom rules (for 'Checked against')."""
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    out = {r["id"]: {"rule": r.get("rule", ""), "source": r.get("source", "")} for r in data.get("rules", [])}
    out.update({r["id"]: {"rule": r.get("description") or r.get("name", ""), "source": "Custom rule"}
                for r in _custom_rules()})
    return out


@app.get("/rules")
def rules_list():
    """Active rules (enabled) for the 'What gets checked' cards, then the custom rules added from the page."""
    data = json.loads((BASE / "rules" / "final_rules.json").read_text(encoding="utf-8"))
    rules = severity.apply(data.get("rules", []))               # severity from rules/severity.yaml
    out = [{"id": r["id"], "rule": r.get("rule", ""), "severity": r.get("severity", ""), "source": r.get("source", "")}
           for r in rules if r.get("enabled", True)]
    out += [{"id": r["id"], "name": r["name"], "rule": r.get("description", ""),
             "severity": r.get("severity") or "Major", "custom": True}
            for r in _custom_rules()]
    return out


@app.post("/rules")
def rules_add(body: NewRule):
    """Add a custom rule (name + description). Shown on the start page; not part of the automatic checks."""
    name, desc = body.name.strip(), body.description.strip()
    if not name:
        raise HTTPException(400, "Rule name is required")
    if len(name) > 80 or len(desc) > 1000:
        raise HTTPException(400, "Rule name max 80 characters, description max 1000")
    with rules_lock:
        rules = _custom_rules()
        if any(r["name"].lower() == name.lower() for r in rules):
            raise HTTPException(400, "A custom rule with this name already exists")
        nums = [int(r["id"][1:]) for r in rules if re.fullmatch(r"C\d+", r.get("id", ""))]
        sev = body.severity.strip().capitalize() if body.severity.strip().capitalize() in SEVERITIES else "Major"
        rule = {"id": f"C{max(nums, default=0) + 1}", "name": name, "description": desc, "severity": sev,
                "created": datetime.now().isoformat(timespec="seconds")}
        _save_custom_rules(rules + [rule])
    return {"id": rule["id"], "name": name, "rule": desc, "severity": sev, "custom": True}


@app.delete("/rules/{rule_id}")
def rules_delete(rule_id: str):
    """Remove a custom rule (built-in rules P1-P15 cannot be removed here)."""
    with rules_lock:
        rules = _custom_rules()
        left = [r for r in rules if r["id"] != rule_id]
        if len(left) == len(rules):
            raise HTTPException(404, "Custom rule not found")
        _save_custom_rules(left)
    return {"deleted": rule_id}


def _job_from_disk(job_id):
    """A finished review in output/jobs/<id>/ (also after a server restart) -> job record, else None."""
    folder = JOBS_DIR / job_id
    found = sorted(folder.glob("*_findings.json")) if re.fullmatch(r"[0-9a-f]{12}", job_id) else []
    if not found:
        return None
    stem = found[0].name[:-len("_findings.json")]
    pdf, doc = folder / f"{stem}_highlighted.pdf", folder / f"{stem}_review.docx"
    try:
        data = json.loads(found[0].read_text(encoding="utf-8"))
    except ValueError:
        return None
    meta, items = data.get("meta") or {}, data.get("findings") or []
    src = folder / (meta.get("file") or "")
    dec = _decisions(folder)                                # errors the reviewer cleared are not counted
    return {"state": "done", "message": "Done", "file": meta.get("file") or stem, "pages": meta.get("pages", ""),
            "created": datetime.fromtimestamp(found[0].stat().st_mtime).isoformat(timespec="minutes"),
            "result": {"findings": sum(1 for f in items if f.get("kind") == "error"
                                       and (dec.get(f.get("id")) or {}).get("status") != "cleared"), "pdf": str(pdf),
                       "doc": str(doc), "json": str(found[0]), "src": str(src) if src.is_file() else ""}}


@app.get("/recent")
def recent(limit: int = 5):
    """Last finished reviews (newest first) - only listed, nothing opens until the user clicks."""
    # newest RUN first = time the run's findings file was written (a folder's own time changes when any file in
    # it is touched, so it is not used); folders without findings (unfinished runs) come last and are skipped
    def finished(f):
        found = list(f.glob("*_findings.json"))
        return found[0].stat().st_mtime if found else 0
    # a folder holding a 'hidden' file is kept on disk (findings, decisions) but not listed
    folders = sorted((f for f in JOBS_DIR.iterdir() if f.is_dir() and not (f / "hidden").exists()),
                     key=finished, reverse=True)
    out = []
    for f in folders:
        job = _job_from_disk(f.name)
        if job:
            with lock:
                jobs.setdefault(f.name, job)            # so /findings, /view, /download work after a restart
            out.append({"job_id": f.name, "file": job["file"], "created": job["created"],
                        "errors": job["result"]["findings"], "pages": job["pages"]})
        if len(out) >= limit:
            break
    return out


@app.get("/status/{job_id}")
def status(job_id: str):
    with lock:
        job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown job id")
    return {"job_id": job_id, **{k: v for k, v in job.items() if k != "result"},
            "findings": (job["result"] or {}).get("findings")}


def _file(job_id, key):
    with lock:
        job = jobs.get(job_id)
    if not job:
        job = _job_from_disk(job_id)                     # finished before a server restart
        if job:
            with lock:
                jobs[job_id] = job
    if not job:
        raise HTTPException(404, "Unknown job id")
    if job["state"] != "done":
        raise HTTPException(409, f"Review not finished yet ({job['state']})")
    return Path(job["result"].get(key) or "")


# ---------------------------------------------------------------- reviewer decisions (clear / confirm / undo)
DECISIONS = "decisions.json"
CLEAR_REASONS = ("Value was read wrongly by the agent", "Calculation / entry is correct on the page",
                 "Field is not applicable (NA / struck off)",
                 "Other")


def _data(job_id):
    """(findings.json content, job folder) of a finished review."""
    path = _file(job_id, "json")
    if not path.name or not path.exists():
        return {"meta": {}, "findings": []}, None
    return json.loads(path.read_text(encoding="utf-8")), path.parent


def _decisions(folder):
    try:
        return json.loads((folder / DECISIONS).read_text(encoding="utf-8")) if folder else {}
    except (OSError, ValueError):
        return {}


def _new_style(data):
    """Reviews whose findings carry an id + box (meta version 2). Older reviews: list only, no clear / confirm."""
    return (data.get("meta") or {}).get("version", 0) >= 2


# ---------------------------------------------------------------- reviewer memory: cleared errors per PDF
# An error the reviewer cleared is remembered for that PDF (output/reviewer_cleared/<pdf>.json - not in the reading
# cache, so deleting the cache keeps it). The next review of the same PDF marks the same error cleared again.
REMEMBER_DIR = JOBS_DIR.parent / "reviewer_cleared"


def _memory_path(pdf_name):
    return REMEMBER_DIR / (Path(pdf_name or "unknown").stem.replace(" ", "_") + ".json")


def _finding_key(f):
    """Same error in another run of the same PDF: same page, rule, error and what was read."""
    return "|".join(str(f.get(k) or "").strip() for k in ("page", "rule", "error", "finding"))


def _remembered(pdf_name):
    try:
        return json.loads(_memory_path(pdf_name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember(pdf_name, f, entry):
    """entry = the clear decision to keep, or None to forget it (undo / confirm)."""
    mem, key = _remembered(pdf_name), _finding_key(f)
    if entry:
        mem[key] = {**{k: entry.get(k, "") for k in ("reason", "comment", "at")},
                    "page": f.get("page"), "rule": f.get("rule"), "error": f.get("error")}
    elif key in mem:
        del mem[key]
    else:
        return
    REMEMBER_DIR.mkdir(parents=True, exist_ok=True)
    _memory_path(pdf_name).write_text(json.dumps(mem, ensure_ascii=False, indent=1), encoding="utf-8")


def _apply_remembered(folder, data):
    """New review: errors cleared in an earlier review of the same PDF start as cleared (decisions.json).
    -> number of errors still open."""
    rows = [f for f in data.get("findings") or [] if f.get("kind") == "error"]
    mem = _remembered((data.get("meta") or {}).get("file"))
    dec = {f["id"]: {"status": "cleared", "reason": mem[_finding_key(f)].get("reason", ""),
                     "comment": mem[_finding_key(f)].get("comment", ""), "at": mem[_finding_key(f)].get("at", ""),
                     "remembered": True}
           for f in rows if f.get("id") and _finding_key(f) in mem}
    if dec:
        (folder / DECISIONS).write_text(json.dumps(dec, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(rows) - len(dec)


@app.get("/findings/{job_id}")
def findings(job_id: str):
    """Errors (id, page, box 0-1000, rule, error, reason, what was read) + the reviewer's decisions per id."""
    data, folder = _data(job_id)
    info = _rule_info()                     # 'Checked against': rule text + SOP clause (also for older reviews)
    sev = severity.load()                   # severity as set now in rules/severity.yaml (also for older reviews)
    sev.update({r["id"]: r.get("severity") or "Major" for r in _custom_rules()})
    for f in data.get("findings") or []:
        f["severity"] = sev.get(f.get("rule")) or f.get("severity", "")
        ri = info.get(f.get("rule")) or {}
        f["rule_text"] = f.get("rule_text") or ri.get("rule", "")
        f["source"] = f.get("source") or ri.get("source", "")
    return {**data, "decisions": _decisions(folder), "editable": _new_style(data), "clear_reasons": CLEAR_REASONS}


@app.post("/decision/{job_id}/{fid}")
async def decision(job_id: str, fid: str, request: Request):
    """Clear (false alarm, reason needed), confirm, or undo (status 'open') one error. Kept in decisions.json."""
    data, folder = _data(job_id)
    if not folder or not _new_style(data):
        raise HTTPException(409, "This review was made with an older version - run it again to clear errors")
    if fid not in {f.get("id") for f in data.get("findings") or []}:
        raise HTTPException(404, "Unknown finding")
    body = await request.json()
    st = body.get("status")
    if st not in ("cleared", "confirmed", "open"):
        raise HTTPException(400, "status must be cleared, confirmed or open")
    reason, comment = str(body.get("reason") or "").strip(), str(body.get("comment") or "").strip()[:1000]
    if st == "cleared" and reason not in CLEAR_REASONS:
        raise HTTPException(400, "Choose a reason")
    if st == "cleared" and reason == "Other" and not comment:
        raise HTTPException(400, "Write a comment for 'Other'")
    with lock:
        dec = _decisions(folder)
        if st == "open":
            dec.pop(fid, None)
        else:
            dec[fid] = {"status": st, "reason": reason, "comment": comment,
                        "at": datetime.now().isoformat(timespec="seconds")}
        (folder / DECISIONS).write_text(json.dumps(dec, ensure_ascii=False, indent=1), encoding="utf-8")
        f = next(x for x in data.get("findings") or [] if x.get("id") == fid)
        _remember((data.get("meta") or {}).get("file"), f, dec.get(fid) if st == "cleared" else None)
        job = jobs.get(job_id)
        if job and job.get("result"):                   # error count on 'Recent reviews' follows the decisions
            job["result"]["findings"] = sum(1 for f in data.get("findings") or [] if f.get("kind") == "error"
                                            and (dec.get(f.get("id")) or {}).get("status") != "cleared")
    return {"ok": True, "decisions": dec}


def _batch_meta(meta):
    """Older reviews have no product / batch no. in their meta: read them from the cached page-header readings."""
    if meta.get("product") and meta.get("batch_no"):
        return {}
    from main import batch_info
    cache = BASE / "output" / "cache" / Path(str(meta.get("file") or "")).stem.replace(" ", "_")
    recs = []
    for p in sorted(cache.glob("p15_*.json")):
        try:
            recs.append({"p15": json.loads(p.read_text(encoding="utf-8")).get("answer")})
        except (OSError, ValueError):
            pass
    return batch_info(recs)


def _reviewed(job_id, kind):
    """Download file: rebuilt from findings.json without the cleared errors when the reviewer decided anything,
    else the file made by the review. Rebuilt only when the decisions changed since the last build."""
    data, folder = _data(job_id)
    original = _file(job_id, "pdf" if kind == "pdf" else "doc")
    dec_path = folder / DECISIONS if folder else None
    # Word: always rebuilt with the batch summary (readiness, status, severity); PDF: only after decisions
    if not folder or not _new_style(data) or (kind == "pdf" and not dec_path.exists()):
        return original
    import report
    stem = original.name.rsplit("_", 1)[0]
    out = folder / (f"{stem}_reviewed.pdf" if kind == "pdf" else f"{stem}_reviewed.docx")
    changed = [p.stat().st_mtime for p in (dec_path, Path(report.__file__), BASE / "rules" / "severity.yaml")
               if p.exists()]                       # rebuilt when the decisions, the report layout or a severity changed
    if out.exists() and out.stat().st_mtime > max(changed, default=0):
        return out
    dec = _decisions(folder)
    rows = data.get("findings") or []
    keep = report.from_json([r for r in rows if (dec.get(r["id"]) or {}).get("status") != "cleared"])
    if kind == "pdf":
        src = _file(job_id, "src")
        if not src.name or not src.is_file():
            return original
        report.write_pdf(out, src, keep)
    else:
        cleared = [(f, dec[r["id"]]["reason"] + (" - " + dec[r["id"]]["comment"] if dec[r["id"]].get("comment") else ""),
                    dec[r["id"]]["at"].replace("T", " "))
                   for r, f in zip(rows, report.from_json(rows)) if (dec.get(r["id"]) or {}).get("status") == "cleared"]
        meta = {**_batch_meta(data.get("meta") or {}), **(data.get("meta") or {})}
        if not meta.get("reviewed_at"):                 # older reviews: the time their findings were written
            fj = next(folder.glob("*_findings.json"), None)
            if fj:
                meta["reviewed_at"] = datetime.fromtimestamp(fj.stat().st_mtime).strftime("%d-%m-%Y %H:%M")
        for f in keep:                                  # review status of each finding for the batch summary
            f["review"] = (dec.get(f.get("id")) or {}).get("status", "open")
        report.write_word(out, meta.get("file") or stem, keep, [], [], meta, cleared=cleared)
    return out


@app.get("/download/{job_id}/pdf")
def download_pdf(job_id: str):
    path = _reviewed(job_id, "pdf")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@app.get("/view/{job_id}/pdf")
def view_pdf(job_id: str, marked: int = 0):
    """PDF shown INSIDE the page (no download): the clean scan - the page draws the error boxes over it, so a
    cleared error disappears at once. ?marked=1 or an older review: the highlighted PDF."""
    path = _file(job_id, "pdf")
    if not marked:
        data, _ = _data(job_id)
        src = _file(job_id, "src")
        if _new_style(data) and src.name and src.is_file():
            path = src
    # no-store: the viewer reads the PDF in parts; parts the browser kept from an older version of the same file
    # would be mixed with the new one (blank pages) - always read fresh from this local server
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{path.name}"', "Cache-Control": "no-store"})


@app.get("/download/{job_id}/doc")
def download_doc(job_id: str):
    path = _reviewed(job_id, "doc")
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


if __name__ == "__main__":                          # python app.py  -> same as: uvicorn app:app --port 8000
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
