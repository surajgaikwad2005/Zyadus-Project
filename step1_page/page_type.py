"""Page type from the printed words (OCR text only, no LLM): bmr | bpr | audit_trail | printout | annexure | label | unknown.

The words are general for batch records, never of one PDF. 'why' = the words that decided; sure = False when two types fit or
only a weak word was found - such a page gets one small question to Qwen (step 2) or the full check."""
import re

RX = lambda p: re.compile(p, re.I)
TOP = 0.30                                      # the title block / title is in the top part of the page
TITLE = 0.16                                    # a title block ends about here
BMR = re.compile(r"MANUFACTURING\s*RECORD|B(?:ATCH|atch)\s*M(?:ANUFACT|anufact)\w*\s*R(?:ECORD|ecord)")     # capitals: a title, not a sentence
BMR_NO = RX(r"\bBMR\s*(No|N0|Na)\b|\bBMR/[A-Z]")
BPR = re.compile(r"B(?:ATCH|atch)\s*P(?:ACK|ack)\w*\s*R(?:ECORD|ecord)")
BPR_NO = RX(r"\bBPR\s*(No|N0|Na)\b|\bBPR/[A-Z]")
AUDIT = RX(r"audit\s*trail")
CHECKLIST = RX(r"check\s*list")
STAMP = re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\s+\d{1,2}\s?:\s?\d{2}")     # 08/04/23 12:54 = one line of a machine list
LIST_HEADS = [RX(x) for x in (r"time\s*stamp|date\s*&\s*time", r"\buser\s*(id|name)?\b", r"object\s*i?d?\b|\btag\b", r"d[ei]scription|\bmessage\b|\bevent\b", r"audit\s*(display|viewer|trails\s*:)")]
PRINTOUT = RX(r"audit\s*viewer|batch\s*(data\s*)?report|alarm\s*(history\s*)?report|audit\s*(trail\s*)?report|activity\s*report|data\s*report|"
              r"elapsed\s*time|process\s*status|print\s*interval|dispensing\s*report|scanning\s*report|set\s*(speed|time)\s*[:(]|"
              r"report\s*(date|time|generated)|printed\s*(on|at)\s*[:\d]|balance\s*(type|id)\b|exception\s*summary|"
              r"summary\s*report|job\s*(summary|started)|\bstatistics\b|\bstd\.?\s*dev|\bsrel\b")
ANNEXURE = RX(r"annexure|line\s*clearance|format\s*(no|title)|check\s*list|checklist|SOP\s*(No|Ref)|\bSOP-|intimation|review\s*sheet|"
              r"reconciliation|requisition|record\s*of|\brecord\b|\blog\b|\bform\b")
STRONG_ANNEXURE = RX(r"annexure\s*(no|title|for\b|[-:]|[IVX\d]+\s*:)|format\s*no|\d{3,4}-SOP-")
ANNEXURE_TITLE = RX(r"annexure")
LABEL = re.compile(r"\bLABEL\b|CLEANED\s*ANCILLARY|CENTRAL\s*PHARMACY|\bQUARANTINE\b")       # capitals: a label's own heading, not a sentence


def machine_list(text, top):
    """An audit trail printed by a machine: many lines with date and time, or the column headings of such a list. The form that people
    fill in ('Audit Trail Review Checklist') never comes here: it has an annexure no. or the word checklist."""
    heads = sum(bool(rx.search(top)) for rx in LIST_HEADS)
    return len(STAMP.findall(text)) >= 3 or heads >= 3 or bool(LIST_HEADS[-1].search(top))


def page_type(words):
    """words = [(text, [x0, y0, x1, y1] in 0-1000)] in reading order -> {"type", "sure", "why"}."""
    text = " ".join(t for t, _ in words)
    top = " ".join(t for t, b in words if b[1] < TOP * 1000)
    title = " ".join(t for t, b in words if b[1] < TITLE * 1000)
    found = []

    def hit(kind, rx, where, strong):
        m = rx.search(where)
        if m:
            found.append((kind, strong, m.group().strip()[:40]))
        return bool(m)
    if BMR.search(top) and BMR_NO.search(top):              # the title block of the record itself decides alone
        return {"type": "bmr", "sure": True, "why": BMR.search(top).group()}
    if BPR.search(top) and BPR_NO.search(top):
        return {"type": "bpr", "sure": True, "why": BPR.search(top).group()}
    for kind, rx in (("bmr", BMR), ("bpr", BPR)):
        if rx.search(title) and not ANNEXURE_TITLE.search(title):
            return {"type": kind, "sure": True, "why": rx.search(title).group()}
    annex = hit("annexure", STRONG_ANNEXURE, top, True)
    if AUDIT.search(top) and (annex or CHECKLIST.search(top)):    # 'Annexure Title: Audit Trail Review checklist'
        return {"type": "audit_trail", "sure": True, "why": AUDIT.search(top).group()}
    if AUDIT.search(top) and machine_list(text, top):
        return {"type": "printout", "sure": True, "why": AUDIT.search(top).group()}
    if not annex:
        hit("printout", PRINTOUT, text, True)
        hit("audit_trail", AUDIT, top, False)
        hit("bmr", BMR, top, False) or hit("bmr", BMR_NO, top, False)
        hit("bpr", BPR, top, False)
        hit("label", LABEL, text, len(words) < 120)
        if not found:
            hit("annexure", ANNEXURE, text, False)
    if not found:
        return {"type": "unknown", "sure": False, "why": "no known title word" if words else "no text read"}
    strong = [f for f in found if f[1]]
    kind, sure, why = (strong or found)[0]
    return {"type": kind, "sure": bool(sure and len({f[0] for f in strong}) == 1), "why": why}
