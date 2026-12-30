"""
core/guided.py - REFERENCE-GUIDED (selective) extraction.

The reference Excel (e.g. BMR_selective_extraction_guidance) lists, per stage, each
parameter with WHERE it is recorded: the PDF page(s) and the BMR section / annexure.
Here the agent uses exactly that guidance - and never the Value column (answer key):

  1. READ REFERENCE  each Excel row -> stage, parameter, expected unit, reference pages,
                     section reference ("§5.7.1 Co-sifting I"); notes with numbers in the
                     section column are dropped (they can hold the answer)
  2. GROUP           rows with the same pages + stage are read together (one LLM call),
                     e.g. Co-sift I: Mesh, Start time, Finish time ... all on page 11
  3. READ PAGES      the LLM gets the whole text of the reference page(s) in reading order
                     and gives, per parameter, every place on those pages holding its value -
                     the best one first (several = the value is written more than once)
  4. CHECK           each value must be written where the LLM says (core/answer.py
                     check_occurrence); page, handwriting, OCR confidence and the box on the
                     page come from the document. Only the VALUE of a key-value pair is kept,
                     never the key (strip_key). Calculated parameters (duration ...) are
                     worked out from the written values (arithmetic redone in code); each
                     value the formula uses is located on the page too ("inputs").
  5. NEIGHBOURS      nothing found on the reference pages -> the pages just before / after
                     are read once more (another batch may be shifted by a page)

Nothing here knows about BMRs except the default prompt wording.
"""
import re
from collections import defaultdict

import openpyxl

from core.answer import _rect, _value_in, check_occurrence
from core.excel_io import read_parameters
from core.index import hit_line

# ------------------------------------------------------------------ 1. reference
_DASH = re.compile(r"\s*[–—\-]\s*")


def parse_pages(cell):
    """'108–109' -> [108, 109];  '11, 107' -> [11, 107];  6 -> [6];  'core BMR' -> []"""
    if cell is None:
        return []
    if isinstance(cell, (int, float)):
        return [int(cell)] if cell > 0 else []
    out = []
    for part in re.split(r"[,;/&]|\band\b", str(cell)):
        part = _DASH.sub("-", part.strip())
        m = re.fullmatch(r"(?:p+\.?\s*)?(\d+)(?:-(\d+))?", part, re.I)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if 0 < a <= b and b - a <= 20:
            out += list(range(a, b + 1))
    return list(dict.fromkeys(out))


def clean_section(cell):
    """
    '§4.2 Single lot addition,  API CoA p.115 reports 100.5%.' -> ('§4.2 Single lot addition', False)
    '§4.2 Single lot addition | Handwritten'                     -> ('§4.2 Single lot addition', True)
    Each reference ('; ' separated) is cut at its first comma / sentence end: what follows is a
    note, and notes can carry the expected value.
    """
    text = str(cell or "").strip()
    handwritten = bool(re.search(r"hand\s*-?written", text, re.I))
    refs = []
    for part in re.split(r"[;|]", text):
        part = re.split(r",|\.\s", part.strip())[0].strip(" .")
        if part and not re.fullmatch(r"hand\s*-?written", part, re.I):
            refs.append(part)
    return "; ".join(refs), handwritten


def read_reference(xlsx, sheet, columns, calculated_markers, clean=lambda s: s):
    """
    Excel -> [{"id": "r22", "row", "stage", "name", "term", "unit", "pages", "section",
               "handwritten", "calculated", "sheet", "cols"}]   (one item per Excel row)
    The Value column is NOT read.
    """
    params = read_parameters(xlsx, sheet=sheet, columns=columns, calculated_markers=calculated_markers)
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    items = []
    for p in params:
        ws = wb[p.sheet]
        cell = lambda key: ws.cell(p.row, p.cols[key]).value if key in p.cols else None
        unit = str(cell("unit") or "").strip()
        section, hw = clean_section(cell("section"))
        term = clean(p.name)
        if not term:
            continue
        items.append({"id": f"r{p.row}", "row": p.row, "stage": "" if p.stage == "(no stage)" else p.stage,
                      "name": p.name.strip(), "term": term,
                      "unit": "" if unit in ("—", "-", "–") else unit,
                      "pages": parse_pages(cell("page")), "section": section, "handwritten": hw,
                      "calculated": p.is_calculated, "sheet": p.sheet, "cols": p.cols,
                      "critical": is_yes(cell("critical"))})
    return items


