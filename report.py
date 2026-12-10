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


def _box(b):
    """bbox (0-1000 page units) that write_pdf would draw, else None."""
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        x0, y0, x1, y1 = b
        if 0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000 and (x1 - x0) * (y1 - y0) < 600000:
            return b
    return None


EXACT_BOX = ("ocr+lines", "ocr+ink")        # box found on the page image (table cell / ink after 'label =')


def drawn_box(f):
    """Box drawn in the PDF / web page. P7: only a box found on the page image - the reader's own pixel guess is
    often a column or row off, and no box is better than a box on the wrong cell (it still feeds the second look)."""
    if f.get("rule_id") == "P7" and f.get("box_from") not in EXACT_BOX:
        return None
    return _box(f.get("bbox"))


def write_json(path, findings, dropped, meta):
    """Findings for the web page: one row per error with an id, its box on the page and everything needed to
    rebuild the PDF / Word reports after the reviewer cleared or confirmed errors (meta version 2)."""
    import json

    def row(i, f):
        page = f.get("page")
        pages = page if isinstance(page, list) else [page] if page else []
        return {"id": f"f{i + 1}", "page": pages_text(page), "pages": pages,
                "first_page": first_page(f) if page is not None else 0,
                "rule": f.get("rule_id") or "", "rule_text": (f.get("rule") or {}).get("rule", ""),
                "severity": (f.get("rule") or {}).get("severity", ""),
                "source": (f.get("rule") or {}).get("source", ""),
                "error": f.get("error") or "", "reason": f.get("reason") or "", "finding": f.get("finding") or "",
                "bbox": drawn_box(f) if len(pages) == 1 else None, "box_from": f.get("box_from") or "",
                "mark": f.get("mark") or "", "kind": "error"}
    errors = [row(i, f) for i, f in enumerate(ordered(findings))]
    # user 2026-12-03: only errors are shown (web list + highlighted PDF); 'Check by hand' items are not listed
    path.write_text(json.dumps({"meta": {**meta, "version": 2}, "findings": errors}, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def from_json(rows):
    """findings.json rows -> finding dicts as write_pdf / write_word expect them (rebuild after review decisions)."""
    out = []
    for r in rows:
        pages = r.get("pages") or []
        out.append({"page": pages if len(pages) > 1 else (pages[0] if pages else None), "rule_id": r.get("rule", ""),
                    "rule": {"rule": r.get("rule_text", ""), "severity": r.get("severity", ""),
                             "source": r.get("source", "")},
                    "error": r.get("error", ""), "reason": r.get("reason", ""), "finding": r.get("finding", ""),
                    "bbox": r.get("bbox"), "box_from": r.get("box_from", ""), "mark": r.get("mark", ""),
                    "id": r.get("id", "")})
    return out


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


def _shade(cell, hex_fill):
    tcPr = cell._tc.get_or_add_tcPr()
    sh = OxmlElement("w:shd")
    sh.set(qn("w:val"), "clear"), sh.set(qn("w:color"), "auto"), sh.set(qn("w:fill"), hex_fill)
    tcPr.append(sh)


def readiness(partial, n_open, confirmed_sevs, scope=""):
    """WF-05 readiness for QA release -> (status, reason, colour), judged on the pages reviewed (a page range chosen
    by the user is the scope of the report). The tool never releases: QA decides."""
    blocking = sum(1 for s in confirmed_sevs if s in ("Critical", "Major"))
    label, why, colour = _readiness(n_open, blocking)
    if partial:
        why += f" Judged on the {scope} pages reviewed only."
    return label, why, colour


def _readiness(n_open, blocking):
    if n_open:
        return ("REVIEW PENDING", f"{n_open} exception(s) not yet decided by the reviewer (confirm or clear each one).",
                "E07B00")
    if blocking:
        return ("NOT READY FOR QA RELEASE", f"{blocking} confirmed Critical / Major exception(s) - correction or "
                "deviation needed.", "C62828")
    return "READY FOR QA RELEASE", "Every exception was reviewed; no confirmed Critical / Major exception is left.", "2E7D32"


def write_word(path, pdf_name, findings, status, dropped, meta, cleared=()):
    """Batch summary (WF-05: details, readiness for QA release, review status, exceptions by severity), then the
    findings (Page | Rule | Severity | Error | Reason | Status), the 'Cleared by reviewer' table
    [(finding, why, when)] and a sign-off block. A finding's review status is f['review'] ('open' / 'confirmed')."""
    import severity as sev_cfg
    sev_now = sev_cfg.load()                         # severity as set now in rules/severity.yaml

    def sev(f):
        return sev_now.get(f.get("rule_id")) or (f.get("rule") or {}).get("severity", "")

    def state(f):
        return "confirmed" if f.get("review") == "confirmed" else "open"
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.5))
    doc.styles["Normal"].font.size = Pt(9)
    doc.add_heading(f"BMR review - {pdf_name}", level=1)
    pages = str(meta.get("pages") or "")
    partial = "partial" in pages
    cl = [f for f, _, _ in cleared]
    n_open = sum(state(f) == "open" for f in findings)
    conf = [f for f in findings if state(f) == "confirmed"]
    total = len(findings) + len(cl)

    # 1. batch details
    doc.add_heading("1. Batch details", level=2)
    details = [["Product", meta.get("product") or "-"], ["Batch number", meta.get("batch_no") or "-"]]
    if meta.get("bmr_no"):
        details.append(["BMR number", meta["bmr_no"]])
    details += [["BMR file", pdf_name],
                ["Pages reviewed", pages.replace(" (partial run)", "  (pages chosen for this review)") if partial
                 else pages + ("  (whole BMR)" if pages else "")],
                ["Review run", " · ".join(x for x in (meta.get("reviewed_at") or "",
                                                       f"run time {meta['time']}" if meta.get("time") else "") if x)]]
    _table(doc, ["Item", "Value"], details, [5, 20], font_pt=9)

    # 2. readiness for QA release
    doc.add_heading("2. Readiness for QA release", level=2)
    label, why, colour = readiness(partial, n_open, [sev(f) for f in conf], pages.split(" (")[0])
    t = doc.add_table(rows=1, cols=2)
    t.style = "Table Grid"
    c0, c1 = t.rows[0].cells
    c0.width, c1.width = Cm(6), Cm(19)
    run = c0.paragraphs[0].add_run(label)
    run.bold, run.font.size, run.font.color.rgb = True, Pt(12), RGBColor(0xFF, 0xFF, 0xFF)
    _shade(c0, colour)
    c1.paragraphs[0].add_run(why).font.size = Pt(10)
    if partial:
        part = c1.add_paragraph().add_run("Pages outside this range were not reviewed. Rules that need the whole BMR "
                                          "(P3 completion date, P4 mfg date, P11 printouts, P15 missing pages) are "
                                          "limited to these pages.")
        part.font.size = Pt(8.5)
    note = c1.add_paragraph().add_run("The tool only prepares the review. Final review and batch release stay with "
                                      "QA (qualified person).")
    note.italic, note.font.size = True, Pt(8.5)

    # 3. review status
    doc.add_heading("3. Review status", level=2)
    decided = len(conf) + len(cl)
    _table(doc, ["Exceptions found", "Open (to decide)", "Confirmed (real error)", "Cleared (false alarm)", "Decided"],
           [[total, n_open, len(conf), len(cl), f"{decided} of {total} ({round(100 * decided / total) if total else 100} %)"]],
           [4.5, 4.5, 5, 5, 6], font_pt=10)

    # 4. exceptions by severity
    doc.add_heading("4. Exceptions by severity", level=2)
    levels = ("Critical", "Major", "Minor")
    _table(doc, ["Severity", "Total", "Open", "Confirmed", "Cleared"],
           [[s, sum(sev(f) == s for f in findings) + sum(sev(f) == s for f in cl),
             sum(sev(f) == s and state(f) == "open" for f in findings),
             sum(sev(f) == s and state(f) == "confirmed" for f in findings), sum(sev(f) == s for f in cl)]
            for s in levels], [5, 4, 4, 4, 4], font_pt=9.5)
    for row, s in zip(doc.tables[-1].rows[1:], levels):
        _shade(row.cells[0], SEVERITY_FILL[s])

    # findings, cleared, sign-off
    doc.add_heading("Findings", level=2)
    if findings:
        rows = [[pg, f"{rid} - {(f.get('rule') or {}).get('rule') or ''}".rstrip(" -"), sev(f), err, why,
                 "Confirmed" if state(f) == "confirmed" else "Open"]
                for f, (pg, rid, err, why) in zip(ordered(findings), report_rows(findings))]
        _table(doc, ["Page No.", "Rule", "Severity", "Error", "Reason", "Status"], rows, [1.6, 6, 1.8, 4, 9.5, 2],
               font_pt=9)
    else:
        doc.add_paragraph("No errors found.")
    if cleared:                                     # reviewer said 'false alarm' in the web page: kept for audit
        doc.add_heading("Cleared by reviewer", level=2)
        _table(doc, ["Page No.", "Rule", "Error", "Reason for clearing", "When"],
               [[pages_text(f["page"]), f["rule_id"], f["error"], why, at] for f, why, at in cleared],
               [1.8, 1.5, 6, 12, 3.5], font_pt=9)
    doc.add_heading("Sign-off", level=2)
    _table(doc, ["Role", "Name", "Signature", "Date", "Decision"],
           [["Production reviewer", "", "", "", ""], ["QA reviewer", "", "", "", "Release / Reject / Hold"]],
           [5, 6, 5, 4, 5], font_pt=9.5)
    doc.save(path)


