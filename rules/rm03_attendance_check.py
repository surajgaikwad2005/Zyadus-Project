"""RM-03 - the signer was present on the sign date (attendance register)."""
from rules.common import finding, in_struck_table, is_sign_box, items, minutes, parse_date, sign_bbox


# ---------------------------------------------------------------- RM-03: attendance check
def attendance_check(rec, mem, rule):                                               # RM-03
    """RM-03: each operator who signed a step was present and on duty on that date.
    Identification priority: (1) P5 SigNet match (department + signature image) when score >= sign_match_min,
    (2) OCR name fuzzy match from attendance.py. Returns [] when attendance not configured."""
    if mem.attendance is None:
        return []
    out = []
    p5_sign = rec.get("p5_sign") or {}
    sign_min = float((rule.get("params") or {}).get("sign_match_min", 0.75))
    for idx, box in enumerate(items(rec, "sign_boxes")):
        if not is_sign_box(box) or not box.get("signed") or box.get("struck_off") or in_struck_table(rec, box):
            continue
        sign_date = parse_date(box.get("date"))
        if not sign_date:
            continue
        # Identify signer: prefer high-confidence SigNet result (P5), fall back to OCR name
        result = None
        p5 = p5_sign.get(idx)
        if p5 and p5.get("score", 0) >= sign_min:
            result = mem.attendance.check(p5["name"], sign_date)
        if result is None:
            name = box.get("name") or ""
            if name:
                result = mem.attendance.check(name, sign_date)
        if result is None:
            continue
        status, emp_id, matched = result
        mem.mark(rule["id"])
        label = box.get("label") or "Sign box"
        where = " / ".join(str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x) or "step"
        emp_ref = f"Emp. {emp_id}" if emp_id else "unknown ID"
        status_title = status.title()
        if status.lower() in {"absent", "leave", "weekly off"}:
            out.append(finding(rule, rec,
                               f"'{label}' signed by {matched} on {sign_date:%d/%m/%y}",
                               f"Signer was {status_title} on sign date",
                               f"{matched} ({emp_ref}) was {status_title} on {sign_date:%d/%m/%y} "
                               f"but signed '{label}' ({where})",
                               {"bbox": sign_bbox(box), "label": label, "row": box.get("row") or ""}, verify=True))
            continue
        # check wrong shift: step time outside the shift window
        step_time = box.get("time") or box.get("step_time")
        if step_time:
            mins = minutes(step_time)
            sh = mem.attendance.shift_hours(status)
            if mins is not None and sh is not None:
                start_m, end_m = sh[0] * 60, sh[1] * 60
                if not (start_m <= mins < end_m):
                    out.append(finding(rule, rec,
                                       f"'{label}' signed by {matched} at {step_time}",
                                       "Step signed outside working shift",
                                       f"{matched} worked {status_title} ({sh[0]:02d}:00–{min(sh[1], 24):02d}:00) "
                                       f"but signed '{label}' ({where}) at {step_time}",
                                       box, verify=True))
    return out
