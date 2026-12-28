"""P6 - parameters are within their limits."""
import re

from rules.common import (
    finding, footnoted, in_struck_table, is_printout, items, limit_range, limit_text, minutes, number,
    same_time_unit, within_limit)


def _limit_findings(rec, mem, rule, readings, error):
    out = []
    tol = float((rule.get("params") or {}).get("target_tolerance_pct", 2.0))
    for r in readings:
        if in_struck_table(rec, r, ("name",)):
            continue                                               # struck off / NA: not a value to check
        raw = str(r.get("value") or "")
        if r.get("unit") and not re.search(r"[A-Za-z]", raw):      # '600' + unit 'seconds' -> '600 seconds'
            raw = f"{raw} {r.get('unit')}"
        value = same_time_unit(raw, r.get("limit"))                # '300 Seconds' vs '03 - 11 Minutes' -> 5 min
        ok = within_limit(r.get("limit"), value, tol)
        if ok is None:
            continue
        mem.mark(rule["id"])
        v = number(r.get("value"))
        if not ok and v and v[0] > 0 and re.search(r"-\s*\d", str(r.get("limit"))) and                 within_limit(r.get("limit"), f"-{v[0]}", tol):          # e.g. DP "20" for "-20": minus not read
            mem.dropped.append({**finding(rule, rec, f"{r.get('name')}: {r.get('value')}", "Check by hand",
                                          f"Limit '{r.get('limit')}' is negative; the minus sign was probably not read", r),
                                "verified": "minus sign probably missed by the reader - check by hand"})
            continue
        if not ok and footnoted(rec, r.get("value")):     # '*180.0' + page note '* By mistake weight of 20 tablets
            mem.dropped.append({**finding(rule, rec, f"{r.get('name')}: {r.get('value')}", "Check by hand",  # written'
                                          "Value marked with a footnote the writer explained on the page", r),
                                "verified": "explained by the writer's own footnote on the page"})
            continue
        target = re.fullmatch(r"(?i)\s*(?:T\s*[:=]\s*)?(\d+(?:\.\d+)?)\s*[a-z%°. ]*", str(r.get("limit") or ""))
        vn = number(value)
        if not ok and target and vn and any(                # one target ('15 minutes') and the value is EXACTLY that
                abs(float(t[:i] + d + t[i + 1:]) - vn[0]) < 1e-9          # target with one digit changed (600 s =
                for t in [target.group(1)] for i, ch in enumerate(t) if ch.isdigit()  # 10 min vs '15'): the
                for d in "0123456789" if d != ch):                       # handwritten target was misread
            mem.dropped.append({**finding(rule, rec, f"{r.get('name')}: {r.get('value')}", "Check by hand",
                                          f"Value equals the limit '{r.get('limit')}' with one digit changed", r),
                                "verified": "the handwritten limit was probably misread - check by hand"})
            continue
        if not ok:
            unit = str(r.get("unit") or "").strip()
            row = f" ({r.get('row')})" if r.get("row") else ""
            allowed = limit_text(limit_range(r.get("limit"), tol))
            note = f" ({r['evidence_note']})" if r.get("evidence_note") else ""
            f = finding(rule, rec, f"{r.get('name')}{row}: {r.get('value')} {unit}".strip(), error,
                        f"Recorded {r.get('value')} {unit}{note}; limit '{r.get('limit')}' (allowed {allowed})"
                        .replace("  ", " "), r, verify=True)
            out.append({**f, "p6": {"name": r.get("name"), "row": r.get("row"), "limit": r.get("limit"), "tol": tol}})
    return out


def is_environment(r):
    return r.get("kind") == "environment" or re.search(r"(?i)temp|humid|\bRH\b|differential|\bDP\b|pressure", str(r.get("name")))


def parameters_in_limit(rec, mem, rule):                                            # P6 (process + environment)
    readings = items(rec, "readings")
    if not is_printout(rec):                                                        # BMR values for P11
        mem.bmr_readings += [(rec["page_no"], r) for r in readings if not is_environment(r)]
        for s in items(rec, "steps"):                                               # start / end times of steps
            for key, label in (("start", "Start Time"), ("end", "End Time")):
                if minutes(s.get(key)) is not None:
                    mem.bmr_readings.append((rec["page_no"], {"name": label, "value": s[key], "bbox": s.get("bbox"),
                                                              "step": s.get("name")}))
    return _limit_findings(rec, mem, rule, readings, "Parameter out of limit")
