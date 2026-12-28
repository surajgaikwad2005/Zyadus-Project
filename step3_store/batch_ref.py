"""The batch number of the whole PDF (P1): which one it is, and whether a text shows it. Python only, no AI."""
import re
from pathlib import Path

BATCH_RE = re.compile(r"[BbPp]?atch\s*No\.?\s*[:;.+|]?\s*([A-Z]{0,3}\s?\d{5,7})", re.I)   # 'patch No.' = OCR slip
CONFUSE = str.maketrans("OQDILSZBG", "001115286")          # OCR / handwriting look-alikes -> one form
BATCH_SHAPE = re.compile(r"\b([A-Z]{1,3}\s?\d{5,7})\b")
SKIP_LINE = re.compile(r"(?i)previous|prev\.|last\s+batch|balance|b\s*[mp]\s*r\s*no|product\s*code|sap|ref")


def clean_batch(value):
    """Batch number as one comparable code: upper case, no spaces / dots / dashes."""
    return re.sub(r"[\s.\-_/:]", "", str(value or "")).upper()


def _canon(value):
    return clean_batch(value).translate(CONFUSE)


def same_batch(value, ref):
    """Same batch number, allowing OCR look-alikes (0/O, 1/I, 5/S, 2/Z, 8/B). A list of batches written in one field
    ('ZE30005, ZE30006' on a page requisition shared by two batches) matches when one of them is this batch."""
    if not (value and ref):
        return False
    parts = [value] + re.split(r"\s*(?:[,;&+]|\band\b)\s*", str(value), flags=re.I)
    return any(p and _canon(p) == _canon(ref) for p in parts)


def find_batch(text, ref):
    """Is ref written anywhere in the text (lines about previous batches / other numbers are skipped)?"""
    want = _canon(ref)
    return any(want in _canon(line) for line in (text or "").splitlines() if not SKIP_LINE.search(line))


def batch_tokens(text, ref):
    """Other batch-like codes of the same shape as ref (same number of letters and digits), not ref itself."""
    m = re.fullmatch(r"([A-Z]*)(\d+)", clean_batch(ref)) if ref else None
    if not m:
        return []
    shape = re.compile(r"\b([A-Z0-9]{%d}\s?\d{%d})\b" % (len(m.group(1)), len(m.group(2))))
    found = []
    for line in (text or "").upper().splitlines():
        if SKIP_LINE.search(line):
            continue
        for t in shape.findall(line):
            t = clean_batch(t)
            if not same_batch(t, ref) and t not in found and re.match(r"[A-Z0-9]*[A-Z]", t[:len(m.group(1))] or "A"):
                found.append(t)
    return found


def pick_batch_ref(pdf_name, records):
    """The batch number of the whole PDF, decided once: from the file name, else the code read on most pages
    (label-based OCR + the page form's batch_no, one vote per page per code)."""
    m = BATCH_SHAPE.search(Path(pdf_name).stem.upper())
    if m and (not records or any(find_batch((r.get("ocr") or {}).get("text"), m.group(1))
                                 or same_batch((r.get("llm") or {}).get("batch_no"), m.group(1)) for r in records)):
        return clean_batch(m.group(1)), "file name"                  # only if the pages also show it
    votes = {}
    for rec in records:
        seen = set()
        bm = BATCH_RE.search((rec.get("ocr") or {}).get("text") or "")
        for v in (bm.group(1) if bm else "", (rec.get("llm") or {}).get("batch_no")):
            v = clean_batch(v)
            if re.fullmatch(r"[A-Z]{0,3}\d{5,7}", v) and _canon(v) not in seen:
                seen.add(_canon(v))
                votes[v] = votes.get(v, 0) + 1
    if not votes:
        return "", "not found"
    best = max(votes, key=votes.get)
    return best, f"most pages ({votes[best]} of {len(records)})"
