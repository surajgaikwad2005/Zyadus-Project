"""
core/refsearch.py - REFERENCE SEARCH: find EVERY place a term is mentioned in the
document, scored and sorted. No LLM. Built for recall ("don't miss any"):

  1. ALL results above a low threshold - no top-10 cut
  2. headers/footers are kept (for "batch number" the page header IS a reference);
     identical text on many pages is GROUPED into one result ("pages 1-16")
  3. SYNONYMS from config.ini [synonyms] ("batch number" also searches "batch no",
     "b.no" ...), plus abbreviations and OCR-typo tolerance of the index
  4. PHRASE bonus when the words appear together in order ("batch no" > "no ... batch")
  5. VALUE PROPAGATION: values found next to strong label hits (e.g. ZE40012) are
     searched as well, catching mentions with no label at all (printouts, slips)
"""
import re
from collections import Counter

from rapidfuzz import fuzz

_CODE = re.compile(r"\b(?=[A-Za-z0-9/\-]*\d)[A-Za-z0-9][A-Za-z0-9/\-]{4,}\b")   # has a digit, 5+ chars
_DATE = re.compile(r"^\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}$")


def _alnum(text):
    """'ZE-40012 ' -> 'ze40012' (letters and digits only, lower case)."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


_LOOKALIKE = str.maketrans({"o": "0", "i": "1", "l": "1"})


def _ocr_key(text):
    """OCR look-alikes made equal: 'ZE4OO12' and 'ZE40012' -> 'ze40012'."""
    return _alnum(text).translate(_LOOKALIKE)


def expand_terms(term, synonyms):
    """'batch number' -> ['batch number', 'batch no', 'b.no', ...] using config synonyms."""
    t = term.strip().lower()
    out = [term.strip()]
    for key, alts in synonyms.items():
        group = [key] + alts
        if t in (g.lower() for g in group):
            out += [g for g in group if g.lower() != t]
    return list(dict.fromkeys(out))


def _first_code(text):
    """First code-like value in a text (letters+digits or a long number, not a date)."""
    for m in _CODE.finditer(text or ""):
        v = m.group().strip("-/")
        if len(v) >= 5 and not _DATE.match(v):
            return v
    return None


def _label_end(text, variants):
    """Position right after the first label variant in the text (flexible spaces/dots), or None."""
    for v in sorted(variants, key=len, reverse=True):
        words = [re.escape(w) for w in re.findall(r"[a-z0-9]+", v.lower())]
        if not words:
            continue
        m = re.search(r"\b" + r"[\s.:#\-]*".join(words) + r"\b[\s.:#\-]*", text.lower())
        if m:
            return m.end()
    return None


def _values_after_label(rec, same, variants):
    """
    The VALUE right after a label hit - only the FIRST code after the label, so a
    line like "Batch No.: ZE40012  Process Order No.: 1000234567" gives ZE40012 only.
    Looks in: the rest of the cell/line after the label, the next cell of a row,
    then the same-line text. Only code-like values (letters+digits or long numbers).
    """
    texts = ([c["text"] for c in rec.get("cells", [])] if rec["kind"] == "row" else [rec["text"]])
    for k, text in enumerate(texts):
        end = _label_end(text, variants)
        if end is None:
            continue
        for candidate in [text[end:]] + texts[k + 1:k + 2] + [o["text"] for o in same]:
            v = _first_code(candidate)
            if v:
                return [v]
    return []


def find_references(searcher, term, synonyms=None, min_score=0.25, propagate_values=True,
                    strong_score=0.6, max_values=3):
    """
    Returns (references, info)
      references: list of groups, best first:
        {"score", "match", "matched", "text", "pages", "records", "section", "segment",
         "handwritten", "conf"}
      info: {"searched": [...terms], "values": [...propagated values]}
    """
    variants = expand_terms(term, synonyms or {})
    best = {}                                          # record id -> (score, match, matched term)
    for v in variants:
        for h in searcher.search(v, top_k=None, min_score=min_score,
                                 penalize_boilerplate=False, phrase_bonus=0.15):
            kind = "label" if v == variants[0] else "synonym"
            if h["id"] not in best or h["score"] > best[h["id"]][0]:
                best[h["id"]] = (h["score"], kind, v)

    # value propagation: values next to strong label hits, searched everywhere
    values = []
    if propagate_values:
        counts = Counter()
        for rid, (score, _, _) in best.items():
            if score >= strong_score:
                rec = searcher.records[rid]
                counts.update(_values_after_label(rec, searcher.same_line(rec), variants))
        values = [v for v, _ in counts.most_common(max_values)]
        for val in values:
            vkey, okey = _alnum(val), _ocr_key(val)
            for i, rec in enumerate(searcher.records):
                if rec.get("in_table") or i in best:
                    continue
                if vkey in _alnum(rec["text"]):                       # exact (also ZE40012 in ZE40012ST)
                    best[i] = (0.45, "value", val)
                elif len(okey) >= 6 and (okey in _ocr_key(rec["text"]) or any(
                        abs(len(t) - len(okey)) <= 1 and fuzz.ratio(okey, _ocr_key(t)) >= 88
                        for t in searcher.token_sets[i])):
                    best[i] = (0.35, "value (OCR variant)", val)       # e.g. ZE4OO12

    # group identical text (repeated headers, footers, printout lines) into one result
    groups = {}
    for rid, (score, kind, matched) in best.items():
        rec = searcher.records[rid]
        key = re.sub(r"\s+", " ", rec["text"].strip().lower())
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"score": score, "match": kind, "matched": matched, "text": rec["text"],
                               "pages": [], "records": [], "section": rec.get("section", ""),
                               "segment": rec.get("sub") or rec.get("seg") or "",
                               "seg_name": rec.get("seg_name", ""),
                               "handwritten": bool(rec.get("handwritten")), "conf": rec.get("conf")}
        g["score"] = max(g["score"], score)
        g["records"].append(rec)
        if rec["page"] not in g["pages"]:
            g["pages"].append(rec["page"])
    out = list(groups.values())
    for g in out:
        g["pages"].sort()
        g["same_line"] = " | ".join(o["text"] for o in searcher.same_line(g["records"][0]))
    out.sort(key=lambda g: (-g["score"], g["pages"][0]))
    return out, {"searched": variants, "values": values}


def page_ranges(pages):
    """[1,2,3,5,7,8] -> '1-3, 5, 7-8'"""
    out, start, prev = [], None, None
    for p in pages:
        if start is None:
            start = prev = p
        elif p == prev + 1:
            prev = p
        else:
            out.append(f"{start}-{prev}" if prev != start else f"{start}")
            start = prev = p
    if start is not None:
        out.append(f"{start}-{prev}" if prev != start else f"{start}")
    return ", ".join(out)
