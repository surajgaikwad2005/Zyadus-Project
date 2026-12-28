"""P5 - the signer is in the signature log."""
import re

from rules.common import (
    finding, form, in_struck_table, is_bmr_page, is_sign_box, items, norm, parse_date, sig_log, stage_name)
from rules.rm03_attendance_check import attendance_check


QA_ROLE = re.compile(r"(?i)\bQA\b|IPQA|quality")


def has_activity(log):
    cols = " ".join(map(str, log.get("columns") or []))
    return bool(log.get("has_activity_column")) or bool(re.search(r"(?i)activit", cols))


def p5_assignments(records):
    """Which signature log each signed box is checked against (only logs WITH an 'Activity Performed' column).
    ONLY BMR pages (BMR title block in the header): the latest log before the page (Dispensing log, then the
    Granulation / Blending log, ...). Annexures / attachments / printouts are not checked (user rule).
    Returns {page_no: {log_page: [box index, ...]}} and {log_page: log}; every row has '_page' = its log page."""
    logs, active, out = {}, None, {}
    for rec in records:
        log = sig_log(rec)
        if log and has_activity(log):
            logs[rec["page_no"]] = {**log, "rows": [{**r, "_page": rec["page_no"]} for r in log_rows(log)]}
            active = rec["page_no"]
        if not is_bmr_page(rec) or active is None:
            continue                                    # not a BMR page / before the first log: not checked
        for i, box in enumerate(items(rec, "sign_boxes")):
            if not box.get("signed") or box.get("struck_off") or not is_sign_box(box):
                continue
            out.setdefault(rec["page_no"], {}).setdefault(active, []).append(i)
    if not logs:
        return {}, {}
    logs[0] = {"title": "all signature logs", "rows": [r for lp in sorted(logs) for r in logs[lp]["rows"]]}
    return out, logs


def log_stage(log, params):
    """Stage of a signature log: named in its title ('5.0 GRANULATION STAGE / 5.1 SIGNATURE LOG', 'AREA:
    DISPENSING'), else the stage most of its rows' activities match (stage_activity in the rules JSON)."""
    s = stage_name(log.get("title") or "")
    if s:
        return s
    count = {}
    for r in log_rows(log):
        for st, rx in (params.get("stage_activity") or {}).items():
            if re.search(rx, str(r.get("activity") or ""), re.I):
                count[st] = count.get(st, 0) + 1
    return max(count, key=count.get) if count else None


def expected_activity(box, rec, params, log=None):
    """Regex of the log 'Activity Performed' a signer of this box must have, or None (no expectation).
    From rules JSON: box text (e.g. calculation -> 'calculat'), QA box -> QA activity, else the stage of the box /
    page (e.g. Dispensing -> 'dispens'). A box open to Production AND QA accepts both."""
    text = f"{box.get('label')} {box.get('section')}"
    label = str(box.get("label") or "")
    qa_label = re.search(params.get("qa_box", r"\bQA\b|IPQA"), label, re.I)
    ops_label = re.search(params.get("ops_box", "production|warehouse"), label, re.I)
    # 1. the TASK of the box (rules JSON box_activity, e.g. calculat): from the box text, the page's printed text
    #    ('CALCULATION OF QUANTITY ...' above a '4.2 POTENCY ADJUSTMENT' box) or calculations found on the page
    page_text = f"{form(rec).get('title') or ''} {(rec.get('ocr') or {}).get('text') or ''}"
    has_calc = bool(items(rec, "calculations"))
    task = [act for key, act in (params.get("box_activity") or {}).items()
            if re.search(key, text, re.I) or re.search(key, page_text, re.I) or (has_calc and re.search(key, "calculat"))]
    # 2. the STAGE: user rule - a BMR signature log applies to every BMR page until the next log -> the LOG's stage
    #    (its title, else the stage most of its activities belong to), never a stage named in the box heading
    #    ('Batch Record Review and Release for Compression' signed by the granulation people = granulation log)
    stage = log_stage(log, params) if log else None
    stage = stage or stage_name(text) or stage_name(form(rec).get("stage"))
    stage_act = (params.get("stage_activity") or {}).get(stage)
    qa_act = params.get("qa_activity", "QA")
    # 3. a person of the box's department logged for ANY of: the box's task, the log's stage (Production /
    #    Warehouse boxes), a QA activity (QA boxes)
    if qa_label and not ops_label:
        parts = task + [qa_act]
    elif ops_label and not qa_label:
        parts = task + [stage_act]
    else:
        parts = task + [stage_act, qa_act]
    return "|".join(dict.fromkeys(p for p in parts if p)) or None


def log_rows(log):
    return [r for r in log.get("rows") or [] if isinstance(r, dict) and (r.get("name") or r.get("emp_id"))]


