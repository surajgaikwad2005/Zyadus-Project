"""P3 - date of completion."""
import re

from rules.common import PROCESS_PAGES, _xy, finding, fix_bbox, form, items, parse_date, valid_box


# ---------------------------------------------------------------- P3: completion date (page part - end part is completion_end below)
def bmr_page(rec):
    """(X, Y) of 'Page X of Y': header readings first (most agree), the footer print line if no header label."""
    lab, p1, h = form(rec).get("page_label") or {}, rec.get("p1") or {}, rec["ocr"].get("header") or {}
    reads = []
    try:
        if 0 < int(lab.get("x") or 0) <= int(lab.get("y") or 0):
            reads.append((int(lab["x"]), int(lab["y"])))
    except (TypeError, ValueError):
        pass
    reads += [tuple(r) for r in (p1.get("label_header_qwen"), p1.get("label_header_ocr")) if r]
    if h.get("page_x") and h.get("page_y") and 0 < h["page_x"] <= h["page_y"]:
        reads.append((h["page_x"], h["page_y"]))
    if reads:
        return max(reads, key=lambda r: (reads.count(r), r == reads[0]))
    ft = p1.get("label_footer")
    return tuple(ft) if ft else None


REVIEW_SIGN = re.compile(r"(?i)review|releas|approv|verif|\bQA\b")


