"""P2 - every activity is signed with date."""
import re

from rules.common import (
    POLYBAG, SIGN_FIELD, dated_columns, finding, in_struck_table, is_certification, is_sign_box, items,
    merged_signed, norm, parse_date, polybag_box)


def unsigned_sections(rec):
    """Sections where not ONE sign box is signed (2+ boxes): the block was not used / is struck off as a whole
    (e.g. a table crossed with one NA line + sign) - a blank, if any, is P8, not a missing signature per row."""
    groups = {}
    for b in items(rec, "sign_boxes"):
        if is_sign_box(b):
            groups.setdefault(norm(b.get("section")), []).append(bool(b.get("signed")) or bool(b.get("struck_off")))
    return {k for k, v in groups.items() if k and len(v) >= 2 and not any(v)}


def sign_blanks(rec, mem, rule, s4=None, polybag=False):
    """P2 'Missing signature' from the blank check: empty sign boxes that no strike line / NA covers (same rules as
    P8, so P2 and P8 never disagree)."""
    out = []
    for p in (rec.get("p8") or {}).get("places") or []:
        own = str(p.get("column") or "") if p.get("kind") == "cell" else str(p.get("label") or p.get("column") or "")
        if not SIGN_FIELD.search(own) or "complet" in own.lower():
            continue                                    # P2 only for a label that asks for a sign ('... By', 'Sign/Date');
                                                        # a status field ('found to be Satisfactory') is not a sign box
        if on_strike_path(rec, p):
            continue                                    # on / at the end of a long strike line: NA strike-off
        where = " / ".join(dict.fromkeys(str(p.get(k) or "").strip() for k in ("table", "row")
                                         if str(p.get(k) or "").strip())) or "this section"
        label = own.strip() or "Sign box"
        if s4 and is_certification({"section": p.get("table"), "label": label}, s4):
            continue                                                                # reported under S4
        if polybag and POLYBAG.search(f"{where} {label}"):
            continue                                                                # reported under P12
        mem.mark(rule["id"])
        if p.get("decision") not in ("blank", "check"):
            continue                                                                # filled / struck / NA
        f = finding(rule, rec, f"'{label}' ({where}) is empty", "Missing signature",
                    f"'{label}' has no signature / date and is not struck off or NA",
                    {"bbox": p.get("bbox"), "label": label}) | {"merge_key": (label,), "row_label": where}
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return out


def diagonal_span(strikes, min_pieces=2):
    """2+ diagonal strike pieces on one page -> (top, bottom) from the first piece's top to the last piece's bottom,
    else None. One long faint line over a whole form is often read as pieces with gaps; what lies in a gap is struck
    too (user 2026-11-30: never a blank / missing sign there)."""
    ys = []
    for s in strikes or []:
        if str(s.get("type") or "").lower() not in ("diagonal", "z", "cross"):
            continue
        try:
            ys.append(sorted((float(s.get("y_from")), float(s.get("y_to")))))
        except (TypeError, ValueError):
            continue
    if len(ys) < min_pieces:
        return None
    return min(y[0] for y in ys), max(y[1] for y in ys)


def on_strike_path(rec, box, pad=40):
    """The box lies on the path of a strike line found by the blank check (rec['p8']['strikes'], y_from..y_to),
    including the sign / date written at the END of the line (pad below / above) -> part of an NA strike-off."""
    b = box.get("bbox")
    if not (isinstance(b, list) and len(b) == 4):
        return False
    yc = (b[1] + b[3]) / 2
    span = diagonal_span((rec.get("p8") or {}).get("strikes"))
    if span and span[0] <= yc <= span[1] + pad:         # in a gap between pieces of one long strike line
        return True
    for s in (rec.get("p8") or {}).get("strikes") or []:
        try:
            y0, y1 = sorted((float(s.get("y_from") or 0), float(s.get("y_to") or 0)))
        except (TypeError, ValueError):
            continue
        if y1 - y0 >= 50 and y0 - pad <= yc <= y1 + pad:    # a long line over rows (not a short dash in one cell)
            return True
    return False


NA_MARK = re.compile(r"(?i)^\W*[nh1il]\s*[/.]?\s*a\W*$")     # 'NA' as the reader often sees it: NA, N/A, 1A, HA


def date_written(text):
    """P2 asks only 'is a date written?': '09/10/1124' (a messy '09/01/24') counts, even if it is no valid date."""
    return bool(parse_date(text) or re.search(r"\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}", str(text or "")))


def signatures(rec, mem, rule, s4=None, polybag=False):                             # P2
    from_blank = bool(rec.get("p8")) and not rec["p8"].get("error")     # blank check answered: sign boxes from it
    out = sign_blanks(rec, mem, rule, s4, polybag) if from_blank else []
    merged, unused, dated = merged_signed(rec), unsigned_sections(rec), dated_columns(rec)
    for box in items(rec, "sign_boxes"):
        if not is_sign_box(box):
            continue                                                                # 'OK' status column, not a sign
        if s4 and is_certification(box, s4):
            continue                                                                # reported under S4
        if polybag and polybag_box(box, rec):
            continue                                                                # reported under P12
        mem.mark(rule["id"])
        if box.get("struck_off") or in_struck_table(rec, box):
            continue                                                                # NA / struck off: not applicable
        if NA_MARK.match(str(box.get("name") or "")) and not parse_date(box.get("date")):
            continue                                                                # 'NA' written (read as '1A' / 'HA'), not a sign
        label = box.get("label") or "Sign box"
        where = " / ".join(str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x) or "this section"
        if not box.get("signed"):
            if from_blank:
                continue                                                            # decided by the blank check above
            if box.get("row_used") is False:
                continue                                                            # whole row empty: P8 (blank / strike-off)
            if (norm(box.get("label")), norm(box.get("section"))) in merged:
                continue                                                            # one signature across the merged column
            if norm(box.get("section")) in unused:
                continue                                                            # whole block unsigned / struck: P8
            if re.match(r"(?i)\s*(grand\s*|sub\s*)?total\b", str(box.get("row") or "")) and any(
                    b is not box and b.get("signed") and norm(b.get("label")) == norm(box.get("label"))
                    and norm(b.get("section")) == norm(box.get("section")) for b in items(rec, "sign_boxes")):
                continue                                                            # Total row: the column is signed for its rows
            out.append(finding(rule, rec, f"'{label}' ({where}) is empty", "Missing signature",
                               f"Step / row was performed but '{label}' has no signature / initials", box, verify=True)
                       | {"merge_key": (label,), "row_label": " / ".join(
                           str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x)})
        elif (box.get("date_field") and not date_written(box.get("date")) and not date_written(box.get("row_date"))
              and (norm(box.get("label")), norm(box.get("section"))) not in dated
              and not on_strike_path(rec, box)):                # strike-off sign at the end of an NA line: no date needed
            # date needed: the form asks for it, or no date is recorded anywhere for that step / row
            reason = "the form asks for a date here"
            out.append(finding(rule, rec, f"'{label}' ({where}) signed, no date", "Date missing",
                               f"'{label}' is signed but the date is not written ({reason})", box, verify=True)
                       | {"merge_key": (label,), "row_label": " / ".join(
                           str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x)})
    return out