def rows_for_activity(rows, activity):
    """1-based numbers of the log rows whose 'Activity Performed' matches (all rows if no expectation)."""
    return [i for i, r in enumerate(rows, 1) if not activity or re.search(activity, str(r.get("activity")), re.I)]


def name_matches(written, rows):
    """Log rows (1-based) whose name fits the name / initials written in the sign box ('Roh' -> Rohit,
    'RK' -> Ranjan Kumar). Empty when nothing readable is written."""
    t = re.sub(r"[^a-z]", "", str(written or "").lower())
    if len(t) < 2 or t in ("na", "sign", "signature", "illegible"):
        return []
    out = []
    for i, r in enumerate(rows, 1):
        words = [w for w in re.findall(r"[a-z]+", str(r.get("name") or "").lower()) if len(w) > 1]
        if not words:
            continue
        initials = "".join(w[0] for w in words)
        if (len(t) >= 3 and any(w.startswith(t) or (len(w) >= 3 and t.startswith(w)) for w in words)) \
                or t == initials or (len(t) >= 4 and t in "".join(words)):
            out.append(i)
    return out


def unknown_name(written, rows, min_letters=5):
    """True when the box has a CLEAR written name (min_letters+ letters, one word or more) that fits nobody in the
    logs: no name / initials match and no log name word starting with its first 3 letters ('Suraj' vs Rohit,
    Kamal Sharma ...). Short or unreadable marks ('D', 'Roh', 'Nitm', 'ILLEGIBLE') -> False (not judged)."""
    t = re.sub(r"[^a-z]", "", str(written or "").lower())
    if len(t) < min_letters or t in ("illegible", "unreadable", "signature", "signed") or re.search(r"[\d/\[]", str(written)):
        return False                                    # short / unreadable / mixed with digits ('1Bnwln', 'MU/JAS')
    if name_matches(written, rows):
        return False
    first = re.findall(r"[a-z]+", str(written).lower())[0][:3]
    words = {w for r in rows for w in re.findall(r"[a-z]+", str(r.get("name") or "").lower()) if len(w) > 1}
    return bool(words) and not any(w.startswith(first) for w in words)


DEPTS = {"qa": re.compile(r"(?i)\bQA\b|IPQA|quality"), "warehouse": re.compile(r"(?i)war\w\s*\w{0,3}ouse|\bWH\b|stores?\b"),
         "production": re.compile(r"(?i)production|\bprod\b|\bPD\b|manufactur")}


def box_depts(box):
    """Departments NAMED on the sign box itself ('Checked By (Production / Warehouse)' -> {production, warehouse},
    'Reviewed By QA' -> {qa}). Empty for a plain 'Done By' / 'Verified By' -> user rule: not verified (P5)."""
    text = str(box.get("label") or "")
    if re.search(r"/\W*$", text) and not re.search(r"(?i)sign\W*$", text):
        return set()                                    # 'Released By (Production /': OCR lost the rest of the list
    return {d for d, rx in DEPTS.items() if rx.search(text)}


def person_depts(row):
    """Departments of one log person, from the Department column (else the activity text)."""
    text = str(row.get("department") or "") or str(row.get("activity") or "")
    found = {d for d, rx in DEPTS.items() if rx.search(text)}
    return found or ({"qa"} if QA_ROLE.search(str(row.get("activity") or "")) else {"production"})


def box_role(box):
    """'qa' / 'ops' expected for this sign box, or None when the label allows both (e.g. Production/QA)."""
    d = box_depts(box)
    if not d:
        return None
    return "qa" if d == {"qa"} else "ops" if "qa" not in d else None


def person_role(row):
    return "qa" if "qa" in person_depts(row) else "ops"


