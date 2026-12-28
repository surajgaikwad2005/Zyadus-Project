"""P9 - end-of-stage review (Production, QA)."""
import re

from rules.common import STAGE_ORDER, finding, form, norm, parse_date, stage_name, stage_of


# heading of an end-of-stage review block (not ordinary Checked by / Released by boxes inside a step)

# ---------------------------------------------------------------- P9: end-of-stage review
REVIEW_BLOCK = re.compile(r"(?i)review\s+of\s+(the\s+)?b\s*[mp]\s*r|batch\s+record\s+(is\s+)?review|"
                          r"record\s+review\s+and\s+release|for\s+next\s+stage|"
                          r"release\s+for\s+(granulation|compression|coating|inspection|packing|blending|filling)")


def review_issues(rv, stage, last_activity, params):
    """Problems of one end-of-stage review block -> [(error, finding text, reason)]. Used on the page read and again
    on the second look's reading. last_activity = (date, page) of the stage's last activity or None."""
    out = []
    prod, qa, rel = (parse_date(rv.get(k)) for k in ("production_review_date", "qa_review_date", "release_date"))
    # 1. both reviews signed and dated
    for who, sk, d in (("Production", "production_review_signed", prod), ("QA", "qa_review_signed", qa)):
        if not rv.get(sk):
            out.append(("Review not signed", f"{stage} review by {who} not signed",
                        f"'Reviewed by {who}' in the {stage} review is empty"))
        elif not d:
            out.append(("Review date missing", f"{stage} review by {who} signed, no date",
                        f"'Reviewed by {who}' is signed but not dated"))
    # 2. order: Production review -> QA review -> release
    for (an, a), (bn, b) in ((("Production review", prod), ("QA review", qa)), (("QA review", qa), ("Release", rel)),
                             (("Production review", prod), ("Release", rel))):
        if a and b and b < a and (a - b).days <= 300:                     # > 300 days = misread year
            out.append(("Review dates out of order", f"{stage}: {bn} {b:%d/%m/%y} before {an} {a:%d/%m/%y}",
                        f"{bn} must not be dated before {an}"))
    # 3. review / release not before the last activity of the stage
    if last_activity:
        last, page = last_activity
        early = [(name, d) for name, d in (("Production review", prod), ("QA review", qa), ("Release", rel))
                 if d and d < last and (last - d).days <= 300]
        if early:                                       # one finding listing every box dated before the activity
            out.append(("Review not in line with activity",
                        f"{stage}: " + ", ".join(f"{n} {d:%d/%m/%y}" for n, d in early),
                        f"Last {stage} activity is on {last:%d/%m/%y} (page {page}); "
                        + ", ".join(n for n, _ in early) + " must be on / after it"))
    # 4. release itself: released to a later stage, only after both reviews are signed
    released = rv.get("released_signed") or rel or "releas" in str(rv.get("decision") or "").lower() and         "not" not in str(rv.get("decision") or "").lower()
    if released:
        order = [s.lower() for s in params.get("stage_order") or STAGE_ORDER]
        rank = lambda x: next((i for i, s in enumerate(order) if s in str(x or "").lower()), None)
        a, b = rank(stage), rank(rv.get("released_to"))
        if a is not None and b is not None and b <= a:
            out.append(("Release decision not correct", f"{stage} released to {rv.get('released_to')}",
                        f"Released to '{rv.get('released_to')}', which is not a later stage than {stage}"))
        if not (rv.get("production_review_signed") and rv.get("qa_review_signed")):
            out.append(("Release decision not correct", f"{stage} released before the review was complete",
                        "Released although the Production and QA reviews are not both signed"))
    return out


