"""P10 - hold time."""
import re

from rules.common import clean_sign, finding, items, number, parse_date


# ---------------------------------------------------------------- P10: hold time
DURATION_UNITS = [(r"months?|mon\b", 24 * 30), (r"weeks?|wks?", 24 * 7), (r"days?|d\b", 24),
                  (r"hours?|hrs?|h\b", 1), (r"minutes?|mins?", 1 / 60)]


def duration_hours(text):
    """'01 day' 24 · '15 Days' 360 · '2 days 4 hrs' 52 · '48:00 hrs' 48 · 'NMT 72 hrs' 72 · '15' (no unit = days) 360.
    NA / dash / empty -> None."""
    t = clean_sign(text).lower().replace(",", " ")
    if not t.strip() or re.fullmatch(r"\s*(na|n/a|-+|nil)\s*", t):
        return None
    m = re.search(r"(\d{1,3}):(\d{2})\s*(?:hrs?|hours?|h)\b", t)                       # 48:00 hrs
    if m:
        return int(m.group(1)) + int(m.group(2)) / 60
    total, found = 0.0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+\.?)?", t):
        factor = next((f for rx, f in DURATION_UNITS if unit and re.fullmatch(rx, unit.strip("."))), None)
        if factor is not None:
            total, found = total + float(num) * factor, True
    if found:
        return total
    n = number(t)
    return n[0] * 24 if n else None                                         # printed hold tables count in days


def _digit_missed(h, d1, period):
    """'5/04/23' to '20/04/23' with '5 days' written: the first digit of the day was not read (15/04/23).
    True when the from date has a one-digit day and a 1 or 2 in front makes the dates agree with the written period."""
    text = str(h.get("from_date") or "").strip()
    if period is None or d1 is None or not re.match(r"[1-9](?!\d)", text):
        return False
    tries = [parse_date(first + text) for first in "12"]
    return any(d and d <= d1 and abs((d1 - d).days * 24 - period) <= 24 for d in tries)


def hold_time(rec, mem, rule):                                                      # P10
    """ONLY: the Hold Time Period of each hold-time-table row must not exceed its Standard Period."""
    out = []
    for h in items(rec, "hold_times"):
        period, standard = duration_hours(h.get("recorded")), duration_hours(h.get("limit"))
        d0, d1 = parse_date(h.get("from_date")), parse_date(h.get("to_date"))
        by_dates = (d1 - d0).days * 24 if d0 and d1 and 0 <= (d1 - d0).days <= 400 else None
        if standard is None or (period is None and by_dates is None):
            continue                                                # empty / NA: not judged here (blank = P8)
        mem.mark(rule["id"])
        # the dates of the row are a second source: written period empty / smaller than the dates show
        if by_dates is not None and by_dates > standard + 24 and (period is None or by_dates > period + 24):
            if period is not None and period <= standard + 1e-9 and _digit_missed(h, d1, period):
                mem.dropped.append({**finding(rule, rec, f"{h.get('label') or 'Hold time'}: {h.get('from_date')} to "
                                              f"{h.get('to_date')}", "Check by hand", "", h),
                                    "verified": "one-digit day - with its first digit the dates agree with the written "
                                                "period, probably a digit not read"})
                continue
            f = finding(rule, rec, f"{h.get('label') or 'Hold time'}: {h.get('from_date')} to {h.get('to_date')}",
                        "Hold time exceeded",
                        f"From {h.get('from_date')} to {h.get('to_date')} is {by_dates // 24:g} days - more than the "
                        f"standard period {h.get('limit')} ({standard / 24:g} days); written period: "
                        f"{h.get('recorded') or 'none'}", h, verify=True)
            out.append({**f, "p10": {"label": h.get("label"), "recorded": f"{by_dates // 24:g} days",
                                     "limit": h.get("limit")}})
            continue
        if period is None:
            continue
        if period > standard + 1e-9 and re.search(r"(?<!\d)\d{3}:\d{2}(?!\d)", str(h.get("recorded") or "")) and (by_dates is None or by_dates + 24 < period):
            mem.dropped.append({**finding(rule, rec, f"{h.get('label') or 'Hold time'}: {h.get('recorded')}", "Check by hand", "", h),       # '00:00' read as '100:00'
                                "verified": "three digits before the ':' and the dates do not show such a long time - probably a clock time misread"})
            continue
        if period > standard + 1e-9:
            f = finding(rule, rec, f"{h.get('label') or 'Hold time'}: {h.get('recorded')}", "Hold time exceeded",
                        f"Hold time period {h.get('recorded')} ({period:g} h) is more than the standard period "
                        f"{h.get('limit')} ({standard:g} h)", h, verify=True)
            out.append({**f, "p10": {"label": h.get("label"), "recorded": h.get("recorded"), "limit": h.get("limit")}})
    return out