def is_yes(cell):
    """Yes / Y / X / True / 1 / Critical -> True (an optional flag column)."""
    return str(cell if cell is not None else "").strip().lower() in ("y", "yes", "x", "true", "1", "critical", "✓")


# ------------------------------------------------------------------ 2.-4. read the pages
GUIDED_PROMPT = """You read the OCR text of one or more PAGES of a batch manufacturing record (BMR) and fill in
the PARAMETERS listed. Each parameter comes with its STAGE, the BMR SECTION where it is recorded and
the expected UNIT: use them to pick the right place - the same label (e.g. "Start time", "Mesh")
is often written in several sections of the same page, so the section / stage decides.

The pages are given as SOURCES in reading order (top to bottom). Table rows are shown as
column header=cell value  pairs; "label : value" are form fields; * marks handwritten text;
[x] is a ticked checkbox, [ ] not ticked. A line "----- section: X -----" marks where section X
starts: every source below it belongs to section X until the next marker. Handwritten OCR may add
junk after a value ("09:27 HOW" = 09:27 hours): copy the value part only.
The parameter names are the reference list's wording - the page may use other words with the same
meaning (e.g. "water entered" = "Water Content", "bags packed" = "Number of Poly Bags Packed").

For EACH parameter list every source on these pages that holds ITS value (right stage and section):
- the best one first with "best": true;
- if the value is written more than once on these pages (a repeat, a total, another table) list
  each of those places too, with "best": false;
- never a value of another stage / section / item, or another quantity (gross / tare when net is asked);
- a quantity of a material / step ("sucrose net weight", "API added") is the WHOLE amount: when it was
  dispensed or added in several lots / containers and a total is written, the TOTAL is the best value
  (the lots may follow with "best": false); add the lots up only when no total is written.
For each value give:
- "source": the source id, e.g. "S12"
- "value": copied EXACTLY as written (same digits, decimals, letters). Never round or convert.
  KEY-VALUE: the sources hold "key : value" and "column header=cell" pairs. "value" is ONLY the value
  part (what follows ":" / "=") - never the key, label or column header text itself, and never
  "label: value". If only the key is printed and nothing is written after it, the parameter is not
  filled there: leave that source out.
- "unit": unit written in the source or its column header, else null
- "label": the key / column header the value is under (max 6 words)
- "where": 2-6 words: which entry it is, e.g. "Co-sifting I start", "container A2283", "total"
For a parameter marked CALCULATED the result is usually not written: ALWAYS work it out from the
written values of the same stage (e.g. duration = finish time - start time) and give "value" = the
result, "calc" = the formula with the written values, e.g. "08:51 - 08:46 = 5 min", "inputs" = EVERY
written value used in the formula with its source, e.g. [{"source": "S7", "value": "08:51"},
{"source": "S5", "value": "08:46"}], and "source" = the source of one of those values. If the result
IS written, give it like any other value (no "calc").
For a confirmation parameter (e.g. "Material loaded") give the written / ticked answer (Yes, [x], Done).
If a parameter is not on these pages: "values": [].
Return ONLY JSON: {"P1": {"values": [{"source": "S3", "value": "30", "unit": null, "label": "Mesh",
"where": "Co-sifting I", "best": true}]}, "P2": {"values": []}}"""


def _x(rec):
    poly = rec.get("polygon") or next((c.get("polygon") for c in rec.get("cells", []) if c.get("polygon")), None)
    return min(poly[0::2]) if poly else 0.0


# a numbered heading line: "5.7.3 CO-SIFTING-III:", "4.2 POTENCY ADJUSTMENT:" (Azure misses some of them)
_HEADING = re.compile(r"^\s*\d{1,2}(?:\.\d{1,2}){1,3}\.?\s+[A-Za-z][^|]{2,70}$")


def _body(rec):
    """'p.12: Material Name=Mesh Size | ...=#30' - no section / segment tag (sections are given as markers)."""
    text = hit_line({**rec, "section": "", "seg": "", "sub": ""}, 260)
    return re.sub(r"\s*\n\s*", " ", text)


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


