"""P15 - all BMR pages are there."""
import re

from rules import common
from rules.common import _xy, finding, form, norm


# ---------------------------------------------------------------- P15: all pages present (page numbers)
def page_labels_collect(rec, mem, rule):                                             # P15 (page part: memory)
    """'Page X of Y' of this PDF page, two kinds:
    - document label in the header (BMR 'Page 5 of 16', annexure 'Page 2 of 3'): series = (document no., Y);
      readings: page form (Claude), header OCR, header Qwen look -> agreeing readings win
    - print-job label in the footer ('PRINTED BY ... Page 22 of 77'): series = ('print', Y)."""
    h16 = rec.get("p15")
    if isinstance(h16, dict):                          # focused header / footer reading: BMR pages only
        if h16.get("is_bmr_page") is False:
            return []                                   # annexure / form / printout: not counted
        hx, fx = _xy(h16.get("header_page")), _xy(h16.get("footer_page"))
        if common.DOC_TYPE == "bpr":
            # BPR footer = print-job count ('Page 2 of 22' on 'Page 1 of 9'): never a BPR page no., never compared.
            # Header strip not readable (title block printed sideways): the full-page reading's label
            fx = fx if hx and fx and fx[1] == hx[1] else None
            hx = hx or _xy(form(rec).get("page_label"))
        xy = hx or fx
        if xy:
            mem.bmr_pages.append((xy[0], xy[1], rec["page_no"], str(h16.get("bmr_no") or "").strip(), fx,
                                  hx, str(h16.get("confidence") or "").lower() == "low"))
        else:
            mem.unlabeled.append(rec["page_no"])
        return []
    p1, f = rec.get("p1") or {}, form(rec)
    lab = f.get("page_label") or {}
    # fallback (no focused read): BMR pages only = BMR title block in the header; annexures / printouts not counted
    head_txt = f"{f.get('title') or ''} {((rec.get('ocr') or {}).get('text') or '')[:600]}"
    if not re.search((rule.get("params") or {}).get("bmr_header", r"BATCH\s+MANUFACTURING\s+RECORD"), head_txt, re.I):
        if rec.get("p15_failed"):                       # header not read: may be a BMR page -> a gap is not sure
            mem.unlabeled.append(rec["page_no"])
        return []
    reads = []
    try:
        if 0 < int(lab.get("x") or 0) <= int(lab.get("y") or 0):
            reads.append([int(lab["x"]), int(lab["y"])])
    except (TypeError, ValueError):
        pass
    reads += [r for r in (p1.get("label_header_qwen"), p1.get("label_header_ocr")) if r]
    h = rec["ocr"].get("header") or {}
    if h.get("page_x") and h.get("page_y") and 0 < h["page_x"] <= h["page_y"]:
        reads.append([h["page_x"], h["page_y"]])
    ft = p1.get("label_footer")
    reads = [r for r in reads if not (ft and r == ft and not lab.get("y"))]     # footer print line read as header
    doc = str(lab.get("doc") or h.get("bmr_no") or "").strip()
    if reads:                                           # header label = BMR page no.; footer kept only to compare
        best = max(reads, key=lambda r: (reads.count(r), r == reads[0]))       # most readings agree; else Claude's
        foot = tuple(ft) if ft and ft[1] == best[1] else None  # a print-job count ('of 77') is not a BMR page no.
        mem.bmr_pages.append((best[0], best[1], rec["page_no"], doc, foot, tuple(best), False))
    else:
        mem.unlabeled.append(rec["page_no"])
    return []


