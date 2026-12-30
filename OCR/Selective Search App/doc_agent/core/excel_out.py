"""
core/excel_out.py - write the results workbook.

Sheet "Results"          one row per parameter, in the same order as the input:
                         Parameter | Stage | Occurrences | Value(s) | Unit(s) | Page(s) |
                         Where / section | Evidence | Status | Note
                         Several occurrences are listed in the same cell, numbered 1) 2) 3),
                         so line N of Value(s), Page(s) and Evidence belong together.
Sheet "All occurrences"  one row per occurrence (easy to filter / sort)
Sheet "Document map"     segments of the PDF (report, annexures, sections)

Colours: green = found, yellow = needs review, red = not found.
"""
import re

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

FILL = {"found": PatternFill("solid", fgColor="E2EFDA"),
        "needs_review": PatternFill("solid", fgColor="FFF2CC"),
        "not_found": PatternFill("solid", fgColor="F8CBAD")}
WRAP = Alignment(wrap_text=True, vertical="top")
BOLD = Font(bold=True)


def _excel_value(value):
    """'104.278' -> 104.278 (a number in Excel); everything else stays text."""
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text) and not (len(text) > 1 and text.startswith("0")) and len(text) < 15:
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _numbered(items):
    if len(items) == 1:
        return str(items[0])
    return "\n".join(f"{k}) {v}" for k, v in enumerate(items, start=1))


def _header(ws, titles, widths):
    ws.append(titles)
    for k, w in enumerate(widths, start=1):
        ws.cell(1, k).font = BOLD
        ws.column_dimensions[get_column_letter(k)].width = w
    ws.freeze_panes = "A2"


def write_workbook(params, results, out_path, doc_map=None, source_name=""):
    wb = openpyxl.Workbook()
    with_stage = any(p.stage for p in params)

    # ---- Results: one row per parameter ---------------------------------
    ws = wb.active
    ws.title = "Results"
    titles = (["Parameter"] + (["Stage"] if with_stage else []) +
              ["Occurrences", "Value(s)", "Unit(s)", "Page(s)", "Where / section",
               "Evidence (source text)", "Status", "Note"])
    widths = [34] + ([16] if with_stage else []) + [11, 18, 8, 9, 34, 90, 13, 45]
    _header(ws, titles, widths)
    for p in params:
        r = results[p.id]
        occ = r["occurrences"]
        where = [(o["where"] or o["section"] or o["segment"])[:60] for o in occ]
        if len(occ) > 1:                       # number notes by occurrence: "1) ...  3) ..."
            notes = [f"{k}) {o['note']}" for k, o in enumerate(occ, start=1) if o["note"]]
        else:
            notes = [o["note"] for o in occ if o["note"]]
        notes = notes or ([r["note"]] if r["note"] else [])
        statuses = (_numbered([o["status"] for o in occ])
                    if len(occ) > 1 and len({o["status"] for o in occ}) > 1 else r["status"])
        row = ([p.name] + ([p.stage] if with_stage else []) +
               [len(occ),
                _excel_value(occ[0]["value"]) if len(occ) == 1 else _numbered([o["value"] for o in occ]),
                _numbered([o["unit"] or "" for o in occ]) if any(o["unit"] for o in occ) else "",
                occ[0]["page"] if len(occ) == 1 else _numbered([o["page"] for o in occ]),
                _numbered(where) if occ else "",
                _numbered([o["source_text"] for o in occ]) if occ else "",
                statuses,
                "\n".join(notes)])
        ws.append(row)
        n = ws.max_row
        for c in range(1, len(row) + 1):
            ws.cell(n, c).alignment = WRAP
        ws.cell(n, titles.index("Status") + 1).fill = FILL.get(r["status"], PatternFill())
        ws.row_dimensions[n].height = max(15, 15 * max(1, len(occ)) * (2 if occ else 1))

    # ---- All occurrences: one row per occurrence ---------------------------
    wo = wb.create_sheet("All occurrences")
    _header(wo, ["Parameter", "Stage", "#", "Value", "Unit", "Page", "Where", "Label", "Section",
                 "Segment", "Handwritten", "OCR conf.", "Status", "Note", "Evidence (source text)"],
            [34, 14, 4, 16, 7, 6, 26, 26, 30, 8, 11, 9, 13, 40, 90])
    for p in params:
        r = results[p.id]
        if not r["occurrences"]:
            wo.append([p.name, p.stage, "", "", "", "", "", "", "", "", "", "", r["status"], r["note"], ""])
            wo.cell(wo.max_row, 13).fill = FILL.get(r["status"], PatternFill())
            continue
        for k, o in enumerate(r["occurrences"], start=1):
            conf = o["confidence"]
            wo.append([p.name, p.stage, k, _excel_value(o["value"]), o["unit"] or "", o["page"],
                       o["where"], o["label"], o["section"], o["segment"],
                       "yes" if o["handwritten"] else "", round(conf, 2) if isinstance(conf, float) else conf,
                       o["status"], o["note"], o["source_text"]])
            wo.cell(wo.max_row, 13).fill = FILL.get(o["status"], PatternFill())
    wo.auto_filter.ref = wo.dimensions

    # ---- Document map ---------------------------------------------------------
    if doc_map:
        wm = wb.create_sheet("Document map")
        _header(wm, ["Segment", "Pages", "Name", "Found by", "Section headings"], [10, 10, 60, 22, 90])

        def add(node, depth):
            a, b = node["pages"]
            heads = "; ".join(f"p.{s['page']} {s['title']}" for s in node.get("sections", [])[:30])
            wm.append([node["id"], f"{a}" if a == b else f"{a}-{b}", "   " * depth + node["name"],
                       node["source"], heads])
            for child in node.get("children", []):
                add(child, depth + 1)

        for n in doc_map["segments"]:
            add(n, 0)

    wb.properties.title = f"Results for {source_name}" if source_name else "Results"
    wb.save(out_path)
