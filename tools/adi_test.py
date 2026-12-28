"""Test only: Azure Document Intelligence (ADI, Layout model) against our step 1 (Tesseract + OpenCV). The review does not use this file.

    python -m tools.adi_test                                  shows which pages would be sent; nothing leaves the PC
    python -m tools.adi_test --send                           sends them (paid) and compares
    python -m tools.adi_test --send --pages "E309373:64,143"  only these pages ("Fosfo:1-10"; several PDFs: "E309373:64 E309374:215")

Needs ADI_ENDPOINT and ADI_KEY in .env, and the saved step 1 results of the PDFs (output/cache/<pdf>/step1.json).
Every answer is kept in output/adi/<pdf>/: a page is never sent (or paid) twice. The pictures there show both results:
blue = cells of OpenCV, red = cells of ADI, green = headings of ADI."""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from step1_page import adi as azure, render                                                   # noqa: E402

CACHE, OUT = BASE / "output" / "cache", azure.OUT
SAME = 0.6                                                                     # two boxes are the same cell from this overlap on
BATCH = re.compile(r"[A-Z]{1,3}\d{5,8}")


# ---------- pages ----------

def pdfs():
    """{cache folder name: PDF path} of every PDF with a saved step 1."""
    found = {}
    for f in [*BASE.glob("*.pdf"), *sorted((BASE / "output" / "jobs").glob("*/*.pdf"), key=lambda p: p.stat().st_mtime)]:
        if not f.stem.endswith("_highlighted") and (CACHE / f.stem.replace(" ", "_") / "step1.json").exists():
            found[f.stem.replace(" ", "_")] = f
    return found


def step1(name):
    return {int(k): v for k, v in json.loads((CACHE / name / "step1.json").read_text(encoding="utf-8"))["pages"].items()}


KINDS = [                                                                      # one page of each kind per PDF
    ("sideways", lambda r: r["turn"] in (1, 3) and len(r["cells"]) > 15),
    ("upside down", lambda r: r["turn"] == 2),
    ("NA page", lambda r: r["struck"] == "full" and len(r["cells"]) > 15),
    ("partly NA", lambda r: r["struck"] == "part" and len(r["cells"]) > 25),
    ("BMR page", lambda r: r["type"] == "bmr" and len(r["cells"]) > 15),
    ("grey cells", lambda r: sum(v[1] for v in r["look"]) >= 5),
    ("printout", lambda r: r["type"] in ("printout", "audit_trail")),
    ("type unknown", lambda r: r["type"] == "unknown"),
]


