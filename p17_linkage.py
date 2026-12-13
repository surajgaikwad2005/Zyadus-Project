"""P17 — BMR / Annexure / Audit Trail linkage (EX-03 / EX-04).

This module handles all logic for rule P17:
  - Collecting annexure identity information from each page
  - Collecting the BMR's own product identity from page 1
  - End-of-document checks: batch / product code / batch size matching

Sub-checks implemented here
----------------------------
1. Annexure identity vs BMR identity
     Batch Number  — must match mem.batch_ref
     Product Code  — must match mem.product_code  (when both are recorded)
     Batch Size    — must match mem.batch_size     (when both are recorded, normalised)
2. SOP number cited in a BMR step but its annexure is not in the PDF
3. No Audit Trail Review annexure present at all when manufacturing activity was recorded

EX-01/EX-02 NOTE
-----------------
When IT supplies an electronic audit trail export (DCS/balance/MES log),
add comparison logic in record_linkage_end() under sub-check 3.
"""

import re

# ---------------------------------------------------------------- patterns
_ANNEX_NO_RX  = re.compile(r"(?i)annexure\s*no\.?\s*[|:]\s*([0-9]+-[A-Z0-9]+(?:-[A-Z0-9]+)+)")
_SOP_REF_RX   = re.compile(r"(?i)(?:SOP|annexure)\s*[:\(\s]+([0-9]+-SOP-[A-Z0-9-]+[0-9])")
_AT_REVIEW_RX = re.compile(r"(?i)audit\s+trail\s+review")
_LC_TYPES_RX  = re.compile(r"(?i)line\s*clear")

# Fields to extract from annexure page_text (markdown table format)
_PROD_CODE_RX  = re.compile(r"(?i)product\s+code\s*[:\|]\s*\|?\s*([A-Z0-9]{4,12})")
_BATCH_SIZE_RX = re.compile(r"(?i)batch\s+size\s*[:\|]\s*\|?\s*([\d.,]+)\s*(kg|g|l|ml)?", re.I)
_PROD_NAME_RX  = re.compile(r"(?i)product\s+name\s*[:\|]\s*\|?\s*([^\|\n\[]{4,80})")

# Fields to extract from BMR product info page (page 1)
_BMR_PROD_CODE_RX  = re.compile(r"(?i)product\s+code\s*[:\|]\s*([A-Z0-9]{4,12})")
_BMR_BATCH_SIZE_RX = re.compile(r"(?i)batch\s+size\s*[:\|]\s*([\d.,]+)\s*(kg|g|l|ml)?", re.I)
_BMR_PROD_NAME_RX  = re.compile(r"(?i)generic\s+name\s*[:\|]\s*([^\|\n\[]{4,120})")

# Annexure type tags
ANNEX_LINE_CLEARANCE = "line_clearance"
ANNEX_AUDIT_TRAIL    = "audit_trail"
ANNEX_OTHER          = "other"


# ---------------------------------------------------------------- helpers

def _annex_type(text, page_type):
    if _AT_REVIEW_RX.search(text[:400]):
        return ANNEX_AUDIT_TRAIL
    if page_type == "line_clearance" or _LC_TYPES_RX.search(text[:400]):
        return ANNEX_LINE_CLEARANCE
    return ANNEX_OTHER


def _sop_prefix(sop_no):
    """'0302-SOP-QA-00007-01' → '0302-SOP-QA-00007' (strip the last -NN variant suffix)."""
    parts = str(sop_no).split("-")
    if len(parts) >= 2 and re.fullmatch(r"0\d", parts[-1]):
        return "-".join(parts[:-1])
    return sop_no


def _norm_batch(batch):
    """Normalise batch number: strip whitespace and non-alphanumeric characters."""
    return re.sub(r"[^A-Z0-9]", "", str(batch or "").upper())


LOT_SUFFIX = re.compile(r"LOT[A-Z0-9]{1,2}")


def _same_with_lot(annex_batch, batch_norm):
    """'ZE30006 (LOT A)' / 'ZE30006 LOT-A' is this batch, lot A (as in P1): only a lot suffix after the batch no."""
    return annex_batch.startswith(batch_norm) and bool(LOT_SUFFIX.fullmatch(annex_batch[len(batch_norm):]))


def _norm_size(size_str):
    """Normalise batch size to a plain number string: '148.00 kg' → '148', '148.000 Kg' → '148'."""
    s = re.sub(r"[^0-9.]", "", str(size_str or ""))
    try:
        return str(int(float(s)))          # '148.00' → '148'
    except ValueError:
        return s


