"""Runs the rules: which function belongs to which rule, page by page, then the end checks (rules/final_rules.json).

Every rule has its own file in this folder; common.py holds what several rules share. Qwen only reads; every decision is
made by these functions."""
from rules import common, p17_linkage
from rules.common import *  # noqa: F401,F403
from rules.extra_rules import *  # noqa: F401,F403
from rules.p01_batch import *  # noqa: F401,F403
from rules.p02_signatures import *  # noqa: F401,F403
from rules.p03_completion_date import *  # noqa: F401,F403
from rules.p04_mfg_mixing import *  # noqa: F401,F403
from rules.p05_signature_log import *  # noqa: F401,F403
from rules.p06_limits import *  # noqa: F401,F403
from rules.p07_calculations import *  # noqa: F401,F403
from rules.p08_blanks import *  # noqa: F401,F403
from rules.p09_review import *  # noqa: F401,F403
from rules.p10_hold_time import *  # noqa: F401,F403
from rules.p11_printouts import *  # noqa: F401,F403
from rules.p12_polybag import *  # noqa: F401,F403
from rules.p13_corrections import *  # noqa: F401,F403
from rules.p14_sequence import *  # noqa: F401,F403
from rules.p15_all_pages import *  # noqa: F401,F403
from rules.p16_line_clearance import *  # noqa: F401,F403
from rules.rm03_attendance_check import *  # noqa: F401,F403

p17_linkage.register(form, finding, stage_of)      # noqa: F405
record_linkage_page = p17_linkage.record_linkage_page   # page pass (collection)
record_linkage_end = p17_linkage.record_linkage_end     # end check (findings)


# ---------------------------------------------------------------- RULE -> FUNCTION MAPS (which function runs for which rule)
PAGE_CHECKS = {
    "batch_same": batch_same, "all_pages": page_labels_collect, "signatures": signatures, "completion_date": completion_date, "mfg_vs_mixing": mfg_mixing_collect,
    "signature_log": signature_log, "parameters_in_limit": parameters_in_limit, "calculations": calculations,
    "no_blanks": no_blanks, "review": review, "hold_time": hold_time, "printout_vs_bmr": printout_vs_bmr,
    "qms_number": qms_number, "gdp_corrections": gdp_corrections, "sequence": sequence, "legible": legible,
    "area_certification": area_certification, "balance_calibration": balance_calibration,
    "material_expiry": material_expiry, "yield": yield_check, "units": units, "doc_review": doc_review,
    "polybag_signs": polybag_signs,
    "line_clearance": line_clearance_page, "record_linkage": record_linkage_page,
}
END_CHECKS = {
    "completion_date": completion_end, "mfg_vs_mixing": mfg_vs_mixing, "review": review_end,
    "batch_same": batch_end,
    "printout_vs_bmr": printout_end, "sequence": sequence_end,
    "cleaning_checklist": cleaning_checklist, "all_pages": all_pages,
    "record_linkage": record_linkage_end,
}


# ================================================================ driver
def remember(rec, mem):
    """Update the memory with this page (after its checks ran)."""
    f = form(rec)
    h = rec["ocr"]["header"]
    mem.page_texts[rec["page_no"]] = (rec["ocr"]["text"], f.get("page_type"))
    stage = stage_of(rec, mem)
    if stage:
        mem.page_stage[rec["page_no"]] = stage
    if f.get("page_type") in ("bmr_step", "dispensing") and stage:
        mem.current_stage = stage
        for s in items(rec, "steps"):
            d = parse_date(s.get("date"))
            if d:
                mem.stage_dates[stage].append((d, rec["page_no"]))


def check_page(rec, mem, rules):
    """All page rules on one page, in rule order. Returns the findings."""
    by_check = {r["check"]: r for r in rules}
    out = []
    for r in rules:
        fn = PAGE_CHECKS.get(r["check"])
        if not fn:
            continue
        if r["check"] == "signatures":
            out += fn(rec, mem, r, by_check.get("area_certification"), "polybag_signs" in by_check)
        elif r["check"] == "no_blanks":
            out += fn(rec, mem, r, by_check.get("signatures"), "polybag_signs" in by_check)
        else:
            out += fn(rec, mem, r)
    remember(rec, mem)
    return out


def check_end(mem, rules):
    out = []
    for r in rules:
        fn = END_CHECKS.get(r["check"])
        if fn:
            out += fn(mem, r)
    return out


def rule_status(rules, findings, mem, llm_on):
    failed = {}
    for f in findings:
        failed[f["rule_id"]] = failed.get(f["rule_id"], 0) + 1
    status = []
    for r in rules:
        if failed.get(r["id"]):
            st, note = "FAIL", f"{failed[r['id']]} finding(s)"
        elif mem.checked[r["id"]]:
            st, note = "PASS", f"checked {mem.checked[r['id']]} time(s)"
        elif not llm_on and r["check"] not in ("batch_same", "all_pages", "cleaning_checklist"):
            st, note = "NOT CHECKED", "LLM off"
        elif r["check"] == "signature_log" and mem.signature_logs and not any(a for _, _, a in mem.signature_logs):
            st, note = "NOT CHECKED", ("signature log(s) on page(s) " + ", ".join(str(p) for p, _, _ in mem.signature_logs)
                                       + " have no 'Activity Performed' column - person check not applied")
        elif r["check"] == "mfg_vs_mixing" and (mem.mfg or mem.mixing):
            st, note = "NOT CHECKED", ("no step mixing materials found" if mem.mfg else "batch mfg date not found")
        elif mem.partial and r["check"] in END_CHECKS:
            st, note = "NOT CHECKED", "needs the whole PDF"
        else:
            st, note = "NOT CHECKED", "no data for this rule on the pages read"
        status.append({"rule": r, "status": st, "note": note})
    return status
