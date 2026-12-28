"""P4 - mfg date matches the mixing date."""
import re

from rules.common import PROCESS_PAGES, finding, form, items, parse_date, parse_month, stage_of


# ---------------------------------------------------------------- P4: manufacturing date vs mixing date
def mfg_mixing_collect(rec, mem, rule):                                             # P4 (page part: memory)
    """Page by page: the batch mfg date (first page with the field) and the first step that mixes materials
    (Qwen marks mixes_materials; the start date of that step counts). Granulation-stage mixing is preferred."""
    f = form(rec)
    kd = f.get("key_dates") or {}
    raw = str(kd.get("mfg_date") or "").strip()
    # Mfg. date is taken ONLY from the BMR first page (Product Information Sheet, "Page 1 of Y"), never from
    # intimation slips / labels / annexures. A product info page labelled page 1 beats one without a label.
    if raw and f.get("page_type") == "product_info":
        p1, h = rec.get("p1") or {}, rec["ocr"].get("header") or {}
        labels = [l for l in (p1.get("label_footer"), p1.get("label_header_qwen"), p1.get("label_header_ocr")) if l]
        labels += [[h["page_x"], h["page_y"]]] if h.get("page_x") and h.get("page_y") else []
        rank = 0 if any(l[0] == 1 for l in labels) else (1 if not labels else 2)   # 2 = labelled, but not page 1
        full, month = parse_date(raw), parse_month(raw)
        if month and rank < 2 and (not mem.mfg or rank < mem.mfg["rank"]):
            mem.mfg = {"value": month, "full": full, "page": rec["page_no"], "bbox": kd.get("mfg_bbox"), "raw": raw,
                       "rank": rank}
    if f.get("page_type") in PROCESS_PAGES:
        stage = stage_of(rec, mem)
        signs = [parse_date(b.get("date")) for b in items(rec, "sign_boxes")
                 if re.search(r"(?i)done|perform|record", str(b.get("label"))) and parse_date(b.get("date"))]
        for s in items(rec, "steps"):
            d = parse_date(s.get("date")) or (min(signs) if s.get("mixes_materials") and signs else None)
            name = str(s.get("name") or "")
            if re.search(r"(?i)sift|dispens|weigh|clean|clearance|sampl|dry(ing)?\b|mill|compress|fill|pack", name) and                     not re.search(r"(?i)blend|mix|granul|lubric|binder|knead", name):
                continue                                    # sifting / co-sifting etc. never count as mixing
            if not (d and s.get("mixes_materials")):
                continue
            step = {"date": d, "page": rec["page_no"], "step": s.get("name") or "mixing step", "bbox": s.get("bbox"),
                    "start": s.get("start") or ""}
            if not mem.mixing:
                mem.mixing = step
            if not mem.mixing_gran and stage == "Granulation":
                mem.mixing_gran = step
    return []


def mfg_vs_mixing(mem, rule):                                                       # P4
    """After the last page: mfg date (month/year, or full date if written) = start date of the first mixing step."""
    mix = mem.mixing_gran or mem.mixing
    if not mem.mfg or not mix:
        return []
    mem.mark(rule["id"])
    mfg, d = mem.mfg, mix["date"]
    same = mfg["full"] == d if mfg["full"] else mfg["value"] == (d.year, d.month)
    if same:
        return []
    should = f"{d:%d/%m/%Y}" if mfg["full"] else f"{d:%m/%Y}"
    return [finding(rule, mfg["page"], f"Mfg date: {mfg['raw']}", "Mfg date not as per mixing date",
                    f"First mixing step '{mix['step']}' (page {mix['page']}) is on {d:%d/%m/%Y}; "
                    f"mfg date should be {should}", {"bbox": mfg["bbox"]}, location="Mfg. Date", verify=True)
            | {"p4": {"mix_page": mix["page"], "mix_bbox": mix["bbox"], "mix_step": mix["step"], "full": bool(mfg["full"])}}]
