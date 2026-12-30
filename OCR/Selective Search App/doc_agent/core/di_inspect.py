"""
core/di_inspect.py - helpers to understand Azure's answer, page by page.

Key idea - SPANS: Azure puts ALL text of the document in one long string
result["content"]. Every word, line, paragraph, table cell and handwriting
style points into that string with {offset, length}. To know whether a
paragraph is on page 12 or is handwritten, we compare these spans.
"""
from collections import Counter, defaultdict


def _overlap(a_off, a_len, b_off, b_len):
    """Number of characters two spans share."""
    return max(0, min(a_off + a_len, b_off + b_len) - max(a_off, b_off))


def page_of(obj):
    """Page number of a paragraph / table (first bounding region)."""
    regions = obj.get("boundingRegions") or []
    return regions[0]["pageNumber"] if regions else None


def handwritten_spans(result):
    """All spans Azure marked as handwritten."""
    spans = []
    for style in result.get("styles") or []:
        if style.get("isHandwritten"):
            spans.extend(style.get("spans") or [])
    return spans


def page_report(result):
    """One row per page: counts + header/footer text + handwriting share."""
    hw = handwritten_spans(result)

    roles_by_page = defaultdict(lambda: defaultdict(list))
    for para in result.get("paragraphs") or []:
        role = para.get("role")
        if role:
            roles_by_page[page_of(para)][role].append(para["content"])

    tables_by_page = Counter(page_of(t) for t in result.get("tables") or [])

    rows = []
    for page in result.get("pages") or []:
        pno = page["pageNumber"]
        page_chars = sum(s["length"] for s in page.get("spans") or [])
        hw_chars = sum(_overlap(p["offset"], p["length"], h["offset"], h["length"])
                       for p in page.get("spans") or [] for h in hw)
        roles = roles_by_page.get(pno, {})
        rows.append({
            "page": pno,
            "angle": round(page.get("angle") or 0, 1),
            "words": len(page.get("words") or []),
            "tables": tables_by_page.get(pno, 0),
            "handwritten_pct": round(100 * hw_chars / page_chars, 1) if page_chars else 0.0,
            "header": " | ".join(roles.get("pageHeader", [])),
            "footer": " | ".join(roles.get("pageFooter", [])),
            "page_number": " | ".join(roles.get("pageNumber", [])),
            "title": " | ".join(roles.get("title", [])),
            "headings": roles.get("sectionHeading", []),
        })
    return rows


def overall_summary(result):
    roles = Counter(p.get("role") or "(body)" for p in result.get("paragraphs") or [])
    words = [w for p in result.get("pages") or [] for w in p.get("words") or []]
    low_conf = sum(1 for w in words if (w.get("confidence") or 0) < 0.8)
    return {
        "model": result.get("modelId"),
        "pages": len(result.get("pages") or []),
        "words": len(words),
        "low_confidence_words(<0.8)": low_conf,
        "tables": len(result.get("tables") or []),
        "handwritten_spans": len(handwritten_spans(result)),
        "paragraph_roles": dict(roles),
    }
