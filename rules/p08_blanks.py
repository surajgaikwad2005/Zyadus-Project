"""P8 - no blank field; empty fields are struck off."""
import re

from rules.common import (
    POLYBAG, SIGN_FIELD, _inside, finding, fix_bbox, form, in_struck_table, is_polybag, items, norm, valid_box)


REF_NOTE = re.compile(r"(?i)print\s*-?\s*(out)?\s*attach|attached\s*print|refer\s*(the\s*)?print|see\s*attach|"
                      r"refer\s*(to\s*)?(page|annex|attach)|print\s*-?\s*out\s*attached\W{0,25}(yes|y)\b")


def _covered_by_note(rec, b):
    """A table that holds a reference note written by hand ('Print Attached', 'Refer Print Out', 'See attached',
    'Refer page 12') or 'Printout Attached: Yes' is filled by that printout / page - its empty manual cells are not
    blanks. Looked up in the page copy, inside the blank's own table only (from its title to the next table)."""
    text = str(form(rec).get("page_text") or "")
    name = f"{b.get('table') or ''} {b.get('section') or ''}"
    num = re.search(r"\d+(?:\.\d+)+", name)
    start = text.find(num.group(0)) if num else text.lower().find(norm(name)[:25]) if norm(name) else -1
    if start < 0:
        return False
    end = text.find("\n---", start + 10)
    seg = text[start:end if end > 0 else len(text)]
    seg = re.sub(r"(?i)manual entry shall not be done[^\n]*", "", seg)    # the printed instruction itself is no note
    return bool(REF_NOTE.search(seg))


def no_blanks(rec, mem, rule, p2=None, polybag=False):                              # P8
    mem.mark(rule["id"])
    out = []
    if (rule.get("params") or {}).get("source") == "opencv":         # blank cells found by OpenCV (no LLM)
        for c in rec["ocr"].get("blank_cells") or []:
            label = " / ".join(x for x in (c.get("col_label"), c.get("row_label")) if x) or "table cell"
            if SIGN_FIELD.search(label) or "complet" in label.lower() or (polybag and POLYBAG.search(label)):
                continue                                        # signature / completion / polybag: P2, P3, P12
            out.append({**finding(rule, rec, f"Blank cell: {label}", "Blank",
                                  "Blank - not filled and not struck off (NA / sign / date)",
                                  {"bbox": c["bbox"], "label": label}, verify=True), "mark": "strike"})
        return out
    if (rule.get("params") or {}).get("source") == "blank_check":     # block-by-block check (blank_check.py)
        return blank_check_findings(rec, mem, rule, polybag)
    if form(rec).get("page_struck"):
        return out                                                      # whole form struck off (NA): page is OK
    struck_tables = {norm(t.get("title")) for t in items(rec, "tables") if t.get("struck_off")}
    open_tables = [t for t in items(rec, "tables") if not t.get("struck_off")]
    if items(rec, "tables") and not open_tables:
        return out                                                      # every table of the page is struck off
    for b in items(rec, "blanks"):                                  # Qwen: whole empty areas with no strike-off
        if norm(b.get("table")) and norm(b.get("table")) in struck_tables:
            continue                                                    # its table is struck off as a whole
        if in_struck_table(rec, b, ("field", "column")):
            continue                                                    # strike map: struck table / column / row
        bb0 = fix_bbox(b.get("bbox"))
        if valid_box(bb0) and any(valid_box(fix_bbox(t.get("bbox"))) and _inside(bb0, fix_bbox(t.get("bbox")))
                                  and bb0[3] <= fix_bbox(t.get("bbox"))[1] +
                                  0.18 * (fix_bbox(t.get("bbox"))[3] - fix_bbox(t.get("bbox"))[1])
                                  for t in items(rec, "tables")):
            continue                                                    # header row of a table: printed, never blank
        if re.search(r"(?i)header|heading|title|printed", str(b.get("field"))):
            continue
        if _covered_by_note(rec, b):
            continue                                                    # 'Print Attached' / 'Refer page ..' in the table
        if any(fix_bbox(t.get("bbox")) and valid_box(fix_bbox(t.get("bbox"))) and valid_box(fix_bbox(b.get("bbox")))
               and _inside(fix_bbox(b.get("bbox")), fix_bbox(t.get("bbox"))) for t in items(rec, "tables")
               if t.get("struck_off")):
            continue                                                    # lies inside a struck table
        if b.get("struck_line"):
            continue                                                    # a long pen line crosses it (OpenCV)
        bb = fix_bbox(b.get("bbox"))
        if valid_box(bb) and any(valid_box(fix_bbox(x.get("bbox"))) and _inside(fix_bbox(x.get("bbox")), bb, 0)
                                 for x in items(rec, "readings") + items(rec, "calculations") + [
                                     y for y in items(rec, "sign_boxes") if y.get("signed") or y.get("date")]):
            continue                                                    # values / signatures inside it: not blank
        field = str(b.get("field") or "").strip() or "field"
        if "complet" in field.lower() or SIGN_FIELD.search(field):
            continue                                                    # completion date: P3, sign / date boxes: P2
        if polybag and is_polybag(b, "field"):
            continue                                                    # reported under P12
        f = finding(rule, rec, f"Blank: {field}", "Blank",
                    f"Blank - '{field}' not filled and not struck off (NA / sign / date)", b, verify=True)
        f.update(mark="strike", section=b.get("table") or b.get("section") or "",
                 section_bbox=fix_bbox(b.get("section_bbox")))
        out.append(f)
    return merge_blanks(out)


