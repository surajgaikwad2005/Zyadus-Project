"""Extra rules (not P1 - P17)."""
import re

from rules.common import finding, form, is_certification, items, keywords_found, page_date, parse_date, within_limit
from rules.p13_corrections import _correction_findings


# ---------------------------------------------------------------- QMS number (rule removed 2026-11-30, not used)
def qms_number(rec, mem, rule):                                                     # (not used)
    q = form(rec).get("qms") or {}
    events = [e for e in (q.get("events") or []) if isinstance(e, dict) and str(e.get("text") or "").strip()
              and not re.fullmatch(r"(?i)\s*(n\.?\s*/?\s*a\.?|nil|none|-+)\s*", str(e.get("text")))]
    if not q.get("events_mentioned") or form(rec).get("page_struck"):
        return []
    mem.mark(rule["id"])
    numbers = [n for n in (q.get("numbers") or []) if re.search(r"\d", str(n)) and
               not re.fullmatch(r"(?i)\s*n\.?\s*/?\s*a\.?\s*", str(n))]
    if numbers:
        return []
    what = "; ".join(f"{e.get('text')}" + (f" ({e.get('where')})" if e.get("where") else "") for e in events[:3])
    box = next((e for e in events if e.get("bbox")), {})
    return [finding(rule, rec, f"Event recorded without a QMS number: {what or 'event'}"[:160], "QMS number missing",
                    f"Event '{what or 'deviation / breakdown / OOS / OOT'}' is written but no QMS / deviation number "
                    f"is recorded", box, location="event / GMP tracker", verify=True)]


# ---------------------------------------------------------------- S1 / S9: extra rules (not P1-P15)
def legible(rec, mem, rule):                                                        # S1
    out = _correction_findings(rec, mem, rule, ("illegible",), "Illegible entry")
    for r in items(rec, "readings"):
        if str(r.get("value")).upper() == "ILLEGIBLE":
            out.append(finding(rule, rec, f"{r.get('name')} cannot be read", "Illegible entry",
                               "The written value cannot be read", r, verify=True))
    return out


def units(rec, mem, rule):                                                          # S9
    return _correction_findings(rec, mem, rule, ("wrong_unit",), "Wrong unit / figures")


# ---------------------------------------------------------------- S4 - S10: extra rules (not P1-P15)
def area_certification(rec, mem, rule):                                             # S4
    out = []
    for box in items(rec, "sign_boxes"):
        if not is_certification(box, rule):
            continue
        mem.mark(rule["id"])
        if not box.get("signed") and not box.get("struck_off"):
            out.append(finding(rule, rec, f"'{box.get('label')}' in {box.get('section')} is not signed",
                               "Certification not signed", f"Area / equipment certification box '{box.get('label')}' is empty",
                               box, verify=True))
    return out


def balance_calibration(rec, mem, rule):                                            # S5
    out = []
    for b in items(rec, "balances"):
        due, used = parse_date(b.get("calibration_due")), parse_date(b.get("date_used")) or page_date(rec)
        if due and used:
            mem.mark(rule["id"])
            if due < used:
                out.append(finding(rule, rec, f"Balance {b.get('id')} calibration due {due:%d/%m/%y}", "Calibration expired",
                                   f"Used on {used:%d/%m/%y}, calibration due {due:%d/%m/%y}", b, verify=True))
    return out


def material_expiry(rec, mem, rule):                                                # S6
    out = []
    for m in items(rec, "materials"):
        exp, used = parse_date(m.get("retest_or_expiry_date")), parse_date(m.get("date_used")) or page_date(rec)
        if exp and used:
            mem.mark(rule["id"])
            if exp < used:
                out.append(finding(rule, rec, f"{m.get('name')} retest/expiry {exp:%d/%m/%y}", "Material expired",
                                   f"Used on {used:%d/%m/%y}, retest/expiry {exp:%d/%m/%y}", m, verify=True))
    return out


def yield_check(rec, mem, rule):                                                    # S7
    out = []
    for y in items(rec, "yields"):
        ok = within_limit(y.get("limit"), y.get("value"))
        if ok is None:
            continue
        mem.mark(rule["id"])
        if not ok:
            out.append(finding(rule, rec, f"{y.get('label')}: {y.get('value')}", "Yield out of limit",
                               f"Yield {y.get('value')} against limit '{y.get('limit')}' - deviation needed", y, verify=True))
    return out


def doc_review(rec, mem, rule):                                                     # S10
    out = []
    for d in items(rec, "doc_review"):
        mem.mark(rule["id"])
        if d.get("compliance_filled") is False:
            out.append(finding(rule, rec, f"Observation '{d.get('observation')}' has no compliance", "Observation not complied",
                               "Compliance column is empty for this observation", d, verify=True))
    return out


# ---------------------------------------------------------------- S8: extra rule (not P1-P15)
def cleaning_checklist(mem, rule):                                                  # S8
    return _present(mem, rule, "cleaning_checklist", "Cleaning checklist not found",
                    "No equipment cleaning checklist / cleaned status label page")


def _present(mem, rule, page_type, error, evidence):
    found = keywords_found(mem, (rule.get("params") or {}).get("keywords", []), (page_type,))
    if found:
        mem.mark(rule["id"])
        return []
    if mem.partial:
        return []                                                                   # may be on pages not processed
    mem.mark(rule["id"])
    return [finding(rule, None, error, error, evidence)]
