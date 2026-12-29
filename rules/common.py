"""Shared by several rules: reading values / dates / limits, strike map, page type, building a finding."""
import re
from datetime import date


STAGE_ORDER = ["Dispensing", "Granulation", "Compression", "Coating", "Inspection", "Packing"]
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                                       "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
MISREAD_MIN_DIGITS = 3                  # set from P7 params (misread_min_digits) at run time
CONFUSABLE = {"0": "689", "1": "7", "2": "7", "3": "895", "4": "96", "5": "6", "6": "0584", "7": "12", "8": "036", "9": "34"}


# ================================================================ helpers
def form(rec):
    return rec.get("llm") or {}


def items(rec, key):
    v = form(rec).get(key)
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def digits(text):
    return re.sub(r"\D", "", str(text or ""))


def parse_date(text):
    """dd/mm/yy, dd.mm.yyyy, '03 FEB 2022' -> date (day first, as written in Indian BMRs)."""
    s = str(text or "").upper()
    m = re.search(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{2,4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"(\d{1,2})\s*([A-Z]{3})[A-Z]*\s*(\d{2,4})", s)
        if not m or m.group(2) not in MONTHS:
            return None
        d, mo, y = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
    y += 2000 if y < 100 else 0
    try:
        dt = date(y, mo, d)
    except ValueError:
        return None
    return dt if 2000 < dt.year < 2100 else None


def parse_month(text):
    """'12/2023', '12/23', 'DEC 2023' -> (2023, 12)."""
    s = str(text or "").upper()
    m = re.search(r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{4}|\d{2})(?!\s*[/.\-]\s*\d)", s)
    if m and 1 <= int(m.group(1)) <= 12:
        y = int(m.group(2))
        return (y + 2000 if y < 100 else y, int(m.group(1)))
    m = re.search(r"([A-Z]{3})[A-Z]*\s*[/.\-]?\s*(\d{2,4})", s)
    if m and m.group(1) in MONTHS:
        y = int(m.group(2))
        return (y + 2000 if y < 100 else y, MONTHS[m.group(1)])
    d = parse_date(text)
    return (d.year, d.month) if d else None


def minutes(text):
    m = re.search(r"(\d{1,2})\s*[:.]\s*(\d{2})", str(text or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m and int(m.group(1)) < 24 else None


def clean_sign(text):
    """Typographic minus signs (− – —) -> '-', and '- 20' -> '-20' (handwritten minus often has a gap)."""
    s = re.sub(r"[−–—]", "-", str(text or ""))
    return re.sub(r"(?<![\d.])-\s+(?=\d)", "-", s)


def number(text):
    """First number in a text -> (value, decimals) or None. Balance printouts put the last digit in brackets:
    '36.804(4) g' = 36.8044."""
    t = re.sub(r"(\d\.\d+)\((\d)\)", r"\1\2", clean_sign(text).replace(",", ""))
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if not m:
        return None
    return float(m.group()), (len(m.group().split(".")[1]) if "." in m.group() else 0)


NUM = r"-?\d+(?:\.\d+)?"
UNIT = r"\s*(?:%|°\s*c|°|kg|g|mg|rpm|min(?:ute)?s?|hrs?|hours?|pa(?:scal)?|cfm|ppm|w/w|mm|bar)?\.?\s*"


def limit_range(limit, target_tolerance_pct=2.0):
    """Printed limit -> (low, high) allowed (None = no bound), or None if it cannot be judged.
    Order: range ('L: 55 - 75', '55 to 75') > NMT / NLT / max / min > '16 ± 1' > target only ('T: 16')."""
    lim = clean_sign(limit).replace("–", "-").replace("—", "-").strip()
    if not lim or re.search(r"(?i)to\s*record|record\s*only|^na$", lim):
        return None
    m = re.search(rf"(?i)\bL\s*[:=]\s*({NUM}){UNIT}(?:-|to)\s*({NUM})", lim) or \
        re.search(rf"(?i)(?<![\d.])({NUM}){UNIT}(?:-|to)\s*({NUM})(?![\d.])", lim)
    if m and not re.search(rf"(?i)(NMT|NLT|not more|not less)\s*{re.escape(m.group(1))}", lim):
        return tuple(sorted((float(m.group(1)), float(m.group(2)))))
    lo = hi = None                                              # NMT / NLT (both may be printed: 'NLT 95 NMT 105')
    for m in re.finditer(rf"(?i)(NMT|NLT|not more than|not less than|max(?:imum)?\.?|min(?:imum)?\.?|<=?|>=?|≤|≥)\s*({NUM})", lim):
        word, x = m.group(1).lower(), float(m.group(2))
        if word.startswith(("nmt", "not more", "max", "<", "≤")):
            hi = x
        else:
            lo = x
    if lo is not None or hi is not None:
        return (lo, hi)
    m = re.search(rf"({NUM}){UNIT}±\s*({NUM})", lim)
    if m:
        t, d = float(m.group(1)), float(m.group(2))
        return (t - d, t + d)
    m = re.search(rf"(?i)(?:\bT\s*[:=]|\bL\s*[:=]|target)\s*({NUM})", lim) or \
        re.fullmatch(rf"(?i)[A-Za-z .]*[:=]?\s*({NUM}){UNIT}", lim)          # fixed value: 'T: 16', 'L: 10 min', '20 min'
    if m:
        t = float(m.group(1))
        d = abs(t) * target_tolerance_pct / 100
        return (t - d, t + d)
    return None


def limit_text(rng):
    lo, hi = rng
    f = lambda x: f"{x:g}"
    return f"{f(lo)} to {f(hi)}" if lo is not None and hi is not None else f"up to {f(hi)}" if hi is not None else f"{f(lo)} or more"


def value_numbers(value, limit):
    """Numbers the written value can mean. Times 'hh:mm:ss' / 'mm:ss' / 'hh:mm' become minutes when the limit is
    in minutes / hours (both readings of 'mm:ss' vs 'hh:mm' are tried)."""
    val = clean_sign(value).strip()
    t = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(?:hrs?|min|h)?\.?", val, re.I)
    if t and re.search(r"(?i)min|hr|hour", str(limit)):
        a, b, c = int(t.group(1)), int(t.group(2)), t.group(3)
        if c is not None:
            mins = [a * 60 + b + int(c) / 60]
        else:
            mins = [a * 60 + b, a + b / 60]
        return [m / 60 for m in mins] if re.search(r"(?i)\bhrs?\b|hour", str(limit)) else mins
    n = number(val)
    return [n[0]] if n else []


def within_limit(limit, value, target_tolerance_pct=2.0):
    """True / False if the printed limit can be judged, None if not (no limit, 'To Record', text limit, no value)."""
    lim, val = clean_sign(limit).strip(), clean_sign(value).strip()
    if not lim or not val or val.upper() in ("ILLEGIBLE", "NA", "N/A", "BLANK", "-"):
        return None
    if re.fullmatch(r"(?i)yes|no|complies|ok", lim):
        return norm(val).startswith(norm(lim)[:2])
    rng = limit_range(lim, target_tolerance_pct)
    nums = value_numbers(val, lim)
    if rng is None or not nums:
        return None
    lo, hi = rng
    return any((lo is None or v >= lo - 1e-9) and (hi is None or v <= hi + 1e-9) for v in nums)


def evaluate(expression):
    """Arithmetic only: digits, + - * / x ( ). Anything else is refused."""
    e = str(expression or "").replace("×", "*").replace("x", "*").replace("X", "*").replace("%", "")
    e = re.sub(r"[^\d.+\-*/() ]", "", e)
    if not re.search(r"[\d)]\s*[-+*/]\s*[\d(]", e):              # must contain at least one operation
        return None
    try:
        return float(eval(e, {"__builtins__": {}}, {}))       # only digits/operators can reach here
    except Exception:
        return None


def rounding_explains(expression, written, decimals):
    """Inputs with decimals are already rounded (instrument printout: Sabs 0.48, Mean 16.3 -> Srel 2.93 % from the
    unrounded values). Each decimal input can be up to half its last digit off; the written result is fine when it
    lies inside the range the expression can then take. Whole numbers (constants 100 / 1000, counts) are exact."""
    e = str(expression or "")
    spots = [m for m in re.finditer(r"(?<![\d.])\d+\.(\d+)(?![\d.])", e)]
    if not spots or len(spots) > 8:
        return False
    from itertools import product
    values = []
    for signs in product((-1, 1), repeat=len(spots)):
        out, last = [], 0
        for m, s in zip(spots, signs):
            half = 0.5 * 10 ** -len(m.group(1))
            out += [e[last:m.start()], repr(float(m.group()) + s * half)]
            last = m.end()
        v = evaluate("".join(out) + e[last:])
        if v is None:
            return False
        values.append(v)
    slack = 0.5 * 10 ** -decimals + 1e-9
    return min(values) - slack <= written <= max(values) + slack


def misread_explains(expression, written, decimals):
    """One easily-confused handwritten digit (3/9, 1/7 ...) explains the difference -> a reading error."""
    expr = str(expression)
    for m in re.finditer(r"(?<![\d.])\d{4,}(?![\d.])", expr):     # decimal point not read: '73658' for '736.58'
        num = m.group()
        for i in range(1, len(num)):
            alt = num[:i] + "." + num[i:]
            v = evaluate(expr[:m.start()] + alt + expr[m.end():])
            if v is not None and abs(v - written) <= 10 ** -decimals + 1e-9:
                return f"{num} is probably {alt} (decimal point not read) - then the result is correct"
    if decimals:                                            # '405' for '40.5': three digits only when the result then fits exactly
        for m in re.finditer(r"(?<![\d.])\d{3}(?:\.0)?(?![\d.])", expr):
            num = m.group()[:3]
            for alt in (num[:2] + "." + num[2], num[0] + "." + num[1:]):
                v = evaluate(expr[:m.start()] + alt + expr[m.end():])
                if v is not None and abs(v - written) < 1e-6:
                    return f"{num} is probably {alt} (decimal point not read) - then the result is correct"
    found = []
    for m in re.finditer(r"\d+(?:\.\d+)?", expr):
        num = m.group()
        if len(re.sub(r"\D", "", num).lstrip("0")) < MISREAD_MIN_DIGITS:
            continue                                    # small counts (10, 20, 30) are read reliably: no guessing
        for i, ch in enumerate(num):
            for alt in CONFUSABLE.get(ch, ""):
                v = evaluate(expr[:m.start()] + num[:i] + alt + num[i + 1:] + expr[m.end():])
                if v is not None and abs(v - written) <= 10 ** -decimals + 1e-9:
                    found.append(f"{num} is probably {num[:i] + alt + num[i + 1:]}")
    if found:
        return f"{' or '.join(dict.fromkeys(found[:2]))} (handwriting misread) - then the result is correct"
    return None


def digit_fixes(expression, written, decimals):
    """Every single-digit change of one number in the expression that makes the result correct -> {(old, new)}.
    Used for the page cross-check: the SAME change must fix two calculations of the page."""
    expr, out = str(expression), set()
    for m in re.finditer(r"\d+(?:\.\d+)?", expr):
        num = m.group()
        if len(re.sub(r"\D", "", num).lstrip("0")) < MISREAD_MIN_DIGITS:
            continue
        for i, ch in enumerate(num):
            if not ch.isdigit():
                continue
            for alt in "0123456789".replace(ch, ""):
                new = num[:i] + alt + num[i + 1:]
                v = evaluate(expr[:m.start()] + new + expr[m.end():])
                if v is not None and abs(v - written) <= 10 ** -decimals + 1e-9:
                    out.add((float(num), float(new)))
    return out


def rowref_explains(expression, inputs, written, decimals):
    """A small bare number in the formula (e.g. the last '+ 1' of '[(1 x 2) / 100] + 1') is really a ROW reference:
    putting one of the formula's own input values in its place makes the result correct -> a reading slip."""
    expr = str(expression)
    vals = list(dict.fromkeys(str((number(i.get("value")) or (None,))[0]) for i in inputs
                              if isinstance(i, dict) and number(i.get("value"))))
    for m in re.finditer(r"(?<![\d.])([1-9]|1[0-9])(?![\d.])", expr):           # 1..19 = a Sr. No., not 100 / 60
        if any(float(m.group()) == float(v) for v in vals):
            continue                                    # it is one of the input values, not a constant of the formula
        for v in vals:
            res = evaluate(expr[:m.start()] + v + expr[m.end():])
            if res is not None and abs(res - written) <= 10 ** -decimals + 1e-9:
                return f"the number {m.group()} in the formula is probably row {m.group()} ({v})"
    return None


def fix_bbox(b):
    """A box with no width / height from the reader -> the full-width strip of that row (still useful for the
    second look and the highlight). Anything unusable -> as it was."""
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        x0, y0, x1, y1 = b
        if y1 <= y0 and x1 > x0:
            y0, y1 = y0 - 8, y0 + 8
        if x1 <= x0 and y1 > y0:
            return [0, y0, 1000, y1]
        if y1 <= y0:
            return b
        return [x0, y0, x1, y1]
    return b


def sign_bbox(box):
    """For sign box findings (P5, P16): LLM sometimes gives column-header coordinates with
    very small height. Extend downward so the data row with the actual signature is covered."""
    b = fix_bbox((box or {}).get("bbox"))
    if b and len(b) == 4:
        x0, y0, x1, y1 = b
        if y1 - y0 < 55:          # column header only: extend to cover data row below
            y1 = y0 + 80
        return [x0, y0, x1, y1]
    return b


STATUS_WORD = re.compile(r"(?i)^\W*(ok|okay|yes|no|done|v|y|n|✓|✔|na|n/a|complies|satisfactory)\W*$")


SIGN_COLUMN = re.compile(r"(?i)sign|\bby\b|initial|checked|verified|reviewed|approved|done|performed|recorded|"
                         r"issued|received|released|compiled|destroyed|witness")


# ---------------------------------------------------------------- STRIKE MAP: is an item under a strike-off? (used by P2, P7, P8, P12, P13)
def _same_table(a, b):
    """Two table / section names refer to the same table ('4.3.4B DISPENSING OF COATING ...' ~ '4.3.4B ...')."""
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    num = re.match(r"(\d+(?:\.\d+)*[a-z]?)", x)
    if num and len(num.group(1)) >= 3:
        return y.startswith(num.group(1)) or num.group(1) in y[:12]
    return x[:18] in y or y[:18] in x


def in_struck_table(rec, item, text_keys=("label", "field", "name")):
    """STRIKE MAP check used by every rule: the item is under a strike-off when the whole page is struck, it lies in
    a STRUCK table (by position or by its section name), or its column / row is in that table's struck columns /
    rows. Anything under a strike is neither a blank, nor a missing signature, nor a value to check."""
    if form(rec).get("page_struck"):
        return True
    b = fix_bbox(item.get("bbox"))
    section = f"{item.get('section') or ''} {item.get('table') or ''}"
    words = " ".join(str(item.get(k) or "") for k in text_keys) + f" {item.get('row') or ''}"
    for t in items(rec, "tables"):
        tb = fix_bbox(t.get("bbox"))
        here = (valid_box(b) and valid_box(tb) and _inside(b, tb)) or _same_table(t.get("title"), section)
        if not here:
            continue
        cols = [norm(c) for c in t.get("struck_columns") or [] if norm(c)]
        rows = [norm(r) for r in t.get("struck_rows") or [] if norm(r)]
        calc_row = norm(item.get("row_label"))                          # P7 calculation: the row of its result
        if t.get("struck_off"):
            # 'whole table struck' but the struck rows are listed and this calculation's row is not one of them (strike
            # from 'Compression' down, values in 'Dispensing' / 'Granulation'): only the listed rows are struck
            if rows and calc_row and not any(r[:10] in calc_row or calc_row[:10] in r for r in rows):
                return False
            return True
        heads = [norm(item.get(k)) for k in text_keys if norm(item.get(k))]   # the item's own column name
        if any(h.startswith(c[:10]) or c.startswith(h[:10]) for c in cols if len(c) >= 4 for h in heads) or \
                any(r[:10] in norm(item.get("row") or "") for r in rows if len(r) >= 3):
            return True
        # sibling tables (5.5.2A / 5.5.2B / 5.5.3 under one heading): one long strike line usually runs on through
        # all of them. A column struck in a sibling, with NOTHING written in it in this table, is struck here too.
        if not cols and not rows:
            for sib in _siblings(rec, t):
                scols = [norm(c) for c in sib.get("struck_columns") or [] if norm(c)] if not sib.get("struck_off") \
                    else heads
                hit = [c for c in scols if len(c) >= 4 for h in heads if h.startswith(c[:10]) or c.startswith(h[:10])]
                if hit and not _column_written(rec, t, hit[0]):
                    return True
    return False


def _root(title):
    m = re.match(r"\s*(\d+\.\d+)", str(title or ""))
    return m.group(1) if m else None


def _siblings(rec, table):
    """Other tables of the page under the same numbered heading (e.g. 5.5.x) that carry a strike."""
    root = _root(table.get("title"))
    return [t for t in items(rec, "tables") if t is not table and root and _root(t.get("title")) == root
            and (t.get("struck_off") or t.get("struck_columns"))]


def _column_written(rec, table, col):
    """Something is written in that column of that table (a signed / dated box or a value)."""
    for b in items(rec, "sign_boxes") + items(rec, "readings"):
        if not _same_table(table.get("title"), f"{b.get('section') or ''}"):
            continue
        head = norm(b.get("label") or b.get("name"))
        if head and (head.startswith(col[:10]) or col.startswith(head[:10])) and \
                (b.get("signed") or str(b.get("date") or "").strip() or str(b.get("value") or "").strip()):
            return True
    return False


def is_sign_box(box):
    """A real sign box (a person signs), not a checklist status / result column with 'OK' / 'Yes' / a tick."""
    label = str(box.get("label") or "")
    if re.search(r"(?i)footer|issued\s*print|print(ed)?\s*by|print\s*(control|issu)|document\s*(control|cell)",
                 f"{box.get('section') or ''} {box.get('row') or ''}"):
        return False                                    # document print sign-off in the footer: not a batch activity
    if label and not SIGN_COLUMN.search(label):
        return False                                    # e.g. 'Quantity Dispensed', 'Batch / A.R. Number'
    if re.search(r"(?i)\bstatus\b|complies|observation|\bresult", label) and \
            not re.search(r"(?i)sign|done\s*by|checked\s*by|verified\s*by", label):
        return False                                    # checklist status / result column
    return not box.get("name") or not STATUS_WORD.match(str(box.get("name")))


# ---------------------------------------------------------------- SHARED: build a finding, page stage / date helpers
def finding(rule, rec_or_page, what, error, evidence, item=None, location="", verify=False, reason=None):
    page = rec_or_page["page_no"] if isinstance(rec_or_page, dict) else rec_or_page
    return {"rule_id": rule["id"], "rule": rule, "page": page, "finding": what, "error": error,
            "reason": reason or evidence or rule["rule"], "evidence": evidence,     # specific reason, not the rule text
            "bbox": fix_bbox((item or {}).get("bbox")), "location": location or (item or {}).get("label")
            or (item or {}).get("field") or (item or {}).get("name") or "", "verify": verify,
            # where the box comes from: 'ocr+lines' = found on the page image (printed labels + table lines), exact;
            # empty = the reader's own pixel guess (P7 draws only exact boxes - see report.drawn_box)
            "box_from": (item or {}).get("box_from") or "",
            # printed label / row of the item: P5 / P16 boxes are placed from them on the page image (blank_check)
            "locate": {k: str(item[k]) for k in ("label", "row") if (item or {}).get(k)}}


def stage_of(rec, mem):
    s = str(form(rec).get("stage") or "").strip().title()
    return next((x for x in STAGE_ORDER if x.lower() in s.lower()), None) or mem.current_stage


def page_date(rec):
    """Main activity date on the page (first step date, else first signature date)."""
    for s in items(rec, "steps"):
        d = parse_date(s.get("date"))
        if d:
            return d
    for s in items(rec, "sign_boxes"):
        d = parse_date(s.get("date"))
        if d:
            return d
    return None


def keywords_found(mem, keywords, page_types=()):
    return [p for p, (text, ptype) in mem.page_texts.items()
            if ptype in page_types or any(norm(k) in norm(text) for k in keywords)]


# ---------------------------------------------------------------- P2 / S4 helper: area certification box
def is_certification(box, rule_s4):
    kws = (rule_s4.get("params") or {}).get("keywords", [])
    return any(norm(k) in norm(f"{box.get('section')} {box.get('label')}") for k in kws)


# ---------------------------------------------------------------- P12: polybag signatures
POLYBAG = re.compile(r"(?i)poly\s*-?\s*bag")


def is_polybag(item, *keys):
    return bool(POLYBAG.search(" ".join(str(item.get(k) or "") for k in keys)))


def polybag_box(box, rec):
    """Sign box of a polybag verification: any box on a polybag record page, or a box whose label / section / row
    names the polybag (e.g. 'Visual inspection of polybag')."""
    return form(rec).get("page_type") == "polybag_record" or is_polybag(box, "label", "section")


# ---------------------------------------------------------------- P2: signatures (missing sign / missing date)
def merged_signed(rec):
    """(label, section) columns where exactly ONE box is signed and all others are not: one signature written
    across a merged cell signs the whole column (a real miss = a few empty boxes among many signed ones)."""
    groups = {}
    for b in items(rec, "sign_boxes"):
        if is_sign_box(b) and not b.get("struck_off"):
            groups.setdefault((norm(b.get("label")), norm(b.get("section"))), []).append(bool(b.get("signed")))
    return {k for k, v in groups.items() if len(v) >= 3 and 1 <= sum(v) <= len(v) / 2}


def dated_columns(rec):
    """(label, section) columns where most signed boxes have a date: a 'no date' there is a reading miss."""
    groups = {}
    for b in items(rec, "sign_boxes"):
        if b.get("signed"):
            groups.setdefault((norm(b.get("label")), norm(b.get("section"))), []).append(
                bool(parse_date(b.get("date")) or parse_date(b.get("row_date"))))
    return {k for k, v in groups.items() if len(v) >= 2 and sum(v) / len(v) >= 0.6}


def row_signed(rec, box):
    """Another box of the same row (e.g. Remark / Destroyed by) is signed and dated."""
    row = norm(box.get("row"))
    return bool(row) and any(b is not box and norm(b.get("row")) == row and b.get("signed")
                             and parse_date(b.get("date")) for b in items(rec, "sign_boxes"))


def _xy(d):
    try:
        x, y = int((d or {}).get("x") or 0), int((d or {}).get("y") or 0)
    except (TypeError, ValueError, AttributeError):
        return None
    return (x, y) if 0 < x <= y else None


# ---------------------------------------------------------------- P5: signature log (signed before the person is in the log?)
PROCESS_PAGES = ("bmr_step", "dispensing", "sampling")


def sig_log(rec):
    """The signature log table on this page (dict with rows), or None."""
    log = form(rec).get("signature_log")
    return log if isinstance(log, dict) and [r for r in log.get("rows") or [] if isinstance(r, dict)] else None


BMR_HEADER = re.compile(r"(?i)batch\s*manu.{0,8}?ring\s*record")     # OCR slips: 'MANUFACI'URING'
BPR_HEADER = re.compile(r"(?i)batch\s*pack(?:ag)?ing\s*record|\bBPR\s*No\b")
DOC_TYPE = "bmr"                       # 'bmr' | 'bpr' of the PDF under review - set by main.py once per run


def _header_lines(rec):
    return str((rec.get("ocr") or {}).get("text") or "").splitlines()[:12]


def _main_header(line, rx):
    """A record's own title block, not an attachment title ('Reconciliation Sheet for Batch Manufacturing Record')."""
    return bool(rx.search(line)) and not re.search(r"(?i)\b(for|of)\s+batch\s*(manu|pack)|sheet|reconcil|review", line)


def detect_doc_type(records):
    """'bpr' when more pages carry the BATCH PACKAGING RECORD title block than the BATCH MANUFACTURING RECORD one,
    else 'bmr'. -> (type, BMR pages, BPR pages)."""
    bmr = sum(1 for r in records if any(_main_header(l, BMR_HEADER) for l in _header_lines(r)))
    bpr = sum(1 for r in records if any(_main_header(l, BPR_HEADER) for l in _header_lines(r)))
    return ("bpr" if bpr > bmr else "bmr"), bmr, bpr


def is_bmr_page(rec):
    """BMR main page: 'BATCH MANUFACTURING RECORD' printed in the page header (top lines), not as part of an
    attachment title such as 'Formats Reconciliation Sheet for Batch Manufacturing Record'.
    The focused header reading (P15, rec['p15']) decides when it ran.
    A BPR under review: its main pages carry 'BATCH PACKAGING RECORD' (P15 then reads with page_header_bpr.txt)."""
    h = rec.get("p15")
    if isinstance(h, dict) and isinstance(h.get("is_bmr_page"), bool):
        return h["is_bmr_page"]
    rx = BPR_HEADER if DOC_TYPE == "bpr" else BMR_HEADER
    return any(_main_header(l, rx) for l in _header_lines(rec))


# ---------------------------------------------------------------- SHARED P6 / P7: time units (seconds / minutes / clock times)
TIME_UNIT = [(re.compile(r"(?i)\bsec(ond)?s?\b|\bs\b"), 1 / 60), (re.compile(r"(?i)min(ute|ut|t)?e?s?\b|\bmts\b"), 1.0),
             (re.compile(r"(?i)\bh(ou)?rs?\b|\bhours?\b"), 60.0), (re.compile(r"(?i)\bdays?\b"), 1440.0)]


def time_unit(text):
    """Minutes per unit of a time value / limit ('300 Seconds' -> 1/60, '03 Minutes' -> 1), None if no time unit.
    A clock time ('14:27 Hrs') is not a duration -> None."""
    t = str(text or "")
    if re.search(r"\d{1,2}[:.]\d{2}\s*(h|hr|hrs|hou)", t, re.I) or re.search(r"\d{1,2}:\d{2}", t):
        return None
    for rx, k in TIME_UNIT:
        if rx.search(t):
            return k
    return None


def clock_minutes(text):
    """'14:27 Hrs' / '14:27' / '14.27 Hrs' (a clock time) -> minutes of the day, else None."""
    t = str(text or "")
    # '14:27' is a clock time; '14.27' only with an hour word after it ('14.27 Hrs') - '0.26' (kg) is a number
    # (?!\d) not \b: '12:53Hrs' (no space before Hrs) is a clock time too
    m = re.search(r"(?<![\d.])(\d{1,2})\s*\.\s*(\d{2})(?!\d)(?=\s*(?:h|hr|hrs|hou))", t, re.I) or \
        re.search(r"(?<![\d.])(\d{1,2})\s*:\s*(\d{2})(?!\d)", t)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def same_time_unit(value, limit):
    """A time value written in another unit than its limit -> the value in the limit's unit ('300 Seconds' with
    limit '03 - 11 Minutes' -> '5 minutes'); otherwise the value unchanged."""
    vu, lu = time_unit(value), time_unit(limit)
    v = number(value)
    if vu and lu and vu != lu and v:
        return f"{v[0] * vu / lu:g}"
    return value



def time_inputs(c):
    """Clock times as inputs ('14:29 Hrs' - '14:27 Hrs') -> minutes of the day, result unit = the written result's
    unit (Seconds -> 1/60). Durations in another unit than the result -> the result's unit. Returns (calc, r_unit);
    r_unit is None when the inputs are not clock times. Used by the rule (P7) and by its second look."""
    res_unit = time_unit(c.get("written_result"))
    ins = [i for i in c.get("inputs") or [] if isinstance(i, dict)]
    clocks = [clock_minutes(i.get("value")) for i in ins]
    if clocks and all(x is not None for x in clocks):
        return {**c, "inputs": [{**i, "value": str(clock_minutes(i.get("value")))} for i in ins]}, res_unit or 1.0
    # mixed: clock times + written durations (e.g. 'C = A + EB - SB': A = '40 minutes', EB / SB = '17:04' / '16:50')
    # -> everything in minutes; the result in its written unit
    if any(x is not None for x in clocks) and all(
            x is not None or (time_unit(i.get("value")) and number(i.get("value"))) for x, i in zip(clocks, ins)):
        vals = [str(x) if x is not None else f"{number(i.get('value'))[0] * time_unit(i.get('value')):g}"
                for x, i in zip(clocks, ins)]
        return {**c, "inputs": [{**i, "value": v} for i, v in zip(ins, vals)]}, res_unit or 1.0
    if res_unit:
        c = {**c, "inputs": [{**i, "value": same_time_unit(i.get("value"), c.get("written_result"))} for i in ins]}
    return c, None


# ---------------------------------------------------------------- P6: parameters within limit
FOOT_MARK = "*×✱✳※#†"


def footnoted(rec, value):
    """The value carries a footnote mark ('*180.0', '×180.0') AND the page has a written note starting with a mark
    ('* By mistake weight of 20 tablets written') -> the writer explained the value on the page."""
    if not re.match(rf"\s*[{re.escape(FOOT_MARK)}]", str(value or "")):
        return False
    f = form(rec)
    notes = [str(f.get("page_text") or "")] + [str(c.get("seen") or "") for c in items(rec, "corrections")]
    return any(re.search(rf"(?m)^\W{{0,3}}[{re.escape(FOOT_MARK)}]\s*[A-Za-z]{{2,}}.*[A-Za-z]{{3,}}", n) for n in notes)


# ---------------------------------------------------------------- P8: blanks
SIGN_FIELD = re.compile(r"(?i)\b(done|checked|verified|reviewed|approved|weighed|performed|recorded|prepared|released|"
                        r"issued|inspected|cleaned|compiled)\s*(and\s*\w+\s*)?by\b|sign\s*/?\s*date|signature")


def _inside(inner, outer, slack=15):
    """inner box mostly inside outer box (0-1000 coords)."""
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] - slack <= cx <= outer[2] + slack and outer[1] - slack <= cy <= outer[3] + slack


def valid_box(b):
    return isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]


def stage_name(text):
    return next((s for s in STAGE_ORDER if s.lower() in str(text or "").lower()), None)


PRINTOUT_STRONG = re.compile(r"(?i)batch\s*report|alarm\s*report|audit\s*report|elapsed\s*time|process\s*status|"
                             r"print\s*interval")


def is_printout(rec):
    """Machine printout page: Qwen calls it an equipment printout, or its OCR text has printout words.
    ('Equipment ID' alone is NOT enough - BMR step pages print it too.)"""
    if not rec["ocr"].get("printout_text"):
        return False
    return form(rec).get("page_type") == "equipment_printout" or bool(PRINTOUT_STRONG.search(rec["ocr"]["text"]))


def _xy(d):
    """{'x': 4, 'y': 64} -> (4, 64), else None."""
    try:
        x, y = int((d or {}).get("x") or 0), int((d or {}).get("y") or 0)
    except (TypeError, ValueError, AttributeError):
        return None
    return (x, y) if 0 < x <= y else None