def choose(pages, most):
    """Mixed pages without looking at their errors: the middle page of every kind."""
    out = {}
    for kind, fits in KINDS:
        some = [p for p, r in sorted(pages.items()) if p not in out and fits(r)]
        if some and len(out) < most:
            out[some[len(some) // 2]] = kind
    return out


def asked(text, names):
    """'E309373:64,143 Fosfo:20' -> {name: {page: "asked"}}; the start or a part of the name is enough."""
    out = {}
    for part in text.split():
        short, _, numbers = part.rpartition(":")
        fit = [n for n in names if short.lower() in n.lower()]
        if not short or len(fit) != 1:
            sys.exit(f"'{part}': write <PDF name>:<pages>. PDFs: {', '.join(names)}")
        out.setdefault(fit[0], {}).update({p: "asked" for n in numbers.split(",") if n
                                           for p in range(int(n.split("-")[0]), int(n.split("-")[-1]) + 1)})
    return out


# ---------- comparison ----------

def overlap(a, b):
    """Shared area / area of both together."""
    x, y = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if x <= 0 or y <= 0:
        return 0.0
    area = lambda c: (c[2] - c[0]) * (c[3] - c[1])
    return x * y / (area(a) + area(b) - x * y)


def compare(r, adi, batches):
    """r = step 1 of the page, adi = to_step1()."""
    boxes = [c["box"] for c in adi["cells"]]
    pairs = [max((overlap(c, b) for b in boxes), default=0) >= SAME for c in r["cells"]]
    # the batch number read letter by letter as it is known from the whole PDF
    reads = lambda words: any(t.strip(".,:;|") in batches for t, *_ in words)
    sure = lambda words: sum(1 for t, _, c, *_ in words if c >= 60 and re.search(r"\w{2}", t))
    return {"turn": [r["turn"], adi["turn"]], "words": [sure(r["words"]), sure(adi["words"])], "handwritten": len(adi["hand"]),
            "batch": [reads(r["words"]), reads(adi["words"])], "cells": [len(r["cells"]), len(boxes)], "same": sum(pairs),
            "headings": sum(c["kind"] != "content" for c in adi["cells"]), "merged": sum(c["rows"] * c["cols"] > 1 for c in adi["cells"])}


def draw(pdf, page_no, r, adi, file):
    im = np.ascontiguousarray(np.rot90(render.page_image(str(pdf), page_no), adi["turn"])[:, :, ::-1])
    h, w = im.shape[:2]
    at = lambda b, d: ((int(b[0] * w / 1000) + d, int(b[1] * h / 1000) + d), (int(b[2] * w / 1000) - d, int(b[3] * h / 1000) - d))
    if r["turn"] == adi["turn"]:
        for c in r["cells"]:
            cv2.rectangle(im, *at(c, 0), (220, 120, 0), 2)
    for c in adi["cells"]:
        cv2.rectangle(im, *at(c["box"], 4), (0, 0, 220) if c["kind"] == "content" else (0, 160, 0), 2)
    cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tofile(str(file))


def main():
    ap = argparse.ArgumentParser(description="ADI against our step 1 (test only)")
    ap.add_argument("--send", action="store_true", help="send the pages to Azure (paid); without it nothing is sent")
    ap.add_argument("--pages", help='e.g. "E309373:64,143 E309374:215"')
    ap.add_argument("--per-pdf", type=int, default=6)
    a = ap.parse_args()
    files = pdfs()
    steps = {n: step1(n) for n in files}
    plan = asked(a.pages, files) if a.pages else {n: choose(s, a.per_pdf) for n, s in steps.items()}
    for n, some in plan.items():
        if missing := sorted(set(some) - set(steps[n])):
            sys.exit(f"{n}: step 1 has no page {missing}")
    answer = lambda n, p: azure.answer_file(files[n], p)
    jobs = [(n, p) for n, some in plan.items() for p in some]
    todo = [j for j in jobs if not azure.saved(files[j[0]], j[1])]
    for n, some in plan.items():
        print(f"{n}: " + ", ".join(f"{p} ({kind})" for p, kind in sorted(some.items())))
    print(f"{len(jobs)} page(s), {len(jobs) - len(todo)} already saved, {len(todo)} to send")
    if todo and not a.send:
        print("Nothing was sent. Add --send to send them to Azure.")

    if todo and a.send:
        import httpx
        try:
            endpoint, key = azure.settings()
        except azure.Refused as e:
            sys.exit(str(e))
        with httpx.Client(timeout=60, follow_redirects=False) as client:
            def one(job):
                n, p = job
                try:
                    azure.fetch(client, endpoint, key, files[n], p)
                    print(f"  {n} page {p}: {azure.saved(files[n], p)['seconds']} s", flush=True)
                except Exception as e:                                         # one bad page does not stop the others
                    print(f"  {n} page {p}: NOT READ - {type(e).__name__}: {e}", flush=True)
            one(todo[0])                                                       # a wrong key or address shows after one page
            if azure.saved(files[todo[0][0]], todo[0][1]):
                with ThreadPoolExecutor(azure.AT_ONCE) as pool:
                    list(pool.map(one, todo[1:]))
            else:
                print("The first page failed: the others were not sent.")

    rows = []
    for n, p in jobs:
        if saved := azure.saved(files[n], p):
            adi, r = azure.to_step1(saved["result"]), steps[n][p]
            numbers = [s["batch_no"] for s in steps[n].values() if BATCH.fullmatch(s["batch_no"])]
            main_no = max(set(numbers), key=numbers.count) if numbers else ""
            rows.append({"pdf": n, "page": p, "kind": plan[n][p], "seconds": saved["seconds"], **compare(r, adi, {main_no} - {""})})
            draw(files[n], p, r, adi, answer(n, p).with_suffix(".jpg"))
    if not rows:
        return
    pair = lambda v: "/".join(("yes" if x else "no") if isinstance(x, bool) else str(x) for x in v)
    print("\nEvery pair = ours / ADI. same = cells found by both")
    print(f"{'PDF':<14}{'page':>5}  {'kind':<14}{'turn':<7}{'sure words':<12}{'batch no.':<11}{'cells':<10}{'same':<6}{'headings':<10}{'merged':<8}{'seconds'}")
    for v in rows:
        print(f"{v['pdf'][:12]:<14}{v['page']:>5}  {v['kind']:<14}{pair(v['turn']):<7}{pair(v['words']):<12}{pair(v['batch']):<11}{pair(v['cells']):<10}"
              f"{v['same']:<6}{v['headings']:<10}{v['merged']:<8}{v['seconds']}")
    total = lambda k, i: sum(v[k][i] for v in rows)
    print(f"\n{len(rows)} pages: same turn {sum(v['turn'][0] == v['turn'][1] for v in rows)}; batch no. read right on ours {total('batch', 0)}, ADI {total('batch', 1)} pages; "
          f"sure words {total('words', 0)} / {total('words', 1)}; cells {total('cells', 0)} / {total('cells', 1)}, found by both {sum(v['same'] for v in rows)}")
    (OUT / "compare.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Pictures and compare.json: {OUT}")


if __name__ == "__main__":
    main()