def extract_annexure_identity(page_text):
    """Parse Product Code, Batch Size (normalised), Product Name from an annexure's page_text."""
    s = str(page_text or "")
    prod_code  = m.group(1).strip()  if (m := _PROD_CODE_RX.search(s))  else ""
    raw_size   = m.group(1).strip()  if (m := _BATCH_SIZE_RX.search(s)) else ""
    batch_size = _norm_size(raw_size)
    prod_name  = m.group(1).strip().rstrip("|").strip() if (m := _PROD_NAME_RX.search(s)) else ""
    return prod_code, batch_size, prod_name


def extract_bmr_identity(page_text):
    """Parse Product Code, Batch Size (normalised), Product Name from the BMR product info page."""
    s = str(page_text or "")
    prod_code  = m.group(1).strip()  if (m := _BMR_PROD_CODE_RX.search(s))  else ""
    raw_size   = m.group(1).strip()  if (m := _BMR_BATCH_SIZE_RX.search(s)) else ""
    batch_size = _norm_size(raw_size)
    prod_name  = m.group(1).strip().rstrip("|").strip() if (m := _BMR_PROD_NAME_RX.search(s)) else ""
    return prod_code, batch_size, prod_name


# ---------------------------------------------------------------- imported helpers (injected at registration)
# These are set by rules_check.py when it imports this module so we avoid a circular import.
_form    = None   # form(rec) → dict
_finding = None   # finding(rule, page, ...) → dict
_stage_of = None  # stage_of(rec, mem) → str


def register(form_fn, finding_fn, stage_of_fn):
    """Called once from rules_check.py to inject shared helpers."""
    global _form, _finding, _stage_of
    _form     = form_fn
    _finding  = finding_fn
    _stage_of = stage_of_fn


# ---------------------------------------------------------------- P17 page pass

def record_linkage_page(rec, mem, rule):
    """P17 page pass — collection only; all findings are produced at record_linkage_end().

    For each page:
    • If the page carries an Annexure No. header → store its identity
      (batch_no, product_code, batch_size, product_name, stage, type, section)
    • If it is the BMR product info page (page 1) → store the BMR's own identity in mem
    • If it is a BMR step → store explicit SOP references and keyword clues
    """
    f    = _form(rec)
    text = str(f.get("page_text") or "")
    pt   = f.get("page_type") or ""

    # -- BMR product info page: capture the BMR's own product identity
    if pt == "product_info":
        pc, bs, pn = extract_bmr_identity(text)
        if pc and not mem.product_code:
            mem.product_code = pc
        if bs and not mem.batch_size:
            mem.batch_size = bs
        if pn and not mem.product_name:
            mem.product_name = pn

    # -- Annexure page: register its identity
    m = _ANNEX_NO_RX.search(text[:600])
    if m:
        annex_no = m.group(1).strip().upper()
        atype    = _annex_type(text, pt)
        pc, bs, pn = extract_annexure_identity(text)
        entry = mem.annexures_found.setdefault(annex_no, {
            "pages":        [],
            "stage":        str(f.get("stage") or _stage_of(rec, mem) or ""),
            "type":         atype,
            "section":      str(f.get("section") or ""),
            "batch":        str(f.get("batch_no") or ""),
            "product_code": pc,
            "batch_size":   bs,
            "product_name": pn,
        })
        entry["pages"].append(rec["page_no"])

    # -- BMR step text: collect SOP references and activity keywords
    if pt in ("bmr_step", "dispensing", "product_info"):
        stage = _stage_of(rec, mem)
        for sm in _SOP_REF_RX.finditer(text):
            mem.bmr_annex_refs.append((sm.group(1).strip().upper(), stage, rec["page_no"]))
        if re.search(r"(?i)line\s*clear", text):
            mem.bmr_annex_refs.append(("KW:line_clearance", stage, rec["page_no"]))
        if re.search(r"(?i)audit\s+trail", text):
            mem.bmr_annex_refs.append(("KW:audit_trail", stage, rec["page_no"]))

    return []   # all findings from end check


# ---------------------------------------------------------------- P17 end check

