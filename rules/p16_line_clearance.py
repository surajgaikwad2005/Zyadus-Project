"""P16 - line clearance checklists."""
import re

from rules.common import finding, fix_bbox, form, in_struck_table, is_bmr_page, items, norm, sign_bbox


# ---------------------------------------------------------------- P16: line clearance review
LC_STATUS_LABEL  = re.compile(r"(?i)status\s*by\s*(warehouse|dispensing|quality)")
LC_SUMMARY_LABEL = re.compile(r"(?i)(checked|verified)\s*by.*(warehouse|quality|dispensing)")


def _lc_outcome(text):
    """Parse the LC outcome from the summary page text.
    Returns 'satisfactory', 'not_satisfactory', or 'blank'."""
    s = str(text or "").lower()
    # Page reader annotates the circled option: '[Satisfactory circled]' or '[Not Satisfactory circled]'
    m = re.search(r"\[([^\]]*satisfact[^\]]*)\]", s)
    if m:
        return "not_satisfactory" if "not" in m.group(1) else "satisfactory"
    # Fallback: value cells of the 'found to be' markdown table row
    # Skip the form-description cell which always prints "(Satisfactory / Not Satisfactory)"
    for line in s.splitlines():
        if "found to be" not in line or "|" not in line:
            continue
        cells = [c.strip() for c in line.split("|")]
        # Keep only cells that are NOT the form-description cell
        value_cells = [c for c in cells if c and not re.search(r"\(|found\s+to\s+be", c)]
        for cell in value_cells:
            if re.search(r"satisfact", cell):
                return "not_satisfactory" if re.search(r"not\s*satisfact", cell) else "satisfactory"
            if re.search(r"struck|strike", cell):
                return "struck"
    return "blank"


LC_ANNEXURE = re.compile(r"(?i)annexure\s*no\.?\s*\|\s*((?=[a-z/-]*\d)[0-9a-z][0-9a-z/-]*)")
# a status cell holding 'Ok' / 'NA' (handwritten 'Ok' is often read 'OlC' / 'olc' / '6lC')
LC_STATUS_VALUE = re.compile(r"(?i)^(ok|okay|0k|o[il1][ckl]|6[il1]c|na|n/a|np|yes)$")


def _lc_status_count(rec, text):
    """Ok / NA status cells of the checklist rows on this page (a struck-off checklist has none - only stray marks
    and the signature at the end of the strike line), plus status sign-boxes signed and not struck."""
    tables = items(rec, "tables")
    if form(rec).get("page_struck") or any(t.get("struck_off") or any(
            re.search(r"(?i)status", str(c)) for c in t.get("struck_columns") or []) for t in tables):
        return 0                    # status columns struck off: the 'NA' / sign on the strike line is not a status
    struck_rows = {norm(r) for t in tables for r in t.get("struck_rows") or [] if norm(r)}
    n = 0
    for line in str(text or "").splitlines():
        m = re.match(r"\s*\|\s*(\d+(?:\.\d+)*)\s*\|", line)
        if not m or norm(m.group(1)) in struck_rows:
            continue
        for cell in [c.strip() for c in line.split("|")][3:]:
            if LC_STATUS_VALUE.match(re.sub(r"[^a-z0-9/]", "", cell.lower())):
                n += 1
    n += sum(1 for b in items(rec, "sign_boxes") if LC_STATUS_LABEL.search(str(b.get("label") or ""))
             and b.get("signed") and not b.get("struck_off") and not in_struck_table(rec, b))
    return n


