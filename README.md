# BMR Review Agent

Reviews a **scanned Batch Manufacturing Record (BMR) PDF** against the QA rules P1–P16 (SOP 0302-SOP-QA-00139)
and reports each error with page number, rule and a short reason.

- **LLM:** Claude Sonnet 4.6 on Azure (Microsoft Foundry), deployment `claude-sonnet-4-6`
- **Output:** highlighted PDF, Word report, Excel report, and `_findings.json` for the web page
- **Main idea:** **Claude only reads** the page. **Python decides** every rule. A **second look** re-checks each
  error on a close-up. Anything that is not sure is **not reported** (only errors we are sure of are shown).

---

## 1. Run

**Web page + API**
```
cd C:\Users\suraj.gaikwad\Downloads\Zydus
venv\Scripts\activate
python app.py                      # open http://localhost:8000
```
After changing code, a prompt or the rules: stop the server (Ctrl+C), start it again, and press Ctrl+F5 in the browser.

**Command line**
```
python main.py "input/<file>.pdf"                  # whole PDF
python main.py "input/<file>.pdf" --pages 1-30     # some pages (1-30 or 5,9,20-25)
```

**Setup once:** `pip install -r requirements.txt`, install Tesseract OCR, and put the Azure details in `.env`
(private, never share):
```
ANTHROPIC_FOUNDRY_RESOURCE=<resource name>
ANTHROPIC_FOUNDRY_API_KEY=<key>
```

Rules that need the **whole PDF**: P1 (end check), P3, P4, P11, P15 (across pages), P16.

---

## 2. Agent architecture

```
                 ┌──────────────────────────────────────────────────────────────┐
  PDF upload ──► │ 1. READ PAGE      OCR (Tesseract) + Claude 2-step read       │  page_reader.py
                 │                   read_as_is.txt → read_page.txt             │
                 ├──────────────────────────────────────────────────────────────┤
                 │ 2. FOCUSED LOOKS  one extra Claude call per rule area        │  page_header.py, blank_check.py,
                 │                   (header, blanks, calculations, overwrite)  │  calc_check.py, page_reader.py
                 ├──────────────────────────────────────────────────────────────┤
                 │ 3. RULES          Python only, page by page + memory,        │  rules_check.py, memory.py
                 │                   end checks after the last page             │
                 ├──────────────────────────────────────────────────────────────┤
                 │ 4. SECOND LOOK    each error re-read on a close-up crop      │  verify.py
                 ├──────────────────────────────────────────────────────────────┤
                 │ 5. REPORT         merge repeats → PDF, Word, Excel, JSON     │  report.py
                 └──────────────────────────────────────────────────────────────┘
                                         │
                       Web page: errors list + PDF viewer   (app.py, frontend/)
```

### Step by step

1. **Upload** (`app.py`): the web page sends the PDF to `POST /inspect`, which saves it in `output/jobs/<id>/`
   and returns the page count. The user picks all pages or a range. `POST /start/<id>` then starts the review.
2. **Read each page** (`page_reader.py`, 16 pages at a time):
   - **OCR** reads printed text and table lines. These are used later to place boxes exactly.
   - **Copy step** (`read_as_is.txt`): Claude copies the page exactly as written, in 2 halves, and marks
     strike-off lines first.
   - **Form step** (`read_page.txt`): Claude fills a JSON page form (sign boxes, dates, readings, steps, signature
     log, page label …) from the image and the copy.
3. **Focused looks:** one extra Claude call per hard area (see the table in section 3).
4. **Rules** (`rules_check.py`): every enabled rule in `rules/final_rules.json` runs on each page, in page order.
   - Page rules decide right away.
   - Whole-PDF rules store facts in **memory** (`memory.py`) and decide after the last page.
   - **Guards** turn doubtful cases into "check by hand" (kept in `_findings.json`, **not shown** as errors):
     misread digits, wrong year, strike line beside a cell, unreadable page label, low confidence.
5. **Second look** (`verify.py`): each error is re-read on a sharp crop with a `verify_*.txt` prompt. If it is not
   confirmed, it is dropped. With `blank_strict` / `p2_strict`, anything not 100 % sure is dropped.
6. **Report** (`report.py`): repeats merged, then the highlighted PDF (red box + note), Word, Excel and
   `_findings.json`.