def year_fixed(box, rows):
    """Sign date whose YEAR alone is off ('22/06/14' for 22/06/24 - a handwritten 2 read as 1): with the year of the
    log dates it falls within 30 days of them -> the box with that year. Anything else unchanged."""
    signed = parse_date(box.get("date"))
    dates = sorted(d for d in (parse_date(r.get("date")) for r in rows) if d)
    if not signed or not dates:
        return box
    mid = dates[len(dates) // 2]
    if signed.year == mid.year:
        return box
    try:
        fixed = signed.replace(year=mid.year)
    except ValueError:
        return box
    if min(abs((fixed - d).days) for d in dates) <= 30:
        return {**box, "date": f"{fixed:%d/%m/%y}", "date_read": box.get("date")}
    return box


def p5_candidates(box, rows, log_page, activity=None):
    """(status, role text, logs text, extra): 'ok' = at least one person of the box's DEPARTMENT doing the box's
    ACTIVITY signed the log on / before the sign date; 'none' = no person of that department; 'activity' = people of
    that department, but none logged for this activity; 'late' = all of them signed the log after the sign date
    (extra = earliest log date); 'misread' = sign date far from every log date."""
    depts, signed = box_depts(box), parse_date(box.get("date"))
    want = " / ".join(d.upper() if d == "qa" else d.title() for d in sorted(depts)) or "any department"
    logs_txt = (f"signature log page {log_page}" if log_page
                else "signature logs (pages " + ", ".join(str(p) for p in sorted({r.get('_page') for r in rows})) + ")")
    of_role = [r for r in rows if not depts or person_depts(r) & depts]
    unread = lambda r: r.get("department_read") is False and not QA_ROLE.search(str(r.get("activity") or ""))
    if not of_role:
        # somebody's department could not be read: nobody can say that this department is missing in the log
        return "ok" if any(map(unread, rows)) else "none", want, logs_txt, None
    if activity and any(str(r.get("activity") or "").strip() for r in of_role) and not any(str(r.get("activity") or "").strip() in ("", "?") for r in of_role):
        doing = [r for r in of_role if re.search(activity, str(r.get("activity") or ""), re.I)]
        if not doing:
            return "activity", want, logs_txt, activity
        of_role = doing
    all_dates = sorted(d for d in (parse_date(r.get("date")) for r in rows) if d)
    mid = all_dates[len(all_dates) // 2] if all_dates else None
    if any(mid and parse_date(r.get("date")) and abs((parse_date(r.get("date")) - mid).days) > 30 for r in of_role):
        return "ok", want, logs_txt, None                               # a log date misread: cannot judge -> OK
    dates = [d for d in (parse_date(r.get("date")) for r in of_role) if d]
    if not signed or not dates:
        return "ok", want, logs_txt, None
    if min(abs((signed - d).days) for d in dates) > 30:                  # e.g. '10/04/24' for 20/06/24
        return "misread", want, logs_txt, None
    if any(d <= signed for d in dates):
        return "ok", want, logs_txt, None
    return "late", want, logs_txt, min(dates)


def signature_log(rec, mem, rule):                                                  # P5
    out = []
    log = sig_log(rec)
    if log:
        mem.signature_logs.append((rec["page_no"], log.get("title") or "signature log", has_activity(log)))
    boxes = list(items(rec, "sign_boxes"))          # own copy: year fixes stay inside P5
    checked = set()
    # 1. the log that applies (main.py) must have a person of the box's role who signed the log on / before the sign
    #    date. One or more such people -> OK (no error). None -> error.
    for m in rec.get("p5_boxes") or []:
        if not 0 <= m["index"] < len(boxes) or not log_rows(m["log"]):
            continue
        boxes[m["index"]] = box = year_fixed(boxes[m["index"]], log_rows(m["log"]))   # '22/06/14' -> 22/06/24
        if not box_depts(box):
            continue                                    # plain 'Done By' (no department on the box): not verified
        checked.add(m["index"])
        mem.mark(rule["id"])
        act = expected_activity(box, rec, rule.get("params") or {}, m["log"])
        res = p5_candidates(box, log_rows(m["log"]), m["log_page"], act)
        if res[0] == "late":
            signed = parse_date(box.get("date"))
            row_dates = [parse_date(b.get("date")) for b in boxes if b is not box and norm(b.get("row")) == norm(box.get("row"))
                         and norm(box.get("row"))] + [parse_date(box.get("row_date"))]
            if any(d and d >= res[3] and (d - signed).days > 3 for d in row_dates):
                res = ("misread",) + tuple(res[1:])   # the row's other dates are after the log: date misread
            # only a day before the log (20/06 vs log 21/06): one digit misread (0 / 1) is far more likely than a
            # real early sign -> check by hand, not an error. Days from the rules JSON (late_check_days, 0 = off).
            elif signed and (res[3] - signed).days <= int((rule.get("params") or {}).get("late_check_days", 1)):
                res = ("misread",) + tuple(res[1:])
            else:
                # user rule: a sign dated BEFORE the log in force even started (before ANY person of it signed, e.g.
                # 04/04 on an end-of-batch attachments page vs an inspection log from 16/04) is not judged against
                # that log -> no error. A late sign inside a running log (log started, this department later) stays.
                log_start = min((d for d in (parse_date(r.get("date")) for r in log_rows(m["log"])) if d), default=None)
                if signed and log_start and signed < log_start:
                    continue
        if res[0] not in ("ok", "misread") and m["log_page"] and m.get("all"):
            res2 = p5_candidates(box, log_rows(m["all"]), 0, act)    # e.g. a Dispensing box on a later BMR page
            res = res2 if res2[0] in ("ok", "misread") else res
        status, want, logs_txt, extra = res
        where = f"'{box.get('label')}' ({box.get('section') or box.get('row') or 'this page'})"
        keys = {"merge_key": (want, box.get("label")), "row_label": box.get("row")}
        # written name: the box passed on department / date, but a CLEAR name is written in it (>= name_check_letters
        # letters, e.g. 'Suraj') that fits nobody in any signature log -> check by hand (short marks 'D' / 'Roh' skipped)
        params = rule.get("params") or {}
        if status == "ok" and params.get("name_check_as", "off") != "off" and \
                unknown_name(box.get("name"), log_rows(m.get("all") or m["log"]),
                                           int(params.get("name_check_letters", 5))):
            what = f"{where}: name '{box.get('name')}' not in the signature log"
            if params.get("name_check_as", "error") == "error":          # rules JSON: error | check
                out.append({**finding(rule, rec, what, "Signer not in signature log",
                                      f"Name '{box.get('name')}' written in the box is not in the signature log.", box),
                            **keys})
            else:
                mem.dropped.append({**finding(rule, rec, what, "Check by hand",
                                              f"Name '{box.get('name')}' written in the box is not in the signature "
                                              f"log. Check by hand.", box),
                                    "verified": "written name not found in any signature log - check by hand"})
        # optional signature match ([run] signature_match, signature_match.py): the box passed on department / date,
        # but its signature looks like NONE of the registered people of that department -> check by hand only
        sm = (rec.get("p5_sign") or {}).get(m["index"])
        low = float((rule.get("params") or {}).get("sign_match_min", 0.75))
        if status == "ok" and sm and sm.get("score", 1) < low:
            mem.dropped.append({**finding(rule, rec, f"{where}: signature does not match the signature log",
                                          "Check by hand",
                                          f"Signature does not look like any registered {want} person in the "
                                          f"{logs_txt} (closest: {sm.get('name')}, {sm.get('score'):.2f}). Check by hand.",
                                          box),
                                "verified": f"signature match {sm.get('score'):.2f} < {low:.2f} - check by hand"})
        if status == "none":
            out.append({**finding(rule, rec, f"{where}: no {want} person in the signature log", "Not in signature log",
                                  f"No {want} person is in the {logs_txt}.", box), **keys})
        elif status == "activity":
            out.append({**finding(rule, rec, f"{where}: no {want} person logged for this activity",
                                  "Wrong person for activity",
                                  f"No {want} person is logged for {_activity_name(extra, rule)} in the {logs_txt}.",
                                  box), **keys})
        elif status == "misread":
            mem.dropped.append({**finding(rule, rec, f"{where}: sign date read as {box.get('date')}", "Check by hand",
                                          f"Sign date {box.get('date')} looks misread. Check by hand.", box),
                                "verified": "date probably misread - check by hand"})
        elif status == "late":
            signed = parse_date(box.get("date"))
            out.append({**finding(rule, rec, f"{where} signed on {signed:%d/%m/%y}", "Signed before signing the log",
                                  f"Signed on {signed:%d/%m/%y}, but the first {want} person joined the "
                                  f"{logs_txt} on {extra:%d/%m/%y}.", box, verify=True), **keys,
                        "p5d": {"earliest": f"{extra:%d/%m/%Y}"}})
    # 2. sign date in line with the activity: not before the date of its own step / row (else the page's first step)
    step_dates = [d for d in (parse_date(s.get("date")) for s in items(rec, "steps")) if d]
    for i, box in enumerate(boxes):
        if i not in checked:
            continue                                    # P5 applies only where a signature log with activity exists
        if box.get("struck_off") or in_struck_table(rec, box):
            continue                                    # sign of an NA strike-off: no activity happened to be in line with
        signed_on = parse_date(box.get("date"))
        act = parse_date(box.get("row_date")) or (min(step_dates) if step_dates else None)
        gap = (act - signed_on).days if signed_on and act else 0
        if 0 < gap <= int((rule.get("params") or {}).get("late_check_days", 1)):
            mem.dropped.append({**finding(rule, rec, f"'{box.get('label')}' signed on {signed_on:%d/%m/%y}",
                                          "Check by hand", f"Signed one day before the step date {act:%d/%m/%y}. "
                                          f"One date is probably misread.", box),
                                "verified": "one day apart (18 / 19) - date probably misread, check by hand"})
            continue
        if signed_on and act and 0 < gap <= 300:
            out.append(finding(rule, rec, f"'{box.get('label')}' signed on {signed_on:%d/%m/%y}",
                               "Sign date not in line with activity",
                               f"Signed on {signed_on:%d/%m/%y}, before the step date {act:%d/%m/%y}.", box, verify=True))
    # attendance check is part of P5: signer must have been present and on duty on the sign date
    out += attendance_check(rec, mem, rule)
    return out


def _activity_name(activity, rule):
    """Readable activity for the reason text: the stage whose regex this is, else the regex itself."""
    params = rule.get("params") or {}
    for stage, rx in (params.get("stage_activity") or {}).items():
        if rx == activity:
            return stage
    return "QA / IPQA" if activity == params.get("qa_activity") else activity.split("|")[0]
