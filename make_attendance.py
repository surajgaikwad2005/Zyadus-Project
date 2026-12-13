"""Make a TEST attendance register (Excel) for one BMR / BPR PDF, in the layout P5 reads (see attendance.py).

    python make_attendance.py "C:/path/ZE30006 - BMR Verapamil 240 mg.pdf"
    python make_attendance.py "C:/path/file.pdf" --test-cases        also mark 2 signers Absent / Weekly Off
    python make_attendance.py "C:/path/file.pdf" --out my_sheet.xlsx

Where the data comes from: the saved page readings of that PDF (output/cache/<pdf name>/), so run the review on
the PDF once first. No AI call is made here.
  - Employees  = the people in the BMR signature log pages (Emp. No., name, department).
  - Dates      = the dates those people signed (signature log + sign boxes), within the batch period.
  - Attendance = 'Shift A' on every date a person signed, '-' on the other dates.
  --test-cases = one signer 'Absent' and one 'Weekly Off' on a date they signed, so the attendance check has
                 something to find (listed on the 'BMR vs Attendance' sheet).

The file is saved as output/attendance_<batch>.xlsx. main.py picks it up by itself for that batch.
This is TEST data built from the BMR, not an HR register: the title says so.
"""
import argparse
import glob
import json
import re
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from attendance import _name_score                     # same name matching as the attendance check  # noqa: E402
from rules_check import parse_date                     # same date reading (dd/mm/yy)                # noqa: E402

FILL = {"title": "305496", "sub": "BDD7EE", "head": "305496", "shift": "C6EFCE", "absent": "FFC7CE",
        "off": "FFEB9C", "warn": "FCE4D6"}
thin = Side(style="thin", color="BFBFBF")
BOX = Border(left=thin, right=thin, top=thin, bottom=thin)


def fill(key):
    return PatternFill("solid", fgColor=FILL[key])


def read_cache(pdf):
    folder = BASE / "output" / "cache" / pdf.stem.replace(" ", "_")
    pages = {}
    for f in glob.glob(str(folder / "page_[0-9][0-9][0-9][0-9].json")):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        pages[int(re.search(r"page_(\d{4})", f).group(1))] = d.get("llm") or d
    if not pages:
        sys.exit(f"No saved page readings for this PDF in {folder}.\nRun the review on it once first, then run "
                 f"this script again.")
    refs = Counter(json.loads(Path(f).read_text(encoding="utf-8")).get("ref")
                   for f in glob.glob(str(folder / "p1_*.json")))
    refs.pop(None, None), refs.pop("", None)
    p15 = [json.loads(Path(f).read_text(encoding="utf-8")).get("answer") or {}
           for f in glob.glob(str(folder / "p15_*.json"))]
    products = Counter(str(a.get("product") or "").strip() for a in p15 if a.get("is_bmr_page"))
    products.pop("", None)
    batch = refs.most_common(1)[0][0] if refs else ""
    if not batch:
        m = re.search(r"\b([A-Z]{1,3}\d{5,7})\b", pdf.stem.upper())
        batch = m.group(1) if m else ""
    return pages, batch, (products.most_common(1)[0][0] if products else "")


def collect(pages):
    """Employees from the signature log pages + sign events (page, step, written name, date, employee)."""
    staff = {}
    log_dates = []
    for page, f in sorted(pages.items()):
        for r in (f.get("signature_log") or {}).get("rows") or []:
            name = str(r.get("name") or "").strip().rstrip(".")
            if not name:
                continue
            key = str(r.get("emp_id") or "").strip() or name.lower()
            e = staff.setdefault(key, {"emp_id": str(r.get("emp_id") or "").strip(), "name": name,
                                       "dept": str(r.get("department") or "").strip(), "dates": {}})
            d = parse_date(r.get("date"))
            if d:
                log_dates.append(d)
                e["dates"].setdefault(d, (page, f"Signature log - {r.get('activity') or ''}".strip(" -"), name))
    events = []
    for page, f in sorted(pages.items()):
        for b in f.get("sign_boxes") or []:
            d = parse_date(b.get("date")) or parse_date(b.get("row_date"))
            if not (b.get("signed") and not b.get("struck_off") and d and b.get("name")):
                continue
            best, score = None, 0
            for e in staff.values():
                s = _name_score(b["name"], e["name"])
                if s > score:
                    best, score = e, s
            if best:
                step = " - ".join(str(x) for x in (b.get("section"), b.get("label")) if x)
                events.append((page, step, str(b["name"]), d, best))
    return staff, log_dates, events


