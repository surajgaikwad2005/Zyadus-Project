"""Selective Search - find chosen BMR parameters in a scanned BMR, review them, export to Excel.

Run:   python app.py      (or: uvicorn app:app --host 0.0.0.0 --port 8000)
Open:  http://localhost:8000          (web page)
       http://localhost:8000/docs     (API docs / test)

    GET  /                          the web page (frontend/index.html)
    POST /inspect                   step 1: PDF -> {"job_id", "total_pages"}   (saved in output/jobs/<job_id>/)
    POST /client-log                viewer diagnostics from the browser -> output/client_log.txt
    GET  /errors                    every error code with its message and hint
    /extract/...                    the selective search itself (doc_agent/web_api.py):
                                    templates, start, status, result, review, pdf, download (Excel), recent
"""
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app_errors import AppError, install as install_errors

BASE = Path(__file__).resolve().parent
JOBS_DIR = BASE / "output" / "jobs"                 # doc_agent/web_api.py reads the uploaded PDF from here
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Selective Search - BMR parameters", version="1.0")
install_errors(app)                                  # errors answer {detail, code, hint}; GET /errors lists the codes


class FreshStatic(StaticFiles):
    """style.css / app.js: the browser always asks again (it gets '304 not changed' when nothing changed), so a
    page never mixes a new page with an old cached style or script."""
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", FreshStatic(directory=BASE / "frontend"), name="static")   # style.css, app.js, logo

# the selective search: parameter lists (doc_agent/templates/*.xlsx), search, review, Excel export - /extract/...
from doc_agent.web_api import router as extract_router   # noqa: E402
app.include_router(extract_router)


@app.get("/", response_class=HTMLResponse)
def home():
    # no-cache: the browser always takes the latest page (and with it the latest ?v= style / script links)
    return HTMLResponse((BASE / "frontend" / "index.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-cache"})


@app.post("/inspect")
async def inspect(file: UploadFile = File(...)):
    """Step 1: save the chosen PDF and tell its page count. The search then starts from this saved file."""
    if not (file.filename or "").lower().endswith(".pdf"):
        raise AppError("UP-101")
    job_id = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=True)
    pdf = folder / Path(file.filename).name
    pdf.write_bytes(await file.read())
    try:
        import pymupdf
        with pymupdf.open(pdf) as doc:
            total = doc.page_count
    except Exception:
        raise AppError("UP-102")
    return {"job_id": job_id, "file": file.filename, "total_pages": total}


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


if __name__ == "__main__":                          # python app.py  -> same as: uvicorn app:app --port 8000
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