# 'Batch No. : A2283' / 'Mesh Size = #30': a key (letters only) followed by ':' or '='
_KEYED = re.compile(r"^\s*([A-Za-z][A-Za-z .()/&'%-]{0,60}?)\s*[:=]\s*(\S.*)$")


def strip_key(value, keys=(), labels=()):
    """
    Key-value pairs: only the VALUE is an answer.
      'Batch No.: A2283' -> 'A2283'   'Mesh Size #30' -> '#30'   'Batch No.' (the key itself) -> ''
    keys:   the parameter name and its other wordings - a value that IS one of them is dropped
    labels: the key / column header the value was read under (only cut off when in front of the value)
    Only a known key is cut off, so 'Not applicable: see annexure' stays as written.
    """
    v = str(value or "").strip()
    keys = [str(k).strip() for k in keys if k and len(_norm(k)) >= 2]
    names = sorted(set(keys) | {str(k).strip() for k in labels if k and len(_norm(k)) >= 2}, key=len, reverse=True)
    known, every = {_norm(k) for k in keys}, {_norm(k) for k in names}
    if not v or _norm(v) in known:
        return ""
    m = _KEYED.match(v)
    if m:
        pre = _norm(m.group(1))
        if pre and any(pre == k or (len(pre) >= 3 and (pre in k or k in pre)) for k in every):
            v = m.group(2).strip()
    for k in names:                                    # 'Mesh Size #30' - the key without ':'
        if len(v) > len(k) and v.lower().startswith(k.lower()) and not v[len(k)].isalnum():
            v = v[len(k):].strip(" :=-\t")
            break
    return "" if _norm(v) in known else v


def _drop_pair_copies(recs):
    """Azure gives a form field twice: as a table row and as a key-value pair - keep the row only."""
    rows = [_norm(r["text"] + " " + " ".join(c.get("header", "") for c in r.get("cells", [])))
            for r in recs if r["kind"] == "row"]
    out = []
    for r in recs:
        if r["kind"] == "pair":
            k, v = _norm(r.get("key")), _norm(r.get("value"))
            if k and v and any(k in t and v in t for t in rows):
                continue
        out.append(r)
    return out


# How a calculated parameter is worked out, given on ITS line only (the shared prompt stays the same,
# so the other parameters are read exactly as before).
_STEP_WEIGHT = re.compile(r"\b(weight|quantity|qty)\b.*\b(added|sifted|loaded|charged|used)\b", re.I)


def calc_hint(it):
    """A weight added in a process step = the sum of the materials that step's table lists."""
    if _STEP_WEIGHT.search(it["term"]) and (it.get("stage") or "").lower() not in ("", "dispensing"):
        return ("= SUM of the quantities of ALL materials this step's table lists, and only those (not a "
                "material of another step); give calc, e.g. \"10.559 + 0.296 + 0.648 = 11.503\"")
    return ""


_STEP_QTY = re.compile(r"\b(added|used|sifted|loaded|charged)\b", re.I)


def disagree(it, vals):
    """
    True when the LLM's places for one parameter hold DIFFERENT values: it is unsure which is meant,
    whatever the OCR confidence. Not counted: a total with the lots that add up to it (the total is
    the answer) - except for a quantity of a process step ("sucrose added"), where the step may use
    only part of the material and the total can be the wrong one.
    """
    nums = [_num(x["value"]) for x in vals]
    if len({n if n is not None else _norm(x["value"]) for n, x in zip(nums, vals)}) < 2:
        return False
    best = nums[0]
    lots = [n for n in nums[1:] if n is not None and n != best]     # each place once (deduplicated above)
    is_total = best is not None and lots and abs(sum(lots) - best) < 1e-6
    return not (is_total and not _STEP_QTY.search(it["term"]))