def main():
    ap = argparse.ArgumentParser(description="Make a test attendance register from a reviewed BMR / BPR PDF")
    ap.add_argument("pdf")
    ap.add_argument("--out", help="Excel file to write (default output/attendance_<batch>.xlsx)")
    ap.add_argument("--test-cases", action="store_true", help="mark 2 signers Absent / Weekly Off on a sign date")
    a = ap.parse_args()
    pdf = Path(a.pdf)
    pages, batch, product = read_cache(pdf)
    if not batch:
        sys.exit("Batch number not found in the saved readings or the file name.")
    staff, log_dates, events = collect(pages)
    if not staff:
        sys.exit("No signature log rows found in this PDF: there is no list of employees to build the sheet from.")

    # batch period: around the signature log dates (form approval dates years earlier are left out)
    centre = sorted(log_dates)[len(log_dates) // 2] if log_dates else sorted(e[3] for e in events)[len(events) // 2]
    lo, hi = centre - timedelta(days=60), centre + timedelta(days=60)
    for page, step, written, d, e in events:
        if lo <= d <= hi:
            e["dates"].setdefault(d, (page, step, written))
    for e in staff.values():
        e["dates"] = {d: v for d, v in e["dates"].items() if lo <= d <= hi}
    dates = sorted({d for e in staff.values() for d in e["dates"]})
    if not dates:
        sys.exit("No sign dates found within the batch period.")
    status = {(k, d): "Shift A" for k, e in staff.items() for d in e["dates"]}

    tests = []
    if a.test_cases:                                    # two people who signed, on one of their sign dates
        signers = [k for k, e in staff.items() if e["dates"]][:2]
        for k, word in zip(signers, ("Absent", "Weekly Off")):
            d = sorted(staff[k]["dates"])[-1]
            status[(k, d)] = word
            tests.append((k, d, word))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Attendance Register"
    cols = ["Emp. ID", "Employee Name", "Department", "Role"] + [f"{d:%d/%m/%Y}" for d in dates] + ["Remarks"]
    last = openpyxl.utils.get_column_letter(len(cols))
    ws.append(["ATTENDANCE REGISTER (TEST DATA - made from the BMR sign boxes, not an HR register)"])
    ws.append([f"Batch No.: {batch}   |   Product: {product or '-'}   |   "
               f"Batch Dates: {dates[0]:%d/%m/%Y} to {dates[-1]:%d/%m/%Y}"])
    ws.append(cols)
    ws.merge_cells(f"A1:{last}1"), ws.merge_cells(f"A2:{last}2")
    ws["A1"].font, ws["A1"].fill = Font(bold=True, color="FFFFFF", size=12), fill("title")
    ws["A2"].font, ws["A2"].fill = Font(bold=True), fill("sub")
    for c in ws[3]:
        c.font, c.fill, c.border = Font(bold=True, color="FFFFFF"), fill("head"), BOX
    for k, e in sorted(staff.items(), key=lambda kv: (kv[1]["dept"], kv[1]["name"])):
        role = "IPQA Officer" if re.search(r"(?i)\bQA\b|quality", e["dept"]) else "Operator"
        vals = [status.get((k, d), "-") for d in dates]
        note = next((f"Test case: {w} on {d:%d/%m/%Y}" for t, d, w in tests if t == k), None)
        emp = int(e["emp_id"]) if e["emp_id"].isdigit() else e["emp_id"]
        ws.append([emp, e["name"], e["dept"], role] + vals + [note])
        for c, v in zip(ws[ws.max_row][4:], vals):
            c.fill = fill("shift" if v.startswith("Shift") else "absent" if v == "Absent" else
                          "off" if v in ("Weekly Off", "Leave") else "sub") if v != "-" else PatternFill()
            c.font = Font(bold=v != "-")
    for row in ws.iter_rows(min_row=3, max_row=ws.max_row):
        for c in row:
            c.border, c.alignment = BOX, Alignment(horizontal="center", vertical="center")
    ws.append([])
    ws.append(["Legend:", "Shift A/B/C = Present & working", "Absent = Not present", "Leave = Approved leave",
               "Weekly Off = Scheduled off", "- = Not on this batch date"])
    ws.append(["Shift times:", "Shift A: 06:00-14:00   |   Shift B: 14:00-22:00   |   Shift C: 22:00-06:00"])
    for col, w in zip("ABCD", (10, 22, 14, 14)):
        ws.column_dimensions[col].width = w
    for i in range(len(dates)):
        ws.column_dimensions[openpyxl.utils.get_column_letter(5 + i)].width = 12
    ws.column_dimensions[last].width = 30
    ws.freeze_panes = "E4"

    cx = wb.create_sheet("BMR vs Attendance")
    cx.append(["CROSS-CHECK: BMR SIGN BOXES vs ATTENDANCE REGISTER"])
    cx.merge_cells("A1:H1")
    cx["A1"].font, cx["A1"].fill = Font(bold=True, color="FFFFFF", size=12), fill("title")
    cx.append(["BMR Page", "Step / Section", "Name in Sign Box", "Sign Date", "Emp. ID", "Department",
               "Attendance on Sign Date", "Finding"])
    for c in cx[2]:
        c.font, c.fill, c.border = Font(bold=True, color="FFFFFF"), fill("head"), BOX
    for k, e in sorted(staff.items(), key=lambda kv: kv[1]["name"]):
        for d, (page, step, written) in sorted(e["dates"].items()):
            st = status[(k, d)]
            find = {"Absent": "Signer was Absent on this date",
                    "Weekly Off": "Signed on Weekly Off day"}.get(st)
            cx.append([page, step, written, f"{d:%d/%m/%y}", e["emp_id"], e["dept"], st, find])
            if find:
                for c in cx[cx.max_row]:
                    c.fill = fill("warn")
    for row in cx.iter_rows(min_row=2, max_row=cx.max_row):
        for c in row:
            c.border = BOX
    for col, w in zip("ABCDEFGH", (9, 46, 18, 11, 10, 14, 22, 32)):
        cx.column_dimensions[col].width = w

    out = Path(a.out) if a.out else BASE / "output" / f"attendance_{batch}.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"Saved: {out}")
    print(f"  Batch {batch} | {len(staff)} employees | {len(dates)} dates "
          f"({dates[0]:%d/%m/%Y} to {dates[-1]:%d/%m/%Y}) | {sum(len(e['dates']) for e in staff.values())} sign-days")
    for k, d, w in tests:
        print(f"  Test case: {staff[k]['name']} marked {w} on {d:%d/%m/%Y}")


if __name__ == "__main__":
    main()
