"""BMR review API (FastAPI) + the web page (frontend/index.html).

Run:   python app.py      (or: uvicorn app:app --host 0.0.0.0 --port 8000)
Open:  http://localhost:8000          (web page)
       http://localhost:8000/docs     (API docs / test)

    POST /upload                    PDF file (+ optional pages "1-30")  -> {"job_id"}   review starts in the background
    GET  /status/{job_id}           {"state": queued | running | done | error, "message", "result"}
    GET  /download/{job_id}/pdf     highlighted PDF
    GET  /download/{job_id}/doc     Word report (Page No. | Rule | Error | Reason)
    GET  /view/{job_id}/pdf         highlighted PDF shown in the page (no download)
    GET  /findings/{job_id}         errors + check-by-hand items (JSON) for the findings list
    POST /inspect                   web page step 1: PDF -> {"job_id", "total_pages"} (no review yet)
    POST /start/{job_id}            web page step 2: start the review (+ optional pages)
    GET  /rules                     active rules (cards on the start page)
    GET  /recent                    last finished reviews
"""
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from main import BASE, parse_pages, review

JOBS_DIR = BASE / "output" / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
RUNNER = ThreadPoolExecutor(max_workers=1)          # one review at a time (each review already uses many workers)
jobs, lock = {}, threading.Lock()

app = FastAPI(title="BMR Review Agent", version="1.0")
app.mount("/static", StaticFiles(directory=BASE / "frontend"), name="static")   # style.css, app.js


def _set(job_id, **kw):
    with lock:
        jobs[job_id].update(kw)


def _run(job_id, pdf, pages):
    _set(job_id, state="running", message="Starting ...")
    try:
        res = review(pdf, pages, out_dir=JOBS_DIR / job_id, progress=lambda text: _set(job_id, message=text.strip()))
        _set(job_id, state="done", message=f"Done in {res['time']}s - {res['findings']} finding(s)",
             result={"findings": res["findings"], "time_s": res["time"], "pdf": str(res["pdf"]),
                     "doc": str(res["docx"]), "json": str(res.get("json") or "")})
    except Exception as e:                           # shown on the web page instead of a silent failure
        _set(job_id, state="error", message=f"{type(e).__name__}: {e}")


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


@app.get("/rules")
def rules_list():
    """Active rules (enabled) for the 'What gets checked' cards."""
    data = json.loads((BASE / "rules" / "final_rules.json").read_text(encoding="utf-8"))
    return [{"id": r["id"], "rule": r.get("rule", ""), "severity": r.get("severity", "")}
            for r in data.get("rules", []) if r.get("enabled", True)]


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
    return {"state": "done", "message": "Done", "file": meta.get("file") or stem, "pages": meta.get("pages", ""),
            "created": datetime.fromtimestamp(found[0].stat().st_mtime).isoformat(timespec="minutes"),
            "result": {"findings": sum(1 for f in items if f.get("kind") == "error"), "pdf": str(pdf),
                       "doc": str(doc), "json": str(found[0])}}


@app.get("/recent")
def recent(limit: int = 5):
    """Last finished reviews (newest first) - only listed, nothing opens until the user clicks."""
    folders = sorted((f for f in JOBS_DIR.iterdir() if f.is_dir()), key=lambda f: f.stat().st_mtime, reverse=True)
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
    return Path(job["result"][key])


@app.get("/download/{job_id}/pdf")
def download_pdf(job_id: str):
    path = _file(job_id, "pdf")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@app.get("/view/{job_id}/pdf")
def view_pdf(job_id: str):
    """Highlighted PDF shown INSIDE the page (browser viewer) - no download."""
    path = _file(job_id, "pdf")
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{path.name}"'})


@app.get("/findings/{job_id}")
def findings(job_id: str):
    """Errors + 'check by hand' items for the findings list."""
    path = _file(job_id, "json")
    if not path.name or not path.exists():
        return {"meta": {}, "findings": []}
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/download/{job_id}/doc")
def download_doc(job_id: str):
    path = _file(job_id, "doc")
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


if __name__ == "__main__":                          # python app.py  -> same as: uvicorn app:app --port 8000
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
