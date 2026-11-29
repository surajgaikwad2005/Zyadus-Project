# BMR Review Agent – Project Status

*As of 26 Nov 2026*

The agent reviews a scanned BMR PDF against **24 rules** ([FINAL_RULES.md](FINAL_RULES.md)): P1–P15 from the QA review meeting notes, S1–S10 from SOP 0302-SOP-QA-00139 (S3 merged into P6). It writes an Excel file, a Word report and a highlighted PDF.

## How it works (per page)
1. **Python / OCR** (`page_reader.py`, `blank_cells.py`): printed header, word positions, blank cells and strike-off lines, machine printouts (300 dpi, grid removed).
2. **Qwen** (`prompts/read_page.txt`): fills the page form. It only reads (batch no., steps, readings and limits, sign boxes, formulas, signature log, review box, hold time). Extra looks: signature matching (P5), overwriting on 4 page strips (P14).
3. **Python rules** (`rules_check.py`): one function per rule; `memory.py` carries data across pages; end checks after the last page.
4. **Second look** (`verify.py`): Qwen re-checks each finding on a crop; false ones go to the *Dropped* sheet.
5. **Report** (`report.py`): Excel / Word / highlighted PDF with reason boxes; P8 blanks get a red strike line.

Settings are in `config.ini`; rules and params are in `rules/final_rules.json`.

## Rule status
| Status | Rules |
|---|---|
| Solved and tested on real pages | P1, P2, P6, P7, P8, P9, P10, P11, P13, P14, P15 |
| Working, known issue | **P3** checks line clearance "completed on" fields too (should be batch completion date only) · **P5** handwriting matching unreliable (proposal: "check by hand" list) · **P12** on hold, waiting for the logic |
| Built, not yet tested (need a whole-PDF run) | P4, S2, S4, S5, S6, S7, S8, S10 |
| Weak (LLM judgement only) | S1, S9 |

## Key decisions
- **P5:** only signature logs **with** an "Activity Performed" column are used.
- **P6:** includes environment readings; the error is always "Parameter out of limit".
- **P7:** any printed formula is solved generically.
- **P8:** done by image check, no LLM.
- **P10:** only hold time period vs standard period.
- **P11:** printouts read by OCR only.
- **P13:** only polybag sign and date.
- **P14:** overwriting of values only (signatures excluded).

## Next steps
1. Fix P3 (only the batch completion date).
2. Decide P5 ("check by hand" list or keep trying).
3. Run the whole ZE40012 PDF to test P4, S2, S4, S5, S6, S7, S8, S10.
4. P12 when the logic is clear.

## Run
```
pip install -r requirements.txt
python main.py "input/bmr- Fosfomycin Tromethamine Granules - ZE40012.pdf" --pages 1-50
```
