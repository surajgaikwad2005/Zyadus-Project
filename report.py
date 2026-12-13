"""Write the review outputs.

  <name>_review.xlsx      Findings, Rule status, Pages, Dropped, Summary
  <name>_review.docx      the same findings as a Word report
  <name>_highlighted.pdf  the BMR with each problem highlighted and a box giving the reason next to it
"""
import io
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


NAVY, ORANGE_TXT, GREY_TXT = "1F4E79", "C05014", "5A5A5A"
STATE_COLOUR = {"REVIEW PENDING": "C05014", "NOT READY FOR QA RELEASE": "C62828", "READY FOR QA RELEASE": "2E7D32"}
SMALL_WORDS = {"for", "of", "and", "with", "in", "to", "the", "a", "an", "or"}


def _nice_product(text):
    """'FOSFOMYCIN TROMETHAMINE GRANULES FOR ORAL SOLUTION (Equivalent to 3 g ...)' ->
    'Fosfomycin Tromethamine Granules for Oral Solution' (short codes such as USP / MG stay as printed)."""
    import re
    t = re.sub(r"\s*\(.*$", "", str(text or "")).strip()
    out = []
    for i, w in enumerate(t.split()):
        lw = w.lower()
        if i and lw in SMALL_WORDS:
            out.append(lw)
        elif len(w) <= 3 and w.isalpha() and w.isupper():
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def _page_ranges(pages):
    """[25, 26, 111, 112, 113] -> '25–26, 111–113'."""
    pages = sorted(set(p for p in pages if isinstance(p, int)))
    out, start = [], None
    for i, p in enumerate(pages):
        if start is None:
            start = p
        if i + 1 == len(pages) or pages[i + 1] != p + 1:
            out.append(str(start) if start == p else f"{start}–{p}")
            start = None
    return out


def _join(items):
    items = [x for x in items if x]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _sum_table(doc, headers, rows, widths_cm, font_pt=8):
    """Summary table: dark-blue header row with white bold text, Arial, centred on the page."""
    from docx.enum.table import WD_TABLE_ALIGNMENT
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        run = c.paragraphs[0].add_run(h)
        run.bold, run.font.size, run.font.color.rgb = True, Pt(font_pt), RGBColor(0xFF, 0xFF, 0xFF)
        _shade(c, NAVY)
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].paragraphs[0].add_run("" if v is None else str(cell_value(v))).font.size = Pt(font_pt)
    for row in t.rows:
        for i, w in enumerate(widths_cm):
            row.cells[i].width = Cm(w)
        for c in row.cells:
            c.paragraphs[0].paragraph_format.space_after = Pt(0)
    return t


