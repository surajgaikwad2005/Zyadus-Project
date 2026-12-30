"""
core/doc_map.py - build the DOCUMENT MAP (an automatic table of contents)
from Azure's result, using only page headers/footers. No LLM.

Ideas (all generic - no document-specific words):
 1. STRIP TEXT  : for every page, take text Azure marked as pageHeader /
                  pageFooter / pageNumber / title, plus lines in the top and
                  bottom band of the page.
 2. COUNTERS    : find "Page X of Y" (tolerating OCR errors like "8f", "off").
 3. ANCHOR VOTES: a counter "X of Y" on PDF page p means "a document of Y
                  pages started at page p-X+1". Many pages vote for the same
                  (start, Y). Misreads give lonely votes and are ignored;
                  pages whose counter is unreadable are still covered.
 4. NESTING     : runs inside runs become children ("Page 1 of 1" forms
                  inside a "Page X of 77" bundle).
 5. LEFTOVERS   : pages with no counter run are grouped by header similarity.
 6. NAMES       : from title/heading lines, skipping boilerplate lines that
                  repeat on many pages (company name, "PRINTED BY ...").
"""
import re
from collections import Counter, defaultdict

# ---------------------------------------------------------------- helpers
_DIGITS = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})
_NUM = r"([0-9IlO|]{1,3})"
# "Page 12 of 16", "Page No: 1 of 2", "Page 10 8f 77", "Page 19 off77", "1 of 2"
_COUNTER_PATTERNS = [
    re.compile(r"page\s*(?:no\.?\s*[:\-]?\s*)?" + _NUM + r"\s*(?:o|0|8)?\s*f+\s*" + _NUM, re.I),
    re.compile(r"(?<![\w/.])" + r"([0-9]{1,3})\s+of\s+([0-9]{1,3})" + r"(?![\w/.])", re.I),
]


def _to_int(s):
    s = s.translate(_DIGITS)
    return int(s) if s.isdigit() else None


def find_counters(text):
    """All plausible (x, y) page counters in a text."""
    found = set()
    for pat in _COUNTER_PATTERNS:
        for a, b in pat.findall(text or ""):
            x, y = _to_int(a), _to_int(b)
            if x and y and 1 <= x <= y <= 999:
                found.add((x, y))
    return found


