"""
core/answer.py - the ANSWER ENGINE: for each question / parameter, find EVERY
place in the document where its value is written, with evidence.

For each question:
  1. SEARCH  (no LLM) best table rows / lines for the question, plus
             - the rows that follow a table hit (totals, tables continued on the next page)
             - the "same line" text: lines at the same height on the page, because on
               forms the handwritten value is often written next to the printed label
  2. ANSWER  the LLM sees ONLY this question's sources (ids Q3.1, Q3.2 ...) and lists
             every occurrence: value (copied exactly), unit, source id, label, where
  3. CHECK   code verifies each occurrence:
             - the value is really written in the cited source (or its same-line text)
             - the value sits under a column / label that matches the question
               ("net weight" -> "Net Wt.", not "Standard Qty")
             - handwritten values with low OCR confidence are flagged
             page, section and handwriting flag come from the document, not the LLM

Occurrence status:  found | needs_review (+ note why)
Question status:    found (>=1 occurrence found) | needs_review | not_found
"""
import re

from core.index import following_rows, hit_line

SYSTEM_PROMPT = """You find values in a scanned document using ONLY the SOURCES given for each question.
Sources are OCR text. Table rows are shown as  column header=cell value  pairs; * marks handwritten
text; "|| same line:" shows other text written on the same line of the page (often the
handwritten value next to a printed label).

For EACH question list EVERY source that states a value for it. The same field is often
recorded in several places (different stages or sections, a report and the batch record) -
list each one separately.
For each occurrence give:
- "value": copied EXACTLY as written (same digits, decimals, letters). Never convert, round,
  add units or calculate.
- "unit": the unit if written in the source or its column header, else null.
- "source": the id of the source, e.g. "Q3.5". Use ONLY the sources listed under that question.
- "label": the label or column header the value belongs to, as written.
- "where": 2-6 words saying which stage / section / item it belongs to, e.g. "Co-sifting III",
  "container A2283", "Material Dispensing Report".
Rules:
- Take the value from the cell or label that matches the question, e.g. "net weight" -> the
  Net Wt. column, not Standard Qty, Gross or Tare.
- Do not list a source that only has the label without a value.
- Do not list partial amounts (single lots or portions) when the question asks for a total or
  net amount and a total exists.
- If a stage is given, still list all occurrences, but put the one matching the stage first.
- If no source has a value: "occurrences": [].

Return ONLY JSON:
{"answers": [{"id": "Q1", "occurrences": [{"value": "09:27", "unit": null, "source": "Q1.4",
              "label": "Start Time (Hour)", "where": "Co-sifting III"}]}]}"""


# ------------------------------------------------------------------ helpers
def _norm(text):
    return re.sub(r"[\s,]+", "", str(text or "")).lower()


def _numbers(text):
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(text or "").replace(",", ""))]


def _value_in(value, text):
    """
    Is the value really written in this text? (exact text, or the same number)
    Number boundaries matter: "100" is NOT in "100.5", "12" IS in "#12".
    """
    if value is None:
        return False
    v = _norm(value)
    if v and re.search(r"(?<![\d.])" + re.escape(v) + r"(?!\d|\.\d)", _norm(text)):
        return True
    vals = _numbers(value)
    return len(vals) == 1 and any(abs(vals[0] - n) < 1e-9 for n in _numbers(text))


def _full_text(rec):
    return rec["text"] + " " + " ".join(c.get("header", "") for c in rec.get("cells", []))


def _source_text(rec, same):
    text = hit_line(rec, 240)
    if same:
        text += " || same line: " + " | ".join(
            o["text"] + ("*" if o.get("handwritten") else "") for o in same)
    return text


def gather_sources(searcher, question, context=None, top_k=10, neighbor_rows=1):
    """[(record, same_line_records)] for one question, without duplicates."""
    out, seen = [], set()
    for h in searcher.search(question, context=context, top_k=top_k):
        for rec in [h] + following_rows(searcher, h, neighbor_rows):
            if rec["id"] in seen:
                continue
            seen.add(rec["id"])
            out.append((rec, searcher.same_line(rec)))
    return out


def _column_problem(searcher, question, value, rec, cell, label):
    """
    Words of the question that do not identify the row (e.g. 'net weight' in
    'Fosfomycin net weight') must appear in the value's column header / label.
    Returns a note if they don't, else "".
    """
    q = set(searcher._tok(question))
    if rec["kind"] != "row" or cell is None or not cell.get("header"):
        return ""                                  # only cells under a column header are judged
    row_words = set(searcher._tok(" ".join(c["text"] for c in rec.get("cells", []) if c is not cell)))
    attribute = q - row_words                      # words describing WHICH value of the row
    if not attribute:
        return ""
    where = set(searcher._tok(f"{cell.get('header', '')} {label or ''}"))
    if attribute & where:
        return ""
    head = cell.get("header") or "(no header)"
    return f"value is under column '{head[:40]}' - check it is the {' '.join(sorted(attribute))}"


