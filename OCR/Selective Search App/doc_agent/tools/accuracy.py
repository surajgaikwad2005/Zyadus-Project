"""
tools/accuracy.py - ACCURACY TEST BENCH for selective search (OC-02 / OC-08).

OCR / extraction accuracy can only be measured against values a person has checked. This tool
compares one selective-search run with such a "truth" file and reports:

  * field-level accuracy: is the agent's BEST value right?  is the right value among its suggestions?
    is it on the right page?
  * the same split by printed / handwritten / calculated / critical fields
  * calibration: accuracy per confidence band (>=95%, 90-95%, 80-90%, <80%) - tells whether a
    high confidence can be trusted (a wrong value at 99% is the dangerous case)
  * the reviewer's verdicts of that run (review.json): correct / edited / wrong / under review,
    with bulk-accepted fields shown apart (bulk accept is not a real check)

The truth file is an Excel laid out like the parameter list (Parameter | Value | Unit | PDF page ...):
for now the reference template's Value column; later a BMR + hand-verified values per batch.
The agent itself never reads the Value column.

Run:   python tools\\accuracy.py <run id or output\\web\\<id> folder> [truth.xlsx] [--json out.json]
       (truth defaults to the template the run was made with, from templates\\)
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # doc_agent
sys.path.insert(0, HERE)

import openpyxl                                      # noqa: E402

from tools.evaluate import as_text, pages_of, same_value   # noqa: E402

BANDS = [(0.95, "≥ 95%"), (0.90, "90-95%"), (0.80, "80-90%"), (0.0, "< 80%")]
NOT_RECORDED = re.compile(r"not\s+(recorded|written|found|available)|^\s*(n/?a|-|—)\s*$", re.I)


# ------------------------------------------------------------------ reading
def load_run(arg):
    folder = arg if os.path.isdir(arg) else os.path.join(HERE, "output", "web", arg)
    if not os.path.isfile(os.path.join(folder, "result.json")):
        sys.exit(f"no result.json in {folder}")
    res = json.load(open(os.path.join(folder, "result.json"), encoding="utf-8"))
    rv_path = os.path.join(folder, "review.json")
    review = json.load(open(rv_path, encoding="utf-8")) if os.path.isfile(rv_path) else {}
    return folder, res, review


def load_truth(xlsx):
    """{row: {"value", "pages", "critical"}} from the sheet's Parameter / Value / PDF page columns."""
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    out = {}
    for ws in wb.worksheets:
        cols = {}
        for row in ws.iter_rows():
            heads = {str(c.value or "").strip().lower(): c.column for c in row}
            if "parameter" in heads and "value" in heads:          # a header row (one per stage block)
                cols = {"value": heads["value"],
                        "page": next((v for k, v in heads.items() if "page" in k), None),
                        "critical": next((v for k, v in heads.items() if "critical" in k), None)}
                continue
            if not cols:
                continue
            r = row[0].row
            v = ws.cell(r, cols["value"]).value
            if v in (None, "") or not str(ws.cell(r, 1).value or "").strip():
                continue
            crit = ws.cell(r, cols["critical"]).value if cols["critical"] else None
            out.setdefault(ws.title, {})[r] = {
                "value": v,
                "pages": pages_of(ws.cell(r, cols["page"]).value) if cols["page"] else set(),
                "critical": str(crit or "").strip().lower() in ("y", "yes", "x", "true", "1", "critical")}
    return out


# ------------------------------------------------------------------ comparing
def _as_date(text):
    if isinstance(text, (date, datetime)):
        return text.date() if isinstance(text, datetime) else text
    m = re.search(r"(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{2,4})", str(text))
    if not m:
        return None
    a, b, c = m.groups()
    try:
        if len(a) == 4:
            return date(int(a), int(b), int(c))
        y = int(c) + (2000 if len(c) == 2 else 0)
        return date(y, int(b), int(a))                              # BMRs write dd/mm/yy
    except ValueError:
        return None