**Cache:** every Claude answer is saved in `output/cache/<pdf name>/`, keyed by the prompt text. The same page is
not read again unless its prompt changes. Rule (Python) changes need **no** re-reading.

**Claude calls:** all go through one function, `ask()` in `page_reader.py`.

---

## 3. Rule by rule: how it is solved and which files

| Rule | What is checked | Claude reads (prompt) | Python decides (`rules_check.py`) | Second look | Settings |
|---|---|---|---|---|---|
| **P1** Batch no. same on every page | Header batch no. = the batch no. of the PDF | OCR header; `header_batch.txt` when OCR fails | `batch_same`, end: `batch_end`; batch ref from `pick_batch_ref` (`page_reader.py`) | – | `header_height` (config) |
| **P2** Done / Checked / Verified by signed + dated | Every sign box has a sign and date | `read_page.txt` (sign boxes), `blank_check.txt` + `blank_closeup.txt` | `signatures`, `sign_blanks`; struck boxes skipped (`on_strike_path`) | `verify_sign.txt` | `p2_strict` |
| **P3** Date of completion | Recorded, after commencement, not after its own sign date | `page_header.txt` (last BMR page), `read_page.txt` (key dates) | `completion_date`, end: `completion_end` | `verify_completion.txt` | `max_batch_days` |
| **P4** Mfg date = mixing date | Mfg month/year = first mixing step | `read_page.txt` (key dates, steps) | `mfg_mixing_collect`, end: `mfg_vs_mixing` | `verify_mfg.txt` | – |
| **P5** Right person signed (signature log) | Person of the box's department is in the log in force, signed on/before the sign date | `read_page.txt` (sign boxes + log), `match_candidates.txt` | `signature_log`, `p5_candidates`, `year_fixed`; log in force: `p5_assignments` | `verify_signature.txt` | `late_check_days`, `qa_box`, `ops_box`, `box_activity` … |
| **P6** Parameters within limits | Readings inside printed limits (NLT/NMT/range/±), units converted | `read_page.txt` (readings) | `parameters_in_limit`, `same_time_unit` | `verify_limit.txt` | – |
| **P7** Calculations correct | Python computes every printed formula | `calc_check.txt` (`calc_check.py`) | `calculations`; guards: `misread_explains`, `rowref_explains`, `digit_fixes` (page cross-check), clock times `time_inputs` | `verify_calc.txt` | `misread_min_digits`, `clock_tolerance_min` |
| **P8** No blanks | Empty field not struck off | `blank_check.txt` + `blank_closeup.txt` (`blank_check.py`) | `no_blanks`; strict guards in `blank_check.py`: `under_diagonal`, `printed_inside`, `pen_ink`, `beside_strike`, `MANDATORY_CHECKS` | `verify_blank.txt`, `verify_blank_page.txt` | `blank_strict` |
| **P9** BMR review | Review signed, dated, dates in order, released to a later stage | `read_page.txt` (review block) | `review`, end: `review_end` | `verify_review.txt` | `stage_order` |
| **P10** Hold time | Hold period ≤ printed standard period | `read_page.txt` (hold times) | `hold_time` | `verify_hold.txt` | – |
| **P11** Printout = BMR | Equipment printout times / RPM match the BMR | `read_page.txt` (printout) | `printout_vs_bmr`, end: `printout_end` | `verify_step.txt` | – |
| **P12** QMS number | *(disabled in `final_rules.json`)* | – | `qms_number` | – | – |
| **P13** Polybag rows signed | Each polybag verification row signed + dated | `read_page.txt` | `polybag_signs` | `verify_sign.txt` | – |
| **P14** No overwriting (GDP) | Value written over another without sign | `corrections.txt` (4 zoomed strips, `page_reader.py`) | `gdp_corrections`; signed correction (initials + date / reason) = OK | `verify_correction.txt` | `signed_correction_ok` |
| **P15** Correct sequence | Dates / times in order within a lot and across pages | `read_page.txt` (steps) | `sequence`, end: `sequence_end` | `verify_step.txt` | `same_day_tolerance_min`, `step_overlap_min` … |
| **P16** All BMR pages present | BMR pages 1..Y each once (BMR pages only, by header) | `page_header.txt` (`page_header.py`, header + footer strips) | `page_labels_collect`, end: `all_pages` / `bmr_pages_end` | – | `page_detection` |

### Key decisions per rule (from the QA reviews)