# ================================================================ highlighted PDF
def _rect(f, page):
    """Problem area in page coordinates as displayed, or None."""
    b = drawn_box(f)
    if b:
        x0, y0, x1, y1 = b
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


CHECK_COLORS = {"border": (0.95, 0.5, 0), "fill": (1, 0.85, 0.6), "text": (0.6, 0.3, 0)}   # 'Check by hand': orange


def write_pdf(path, pdf_path, findings, checks=()):
    """Errors in red / yellow; 'Check by hand' items (same list as the web page) in orange."""
    pdf = pymupdf.open(pdf_path)
    taken = {}
    count = 0
    checks = [f for f in checks if f.get("error") == "Check by hand" and f.get("rule") and f.get("page")]
    for f in ordered(findings) + ordered(checks):
        chk = f.get("error") == "Check by hand"
        red, line_c, text_c = ((CHECK_COLORS["border"], CHECK_COLORS["border"], CHECK_COLORS["text"]) if chk
                               else ((1, 0, 0), (0.6, 0, 0), (0.6, 0, 0)))
        pages = f["page"] if isinstance(f["page"], list) else [f["page"]] if f["page"] else []
        text = (f"{f.get('rule_id')} - {f.get('error')}\n{f.get('finding', '')}\nReason: {f.get('reason', '')}"
                if f.get("mark") != "strike"
                else "Blank")                                       # P8 blank cell: red border + red strike + "Blank"
        for pn in dict.fromkeys(pages):
            page = pdf[pn - 1]
            derot = page.derotation_matrix                          # scanned pages are often stored rotated
            target = _rect(f, page) if len(pages) == 1 else None
            # everything is drawn INTO the page (not annotations): fixed, nothing changes when clicked
            if target is not None and f.get("mark") == "strike":    # blank cell: red border + red strike-off line
                page.draw_rect(target * derot, color=red, width=0.9)
                page.draw_line(pymupdf.Point(target.x0 + 2, target.y1 - 2) * derot,
                               pymupdf.Point(target.x1 - 2, target.y0 + 2) * derot, color=red, width=1.5)
            elif target is not None:                                # problem area: see-through yellow, red border
                page.draw_rect(target * derot, color=red, fill=CHECK_COLORS["fill"] if chk else (1, 1, 0),
                               fill_opacity=0.30, width=1.2)
            width = 230 if f.get("mark") != "strike" else 34
            lines = sum(max(1, len(line) // 58 + 1) for line in text.split("\n"))
            spot = _place_text(page, target, (width, lines * 10 + 6), taken.setdefault(pn, []))
            # reason box: light see-through yellow (the page stays readable behind it), dark red border and text
            page.draw_rect(spot * derot, color=line_c, fill=(1, 1, 0.8), fill_opacity=0.45, width=0.8)
            inner = pymupdf.Rect(spot.x0 + 2, spot.y0 + 1, spot.x1 - 2, spot.y1 - 1)
            for size in (6.5, 5.5, 4.5):                            # smaller font if it does not fit
                if page.insert_textbox(inner * derot, text, fontsize=size, fontname="helv", color=text_c,
                                       rotate=page.rotation) >= 0:
                    break
            count += 1
    # use_objstms: the small objects (page entries) are packed together - the web viewer then opens a big PDF with
    # a few reads instead of one per page (MB03937: 0.9 s instead of 5+ s)
    pdf.save(path, garbage=3, deflate=True, use_objstms=1)
    return count
