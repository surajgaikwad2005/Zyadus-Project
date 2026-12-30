# doc_agent - answer questions from scanned PDFs

Generic agent: give it a scanned PDF (printed + handwritten, e.g. a BMR) and either
a question or an Excel list of parameters. It finds the right page, reads the value,
and returns it with the page and the exact source text as evidence.

## What you get
For every parameter / question: **every place in the PDF where its value is written**,
each with value, unit, page, section and the exact source text as evidence.
Example: "Start time" -> 08:46 (p.11, Co-sifting I), 09:04 (p.12, Co-sifting II), ...

## How it works
1. **ingest** (once per PDF): Azure Document Intelligence reads every page (text, handwriting,
   tables, headers/footers) -> document map (report / annexures, from page counters and
   headers) -> search index. Saved in `cache/<pdf name>/`.
2. **answer**: for each question the search finds the relevant table rows / lines (no LLM),
   plus the text on the same line of the page (handwritten values next to labels) and the
   rows after a table hit (totals on the next page). Your local LLM (vLLM / Qwen) sees ONLY
   this question's sources and lists every occurrence with its source id.
3. **check**: code verifies each value is really written in its source, that it sits under a
   column matching the question (net weight -> "Net Wt.", not "Standard Qty"), and flags
   low-confidence handwriting. Page / section / evidence come from the document, not the LLM.

## Azure once per PDF, cost tracked
* The cache folder of a PDF is found by its **SHA-256** (`cache/<name>/source.json`): the same
  scan again - re-uploaded, renamed, copied - skips Azure DI; only the search + LLM part runs.
* A new PDF is cut into `chunk_pages` chunks, sent `parallel` at a time (`config.ini [azure_di]`).
  If a run stops half-way (500-page scan, network), run again: only the missing chunks are sent.
* Every page Azure reads and every search's LLM tokens go to `cache/costs.jsonl`, priced from
  `config.ini [costs]` (set YOUR Azure prices there). See them with `python costs.py`
  (`--since 2026-12-01`, `--cache`) or `GET /extract/costs`; each search shows its own cost in the page.
* Check against Azure: Document Intelligence resource -> Monitoring -> Metrics -> **Processed Pages**.
* To pre-read a big PDF before anyone searches it: `python ingest.py data\big.pdf`.

## Setup
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env        (fill in Azure DI, vLLM, Langfuse)
python tools\check_llm.py     (tests the LLM connection)
```

## Use
```
python ingest.py    data\document.pdf
python ask.py       data\document.pdf "Who is the manufacturer of the blender?"
python ask.py       data\document.pdf "Start time" --show-sources
python ask.py       data\document.pdf                (interactive)
python run_excel.py data\document.pdf data\params.xlsx
```
Input Excel: a plain list (one parameter per row in column A) or blocks with a stage
title above a "Parameter | Value | ..." header row. Repeated names are answered once.

`run_excel.py` writes `output\<excel>_results.xlsx`:
* **Results** - one row per parameter: occurrences, value(s), unit(s), page(s), where,
  evidence, status, note (several occurrences numbered 1) 2) 3) in the same cell)
* **All occurrences** - one row per occurrence (filter / sort)
* **Document map** - report, annexures, sections

Status: **found** (verified in source) | **needs_review** (check it - note says why) | **not_found**.
Calculated fields (e.g. "Duration (calculated)") are searched like any field; usually they
are not written in the document and come back not_found.

## Reference search (no LLM)
Every place a term is mentioned, scored and sorted - built not to miss references:
```
python search.py data\document.pdf "batch number" "start date"
python search.py data\document.pdf --terms data\terms.xlsx --highlight
```
* all results above `min_score` (no top-10 cut), headers kept and grouped ("pages 1-16")
* synonyms from `config.ini [synonyms]`, abbreviations, OCR-typo tolerance
* rare words weigh more than common ones ("po" and "order" decide, "no" counts little)
* values next to strong label hits (e.g. ZE40012) are searched too - finds mentions
  without a label, including OCR look-alikes (ZE4OO12)
* output: `output\<pdf>_search.xlsx` (References + Summary); with `--highlight` a PDF copy
  with every hit boxed in colour and a bookmark per page (`--full-pdf` keeps all pages)

## Folders
```
config.ini / config.py   settings (no file names - those are command arguments)
ingest.py ask.py run_excel.py search.py
core/      reader_azure, pdf_chunks, di_merge, doc_map, index, answer, refsearch, highlight,
           excel_io, excel_out, document, llm, tracing
tools/     check_llm.py, evaluate.py (optional: is the manual value among the occurrences?)
cache/<pdf name>/   Azure result, map, index (per document)
output/    filled Excels
```

## Extract every value of a parameter (main tool)
    python extract.py data\my.pdf "sucrose net weight"
    python extract.py data\my.pdf --excel data\params_input.xlsx
Output: output\<name>_values.xlsx - Parameter | Value | PDF page no | Remark (evidence)
Steps: expand wordings (LLM, cached) -> find candidates (keyword + key words + meaning)
-> filter (reranker) -> LLM reads only the kept places -> code checks each value.
Settings: config.ini [extract], [embeddings], [reranker]; model addresses in .env.
Check the models: python tools\check_models.py