def _p3_page(p3):
    """(X, Y) of a BMR page from the completion check: header first, footer if no header. None if not a BMR page."""
    if not isinstance(p3, dict) or p3.get("is_bmr_page") is False:
        return None
    for d in (p3.get("header_page") or {}, p3.get("footer_page") or {}):
        try:
            x, y = int(d.get("x") or 0), int(d.get("y") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < x <= y:
            return x, y
    return None


def _bmr_id(rec):
    """(is_bmr_page, bmr_no, header_xy, footer_xy) - header title block decides a BMR page (P15 reading first,
    the completion reading if P15 did not run). None values = not read."""
    for src in (rec.get("p15"), rec.get("p3")):
        if isinstance(src, dict) and "is_bmr_page" in src:
            no = re.sub(r"\s+", "", str(src.get("bmr_no") or "")).upper()
            return bool(src.get("is_bmr_page")), no, _xy(src.get("header_page")), _xy(src.get("footer_page"))
    return None, "", None, None


def completion_date(rec, mem, rule):                                                # P3 (page part)
    """Batch 'Date of Completion' on BMR 'Page 1 of Y'; review / release dates on BMR 'Page Y of Y'.
    - field empty                                          -> Completion date missing
    - completion date AFTER its own sign date               -> Completion date not correct
    - last-page verify date BEFORE the completion date      -> Completion date not correct (end check)"""
    p3 = rec.get("p3") if isinstance(rec.get("p3"), dict) else None
    xy = _p3_page(p3) if p3 else bmr_page(rec)
    kd = dict(form(rec).get("key_dates") or {})
    if p3 and xy and xy[0] == 1:                               # focused reading wins over the page read
        kd.update(completion_field=bool(p3.get("completion_field")), completion_date=p3.get("completion_date") or "",
                  completion_sign_dates=[p3["completion_sign_date"]] if p3.get("completion_sign_date") else [])
    if (xy and xy[0] == 1) or (not p3 and form(rec).get("page_type") == "product_info"):
        mem.saw_page1 = True                                   # BMR first page is in this PDF
    is_bmr, bmr_no, hxy, fxy = _bmr_id(rec)
    # LAST page of the BMR ('Page Y of Y' in the header, or in the footer): only a BMR page by its header title
    # block (annexures / forms / other documents with 'Page 3 of 3' never count). Which BMR it belongs to is
    # checked at the end against page 1 (same BMR no., same Y, after page 1).
    last = next((v for v in (hxy, fxy, xy) if v and v[0] == v[1] and v[1] > 1), None)
    if last and is_bmr is not False:
        boxes = [{"label": v.get("label"), "date": v.get("date")} for v in (p3.get("verify_dates") or [])
                 if isinstance(v, dict)] if p3 else items(rec, "sign_boxes")
        for b in boxes:
            d = parse_date(b.get("date"))
            if d and (p3 or REVIEW_SIGN.search(f"{b.get('label')} {b.get('section')}")):
                mem.last_review.append((d, rec["page_no"], b.get("label") or "review", b.get("bbox"),
                                        {"bmr": is_bmr, "bmr_no": bmr_no, "y": last[1]}))
    out = []
    page = rec["page_no"]
    start = parse_date(kd.get("commencement_date"))
    if start and not mem.commencement:
        mem.commencement = (start, page)
    is_info = (bool(p3) and bool(xy) and xy[0] == 1) or (
        (form(rec).get("page_type") == "product_info" or parse_date(kd.get("commencement_date")))
        and (not xy or xy[0] == 1))                            # completion date only from BMR 'Page 1 of Y'
    if kd.get("completion_field") and is_info and not mem.completion and not mem.completion_field:
        mem.completion_field = True
        mem.mark(rule["id"])
        box = {"bbox": kd.get("completion_bbox")}
        d = parse_date(kd.get("completion_date"))
        if not d:
            return out + [finding(rule, rec, "Date of completion is empty", "Completion date missing",
                                  "Batch completion date is not written", box, location="Date of Completion",
                                  verify=True)]
        # its own sign / verify dates: from the completion row (key_dates) + sign boxes of the completion block
        rows = [b for b in items(rec, "sign_boxes")
                if re.search(r"(?i)complet", f"{b.get('section')} {b.get('row')} {b.get('label')}")]
        signs = [(x, "sign / verify date") for x in (kd.get("completion_sign_dates") or []) if parse_date(x)]
        signs += [(b.get("date"), b.get("label") or "Done by") for b in rows if parse_date(b.get("date"))]
        if start and abs((d - start).days) > int((rule.get("params") or {}).get("max_batch_days", 180)):
            mem.dropped.append({**finding(rule, rec, f"Date of completion read as {kd.get('completion_date')}",
                                          "Check by hand", f"Far from the commencement date {start:%d/%m/%y}", box),
                                "verified": "completion date probably misread - check by hand"})
            return out
        mem.completion = {"date": d, "page": page, "bbox": kd.get("completion_bbox"),
                          "bmr_no": bmr_no, "y": (xy or hxy or fxy or (0, 0))[1]}
        if signs:
            sd, who = min(((parse_date(x), w) for x, w in signs), key=lambda t: t[0])
            if d > sd:
                bb = [fix_bbox(kd.get("completion_bbox"))] + [fix_bbox(b.get("bbox")) for b in rows]
                bb = [x for x in bb if valid_box(x)]
                both = [min(x[0] for x in bb), min(x[1] for x in bb), max(x[2] for x in bb),
                        max(x[3] for x in bb)] if bb else None
                out.append(finding(rule, rec, f"Date of completion: {d:%d/%m/%y}", "Completion date not correct",
                                   f"Completion date {d:%d/%m/%y} is after its sign / verify date {sd:%d/%m/%y} "
                                   f"({who})", {"bbox": both}, location="Date of Completion", verify=True)
                           | {"p3_before": f"{sd:%d/%m/%Y}"})
    if form(rec).get("page_type") in PROCESS_PAGES:                 # activity dates of the batch itself
        for s in items(rec, "steps"):
            d = parse_date(s.get("date"))
            if d:
                mem.activity_dates.append((d, page, s.get("name") or "step"))
        for b in items(rec, "sign_boxes"):
            d = parse_date(b.get("date"))
            if d and not re.search(r"(?i)review|releas|approv|verif|check|issued|compil",
                                   f"{b.get('label')} {b.get('section')}"):
                mem.activity_dates.append((d, page, f"{b.get('label')} ({b.get('section') or b.get('row') or ''})"))
    return out


# ================================================================ end checks (after the last page)

# ---------------------------------------------------------------- P3: completion date (end part)
def completion_end(mem, rule):                                                      # P3
    """After the last page: completion date must be on / after the last activity and the commencement date.
    Activity dates far away from the commencement date (misread year) are not used."""
    if not mem.completion:
        if not mem.completion_field and not mem.partial and mem.saw_page1:
            mem.mark(rule["id"])
            return [finding(rule, None, "No date of completion in the BMR", "Completion date missing",
                            "Batch completion date field not found on any page")]
        return []
    mem.mark(rule["id"])
    done, page = mem.completion["date"], mem.completion["page"]
    box = {"bbox": mem.completion["bbox"]}
    max_days = int((rule.get("params") or {}).get("max_batch_days", 180))
    start = mem.commencement[0] if mem.commencement else None
    acts = [a for a in mem.activity_dates if not start or abs((a[0] - start).days) <= max_days]
    if start and done < start:
        return [finding(rule, page, f"Date of completion: {done:%d/%m/%y}", "Completion date not correct",
                        f"Completion is before the commencement date {start:%d/%m/%y}", box,
                        location="Date of Completion", verify=True) | {"p3_after": f"{start:%d/%m/%Y}"}]
    # user rule: every review / release date on the LAST BMR page must be on or after the completion date
    def same_bmr(r):
        info = r[4] if len(r) > 4 else {}
        if r[1] <= page or info.get("bmr") is not True:      # after page 1, and a BMR page by its header
            return False
        y0, no0 = mem.completion.get("y") or 0, mem.completion.get("bmr_no") or ""
        if y0 and info.get("y") != y0:                       # Page 64 of 64 for a 'Page 1 of 64' BMR
            return False
        return not (no0 and info.get("bmr_no") and info["bmr_no"] != no0)
    mine = [r for r in mem.last_review if same_bmr(r)]
    early = [r for r in mine if r[0] < done and abs((r[0] - done).days) <= max_days]
    if early:
        d, pg, label = min(early, key=lambda r: r[0])[:3]
        return [finding(rule, page, f"Date of completion: {done:%d/%m/%y}", "Completion date not correct",
                        f"'{label}' on the last BMR page (page {pg}) is dated {d:%d/%m/%y}, before the completion "
                        f"date {done:%d/%m/%y}", box, location="Date of Completion", verify=True)
                | {"p3_before": f"{d:%d/%m/%Y}"}]
    return []
