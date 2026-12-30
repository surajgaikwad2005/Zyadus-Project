"""
core/pdf_chunks.py - cut a big PDF into small PDFs before uploading.

Why: a 200+ MB scan is too big to upload in one go (networks/proxies abort it).
Azure's "pages" option does NOT help: the whole file is still uploaded.
So we copy only the pages we need into small chunk files (original image
quality is kept - pages are copied, not re-scanned) and send those.
"""
from pathlib import Path

import pymupdf                      # pip install pymupdf


def parse_pages(spec, total_pages):
    """'12,107-109' -> [12, 107, 108, 109]; None/'' -> all pages. 1-based."""
    if not spec:
        return list(range(1, total_pages + 1))
    pages = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
            pages.extend(range(a, b + 1))
        else:
            pages.append(int(part))
    bad = [p for p in pages if p < 1 or p > total_pages]
    if bad:
        raise ValueError(f"Pages {bad} do not exist (document has {total_pages} pages)")
    return sorted(set(pages))


def make_chunks(pdf_path, pages_spec, chunk_pages, out_dir):
    """
    Write chunk PDFs and return a list of
      {"file": Path, "pages": [original page numbers in this chunk], "mb": size}
    Existing chunk files are reused.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src = pymupdf.open(pdf_path)
    wanted = parse_pages(pages_spec, src.page_count)

    chunks = []
    for i in range(0, len(wanted), chunk_pages):
        group = wanted[i:i + chunk_pages]
        name = f"{Path(pdf_path).stem}_p{group[0]:04d}-{group[-1]:04d}_n{len(group)}.pdf"
        path = out_dir / name
        if not path.exists():
            dst = pymupdf.open()
            for p in group:                                   # copy page by page
                dst.insert_pdf(src, from_page=p - 1, to_page=p - 1)
            dst.save(path, garbage=3, deflate=True)          # drop unused objects
            dst.close()
        chunks.append({"file": path, "pages": group,
                       "mb": round(path.stat().st_size / 1_048_576, 1)})
    src.close()
    return chunks
