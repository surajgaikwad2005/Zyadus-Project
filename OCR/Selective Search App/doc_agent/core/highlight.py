"""
core/highlight.py - a copy of the PDF with every search reference boxed in colour.

* One colour per search term; each box carries a note "term | score | match type"
  (hover or click it in a PDF viewer).
* Bookmarks: one per page with hits, so you can jump from hit to hit.
* Default: only the pages that have hits (small file). full=True keeps all pages.
* Positions come from Azure DI (inches on the page as displayed); pages stored
  rotated (e.g. /Rotate 270) are handled with PyMuPDF's derotation matrix.
"""
import pymupdf                      # pip install pymupdf

COLORS = [(0.86, 0.15, 0.15), (0.10, 0.45, 0.85), (0.10, 0.60, 0.25), (0.85, 0.50, 0.05),
          (0.55, 0.25, 0.70), (0.00, 0.60, 0.60), (0.80, 0.20, 0.55), (0.45, 0.45, 0.10)]


def _bbox(rec):
    """Bounding box (x0, y0, x1, y1) of a record in Azure units, or None."""
    polys = ([c.get("polygon") or [] for c in rec.get("cells", [])] if rec["kind"] == "row"
             else [rec.get("polygon") or []])
    xs = [v for p in polys for v in p[0::2]]
    ys = [v for p in polys for v in p[1::2]]
    return (min(xs), min(ys), max(xs), max(ys)) if xs and ys else None


def make_highlighted_pdf(pdf_path, page_sizes, results, out_path, full=False):
    """
    results: {term: [reference groups from core.refsearch.find_references]}
    returns: number of boxes drawn
    """
    src = pymupdf.open(pdf_path)
    hit_pages = sorted({rec["page"] for groups in results.values() for g in groups
                        for rec in g["records"] if rec.get("page")})
    if full:
        doc, where = src, {p: p - 1 for p in range(1, src.page_count + 1)}
    else:
        doc, where = pymupdf.open(), {}
        for k, p in enumerate(hit_pages):
            doc.insert_pdf(src, from_page=p - 1, to_page=p - 1)
            where[p] = k

    boxes, per_page = 0, {}
    for t, (term, groups) in enumerate(results.items()):
        color = COLORS[t % len(COLORS)]
        for g in groups:
            for rec in g["records"]:
                box, pno = _bbox(rec), rec.get("page")
                if box is None or pno not in where or pno not in page_sizes:
                    continue
                page = doc[where[pno]]
                w, h = page_sizes[pno]
                if not w or not h:
                    continue
                sx, sy = page.rect.width / w, page.rect.height / h      # Azure units -> points
                r = pymupdf.Rect(box[0] * sx - 2, box[1] * sy - 2, box[2] * sx + 2, box[3] * sy + 2)
                annot = page.add_rect_annot(r * page.derotation_matrix)   # rotated pages
                annot.set_colors(stroke=color)
                annot.set_border(width=1.6)
                annot.set_info(title="doc_agent search",
                               content=f"{term} | score {g['score']:.2f} | {g['match']}: {g['matched']}")
                annot.update(opacity=0.9)
                boxes += 1
                per_page.setdefault(pno, []).append(term)

    toc = [[1, f"p.{p}: {len(per_page.get(p, []))} hit(s) - {', '.join(sorted(set(per_page.get(p, []))))}",
            where[p] + 1] for p in hit_pages if p in where]
    if toc:
        doc.set_toc(toc)
    doc.save(out_path, garbage=1, deflate=True)
    return boxes