class PageReader:
    """Reads a set of pages for a group of parameters (one LLM call per group)."""

    def __init__(self, searcher, llm, min_conf=0.8, max_sources=160, log=print):
        self.s, self.llm, self.min_conf, self.max_sources, self.log = searcher, llm, min_conf, max_sources, log
        self.by_page = defaultdict(list)
        for r in searcher.records:
            if r.get("page") and not r.get("in_table") and not r.get("mark"):
                self.by_page[r["page"]].append(r)
        for p, lst in self.by_page.items():
            lst.sort(key=lambda r: (round(r.get("y") or 0, 2), _x(r)))
            self.by_page[p] = _drop_pair_copies(lst)
        self.lines_by_page = defaultdict(list)          # every line (also in tables): tight value boxes
        for r in searcher.records:
            if r["kind"] == "line" and r.get("polygon") and not r.get("mark"):
                self.lines_by_page[r["page"]].append(r)

    def sources(self, pages, items):
        """Records of the pages in reading order; very full pages are cut to the most relevant."""
        recs = [r for p in sorted(pages) for r in self.by_page.get(p, [])]
        if len(recs) <= self.max_sources:
            return recs
        score = defaultdict(float)
        for it in items:
            q = f"{it['term']} {it.get('unit') or ''}"
            for h in self.s.search(q, context=f"{it.get('stage', '')} {it.get('section', '')}", pages=pages,
                                   top_k=None, min_score=0.05, penalize_boilerplate=True):
                score[h["id"]] = max(score[h["id"]], h["score"])
        keep = {r["id"] for r in sorted(recs, key=lambda r: -score[r["id"]])[:self.max_sources]}
        return [r for r in recs if r["id"] in keep]

    def read(self, items, pages):
        """{item id: [value dicts]} for items all looked up on the same pages."""
        recs = self.sources(pages, items)
        if not recs:
            return {it["id"]: [] for it in items}
        sid = {f"S{k}": r for k, r in enumerate(recs, start=1)}
        plines = []
        for k, it in enumerate(items, start=1):
            bits = [f"P{k} | {it['term']}", f"stage: {it.get('stage') or '-'}",
                    f"section: {it.get('section') or '-'}", f"unit: {it.get('unit') or '-'}"]
            aka = [w for w in it.get("wordings") or [] if w.lower() != it["term"].lower()][:4]
            if aka:
                bits.append("may be written as: " + "; ".join(aka))
            if it.get("calculated"):
                bits.append("CALCULATED")
                hint = calc_hint(it)
                if hint:
                    bits.append(hint)
            if it.get("handwritten"):
                bits.append("usually handwritten")
            plines.append(" | ".join(bits))
        # sources in reading order, with a marker where a new section starts (Azure headings + numbered lines)
        lines, current, azure, page = [], None, None, None
        for s, r in sid.items():
            if r["page"] != page:
                page, azure = r["page"], r.get("section") or ""
                current = azure
                lines.append(f"===== page {page} =====" + (f"  (section: {current})" if current else ""))
            if (r.get("section") or "") != azure:
                azure = r.get("section") or ""
                if azure and azure != current:
                    current = azure
                    lines.append(f"----- section: {current} -----")
            if r["kind"] == "line" and _HEADING.match(r["text"]) and r["text"] != current:
                current = r["text"].strip()
                lines.append(f"----- section: {current} -----")
            lines.append(f"{s} | {_body(r)}")
        user = ("PARAMETERS\n" + "\n".join(plines) + "\n\nSOURCES (pages " + ", ".join(map(str, sorted(pages)))
                + ")\n" + "\n".join(lines) + f"\n\nAnswer all {len(items)} parameters (P1-P{len(items)}).")
        try:
            data, usage = self.llm.chat_json(GUIDED_PROMPT, user, name="read_reference_pages")
        except Exception as e:                           # bad / cut-off JSON: one parameter at a time
            if len(items) > 1:
                self.log(f"  answer for {len(items)} parameters not valid ({e}) - asking one by one")
                out = {}
                for it in items:
                    out.update(self.read([it], pages))
                return out
            self.log(f"  could not read the answer for '{items[0]['term']}' ({e})")
            return {items[0]["id"]: []}
        self.log(f"  pages {', '.join(map(str, sorted(pages)))}: {len(items)} parameter(s), {len(recs)} sources, "
                 f"{usage['input']} in / {usage['output']} out tokens")

        cands = [(r, self.s.same_line(r)) for r in recs]
        self._sid = sid
        out = {}
        for k, it in enumerate(items, start=1):
            got = data.get(f"P{k}") or {}
            vals, seen = [], set()
            raw = [v for v in (got.get("values") or []) if isinstance(v, dict)]
            raw.sort(key=lambda v: not v.get("best"))   # best first
            for v in raw:
                occ = self._check(it, v, sid.get(str(v.get("source") or "").strip()), cands)
                if occ is None:
                    continue
                key = (re.sub(r"[\s,]", "", occ["value"].lower()), occ["page"], tuple(occ.get("box") or []))
                if key in seen:
                    continue
                seen.add(key)
                vals.append(occ)
            if it.get("calculated") and any(x.get("calc") for x in vals):
                vals = [x for x in vals if x.get("calc")][:1]   # the result, not the values it is made of
            elif it.get("calculated") and len({_num(x["value"]) for x in vals}) > 1:
                # a calculated parameter answered with loose values and no formula: the OCR confidence
                # says the digits are read well, not that this is the result - a person must check
                for x in vals:
                    x["status"] = "needs_review"
                    x["note"] = "; ".join(filter(None, [x.get("note"),
                                                        "calculated parameter: no formula given - check the result"]))
            elif not it.get("calculated") and disagree(it, vals):
                vals[0]["status"] = "needs_review"
                vals[0]["note"] = "; ".join(filter(None, [vals[0].get("note"), "other values on the page: "
                                                          + ", ".join(dict.fromkeys(x["value"] for x in vals[1:]))
                                                          + " - check which one is meant"]))
            if vals:
                vals[0]["best"] = True
            out[it["id"]] = vals
        return out

    def _check(self, it, v, rec, cands):
        value = str(v.get("value") if v.get("value") is not None else "").strip()
        calc = str(v.get("calc") or "").strip()
        if not calc:                                     # key-value: the value only, never the key
            labels = [v.get("label")]
            if rec is not None and rec.get("kind") == "pair":
                labels.append(rec.get("key"))
            value = strip_key(value, [it["term"], it["name"]] + list(it.get("wordings") or []), labels)
        if not value:
            return None
        v = dict(v, value=value)
        calc_note = ""
        if calc:
            value, calc, calc_note = recompute(value, calc)
            v = dict(v, value=value)
        occ = self._check_value(it, v, value, calc, rec, cands)
        if occ is None:
            return None
        if calc:                                         # the written values the result was worked out from
            occ["inputs"] = self._inputs(it, v, calc, rec, cands)
            if occ.get("_unwritten") and occ["inputs"]:
                occ["box"] = occ["ctx_box"] = None       # the result is not written: only its inputs are boxed
                # ... and it is only as sure as the worst-read value it is worked out from
                confs = [x["confidence"] for x in occ["inputs"] if x.get("confidence") is not None]
                if confs:
                    occ["confidence"] = min(confs)
                    occ["handwritten"] = any(x.get("handwritten") for x in occ["inputs"])
        # on the reference page the stage + section already say which entry it is: the column-header
        # heuristic of the whole-PDF search is not needed (it flags form tables wrongly)
        notes = [n for n in (occ.get("note") or "").split("; ") if n and not n.startswith("value is under column")]
        notes = [n for n in notes if not n.startswith("calculated:")]
        if calc_note:
            notes.append(calc_note)
        unwritten = occ.pop("_unwritten", False)
        # a calculated result counts as checked only if the same result is also written in the record
        review = [n for n in notes if not (n.startswith("calculated:") and not unwritten
                                           and "LLM said" not in n and "check:" not in n)]
        occ["note"] = "; ".join(dict.fromkeys(notes))
        occ["status"] = "needs_review" if review else "found"
        return occ

    def _check_value(self, it, v, value, calc, rec, cands):
        same = self.s.same_line(rec) if rec else []
        if calc and rec is not None and not _value_in(value, rec["text"] + " " + " ".join(o["text"] for o in same)):
            # worked out by the LLM, not written: point at the row / line it was worked out from
            box = _rect([rec.get("polygon")]) if rec["kind"] != "row" else \
                _rect([c.get("polygon") for c in rec.get("cells", []) if c.get("page") in (None, rec["page"])])
            return {"value": value, "unit": v.get("unit") or it.get("unit") or None, "page": rec["page"],
                    "section": rec.get("section") or "", "label": v.get("label") or "", "where": v.get("where") or "",
                    "source_text": hit_line(rec, 400), "handwritten": bool(rec.get("handwritten")),
                    "confidence": rec.get("conf"), "status": "needs_review", "calc": calc,
                    "note": "", "box": box, "ctx_box": box, "_unwritten": True}
        occ = check_occurrence(self.s, it["term"], v, rec, same, cands, self.min_conf)
        if occ is None or occ.get("page") is None:
            return None
        if calc:
            occ["calc"] = calc
        occ["box"] = self._tight(occ["page"], value, occ.get("box")) or occ.get("box")
        return occ

    def _inputs(self, it, v, calc, rec, cands):
        """
        The written values a calculated result uses, each found on the page: [{value, page, box, confidence}].
        From the LLM's "inputs" (value + source); without them, the numbers / times of the formula.
        A value that is not really written in the text is left out (no box for it).
        """
        given = [x for x in (v.get("inputs") or []) if isinstance(x, dict) and str(x.get("value") or "").strip()]
        if not given:
            left = calc.rpartition("=")[0] or calc
            given = [{"value": x} for x in re.findall(r"\d{1,2}[:.]\d{2}(?!\d)|\d+(?:\.\d+)?", left)]
        out, seen = [], set()
        for x in given[:12]:
            val = str(x["value"]).strip()
            src = (getattr(self, "_sid", None) or {}).get(str(x.get("source") or "").strip()) or rec
            occ = check_occurrence(self.s, it["term"], {"value": val}, src,
                                   self.s.same_line(src) if src else [], cands, self.min_conf)
            if not occ or occ.get("page") is None or not occ.get("box") \
                    or "not found in the cited source" in (occ.get("note") or ""):
                continue
            box = self._tight(occ["page"], val, occ["box"]) or occ["box"]
            key = (occ["page"], tuple(round(b, 3) for b in box))
            if key in seen:
                continue
            seen.add(key)
            out.append({"value": val, "page": occ["page"], "box": box, "confidence": occ.get("confidence"),
                        "handwritten": occ.get("handwritten", False)})
        return out

    def _tight(self, page, value, box):
        """A wide box (key-value pair, long line, whole row) -> the smallest line inside it holding the value."""
        if not box:
            return None
        pad = 0.05
        best, area = None, None
        for ln in self.lines_by_page.get(page, []):
            if not _value_in(value, ln["text"]):
                continue
            r = _rect([ln["polygon"]])
            cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            if not (box[0] - pad <= cx <= box[2] + pad and box[1] - pad <= cy <= box[3] + pad):
                continue
            a = (r[2] - r[0]) * (r[3] - r[1])
            if area is None or a < area:
                best, area = r, a
        if best is None:
            return None
        whole = (box[2] - box[0]) * (box[3] - box[1])
        return best if area < whole * 0.9 else None