def line_clearance_page(rec, mem, rule):                                            # P16
    """P16: Line clearance checklists (annexure pages only — not BMR main pages):
    1. Summary page (it has the 'found to be (Satisfactory / Not Satisfactory)' row): a written 'Not Satisfactory' is always
       an error. Blank or struck off is one only when the checklist of this annexure was performed (Ok / NA in its status
       column since the last summary); a checklist struck off as not used has no outcome.
    2. Checklist pages — when one status column carries a person's signature, the other column
       must also be filled (signed or struck off / NA). Pure Ok/O/C values are covered by P8.
    P2 already checks the summary 'Checked By' / 'Verified By' sign boxes."""
    if form(rec).get("page_type") != "line_clearance":
        return []
    if is_bmr_page(rec):
        return []
    out = []
    page_text = form(rec).get("page_text") or ""
    m = LC_ANNEXURE.search(page_text)
    annex = m.group(1).upper() if m else ""
    mem.lc_status[annex] = mem.lc_status.get(annex, 0) + _lc_status_count(rec, page_text)
    # Is this the summary / conclusion page?
    is_summary = any(LC_SUMMARY_LABEL.search(str(b.get("label") or ""))
                     for b in items(rec, "sign_boxes"))
    row = rec.get("clearance")                           # the outcome row, read in step3_store/to_others.clearance
    if (is_summary or row) and not form(rec).get("page_struck"):
        mem.mark(rule["id"])
        used = mem.lc_status.pop(annex, 0) >= 3        # the next use of this annexure starts a new count
        outcome = row["value"] if row else _lc_outcome(page_text)
        if not used and outcome != "not_satisfactory":
            return out                                  # checklist struck off / not used: no outcome to check
        # Prefer the "found to be" blank field bbox extended to full section row width
        _ftb = next((bl for bl in items(rec, "blanks")
                     if re.search(r"found\s+to\s+be", str(bl.get("field") or ""), re.I)), None)
        if _ftb:
            _fb = fix_bbox(_ftb.get("bbox"))
            _sb = fix_bbox(_ftb.get("section_bbox"))
            bbox = ([_sb[0], _fb[1], _sb[2], _fb[3]] if (_fb and _sb)
                    else _fb or sign_bbox(None))
        else:
            bbox = sign_bbox(next((b for b in items(rec, "sign_boxes")
                                   if LC_SUMMARY_LABEL.search(str(b.get("label") or ""))), None))
        bbox = row["box"] if row else bbox
        if outcome == "not_satisfactory":
            out.append(finding(rule, rec, "Line clearance outcome: Not Satisfactory",
                               "Line clearance failed",
                               "Line clearance found to be 'Not Satisfactory'; "
                               "a deviation must be logged before this batch proceeds",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        elif outcome == "struck":
            out.append(finding(rule, rec, "Line clearance outcome struck off",
                               "Line clearance outcome struck off",
                               "The checklist was performed (Ok / NA recorded) but the 'found to be "
                               "(Satisfactory / Not Satisfactory)' field is struck off",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        elif outcome == "blank":
            out.append(finding(rule, rec, "Line clearance outcome not recorded",
                               "Line clearance outcome missing",
                               "The checklist was performed (Ok / NA recorded) but the 'found to be "
                               "(Satisfactory / Not Satisfactory)' field is not filled",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        return out
    # Checklist page: group sign-boxes by row, flag when one column is signed but another is not
    by_row = {}
    for b in items(rec, "sign_boxes"):
        if not LC_STATUS_LABEL.search(str(b.get("label") or "")):
            continue
        row_key = str(b.get("row") or "").strip()
        if row_key:
            by_row.setdefault(row_key, []).append(b)
    for row_key, boxes in by_row.items():
        if not any(b.get("signed") for b in boxes):
            continue   # No actual signature in this row's boxes: rely on P8 for blank cells
        for b in boxes:
            if not b.get("signed") and not b.get("struck_off"):
                col_label = str(b.get("label") or "status column")
                mem.mark(rule["id"])
                out.append(finding(rule, rec,
                                   f"Row '{row_key}': '{col_label}' not checked",
                                   "Line clearance column not checked",
                                   f"One status column is signed but '{col_label}' "
                                   f"for checkpoint '{row_key}' is neither signed nor struck off (NA)",
                                   {"bbox": sign_bbox(b), "label": col_label, "row": row_key}, verify=True))
    return out