- **P2:** a sign place is a box whose label says *Done / Checked / Verified … By*, *Sign/Date* or *Signature*. Boxes
  under a strike line, NA boxes, unused rows and status columns ("OK / Yes") are never missing signs.
- **P5:** only the year off (`22/06/14` for 22/06/24) → the batch year is used. One day before the log date
  → check by hand (`late_check_days`).
- **P7:** a misread digit that makes the result correct → check by hand. The **same one-digit change fixing 2+
  calculations on the page** → a misread, no finding. A remark that explains the difference → no error. A
  struck old value used as input → check by hand.
- **P8:** a blank is reported only when **all five checks** are true: no ink, no print, white, no strike line,
  row in use. One long line down status columns strikes every cell between its ends, even across a section heading.
- **P14:** a correction with initials plus a date or reason is correct GDP → no error.
- **P16:** only pages with the BMR title block are counted (annexures, printouts and "Page X of 77" print-job
  footers are not). A page whose header could not be read → a gap there is check by hand, not "missing".

---

## 4. Files

| File | What it does |
|---|---|
| `app.py` | FastAPI server: `/inspect`, `/start`, `/status`, `/findings`, `/view`, `/download`, `/rules`, `/recent`; serves the web page |
| `frontend/` | `index.html`, `style.css`, `app.js` – start page (upload, rules) and result page (errors list + PDF viewer) |
| `main.py` | `review()` runs every step in order; command line |
| `config.ini` | Settings: model, effort, tokens, dpi, workers, which focused readers run, strict modes |
| `.env` | Azure resource + key (private) |
| `page_reader.py` | OCR, `ask()` (every Claude call), copy + form step, P1 header look, P14 strips, cache |
| `page_header.py` | P16 / P3 focused header + footer read |
| `blank_check.py` | P8 / P2 focused blank reader, close-up look, strict guards |
| `calc_check.py` | P7 focused calculation reader |
| `completion_check.py`, `limit_check.py`, `hold_check.py`, `equip_step.py`, `sequence_check.py` | Optional focused readers for P3, P6, P10, P11, P15 (see note below) |
| `rules_check.py` | **All rule functions** (`PAGE_CHECKS` / `END_CHECKS` maps at the end) |
| `memory.py` | Facts carried between pages (batch no., logs, page labels, check-by-hand list) |
| `verify.py` | Second look per rule |
| `report.py` | Highlighted PDF, Word, Excel, `_findings.json` |
| `prompts/` | What Claude is asked to read (plain text; no rule decisions) |
| `rules/final_rules.json` | The 16 rules, on/off, severity and parameters |
| `docs/` | Rule sources, meeting notes, UI mockups |

**Note – optional focused readers:** `main.py` runs the P3 / P6 / P10 / P11 / P15 readers only when
`completion_detection`, `limit_detection`, `hold_detection`, `equip_detection`, `sequence_detection` are set in
`config.ini [run]`. They are **not set now**, so those rules use the page form from `read_page.txt`.

---

## 5. Settings that matter (`config.ini [run]`)

| Setting | Now | Meaning |
|---|---|---|
| `workers` | 16 | pages read at the same time |
| `verify_findings` | true | second look on every error |
| `blank_detection` | blank_check | P8 / P2 focused blank reader |
| `blank_closeup` | true | close-up look per candidate blank |
| `blank_strict` | true | blank reported only when 100 % sure |
| `p2_strict` | true | missing sign reported only when the second look is 100 % sure |
| `calc_detection` | calc_check | P7 focused calculation reader |
| `page_detection` | page_header | P16 / P3 focused header reader |
| `check_corrections` / `p14_mode` | true / strips | P14 overwrite look, one call per strip |

## 6. Changing things

| To change… | Edit |
|---|---|
| What Claude reads | the prompt in `prompts/` – affected pages are read again on the next run (slower, costs more) |
| A rule's logic | its function in `rules_check.py` (+ `verify.py` for the second look) – no re-reading needed |
| Tolerances, roles, stage order, rule on/off | `rules/final_rules.json` |
| Model, speed, strict modes, focused readers | `config.ini` |
| Report look | `report.py` |
| Web page | `frontend/` (bump `?v=` in `index.html` so browsers load the new file) |

- Delete `output/cache/<pdf>/` only to read a PDF completely fresh.
- No page-specific rules: general prompt rules and examples only; numbers go in `final_rules.json` / `config.ini`.
