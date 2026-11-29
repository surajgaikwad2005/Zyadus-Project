"""Write the review outputs.

  <name>_review.xlsx      Findings, Rule status, Pages, Dropped, Summary
  <name>_review.docx      the same findings as a Word report
  <name>_highlighted.pdf  the BMR with each problem highlighted and a box giving the reason next to it
"""
from collections import Counter

import pymupdf
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

SEVERITY_ORDER = {"Critical": 0, "Major": 1, "Minor": 2}
SEVERITY_FILL = {"Critical": "FF7C80", "Major": "F8CBAD", "Minor": "FFF2CC"}
STATUS_FILL = {"FAIL": "F8CBAD", "PASS": "C6EFCE", "NOT CHECKED": "FFEB9C"}
FINDING_COLUMNS = ["PDF name", "Page no.", "Rule ID", "Rule", "Finding (what is present)", "Error", "Reason",
                   "Second look"]


def pages_text(page):
    if page is None:
        return "whole record"
    return ", ".join(map(str, page)) if isinstance(page, list) else str(page)


def first_page(f):
    p = f["page"]
    return (p[0] if isinstance(p, list) else p) or 0


def ordered(findings):
    return sorted(findings, key=lambda f: (first_page(f), SEVERITY_ORDER.get(f["rule"]["severity"], 3), f["rule_id"]))


def finding_row(pdf_name, f):
    return [pdf_name, pages_text(f["page"]), f["rule_id"], f["rule"]["rule"], f["finding"], f["error"], f["reason"],
            f.get("verified") or ""]


def cell_value(v):
    if v is None or isinstance(v, (str, int, float)):
        return v
    return ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)


# ================================================================ Excel
def _sheet(wb, title, headers, rows, widths, fill_col=None, fills=None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for row in rows:
        ws.append([cell_value(v) for v in row])
        if fill_col is not None and row[fill_col] in fills:
            ws.cell(ws.max_row, fill_col + 1).fill = PatternFill("solid", fgColor=fills[row[fill_col]])
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def summary_lines(pdf_name, findings, status, dropped, meta):
    st = Counter(s["status"] for s in status)
    prim = [s for s in status if s["rule"]["id"].startswith("P")]
    return [
        ("PDF", pdf_name), ("Pages reviewed", meta["pages"]), ("LLM", meta["llm"]), ("Run time", meta["time"]),
        ("Findings", len(findings)),
        ("Dropped by second look", len(dropped)),
        ("Rules", f"{len(status)}: FAIL {st['FAIL']}, PASS {st['PASS']}, NOT CHECKED {st['NOT CHECKED']}"),
        ("Primary rules (P1-P15) checked", f"{sum(s['status'] != 'NOT CHECKED' for s in prim)} of {len(prim)}"),
        ("Note", "Findings are flags for QA review, not final decisions."),
    ]


REPORT_COLUMNS = ["Page No.", "Rule", "Error", "Reason"]


def report_rows(findings):
    """One row per finding: page, rule, error, reason (nothing else)."""
    return [[pages_text(f["page"]), f["rule_id"], f["error"], f["reason"]] for f in ordered(findings)]


def write_json(path, findings, dropped, meta):
    """Findings for the web page: errors + 'Check by hand' items (page, rule, error, reason, severity)."""
    import json

    def row(f, kind):
        return {"page": pages_text(f.get("page")), "first_page": first_page(f) if f.get("page") is not None else 0,
                "rule": f.get("rule_id") or "", "severity": (f.get("rule") or {}).get("severity", ""),
                "error": f.get("error") or "", "reason": f.get("reason") or "", "kind": kind}
    errors = [row(f, "error") for f in ordered(findings)]
    checks = [row(f, "check") for f in dropped if f.get("error") == "Check by hand" and f.get("rule")]
    checks.sort(key=lambda r: (r["first_page"], r["rule"]))
    path.write_text(json.dumps({"meta": meta, "findings": errors + checks}, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def write_excel(path, pdf_name, pages, findings, status, dropped, meta):
    """One sheet only: Page No. | Rule | Error | Reason."""
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, "Findings", REPORT_COLUMNS, report_rows(findings), [10, 8, 34, 90])
    wb.save(path)


# ================================================================ Word
def _shade(cell, hex_color):
    tc = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tc.append(shd)


def _table(doc, headers, rows, widths_cm, fill_col=None, fills=None, font_pt=8):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = h
        c.paragraphs[0].runs[0].font.bold = True
        c.paragraphs[0].runs[0].font.size = Pt(font_pt)
        c.paragraphs[0].runs[0].font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        _shade(c, "305496")
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = "" if v is None else str(cell_value(v))
            for p in cells[i].paragraphs:
                for r in p.runs:
                    r.font.size = Pt(font_pt)
            if fill_col == i and v in (fills or {}):
                _shade(cells[i], fills[v])
    for row in t.rows:
        for i, w in enumerate(widths_cm):
            row.cells[i].width = Cm(w)
    return t


def write_word(path, pdf_name, findings, status, dropped, meta):
    """One table only: Page No. | Rule | Error | Reason."""
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.5))
    doc.styles["Normal"].font.size = Pt(9)
    doc.add_heading(f"BMR review - {pdf_name}", level=1)
    if findings:
        rows = [[pg, (f.get("rule") or {}).get("rule") or rid, err, why]          # Word: rule TEXT, not "P4"
                for f, (pg, rid, err, why) in zip(ordered(findings), report_rows(findings))]
        _table(doc, REPORT_COLUMNS, rows, [1.8, 6.5, 4.5, 12], font_pt=9)
    else:
        doc.add_paragraph("No errors found.")
    doc.save(path)


