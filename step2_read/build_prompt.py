"""Step 2, part 2: the prompt of one page, joined from the small parts in prompts/read/. No Qwen call here.

Look at it:  python -m step2_read.build_prompt "file.pdf"              table: what happens with every page
             python -m step2_read.build_prompt "file.pdf" --show 6     the exact prompt of page 6"""
import argparse
from collections import Counter
from pathlib import Path

from step2_read import plan as planner

ROOT = Path(__file__).resolve().parent.parent
PARTS = ROOT / "prompts" / "read"


CODES = {"cells": "N", "outside": "V", "sign": "S", "signature_log": "T", "calculation": "C", "corrections": "K", "batch_no": "B", "batch_only": "B", "hold_time": "H",
         "key_dates": "D", "steps": "P", "review": "R", "polybag": "Y", "events": "E", "printout": "M", "limits": "W"}      # part -> its code letter


def checklist(parts):
    """Last lines of the prompt: without them Qwen often stops after the first long section."""
    codes = [CODES[p] for p in parts if p in CODES]
    return ("YOUR ANSWER, in this order: all " + " lines, then all ".join(codes) + " lines.\n"
            "Every one of these letters must appear. Nothing found for a letter: write it once with none, for example " + codes[-1] + "|none\n"
            "Go through the whole page once for each letter. Do not stop after the first one.")


def prompt(r, page_plan):
    """r = step 1 result, page_plan = plan.page_plan(...) -> prompt text ("" = no call)."""
    out = []
    for name in page_plan["parts"]:
        text = (PARTS / f"{name}.txt").read_text(encoding="utf-8").strip()
        if name == "cells":
            names = planner.cell_names(r)
            text = text.replace("{cells}", str(len(names))).replace("{list}", "\n".join(
                f"{n}:" + (f' under "{a}"' if a else "") + (f' right of "{b}"' if b else "") for n, (a, b) in enumerate(names, 1)))
        if name == "struck":
            text = text.replace("{struck}", "; ".join(planner.struck_areas(r)))
        if name == "limits":
            text = text.replace("{places}", "; ".join(f'"{t}"' for t in planner.limit_cells(r)[:12]))
        out.append(text)
    if page_plan["mode"] == "full":
        out.append(checklist(page_plan["parts"]))
    return "\n\n".join(out)


def main():
    from step1_page import run as step1_run
    ap = argparse.ArgumentParser(description="Step 2: which pages go to Qwen, and with which prompt")
    ap.add_argument("pdf")
    ap.add_argument("--show", type=int, help="print the exact prompt of this page")
    a = ap.parse_args()
    step1 = step1_run.run(a.pdf, None, ROOT / "output" / "cache" / Path(a.pdf).stem.replace(" ", "_"))
    plans = planner.plan(step1)
    if a.show:
        p = plans[a.show]
        print(prompt(step1[a.show], p) or f"Page {a.show}: no Qwen call ({p['why']})")
        return
    print(f"{'page':>4}  {'type':<12}{'call':<7}{'pen cells':>9}  {'prompt size':>11}  parts / reason")
    for n, p in plans.items():
        cells = len(planner.written_cells(step1[n])) if p["mode"] == "full" else ""
        print(f"{n:>4}  {step1[n]['type']:<12}{p['mode']:<7}{cells:>9}  {len(prompt(step1[n], p)):>11}  {p['why'] or ' + '.join(p['parts'])}")
    n = Counter(p["mode"] for p in plans.values())
    print(f"\n{len(plans)} pages: {n['full']} main calls, {n['small']} small calls, {n['skip']} without a call. "
          f"Main batch no.: {planner.main_batch(step1) or 'not found'}")


if __name__ == "__main__":
    main()
