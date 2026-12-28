"""P1 - batch number is the same on every page."""
import re

from rules.common import finding, is_bmr_page


# ================================================================ page checks

# ---------------------------------------------------------------- P1: batch number same on every page
def with_lot(value, ref, lot_rx):
    """The batch number followed only by a lot suffix ('ZE30006LOTA', 'ZE30006 (Lot-B)') -> same batch."""
    v, r = re.sub(r"[^A-Z0-9]", "", str(value).upper()), re.sub(r"[^A-Z0-9]", "", str(ref).upper())
    return bool(r) and v.startswith(r) and bool(re.fullmatch(lot_rx, v[len(r):]))


PREV_BATCH = re.compile(r"(?i)\b(previous|prev\.?|last)\s*(batch|b\.?\s*no|lot)")
LOOKALIKE = str.maketrans("OQDILSZBG", "001115286")        # OCR / handwriting look-alikes -> one form


def _canon(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper()).translate(LOOKALIKE)


def previous_codes(rec):
    """Values written after a 'Previous Batch Number' / 'Last batch' label on this page (page reading + OCR), each
    as one joined code ('Previous Batch Number | ZS 40032' -> 'ZS40032' in look-alike form)."""
    found = set()
    for text in ((rec.get("llm") or {}).get("page_text"), (rec.get("ocr") or {}).get("text")):
        for line in str(text or "").splitlines():
            m = PREV_BATCH.search(line)
            if not m:
                continue
            rest = re.sub(r"(?i)^[\s:|.\-]*(number|num|no)\b[\s:|.\-]*", "", line[m.end():])   # rest of the label
            rest = re.split(r"\s{3,}|\|", rest.strip())[0]                  # up to the next field of the line
            raw = re.sub(r"[\s.\-_/:]", "", rest.replace("$", "S")).upper()
            # only a value shaped like a batch number ('ZS40032'), never prose ('of campaign', 'completion on ...')
            if re.fullmatch(r"[A-Z0-9]{5,14}", raw) and len(re.findall(r"\d", raw)) >= 3:
                found.add(_canon(raw))
    return found


def previous_batch(rec, code):
    """A code the reader gave as the page's batch no. that is really another batch's number: the value of the
    page's 'Previous Batch Number' / 'Last batch' field (also when the issue stamp prints it again), or - when that
    value could not be read - a code not printed on any other line of a page with such a label.
    Another batch's number is never this page's batch number (user 2026-12-09)."""
    want = _canon(code)
    if not want:
        return False
    if want in previous_codes(rec):
        return True
    text = (rec.get("ocr") or {}).get("text") or ""
    if not PREV_BATCH.search(text):
        return False
    return not any(want in _canon(line) for line in text.splitlines() if not PREV_BATCH.search(line))


def batch_same(rec, mem, rule):                                                     # P1
    """The batch number of the PDF is stored once (memory) and looked for on every page: OCR of the top part
    (with or without a 'Batch No.' label), else the page form's batch no., else a focused Qwen look.
    Not found -> 'Batch number mismatch' when a different code is shown, 'Batch number not present' when the page
    has no batch number at all."""
    p1 = rec.get("p1") or {}
    ref = p1.get("ref")
    if not ref:
        return []
    mem.batch_ref = ref
    mem.mark(rule["id"])
    if p1.get("found_by"):
        return []
    if not is_bmr_page(rec):
        return []                                       # only BMR (BPR) main pages: annexures, printouts, logs,
                                                        # certificates are not checked (user 2026-12-14)
    header = {"bbox": [0, 0, 1000, int((rule.get("params") or {}).get("header_height", 450))]}
    # a 'Previous Batch Number' value is another batch's number: never compared (OCR codes on such lines are already
    # left out by the page reader)
    other = next((v for v in [p1.get("qwen"), p1.get("form")] + list(p1.get("ocr_other") or [])
                  if v and not previous_batch(rec, v)), None)
    if other and with_lot(other, ref, (rule.get("params") or {}).get("lot_suffix", r"LOT[A-Z0-9]{1,2}")):
        return []                                       # 'ZE30006 LOT A' / 'ZE30006 (Lot-B)' = this batch, lot A / B
    if other and any(_canon(p) == _canon(ref) for p in re.split(r"\s*(?:[,;&+]|\band\b)\s*", str(other), flags=re.I)):
        return []                                       # 'ZE30005, ZE30006': a form shared by two batches, ours listed
    if other:
        f = finding(rule, rec["page_no"], f"Batch No. on the page: {other}", "Batch number mismatch",
                    f"Page shows batch {other}, expected {ref} (batch number of this BMR)",
                    header, location="Batch No.", verify=True)
        return [{**f, "locate": {"batch": str(other)}}]  # box snapped to the written number (blank_check.snap_findings)
    if p1.get("said") == "?":                            # something stands in the field, but nobody can read it: no error, only kept in the file
        f = finding(rule, rec["page_no"], "Batch No. cannot be read", "Batch number not present", "The field Batch No. is filled, but could not be read", header, location="Batch No.")
        mem.dropped.append({**f, "error": "Check by hand", "verified": "batch number not readable"})
        return []
    if p1.get("said") == "empty":
        return [finding(rule, rec["page_no"], "The field Batch No. is empty", "Batch number not present", f"The field Batch No. of this page is empty, expected {ref}", None, location="Page header")]
    return [finding(rule, rec["page_no"], "Batch No. not found on the page", "Batch number not present",
                    f"Batch number {ref} not written in the page header / top part"
                    + ("" if p1.get("has_header", True) else " (page has no header)"),
                    None, location="Page header")]           # nothing to point at: no box


def batch_end(mem, rule):                                                           # P1
    """Nothing left for the end: every page is checked against the stored batch number right away."""
    return []
