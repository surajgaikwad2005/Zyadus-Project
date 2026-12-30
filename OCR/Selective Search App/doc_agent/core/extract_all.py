"""
core/extract_all.py - EVERY value of a parameter from the whole document, with page
and evidence. Works for any scanned PDF (printed + handwritten), any parameter list.

Per parameter:
  1. EXPAND  (small LLM call, cached) other ways the parameter may be written:
             "sucrose net weight" -> "sucrose net wt", "qty dispensed sucrose", ...
             + your own synonyms from config.ini [synonyms]
  2. FIND    (no LLM) candidate places - nothing is cut here:
             a. KEY words: every text with the rare word(s) of the parameter ("sucrose")
             b. KEYWORD search (BM25 + coverage) for every wording
             c. MEANING search (embeddings) for every wording - finds different words
             d. next table rows (TOTAL rows, tables continued on the next page)
             + for each place: the text on the same line (value next to a label)
             identical text on many pages (page headers) = ONE place
  3. FILTER  (no LLM) the reranker scores each place against the parameter; places
             below [extract] rerank_min are dropped - strong keyword hits are always kept
  4. READ    (LLM) only the kept places, in batches: the LLM copies every value
  5. CHECK   (no LLM) the value must be written in that place; page, handwriting and
             OCR confidence come from the document
"""
import json
import re
from pathlib import Path

from core.answer import _source_text, check_occurrence
from core.index import following_rows
from core.refsearch import expand_terms
from core.tracing import note, traced

# ------------------------------------------------------------------ 1. expand
EXPAND_PROMPT = """You help search scanned documents (forms, records, reports; printed and handwritten).
For each PARAMETER, list how it may be WRITTEN in such a document: labels, column headers,
abbreviations and short forms (e.g. "net weight" -> "net wt", "nett wt.", "qty dispensed").
Keep the item it belongs to in each wording (e.g. keep "sucrose" in "sucrose net weight").
Give 3-8 short wordings per parameter (2-6 words each), no explanations.
Also give "item": the material/equipment/thing the value belongs to, or null if none
(e.g. "sucrose" for "sucrose net weight", null for "batch number").
Return ONLY JSON: {"P1": {"wordings": ["...", "..."], "item": "..."}, "P2": {...}}"""


@traced("expand_parameters", as_type="chain")
def expand_parameters(llm, params, cache_file, batch=10, log=print):
    """{parameter: {"wordings": [...], "item": str|None}} - asked once, then cached."""
    cache_file = Path(cache_file)
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    key = lambda p: f"{llm.model}|{p.lower()}"
    todo = [p for p in dict.fromkeys(params) if key(p) not in cache]
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        user = "PARAMETERS\n" + "\n".join(f"P{k} | {p}" for k, p in enumerate(part, start=1))
        data, usage = llm.chat_json(EXPAND_PROMPT, user, name="expand")
        log(f"  wordings for {len(part)} parameter(s): {usage['input']} in / {usage['output']} out tokens")
        for k, p in enumerate(part, start=1):
            got = data.get(f"P{k}") or {}
            words = [str(w).strip() for w in (got.get("wordings") or []) if str(w).strip()][:8]
            item = got.get("item")
            cache[key(p)] = {"wordings": words, "item": str(item).strip() if item else None}
    if todo:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
    return {p: cache.get(key(p), {"wordings": [], "item": None}) for p in params}


# ------------------------------------------------------------------ 2. find
def key_words(searcher, text, max_share=0.03):
    """Words of the text that are RARE in this document (e.g. 'sucrose'), not 'net'/'weight'."""
    n = max(len(searcher.records), 1)
    out = []
    for w in dict.fromkeys(searcher._tok(text)):
        if len(w) < 3 or w.isdigit():
            continue
        df = sum(1 for ts in searcher.token_sets if searcher._variants(w) & ts)
        if 0 < df <= max_share * n:
            out.append(w)
    return out