def _alnum(text):
    return re.sub(r"[^0-9a-z]", "", str(text or "").lower())


def value_conf(value, words):
    """
    OCR confidence of the VALUE itself: the lowest confidence among the words that make up the value
    (the shortest run of words whose text holds it). A label read well around a badly read digit no
    longer lifts the value's confidence.  words: [[text, confidence], ...] in reading order.
    None if the value cannot be matched to the words (then the cell / line average is kept).
    """
    v = _alnum(value)
    if not v or not words:
        return None
    best = None
    for i in range(len(words)):
        joined = ""
        for j in range(i, len(words)):
            joined += _alnum(words[j][0])
            if v in joined:
                if best is None or j - i < best[1] - best[0]:
                    best = (i, j)
                break
            if len(joined) > len(v) + 40:
                break
    if best is None:
        return None
    return round(min(w[1] for w in words[best[0]:best[1] + 1]), 3)


def _words_of(cell, holder, rec):
    if cell is not None:
        return cell.get("words")
    if holder is not None and holder is not rec:
        return holder.get("words")
    if rec.get("kind") == "row":
        return [w for c in rec.get("cells", []) for w in c.get("words") or []]
    return rec.get("words")


def check_occurrence(searcher, question, occ, rec, same, candidates, min_conf):
    """Verify one occurrence against the document. Returns an occurrence dict or None."""
    value = occ.get("value")
    if value in (None, ""):
        return None
    value = str(value).strip()
    notes = []

    holder, cell = None, None
    if rec is not None and _value_in(value, _full_text(rec)):
        holder = rec
        cell = next((c for c in rec.get("cells", []) if _value_in(value, c["text"])), None)
    elif rec is not None:
        holder = next((o for o in same if _value_in(value, o["text"])), None)
    if holder is None and rec is not None:
        # value not in the cited source: accept another source of the SAME question on the same page
        for r2, s2 in candidates:
            if r2["page"] != rec["page"]:
                continue
            if _value_in(value, _full_text(r2)):
                rec, same, holder = r2, s2, r2
                cell = next((c for c in r2.get("cells", []) if _value_in(value, c["text"])), None)
                notes.append("source corrected to the row on the same page")
                break
            h2 = next((o for o in s2 if _value_in(value, o["text"])), None)
            if h2:
                rec, same, holder = r2, s2, h2
                notes.append("source corrected to the line on the same page")
                break

    if rec is None:
        # cited id unknown / belongs to another question: use this question's own source
        # if exactly ONE of them contains the value
        holders = []
        for r2, s2 in candidates:
            if _value_in(value, _full_text(r2)):
                holders.append((r2, s2, r2))
            else:
                h2 = next((o for o in s2 if _value_in(value, o["text"])), None)
                if h2:
                    holders.append((r2, s2, h2))
        distinct = {h[2]["id"] for h in holders}          # the same line can appear twice
        if len(distinct) == 1:
            rec, same, holder = holders[0]
            cell = next((c for c in rec.get("cells", []) if _value_in(value, c["text"])), None) \
                if holder is rec else None
            notes.append("source id corrected")
    if rec is None:
        return {"value": value, "unit": occ.get("unit"), "page": None, "section": "", "segment": "",
                "label": occ.get("label") or "", "where": occ.get("where") or "",
                "source_text": "", "handwritten": False, "confidence": None,
                "status": "needs_review", "note": "cited source unknown"}

    status = "found"
    if holder is None:
        status = "needs_review"
        notes.append("value not found in the cited source")
        hw, conf = rec.get("handwritten", False), rec.get("conf")
    else:
        hw = cell["handwritten"] if cell else holder.get("handwritten", False)
        conf = value_conf(value, _words_of(cell, holder, rec))
        if conf is None:                                   # value not matched to words: cell / line average
            conf = cell["conf"] if cell else holder.get("conf")
        # min_conf: one threshold (handwritten only) or (handwritten, printed)
        hw_min, pr_min = min_conf if isinstance(min_conf, (tuple, list)) else (min_conf, 0.0)
        if conf is not None and conf < (hw_min if hw else pr_min):
            status = "needs_review"
            notes.append(f"{'handwritten' if hw else 'printed'}, OCR confidence {conf:.2f}")
        problem = _column_problem(searcher, question, value, rec, cell, occ.get("label"))
        if problem:
            status = "needs_review"
            notes.append(problem)

    return {"value": value, "unit": occ.get("unit") or None, "page": rec["page"],
            "section": rec.get("section") or rec.get("seg_name", ""),
            "segment": rec.get("sub") or rec.get("seg") or "",
            "label": occ.get("label") or "", "where": occ.get("where") or "",
            "source_text": _source_text(rec, same)[:400], "handwritten": bool(hw),
            "confidence": conf, "status": status, "note": "; ".join(notes),
            # where to highlight on the page (Azure units): the value itself, and the whole source row / line
            "box": _box(cell, holder, rec), "ctx_box": _box(None, None, rec)}


