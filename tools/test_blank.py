"""P8 blank check only (blank_check.py + prompts/blank_check.txt) - no other rules, no report.

    python tools/test_blank.py "input/ZE30006 - BMR Verapamil 240 mg.pdf" 8,16,26
    python tools/test_blank.py input/E309373.pdf 1-10

Prints the blanks per page and writes <pdf>_blanks.pdf (blanks boxed in red) to output/.
"""
import configparser
import json
import sys
import time
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import rules_check                      # noqa: E402
from blank_check import BlankChecker    # noqa: E402
from main import parse_pages            # noqa: E402
from memory import Memory               # noqa: E402
from page_reader import PageReader      # noqa: E402

pdf = Path(sys.argv[1])
cfg = configparser.ConfigParser()
cfg.read(BASE / "config.ini", encoding="utf-8")
total = len(pymupdf.open(pdf))
pages = parse_pages(sys.argv[2] if len(sys.argv) > 2 else None, total)
reader = PageReader(cfg, BASE, pdf)
if not reader.client:
    raise SystemExit(f"LLM not available: {reader.llm_error}")
checker = BlankChecker(reader, BASE, cfg)
rule = next(r for r in json.loads((BASE / cfg.get("paths", "rules")).read_text(encoding="utf-8"))["rules"]
            if r["check"] == "no_blanks")
rule.setdefault("params", {})["source"] = "blank_check"

doc = pymupdf.open(pdf)
found_all, t0 = 0, time.time()
for p in pages:
    t = time.time()
    rec = reader.read(p)                                   # page read (cached) - page type / struck page
    form = rec.get("llm") or {}
    if form.get("page_type") == "equipment_printout" or form.get("page_struck"):
        print(f"page {p}: skipped ({'printout' if form.get('page_type') == 'equipment_printout' else 'page struck'})")
        continue
    rec["p8"] = checker.check(rec)
    mem = Memory(total, partial=True)
    found = rules_check.no_blanks(rec, mem, rule)
    found_all += len(found)
    print(f"page {p}: {len(found)} blank(s)  ({time.time() - t:.0f}s)")
    for f in found:
        print(f"   - {f['finding'].removeprefix('Blank: ')}  {[round(v) for v in f['bbox']] if f.get('bbox') else ''}")
        b = f.get("bbox")
        if b:
            pg = doc[p - 1]
            W, H = pg.rect.width, pg.rect.height
            r = pymupdf.Rect(b[0] * W / 1000, b[1] * H / 1000, b[2] * W / 1000, b[3] * H / 1000)
            pg.draw_rect(r * pg.derotation_matrix, color=(1, 0, 0), width=1.5)     # scans are often stored rotated
    for d in mem.dropped:
        print(f"   ? check by hand: {d['finding'].removeprefix('Blank: ')}")

out = BASE / cfg.get("paths", "output") / f"{pdf.stem.replace(' ', '_')}_blanks.pdf"
doc.select([p - 1 for p in pages])
doc.save(out, garbage=3, deflate=True)
print(f"\n{found_all} blank finding(s) on {len(pages)} page(s) in {time.time() - t0:.0f}s -> {out}")
