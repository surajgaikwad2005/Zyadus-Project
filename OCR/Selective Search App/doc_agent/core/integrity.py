"""
core/integrity.py - OVERWRITE / STRIKE-THROUGH CHECK of extracted handwritten values (OC-05).

Azure's OCR reads what is written but cannot say that a value was CHANGED: written over an old one,
struck through, or scribbled out. A changed value can be read with high OCR confidence and still not
be the value that counts. So each handwritten value the agent found is looked at once more:

  1. CROP     the value's box on the page, with some margin (initials / a date / a reason code
              written beside a correction belong to it), at a good resolution
  2. LOOK     a vision LLM gets several crops per call (V1, V2 ...) with the value read by the OCR
              and says per crop: changed or not, how (overwritten | single_line_strike | scribbled),
              old -> new value, initials / date / reason written with it
  3. FLAG     a changed value goes to review, with a note (old -> new, struck / overwritten /
              scribbled); the reviewer confirms the value and that a correction is initialled and dated

Checked on real corrections of the Fosfomycin BMR (p.14 struck 0.54 -> 1.08; p.25 "60 50" overwritten,
read by the OCR as "6050" with 95% confidence): both found, clean values left alone. Whether initials /
a date go with a correction is NOT judged reliably from a small crop, so it is left to the reviewer.

The answer per crop is cached in the document's cache folder (same value + place + prompt = no new call).
"""
import base64
import hashlib
import json
from pathlib import Path

PROMPT = """You are a GDP (Good Documentation Practice) auditor looking at small crops of a scanned pharmaceutical
batch record. Each crop (V1, V2 ...) shows ONE handwritten VALUE in the middle, with a little of its
surroundings. The value the OCR read there is given. Say for EACH crop whether that value was CHANGED after it
was first written.

A value counts as CHANGED only when you can SEE TWO DIFFERENT VALUES (or a hidden old value) in the same place:
- "overwritten": a new value written ON TOP of an old, different one (an old digit's shape shows through:
  extra bar, loop, tail; one digit darker / thicker; two values in one place)
- "single_line_strike": the old value has ONE line through it and is still readable, the new value is
  written beside / above / below it - the proper GDP way (usually with initials or a short sign + date,
  sometimes a reason code like WE, CE, OE or "*")
- "scribbled": the old value blacked out / scribbled so it cannot be read

NOT a change: messy, thick, slanted or retraced handwriting of the SAME digit; the writer's usual style
(hooked 1, open 4, slashed 0); a unit or note beside the value ("12:59 Hrs", "Kg"); a tick or cross in a box;
a whole unused field struck off with "NA"; signature strokes; table lines touching the writing.
If you are not sure, it is NOT changed - flagging a normal entry is a serious mistake.

Return ONLY JSON: {"V1": {"changed": false}, "V2": {"changed": true, "method": "overwritten",
"old_value": "21", "new_value": "28", "initials": false, "date": "", "reason": "",
"evidence": "the 8 has the 1 of 21 under it", "confidence": "high"}}
confidence: high (you clearly see old and new value) | medium | low."""


def _crop(doc_pdf, page_no, box, size, pad=0.35, dpi=200):
    """JPEG (base64) of the value box (Azure units) with a margin around it, or None."""
    import pymupdf
    if not box or not size or not size[0]:
        return None
    with pymupdf.open(str(doc_pdf)) as d:
        if not 1 <= page_no <= d.page_count:
            return None
        page = d[page_no - 1]
        sx, sy = page.rect.width / size[0], page.rect.height / size[1]
        x0, y0, x1, y1 = box
        w, h = x1 - x0, y1 - y0
        mx, my = max(w * pad, 0.6), max(h * 1.2, 0.25)        # inches: room for initials / date beside it
        clip = pymupdf.Rect((x0 - mx) * sx, (y0 - my) * sy, (x1 + mx) * sx, (y1 + my) * sy) & page.rect
        if clip.is_empty:
            return None
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        return base64.b64encode(pix.tobytes("jpeg", jpg_quality=88)).decode()