def _rect(polys):
    """[x0, y0, x1, y1] around Azure polygons [x, y, x, y, ...], or None."""
    xs = [v for p in polys for v in (p or [])[0::2]]
    ys = [v for p in polys for v in (p or [])[1::2]]
    return [min(xs), min(ys), max(xs), max(ys)] if xs and ys else None


def _box(cell, holder, rec):
    """Box of the value: its table cell, else the same-line text that holds it, else the source record."""
    if cell is not None and cell.get("polygon") and cell.get("page") in (None, rec["page"]):
        return _rect([cell["polygon"]])
    if holder is not None and holder is not rec and holder.get("polygon"):
        return _rect([holder["polygon"]])
    if rec["kind"] == "row":
        return _rect([c.get("polygon") for c in rec.get("cells", []) if c.get("page") in (None, rec["page"])])
    return _rect([rec.get("polygon")])


def _summary(q, occurrences, note=""):
    if any(o["status"] == "found" for o in occurrences):
        status = "found"
    elif occurrences:
        status = "needs_review"
    else:
        status = "not_found"
    return {"id": q["id"], "question": q["question"], "stage": q.get("stage", ""),
            "occurrences": occurrences, "status": status, "note": note}


# ------------------------------------------------------------------ main
def answer_questions(questions, searcher, llm, top_k=10, neighbor_rows=1, batch_size=4,
                     min_conf=0.8, log=print):
    """
    questions: [{"id": "P001", "question": "...", "stage": "..." (optional)}]
    returns  : {id: {"question", "stage", "occurrences": [...], "status", "note"}}
    Repeated questions (same text + stage) are answered once and reused.
    """
    unique, key_of = {}, {}
    for q in questions:
        key = (_norm(q["question"]), _norm(q.get("stage")))
        key_of[q["id"]] = key
        unique.setdefault(key, q)
    uq = list(unique.values())

    answered = {}
    for start in range(0, len(uq), batch_size):
        batch = uq[start:start + batch_size]
        blocks, src = [], {}
        for n, q in enumerate(batch, start=1):
            sources = gather_sources(searcher, q["question"], q.get("stage"), top_k, neighbor_rows)
            src[q["id"]] = {f"Q{n}.{k}": s for k, s in enumerate(sources, start=1)}
            lines = [f"Q{n} | stage: {q.get('stage') or '-'} | question: {q['question']}"]
            lines += [f"   {sid} | {_source_text(r, same)}" for sid, (r, same) in src[q["id"]].items()]
            blocks.append("\n".join(lines))

        empty = [q for q in batch if not src[q["id"]]]
        for q in empty:
            answered[q["id"]] = _summary(q, [], "nothing relevant found by search")
        ask = [(n, q) for n, q in enumerate(batch, start=1) if src[q["id"]]]
        if not ask:
            continue
        if llm is None:                                   # no LLM: show best sources only
            for _, q in ask:
                best = list(src[q["id"]].values())[:3]
                answered[q["id"]] = _summary(q, [], "no LLM configured - best sources: " +
                                             " || ".join(_source_text(r, s)[:150] for r, s in best))
            continue

        user = ("QUESTIONS AND THEIR SOURCES\n\n" + "\n\n".join(blocks[n - 1] for n, _ in ask)
                + f"\n\nAnswer all {len(ask)} questions (ids "
                + ", ".join(f"Q{n}" for n, _ in ask) + ").")
        data, usage = llm.chat_json(SYSTEM_PROMPT, user, name=f"answer_batch_{start // batch_size + 1}")
        got = {str(a.get("id")): a for a in (data.get("answers") or []) if isinstance(a, dict)}
        log(f"  questions {start + 1}-{start + len(batch)} of {len(uq)}: "
            f"{sum(len(v) for v in src.values())} sources, {usage['input']} in / {usage['output']} out tokens")

        for n, q in ask:
            ans = got.get(f"Q{n}")
            if ans is None:
                answered[q["id"]] = _summary(q, [], "LLM gave no answer")
                continue
            own = src[q["id"]]
            occs, seen = [], set()
            for occ in ans.get("occurrences") or []:
                if not isinstance(occ, dict):
                    continue
                sid = str(occ.get("source") or "").strip()
                rec, same = own.get(sid, (None, []))   # sources of OTHER questions are rejected
                checked = check_occurrence(searcher, q["question"], occ, rec, same,
                                           list(own.values()), min_conf)
                if checked is None:
                    continue
                key = (_norm(checked["value"]), checked["page"])
                if key in seen:                        # same value on the same page once
                    continue
                seen.add(key)
                occs.append(checked)
            occs.sort(key=lambda o: o["page"] or 10 ** 6)          # page order
            answered[q["id"]] = _summary(q, occs)

    results = {}
    for q in questions:
        base = answered[unique[key_of[q["id"]]]["id"]]
        results[q["id"]] = {**base, "id": q["id"], "question": q["question"], "stage": q.get("stage", "")}
    return results