def verdict(agent_value, truth):
    """'exact' | 'format' (same meaning, written differently) | 'wrong'"""
    if agent_value in (None, ""):
        return "wrong"
    if isinstance(truth, (date, datetime)) or _as_date(truth):
        d1, d2 = _as_date(truth), _as_date(agent_value)
        if d1 and d2:
            return "exact" if d1 == d2 and str(agent_value).strip() == as_text(truth) else \
                ("format" if d1 == d2 else "wrong")
    if same_value(agent_value, truth):
        return "exact"
    t, a = as_text(truth).strip().lower(), str(agent_value).strip().lower()
    if t in ("confirmed", "yes", "done", "ok") and a in ("[x]", "yes", "done", "ok", "confirmed", "✓"):
        return "format"
    return "wrong"


def band(conf):
    if conf is None:
        return "no confidence"
    return next(name for lo, name in BANDS if conf >= lo)


def evaluate(res, review, truth):
    rows = []
    for it in res["items"]:
        sheet = truth.get(it.get("sheet") or "", None) or next(iter(truth.values()), {})
        t = sheet.get(it.get("row"))
        if t is None:
            continue                                               # no checked value for this field
        vals = it.get("values") or []
        best = next((v for v in vals if v.get("best")), vals[0] if vals else None)
        not_rec = bool(NOT_RECORDED.search(as_text(t["value"])))
        if best is None:
            v = "exact" if not_rec else "missed"
        else:
            v = verdict(best["value"], t["value"])
        among = best is not None and any(verdict(x["value"], t["value"]) != "wrong" for x in vals)
        rd = (review.get(it["id"]) or {})
        rows.append({
            "id": it["id"], "stage": it.get("stage") or "", "name": it["name"],
            "truth": as_text(t["value"]), "agent": best["value"] if best else "",
            "verdict": v, "among": among or (best is None and not_rec),
            "page_ok": bool(best and t["pages"] and best.get("page") in t["pages"]),
            "confidence": best.get("confidence") if best else None,
            "handwritten": bool(best and best.get("handwritten")),
            "calculated": bool(it.get("calculated")),
            "critical": t["critical"] or bool(it.get("critical")),
            "status": best.get("status") if best else "not_found",
            "decision": rd.get("decision"), "bulk": bool(rd.get("bulk")),
        })
    return rows


# ------------------------------------------------------------------ report
def pct(a, n):
    return f"{a}/{n} = {100 * a / n:.0f}%" if n else "-"


def summary(rows):
    n = len(rows)
    exact = sum(r["verdict"] == "exact" for r in rows)
    fmt = sum(r["verdict"] == "format" for r in rows)
    out = {"fields": n, "best_exact": exact, "best_same_meaning": exact + fmt,
           "among_suggestions": sum(r["among"] for r in rows),
           "page_ok": sum(r["page_ok"] for r in rows),
           # the dangerous case: a wrong value the agent did NOT send to review
           "silent_errors": [r["name"] for r in rows if r["verdict"] in ("wrong", "missed")
                             and r["status"] == "found"],
           "sent_to_review": sum(r["status"] != "found" for r in rows)}
    groups = {}
    for key, test in (("printed", lambda r: not r["handwritten"] and not r["calculated"]),
                      ("handwritten", lambda r: r["handwritten"] and not r["calculated"]),
                      ("calculated", lambda r: r["calculated"]), ("critical", lambda r: r["critical"])):
        g = [r for r in rows if test(r)]
        groups[key] = {"fields": len(g), "exact": sum(r["verdict"] == "exact" for r in g)}
    out["groups"] = groups
    cal = defaultdict(lambda: {"fields": 0, "exact": 0, "wrong": []})
    for r in rows:
        b = cal[band(r["confidence"])]
        b["fields"] += 1
        b["exact"] += r["verdict"] == "exact"
        if r["verdict"] == "wrong":
            b["wrong"].append(r["name"])
    out["calibration"] = {name: cal[name] for _, name in BANDS + [(None, "no confidence")] if name in cal}
    dec = Counter(r["decision"] or "undecided" for r in rows)
    checked = [r for r in rows if r["decision"] in ("correct", "edited", "wrong") and not r["bulk"]]
    out["review"] = {"decisions": dict(dec), "bulk_accepted": sum(r["bulk"] for r in rows),
                     "reviewer_accuracy": {"checked_one_by_one": len(checked),
                                           "accepted_as_is": sum(r["decision"] == "correct" for r in checked)}}
    return out


