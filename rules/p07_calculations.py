"""P7 - calculations: Python puts the read values into the formula and compares."""
import re

from rules import common
from rules.common import (
    FOOT_MARK, clean_sign, digit_fixes, evaluate, finding, in_struck_table, items, misread_explains, number,
    rounding_explains, rowref_explains, time_inputs, within_limit)


CLOCK_TOL_MIN = 0.0     # set from the P7 rule params (clock_tolerance_min); 0 = strict: End - Start exactly


def result_ok(value, result, decimals, r_unit=None):
    """Computed vs written result. Rounding to the written decimals is fine. For durations from clock times the
    allowed difference is CLOCK_TOL_MIN minutes (user rule: 0 - '14:27' -> '14:29' is 120 seconds, 150 is wrong)."""
    tol = 10 ** -decimals + 1e-9
    if r_unit and CLOCK_TOL_MIN:
        tol = max(tol, CLOCK_TOL_MIN / r_unit - 1e-9)
    return abs(value - result) <= tol


def time_result(value, r_unit):
    """Minutes from clock times -> the written unit (a negative difference runs over midnight)."""
    if value is None or r_unit is None:
        return value
    return (value + 1440 if value < 0 else value) / r_unit


# ---------------------------------------------------------------- P7: calculations (formula recomputed by Python)
def split_top(expr, op):
    """Split at the operator outside all brackets -> list of parts."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(expr):
        depth += ch == "("
        depth -= ch == ")"
        if ch == op and depth == 0:
            parts.append(expr[start:i])
            start = i + 1
    return parts + [expr[start:]]


def solve(formula, variables, row_refs=None, printed=False, constants=(100, 1000, 60, 10)):
    """Printed formula -> (numeric expression, value), or (None, None) if a symbol has no value.
    variables = {name: number}; row_refs = {'2': 141.0} for formulas that point to table rows ('(2 + 3) x 100 / 1').
    Numbers are replaced as whole tokens only ('1' never touches '100'). A printed formula that still has a small
    whole number that is not a usual constant is a row reference without a value -> not judged.
    'x' / '×' = multiply; one top-level '/' = stacked fraction (top) / (bottom)."""
    f = clean_sign(formula)
    if "=" in f:
        f = f.split("=")[-1]                                     # "(B) = 135.851 - A" -> "135.851 - A"
    if row_refs and printed and any(int(n) <= 30 and int(n) not in constants and n not in row_refs
                                    for n in re.findall(r"(?<![\d.])\d+(?![\d.])", f)):
        return None, None                                        # a row reference without a value: never a plain number
    if row_refs:
        f = re.sub(r"(?<![\d.])\d+(?![\d.])", lambda m: f"({row_refs[m.group()]:g})" if m.group() in row_refs
                   else m.group(), f)
    elif printed and any(int(n) <= 30 and int(n) not in constants
                         for n in re.findall(r"(?<![\d.])\d+(?![\d.])", f)):
        return None, None                                        # '/ 1' = row 1, but its value was not read
    for name in sorted(variables, key=len, reverse=True):        # longest names first ("Water Content" before "A")
        # short symbols are case-sensitive: 'N' (total) and 'n' (count) in 'N/n' are different values
        flags = "" if len(name) <= 2 else "(?i)"
        f = re.sub(rf"{flags}(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_])", f"({variables[name]:g})", f)
    for name in sorted(variables, key=len, reverse=True):        # a symbol still left: match it in any case
        f = re.sub(rf"(?i)(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_])", f"({variables[name]:g})", f)
    f = re.sub(r"(?<=[\d)\s])[xX×](?=[\s\d(])", "*", f).replace("÷", "/")
    f = re.sub(r"%|\b(kg|g|mg|w/w|kgs?)\b", " ", f, flags=re.I)
    if re.search(r"[A-Za-z]", f):
        return None, None                                        # a name we do not have a value for
    f = re.sub(r"\s+", "", f)
    parts = split_top(f, "/")
    if len(parts) == 2:                                          # printed as a fraction: whole top over whole bottom
        f = f"({parts[0]})/({parts[1]})"
    m = re.fullmatch(r"\(*(-?\d+(?:\.\d+)?)\)*", f)
    if m:                                                        # cross-check 'X = P': one value, no operation
        return f, float(m.group(1))
    return f, evaluate(f)


def page_variables(rec):
    """Values the formulas on this page can use: named inputs + written results of other calculations."""
    out = {}
    for v in items(rec, "variables"):
        n = number(v.get("value"))
        if v.get("name") and n:
            out[str(v["name"]).strip()] = n[0]
    for c in items(rec, "calculations"):
        n = number(c.get("written_result"))
        names = [c.get("result_name")] + re.findall(r"\(([A-Z])\)", str(c.get("label")))
        for name in names:
            if name and n and evaluate(c.get("written_result")) is None:
                out[str(name).strip("() ")] = n[0]
    return out


def calc_inputs(c):
    """Qwen's inputs of one calculation -> ({name: value}, {row number: value})."""
    names, rows = {}, {}
    for i in c.get("inputs") or []:
        if not isinstance(i, dict):
            continue
        sym, n = str(i.get("symbol") or "").strip().strip("()"), number(i.get("value"))
        if sym and not n and re.fullmatch(r"(?i)\s*(|na|n/a|n\.a\.?|nil|-+|–|—|x|struck.*|not applicable)\s*",
                                          str(i.get("value") or "")):
            n = (0.0, 0)                                # row NA / nil / struck / empty: counts as 0 (never the row no.)
        if not sym or not n:
            continue
        (rows if re.fullmatch(r"\d+", sym) else names)[sym] = n[0]
    return names, rows


