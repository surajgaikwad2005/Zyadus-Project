"""P13 - overwriting / corrections (GDP)."""
import re

from rules.common import SIGN_FIELD, finding, in_struck_table, items, norm, parse_date


# ---------------------------------------------------------------- P13: overwriting / GDP corrections
def _correction_findings(rec, mem, rule, issues, error):
    out = []
    for c in items(rec, "corrections"):
        if c.get("issue") in issues:
            out.append(finding(rule, rec, f"{c.get('field')}: {c.get('seen') or c.get('issue')}", error,
                               f"{c.get('issue').replace('_', ' ')}: {c.get('seen') or ''}".strip(), c, verify=True))
    mem.mark(rule["id"])
    return out


def gdp_corrections(rec, mem, rule):                                                # P13
    """Corrections from the focused correction check (main.py -> rec['p13']); typos from the page read."""
    out = []
    found = rec.get("p13")
    signed_ok = (rule.get("params") or {}).get("signed_correction_ok", True)
    signed_vals = set()                                             # digits of signed corrections (skip below too)
    if found is not None:
        mem.mark(rule["id"])
        for c in found:
            method = str(c.get("method") or "").lower()
            where = c.get("field") or "entry"
            old, new = str(c.get("old_value") or "").strip(), str(c.get("new_value") or "").strip()
            proof = str(c.get("evidence") or c.get("seen") or "")
            text = f"{where} {old} {new} {proof}"
            if str(c.get("confidence") or "").lower() != "high":
                continue                                            # only changes Qwen is sure about
            if c.get("asterisk") or "*" in f"{old}{new}{proof}":
                continue                                            # '*' next to it = justified correction (GDP)
            is_date = bool(parse_date(new) and (parse_date(old) or old.lower() == "unreadable"))
            if not is_date and (SIGN_FIELD.search(text) or re.search(r"(?i)\bsign|initial", text)):
                continue                                            # signature strokes are excluded (dates are not)
            if re.search(r"(?i)\bN\s*/?\s*A\b|\btick|check\s*box|\bunit\b", text):
                continue                                            # NA strike-off, ticks, units: not a value change
            if parse_date(new) and not is_date and not re.search(r"(?i)date", str(where)):
                continue                                            # date written next to a strike-off / sign
            if not new or norm(old) == norm(new):
                continue                                            # no new value, or same value retraced
            if signed_ok and c.get("initials") and (parse_date(c.get("date")) or str(c.get("reason") or "").strip()):
                signed_vals.add(re.sub(r"\D", "", f"{old}{new}"))
                continue                                            # correction signed + dated / remarked = accepted
            if "over" in method:
                if not old or old.lower() in ("unknown", "none", "-"):
                    continue                                        # overwriting must show the old value
                out.append(finding(rule, rec, f"{where}: '{new}' written over '{old}'", "Overwriting",
                                   f"{proof} - a correction must be a single line through the old value with "
                                   f"initials and date", c, verify=True))
            elif "scribbl" in method:
                out.append(finding(rule, rec, f"{where}: old value scribbled out, '{new}' written", "Overwriting",
                                   f"{proof} - the old value must stay readable (single line, initials, date)",
                                   c, verify=True))
            elif "strike" in method and old and not (c.get("initials") and parse_date(c.get("date"))):
                missing = " and ".join(x for x, ok in (("initials", c.get("initials")),
                                                         ("date", parse_date(c.get("date")))) if not ok)
                out.append(finding(rule, rec, f"{where}: '{old}' struck, '{new}' written",
                                   "Correction without sign/date", f"Correction has no {missing}", c, verify=True))
    # two different numbers read in ONE value cell (e.g. "60 50", "4/6") = one written over the other -> candidate
    seen = {norm(f.get("finding")) for f in out}
    for c in items(rec, "calculations") + items(rec, "readings"):
        if in_struck_table(rec, c, ("label", "name")):
            continue
        val = str(c.get("written_result") if "written_result" in c else c.get("value") or "")
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:/|\s)\s*(\d+(?:\.\d+)?)\s*", val)
        if m and any(m.group(1) in s and m.group(2) in s for s in signed_vals):
            continue                                                # same change was signed + dated: accepted
        if m and m.group(1) != m.group(2) and not re.search(r"(?i)date|time|ratio", str(c.get("label") or c.get("name"))):
            where = c.get("label") or c.get("name") or "value"
            f = finding(rule, rec, f"{where}: '{m.group(2)}' written over '{m.group(1)}'", "Overwriting",
                        f"Two different values ({m.group(1)} and {m.group(2)}) are written in one cell - one is written "
                        f"over the other; a correction must be a single line through the old value with initials and date",
                        c, verify=True)
            if norm(f["finding"]) not in seen:
                out.append(f)
    # (no 'typo' findings: P13 = overwriting / correction method only; a guessed typo is a reading question)
    return out