def _norm_line(text):
    """'PRINTED BY: A 20/06/2024 Page 3 of 16' -> 'printed by a #/#/# page # of #'"""
    t = re.sub(r"\d+", "#", (text or "").lower())
    t = re.sub(r"[^a-z# ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _tokens(text):
    return {w for w in _norm_line(text).split() if len(w) > 2 and w != "#"}


def _page_of(obj):
    regions = obj.get("boundingRegions") or []
    return regions[0]["pageNumber"] if regions else None


def _line_y(line):
    poly = line.get("polygon") or []
    ys = poly[1::2]
    return sum(ys) / len(ys) if ys else None


# ---------------------------------------------------------------- 1. strips
def page_strips(result, band=0.12):
    """
    {page: {"top": [lines], "bottom": [lines], "titles": [..], "headings": [..],
            "words": n, "angle": a}}
    """
    pages = {}
    for p in result.get("pages") or []:
        pno, h = p["pageNumber"], p.get("height") or 0
        top, bottom = [], []
        for ln in p.get("lines") or []:
            y = _line_y(ln)
            if y is None or not h:
                continue
            if y < band * h:
                top.append(ln["content"])
            elif y > (1 - band) * h:
                bottom.append(ln["content"])
        pages[pno] = {"top": top, "bottom": bottom, "titles": [], "headings": [],
                      "words": len(p.get("words") or []), "angle": p.get("angle") or 0}

    for para in result.get("paragraphs") or []:
        pno, role = _page_of(para), para.get("role")
        if pno not in pages or not role:
            continue
        if role == "pageHeader":
            pages[pno]["top"].append(para["content"])
        elif role in ("pageFooter", "pageNumber"):
            pages[pno]["bottom"].append(para["content"])
        elif role == "title":
            pages[pno]["titles"].append(para["content"])
        elif role == "sectionHeading":
            pages[pno]["headings"].append(para["content"])
    return pages


# ---------------------------------------------------------------- 2+3. runs
def counter_runs(strips, n_pages, min_votes=2, min_share=0.10):
    """
    Vote (start, total) from every counter; return accepted runs.
    A run needs at least `min_votes` voting pages AND at least `min_share` of
    its length (a 77-page bundle needs 8 votes) - so two pages that happen to
    misread "77" as "97" cannot create a fake 97-page document.
    """
    votes = defaultdict(set)                       # (start, total) -> pages voting
    for pno, s in strips.items():
        text = " \n ".join(s["top"] + s["bottom"])
        for x, y in find_counters(text):
            start = pno - x + 1
            if start >= 1:
                votes[(start, y)].add(pno)

    runs = []
    for (start, total), voters in votes.items():
        end = min(start + total - 1, n_pages)
        need = 1 if total == 1 else max(min(min_votes, total), round(min_share * total))
        if len(voters) >= need and end >= start:
            runs.append({"start": start, "end": end, "total": total,
                         "votes": len(voters), "voters": sorted(voters)})

    # strongest first; keep runs that are disjoint or fully nested with kept ones
    runs.sort(key=lambda r: (-r["votes"], -(r["end"] - r["start"])))
    kept = []
    for r in runs:
        ok = True
        for k in kept:
            disjoint = r["end"] < k["start"] or r["start"] > k["end"]
            inside = k["start"] <= r["start"] and r["end"] <= k["end"]
            around = r["start"] <= k["start"] and k["end"] <= r["end"]
            if not (disjoint or inside or around):
                ok = False
                break
        if ok:
            kept.append(r)
    return kept


# ---------------------------------------------------------------- 6. names
def _line_pages(strips):
    """normalised header/footer/title line -> set of pages it appears on."""
    where = defaultdict(set)
    for pno, s in strips.items():
        for t in s["top"] + s["bottom"] + s["titles"]:
            where[_norm_line(t)].add(pno)
    return where


def _boilerplate(strips, share=0.25):
    """Normalised lines that appear on more than `share` of all pages."""
    limit = max(3, share * len(strips))
    return {line for line, pages in _line_pages(strips).items() if len(pages) >= limit}


def _segment_name(strips, pages, line_pages, share=0.25):
    """
    Best title-like line on the segment's first page. A line is skipped as
    boilerplate only if it repeats on many pages OUTSIDE this segment
    (a report's own title repeating on each of its pages is fine).
    """
    limit = max(3, share * len(strips))
    inside = set(pages)
    first = strips.get(pages[0], {})
    candidates = ([(t, 3) for t in first.get("titles", [])] +
                  [(t, 2) for t in first.get("headings", [])] +
                  [(t, 0) for t in first.get("top", [])])
    best, best_score = None, -1.0
    for text, bonus in candidates:
        norm = _norm_line(text)
        if not norm or len(line_pages.get(norm, set()) - inside) >= limit:
            continue
        if find_counters(text) and len(_tokens(text)) <= 3:      # just "Page 1 of 3"
            continue
        letters = [c for c in text if c.isalpha()]
        if len(letters) < 8 or len(_tokens(text)) < 2:
            continue
        words = re.findall(r"[A-Za-z]+", text)
        real = sum(len(w) >= 4 for w in words) / len(words)        # real words, not OCR noise
        upper = sum(c.isupper() for c in letters) / len(letters)  # titles are often CAPITALS
        digits = sum(c.isdigit() for c in text) / len(text)
        junk = sum(not (c.isalnum() or c in " -/&().:") for c in text) / len(text)
        score = (bonus + 1.5 * real + 0.5 * upper - 2 * digits - 3 * junk
                 - (0.5 if "," in text else 0))                    # addresses have commas
        if score > best_score:
            best, best_score = text, score
    return re.sub(r"\s+", " ", best).strip()[:90] if best else f"Untitled (p.{pages[0]})"


# ---------------------------------------------------------------- 5. leftovers
def _group_by_similarity(pages, strips, boiler, threshold=0.4, min_words=25):
    groups, current, prev_tokens = [], [], None
    for pno in pages:
        s = strips[pno]
        toks = set()
        for t in s["top"] + s["titles"]:
            if _norm_line(t) not in boiler:
                toks |= _tokens(t)
        sparse = s["words"] < min_words or abs(abs(s["angle"]) - 90) < 10   # blank/photo page
        similar = (toks and prev_tokens and
                   len(toks & prev_tokens) / len(toks | prev_tokens) >= threshold)
        if current and (sparse or similar):          # same document continues
            current.append(pno)
        else:
            if current:
                groups.append(current)
            current = [pno]
        if toks and not sparse:
            prev_tokens = toks
    if current:
        groups.append(current)
    return groups


# ---------------------------------------------------------------- build map
def build_map(result, band=0.12, min_share=0.10, similarity=0.4):
    strips = page_strips(result, band=band)
    n_pages = max(strips) if strips else 0
    boiler = _boilerplate(strips)
    line_pages = _line_pages(strips)
    runs = counter_runs(strips, n_pages, min_share=min_share)

    # nest runs: parent = smallest kept run that contains it
    runs.sort(key=lambda r: (r["start"], -(r["end"] - r["start"])))
    nodes = []
    for r in runs:
        node = {"pages": [r["start"], r["end"]], "source": f"counter 'of {r['total']}'",
                "votes": r["votes"], "children": []}
        node["name"] = _segment_name(strips, list(range(r["start"], r["end"] + 1)), line_pages)
        nodes.append(node)

    def contains(a, b):
        return a is not b and a["pages"][0] <= b["pages"][0] and b["pages"][1] <= a["pages"][1]

    top_level = []
    for n in nodes:
        parents = [p for p in nodes if contains(p, n)]
        if parents:
            min(parents, key=lambda p: p["pages"][1] - p["pages"][0])["children"].append(n)
        else:
            top_level.append(n)

    covered = {p for n in top_level for p in range(n["pages"][0], n["pages"][1] + 1)}
    leftovers = [p for p in sorted(strips) if p not in covered]
    # split leftovers into consecutive blocks first, then by similarity
    blocks, block = [], []
    for p in leftovers:
        if block and p != block[-1] + 1:
            blocks.append(block)
            block = []
        block.append(p)
    if block:
        blocks.append(block)
    for b in blocks:
        for g in _group_by_similarity(b, strips, boiler, threshold=similarity):
            top_level.append({"pages": [g[0], g[-1]], "source": "header similarity",
                              "votes": 0, "children": [],
                              "name": _segment_name(strips, g, line_pages)})

    top_level.sort(key=lambda n: n["pages"][0])

    # sections (headings) inside each top-level segment, ids for later steps
    def finish(node, prefix):
        node["id"] = prefix
        a, b = node["pages"]
        node["sections"] = [{"page": p, "title": h} for p in range(a, b + 1)
                            for h in strips.get(p, {}).get("headings", [])]
        for i, child in enumerate(sorted(node["children"], key=lambda c: c["pages"][0]), 1):
            finish(child, f"{prefix}.{i}")
        node["children"].sort(key=lambda c: c["pages"][0])

    for i, node in enumerate(top_level, 1):
        finish(node, f"S{i}")
    return {"pages": n_pages, "segments": top_level}


def print_map(doc_map, show_sections=3):
    def show(node, depth):
        a, b = node["pages"]
        span = f"p.{a}" if a == b else f"pp.{a}-{b}"
        print(f"{'   ' * depth}{node['id']:<8} {span:<11} {node['name'][:60]:<60}  [{node['source']}]")
        for s in node["sections"][:show_sections] if depth == 0 else []:
            print(f"{'   ' * (depth + 1)}         - p.{s['page']}: {s['title'][:70]}")
        if depth == 0 and len(node["sections"]) > show_sections:
            print(f"{'   ' * (depth + 1)}         ... {len(node['sections']) - show_sections} more headings")
        for c in node["children"]:
            show(c, depth + 1)

    print(f"Document map: {doc_map['pages']} pages, {len(doc_map['segments'])} top-level segments\n")
    for node in doc_map["segments"]:
        show(node, 0)