def find_candidates(searcher, wordings, item=None, vectors=None, s=None):
    """
    All places that may hold the value.
    returns (groups, info): groups = [{"rec", "same", "pages", "kw", "sim"}]
    """
    s = s or {}
    kw = {}                                                    # record id -> best keyword score
    keys = key_words(searcher, " ".join([wordings[0], item or ""]), s.get("key_share", 0.03))
    if keys:                                                   # a. key words
        kvars = [searcher._variants(k) for k in keys]
        for i, ts in enumerate(searcher.token_sets):
            r = searcher.records[i]
            if not r.get("in_table") and not r.get("mark") and any(v & ts for v in kvars):
                kw[i] = max(kw.get(i, 0.0), 0.3)
    for w in wordings:                                         # b. keyword search
        for h in searcher.search(w, top_k=None, min_score=s.get("min_score", 0.25),
                                 penalize_boilerplate=False, phrase_bonus=0.15):
            kw[h["id"]] = max(kw.get(h["id"], 0.0), h["score"])
    sim = vectors.search(wordings, s.get("sem_min", 0.45), s.get("sem_top", 50)) if vectors else {}

    ids = sorted(set(kw) | set(sim))                           # d. following rows
    extra = [r["id"] for i in ids for r in following_rows(searcher, searcher.records[i],
                                                           s.get("neighbor_rows", 2))]
    groups = {}
    for i in list(dict.fromkeys(ids + extra)):
        r = searcher.records[i]
        same = searcher.same_line(r)
        text = _source_text(r, same)
        key = re.sub(r"\s+", " ", re.sub(r"^p\.\d+\s*\S*\s*", "", text).lower()).strip()
        g = groups.setdefault(key, {"rec": r, "same": same, "pages": [], "kw": 0.0, "sim": 0.0})
        if r["page"] not in g["pages"]:
            g["pages"].append(r["page"])
        g["kw"] = max(g["kw"], kw.get(i, 0.0))
        g["sim"] = max(g["sim"], sim.get(i, 0.0))
    out = sorted(groups.values(), key=lambda g: (g["rec"]["page"] or 0, g["rec"]["id"]))
    return out, {"keys": keys, "keyword": len(kw), "meaning": len(sim), "found": len(out)}


# ------------------------------------------------------------------ 3. filter
def filter_candidates(reranker, question, groups, s=None):
    """Keep places the reranker finds relevant; strong keyword hits are always kept."""
    s = s or {}
    if reranker is None or not groups:
        return groups
    texts = [re.sub(r"^p\.\d+\s*\S*\s*", "", _source_text(g["rec"], g["same"])) for g in groups]
    for g, sc in zip(groups, reranker.score(question, texts)):
        g["rerank"] = sc
    keep_kw, rmin = s.get("keep_keyword", 0.6), s.get("rerank_min", 0.05)
    kept = [g for g in groups if g["rerank"] >= rmin or g["kw"] >= keep_kw]
    best = sorted(groups, key=lambda g: -g["rerank"])[:s.get("min_keep", 5)]
    for g in best:                                             # never send nothing
        if g not in kept:
            kept.append(g)
    return sorted(kept, key=lambda g: (g["rec"]["page"] or 0, g["rec"]["id"]))


# ------------------------------------------------------------------ 4. read + 5. check
READ_PROMPT = """You read OCR text from a scanned document and pull out the values of ONE parameter.
Each SOURCE is a place in the document. Table rows are shown as  column header=cell value  pairs;
"label : value" are form fields; * marks handwritten text; [x] is a ticked checkbox, [ ] not ticked;
"|| same line:" is other text on the same line of the page (often the handwritten value next to
a printed label).

The parameter may be worded differently in the document: decide by MEANING.
Example: "sucrose net weight" is answered by "Sucrose ... Net Wt.=12.540", "Qty dispensed (Net): 12.540"
or a row "Sucrose | 12.540 kg" under a net-weight column.

List EVERY source that holds a value of the parameter - totals and single entries (lots,
containers, stages) alike; use "where" to say which one it is.
For each value give:
- "source": the source id, e.g. "S4"
- "value": copied EXACTLY as written (same digits/decimals/letters). Never round, convert or calculate.
- "unit": the unit if written in the source or its header, else null
- "label": the label or column header the value is under (max 6 words)
- "where": 2-6 words: what this value is, e.g. "total", "container 3", "Co-sifting II", "dispensing report"
Do NOT list values of a different item (e.g. another material) or a different quantity
Keep the answer compact: one short object per value, no explanations.
(e.g. gross or tare weight when net weight is asked), and do not list a label without a value.
If no source holds a value, return {"values": []}.
Return ONLY JSON: {"values": [{"source": "S1", "value": "12.540", "unit": "kg", "label": "Net Wt.", "where": "total"}]}"""


