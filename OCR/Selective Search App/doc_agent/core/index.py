"""
core/index.py - the SEARCH INDEX: "selective Ctrl+F" for the scanned document.

Every table ROW, every text LINE and every KEY-VALUE PAIR that Azure found becomes
one record:
  {kind, page, seg, sub, section, text, cells, handwritten, conf, polygon}
    kind     : "row" | "line" | "pair" ("Batch No. : ZE40012", from Azure keyValuePairs)
    checkboxes (selection marks) are shown as  [x]  ticked  /  [ ]  not ticked
    seg/sub  : top-level segment / child segment from the document map
    section  : nearest section heading above it (e.g. "5.7.3 CO-SIFTING-III")
    cells    : for table rows - each cell with its column header,
               handwritten flag and OCR confidence (used by Step 6 to read values)

Search = keyword score (BM25: rare words count more) + fuzzy score (survives
OCR typos), limited to chosen segments/pages, boilerplate scored low.
No LLM.
"""
import bisect
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from rank_bm25 import BM25Okapi           # pip install rank_bm25
from rapidfuzz import fuzz                # pip install rapidfuzz


# ----------------------------------------------------------------- helpers
def _overlaps(spans, sorted_spans, starts):
    """
    True if any span in `spans` overlaps a handwritten span.
    Handwritten spans don't overlap each other, so for a span [a, b) we only
    need the last handwritten span that starts before b.
    """
    for s in spans or []:
        a, b = s["offset"], s["offset"] + s["length"]
        i = bisect.bisect_left(starts, b) - 1
        if i >= 0 and sorted_spans[i]["offset"] + sorted_spans[i]["length"] > a:
            return True
    return False


def _poly_y(poly):
    ys = (poly or [])[1::2]
    return min(ys) if ys else 0.0


def _region(obj):
    regions = obj.get("boundingRegions") or []
    if not regions:
        return None, []
    return regions[0]["pageNumber"], regions[0].get("polygon") or []


