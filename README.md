# BMR Review Agent

Reviews a **scanned Batch Manufacturing Record (BMR) PDF** against the QA rules P1–P17 (SOP 0302-SOP-QA-00139)
and reports each error with page number, rule and a short reason.

- **LLM:** Qwen on the office vLLM server (`[llm] base_urls`, `model` in `config.ini`)
- **Output:** highlighted PDF, Word report, Excel report, and `_findings.json` for the web page
- **Main idea:** **OCR + OpenCV** first, then **one Qwen call per page**, a **second look** at the written values on
  close-ups. Qwen only reads; **Python decides** every rule. Anything that is not sure is **not reported** (only errors we are sure of are shown).

---

## 1. Run

**Web page + API**
```
cd D:\Zydus_latest
venv\Scripts\activate
python app.py                      # open http://localhost:8000
```
After changing code, a prompt or the rules: stop the server (Ctrl+C), start it again, and press Ctrl+F5 in the browser.

**Command line**
```
python main.py "input/<file>.pdf"                  # whole PDF
python main.py "input/<file>.pdf" --pages 1-30     # some pages (1-30 or 5,9,20-25)
```

**Setup once:** `pip install -r requirements.txt`, install Tesseract OCR, set the Qwen server in `config.ini`
(`[llm] base_urls`) and put the signature model at `models/signet.pth`. Langfuse keys go in `.env` (private, never share).

Rules that need the **whole PDF**: P1 (end check), P3, P4, P11, P14 (across pages), P15.

---

## 2. Agent architecture

```
app.py / main.py
   1. read_pdf.py
        step1_page/      OCR + OpenCV, no AI: page type, table cells, handwriting, strike lines, empty / shaded cells
        step2_read/      ONE Qwen call per page: the page, its zooms, every handwritten cell with a number
        step4_confirm/   second look: close-ups of the written values; printed headings that OCR could not read
        step3_store/     all results in the format of the rules, one record per page
   2. step3_store/apply_rules.py   all rules of rules/ on these records, page by page and at the end
   3. report.py                    highlighted PDF, Word, Excel, _findings.json (web page)
```

- **Not sent to Qwen:** fully printed pages, labels, certificates of analysis. A page struck off as a whole gets one short question.
- **Not sure:** an error that hangs on a value the readings do not agree on becomes "check by hand" and is not shown as an error.
- **Saved results:** `output/cache/<pdf name>/step1.json` … `step4.json`, `headings.json`. The same page is not read again unless its
  prompt or the code of that step changes. Changes in `rules/` need no new reading.
- **Not read:** pages Qwen could not read (server problem) are named in the progress text and in `_findings.json` (`not_read`).

---

## 3. Files

| File / folder | What it does |
|---|---|
| `app.py`, `frontend/` | web server and web page (upload, rules, errors list, PDF viewer) |
| `main.py` | `review()` runs everything in order; also the command line |
| `read_pdf.py` | reads one PDF: runs steps 1-4 below |
| `step1_page/` | OCR + OpenCV: page type, titles, batch no., page no., cells, ink, strike lines, "is there a calculation?" |
| `step2_read/` | `plan.py` decides call or no call and which prompt parts, `build_prompt.py` joins them, `images.py` makes the pictures, `run.py` asks Qwen, `clean.py` tidies the answer |
| `step3_store/` | brings all results into one record per page; `apply_rules.py` runs the rules; `batch_ref.py` finds the batch no. of the PDF |
| `step4_confirm/` | extra looks, only where needed: `second_look.py` (pages with an error), `crossed.py`, `headings.py`, `read_log.py` (signature log), `read_header.py` (page header in doubt), `sign_names.py` (attendance) |
| `rules/` | `engine.py` runs them, one file per rule: `p01_batch.py` ... `p17_linkage.py`, `rm03_attendance_check.py`; shared helpers in `common.py` |
| `rules/final_rules.json`, `rules/bpr_rules.json` | rules on/off and their parameters, for BMR and for BPR |
| `rules/severity.yaml`, `severity.py` | severity of each rule |
| `rules/sop/`, `tools/sop_to_json.py` | the SOPs as JSON (reference only, not used in a review) |
| `memory.py` | facts carried from page to page during the rules |
| `prompts/read/` | parts of the main prompt (one call per page) |
| `prompts/confirm/` | small prompts of step 4 |
| `report.py` | highlighted PDF, Word, Excel, `_findings.json` |
| `tracing.py` | Langfuse: one row per review with the token total |

## 4. Changing things

| To change... | Edit |
|---|---|
| What Qwen reads on a page | `prompts/read/` (the pages concerned are read again on the next run) |
| When a prompt part is used | `step2_read/plan.py` |
| A rule's logic | its file in `rules/` (no new reading needed) |
| Tolerances, rule on/off | `rules/final_rules.json` |
| Server, model, signature match, attendance sheet | `config.ini` |
| Report look / web page | `report.py` / `frontend/` (raise `?v=` in `index.html`) |

- Delete `output/cache/<pdf>/` only to read a PDF completely fresh.
- No rules for single pages or single PDFs: only general logic.