def readable(expr):
    """'((141)+(5.133))*100/((148))' -> '(141 + 5.133) x 100 / 148' for the reason text."""
    e = str(expr or "")
    for _ in range(3):
        e = re.sub(r"\((-?\d+(?:\.\d+)?)\)", r"\1", e)
    return re.sub(r"\s*([+\-*/])\s*", lambda m: f" {'x' if m.group(1) == '*' else m.group(1)} ", e).strip()


NO_VALUE = re.compile(r"(?i)^\s*(NA|N/A|N\.A\.?|EMPTY|nil|-+|blank|not recorded|struck.*)?\s*$")   # input with no value


def _same_place(field, inp, calc):
    """A correction (P13 'Quantity Destroyed (B+C), row Inspection') belongs to this input, not to another cell that
    happens to hold the same number ('Compression, Left over Quantity (C)')."""
    words = lambda t: {w for w in re.findall(r"[a-z0-9]+", str(t or "").lower())
                       if (len(w) > 2 or w.isdigit()) and w not in ("row", "the", "and", "table", "column", "value")}
    f = words(field)
    if not f:
        return True                                     # place not known: as before
    return len(f & words(f"{inp.get('read_from')} {inp.get('means')} {calc.get('row_label')}")) >= 0.5 * len(f)


def calculations(rec, mem, rule):                                                   # P7
    """Qwen only reads (formula, what each symbol means + its value, written result); Python puts the values into the
    formula and computes. Not judged when any symbol has no value."""
    global CLOCK_TOL_MIN
    CLOCK_TOL_MIN = float((rule.get("params") or {}).get("clock_tolerance_min", 0))
    common.MISREAD_MIN_DIGITS = int((rule.get("params") or {}).get("misread_min_digits", 3))
    guess_off = float((rule.get("params") or {}).get("guessed_formula_max_off", 0.2))
    out, pending, evaluated = [], [], []
    variables = page_variables(rec)
    for c in items(rec, "calculations"):
        if c.get("formula_printed") is False and not re.search(r"(?i)[a-z]", str(c.get("formula") or "").split("=")[-1]):
            continue                                    # layout calculation without symbols: nothing to solve
        if in_struck_table(rec, c, ("label", "result_name")):
            continue                                    # under a strike-off: not applicable
        if c.get("machine_printed") is True or c.get("list_continues_from_earlier_page") is True:
            continue                                    # system-printed values / a total with rows on earlier pages
        wr = number(c.get("written_result"))            # (user 2026-11-29: a written 0 is checked too - e.g.
                                                        # Quantity Destroyed (B+C) = 0 with B = 30 is an error)
        formula = c.get("formula") or c.get("expression")
        orig_inputs = [i for i in c.get("inputs") or [] if isinstance(i, dict)]
        if orig_inputs and wr and wr[0] != 0 and all(
                (number(i.get("value")) or (0,))[0] == 0
                or re.search(r"(?i)\bNA\b|N/A|struck|\bnil\b|empty", f"{i.get('value')} {i.get('read_from')}")
                or re.search(r"(?i)\bno\b", str(i.get("value") or ""))      # the value only: 'Packing Batch No.' is a name
                for i in orig_inputs):
            continue                                    # every input NA / struck / 0 but a value is written: the
                                                        # reader missed the part that was used (e.g. block A total)
        if any(number(i.get("value")) is None and NO_VALUE.match(str(i.get("value") or "")) for i in orig_inputs):
            continue                                    # an input not recorded here (NA / EMPTY, e.g. warmed-tablet
                                                        # average A taken from another page): not judged, never as 0
        num_of = lambda v: (number(v) or (None,))[0]                                    # '136.92 Kg' -> 136.92
        corrected = [i for i in orig_inputs if num_of(i.get("value")) and any(
            num_of(x.get("old_value")) == num_of(i.get("value")) and _same_place(x.get("field"), i, c)
            for x in rec.get("p13") or [] if isinstance(x, dict))]
        clock = re.compile(r"(?<![\d.])\d{1,2}\s*:\s*\d{2}(?![\d.])")        # 01:05 - never a decimal like 136.92
        res_clock = clock.search(str(c.get("written_result") or ""))
        if res_clock and any((clock.search(str(i.get("value") or "")) or res_clock).group().replace(" ", "")
                             == res_clock.group().replace(" ", "") and clock.search(str(i.get("value") or ""))
                             for i in orig_inputs):
            continue                                    # the 'result' is one of the clock-time inputs (a Finish Time
                                                        # read as a duration): no duration row = no calculation
        c, r_unit = time_inputs(c)
        names, rows = calc_inputs(c)
        own = {k: v for k, v in {**variables, **names}.items() if k.lower() != str(c.get("result_name") or "").lower()}
        expr, value = solve(formula, own, rows, printed=c.get("formula_printed") is not False)
        value = time_result(value, r_unit)
        written = number(c.get("written_result"))
        if value is None or written is None or evaluate(c.get("written_result")) is not None:
            continue                          # unknown symbol / no single written result (e.g. "60 + 190")
        mem.mark(rule["id"])
        result, decimals = written
        ok = result_ok(value, result, decimals, r_unit) or (r_unit is None and rounding_explains(expr, result, decimals))
        evaluated.append((re.sub(r"\s", "", str(formula)), names, result, ok))
        if ok:                                          # rounding / clock times to the minute are fine
            continue
        name = c.get("result_name") or c.get("label") or "Calculation"
        misread = misread_explains(expr, result, decimals) or rowref_explains(expr, orig_inputs, result, decimals)
        f = finding(rule, rec, f"{c.get('label') or 'Calculation'}: written {c.get('written_result')}",
                    "Calculation error",
                    f"{formula} = {readable(expr)} = {value:.{max(decimals, 2)}f}, but {c.get('written_result')} is written",
                    c, verify=True)
        if r_unit is not None:                          # clock times: show them as written, with the difference
            shown = str(formula).split("=")[-1].strip()           # 'F = E - D' -> 'E - D'
            for i in sorted(orig_inputs, key=lambda i: -len(str(i.get("symbol")))):
                shown = re.sub(rf"\b{re.escape(str(i.get('symbol')))}\b", str(i.get("value")).strip(), shown)
            unit = re.sub(r"[\d.\s]+", "", str(c.get("written_result"))).strip() or "min"
            f["reason"] = f["evidence"] = (f"{formula} = {shown} = {value * r_unit:g} min = {value:g} {unit}, but "
                                           f"{c.get('written_result')} is written")
        f["p7"] = {"formula": formula, "inputs": c.get("inputs") or [], "printed": c.get("formula_printed") is not False,
                   "result_name": c.get("result_name"), "variables": own}
        twin_key = (re.sub(r"\s", "", str(formula)), names, result)
        # written result inside its printed limit but the computed one far off (>20 %): an input was misread
        if c.get("limit") and within_limit(c.get("limit"), c.get("written_result")) and result and                 abs(value - result) / abs(result) > 0.2:
            mem.dropped.append({**f, "error": "Check by hand",
                                "verified": f"written {c.get('written_result')} is within its limit {c.get('limit')}; "
                                            f"computed {value:.2f} is far off - an input value was probably misread"})
            continue
        # no formula printed and the reader guessed a scale (x / ÷, e.g. 'x 150', 'x 1000') that is far off: the guess
        # is wrong, not the writer. Plain sums / differences (a Total row) are still checked.
        if c.get("formula_printed") is False and re.search(r"[*/×÷]|\bx\b", str(formula).split("=")[-1]) and \
                result and abs(value - result) / abs(result) > guess_off:
            mem.dropped.append({**f, "error": "Check by hand",
                                "verified": f"no formula printed; the guessed formula gives {value:.2f}, far from "
                                            f"the written {c.get('written_result')}"})
            continue
        f["merge_key"] = (str(c.get("written_result")), tuple(sorted(str(i.get("value")) for i in c.get("inputs") or []
                                                                   if isinstance(i, dict))))
        diff = abs(result - value)
        remark = str(c.get("remark") or "").strip()
        # a footnote ('* 14 polybags transfer to next stage') belongs to the value carrying that mark ('60 * ≠ 46'),
        # not to every calculation on the page: it explains this result only when the result has the same mark
        if remark and remark[0] in FOOT_MARK and remark[0] not in str(c.get("written_result") or ""):
            remark = ""
        explained = [n for n in re.findall(r"\d+(?:\.\d+)?", remark)
                     if abs(float(n) - diff) <= 10 ** -max(decimals, 0) + 1e-9]
        if explained:                                   # the row's Remark gives the missing amount (e.g. 62 pouches
            continue                                    # used elsewhere): explained on the page -> no error
        if corrected:                                   # an input is the OLD value of a correction (P13): the reader
            mem.dropped.append({**f, "error": "Check by hand",   # used the struck value - the correction is P13's
                                "verified": f"input {corrected[0].get('value')} was corrected on the page - "
                                            f"the new value was probably not used"})
            continue
        fixes = digit_fixes(expr, result, decimals)
        if misread or fixes:                            # one digit read differently makes it correct -> handwriting
            pending.append((f, misread, fixes))
            continue
        f["_twin"] = twin_key
        out.append(f)
    # twin column: another calculation on the page with the SAME formula and the SAME written result is correct and
    # differs in only ONE input (B = 13.0 vs 12.0, both C = 27.5) -> that input was misread here: check by hand
    def twin(key):
        fm, nm, res = key
        return any(ok and f2 == fm and abs(r2 - res) < 1e-9 and nm2.keys() == nm.keys()
                   and sum(nm2[k] != nm[k] for k in nm) == 1 for f2, nm2, r2, ok in evaluated)
    kept = []
    for f in out:
        key = f.pop("_twin", None)
        if key and twin(key):
            mem.dropped.append({**f, "error": "Check by hand",
                                "verified": "a twin column with the same formula and result is correct - one input "
                                            "was probably misread"})
        else:
            kept.append(f)
    out = kept
    # page cross-check: the SAME one-digit change fixes 2+ calculations (e.g. gross 37.68 -> 38.68 fixes the row
    # net AND the column total; batch size 168 -> 148 fixes both yields) -> the reader misread it: no finding
    count = {}
    for _, _, fixes in pending:
        for fx in fixes:
            count[fx] = count.get(fx, 0) + 1
    for f, misread, fixes in pending:
        if any(count[fx] >= 2 for fx in fixes):
            continue
        if misread:
            mem.dropped.append({**f, "error": "Check by hand",
                                "verified": f"probably a misread digit: {misread.split(' (')[0]} makes the result correct"})
        else:
            out.append(f)                               # only a non-confusable digit, not confirmed: stays an error
    return out