def record_linkage_end(mem, rule):
    """P17 end check — three sub-checks run after the full PDF is processed.

    Sub-check 1: Annexure identity vs BMR identity
        Primary:   Batch Number must match mem.batch_ref
        Secondary: Product Code must match mem.product_code  (when both recorded)
                   Batch Size   must match mem.batch_size    (when both recorded)
        → missing batch → 'Annexure batch number missing'
        → wrong batch   → 'Wrong-batch annexure attached'
        → batch correct but product_code mismatch → 'Product code mismatch on annexure'
        → batch correct but batch_size mismatch   → 'Batch size mismatch on annexure'

    Sub-check 2: SOP number referenced in a BMR step but annexure not in PDF
        → 'Referenced annexure not attached'

    Sub-check 3: No Audit Trail Review annexure present at all
        → 'Audit trail review missing'

    EX-01/EX-02: When IT supplies the electronic audit trail export, add comparison here.
    """
    if not mem.annexures_found and not mem.bmr_annex_refs:
        return []
    out = []

    sop_refs = [(sop, stage, pg) for sop, stage, pg in mem.bmr_annex_refs
                if not sop.startswith("KW:")]
    found_sop_exact  = dict(mem.annexures_found)
    found_sop_prefix = {_sop_prefix(no): info for no, info in mem.annexures_found.items()}
    batch_norm = _norm_batch(mem.batch_ref)

    # --- Sub-check 1: identity matching ---
    for annex_no, info in sorted(mem.annexures_found.items()):
        annex_batch = _norm_batch(info.get("batch"))
        stage_txt   = f" (stage: {info['stage']})" if info["stage"] else ""

        # Primary: batch number
        if not annex_batch:
            mem.mark(rule["id"])
            out.append(_finding(rule, info["pages"][0],
                                f"Annexure {annex_no} has no batch number recorded{stage_txt}",
                                "Annexure batch number missing",
                                f"Annexure {annex_no} ({info['section']}) does not carry a batch "
                                f"number. Cannot confirm it belongs to batch {mem.batch_ref!r}{stage_txt}",
                                None, verify=True))
            continue

        if batch_norm and annex_batch != batch_norm and not _same_with_lot(annex_batch, batch_norm):
            mem.mark(rule["id"])
            out.append(_finding(rule, info["pages"][0],
                                f"Annexure {annex_no} batch mismatch: "
                                f"{info['batch']!r} ≠ {mem.batch_ref!r}{stage_txt}",
                                "Wrong-batch annexure attached",
                                f"Annexure {annex_no} ({info['section']}) carries batch number "
                                f"{info['batch']!r} but this BMR is for batch {mem.batch_ref!r}. "
                                f"Verify the correct form is attached{stage_txt}",
                                None, verify=True))
            continue   # no point checking further if batch is wrong

        # Secondary: product code (only when both sides recorded it)
        annex_pc = info.get("product_code", "")
        bmr_pc   = mem.product_code or ""
        if annex_pc and bmr_pc and annex_pc != bmr_pc:
            mem.mark(rule["id"])
            out.append(_finding(rule, info["pages"][0],
                                f"Annexure {annex_no} product code mismatch: "
                                f"{annex_pc!r} ≠ {bmr_pc!r}{stage_txt}",
                                "Product code mismatch on annexure",
                                f"Annexure {annex_no} ({info['section']}) records product code "
                                f"{annex_pc!r} but the BMR cover page shows {bmr_pc!r}. "
                                f"Verify that the correct product form is attached{stage_txt}",
                                None, verify=True))

        # Secondary: batch size (only when both sides recorded it)
        annex_bs = info.get("batch_size", "")
        bmr_bs   = mem.batch_size or ""
        if annex_bs and bmr_bs and annex_bs != bmr_bs:
            mem.mark(rule["id"])
            out.append(_finding(rule, info["pages"][0],
                                f"Annexure {annex_no} batch size mismatch: "
                                f"{info.get('batch_size')!r} ≠ {mem.batch_size!r} kg{stage_txt}",
                                "Batch size mismatch on annexure",
                                f"Annexure {annex_no} ({info['section']}) records batch size "
                                f"{info.get('batch_size')!r} kg but the BMR shows {mem.batch_size!r} kg. "
                                f"Verify that the correct batch form is attached{stage_txt}",
                                None, verify=True))

    # --- Sub-check 2: SOP cited in BMR but annexure not in PDF ---
    for sop, stage, page_no in sop_refs:
        prefix = _sop_prefix(sop)
        if sop in found_sop_exact or prefix in found_sop_prefix or prefix in found_sop_exact:
            continue
        mem.mark(rule["id"])
        stage_txt = f" for {stage}" if stage else ""
        out.append(_finding(rule, page_no,
                            f"BMR step references SOP {sop}{stage_txt} — annexure not in PDF",
                            "Referenced annexure not attached",
                            f"BMR step (page {page_no}) refers to SOP {sop} "
                            f"but no corresponding annexure with that number is attached{stage_txt}",
                            None, verify=True))

    # --- Sub-check 3: no Audit Trail Review at all ---
    at_annexures = {no for no, info in mem.annexures_found.items()
                    if info["type"] == ANNEX_AUDIT_TRAIL}
    if mem.stage_dates and not at_annexures:
        if any(dates for dates in mem.stage_dates.values()):
            mem.mark(rule["id"])
            out.append(_finding(rule, None,
                                "No Audit Trail Review annexure found in PDF",
                                "Audit trail review missing",
                                "The batch had manufacturing activity but no Audit Trail Review "
                                "Annexure (Annexure No. 0302-SOP-QA-00061-xx) was found in the PDF. "
                                "EX-01/EX-02: When IT provides the electronic audit trail export "
                                "(DCS/balance/MES log), verify its data against the AT review checklist.",
                                None))
    return out
