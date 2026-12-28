"""P12 - polybag verification rows are signed."""
import re

from rules.common import (
    POLYBAG, SIGN_FIELD, dated_columns, finding, form, in_struck_table, is_sign_box, items, merged_signed, norm,
    number, parse_date, polybag_box, row_signed)


def polybag_blanks(rec, mem, rule):
    """P12 from the blank check: every empty place (cell / sign box) of a polybag table that no strike line / NA
    covers -> one finding per table. A struck-off table gives nothing (same rules as P8 / P2)."""
    out, page_poly = [], form(rec).get("page_type") == "polybag_record"
    for p in (rec.get("p8") or {}).get("places") or []:
        if not (page_poly or POLYBAG.search(f"{p.get('table')} {p.get('label')} {p.get('row')} {p.get('column')}")):
            continue
        mem.mark(rule["id"])
        if p.get("decision") not in ("blank", "check"):
            continue                                                                # filled / struck / NA / grey
        col = str(p.get("column") or p.get("label") or "entry").strip()
        where = " / ".join(dict.fromkeys(str(x).strip() for x in (p.get("table"), p.get("row") or
                                                                    (f"row {p['row_no']}" if p.get("row_no") else ""))
                                         if str(x or "").strip())) or "polybag table"
        sign = p.get("kind") == "sign" or SIGN_FIELD.search(col)
        f = finding(rule, rec, f"'{col}' ({where}) is empty",
                    "Polybag verification not signed" if sign else "Polybag record not filled",
                    f"Polybag table entry '{col}' is empty and not struck off / NA", {"bbox": p.get("bbox"), "label": col})
        f |= {"merge_key": (str(p.get("table")), "sign" if sign else "entry"), "row_label": where}
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return out


def polybag_signs(rec, mem, rule):                                                  # P12
    """ONLY sign + date: every USED polybag row is signed and dated (in the box or the row's date column).
    Struck-off / NA rows and completely empty rows are skipped (empty cells are P8).
    When the blank check ran, empty polybag places come from it (struck table -> nothing)."""
    if rec.get("p8") and not rec["p8"].get("error"):
        return polybag_blanks(rec, mem, rule) + _polybag_dates(rec, mem, rule)
    out = []
    dated, merged = dated_columns(rec), merged_signed(rec)
    for box in items(rec, "sign_boxes"):
        if not polybag_box(box, rec) or box.get("struck_off") or not is_sign_box(box) or in_struck_table(rec, box):
            continue
        prow0 = next((r for r in items(rec, "polybag_rows") if norm(r.get("stage")) and
                      norm(r.get("stage")) in norm(f"{box.get('row')} {box.get('section')}")), None)
        if prow0 and re.search(r"(?i)destr", str(box.get("label"))):
            dq = number(prow0.get("destroyed"))
            if not dq or dq[0] == 0:
                continue                                # nothing destroyed: no destruction sign / date needed
        if not box.get("signed") and box.get("row_used") is False:
            continue                                                                # unused row
        col = (norm(box.get("label")), norm(box.get("section")))
        if not box.get("signed") and (row_signed(rec, box) or col in merged):
            continue                                    # row signed + dated elsewhere (Remark / strike-off sign)
        prow = next((r for r in items(rec, "polybag_rows") if norm(r.get("stage")) and
                     norm(r.get("stage")) in norm(f"{box.get('row')} {box.get('section')}")), None)
        if prow and not box.get("signed"):
            if prow.get("struck_off") or prow.get("remark_signed"):
                continue                                # row struck off / signed + dated in Remark
            destroyed = number(prow.get("destroyed"))
            if re.search(r"(?i)destr", str(box.get("label"))) and (not destroyed or destroyed[0] == 0):
                continue                                # nothing destroyed: no destruction sign needed
            if not any(str(prow.get(k) or "").strip() not in ("", "NA", "-") for k in ("issued", "used", "requested")):
                continue                                # stage row not used
        mem.mark(rule["id"])
        where = f"'{box.get('label') or 'Sign'}' (" + (" / ".join(
            str(x) for x in dict.fromkeys([box.get("section") or "polybag", box.get("row")]) if x)) + ")"
        if not box.get("signed"):
            out.append(finding(rule, rec, f"{where} is empty", "Polybag verification not signed",
                               "Polybag row is filled but not signed by the person who verified it", box, verify=True)
                       | {"merge_key": (box.get("label"), box.get("section")), "row_label": box.get("row")})
        elif not (parse_date(box.get("date")) or parse_date(box.get("row_date"))) and col not in dated:
            out.append(finding(rule, rec, f"{where} signed, no date", "Polybag sign without date",
                               "Polybag verification is signed but no date is written in the box or the row",
                               box, verify=True) | {"merge_key": (box.get("label"), box.get("section")), "row_label": box.get("row")})
    return out


def _polybag_dates(rec, mem, rule):
    """Signed polybag boxes without a date (the blank check only knows empty / filled)."""
    out, dated = [], dated_columns(rec)
    for box in items(rec, "sign_boxes"):
        if not polybag_box(box, rec) or box.get("struck_off") or not is_sign_box(box) or in_struck_table(rec, box):
            continue
        if box.get("signed") and box.get("date_field") and not (parse_date(box.get("date")) or
                                                                parse_date(box.get("row_date"))) \
                and (norm(box.get("label")), norm(box.get("section"))) not in dated:
            where = f"'{box.get('label') or 'Sign'}' ({box.get('section') or 'polybag'})"
            out.append(finding(rule, rec, f"{where} signed, no date", "Polybag sign without date",
                               "Polybag verification is signed but no date is written in the box or the row",
                               box, verify=True) | {"merge_key": (box.get("label"), box.get("section")),
                                                    "row_label": box.get("row")})
    return out