# ================================================================ highlighted PDF
def _rect(f, page):
    """Problem area in page coordinates as displayed, or None."""
    b = f.get("bbox")
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        x0, y0, x1, y1 = b
        if 0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000 and (x1 - x0) * (y1 - y0) < 600000:
            W, H = page.rect.width, page.rect.height
            return pymupdf.Rect(x0 * W / 1000, y0 * H / 1000, x1 * W / 1000, y1 * H / 1000)
    return None


def _place_text(page, target, size, taken):
    """Spot for the reason text next to the mark (right, left, below, above) that does not cover other text."""
    W, H = page.rect.width, page.rect.height
    w, h = size
    if target is None:
        candidates = [pymupdf.Rect(W - w - 6, 6, W - 6, 6 + h)]
    else:
        candidates = [pymupdf.Rect(target.x1 + 4, target.y0, target.x1 + 4 + w, target.y0 + h),
                      pymupdf.Rect(target.x0 - 4 - w, target.y0, target.x0 - 4, target.y0 + h),
                      pymupdf.Rect(target.x0, target.y1 + 2, target.x0 + w, target.y1 + 2 + h),
                      pymupdf.Rect(target.x0, target.y0 - 2 - h, target.x0 + w, target.y0 - 2)]
    for r in candidates:
        x0 = max(6, min(r.x0, W - w - 6))                           # keep inside the page
        r = pymupdf.Rect(x0, max(4, r.y0), x0 + w, max(4, r.y0) + h)
        for _ in range(40):                                        # slide down until free
            if not any(r.intersects(t) for t in taken) and r.y1 <= H - 4:
                taken.append(r)
                return r
            r = pymupdf.Rect(r.x0, r.y0 + h / 2, r.x1, r.y1 + h / 2)
    r = pymupdf.Rect(6, H - h - 6, 6 + w, H - 6)
    taken.append(r)
    return r


def write_pdf(path, pdf_path, findings):
    pdf = pymupdf.open(pdf_path)
    taken = {}
    count = 0
    for f in ordered(findings):
        pages = f["page"] if isinstance(f["page"], list) else [f["page"]] if f["page"] else []
        text = (f"{f['rule_id']} - {f['error']}\n{f['finding']}\nReason: {f['reason']}" if f.get("mark") != "strike"
                else "Blank")                                       # P8 blank cell: red border + red strike + "Blank"
        for pn in dict.fromkeys(pages):
            page = pdf[pn - 1]
            derot = page.derotation_matrix                          # scanned pages are often stored rotated
            target = _rect(f, page) if len(pages) == 1 else None
            # everything is drawn INTO the page (not annotations): fixed, nothing changes when clicked
            if target is not None and f.get("mark") == "strike":    # blank cell: red border + red strike-off line
                page.draw_rect(target * derot, color=(1, 0, 0), width=0.9)
                page.draw_line(pymupdf.Point(target.x0 + 2, target.y1 - 2) * derot,
                               pymupdf.Point(target.x1 - 2, target.y0 + 2) * derot, color=(1, 0, 0), width=1.5)
            elif target is not None:                                # problem area: see-through yellow, red border
                page.draw_rect(target * derot, color=(1, 0, 0), fill=(1, 1, 0), fill_opacity=0.30, width=1.2)
            width = 230 if f.get("mark") != "strike" else 34
            lines = sum(max(1, len(line) // 58 + 1) for line in text.split("\n"))
            spot = _place_text(page, target, (width, lines * 10 + 6), taken.setdefault(pn, []))
            # reason box: light see-through yellow (the page stays readable behind it), dark red border and text
            page.draw_rect(spot * derot, color=(0.6, 0, 0), fill=(1, 1, 0.8), fill_opacity=0.45, width=0.8)
            inner = pymupdf.Rect(spot.x0 + 2, spot.y0 + 1, spot.x1 - 2, spot.y1 - 1)
            for size in (6.5, 5.5, 4.5):                            # smaller font if it does not fit
                if page.insert_textbox(inner * derot, text, fontsize=size, fontname="helv", color=(0.6, 0, 0),
                                       rotate=page.rotation) >= 0:
                    break
            count += 1
    pdf.save(path, garbage=3, deflate=True)
    return count