def blank_check_findings(rec, mem, rule, polybag=False):
    """P8 from blank_check.py: places already decided there (filled / struck / blank / check). Sign / date boxes,
    completion dates and polybag rows are left to P2, P3 and P12."""
    out = []
    for p in (rec.get("p8") or {}).get("places") or []:
        if p.get("decision") not in ("blank", "check"):
            continue
        parts = []
        for k in ("label", "row", "column"):
            v = str(p.get(k) or "").strip()
            if k == "row" and re.fullmatch(r"\d{1,3}", v):
                v = f"Row {v}"                                      # row known only by its Sr. No.
            if v and norm(v) not in {norm(x) for x in parts}:
                parts.append(v)
        if p.get("kind") == "cell" and not str(p.get("row") or "").strip() and p.get("row_no"):
            parts.insert(1 if str(p.get("label") or "").strip() else 0, f"row {p['row_no']}")
        name = " / ".join(parts) or "field"
        # sign / date box (P2), completion date (P3), polybag (P12): judged by the CELL's own column (a table cell)
        # or the field label - a 'Limit' cell in the 'Done By' row is still a P8 blank
        own = str(p.get("column") or "") if p.get("kind") == "cell" else name
        if p.get("kind") == "sign" or SIGN_FIELD.search(own) or "complet" in own.lower() or \
                (polybag and POLYBAG.search(name)):
            continue
        reason = f"Blank - '{name}' not filled and not struck off (NA / sign / date)"
        if str(p.get("outside_text") or "").strip():
            reason += f"; '{p['outside_text']}' is written outside the box (does not count)"
        f = finding(rule, rec, f"Blank: {name}", "Blank", reason,
                    {"bbox": p.get("bbox"), "label": name, "box_from": p.get("box_from")})
        f.update(mark="strike", section=p.get("table") or "", section_bbox=None)
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return merge_blanks(out)


def merge_blanks(found):
    """Same page + same section -> one finding listing the empty parts (one area, not one per cell)."""
    out, by = [], {}
    for f in found:
        k = (f["page"], f.get("section") or f["finding"])
        b = f.get("bbox")
        # join only cells that touch the group's area: a filled row in between starts a new area (box never covers values)
        g = next((g for g in by.get(k, []) if not (valid_box(g.get("bbox")) and valid_box(b))
                  or (b[1] <= g["bbox"][3] + 12 and b[3] >= g["bbox"][1] - 12
                      and b[0] <= g["bbox"][2] + 12 and b[2] >= g["bbox"][0] - 12)), None)
        if g is None:
            by.setdefault(k, []).append(f)
            out.append(f)
            continue
        g["finding"] += "; " + f["finding"].removeprefix("Blank: ")
        g["reason"] = f"Blank - {g['finding'].removeprefix('Blank: ')} not filled and not struck off (NA / sign / date)"
        g["evidence"] = g["reason"]
        if valid_box(g.get("bbox")) and valid_box(f.get("bbox")):
            g["bbox"] = [min(g["bbox"][0], f["bbox"][0]), min(g["bbox"][1], f["bbox"][1]),
                         max(g["bbox"][2], f["bbox"][2]), max(g["bbox"][3], f["bbox"][3])]
    return out