def print_report(folder, rows, s):
    print(f"\nRUN  {os.path.basename(folder)}\n")
    print(f"{'PARAMETER':34} {'STAGE':14} {'TRUTH':18} {'AGENT':18} {'CONF':>5}  {'H':1} RESULT")
    print("-" * 110)
    for r in rows:
        mark = {"exact": "ok", "format": "same, other format", "missed": "NOT FOUND",
                "wrong": "WRONG" + (" (right one among suggestions)" if r["among"] else "")}[r["verdict"]]
        conf = f"{100 * r['confidence']:.0f}%" if r["confidence"] is not None else "-"
        print(f"{r['name'][:34]:34} {r['stage'][:14]:14} {r['truth'][:18]:18} {str(r['agent'])[:18]:18} "
              f"{conf:>5}  {'h' if r['handwritten'] else ' '} {mark}")
    n = s["fields"]
    print("\nFIELD ACCURACY")
    print(f"  best value exactly right        {pct(s['best_exact'], n)}")
    print(f"  best value right, any format    {pct(s['best_same_meaning'], n)}")
    print(f"  right value among suggestions   {pct(s['among_suggestions'], n)}")
    print(f"  best value on a reference page  {pct(s['page_ok'], n)}")
    print(f"\nSAFETY  sent to review: {s['sent_to_review']}/{n}   wrong but NOT sent to review: "
          f"{len(s['silent_errors'])}" + (f"  ({', '.join(s['silent_errors'])})" if s["silent_errors"] else ""))
    print("\nBY KIND (best value exactly right)")
    for k, g in s["groups"].items():
        if g["fields"]:
            print(f"  {k:12} {pct(g['exact'], g['fields'])}")
    print("\nCALIBRATION (is the confidence trustworthy?)")
    for name, b in s["calibration"].items():
        wrong = f"   wrong: {', '.join(b['wrong'])}" if b["wrong"] else ""
        print(f"  {name:14} {pct(b['exact'], b['fields']):16}{wrong}")
    rv = s["review"]
    if any(k != "undecided" for k in rv["decisions"]):
        print("\nREVIEWER VERDICTS  " + ", ".join(f"{k}: {v}" for k, v in sorted(rv["decisions"].items())))
        ra = rv["reviewer_accuracy"]
        print(f"  bulk accepted: {rv['bulk_accepted']}   checked one by one: {ra['checked_one_by_one']}"
              f" (accepted as suggested: {ra['accepted_as_is']})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Accuracy of a selective-search run against checked values")
    ap.add_argument("run", help="run id (output\\web\\<id>) or its folder")
    ap.add_argument("truth", nargs="?", help="Excel with the checked values (default: the run's template)")
    ap.add_argument("--json", help="also write the rows + summary to this file")
    a = ap.parse_args()
    folder, res, review = load_run(a.run)
    truth_xlsx = a.truth
    if not truth_xlsx:
        meta = json.load(open(os.path.join(folder, "meta.json"), encoding="utf-8"))
        truth_xlsx = os.path.join(HERE, "templates", meta.get("template") or "")
    if not os.path.isfile(truth_xlsx):
        sys.exit(f"truth file not found: {truth_xlsx}")
    rows = evaluate(res, review, load_truth(truth_xlsx))
    s = summary(rows)
    print_report(folder, rows, s)
    if a.json:
        json.dump({"run": os.path.basename(folder), "truth": truth_xlsx, "summary": s, "rows": rows},
                  open(a.json, "w", encoding="utf-8"), indent=1, default=str)
        print(f"\nwritten: {a.json}")
