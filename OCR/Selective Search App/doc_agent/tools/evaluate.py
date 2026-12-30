"""
tools/evaluate.py - OPTIONAL accuracy check while building / validating the agent.

Compares the agent's results workbook (run_excel.py) with an Excel filled in by a
person (parameter | value | unit | page ...). For every parameter of the manual file:
does the correct value appear among the agent's occurrences, and on the right page?
Not part of normal use - the agent never reads the manual file.

Run:  python tools\\evaluate.py output\\params_input_results.xlsx data\\manual_filled.xlsx
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # project folder

import openpyxl                               # noqa: E402

import config                                 # noqa: E402
from core.excel_io import read_parameters     # noqa: E402


def pages_of(value):
    """'108–109' -> {108, 109};  '11, 107' -> {11, 107};  12 -> {12}"""
    text = str(value or "").replace("–", "-").replace("—", "-")
    out = set()
    for a, b in re.findall(r"(\d+)\s*(?:-\s*(\d+))?", text):
        out.update(range(int(a), int(b) + 1) if b else [int(a)])
    return out


def as_text(v):
    if hasattr(v, "strftime"):                        # Excel time / date cell
        return v.strftime("%H:%M") if not hasattr(v, "year") else v.strftime("%Y-%m-%d")
    return str(v)


def same_value(a, b):
    """Numbers compared as numbers (104.278 == '104.278 kg'); times as hh:mm; text as text."""
    a, b = as_text(a), as_text(b)
    ta = re.search(r"(\d{1,2})\s*[:.]\s*(\d{2})(?!\d)", a) if ":" in a or ":" in b else None
    tb = re.search(r"(\d{1,2})\s*[:.]\s*(\d{2})(?!\d)", b) if ta else None
    if ta and tb:
        return (int(ta[1]), ta[2]) == (int(tb[1]), tb[2])
    na = re.findall(r"-?\d+(?:\.\d+)?", a.replace(",", ""))
    nb = re.findall(r"-?\d+(?:\.\d+)?", b.replace(",", ""))
    if na and nb:
        return abs(float(na[0]) - float(nb[0])) < 1e-6
    return a.strip().lower() == b.strip().lower()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python tools\\evaluate.py <agent_results.xlsx> <manual_filled.xlsx>")
    results_xlsx, truth_xlsx = sys.argv[1], sys.argv[2]

    # agent: parameter name -> [(value, page, status)]
    occ = {}
    ws = openpyxl.load_workbook(results_xlsx, data_only=True)["All occurrences"]
    head = [c.value for c in ws[1]]
    ix = {h: head.index(h) for h in ("Parameter", "Value", "Page", "Status")}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[ix["Value"]] not in (None, ""):
            item = (row[ix["Value"]], row[ix["Page"]], row[ix["Status"]])
            lst = occ.setdefault(str(row[ix["Parameter"]]).strip().lower(), [])
            if item not in lst:                    # a repeated parameter lists the same occurrences
                lst.append(item)

    # manual answers
    params = read_parameters(truth_xlsx, sheet=config.EXCEL_SHEET, columns=config.EXCEL_COLUMNS,
                             calculated_markers=config.CALCULATED_MARKERS)
    wt = openpyxl.load_workbook(truth_xlsx, data_only=True)[params[0].sheet]

    n = hit = hit_page = hit_found = 0
    print(f"{'PARAMETER':36} {'STAGE':16} {'MANUAL':12} {'#OCC':>4}  IN OCCURRENCES?")
    print("-" * 95)
    for p in params:
        truth = wt.cell(p.row, p.cols["value"]).value if "value" in p.cols else None
        if truth in (None, "") or p.is_calculated:
            continue
        tpages = pages_of(wt.cell(p.row, p.cols["page"]).value) if "page" in p.cols else set()
        mine = occ.get(p.name.strip().lower(), [])
        match = [o for o in mine if same_value(o[0], truth)]
        n += 1
        if match:
            hit += 1
            hit_page += any(o[1] in tpages for o in match) if tpages else 0
            hit_found += any(o[2] == "found" for o in match)
        flag = "yes" + (" (page ok)" if match and tpages and any(o[1] in tpages for o in match) else "") \
            if match else "NO"
        print(f"{p.name[:36]:36} {p.stage[:16]:16} {as_text(truth)[:12]:12} {len(mine):>4}  {flag}")
    print(f"\nCorrect value among occurrences: {hit}/{n} = {100 * hit / max(n, 1):.0f}%"
          f"   (on a correct page: {hit_page}, marked found: {hit_found})")
