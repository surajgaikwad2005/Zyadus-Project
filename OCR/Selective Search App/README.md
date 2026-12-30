# Selective Search

Finds chosen parameters in a scanned BMR (Batch Manufacturing Record), shows each value on its page for a
reviewer to accept, edit or reject, and exports the reviewed values to Excel.

This is the Selective search part of the BMR Review Agent, as a separate application. It does not include the
full BMR review (rules P1-P17, Word / highlighted PDF report).

## Start

Double-click `start.bat`, or:

```
python -m venv venv
venv\Scripts\python.exe -m pip install -r requirements.txt
venv\Scripts\python.exe app.py
```

Open http://localhost:8000.

## Settings

| What | Where |
|---|---|
| Azure Document Intelligence endpoint and key, vLLM address and model, Langfuse keys | `doc_agent/.env` |
| Thresholds (review below 90% confidence), overwrite check, OCR language, tracing | `doc_agent/config.ini` |
| Parameter lists (page, section, critical) | `doc_agent/templates/*.xlsx` + `templates.json` |

## How it works

1. **Upload the BMR** - the PDF is saved in `output/jobs/<id>/`.
2. **Choose parameters** - from a parameter list; page, section and "critical" can be changed, new ones added.
3. **Search** - Azure Document Intelligence reads the PDF once (saved in `doc_agent/cache/`, so a PDF is paid for
   only once); the LLM picks each value from its page. Handwritten values are checked for overwriting.
4. **Review** - the reviewer's name is required; every decision is kept in `review_log.jsonl` of the run.
   Critical fields can never be accepted in bulk.
5. **Export** - the parameter list's Excel with values, confidence, review status and the reviewer in row 1.

Runs are kept in `doc_agent/output/web/<id>/`.

## Files

| Path | What |
|---|---|
| `app.py` | the web server: page, PDF upload, error codes; mounts the search API |
| `app_errors.py` | error codes with message and hint (`GET /errors`) |
| `frontend/` | the web page |
| `doc_agent/web_api.py` | search API: `/extract/...` (start, status, result, review, Excel download) |
| `doc_agent/core/` | OCR, index, LLM, answer, overwrite check |
| `doc_agent/tools/accuracy.py` | accuracy test: `python doc_agent/tools/accuracy.py <run id> [truth.xlsx]` |