def bmr_pages_end(mem, rule):
    """BMR pages only (header title block): per BMR no. + total Y, pages 1..Y each exactly once.
    Header and footer numbers disagree -> check by hand (one of them is misread)."""
    out, series, kind = [], {}, common.DOC_TYPE.upper()
    named = {}                                          # BPR: total Y -> its BPR no. (when only one series has Y)
    for x, y, p, bmr, *_ in mem.bmr_pages:
        if norm(bmr):
            named.setdefault(y, set()).add(norm(bmr))
    for x, y, p, bmr, foot, head, low in mem.bmr_pages:
        key = norm(bmr)
        if not key and common.DOC_TYPE == "bpr" and len(named.get(y, ())) == 1:
            key = next(iter(named[y]))                  # BPR no. not readable (sideways title block): same series
        series.setdefault((key or "bmr", y), []).append((x, p, bmr, foot, head, low))
    for (key, y), entries in sorted(series.items(), key=lambda kv: kv[0][1]):
        if y < 2 or len(entries) < 2:
            continue                                    # a stray label, not a BMR series
        mem.mark(rule["id"])
        name = next((e[2] for e in entries if e[2]), kind)
        for x, p, _, foot, head, _ in entries:
            if foot and head and foot != head:
                mem.dropped.append({**finding(rule, p, f"Page label: header {head[0]} of {head[1]}, footer {foot[0]} "
                                              f"of {foot[1]}", "Check by hand",
                                              "Header and footer page numbers differ - one is probably misread"),
                                    "verified": "page number unclear - check by hand"})
        seen = {}
        for x, p, *_ in entries:
            seen.setdefault(x, []).append(p)
        missing, unsure = [], []
        for x in range(1, y + 1):
            if x in seen:
                continue
            before = max((p for k, ps in seen.items() if k < x for p in ps), default=0)
            after = min((p for k, ps in seen.items() if k > x for p in ps), default=10 ** 6)
            (unsure if any(before < u < after for u in mem.unlabeled) else missing).append(x)
        if missing:
            out.append(finding(rule, None, f"{kind} page(s) {_ranges(missing)} of {y} not found ({name})", "Missing page",
                               f"Found {len(seen)} of {y} {kind} pages ({name}); {len(missing)} page(s) missing"))
        for x in unsure:
            mem.dropped.append({**finding(rule, None, f"{kind} page {x} of {y}: label not found", "Check by hand",
                                          "A PDF page in that place has no readable page label"),
                                "verified": "page label not readable - check by hand"})
        for x, ps in sorted(seen.items()):
            if len(ps) > 1:
                out.append(finding(rule, ps, f"{kind} page {x} of {y} appears {len(ps)} times", "Duplicate page",
                                   f"Same {kind} page label 'Page {x} of {y}' ({name}) on PDF pages "
                                   f"{', '.join(map(str, ps))}"))
    return out


def all_pages(mem, rule):                                                           # P15
    """After the last page (whole PDF only): every series 'Page X of Y' must have pages 1..Y, each once.
    A missing page whose place in the PDF holds a page with an unreadable label -> check by hand, not an error."""
    if mem.partial:
        return []
    if mem.bmr_pages:                                   # focused header / footer reading ran: BMR pages only
        return bmr_pages_end(mem, rule)
    min_total = int((rule.get("params") or {}).get("min_series_total", 3))
    series, names = {}, {}
    for x, y, p, doc in mem.page_labels:                # one series per (document, total) - forms don't mix
        key = ("print" if doc == "print" else norm(doc) or "doc", y)
        series.setdefault(key, []).append((x, p))
        names[key] = doc
    doc_totals = {(y, frozenset(p for _, p in e)) for (d, y), e in series.items() if d != "print"}
    series = {k: e for k, e in series.items()          # print footer numbering the same pages as a document: once
              if not (k[0] == "print" and any(y == k[1] and len(ps & {p for _, p in e}) >= len(e) // 2
                                              for y, ps in doc_totals))}
    out = []
    for (doc, y), entries in sorted(series.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if y < min_total or len({x for x, _ in entries}) < max(3, y // 3):
            continue                                    # a few stray labels (e.g. a form 'Page 1 of 2'): not a series
        mem.mark(rule["id"])
        seen = {}
        for x, p in entries:
            seen.setdefault(x, []).append(p)
        missing, unsure = [], []
        for x in range(1, y + 1):
            if x in seen:
                continue
            before = max((p for k, ps in seen.items() if k < x for p in ps), default=0)
            after = min((p for k, ps in seen.items() if k > x for p in ps), default=10 ** 6)
            (unsure if any(before < u < after for u in mem.unlabeled) else missing).append(x)
        if missing:
            name = "print-out numbering" if doc == "print" else (names.get((doc, y)) or "document")
            out.append(finding(rule, None, f"Page(s) {_ranges(missing)} of {y} not found ({name})", "Missing page",
                               f"Found {len(seen)} of {y} pages with the label 'Page X of {y}' ({name}); "
                               f"{len(missing)} page(s) missing"))
        for x in unsure:
            mem.dropped.append({**finding(rule, None, f"Page {x} of {y}: label not found", "Check by hand",
                                          "A PDF page in that place has no readable page label"),
                                "verified": "page label not readable - check by hand"})
        for x, ps in sorted(seen.items()):
            if len(ps) > 1:
                out.append(finding(rule, ps, f"Page {x} of {y} appears {len(ps)} times", "Duplicate page",
                                   f"Same page label on PDF pages {', '.join(map(str, ps))}"))
    return out


def _ranges(nums):
    """[3, 4, 5, 9] -> '3-5, 9'."""
    out, start = [], None
    for i, n in enumerate(nums):
        if start is None:
            start = n
        if i == len(nums) - 1 or nums[i + 1] != n + 1:
            out.append(f"{start}-{n}" if n != start else f"{n}")
            start = None
    return ", ".join(out)