def _ask(llm, question, part, log, depth=0):
    """
    One LLM call for a batch of places -> (list of value dicts, {source id: group}).
    If the answer is not valid JSON (usually cut off because it was too long), the batch
    is split in two and each half is asked again - nothing is skipped, nothing crashes.
    """
    sid = {f"S{k}": g for k, g in enumerate(part, start=1)}
    lines = []
    for s_id, g in sid.items():
        pages = g["pages"]
        where = f"p.{pages[0]}" + (f" (+{len(pages) - 1} more pages)" if len(pages) > 1 else "")
        lines.append(f"{s_id} | " + re.sub(r"^p\.\d+", where, _source_text(g["rec"], g["same"])))
    user = f"PARAMETER: {question}\n\nSOURCES\n" + "\n".join(lines)
    try:
        data, usage = llm.chat_json(READ_PROMPT, user, name="read_values")
    except (ValueError, json.JSONDecodeError) as e:           # bad / cut-off JSON
        if len(part) > 1 and depth < 6:
            half = len(part) // 2
            log(f"  {'  ' * depth}answer for {len(part)} places was not valid JSON "
                f"(too long?) - asking again in two halves")
            v1, s1 = _ask(llm, question, part[:half], log, depth + 1)
            v2, s2 = _ask(llm, question, part[half:], log, depth + 1)
            return v1 + v2, {**s1, **s2}
        page = part[0]["rec"]["page"]
        log(f"  {'  ' * depth}could not read the answer for the place on p.{page} - skipped ({e})")
        return [], {}
    log(f"  {'  ' * depth}read {len(part)} place(s): {usage['input']} in / {usage['output']} out tokens")
    # give every value a unique key -> its group, so split halves never mix up S1, S2 ...
    out, groups = [], {}
    for v in data.get("values") or []:
        if isinstance(v, dict):
            g = sid.get(str(v.get("source") or "").strip())
            key = f"{depth}-{id(g)}" if g else ""
            if g:
                groups[key] = g
            out.append({**v, "source": key})
    return out, groups


def read_values(searcher, llm, question, groups, per_call=15, min_conf=0.8, log=print):
    values, seen = [], set()
    for start in range(0, len(groups), per_call):
        part = groups[start:start + per_call]
        found, by_key = _ask(llm, question, part, log)
        cands = [(g["rec"], g["same"]) for g in part]
        for v in found:
            g = by_key.get(v["source"])
            occ = check_occurrence(searcher, question, v, g["rec"] if g else None,
                                   g["same"] if g else [], cands, min_conf)
            if occ is None or occ["page"] is None:
                continue
            holder = next((x for x in part if x["rec"]["page"] == occ["page"] and
                           _source_text(x["rec"], x["same"])[:400] == occ["source_text"]), g)
            pages = sorted(holder["pages"]) if holder else [occ["page"]]
            vkey = re.sub(r"[\s,]", "", occ["value"].lower())
            if all((vkey, p) in seen for p in pages):          # same value, same page: once
                continue
            seen.update((vkey, p) for p in pages)
            occ["pages"] = pages
            values.append(occ)
    values.sort(key=lambda o: (o["pages"][0], o["value"]))
    return values

@traced("extract_parameter", as_type="chain")
def extract_all(searcher, llm, question, expansion=None, synonyms=None, vectors=None,
                reranker=None, settings=None, log=print):
    """
    returns {"question", "values": [...], "wordings", "found", "sent", "keys"}
      each value: value, unit, pages, label, where, source_text, handwritten, confidence,
                  status ("found" | "needs_review"), note
    """
    s = settings or {}
    expansion = expansion or {}
    wordings = list(dict.fromkeys([question] + expand_terms(question, synonyms or {})[1:]
                                  + expansion.get("wordings", [])))
    groups, info = find_candidates(searcher, wordings, expansion.get("item"), vectors, s)
    kept = filter_candidates(reranker, question, groups, s)
    log(f"  {info['found']} place(s) found (keyword {info['keyword']}, meaning {info['meaning']})"
        f" -> {len(kept)} sent to the LLM")
    values = read_values(searcher, llm, question, kept, s.get("per_call", 15),
                         s.get("min_conf", 0.8), log) if kept else []
    note(metadata={"found": info["found"], "sent": len(kept), "values": len(values)})
    return {"question": question, "values": values, "wordings": wordings,
            "found": info["found"], "sent": len(kept), "keys": info["keys"]}
