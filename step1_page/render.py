"""One picture per page: drawn once, used by every part of step 1."""
import threading
from pathlib import Path

import numpy as np
import pymupdf

DPI = 150
_open, _lock = {}, threading.Lock()                          # PyMuPDF: one page at a time in a process
saved = {}                                                   # pdf -> folder with the pictures step 1 already drew (PICTURE_DPI)
PICTURE_DPI = 300


def page_image(pdf_path, page_no, dpi=DPI):
    """-> RGB array. The PDF stays open in this process (opening a 1 GB scan again for every page is slow)."""
    if dpi == PICTURE_DPI and pdf_path in saved:
        file = Path(saved[pdf_path]) / f"{page_no}.jpg"
        if file.exists():
            import cv2
            return cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)[:, :, ::-1]
    with _lock:
        doc = _open.get(pdf_path)
        if doc is None:
            _open.clear()
            doc = _open[pdf_path] = pymupdf.open(pdf_path)
        pix = doc[page_no - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()


def forget():
    """Gives back the memory of the pages drawn so far (PyMuPDF keeps their pictures); the PDF itself stays open."""
    with _lock:
        pymupdf.TOOLS.store_shrink(100)


def close():
    """The review is done: the PDF is not kept open."""
    with _lock:
        for doc in _open.values():
            doc.close()
        _open.clear()