# ------------------------------------------------------------------ calculated values: arithmetic in code
# '09:20 H - 09:04 Hrs' (letters after a handwritten time are OCR of "Hours")
_TIME = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*[A-Za-z]{0,5}\.?\s*-\s*(\d{1,2})[:.](\d{2})\s*[A-Za-z]{0,5}\.?\s*$")


def _decimals(nums):
    return max((len(n.split(".")[1]) for n in nums if "." in n), default=0)


def recompute(value, calc):
    """
    The LLM writes the formula ("08:51 - 08:46 = 5 min", "42.129 + 0.648 = 42.777"); the arithmetic
    is done again here. Time differences and sums / differences are recomputed exactly and replace
    the LLM's result; other formulas (x, /) are only flagged when the LLM's result looks wrong.
    returns (value, calc, note)
    """
    left, _, right = calc.rpartition("=")
    if not left:
        return value, calc, "calculated: " + calc
    left = left.strip()
    m = _TIME.match(left)
    if m:
        h1, m1, h0, m0 = map(int, m.groups())
        mins = (h1 * 60 + m1) - (h0 * 60 + m0)
        if mins < 0:
            mins += 24 * 60                                # over midnight
        res = f"{mins} min"
        note = "calculated: " + f"{left} = {res}"
        if _num(value) is not None and abs(_num(value) - mins) > 1e-9:
            note += f" (the LLM said {value})"
        return res, f"{left} = {res}", note
    expr = left.replace("×", "*").replace("x", "*").replace("X", "*").replace("÷", "/")
    expr = re.sub(r"(?<=\d)\s*(kg|g|min|%|mg|l|ml)\b", "", expr, flags=re.I)
    expr = re.sub(r"(?<![\d.])0+(?=\d)", "", expr)                         # '08' -> '8' (eval)
    if re.fullmatch(r"[\d.\s+\-]+", expr) and re.search(r"\d", expr):     # sums / differences: exact
        nums = re.findall(r"\d+(?:\.\d+)?", expr)
        try:
            res = eval(compile(expr, "<calc>", "eval"), {"__builtins__": {}}, {})   # digits, + - . only
        except Exception:
            return value, calc, "calculated: " + calc
        txt = f"{res:.{_decimals(nums)}f}"
        note = f"calculated: {left} = {txt}"
        if _num(value) is not None and abs(_num(value) - res) > 10 ** -(_decimals(nums) + 1):
            note += f" (the LLM said {value})"
        return txt, f"{left} = {txt}", note
    note = "calculated: " + calc
    if re.fullmatch(r"[\d.\s+\-*/()]+", expr):                          # x and / : only checked
        try:
            res = eval(compile(expr, "<calc>", "eval"), {"__builtins__": {}}, {})
            got = _num(right)
            if got is not None and res and abs(res - got) / abs(res) > 0.01:
                note += f" - check: the formula gives {res:.3f}"
        except Exception:
            pass
    return value, calc, note