def note_for(a):
    """
    The note a reviewer sees for one 'changed' answer. Only what the model SAW is stated: the crop is small,
    so initials / a date further along the row can be outside it - their absence is never claimed.
    Tested on real corrections: the change itself is found reliably, the initials / date answer is not.
    """
    m = a.get("method") or "changed"
    old, new = str(a.get("old_value") or "?"), str(a.get("new_value") or "?")
    seen = [w for w, ok in (("initials", a.get("initials")), ("date " + str(a.get("date") or ""), a.get("date")))
            if ok]
    seen_txt = f" ({' + '.join(s.strip() for s in seen)} seen beside it)" if seen else ""
    if m == "single_line_strike":
        return (f"value corrected - struck through: {old} -> {new}{seen_txt}; confirm the value and that the "
                f"correction is initialled and dated (GDP)")
    if m == "scribbled":
        return f"value scribbled out / blotted - the old value cannot be read; now {new}; not allowed under GDP"
    return (f"value possibly overwritten: {old} -> {new}{seen_txt}; an overwrite is not allowed under GDP - "
            f"check it on the scan")


def check_values(llm, pdf, sizes, values, cache_dir, batch=6, min_confidence="medium", log=print):
    """
    values: occurrence dicts (value, page, box, handwritten) - only handwritten ones with a box are looked at.
    Marks each changed one: status needs_review, note + "integrity" = the model's answer. Returns the count.
    """
    keep = {"high": ("high",), "medium": ("high", "medium"), "low": ("high", "medium", "low")}[min_confidence]
    cache_dir = Path(cache_dir) / "integrity"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(f"{llm.model}|{PROMPT}".encode()).hexdigest()[:10]
    todo = []
    for v in values:
        if not v.get("handwritten") or not v.get("box") or not v.get("page"):
            continue
        key = hashlib.sha1(json.dumps([tag, v["page"], [round(b, 3) for b in v["box"]], str(v["value"])])
                           .encode()).hexdigest()[:16]
        path = cache_dir / f"{key}.json"
        if path.exists():
            v["_integrity"] = json.loads(path.read_text(encoding="utf-8"))
        else:
            todo.append((v, path))
    calls = 0
    for i in range(0, len(todo), batch):
        part, content = [], []
        for v, path in todo[i:i + batch]:
            img = _crop(pdf, v["page"], v["box"], sizes.get(v["page"]))
            if img is None:
                continue
            part.append((v, path))
            content += [{"type": "text", "text": f"V{len(part)} - OCR read: \"{v['value']}\""},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]
        if not part:
            continue
        content.append({"type": "text", "text": f"Answer for all {len(part)} crops (V1-V{len(part)})."})
        try:
            data, _usage = llm.chat_json(PROMPT, content, name="integrity_check")
            calls += 1
        except Exception as e:                       # not fatal: the values stay as they are, nothing cached
            log(f"  overwrite check skipped for {len(part)} value(s): {e}")
            continue
        for k, (v, path) in enumerate(part, start=1):
            a = data.get(f"V{k}") if isinstance(data, dict) else None
            a = a if isinstance(a, dict) else {"changed": False}
            path.write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            v["_integrity"] = a
    flagged = 0
    for v in values:
        a = v.pop("_integrity", None)
        if not a or not a.get("changed") or str(a.get("confidence") or "low") not in keep:
            continue
        v["integrity"] = {x: a.get(x) for x in ("method", "old_value", "new_value", "initials", "date",
                                                 "reason", "evidence", "confidence")}
        v["status"] = "needs_review"
        v["note"] = "; ".join(filter(None, [v.get("note"), note_for(a)]))
        flagged += 1
    log(f"  overwrite check: {len(todo)} new value(s) looked at in {calls} call(s), {flagged} flagged")
    return flagged