def _spacer(doc):
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _summary_charts(err_counts, sev_counts, status_counts):
    """Three PNGs (BytesIO): findings by error type (horizontal bars), by severity (bars), review status (donut).
    None when matplotlib is not installed."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    import textwrap
    BLUE, ORANGE, GREEN = "#1f77b4", "#ff7f0e", "#2ca02c"

    def png(fig):
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=200, bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf

    pairs = sorted(err_counts.items(), key=lambda kv: (-kv[1], kv[0]))         # biggest at the bottom
    fig, ax = plt.subplots(figsize=(6.4, max(2.2, 0.42 * len(pairs) + 1.1)))
    bars = ax.barh([textwrap.fill(k, 16) for k, _ in pairs], [v for _, v in pairs], color=BLUE)
    ax.bar_label(bars, padding=3, fontsize=8)
    ax.set_xlim(0, max([v for _, v in pairs] + [1]) * 1.15)
    ax.set_xlabel("Number of findings", fontsize=9)
    ax.tick_params(labelsize=8)
    ax.set_title("Findings by Error Type", fontsize=11, fontweight="bold")
    ax.grid(axis="x", alpha=0.3)
    chart1 = png(fig)

    levels = ("Critical", "Major", "Minor")
    fig, ax = plt.subplots(figsize=(5.6, 2.8))
    bars = ax.bar(levels, [sev_counts.get(s, 0) for s in levels], color=BLUE, width=0.6)
    ax.bar_label(bars, padding=2, fontsize=8)
    ax.set_ylim(0, max([sev_counts.get(s, 0) for s in levels] + [1]) * 1.2)
    ax.set_ylabel("Number of findings", fontsize=9)
    ax.tick_params(labelsize=8)
    ax.set_title("Findings by Severity", fontsize=11, fontweight="bold")
    ax.grid(axis="y", alpha=0.3)
    chart2 = png(fig)

    items = [(k, status_counts.get(k, 0), c) for k, c in (("Open", BLUE), ("Confirmed", ORANGE), ("Cleared", GREEN))
             if status_counts.get(k, 0)]
    fig, ax = plt.subplots(figsize=(5.2, 4.6))
    if items:
        ax.pie([v for _, v, _ in items], labels=[k for k, _, _ in items], colors=[c for _, _, c in items],
               startangle=90, autopct="%1.0f%%", pctdistance=0.78, wedgeprops={"width": 0.42},
               textprops={"fontsize": 12})
    ax.set_title(f"Review Status ({sum(v for _, v, _ in items)} Findings)", fontsize=14, fontweight="bold")
    ax.axis("equal")
    chart3 = png(fig)
    return chart1, chart2, chart3


def _charts_table(doc, chart1, chart2, chart3):
    """Bar charts side by side, the status donut centred below them (borderless 2 x 2 table, second row merged)."""
    from docx.shared import Inches
    t = doc.add_table(rows=2, cols=2)
    t.autofit = False
    for cell, buf, w in ((t.cell(0, 0), chart1, 3.25), (t.cell(0, 1), chart2, 3.15)):
        cell.width = Inches(3.45)
        p = cell.paragraphs[0]
        p.alignment = 1
        p.add_run().add_picture(buf, width=Inches(w))
    low = t.cell(1, 0).merge(t.cell(1, 1))
    p = low.paragraphs[0]
    p.alignment = 1
    p.add_run().add_picture(chart3, width=Inches(3.2))


def write_word(path, pdf_name, findings, status, dropped, meta, cleared=()):
    """One-page-style review summary (same layout as BMR_Review_Summary_With_Visualizations.docx): batch details,
    1. review outcome + QA status, 2. findings at a glance (error type, severity), 3. visual summary (charts),
    4. important findings (open / confirmed, same issue on consecutive pages in one row), 5. reviewer decisions
    (cleared [(finding, why, when)]). A finding's review status is f['review'] ('open' / 'confirmed')."""
    import severity as sev_cfg
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    sev_now = sev_cfg.load()                         # severity as set now in rules/severity.yaml

    def sev(f):
        return sev_now.get(f.get("rule_id")) or (f.get("rule") or {}).get("severity", "")

    def state(f):
        return "Confirmed" if f.get("review") == "confirmed" else "Open"

    kind = "BPR" if meta.get("doc_type") == "bpr" else "BMR"
    pages = str(meta.get("pages") or "")
    partial = "partial" in pages
    cl = [f for f, _, _ in cleared]
    every = list(findings) + cl
    n_open = sum(state(f) == "Open" for f in findings)
    conf = [f for f in findings if state(f) == "Confirmed"]
    total, decided = len(every), len(conf) + len(cl)

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.59), Cm(27.94)                     # Letter, portrait
    sec.left_margin = sec.right_margin = Cm(1.52)
    sec.top_margin = sec.bottom_margin = Cm(1.4)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(9)
    normal.paragraph_format.space_after = Pt(3)
    h1 = doc.styles["Heading 1"]
    h1.font.name, h1.font.size, h1.font.bold, h1.font.color.rgb = "Arial", Pt(11), True, RGBColor.from_string(NAVY)
    h1.paragraph_format.space_before, h1.paragraph_format.space_after = Pt(8), Pt(4)
    foot = sec.footer.paragraphs[0]
    foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = foot.add_run(f"{kind} Review Summary | Batch {meta.get('batch_no') or '-'}")
    fr.font.size, fr.font.color.rgb = Pt(8), RGBColor.from_string("646464")

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(f"{kind} REVIEW SUMMARY")
    r.bold, r.font.size, r.font.color.rgb = True, Pt(17), RGBColor.from_string(NAVY)
    if meta.get("product"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(_nice_product(meta["product"]))
        r.bold, r.font.size = True, Pt(10)

    secs = "".join(c for c in str(meta.get("time") or "") if c.isdigit())
    run_txt = str(meta.get("reviewed_at") or "")
    if secs:
        run_txt += f" (reported run time: {secs} seconds)"
    details = [["Batch number", meta.get("batch_no") or "-"]]
    if meta.get("bmr_no"):
        details.append([f"{kind} number", meta["bmr_no"]])
    details += [[f"{kind} file", pdf_name],
                ["Pages reviewed", pages.replace(" (partial run)", " (pages chosen for this review)")],
                ["Review run", run_txt.strip() or "-"]]
    _sum_table(doc, ["Product / Batch details", "Value"], details, [5.5, 13.0])
    _spacer(doc)

    # 1. review outcome
    doc.add_heading("1. Review outcome", level=1)
    _sum_table(doc, ["Total findings", "Open", "Confirmed", "Cleared", "Decided"],
               [[total, n_open, len(conf), len(cl),
                 f"{decided} of {total} ({round(100 * decided / total) if total else 100}%)"]], [3.7] * 5)
    _spacer(doc)
    label, why, _ = readiness(partial, n_open, [sev(f) for f in conf], pages.split(" (")[0])
    if label == "REVIEW PENDING":
        why = f"{n_open} finding{'s are' if n_open != 1 else ' is'} awaiting reviewer decision." + \
              (why[why.index(" Judged"):] if " Judged" in why else "")
    p = doc.add_paragraph()
    r = p.add_run(f"QA status: {label}")
    r.bold, r.font.color.rgb = True, RGBColor.from_string(STATE_COLOUR.get(label, ORANGE_TXT))
    p.add_run(f" — {why} Final batch review and release remain the responsibility of QA.")

    # 2. findings at a glance
    doc.add_heading("2. Findings at a glance", level=1)
    err_counts = Counter(f.get("error") or "Other" for f in every)
    err_rows = [[e, n] for e, n in sorted(err_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    _sum_table(doc, ["Error type", "Count"], err_rows + [["Total", total]], [13.6, 4.9])
    _spacer(doc)
    levels = ("Critical", "Major", "Minor")
    sev_counts = Counter(sev(f) for f in every)
    _sum_table(doc, ["Severity", "Total", "Open", "Confirmed", "Cleared"],
               [[s, sev_counts.get(s, 0), sum(sev(f) == s and state(f) == "Open" for f in findings),
                 sum(sev(f) == s and state(f) == "Confirmed" for f in findings), sum(sev(f) == s for f in cl)]
                for s in levels], [5.3, 3.3, 3.3, 3.3, 3.3])
    _spacer(doc)

    # 3. visual summary
    doc.add_heading("3. Visual summary", level=1)
    status_counts = {"Open": n_open, "Confirmed": len(conf), "Cleared": len(cl)}
    if total:
        p = doc.add_paragraph(f"The charts below summarize the {total} findings recorded in this report. They are "
                              "intended to help the reviewer quickly understand the types, severity and review "
                              "status of findings.")
        p.paragraph_format.space_after = Pt(4)
        counts = _join([f"{n} {e.lower()}" for e, n in err_rows])
        sevs = _join([f"{sev_counts[s]} {s.lower()}" for s in levels if sev_counts.get(s)])
        stats = _join([f"{v} {k.lower()}" for k, v in status_counts.items() if v])
        p = doc.add_paragraph()
        r = p.add_run(f"Counts shown: {counts}; severity: {sevs}; status: {stats}.")
        r.italic, r.font.size, r.font.color.rgb = True, Pt(8), RGBColor.from_string(GREY_TXT)
        p.paragraph_format.space_after = Pt(6)
        charts = _summary_charts(err_counts, sev_counts, status_counts)
        if charts:
            _charts_table(doc, *charts)
        else:
            doc.add_paragraph("(Install matplotlib to enable summary charts.)")
    else:
        doc.add_paragraph("No findings were recorded in this review.")

    # 4. important findings: open + confirmed, page order; the same issue on consecutive pages -> one row
    doc.add_heading("4. Important findings", level=1)
    cleared_keys = {(pages_text(f["page"]), f.get("rule_id")) for f in cl}
    rows, conflicts = [], []
    for f in ordered(findings):
        pg, st = f.get("page"), state(f)
        key = (pages_text(pg), f.get("rule_id"))
        if key in cleared_keys:
            st += "*"
            conflicts.append(key)
        last = rows[-1] if rows else None
        if last and isinstance(pg, int) and last["end"] is not None and pg == last["end"] + 1 and \
                (last["rule"], last["error"], last["reason"], last["status"]) == \
                (f.get("rule_id"), f.get("error"), f.get("reason"), st):
            last["end"] = pg
            continue
        rows.append({"start": pg, "end": pg if isinstance(pg, int) else None, "rule": f.get("rule_id"),
                     "error": f.get("error") or "", "reason": f.get("reason") or "", "sev": sev(f), "status": st})
    if rows:
        by_err = Counter(f.get("error") or "Other" for f in findings)
        parts = []
        for err, _ in by_err.most_common(3):
            pgs = [x for f in findings if (f.get("error") or "Other") == err
                   for x in (f["page"] if isinstance(f.get("page"), list) else [f.get("page")])]
            rng = _page_ranges(pgs)
            where = (f"page {rng[0]}" if len(rng) == 1 and "–" not in rng[0] else
                     f"pages {_join(rng)}" if len(rng) <= 3 else
                     f"{len(set(x for x in pgs if isinstance(x, int)))} pages between {min(x for x in pgs if isinstance(x, int))} "
                     f"and {max(x for x in pgs if isinstance(x, int))}") if rng else "the whole record"
            parts.append(f"{err.lower()} on {where}")
        p = doc.add_paragraph(f"The report identifies {_join(parts)}.")
        p.paragraph_format.space_after = Pt(4)
        table_rows = []
        for r_ in rows:
            pg = r_["start"] if r_["end"] in (None, r_["start"]) else f"{r_['start']}–{r_['end']}"
            table_rows.append([pages_text(pg) if not isinstance(pg, str) else pg, r_["rule"], r_["error"],
                               r_["reason"], r_["sev"], r_["status"]])
        _sum_table(doc, ["Page", "Rule", "Issue", "Short explanation", "Severity", "Status"], table_rows,
                   [1.9, 1.6, 3.6, 7.6, 2.0, 1.8], font_pt=7)
    else:
        doc.add_paragraph("No open or confirmed findings.")
    _spacer(doc)

    # 5. reviewer decisions (cleared as false alarm in the web page - kept for audit)
    doc.add_heading("5. Reviewer decisions", level=1)
    if cleared:
        _sum_table(doc, ["Page", "Rule", "Finding", "Reason recorded"],
                   [[pages_text(f["page"]), f["rule_id"], f["error"], why] for f, why, _ in cleared],
                   [1.8, 1.8, 3.6, 11.3])
    else:
        doc.add_paragraph("No findings were cleared by the reviewer.")
    _spacer(doc)
    for pg, rid in dict.fromkeys(conflicts):
        p = doc.add_paragraph()
        r = p.add_run("Important reconciliation required: ")
        r.bold, r.font.color.rgb = True, RGBColor.from_string(ORANGE_TXT)
        p.add_run(f"Page {pg} / rule {rid} is listed as Open in the findings table and also appears in the "
                  "cleared-by-reviewer table. Confirm the correct final status before issuing this report.")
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