def _num(text):
    m = re.search(r"-?\d+(?:\.\d+)?", str(text or ""))
    return float(m.group()) if m else None


def guided_extract(searcher, llm, items, min_conf=0.8, batch=10, neighbours=True, max_sources=160,
                   progress=None, log=print):
    """
    items: from read_reference (only those with reference pages are read here)
    returns {item id: {"values": [...], "pages_read": [...], "note": str}}
    Parameters on the same page(s) are read in ONE call, whatever their stage: the LLM then sees
    e.g. Co-sift II and Co-sift III side by side and keeps their values apart.
    """
    reader = PageReader(searcher, llm, min_conf, max_sources, log)
    groups = defaultdict(list)
    for it in items:
        if it.get("pages"):
            groups[tuple(sorted(it["pages"]))].append(it)
    jobs = [(pages, part) for pages, lst in groups.items()
            for part in (lst[i:i + batch] for i in range(0, len(lst), batch))]
    out = {}
    for k, (pages, part) in enumerate(jobs, start=1):
        if progress:
            progress(k, len(jobs), f"pages {', '.join(map(str, pages))}: "
                                   + ", ".join(it["term"] for it in part)[:120])
        got = reader.read(part, list(pages))
        for it in part:
            out[it["id"]] = {"values": got.get(it["id"], []), "pages_read": list(pages), "note": ""}

    if neighbours:                                     # nothing on the reference pages: the pages around them
        missing = defaultdict(list)
        for it in items:
            if it["id"] in out and not out[it["id"]]["values"] and not it.get("calculated"):
                ref = set(it["pages"])
                near = tuple(sorted({p + d for p in ref for d in (-1, 1) if p + d > 0} - ref))
                if near:
                    missing[(near, it.get("stage") or "")].append(it)
        jobs = [(pages, lst[i:i + batch]) for (pages, _), lst in missing.items() for i in range(0, len(lst), batch)]
        for k, (pages, part) in enumerate(jobs, start=1):
            if progress:
                progress(k, len(jobs), "not on the reference page - reading pages "
                                       + ", ".join(map(str, pages)))
            got = reader.read(part, list(pages))
            for it in part:
                vals = got.get(it["id"], [])
                for v in vals:
                    v["status"] = "needs_review"
                    v["note"] = "; ".join(filter(None, [v.get("note"), "not on the reference page "
                                                        + ", ".join(map(str, it["pages"]))]))
                out[it["id"]]["values"] = vals
                out[it["id"]]["pages_read"] += list(pages)
    for it in items:
        o = out.get(it["id"])
        if o is not None and not o["values"]:
            o["note"] = ("not found on the reference page(s)" if it.get("calculated") or not neighbours
                         else "not found on the reference page(s) or the pages next to them")
    return out