def _norm(text):
    t = re.sub(r"\d+", "#", (text or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z# ]+", " ", t)).strip()


def _marks(text):
    """Azure writes checkboxes as :selected: / :unselected: - make them readable."""
    return (text or "").replace(":unselected:", "[ ]").replace(":selected:", "[x]").strip()


def _rect(*polys):
    """One rectangle polygon around several polygons."""
    xs = [v for p in polys for v in (p or [])[0::2]]
    ys = [v for p in polys for v in (p or [])[1::2]]
    if not xs:
        return []
    return [min(xs), min(ys), max(xs), min(ys), max(xs), max(ys), min(xs), max(ys)]


class _WordConf:
    """OCR confidence of the words inside given spans."""

    def __init__(self, result):
        words = [w for p in result.get("pages") or [] for w in p.get("words") or [] if w.get("span")]
        words.sort(key=lambda w: w["span"]["offset"])
        self.offsets = [w["span"]["offset"] for w in words]
        self.conf = [w.get("confidence") or 0.0 for w in words]
        self.text = [w.get("content") or "" for w in words]

    def _range(self, spans):
        for s in spans or []:
            i = bisect.bisect_left(self.offsets, s["offset"])
            j = bisect.bisect_left(self.offsets, s["offset"] + s["length"])
            yield from range(i, j)

    def of(self, spans):
        """Average over the words (the confidence of a whole cell / line)."""
        vals = [self.conf[k] for k in self._range(spans)]
        return round(sum(vals) / len(vals), 3) if vals else None

    def words(self, spans):
        """[[word, confidence], ...] in reading order - lets a value get the confidence of ITS words only."""
        return [[self.text[k], round(self.conf[k], 3)] for k in self._range(spans)]


# ----------------------------------------------------------------- build
def _segment_lookup(doc_map):
    """page -> top-level id, page -> deepest child id, page -> segment names."""
    top, sub, names = {}, {}, {}

    def walk(node, root):
        a, b = node["pages"]
        for p in range(a, b + 1):
            if root is None:
                top[p] = node["id"]
            else:
                sub[p] = node["id"]            # deeper nodes overwrite = deepest wins
            names[p] = (names.get(p, "") + " " + node.get("name", "")).strip()
        for c in node["children"]:
            walk(c, root or node["id"])

    for n in doc_map["segments"]:
        walk(n, None)
    return top, sub, names


def build_index(result, doc_map, boilerplate_share=0.2):
    hw = sorted((s for st in result.get("styles") or [] if st.get("isHandwritten")
                 for s in st.get("spans") or []), key=lambda s: s["offset"])
    hw_starts = [s["offset"] for s in hw]
    wc = _WordConf(result)
    seg_top, seg_sub, seg_names = _segment_lookup(doc_map)

    records = []

    # 1) table rows ------------------------------------------------------
    for ti, table in enumerate(result.get("tables") or []):
        headers = {}
        rows = defaultdict(list)
        for c in table.get("cells") or []:
            page, poly = _region(c)
            cell = {
                "col": c.get("columnIndex", 0),
                "col_span": c.get("columnSpan", 1) or 1,
                "kind": c.get("kind") or "content",
                "text": _marks(c.get("content")),
                "handwritten": _overlaps(c.get("spans"), hw, hw_starts),
                "conf": wc.of(c.get("spans")),
                "words": wc.words(c.get("spans")),
                "page": page,
                "polygon": poly,
            }
            rows[c.get("rowIndex", 0)].append(cell)
            if cell["kind"] == "columnHeader" and cell["text"]:
                for k in range(cell["col"], cell["col"] + cell["col_span"]):
                    headers[k] = (headers.get(k, "") + " " + cell["text"]).strip()
        for r, cells in sorted(rows.items()):
            cells.sort(key=lambda c: c["col"])
            for c in cells:
                c["header"] = headers.get(c["col"], "")
            text = " | ".join(c["text"] for c in cells if c["text"])
            if not text:
                continue
            page = next((c["page"] for c in cells if c["page"]), None)
            records.append({
                "kind": "row", "page": page, "table": ti, "row": r, "text": text,
                "y": min((_poly_y(c["polygon"]) for c in cells if c["polygon"]), default=0.0),
                "cells": cells,
                "handwritten": any(c["handwritten"] for c in cells),
                "conf": min((c["conf"] for c in cells if c["conf"] is not None), default=None),
            })

    # 2) lines -------------------------------------------------------------
    # A line inside a table cell is already part of its table row: mark it so the
    # search can skip it (no duplicate sources), but keep it for same-line context.
    cell_spans = sorted((s for t in result.get("tables") or [] for c in t.get("cells") or []
                         for s in c.get("spans") or []), key=lambda s: s["offset"])
    cell_starts = [s["offset"] for s in cell_spans]
    for p in result.get("pages") or []:
        for ln in p.get("lines") or []:
            text = _marks(ln.get("content"))
            if not text:
                continue
            records.append({
                "kind": "line", "page": p["pageNumber"], "text": text,
                "y": _poly_y(ln.get("polygon")), "polygon": ln.get("polygon") or [],
                "handwritten": _overlaps(ln.get("spans"), hw, hw_starts),
                "conf": wc.of(ln.get("spans")),
                "words": wc.words(ln.get("spans")),
                "in_table": _overlaps(ln.get("spans"), cell_spans, cell_starts),
            })

        # checkboxes outside tables: a short "line" [x] / [ ] at their position, so they
        # appear in the same-line context of their label ("Line clearance done  [x] Yes")
        for m in p.get("selectionMarks") or []:
            if _overlaps([m["span"]] if m.get("span") else [], cell_spans, cell_starts):
                continue                                   # inside a table cell: already in the row
            records.append({
                "kind": "line", "page": p["pageNumber"],
                "text": "[x]" if m.get("state") == "selected" else "[ ]",
                "y": _poly_y(m.get("polygon")), "polygon": m.get("polygon") or [],
                "handwritten": False, "conf": m.get("confidence"), "in_table": False, "mark": True,
            })

    # 2b) key-value pairs (Azure feature "keyValuePairs"): label -> value, already linked
    for kv in result.get("keyValuePairs") or []:
        key, val = kv.get("key") or {}, kv.get("value") or {}
        k_text, v_text = _marks(key.get("content")), _marks(val.get("content"))
        if not k_text or not v_text:
            continue                                       # a label without a value
        k_page, k_poly = _region(key)
        v_page, v_poly = _region(val)
        page = k_page or v_page
        records.append({
            "kind": "pair", "page": page, "text": f"{k_text} : {v_text}",
            "key": k_text, "value": v_text,
            "y": _poly_y(k_poly or v_poly),
            "polygon": _rect(k_poly, v_poly if v_page == page else []),
            "handwritten": _overlaps(val.get("spans"), hw, hw_starts),
            "conf": wc.of(val.get("spans")),
            "words": wc.words(val.get("spans")),
            "pair_conf": kv.get("confidence"),
        })

    # 3) boilerplate: same normalised line on many pages --------------------
    pages_of = defaultdict(set)
    for rec in records:
        if rec["kind"] == "line":
            pages_of[_norm(rec["text"])].add(rec["page"])
    n_pages = len(result.get("pages") or []) or 1
    limit = max(3, boilerplate_share * n_pages)

    # 4) section headings: nearest heading above, inside the same segment ----
    headings = defaultdict(list)                      # top segment -> [(page, y, text)]
    for para in result.get("paragraphs") or []:
        if para.get("role") == "sectionHeading":
            page, poly = _region(para)
            if page:
                headings[seg_top.get(page)].append((page, _poly_y(poly), para["content"].strip()))
    for lst in headings.values():
        lst.sort()

    for i, rec in enumerate(records):
        rec["id"] = i
        rec["seg"] = seg_top.get(rec["page"])
        rec["sub"] = seg_sub.get(rec["page"])
        rec["seg_name"] = seg_names.get(rec["page"], "")
        rec["boilerplate"] = rec["kind"] == "line" and len(pages_of[_norm(rec["text"])]) >= limit
        lst = headings.get(rec["seg"], [])
        k = bisect.bisect_right(lst, (rec["page"], rec["y"] + 1e-6, "\uffff")) - 1
        rec["section"] = lst[k][2] if k >= 0 else ""
    return records


def save_index(records, path):
    Path(path).write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")


def load_index(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ----------------------------------------------------------------- search
# "no" is NOT ignored: it is half of every "Batch No." / "Process Order No." label
_STOP = {"the", "of", "and", "for", "to", "in", "on", "at", "by", "a", "an", "is", "calculated"}


class Searcher:
    """
    Score of a record for a query =
        0.45 * keyword score (BM25, normalised; rare words count more)
      + 0.55 * COVERAGE: share of the query words found in the record, each word
               weighted by its RARITY in this document (IDF): rare words like
               "assay" or "potency" decide; common words like "no" count little.
               (a word also counts if it matches with a small OCR typo)
    plus:
      * codes in the query (words with letters AND digits, e.g. "A2283") must be
        in the record - otherwise the score is cut hard (they identify the row)
      * stage/context words (e.g. "Co-sift III") give a small bonus when they
        match the record's section or segment name - they are NOT required
      * table rows are searched together with their COLUMN HEADERS, so the row
        "Fosfomycin ... 20.000" knows it sits under "Quantity Dispensed (Net Wt.)"
      * boilerplate lines (repeated on many pages) are scored low
    """

    def __init__(self, records, abbreviations=None):
        self.records = records
        self.abbr = {k.lower(): v.lower() for k, v in (abbreviations or {}).items()}
        self.tokens = []
        for r in records:
            text = r["text"]
            if r["kind"] == "row":                      # add the column headers
                text += " " + " ".join({c.get("header", "") for c in r.get("cells", [])})
            self.tokens.append(self._tok(text))
        self.token_sets = [set(t) for t in self.tokens]
        self.context_sets = [set(self._tok(f"{r.get('section', '')} {r.get('seg_name', '')}"))
                             for r in records]
        self.bm25 = BM25Okapi(self.tokens)
        self.vocab = set().union(*self.token_sets) if self.token_sets else set()
        # table position -> record index (for showing the rows after a hit)
        self.row_at = {(r["table"], r["row"]): i for i, r in enumerate(records) if r["kind"] == "row"}
        self.last_row = {}
        for r in records:
            if r["kind"] == "row":
                self.last_row[r["table"]] = max(self.last_row.get(r["table"], 0), r["row"])
        # lines per page with their vertical band, for "same line" context
        self.lines_on_page = defaultdict(list)
        for i, r in enumerate(records):
            if r["kind"] == "line" and r.get("polygon"):
                ys, xs = r["polygon"][1::2], r["polygon"][0::2]
                self.lines_on_page[r["page"]].append((min(ys), max(ys), min(xs), i))

    def band_of(self, rec):
        """(top, bottom) of a record on its page, or None."""
        if rec["kind"] == "row":
            ys = [y for c in rec.get("cells", []) for y in (c.get("polygon") or [])[1::2]]
        else:
            ys = (rec.get("polygon") or [])[1::2]
        return (min(ys), max(ys)) if ys else None

    def same_line(self, rec, max_lines=6):
        """
        Lines on the same page at the same height as the record, left to right.
        On forms the handwritten value is often written NEXT to the printed label,
        outside the table cell - this brings it along with the label.
        """
        band = self.band_of(rec)
        if band is None:
            return []
        top, bottom = band
        tol = 0.15 * (bottom - top) + 0.03
        own = _norm(rec["text"])
        found = []
        for y0, y1, x0, i in self.lines_on_page.get(rec["page"], []):
            centre = (y0 + y1) / 2
            other = self.records[i]
            if i == rec.get("id") or not (top - tol <= centre <= bottom + tol):
                continue
            if _norm(other["text"]) and _norm(other["text"]) in own:     # already in the hit
                continue
            found.append((x0, other))
        found.sort(key=lambda t: t[0])
        return [o for _, o in found[:max_lines]]

    def _tok(self, text):
        words = re.findall(r"[a-z0-9]+", (text or "").lower())
        out = []
        for w in words:
            if w in _STOP:
                continue
            out.append(w)
            if w in self.abbr:                       # "wt" also counts as "weight"
                out.extend(self.abbr[w].split())
        return out

    def _variants(self, word):
        """The word itself + document words that differ by a small OCR typo."""
        if len(word) < 5:
            return {word}
        return {word} | {t for t in self.vocab
                         if abs(len(t) - len(word)) <= 2 and fuzz.ratio(word, t) >= 85}

    def search(self, query, context=None, segments=None, pages=None, top_k=5, kinds=None,
               min_score=0.0, penalize_boilerplate=True, phrase_bonus=0.0):
        """
        query      : what to find, e.g. "Fosfomycin tromethamine net weight"
        context    : optional stage/group, e.g. "Co-sift III" (bonus only, not required)
        segments   : optional segment ids to search in, e.g. ["S7"] ("S3" also covers "S3.4")
        pages      : optional list of page numbers
        top_k      : how many results; None = ALL results above min_score (reference search)
        min_score  : drop results scoring below this
        penalize_boilerplate : False keeps repeated header/footer lines at full score
        phrase_bonus : extra score when the query words appear together, in order
        returns    : records with a 'score' (0..1), best first
        """
        q = list(dict.fromkeys(self._tok(query)))
        if not q:
            return []
        codes = [w for w in q if re.search(r"[a-z]", w) and re.search(r"\d", w)]
        ctx = set(self._tok(context or "")) - set(q)
        variants = {w: self._variants(w) for w in q}
        weight = {w: max(self.bm25.idf.get(w, max(self.bm25.idf.values(), default=1.0)), 0.1) for w in q}
        total_weight = sum(weight.values())
        phrase = " ".join(q)
        bm = self.bm25.get_scores(q)
        top = max(bm) or 1.0
        hits = []
        for i, rec in enumerate(self.records):
            if segments and not any(
                    (rec.get("seg") or "") == s or (rec.get("sub") or "").startswith(s)
                    or (rec.get("seg") or "").startswith(s + ".") for s in segments):
                continue
            if pages and rec["page"] not in pages:
                continue
            if kinds and rec["kind"] not in kinds:
                continue
            if rec.get("in_table") or rec.get("mark"):   # table row searched instead / lone checkbox
                continue
            kw = bm[i] / top
            if kw <= 0.02:
                continue
            ts = self.token_sets[i]
            coverage = sum(weight[w] for w in q if variants[w] & ts) / total_weight
            score = 0.45 * kw + 0.55 * coverage
            if codes and not all(c in ts for c in codes):
                score *= 0.25                          # wrong / missing identifier
            if ctx:
                score += 0.10 * len(ctx & self.context_sets[i]) / len(ctx)
            if phrase_bonus and len(q) > 1 and phrase in " ".join(self.tokens[i]):
                score += phrase_bonus
            if penalize_boilerplate and rec.get("boilerplate"):
                score *= 0.3
            if rec["kind"] == "line":
                score *= 0.9                           # rows carry label + value together
            score = round(min(score, 1.0), 3)
            if score >= min_score:
                hits.append((score, i))
        hits.sort(reverse=True)
        hits = hits[:top_k] if top_k else hits
        return [dict(self.records[i], score=s) for s, i in hits]


def following_rows(searcher, rec, n=2):
    """
    The next n rows after a table-row hit. If the table ends, continue with the
    first rows of the next table on the same or next page (tables split by a
    page break, e.g. ingredient rows on one page and the TOTAL row on the next).
    """
    if rec["kind"] != "row" or n <= 0:
        return []
    out, table, row = [], rec["table"], rec["row"]
    while len(out) < n:
        row += 1
        if row > searcher.last_row.get(table, -1):        # table ended -> next table
            nxt = table + 1
            first = searcher.row_at.get((nxt, 0))
            if first is None:
                first = searcher.row_at.get((nxt, 1))
            if first is None:
                break
            nrec = searcher.records[first]
            if not (0 <= (nrec["page"] or 0) - (rec["page"] or 0) <= 1):
                break
            table, row = nxt, nrec["row"]
        i = searcher.row_at.get((table, row))
        if i is not None:
            out.append(searcher.records[i])
    return out


def hit_line(h, width=140):
    """
    One-line description of a hit (for printing and for the LLM).
    Table rows are shown as  header=value  pairs so the meaning of each cell is clear.
    """
    where = f"p.{h['page']} {h.get('sub') or h.get('seg') or ''}".strip()
    sec = f" [{h['section'][:40]}]" if h.get("section") else ""
    if h["kind"] == "row":
        parts = []
        for c in h.get("cells", []):
            if not c["text"]:
                continue
            hw = "*" if c.get("handwritten") else ""
            parts.append(f"{c['header'][:30]}={c['text']}{hw}" if c.get("header") and c["kind"] != "columnHeader"
                         else f"{c['text']}{hw}")
        body = " | ".join(parts)
    else:
        body = h["text"] + ("*" if h.get("handwritten") else "")
    return f"{where}{sec}: {body[:width]}"