def review(rec, mem, rule):                                                         # P9 (end-of-stage review box)
    rv = form(rec).get("review")
    if not isinstance(rv, dict) or rv.get("struck_off") is True:
        return []                                                   # no review block / struck off (NA)
    keys = ("production_review_signed", "qa_review_signed", "released_signed",
            "production_review_date", "qa_review_date", "release_date")
    if not any(rv.get(k) for k in keys):
        return []                                                   # no review block on this page
    if not (REVIEW_BLOCK.search(str(rv.get("heading") or "")) or REVIEW_BLOCK.search(rec["ocr"]["text"])):
        return []                                                   # ordinary sign boxes of a step, not a stage review
    mem.mark(rule["id"])
    params = rule.get("params") or {}
    m = re.search(r"(?i)reviewed\s+for\s+([A-Za-z /&]+?)\s+stage", rec["ocr"].get("text") or "")
    stage = (stage_name(m.group(1)) if m else None) or stage_name(rv.get("stage")) or stage_of(rec, mem) or "this stage"
    if stage_name(rv.get("released_to")) == stage and not m:          # read the released-to stage as the stage
        stage = stage_of(rec, mem) or "this stage"
    done = mem.stage_dates.get(stage, [])
    last = max(done) if done else None
    box = {"bbox": rv.get("bbox")}
    out = [finding(rule, rec, what, err, why, box, location="Review of BMR", verify=True)
           | {"p9": {"stage": stage, "last": [f"{last[0]:%d/%m/%Y}", last[1]] if last else None, "error": err}}
           for err, what, why in review_issues(rv, stage, last, params)]
    # release decision vs confirmed errors of the stage -> after the second look (release_decisions)
    if rv.get("released_signed") or parse_date(rv.get("release_date")):
        mem.releases.append({"stage": stage, "page": rec["page_no"], "bbox": rv.get("bbox"),
                             "to": rv.get("released_to") or "next stage"})
    # review sheet said to be attached -> must be in the PDF (end check)
    att = str(rv.get("review_sheet_attached") or "").lower()
    if "attach" in att and "not" not in att:
        mem.review_sheet_claims.append((stage, rec["page_no"]))
    return out


def merge_repeats(findings):
    """One finding per (page, rule, error, merge key): e.g. the same person in 3 rows of one table, or the same sign
    column missing a date in 15 rows. The rows are listed; the highlight covers all of them."""
    out, groups = [], {}
    for f in findings:
        key = f.get("merge_key")
        if not key or not isinstance(f["page"], int):
            out.append(f)
            continue
        k = (f["page"], f["rule_id"], f["error"], key)
        if k in groups:
            g = groups[k]
            g["_rows"].append(f.get("row_label") or "")
            b, n = g.get("bbox"), f.get("bbox")
            if isinstance(b, list) and isinstance(n, list) and len(b) == len(n) == 4:
                g["bbox"] = [min(b[0], n[0]), min(b[1], n[1]), max(b[2], n[2]), max(b[3], n[3])]
        else:
            groups[k] = {**f, "_rows": [f.get("row_label") or ""]}
            out.append(groups[k])
    for g in groups.values():
        all_rows = g.pop("_rows")
        if len(all_rows) > 1:
            rows = [str(r)[:40] for r in all_rows if r]
            g["finding"] += f" - {len(all_rows)} rows" + (": " + "; ".join(rows[:8]) + (" ..." if len(rows) > 8 else "")
                                                           if rows else "")
    return out


def release_decisions(findings, mem, rules):
    """P9: a stage released to the next stage while confirmed Critical / Major errors exist on its pages."""
    rule = next((r for r in rules if r["check"] == "review"), None)
    if not rule or not (rule.get("params") or {}).get("block_release_on_errors", False):
        return []                                       # user rule: P9 flags only what is wrong in the review block
    params = rule.get("params") or {}
    severities = params.get("release_severity", ["Critical", "Major"])
    ignore = set(params.get("release_ignore_rules", []))
    def confirmed(f):           # Python-certain, or the second look really confirmed it (not 'kept for QA')
        return not f.get("verify") or ("verified" in f and not re.search(r"(?i)kept for QA|check by hand|not readable",
                                                                         str(f.get("verified"))))
    out = []
    for rel in mem.releases:
        errors = [f for f in findings if isinstance(f["page"], int) and f["page"] <= rel["page"]
                  and mem.page_stage.get(f["page"]) == rel["stage"] and f["rule_id"] != rule["id"]
                  and f["rule_id"] not in ignore and f["rule"]["severity"] in severities and confirmed(f)]
        if errors:
            pages = sorted({f["page"] for f in errors})
            rules_hit = ", ".join(sorted({f["rule_id"] for f in errors}))
            out.append(finding(rule, rel["page"], f"{rel['stage']} released to {rel['to']}", "Release decision not correct",
                               f"Released although {len(errors)} Critical/Major finding(s) ({rules_hit}) exist on "
                               f"{rel['stage']} pages {pages[:10]}", {"bbox": rel["bbox"]}, location="Released by QA"))
    return out


def review_end(mem, rule):                                                          # P9 (review sheet attached?)
    out = []
    for stage, page in mem.review_sheet_claims:
        found = [p for p, (text, _) in mem.page_texts.items()
                 if "reviewsheet" in norm(text) and norm(stage) in norm(text)]
        if found:
            continue
        if not mem.partial:
            out.append(finding(rule, page, f"{stage} review sheet marked 'Attached'", "Review sheet not found",
                               f"No 'Review Sheet for {stage}' page found in the PDF", location="Review Sheet Attachment"))
    return out
