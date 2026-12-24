"""The 25 rules (rules/final_rules.json) as Python functions. Qwen only reads; every decision is made here.

Each rule's "check" name maps to:
  PAGE_CHECKS[name](rec, mem, rule) -> findings on this page (may use / update the memory)
  END_CHECKS[name](mem, rule)       -> findings after the last page
A finding with verify=True was read by Qwen and gets a second look (verify.py) before it is reported.
"""
import re
from datetime import date, datetime, timedelta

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
        if t.get("struck_off"):
            return True
        cols = [norm(c) for c in t.get("struck_columns") or [] if norm(c)]
        rows = [norm(r) for r in t.get("struck_rows") or [] if norm(r)]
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


# ================================================================ page checks

# ---------------------------------------------------------------- P1: batch number same on every page
def with_lot(value, ref, lot_rx):
    """The batch number followed only by a lot suffix ('ZE30006LOTA', 'ZE30006 (Lot-B)') -> same batch."""
    v, r = re.sub(r"[^A-Z0-9]", "", str(value).upper()), re.sub(r"[^A-Z0-9]", "", str(ref).upper())
    return bool(r) and v.startswith(r) and bool(re.fullmatch(lot_rx, v[len(r):]))


PREV_BATCH = re.compile(r"(?i)\b(previous|prev\.?|last)\s*(batch|b\.?\s*no|lot)")
LOOKALIKE = str.maketrans("OQDILSZBG", "001115286")        # OCR / handwriting look-alikes -> one form


def _canon(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper()).translate(LOOKALIKE)


def previous_codes(rec):
    """Values written after a 'Previous Batch Number' / 'Last batch' label on this page (page reading + OCR), each
    as one joined code ('Previous Batch Number | ZS 40032' -> 'ZS40032' in look-alike form)."""
    found = set()
    for text in ((rec.get("llm") or {}).get("page_text"), (rec.get("ocr") or {}).get("text")):
        for line in str(text or "").splitlines():
            m = PREV_BATCH.search(line)
            if not m:
                continue
            rest = re.sub(r"(?i)^[\s:|.\-]*(number|num|no)\b[\s:|.\-]*", "", line[m.end():])   # rest of the label
            rest = re.split(r"\s{3,}|\|", rest.strip())[0]                  # up to the next field of the line
            raw = re.sub(r"[\s.\-_/:]", "", rest.replace("$", "S")).upper()
            # only a value shaped like a batch number ('ZS40032'), never prose ('of campaign', 'completion on ...')
            if re.fullmatch(r"[A-Z0-9]{5,14}", raw) and len(re.findall(r"\d", raw)) >= 3:
                found.add(_canon(raw))
    return found


def previous_batch(rec, code):
    """A code the reader gave as the page's batch no. that is really another batch's number: the value of the
    page's 'Previous Batch Number' / 'Last batch' field (also when the issue stamp prints it again), or - when that
    value could not be read - a code not printed on any other line of a page with such a label.
    Another batch's number is never this page's batch number (user 2026-12-09)."""
    want = _canon(code)
    if not want:
        return False
    if want in previous_codes(rec):
        return True
    text = (rec.get("ocr") or {}).get("text") or ""
    if not PREV_BATCH.search(text):
        return False
    return not any(want in _canon(line) for line in text.splitlines() if not PREV_BATCH.search(line))


def batch_same(rec, mem, rule):                                                     # P1
    """The batch number of the PDF is stored once (memory) and looked for on every page: OCR of the top part
    (with or without a 'Batch No.' label), else the page form's batch no., else a focused Qwen look.
    Not found -> 'Batch number mismatch' when a different code is shown, 'Batch number not present' when the page
    has no batch number at all."""
    p1 = rec.get("p1") or {}
    ref = p1.get("ref")
    if not ref:
        return []
    mem.batch_ref = ref
    mem.mark(rule["id"])
    if p1.get("found_by"):
        return []
    if not is_bmr_page(rec):
        return []                                       # only BMR (BPR) main pages: annexures, printouts, logs,
                                                        # certificates are not checked (user 2026-12-14)
    header = {"bbox": [0, 0, 1000, int((rule.get("params") or {}).get("header_height", 450))]}
    # a 'Previous Batch Number' value is another batch's number: never compared (OCR codes on such lines are already
    # left out by the page reader)
    other = next((v for v in [p1.get("qwen"), p1.get("form")] + list(p1.get("ocr_other") or [])
                  if v and not previous_batch(rec, v)), None)
    if other and with_lot(other, ref, (rule.get("params") or {}).get("lot_suffix", r"LOT[A-Z0-9]{1,2}")):
        return []                                       # 'ZE30006 LOT A' / 'ZE30006 (Lot-B)' = this batch, lot A / B
    if other and any(_canon(p) == _canon(ref) for p in re.split(r"\s*(?:[,;&+]|\band\b)\s*", str(other), flags=re.I)):
        return []                                       # 'ZE30005, ZE30006': a form shared by two batches, ours listed
    if other:
        f = finding(rule, rec["page_no"], f"Batch No. on the page: {other}", "Batch number mismatch",
                    f"Page shows batch {other}, expected {ref} (batch number of this BMR)",
                    header, location="Batch No.", verify=True)
        return [{**f, "locate": {"batch": str(other)}}]  # box snapped to the written number (blank_check.snap_findings)
    return [finding(rule, rec["page_no"], "Batch No. not found on the page", "Batch number not present",
                    f"Batch number {ref} not written in the page header / top part"
                    + ("" if p1.get("has_header", True) else " (page has no header)"),
                    None, location="Page header")]           # nothing to point at: no box


def batch_end(mem, rule):                                                           # P1
    """Nothing left for the end: every page is checked against the stored batch number right away."""
    return []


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


def polybag_blanks(rec, mem, rule):
    """P12 from the blank check: every empty place (cell / sign box) of a polybag table that no strike line / NA
    covers -> one finding per table. A struck-off table gives nothing (same rules as P8 / P2)."""
    out, page_poly = [], form(rec).get("page_type") == "polybag_record"
    for p in (rec.get("p8") or {}).get("places") or []:
        if not (page_poly or POLYBAG.search(f"{p.get('table')} {p.get('label')} {p.get('row')} {p.get('column')}")):
            continue
        mem.mark(rule["id"])
        if p.get("decision") not in ("blank", "check"):
            continue                                                                # filled / struck / NA / grey
        col = str(p.get("column") or p.get("label") or "entry").strip()
        where = " / ".join(dict.fromkeys(str(x).strip() for x in (p.get("table"), p.get("row") or
                                                                    (f"row {p['row_no']}" if p.get("row_no") else ""))
                                         if str(x or "").strip())) or "polybag table"
        sign = p.get("kind") == "sign" or SIGN_FIELD.search(col)
        f = finding(rule, rec, f"'{col}' ({where}) is empty",
                    "Polybag verification not signed" if sign else "Polybag record not filled",
                    f"Polybag table entry '{col}' is empty and not struck off / NA", {"bbox": p.get("bbox"), "label": col})
        f |= {"merge_key": (str(p.get("table")), "sign" if sign else "entry"), "row_label": where}
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return out


def polybag_signs(rec, mem, rule):                                                  # P12
    """ONLY sign + date: every USED polybag row is signed and dated (in the box or the row's date column).
    Struck-off / NA rows and completely empty rows are skipped (empty cells are P8).
    When the blank check ran, empty polybag places come from it (struck table -> nothing)."""
    if rec.get("p8") and not rec["p8"].get("error"):
        return polybag_blanks(rec, mem, rule) + _polybag_dates(rec, mem, rule)
    out = []
    dated, merged = dated_columns(rec), merged_signed(rec)
    for box in items(rec, "sign_boxes"):
        if not polybag_box(box, rec) or box.get("struck_off") or not is_sign_box(box) or in_struck_table(rec, box):
            continue
        prow0 = next((r for r in items(rec, "polybag_rows") if norm(r.get("stage")) and
                      norm(r.get("stage")) in norm(f"{box.get('row')} {box.get('section')}")), None)
        if prow0 and re.search(r"(?i)destr", str(box.get("label"))):
            dq = number(prow0.get("destroyed"))
            if not dq or dq[0] == 0:
                continue                                # nothing destroyed: no destruction sign / date needed
        if not box.get("signed") and box.get("row_used") is False:
            continue                                                                # unused row
        col = (norm(box.get("label")), norm(box.get("section")))
        if not box.get("signed") and (row_signed(rec, box) or col in merged):
            continue                                    # row signed + dated elsewhere (Remark / strike-off sign)
        prow = next((r for r in items(rec, "polybag_rows") if norm(r.get("stage")) and
                     norm(r.get("stage")) in norm(f"{box.get('row')} {box.get('section')}")), None)
        if prow and not box.get("signed"):
            if prow.get("struck_off") or prow.get("remark_signed"):
                continue                                # row struck off / signed + dated in Remark
            destroyed = number(prow.get("destroyed"))
            if re.search(r"(?i)destr", str(box.get("label"))) and (not destroyed or destroyed[0] == 0):
                continue                                # nothing destroyed: no destruction sign needed
            if not any(str(prow.get(k) or "").strip() not in ("", "NA", "-") for k in ("issued", "used", "requested")):
                continue                                # stage row not used
        mem.mark(rule["id"])
        where = f"'{box.get('label') or 'Sign'}' (" + (" / ".join(
            str(x) for x in dict.fromkeys([box.get("section") or "polybag", box.get("row")]) if x)) + ")"
        if not box.get("signed"):
            out.append(finding(rule, rec, f"{where} is empty", "Polybag verification not signed",
                               "Polybag row is filled but not signed by the person who verified it", box, verify=True)
                       | {"merge_key": (box.get("label"), box.get("section")), "row_label": box.get("row")})
        elif not (parse_date(box.get("date")) or parse_date(box.get("row_date"))) and col not in dated:
            out.append(finding(rule, rec, f"{where} signed, no date", "Polybag sign without date",
                               "Polybag verification is signed but no date is written in the box or the row",
                               box, verify=True) | {"merge_key": (box.get("label"), box.get("section")), "row_label": box.get("row")})
    return out


def _polybag_dates(rec, mem, rule):
    """Signed polybag boxes without a date (the blank check only knows empty / filled)."""
    out, dated = [], dated_columns(rec)
    for box in items(rec, "sign_boxes"):
        if not polybag_box(box, rec) or box.get("struck_off") or not is_sign_box(box) or in_struck_table(rec, box):
            continue
        if box.get("signed") and box.get("date_field") and not (parse_date(box.get("date")) or
                                                                parse_date(box.get("row_date"))) \
                and (norm(box.get("label")), norm(box.get("section"))) not in dated:
            where = f"'{box.get('label') or 'Sign'}' ({box.get('section') or 'polybag'})"
            out.append(finding(rule, rec, f"{where} signed, no date", "Polybag sign without date",
                               "Polybag verification is signed but no date is written in the box or the row",
                               box, verify=True) | {"merge_key": (box.get("label"), box.get("section")),
                                                    "row_label": box.get("row")})
    return out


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


def unsigned_sections(rec):
    """Sections where not ONE sign box is signed (2+ boxes): the block was not used / is struck off as a whole
    (e.g. a table crossed with one NA line + sign) - a blank, if any, is P8, not a missing signature per row."""
    groups = {}
    for b in items(rec, "sign_boxes"):
        if is_sign_box(b):
            groups.setdefault(norm(b.get("section")), []).append(bool(b.get("signed")) or bool(b.get("struck_off")))
    return {k for k, v in groups.items() if k and len(v) >= 2 and not any(v)}


def sign_blanks(rec, mem, rule, s4=None, polybag=False):
    """P2 'Missing signature' from the blank check: empty sign boxes that no strike line / NA covers (same rules as
    P8, so P2 and P8 never disagree)."""
    out = []
    for p in (rec.get("p8") or {}).get("places") or []:
        own = str(p.get("column") or "") if p.get("kind") == "cell" else str(p.get("label") or p.get("column") or "")
        if not SIGN_FIELD.search(own) or "complet" in own.lower():
            continue                                    # P2 only for a label that asks for a sign ('... By', 'Sign/Date');
                                                        # a status field ('found to be Satisfactory') is not a sign box
        if on_strike_path(rec, p):
            continue                                    # on / at the end of a long strike line: NA strike-off
        where = " / ".join(dict.fromkeys(str(p.get(k) or "").strip() for k in ("table", "row")
                                         if str(p.get(k) or "").strip())) or "this section"
        label = own.strip() or "Sign box"
        if s4 and is_certification({"section": p.get("table"), "label": label}, s4):
            continue                                                                # reported under S4
        if polybag and POLYBAG.search(f"{where} {label}"):
            continue                                                                # reported under P12
        mem.mark(rule["id"])
        if p.get("decision") not in ("blank", "check"):
            continue                                                                # filled / struck / NA
        f = finding(rule, rec, f"'{label}' ({where}) is empty", "Missing signature",
                    f"'{label}' has no signature / date and is not struck off or NA",
                    {"bbox": p.get("bbox"), "label": label}) | {"merge_key": (label,), "row_label": where}
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return out


def diagonal_span(strikes, min_pieces=2):
    """2+ diagonal strike pieces on one page -> (top, bottom) from the first piece's top to the last piece's bottom,
    else None. One long faint line over a whole form is often read as pieces with gaps; what lies in a gap is struck
    too (user 2026-11-30: never a blank / missing sign there)."""
    ys = []
    for s in strikes or []:
        if str(s.get("type") or "").lower() not in ("diagonal", "z", "cross"):
            continue
        try:
            ys.append(sorted((float(s.get("y_from")), float(s.get("y_to")))))
        except (TypeError, ValueError):
            continue
    if len(ys) < min_pieces:
        return None
    return min(y[0] for y in ys), max(y[1] for y in ys)


def on_strike_path(rec, box, pad=40):
    """The box lies on the path of a strike line found by the blank check (rec['p8']['strikes'], y_from..y_to),
    including the sign / date written at the END of the line (pad below / above) -> part of an NA strike-off."""
    b = box.get("bbox")
    if not (isinstance(b, list) and len(b) == 4):
        return False
    yc = (b[1] + b[3]) / 2
    span = diagonal_span((rec.get("p8") or {}).get("strikes"))
    if span and span[0] <= yc <= span[1] + pad:         # in a gap between pieces of one long strike line
        return True
    for s in (rec.get("p8") or {}).get("strikes") or []:
        try:
            y0, y1 = sorted((float(s.get("y_from") or 0), float(s.get("y_to") or 0)))
        except (TypeError, ValueError):
            continue
        if y1 - y0 >= 50 and y0 - pad <= yc <= y1 + pad:    # a long line over rows (not a short dash in one cell)
            return True
    return False


NA_MARK = re.compile(r"(?i)^\W*[nh1il]\s*[/.]?\s*a\W*$")     # 'NA' as the reader often sees it: NA, N/A, 1A, HA


def date_written(text):
    """P2 asks only 'is a date written?': '09/10/1124' (a messy '09/01/24') counts, even if it is no valid date."""
    return bool(parse_date(text) or re.search(r"\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}", str(text or "")))


def signatures(rec, mem, rule, s4=None, polybag=False):                             # P2
    from_blank = bool(rec.get("p8")) and not rec["p8"].get("error")     # blank check answered: sign boxes from it
    out = sign_blanks(rec, mem, rule, s4, polybag) if from_blank else []
    merged, unused, dated = merged_signed(rec), unsigned_sections(rec), dated_columns(rec)
    for box in items(rec, "sign_boxes"):
        if not is_sign_box(box):
            continue                                                                # 'OK' status column, not a sign
        if s4 and is_certification(box, s4):
            continue                                                                # reported under S4
        if polybag and polybag_box(box, rec):
            continue                                                                # reported under P12
        mem.mark(rule["id"])
        if box.get("struck_off") or in_struck_table(rec, box):
            continue                                                                # NA / struck off: not applicable
        if NA_MARK.match(str(box.get("name") or "")) and not parse_date(box.get("date")):
            continue                                                                # 'NA' written (read as '1A' / 'HA'), not a sign
        label = box.get("label") or "Sign box"
        where = " / ".join(str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x) or "this section"
        if not box.get("signed"):
            if from_blank:
                continue                                                            # decided by the blank check above
            if box.get("row_used") is False:
                continue                                                            # whole row empty: P8 (blank / strike-off)
            if (norm(box.get("label")), norm(box.get("section"))) in merged:
                continue                                                            # one signature across the merged column
            if norm(box.get("section")) in unused:
                continue                                                            # whole block unsigned / struck: P8
            if re.match(r"(?i)\s*(grand\s*|sub\s*)?total\b", str(box.get("row") or "")) and any(
                    b is not box and b.get("signed") and norm(b.get("label")) == norm(box.get("label"))
                    and norm(b.get("section")) == norm(box.get("section")) for b in items(rec, "sign_boxes")):
                continue                                                            # Total row: the column is signed for its rows
            out.append(finding(rule, rec, f"'{label}' ({where}) is empty", "Missing signature",
                               f"Step / row was performed but '{label}' has no signature / initials", box, verify=True)
                       | {"merge_key": (label,), "row_label": " / ".join(
                           str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x)})
        elif (box.get("date_field") and not date_written(box.get("date")) and not date_written(box.get("row_date"))
              and (norm(box.get("label")), norm(box.get("section"))) not in dated
              and not on_strike_path(rec, box)):                # strike-off sign at the end of an NA line: no date needed
            # date needed: the form asks for it, or no date is recorded anywhere for that step / row
            reason = "the form asks for a date here"
            out.append(finding(rule, rec, f"'{label}' ({where}) signed, no date", "Date missing",
                               f"'{label}' is signed but the date is not written ({reason})", box, verify=True)
                       | {"merge_key": (label,), "row_label": " / ".join(
                           str(x) for x in dict.fromkeys([box.get("section"), box.get("row")]) if x)})
    return out


# ---------------------------------------------------------------- P3: completion date (page part - end part is completion_end below)
def bmr_page(rec):
    """(X, Y) of 'Page X of Y': header readings first (most agree), the footer print line if no header label."""
    lab, p1, h = form(rec).get("page_label") or {}, rec.get("p1") or {}, rec["ocr"].get("header") or {}
    reads = []
    try:
        if 0 < int(lab.get("x") or 0) <= int(lab.get("y") or 0):
            reads.append((int(lab["x"]), int(lab["y"])))
    except (TypeError, ValueError):
        pass
    reads += [tuple(r) for r in (p1.get("label_header_qwen"), p1.get("label_header_ocr")) if r]
    if h.get("page_x") and h.get("page_y") and 0 < h["page_x"] <= h["page_y"]:
        reads.append((h["page_x"], h["page_y"]))
    if reads:
        return max(reads, key=lambda r: (reads.count(r), r == reads[0]))
    ft = p1.get("label_footer")
    return tuple(ft) if ft else None


REVIEW_SIGN = re.compile(r"(?i)review|releas|approv|verif|\bQA\b")


def _p3_page(p3):
    """(X, Y) of a BMR page from the completion check: header first, footer if no header. None if not a BMR page."""
    if not isinstance(p3, dict) or p3.get("is_bmr_page") is False:
        return None
    for d in (p3.get("header_page") or {}, p3.get("footer_page") or {}):
        try:
            x, y = int(d.get("x") or 0), int(d.get("y") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < x <= y:
            return x, y
    return None


def _xy(d):
    try:
        x, y = int((d or {}).get("x") or 0), int((d or {}).get("y") or 0)
    except (TypeError, ValueError, AttributeError):
        return None
    return (x, y) if 0 < x <= y else None


def _bmr_id(rec):
    """(is_bmr_page, bmr_no, header_xy, footer_xy) - header title block decides a BMR page (P15 reading first,
    the completion reading if P15 did not run). None values = not read."""
    for src in (rec.get("p15"), rec.get("p3")):
        if isinstance(src, dict) and "is_bmr_page" in src:
            no = re.sub(r"\s+", "", str(src.get("bmr_no") or "")).upper()
            return bool(src.get("is_bmr_page")), no, _xy(src.get("header_page")), _xy(src.get("footer_page"))
    return None, "", None, None


def completion_date(rec, mem, rule):                                                # P3 (page part)
    """Batch 'Date of Completion' on BMR 'Page 1 of Y'; review / release dates on BMR 'Page Y of Y'.
    - field empty                                          -> Completion date missing
    - completion date AFTER its own sign date               -> Completion date not correct
    - last-page verify date BEFORE the completion date      -> Completion date not correct (end check)"""
    p3 = rec.get("p3") if isinstance(rec.get("p3"), dict) else None
    xy = _p3_page(p3) if p3 else bmr_page(rec)
    kd = dict(form(rec).get("key_dates") or {})
    if p3 and xy and xy[0] == 1:                               # focused reading wins over the page read
        kd.update(completion_field=bool(p3.get("completion_field")), completion_date=p3.get("completion_date") or "",
                  completion_sign_dates=[p3["completion_sign_date"]] if p3.get("completion_sign_date") else [])
    if (xy and xy[0] == 1) or (not p3 and form(rec).get("page_type") == "product_info"):
        mem.saw_page1 = True                                   # BMR first page is in this PDF
    is_bmr, bmr_no, hxy, fxy = _bmr_id(rec)
    # LAST page of the BMR ('Page Y of Y' in the header, or in the footer): only a BMR page by its header title
    # block (annexures / forms / other documents with 'Page 3 of 3' never count). Which BMR it belongs to is
    # checked at the end against page 1 (same BMR no., same Y, after page 1).
    last = next((v for v in (hxy, fxy, xy) if v and v[0] == v[1] and v[1] > 1), None)
    if last and is_bmr is not False:
        boxes = [{"label": v.get("label"), "date": v.get("date")} for v in (p3.get("verify_dates") or [])
                 if isinstance(v, dict)] if p3 else items(rec, "sign_boxes")
        for b in boxes:
            d = parse_date(b.get("date"))
            if d and (p3 or REVIEW_SIGN.search(f"{b.get('label')} {b.get('section')}")):
                mem.last_review.append((d, rec["page_no"], b.get("label") or "review", b.get("bbox"),
                                        {"bmr": is_bmr, "bmr_no": bmr_no, "y": last[1]}))
    out = []
    page = rec["page_no"]
    start = parse_date(kd.get("commencement_date"))
    if start and not mem.commencement:
        mem.commencement = (start, page)
    is_info = (bool(p3) and bool(xy) and xy[0] == 1) or (
        (form(rec).get("page_type") == "product_info" or parse_date(kd.get("commencement_date")))
        and (not xy or xy[0] == 1))                            # completion date only from BMR 'Page 1 of Y'
    if kd.get("completion_field") and is_info and not mem.completion and not mem.completion_field:
        mem.completion_field = True
        mem.mark(rule["id"])
        box = {"bbox": kd.get("completion_bbox")}
        d = parse_date(kd.get("completion_date"))
        if not d:
            return out + [finding(rule, rec, "Date of completion is empty", "Completion date missing",
                                  "Batch completion date is not written", box, location="Date of Completion",
                                  verify=True)]
        # its own sign / verify dates: from the completion row (key_dates) + sign boxes of the completion block
        rows = [b for b in items(rec, "sign_boxes")
                if re.search(r"(?i)complet", f"{b.get('section')} {b.get('row')} {b.get('label')}")]
        signs = [(x, "sign / verify date") for x in (kd.get("completion_sign_dates") or []) if parse_date(x)]
        signs += [(b.get("date"), b.get("label") or "Done by") for b in rows if parse_date(b.get("date"))]
        if start and abs((d - start).days) > int((rule.get("params") or {}).get("max_batch_days", 180)):
            mem.dropped.append({**finding(rule, rec, f"Date of completion read as {kd.get('completion_date')}",
                                          "Check by hand", f"Far from the commencement date {start:%d/%m/%y}", box),
                                "verified": "completion date probably misread - check by hand"})
            return out
        mem.completion = {"date": d, "page": page, "bbox": kd.get("completion_bbox"),
                          "bmr_no": bmr_no, "y": (xy or hxy or fxy or (0, 0))[1]}
        if signs:
            sd, who = min(((parse_date(x), w) for x, w in signs), key=lambda t: t[0])
            if d > sd:
                bb = [fix_bbox(kd.get("completion_bbox"))] + [fix_bbox(b.get("bbox")) for b in rows]
                bb = [x for x in bb if valid_box(x)]
                both = [min(x[0] for x in bb), min(x[1] for x in bb), max(x[2] for x in bb),
                        max(x[3] for x in bb)] if bb else None
                out.append(finding(rule, rec, f"Date of completion: {d:%d/%m/%y}", "Completion date not correct",
                                   f"Completion date {d:%d/%m/%y} is after its sign / verify date {sd:%d/%m/%y} "
                                   f"({who})", {"bbox": both}, location="Date of Completion", verify=True)
                           | {"p3_before": f"{sd:%d/%m/%Y}"})
    if form(rec).get("page_type") in PROCESS_PAGES:                 # activity dates of the batch itself
        for s in items(rec, "steps"):
            d = parse_date(s.get("date"))
            if d:
                mem.activity_dates.append((d, page, s.get("name") or "step"))
        for b in items(rec, "sign_boxes"):
            d = parse_date(b.get("date"))
            if d and not re.search(r"(?i)review|releas|approv|verif|check|issued|compil",
                                   f"{b.get('label')} {b.get('section')}"):
                mem.activity_dates.append((d, page, f"{b.get('label')} ({b.get('section') or b.get('row') or ''})"))
    return out


# ---------------------------------------------------------------- P5: signature log (signed before the person is in the log?)
PROCESS_PAGES = ("bmr_step", "dispensing", "sampling")


QA_ROLE = re.compile(r"(?i)\bQA\b|IPQA|quality")
OPS_ROLE = re.compile(r"(?i)production|warehouse|\bWH\b|done\s*by|performed|recorded|weigh|dispens|operator")


def sig_log(rec):
    """The signature log table on this page (dict with rows), or None."""
    log = form(rec).get("signature_log")
    return log if isinstance(log, dict) and [r for r in log.get("rows") or [] if isinstance(r, dict)] else None


def has_activity(log):
    cols = " ".join(map(str, log.get("columns") or []))
    return bool(log.get("has_activity_column")) or bool(re.search(r"(?i)activit", cols))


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


def candidate_rows(rows, box):
    """1-based log rows that may have signed this box: QA box -> department QA / activity IPQA (same thing),
    Production / Done-by box -> Production / Warehouse people; then only people whose log date is on or before
    the sign date (if none of them, the role filter alone)."""
    role, signed = box_role(box), parse_date(box.get("date"))
    cands = [i for i, r in enumerate(rows, 1) if not role or person_role(r) == role]
    dated = [i for i in cands if not signed or not parse_date(rows[i - 1].get("date"))
             or parse_date(rows[i - 1].get("date")) <= signed]
    return dated or cands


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


def identify_by_name(box, rows, activity):
    """(row, how) when the written name / initials point to ONE person: unique in the whole log, or unique among
    the people with the expected activity. None when not decidable by text (handwriting compare needed)."""
    hits = name_matches(box.get("name"), rows)
    if len(hits) == 1:
        return hits[0], f"name '{box.get('name')}' written in the box"
    narrowed = [i for i in hits if i in (activity if isinstance(activity, list) else rows_for_activity(rows, activity))]
    if len(narrowed) == 1:
        return narrowed[0], f"name '{box.get('name')}' written in the box"
    return None


DEPTS = {"qa": re.compile(r"(?i)\bQA\b|IPQA|quality"), "warehouse": re.compile(r"(?i)warehouse|\bWH\b|stores?\b"),
         "production": re.compile(r"(?i)production|\bprod\b|\bPD\b|manufactur")}


def box_depts(box):
    """Departments NAMED on the sign box itself ('Checked By (Production / Warehouse)' -> {production, warehouse},
    'Reviewed By QA' -> {qa}). Empty for a plain 'Done By' / 'Verified By' -> user rule: not verified (P5)."""
    text = str(box.get("label") or "")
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
    if not of_role:
        return "none", want, logs_txt, None
    if activity and any(str(r.get("activity") or "").strip() for r in of_role):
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


def calculations(rec, mem, rule):                                                   # P7
    """Qwen only reads (formula, what each symbol means + its value, written result); Python puts the values into the
    formula and computes. Not judged when any symbol has no value."""
    global CLOCK_TOL_MIN, MISREAD_MIN_DIGITS
    CLOCK_TOL_MIN = float((rule.get("params") or {}).get("clock_tolerance_min", 0))
    MISREAD_MIN_DIGITS = int((rule.get("params") or {}).get("misread_min_digits", 3))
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
                (number(i.get("value")) or (0,))[0] == 0 or re.search(r"(?i)\bNA\b|N/A|struck|nil|\bno\b|empty",
                                                                   f"{i.get('value')} {i.get('read_from')}")
                for i in orig_inputs):
            continue                                    # every input NA / struck / 0 but a value is written: the
                                                        # reader missed the part that was used (e.g. block A total)
        if any(number(i.get("value")) is None and NO_VALUE.match(str(i.get("value") or "")) for i in orig_inputs):
            continue                                    # an input not recorded here (NA / EMPTY, e.g. warmed-tablet
                                                        # average A taken from another page): not judged, never as 0
        num_of = lambda v: (number(v) or (None,))[0]                                    # '136.92 Kg' -> 136.92
        old_nums = {num_of(x.get("old_value")) for x in rec.get("p13") or [] if isinstance(x, dict)} - {None, 0}
        corrected = [i for i in orig_inputs if num_of(i.get("value")) in old_nums]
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


# ---------------------------------------------------------------- P8: blanks
SIGN_FIELD = re.compile(r"(?i)\b(done|checked|verified|reviewed|approved|weighed|performed|recorded|prepared|released|"
                        r"issued|inspected|cleaned|compiled)\s*(and\s*\w+\s*)?by\b|sign\s*/?\s*date|signature")


REF_NOTE = re.compile(r"(?i)print\s*-?\s*(out)?\s*attach|attached\s*print|refer\s*(the\s*)?print|see\s*attach|"
                      r"refer\s*(to\s*)?(page|annex|attach)|print\s*-?\s*out\s*attached\W{0,25}(yes|y)\b")


def _covered_by_note(rec, b):
    """A table that holds a reference note written by hand ('Print Attached', 'Refer Print Out', 'See attached',
    'Refer page 12') or 'Printout Attached: Yes' is filled by that printout / page - its empty manual cells are not
    blanks. Looked up in the page copy, inside the blank's own table only (from its title to the next table)."""
    text = str(form(rec).get("page_text") or "")
    name = f"{b.get('table') or ''} {b.get('section') or ''}"
    num = re.search(r"\d+(?:\.\d+)+", name)
    start = text.find(num.group(0)) if num else text.lower().find(norm(name)[:25]) if norm(name) else -1
    if start < 0:
        return False
    end = text.find("\n---", start + 10)
    seg = text[start:end if end > 0 else len(text)]
    seg = re.sub(r"(?i)manual entry shall not be done[^\n]*", "", seg)    # the printed instruction itself is no note
    return bool(REF_NOTE.search(seg))


def no_blanks(rec, mem, rule, p2=None, polybag=False):                              # P8
    mem.mark(rule["id"])
    out = []
    if (rule.get("params") or {}).get("source") == "opencv":         # blank cells found by OpenCV (no LLM)
        for c in rec["ocr"].get("blank_cells") or []:
            label = " / ".join(x for x in (c.get("col_label"), c.get("row_label")) if x) or "table cell"
            if SIGN_FIELD.search(label) or "complet" in label.lower() or (polybag and POLYBAG.search(label)):
                continue                                        # signature / completion / polybag: P2, P3, P12
            out.append({**finding(rule, rec, f"Blank cell: {label}", "Blank",
                                  "Blank - not filled and not struck off (NA / sign / date)",
                                  {"bbox": c["bbox"], "label": label}, verify=True), "mark": "strike"})
        return out
    if (rule.get("params") or {}).get("source") == "blank_check":     # block-by-block check (blank_check.py)
        return blank_check_findings(rec, mem, rule, polybag)
    if form(rec).get("page_struck"):
        return out                                                      # whole form struck off (NA): page is OK
    struck_tables = {norm(t.get("title")) for t in items(rec, "tables") if t.get("struck_off")}
    open_tables = [t for t in items(rec, "tables") if not t.get("struck_off")]
    if items(rec, "tables") and not open_tables:
        return out                                                      # every table of the page is struck off
    for b in items(rec, "blanks"):                                  # Qwen: whole empty areas with no strike-off
        if norm(b.get("table")) and norm(b.get("table")) in struck_tables:
            continue                                                    # its table is struck off as a whole
        if in_struck_table(rec, b, ("field", "column")):
            continue                                                    # strike map: struck table / column / row
        bb0 = fix_bbox(b.get("bbox"))
        if valid_box(bb0) and any(valid_box(fix_bbox(t.get("bbox"))) and _inside(bb0, fix_bbox(t.get("bbox")))
                                  and bb0[3] <= fix_bbox(t.get("bbox"))[1] +
                                  0.18 * (fix_bbox(t.get("bbox"))[3] - fix_bbox(t.get("bbox"))[1])
                                  for t in items(rec, "tables")):
            continue                                                    # header row of a table: printed, never blank
        if re.search(r"(?i)header|heading|title|printed", str(b.get("field"))):
            continue
        if _covered_by_note(rec, b):
            continue                                                    # 'Print Attached' / 'Refer page ..' in the table
        if any(fix_bbox(t.get("bbox")) and valid_box(fix_bbox(t.get("bbox"))) and valid_box(fix_bbox(b.get("bbox")))
               and _inside(fix_bbox(b.get("bbox")), fix_bbox(t.get("bbox"))) for t in items(rec, "tables")
               if t.get("struck_off")):
            continue                                                    # lies inside a struck table
        if b.get("struck_line"):
            continue                                                    # a long pen line crosses it (OpenCV)
        bb = fix_bbox(b.get("bbox"))
        if valid_box(bb) and any(valid_box(fix_bbox(x.get("bbox"))) and _inside(fix_bbox(x.get("bbox")), bb, 0)
                                 for x in items(rec, "readings") + items(rec, "calculations") + [
                                     y for y in items(rec, "sign_boxes") if y.get("signed") or y.get("date")]):
            continue                                                    # values / signatures inside it: not blank
        field = str(b.get("field") or "").strip() or "field"
        if "complet" in field.lower() or SIGN_FIELD.search(field):
            continue                                                    # completion date: P3, sign / date boxes: P2
        if polybag and is_polybag(b, "field"):
            continue                                                    # reported under P12
        f = finding(rule, rec, f"Blank: {field}", "Blank",
                    f"Blank - '{field}' not filled and not struck off (NA / sign / date)", b, verify=True)
        f.update(mark="strike", section=b.get("table") or b.get("section") or "",
                 section_bbox=fix_bbox(b.get("section_bbox")))
        out.append(f)
    return merge_blanks(out)


def blank_check_findings(rec, mem, rule, polybag=False):
    """P8 from blank_check.py: places already decided there (filled / struck / blank / check). Sign / date boxes,
    completion dates and polybag rows are left to P2, P3 and P12."""
    out = []
    for p in (rec.get("p8") or {}).get("places") or []:
        if p.get("decision") not in ("blank", "check"):
            continue
        parts = []
        for k in ("label", "row", "column"):
            v = str(p.get(k) or "").strip()
            if k == "row" and re.fullmatch(r"\d{1,3}", v):
                v = f"Row {v}"                                      # row known only by its Sr. No.
            if v and norm(v) not in {norm(x) for x in parts}:
                parts.append(v)
        if p.get("kind") == "cell" and not str(p.get("row") or "").strip() and p.get("row_no"):
            parts.insert(1 if str(p.get("label") or "").strip() else 0, f"row {p['row_no']}")
        name = " / ".join(parts) or "field"
        # sign / date box (P2), completion date (P3), polybag (P12): judged by the CELL's own column (a table cell)
        # or the field label - a 'Limit' cell in the 'Done By' row is still a P8 blank
        own = str(p.get("column") or "") if p.get("kind") == "cell" else name
        if p.get("kind") == "sign" or SIGN_FIELD.search(own) or "complet" in own.lower() or \
                (polybag and POLYBAG.search(name)):
            continue
        reason = f"Blank - '{name}' not filled and not struck off (NA / sign / date)"
        if str(p.get("outside_text") or "").strip():
            reason += f"; '{p['outside_text']}' is written outside the box (does not count)"
        f = finding(rule, rec, f"Blank: {name}", "Blank", reason, {"bbox": p.get("bbox"), "label": name})
        f.update(mark="strike", section=p.get("table") or "", section_bbox=None)
        if p["decision"] == "check":
            mem.dropped.append({**f, "error": "Check by hand", "verified": "blank check: low confidence reading"})
            continue
        out.append(f)
    return merge_blanks(out)


def _inside(inner, outer, slack=15):
    """inner box mostly inside outer box (0-1000 coords)."""
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] - slack <= cx <= outer[2] + slack and outer[1] - slack <= cy <= outer[3] + slack


def merge_blanks(found):
    """Same page + same section -> one finding listing the empty parts (one area, not one per cell)."""
    out, by = [], {}
    for f in found:
        k = (f["page"], f.get("section") or f["finding"])
        b = f.get("bbox")
        # join only cells that touch the group's area: a filled row in between starts a new area (box never covers values)
        g = next((g for g in by.get(k, []) if not (valid_box(g.get("bbox")) and valid_box(b))
                  or (b[1] <= g["bbox"][3] + 12 and b[3] >= g["bbox"][1] - 12
                      and b[0] <= g["bbox"][2] + 12 and b[2] >= g["bbox"][0] - 12)), None)
        if g is None:
            by.setdefault(k, []).append(f)
            out.append(f)
            continue
        g["finding"] += "; " + f["finding"].removeprefix("Blank: ")
        g["reason"] = f"Blank - {g['finding'].removeprefix('Blank: ')} not filled and not struck off (NA / sign / date)"
        g["evidence"] = g["reason"]
        if valid_box(g.get("bbox")) and valid_box(f.get("bbox")):
            g["bbox"] = [min(g["bbox"][0], f["bbox"][0]), min(g["bbox"][1], f["bbox"][1]),
                         max(g["bbox"][2], f["bbox"][2]), max(g["bbox"][3], f["bbox"][3])]
    return out


def valid_box(b):
    return isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]


# heading of an end-of-stage review block (not ordinary Checked by / Released by boxes inside a step)

# ---------------------------------------------------------------- P9: end-of-stage review
REVIEW_BLOCK = re.compile(r"(?i)review\s+of\s+(the\s+)?b\s*[mp]\s*r|batch\s+record\s+(is\s+)?review|"
                          r"record\s+review\s+and\s+release|for\s+next\s+stage|"
                          r"release\s+for\s+(granulation|compression|coating|inspection|packing|blending|filling)")


def stage_name(text):
    return next((s for s in STAGE_ORDER if s.lower() in str(text or "").lower()), None)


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
        if period > standard + 1e-9:
            f = finding(rule, rec, f"{h.get('label') or 'Hold time'}: {h.get('recorded')}", "Hold time exceeded",
                        f"Hold time period {h.get('recorded')} ({period:g} h) is more than the standard period "
                        f"{h.get('limit')} ({standard:g} h)", h, verify=True)
            out.append({**f, "p10": {"label": h.get("label"), "recorded": h.get("recorded"), "limit": h.get("limit")}})
    return out


# ---------------------------------------------------------------- P11: equipment printouts (Python OCR only)
DT_ROW = re.compile(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2}:\d{2})\s*(.*)")
HEADER_WORDS = re.compile(r"(?i)SAP\s*ID|BATCH\s*SIZE|PRINTED|CAPACITY|EXPIRY")


def _dt(d, t):
    try:
        return datetime.strptime(f"{d} {t}", "%d/%m/%Y %H:%M:%S")
    except ValueError:
        return None


def _grab(rx, text):
    m = re.search(rx, text, re.I)
    return m.group(1).strip() if m else None


def parse_printout(text):
    """Machine-printed equipment report -> header fields, data rows, alarms."""
    p = {"kind": "alarm" if re.search(r"(?i)alarm\s*report", text) else "audit" if re.search(r"(?i)audit\s*report", text)
         else "batch",
         "equipment": _grab(r"EQUIPMENT\s*ID\s*[:;=+]?\s*([A-Z0-9][A-Z0-9/\-]{5,})", text),
         "batch_no": _grab(r"BATCH\s*NO\s*[:;=+]?\s*([A-Z0-9]{5,})", text),
         "product": _grab(r"PRODUCT\s*NAME\s*[:;=+]?\s*([^\n]{3,40})", text),
         "set_time": number(_grab(r"STEP\s*1\s*\w*\s*TIME\s*[—\-]?\s*(\d+)", text)),
         "set_speed": number(_grab(r"STEP\s*1\s*\w*\s*RPM\s*[—\-]?\s*(\d+)", text)),
         "interval": [max(int(x) for x in re.findall(r"(?i)PRINT\s*INTERVAL\W{0,4}(?:\w{1,2}\W{1,3})?(\d+)\s*MIN", text))]
         if re.search(r"(?i)PRINT\s*INTERVAL\W{0,4}(?:\w{1,2}\W{1,3})?(\d+)\s*MIN", text)
         else number(_grab(r"PRINT\s*INTERVAL\s*[—\-]?\s*(\d+)", text)),   # FBD: two blocks (1 / 5 min) -> larger
         "start": None, "end": None, "rows": [], "alarms": []}
    for key, word in (("start", "START"), ("end", "END")):
        m = re.search(rf"{word}\s*TIME\s*[:;+]?\s*(\d{{2}}/\d{{2}}/\d{{4}})\s+(\d{{1,2}}:\d{{2}}:\d{{2}})", text, re.I)
        p[key] = _dt(*m.groups()) if m else None
    p["machine"] = ("blender" if re.search(r"(?i)blender", text) else "fbd" if re.search(r"(?i)fluid\s*bed|\bFBD\b", text)
                    else "rmg" if re.search(r"(?i)mixer\s*granulator|\bRMG\b", text) else "other")
    p["unparsed"] = []                                  # clock times of lines OCR could not read as a full row
    for line in text.splitlines():
        m = DT_ROW.search(line)
        if HEADER_WORDS.search(line) or re.search(r"(?i)(START|END)\s*TIME", line):
            continue
        if not m:
            t = re.search(r"(\d{1,2})[:.](\d{2})[:.](\d{2})", line)
            if t:
                p["unparsed"].append(int(t.group(1)) * 3600 + int(t.group(2)) * 60 + int(t.group(3)))
            continue
        when, rest = _dt(m.group(1), m.group(2)), m.group(3)
        if not when:
            p["unparsed"].append(sum(int(x) * k for x, k in zip(m.group(2).split(":"), (3600, 60, 1))))
            continue
        if p["kind"] == "alarm":
            state = _grab(r"\b(OUTGOING|INCOMING|ACKNOWLEDGED|ACK\w*|ACTIVE)\b", rest)
            text_ = re.sub(r"(?i)\b(OUTGOING|INCOMING|ACK\w*|ACTIVE)\b.*", "", re.sub(r"^\W*\d+\W*", "", rest)).strip(" |")
            p["alarms"].append({"time": when, "text": text_, "state": state})
        else:
            # "| 16 STEP 1 RUNNING" -> numbers before the first real word, then the status text
            tokens = re.findall(r"[A-Za-z]+|\d+(?:\.\d+)?", rest)
            first_word = next((i for i, t in enumerate(tokens) if t.isalpha() and len(t) >= 3), len(tokens))
            nums = [t for t in tokens[:first_word] if not t.isalpha()]
            p["rows"].append({"time": when, "speed": float(nums[-1]) if nums else None,
                              "status": " ".join(tokens[first_word:])})
    return p


def same_id(a, b):
    """Equipment IDs equal, tolerating OCR slips such as 'ZBIMC' for 'ZB/MC'."""
    from difflib import SequenceMatcher
    x, y = norm(a), norm(b)
    if not (x and y) or _id_tail(x) != _id_tail(y):        # 2004/001, 2004/004, 2004/007 = different machines
        return False
    return x == y or SequenceMatcher(None, x, y).ratio() >= 0.85


def _id_tail(text):
    """Last 3 digits of an equipment ID (its own number): 'ZB/MC/TAB/2004/007' -> '007'."""
    return re.sub(r"\D", "", str(text or ""))[-3:]


PRINTOUT_STRONG = re.compile(r"(?i)batch\s*report|alarm\s*report|audit\s*report|elapsed\s*time|process\s*status|"
                             r"print\s*interval")


def is_printout(rec):
    """Machine printout page: Qwen calls it an equipment printout, or its OCR text has printout words.
    ('Equipment ID' alone is NOT enough - BMR step pages print it too.)"""
    if not rec["ocr"].get("printout_text"):
        return False
    return form(rec).get("page_type") == "equipment_printout" or bool(PRINTOUT_STRONG.search(rec["ocr"]["text"]))


def printout_vs_bmr(rec, mem, rule):                                                # P11 (page part: collect)
    mem.equip_steps += [s for s in rec.get("equip_steps") or [] if isinstance(s, dict)]   # BMR side, stored
    if not is_printout(rec):
        return []
    text = rec["ocr"]["printout_text"]
    p = parse_printout(text)
    p["pages"] = [rec["page_no"]]
    _fill_from_llm(p, form(rec).get("printout") or {})        # Claude's reading fills what OCR missed
    last = mem.printouts[-1] if mem.printouts else None
    if (not p["equipment"] and last and last["kind"] == p["kind"]
            and last["pages"][-1] == rec["page_no"] - 1):                          # page 2 of the same report
        last["rows"] += p["rows"]
        last["alarms"] += p["alarms"]
        last["unparsed"] += p["unparsed"]
        last["pages"].append(rec["page_no"])
    elif p["equipment"] or p["rows"] or p["alarms"]:
        mem.printouts.append(p)
    return []


def _llm_dt(value):
    m = re.search(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2}(?::\d{2})?)", str(value or ""))
    if not m:
        return None
    t = m.group(2) if m.group(2).count(":") == 2 else m.group(2) + ":00"
    return _dt(m.group(1), t)


def _fill_from_llm(p, lp):
    """Printout fields OCR could not read are taken from the page form's printout reading (Claude)."""
    if not isinstance(lp, dict) or not lp:
        return
    lid = str(lp.get("equipment_id") or "").strip()
    if lid and p.get("equipment") and _id_tail(lid) != _id_tail(p["equipment"]):
        p["equipment"] = lid                             # OCR slip in the machine number (001 read as 004)
    for key, src in (("equipment", "equipment_id"), ("batch_no", "batch_no"), ("product", "product")):
        if not p.get(key) and str(lp.get(src) or "").strip():
            p[key] = str(lp[src]).strip()
    for key, src in (("start", "start"), ("end", "end")):
        if not p.get(key):
            p[key] = _llm_dt(lp.get(src))
    for key, src in (("set_time", "set_time_min"), ("set_speed", "set_speed_rpm"), ("interval", "print_interval_min")):
        if not p.get(key):
            p[key] = number(lp.get(src))
    if p["kind"] == "batch" and len(lp.get("rows") or []) > len(p["rows"]):   # Claude saw more data rows
        rows = []
        for r in lp.get("rows") or []:
            when = _llm_dt(r.get("time")) if isinstance(r, dict) else None
            if when:
                v = number(r.get("speed_rpm"))
                rows.append({"time": when, "speed": v[0] if v else None, "status": str(r.get("status") or "")})
        if len(rows) > len(p["rows"]):
            p["rows"], p["unparsed"] = rows, []
    if p["kind"] == "alarm" and len(lp.get("alarms") or []) > len(p["alarms"]):
        p["alarms"] = [{"time": _llm_dt(a.get("time")), "text": str(a.get("text") or ""), "state": a.get("state")}
                       for a in lp["alarms"] if isinstance(a, dict) and _llm_dt(a.get("time"))]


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


# ---------------------------------------------------------------- P13: overwriting / GDP corrections
def _correction_findings(rec, mem, rule, issues, error):
    out = []
    for c in items(rec, "corrections"):
        if c.get("issue") in issues:
            out.append(finding(rule, rec, f"{c.get('field')}: {c.get('seen') or c.get('issue')}", error,
                               f"{c.get('issue').replace('_', ' ')}: {c.get('seen') or ''}".strip(), c, verify=True))
    mem.mark(rule["id"])
    return out


def has_handwriting(rec):
    """Page with handwritten entries (P13 looks only there): values, signed boxes, dates, results, log rows.
    Equipment printouts and printed-only pages are skipped."""
    f = form(rec)
    if not f or f.get("page_type") == "equipment_printout":
        return False
    return bool(any(str(r.get("value") or "").strip() for r in items(rec, "readings"))
                or any(b.get("signed") or str(b.get("date") or "").strip() for b in items(rec, "sign_boxes"))
                or any(str(s.get("date") or s.get("start") or "").strip() for s in items(rec, "steps"))
                or any(str(c.get("written_result") or "").strip() for c in items(rec, "calculations"))
                or any(str(h.get("recorded") or "").strip() for h in items(rec, "hold_times"))
                or items(rec, "variables") or items(rec, "materials") or items(rec, "balances")
                or (sig_log(rec) or {}).get("rows") or f.get("review", {}).get("production_review_signed")
                or f.get("review", {}).get("qa_review_signed"))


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


# ---------------------------------------------------------------- P14: sequence of activities (page part + end part)
def end_before_start(start, end, overnight_hours=12):
    """End clock time before start, unless it is an overnight run of at most overnight_hours."""
    a, b = minutes(start), minutes(end)
    return a is not None and b is not None and b < a and (b + 1440 - a) > overnight_hours * 60


def out_of_sequence(when, has_time, prev, prev_has_time, tolerance_min):
    """Step earlier than a previous step: a whole day earlier, or (both with times) the same day more than
    tolerance minutes earlier (parallel activities may overlap a little)."""
    days = (prev.date() - when.date()).days
    if days >= 1:
        return True
    return days == 0 and has_time and prev_has_time and (prev - when).total_seconds() / 60 > tolerance_min


def lot_of(step, name=""):
    """Lot / part of a step ('Lot-A', 'Lot B', 'Lot 1', 'Part-II') - steps are ordered only within the same lot."""
    bare = re.fullmatch(r"(?i)\s*([A-Z]|\d{1,2}|[IVX]{1,4})\s*\.?\s*", str(step.get("lot") or ""))
    if bare:                                            # lot column holds just 'A' / 'B' / '2' / 'II'
        return bare.group(1).upper()
    m = re.search(r"(?i)\b(lot|part|batch\s*part)\s*[-:#]?\s*([A-Z0-9]{1,3})\b", f"{step.get('lot') or ''} {name} {step.get('row') or ''}")
    return m.group(2).upper() if m else ""


def _step_box(s):
    """A step's box for the PDF mark; a box covering most of the page is dropped (mark goes to the reason box)."""
    b = fix_bbox(s.get("bbox"))
    if valid_box(b) and (b[2] - b[0]) * (b[3] - b[1]) > 250000:
        return {**s, "bbox": None}
    return s


def sequence(rec, mem, rule):                                                       # P14
    """Page by page. 1) end not before start on each step; 2) process steps in BMR order are not earlier than the
    latest previous step (day, or same day beyond the tolerance). A date far from the batch dates is a misread:
    not used, not remembered, listed for checking by hand."""
    if rec.get("seq_events") is not None:                  # focused reading ran: per-lot check across pages
        return sequence_events(rec, mem, rule)
    params = rule.get("params") or {}
    tol, night = float(params.get("same_day_tolerance_min", 60)), float(params.get("overnight_hours", 12))
    max_days = int(params.get("max_batch_days", 180))
    out = []
    for s in items(rec, "steps"):
        name = s.get("name") or "step"
        if minutes(s.get("start")) is not None and minutes(s.get("end")) is not None:
            mem.mark(rule["id"])
            if end_before_start(s.get("start"), s.get("end"), night):
                out.append(finding(rule, rec, f"{name}: start {s.get('start')}, end {s.get('end')}", "End before start",
                                   f"End time {s.get('end')} is before start time {s.get('start')}", _step_box(s), verify=True)
                           | {"p14": {"kind": "end", "night": night}})
        d = parse_date(s.get("date"))
        if not d or form(rec).get("page_type") not in ("bmr_step", "dispensing") or not is_bmr_page(rec):
            continue                                    # order only on BMR process pages (attachments are not in order)
        ref = mem.commencement[0] if mem.commencement else (sorted(mem.step_dates)[len(mem.step_dates) // 2]
                                                             if mem.step_dates else None)
        if ref and abs((d - ref).days) > max_days:                                  # e.g. '21/06/42' for 2024
            mem.dropped.append({**finding(rule, rec, f"{name}: date read as {s.get('date')}", "Check by hand",
                                          f"Far from the batch dates (around {ref:%d/%m/%y})", s),
                                "verified": "date probably misread - not used for the sequence check"})
            continue
        a = minutes(s.get("start"))
        when = datetime(d.year, d.month, d.day) if a is None else datetime(d.year, d.month, d.day, a // 60, a % 60)
        if mem.commencement and d < mem.commencement[0] and (mem.commencement[0] - d).days <= max_days:
            mem.mark(rule["id"])                        # no activity before the batch commencement date
            out.append(finding(rule, rec, f"{name} on {d:%d/%m/%y}", "Out of sequence",
                               f"Before the batch commencement date {mem.commencement[0]:%d/%m/%y} "
                               f"(page {mem.commencement[1]})", _step_box(s), verify=True)
                       | {"p14": {"kind": "order", "prev": datetime.combine(mem.commencement[0], datetime.min.time()).isoformat(),
                                  "prev_time": False, "tol": tol}})
        elif (prev_step := mem.lot_steps.get((rec["page_no"], lot_of(s, name)))):   # same page AND same lot only:
            mem.mark(rule["id"])                                        # Lot-A and Lot-B are separate runs
            prev, prev_page, prev_name, prev_time = prev_step
            same_step = norm(prev_name)[:12] == norm(name)[:12]           # same step in another column: parallel part
            night_shift = (a is not None and prev_time and prev.date() == when.date()
                           and prev.hour >= 18 and when.hour < 6)        # 22:00 then 00:14 = after midnight
            # the earlier step has only a date (no time) one digit away from this date (09/04 vs 08/04): a misread
            # handwritten digit, not a sure sequence error -> check by hand
            one_digit = not prev_time and sum(x != y for x, y in zip(f"{prev:%d%m%y}", f"{d:%d%m%y}")) == 1
            if not same_step and not night_shift and one_digit and out_of_sequence(when, a is not None, prev, prev_time, tol):
                mem.dropped.append({**finding(rule, rec, f"{name} on {d:%d/%m/%y}", "Check by hand",
                                              f"'{prev_name}' date {prev:%d/%m/%y} is one digit away", _step_box(s)),
                                    "verified": "the earlier date was probably misread by one digit - check by hand"})
            elif not same_step and not night_shift and out_of_sequence(when, a is not None, prev, prev_time, tol):
                shown = f"{when:%d/%m/%y %H:%M}" if a is not None else f"{d:%d/%m/%y}"
                was = f"{prev:%d/%m/%y %H:%M}" if prev_time else f"{prev:%d/%m/%y}"
                out.append(finding(rule, rec, f"{name} on {shown}", "Out of sequence",
                                   f"Earlier than '{prev_name}' on {was} (page {prev_page}), which comes before it in "
                                   f"the BMR", _step_box(s), verify=True)
                           | {"p14": {"kind": "order", "prev": prev.isoformat(), "prev_time": prev_time, "tol": tol}})
        mem.step_dates.append(d)
        mem.step_seq.append((rec["page_no"], d, name, _step_box(s)))
        mem.page_dates.setdefault(rec["page_no"], set()).update(
            x for x in (parse_date(b.get("date")) for b in items(rec, "sign_boxes")) if x)
        if not mem.last_step or mem.last_step[1] != rec["page_no"] or when > mem.last_step[0]:
            mem.last_step = (when, rec["page_no"], name, a is not None)
        key = (rec["page_no"], lot_of(s, name))
        if key not in mem.lot_steps or when > mem.lot_steps[key][0]:
            mem.lot_steps[key] = (when, rec["page_no"], name, a is not None)
    return out


def sequence_events(rec, mem, rule):
    """P14 from the focused reading: per lot, in BMR order across pages -
    1) end not before start; 2) a step does not START before the previous step of the same lot STARTED (start
    order: parallel steps such as binder preparation during dry mixing are fine). Slack: step_overlap_min.
    A step for the whole batch (lot "") is compared with every lot."""
    params = rule.get("params") or {}
    overlap = float(params.get("step_overlap_min", 0))
    night = float(params.get("overnight_hours", 12))
    out = []
    for e in rec.get("seq_events") or []:
        s, t = minutes(e.get("start")), minutes(e.get("end"))
        if s is None and t is None:
            continue
        lot = norm(e.get("lot")) or "all"
        d = parse_date(e.get("date")) or mem.seq_day.get(lot) or mem.seq_day.get("all")
        if not d:
            continue                                            # no date for this step anywhere yet
        mem.seq_day[lot] = d
        mem.mark(rule["id"])
        name = f"{e.get('step') or 'step'}" + (f" ({e.get('lot')})" if e.get("lot") else "")
        box = {"bbox": e.get("box")}
        base = datetime(d.year, d.month, d.day)
        start = base + timedelta(minutes=s) if s is not None else None
        end = base + timedelta(minutes=t) if t is not None else None
        if start and end and end < start:
            if (start - end).total_seconds() / 3600 >= night:   # 22:30 -> 01:10: ran past midnight
                end += timedelta(days=1)
            else:
                out.append(finding(rule, rec, f"{name}: start {e.get('start')}, end {e.get('end')}", "End before start",
                                   f"End time {e.get('end')} is before start time {e.get('start')}", box, verify=True))
        first = start or end
        prevs = [mem.seq_last[k] for k in (mem.seq_last if lot == "all" else (lot, "all")) if k in mem.seq_last]
        if prevs:
            p_start, p_page, p_name = max(prevs, key=lambda x: x[0])
            if first < p_start - timedelta(minutes=overlap) and (p_start - first).days < 1:
                out.append(finding(rule, rec, f"{name} starts {first:%d/%m/%y %H:%M}", "Out of sequence",
                                   f"Starts before '{p_name}' started at {p_start:%d/%m/%y %H:%M} (page {p_page}), "
                                   f"which comes before it in the BMR", box, verify=True))
        last = first
        for k in ([lot] if lot != "all" else list(mem.seq_last) + ["all"]):
            if k not in mem.seq_last or last > mem.seq_last[k][0]:
                mem.seq_last[k] = (last, rec["page_no"], name)
    return out


def _digit_slip_date(a, b):
    """Two dates that differ in exactly one look-alike digit (12/04/23 vs 13/04/23)."""
    x, y = f"{a:%d%m%y}", f"{b:%d%m%y}"
    diff = [(i, j) for i, j in zip(x, y) if i != j]
    return len(diff) == 1 and (diff[0][1] in CONFUSABLE.get(diff[0][0], "") or diff[0][0] in CONFUSABLE.get(diff[0][1], "")
                               or {diff[0][0], diff[0][1]} == {"2", "3"})


def sequence_end(mem, rule):                                                        # P14 (after the last page)
    """Dates across BMR process pages must run in order (08 -> 09 -> 10 ...). The longest run of page dates in order
    is kept; ONLY the pages that do not fit it are flagged (e.g. one page dated 12/04 among pages dated 09-10/04) -
    not every later page."""
    pages = {}
    for page, d, name, step in mem.step_seq:
        pages.setdefault(page, []).append((d, name, step))
    order = sorted(pages)
    if len(order) < 3:
        return []
    mem.mark(rule["id"])
    day = {p: min(x[0] for x in pages[p]) for p in order}          # the page's (earliest) activity date
    # longest non-decreasing subsequence of page dates (O(n^2) - a BMR has < 200 process pages)
    best, prev = [1] * len(order), [-1] * len(order)
    for i in range(len(order)):
        for j in range(i):
            if day[order[j]] <= day[order[i]] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    k = max(range(len(order)), key=lambda i: best[i])
    keep = set()
    while k != -1:
        keep.add(order[k])
        k = prev[k]
    out = []
    for i, p in enumerate(order):
        if p in keep:
            continue
        before = [day[q] for q in order[:i] if q in keep][-2:]
        after = [day[q] for q in order[i + 1:] if q in keep][:2]
        around = sorted(before + after)
        span = (f"{around[0]:%d/%m/%y}" + (f" - {around[-1]:%d/%m/%y}" if around[-1] != around[0] else "")) if around else "?"
        d, name, step = min(pages[p], key=lambda x: x[0])
        lo, hi = (min(around), max(around)) if around else (None, None)
        others = [x for x in mem.page_dates.get(p, ()) if lo and lo <= x <= hi]
        slip = lo and any(_digit_slip_date(d, x) for x in around)
        if others or slip:                              # e.g. '12/04' read for '13/04' (Checked By on that page: 13/04)
            why = (f"other dates on the page ({', '.join(f'{x:%d/%m/%y}' for x in sorted(others)[:3])}) fit the "
                   f"sequence" if others else "one look-alike digit away from the dates around it")
            mem.dropped.append({**finding(rule, p, f"{name}: date read as {d:%d/%m/%y}", "Check by hand",
                                          f"Out of the date sequence ({span}), but {why} - probably misread", step),
                                "verified": "date probably misread - check by hand"})
            continue
        out.append(finding(rule, p, f"{name} on {d:%d/%m/%y}", "Out of sequence",
                           f"Dated {d:%d/%m/%y}, but the BMR pages before and after it are dated {span}", step,
                           verify=True) | {"p14": {"kind": "page", "around": span}})
    return out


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


# ================================================================ end checks (after the last page)

# ---------------------------------------------------------------- P3: completion date (end part)
def completion_end(mem, rule):                                                      # P3
    """After the last page: completion date must be on / after the last activity and the commencement date.
    Activity dates far away from the commencement date (misread year) are not used."""
    if not mem.completion:
        if not mem.completion_field and not mem.partial and mem.saw_page1:
            mem.mark(rule["id"])
            return [finding(rule, None, "No date of completion in the BMR", "Completion date missing",
                            "Batch completion date field not found on any page")]
        return []
    mem.mark(rule["id"])
    done, page = mem.completion["date"], mem.completion["page"]
    box = {"bbox": mem.completion["bbox"]}
    max_days = int((rule.get("params") or {}).get("max_batch_days", 180))
    start = mem.commencement[0] if mem.commencement else None
    acts = [a for a in mem.activity_dates if not start or abs((a[0] - start).days) <= max_days]
    if start and done < start:
        return [finding(rule, page, f"Date of completion: {done:%d/%m/%y}", "Completion date not correct",
                        f"Completion is before the commencement date {start:%d/%m/%y}", box,
                        location="Date of Completion", verify=True) | {"p3_after": f"{start:%d/%m/%Y}"}]
    # user rule: every review / release date on the LAST BMR page must be on or after the completion date
    def same_bmr(r):
        info = r[4] if len(r) > 4 else {}
        if r[1] <= page or info.get("bmr") is not True:      # after page 1, and a BMR page by its header
            return False
        y0, no0 = mem.completion.get("y") or 0, mem.completion.get("bmr_no") or ""
        if y0 and info.get("y") != y0:                       # Page 64 of 64 for a 'Page 1 of 64' BMR
            return False
        return not (no0 and info.get("bmr_no") and info["bmr_no"] != no0)
    mine = [r for r in mem.last_review if same_bmr(r)]
    early = [r for r in mine if r[0] < done and abs((r[0] - done).days) <= max_days]
    if early:
        d, pg, label = min(early, key=lambda r: r[0])[:3]
        return [finding(rule, page, f"Date of completion: {done:%d/%m/%y}", "Completion date not correct",
                        f"'{label}' on the last BMR page (page {pg}) is dated {d:%d/%m/%y}, before the completion "
                        f"date {done:%d/%m/%y}", box, location="Date of Completion", verify=True)
                | {"p3_before": f"{d:%d/%m/%Y}"}]
    return []


# ---------------------------------------------------------------- P4: manufacturing date vs mixing date
def mfg_mixing_collect(rec, mem, rule):                                             # P4 (page part: memory)
    """Page by page: the batch mfg date (first page with the field) and the first step that mixes materials
    (Qwen marks mixes_materials; the start date of that step counts). Granulation-stage mixing is preferred."""
    f = form(rec)
    kd = f.get("key_dates") or {}
    raw = str(kd.get("mfg_date") or "").strip()
    # Mfg. date is taken ONLY from the BMR first page (Product Information Sheet, "Page 1 of Y"), never from
    # intimation slips / labels / annexures. A product info page labelled page 1 beats one without a label.
    if raw and f.get("page_type") == "product_info":
        p1, h = rec.get("p1") or {}, rec["ocr"].get("header") or {}
        labels = [l for l in (p1.get("label_footer"), p1.get("label_header_qwen"), p1.get("label_header_ocr")) if l]
        labels += [[h["page_x"], h["page_y"]]] if h.get("page_x") and h.get("page_y") else []
        rank = 0 if any(l[0] == 1 for l in labels) else (1 if not labels else 2)   # 2 = labelled, but not page 1
        full, month = parse_date(raw), parse_month(raw)
        if month and rank < 2 and (not mem.mfg or rank < mem.mfg["rank"]):
            mem.mfg = {"value": month, "full": full, "page": rec["page_no"], "bbox": kd.get("mfg_bbox"), "raw": raw,
                       "rank": rank}
    if f.get("page_type") in PROCESS_PAGES:
        stage = stage_of(rec, mem)
        signs = [parse_date(b.get("date")) for b in items(rec, "sign_boxes")
                 if re.search(r"(?i)done|perform|record", str(b.get("label"))) and parse_date(b.get("date"))]
        for s in items(rec, "steps"):
            d = parse_date(s.get("date")) or (min(signs) if s.get("mixes_materials") and signs else None)
            name = str(s.get("name") or "")
            if re.search(r"(?i)sift|dispens|weigh|clean|clearance|sampl|dry(ing)?\b|mill|compress|fill|pack", name) and                     not re.search(r"(?i)blend|mix|granul|lubric|binder|knead", name):
                continue                                    # sifting / co-sifting etc. never count as mixing
            if not (d and s.get("mixes_materials")):
                continue
            step = {"date": d, "page": rec["page_no"], "step": s.get("name") or "mixing step", "bbox": s.get("bbox"),
                    "start": s.get("start") or ""}
            if not mem.mixing:
                mem.mixing = step
            if not mem.mixing_gran and stage == "Granulation":
                mem.mixing_gran = step
    return []


def mfg_vs_mixing(mem, rule):                                                       # P4
    """After the last page: mfg date (month/year, or full date if written) = start date of the first mixing step."""
    mix = mem.mixing_gran or mem.mixing
    if not mem.mfg or not mix:
        return []
    mem.mark(rule["id"])
    mfg, d = mem.mfg, mix["date"]
    same = mfg["full"] == d if mfg["full"] else mfg["value"] == (d.year, d.month)
    if same:
        return []
    should = f"{d:%d/%m/%Y}" if mfg["full"] else f"{d:%m/%Y}"
    return [finding(rule, mfg["page"], f"Mfg date: {mfg['raw']}", "Mfg date not as per mixing date",
                    f"First mixing step '{mix['step']}' (page {mix['page']}) is on {d:%d/%m/%Y}; "
                    f"mfg date should be {should}", {"bbox": mfg["bbox"]}, location="Mfg. Date", verify=True)
            | {"p4": {"mix_page": mix["page"], "mix_bbox": mix["bbox"], "mix_step": mix["step"], "full": bool(mfg["full"])}}]


# ---------------------------------------------------------------- P11: printout vs BMR (end part)
def _bmr_value(readings, *patterns):
    """First BMR reading whose name matches all patterns -> (page, reading)."""
    for page, r in readings:
        if all(re.search(p, str(r.get("name")), re.I) for p in patterns):
            return page, r
    return None


def _clock(dt):
    return dt.hour * 60 + dt.minute


def printout_end(mem, rule):                                                        # P11
    out = []
    batches = [p for p in mem.printouts if p["kind"] == "batch" and (p["rows"] or p["start"])]
    for p in batches:
        page = p["pages"][0]
        eq = p["equipment"] or "equipment"
        mem.mark(rule["id"])
        if is_challenge(p, mem):
            continue                                    # equipment challenge test / other batch: not this batch's run
        running = [r for r in p["rows"] if "RUN" in r["status"].upper()]
        start = next((r["time"] for r in p["rows"] if "START" in r["status"].upper()), p["start"])
        stop = next((r["time"] for r in p["rows"] if "STOP" in r["status"].upper() and
                     (not start or r["time"] >= start)), p["end"])

        # 1. data recorded every <print interval> minute(s) while running; a gap where OCR saw an unreadable line =
        #    check by hand. Event lines (start / over / shaking ...) between interval lines are not gaps, and the
        #    time between a STOP and the next START is a pause, not a gap.
        step = (p["interval"][0] if p["interval"] else 0) * 60     # unknown (header page not read): not checked
        timed = [r for r in p["rows"] if step and start and stop and start <= r["time"] <= stop]
        gaps, ocr_gaps = [], []
        for a, b in zip(timed, timed[1:]):
            gap = (b["time"] - a["time"]).total_seconds()
            if gap <= step + 10 or re.search(r"(?i)stop|over|end", a["status"]):
                continue
            ta, tb = _clock(a["time"]) * 60 + a["time"].second, _clock(b["time"]) * 60 + b["time"].second
            (ocr_gaps if gap > step and any(ta < u < tb for u in p.get("unparsed", [])) else gaps).append((a, b, gap))
        if gaps:
            a, b, gap = gaps[0]
            more = f" and {len(gaps) - 1} more gap(s)" if len(gaps) > 1 else ""
            out.append(finding(rule, p["pages"], f"{eq}: no reading between {a['time']:%H:%M:%S} and {b['time']:%H:%M:%S}{more}",
                               "Printout data interval not met",
                               f"Readings {gap / 60:.1f} min apart; print interval is {step / 60:g} min"))
        for a, b, gap in ocr_gaps:
            mem.dropped.append({**finding(rule, p["pages"], f"{eq}: gap {a['time']:%H:%M:%S} - {b['time']:%H:%M:%S}",
                                          "Check by hand", "A printout line there could not be read by OCR"),
                                "verified": "printout line not readable by OCR - check by hand"})
        # 2. speed while running = set speed; one OCR-confusable digit (16 / 18) = check by hand
        if p["set_speed"]:
            setv = p["set_speed"][0]
            bad, slips = [], []
            for r in running:
                if r["speed"] is None or r["speed"] == setv:
                    continue
                a_, b_ = f"{r['speed']:g}", f"{setv:g}"
                slip = len(a_) == len(b_) and sum(x != y for x, y in zip(a_, b_)) == 1 and any(
                    y in CONFUSABLE.get(x, "") or x in CONFUSABLE.get(y, "") for x, y in zip(a_, b_) if x != y)
                (slips if slip else bad).append(r)
            if bad:
                more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
                r = bad[0]
                out.append(finding(rule, p["pages"], f"{eq}: speed {r['speed']:g} RPM at {r['time']:%H:%M:%S}{more}",
                                   "Speed out of set value", f"Set speed {setv:g} RPM"))
            for r in slips:
                mem.dropped.append({**finding(rule, p["pages"], f"{eq}: speed read as {r['speed']:g} at {r['time']:%H:%M:%S}",
                                              "Check by hand", f"Set speed {setv:g} RPM; one digit differs (OCR?)"),
                                    "verified": "probably an OCR misread of the printed speed - check by hand"})
        # 3. run time = set time - blender only (its step time is fixed). FBD process time is a maximum (dry till
        #    LOD, with pauses) and RMG times are in seconds per phase, so they are not compared here.
        if p.get("machine") == "blender" and p["set_time"] and p["set_time"][0] > 0 and start and stop:
            run_min = (stop - start).total_seconds() / 60
            if abs(run_min - p["set_time"][0]) > 1:
                out.append(finding(rule, p["pages"], f"{eq}: ran {run_min:.0f} min", "Run time not as set",
                                   f"Start {start:%H:%M:%S}, stop {stop:%H:%M:%S}; set time {p['set_time'][0]:g} min"))
        # 4. no CRITICAL alarm while the equipment was running (requirement meeting: "there should not be any
        #    critical alarm"). Warnings the operator acknowledges (air pressure low, lid / door open while paused)
        #    are listed as 'check by hand', not errors.
        windows = _run_windows(p)
        seen_alarm = set()
        for al in (a for x in mem.printouts if x["kind"] == "alarm" and same_id(x["equipment"], p["equipment"])
                   for a in x["alarms"]):
            if re.search(r"(?i)outgoing|ack", str(al.get("state") or "")):
                continue                                        # same alarm going away / acknowledged: count once
            if norm(al["text"]) in seen_alarm or not al.get("time"):
                continue
            if not any(a <= al["time"] <= b for a, b in windows):
                continue                                        # machine stopped / paused at that time
            seen_alarm.add(norm(al["text"]))
            f = finding(rule, p["pages"], f"{eq}: alarm '{al['text']}' at {al['time']:%H:%M:%S}",
                        "Critical alarm during operation",
                        f"Alarm while running (start {p['start']:%H:%M:%S}, end {p['end']:%H:%M:%S})"
                        if p["start"] and p["end"] else "Alarm while running")
            if CRITICAL_ALARM.search(al["text"]):
                out.append(f)
            else:
                mem.dropped.append({**f, "error": "Check by hand",
                                    "verified": "warning alarm (not critical) while running - check by hand"})
        # 5. BMR step that names this equipment (its recorded start / end / speed / time) = this printout.
        out += _bmr_vs_printout(p, mem, rule, start, stop)
    return out


CRITICAL_ALARM = re.compile(r"(?i)emergency|e[\s.-]*stop|fail|fault|trip|overload|fire|motor|vfd|power|"
                            r"temp\w*\s*high|high\s*temp|over\s*temp")


def _run_windows(p):
    """(start, end) periods the machine was running: START row -> next STOP / OVER row. No rows: the header
    start -> end."""
    out, begin = [], None
    for r in sorted(p["rows"], key=lambda r: r["time"]):
        s = r["status"].upper()
        if "START" in s and begin is None:
            begin = r["time"]
        elif re.search(r"STOP|OVER", s) and begin is not None:
            out.append((begin, r["time"]))
            begin = None
    if begin is not None and p.get("end"):
        out.append((begin, p["end"]))
    if not out and p.get("start") and p.get("end"):
        out.append((p["start"], p["end"]))
    return out


def is_challenge(p, mem):
    """Equipment challenge test / other batch: product 'challenge test', a batch no. with a test suffix
    ('ZE40012ST' for batch ZE40012) or another batch. 'ZE30006 kneading' / 'ZE30006 (AIR DRYING)' = this batch."""
    if re.search(r"(?i)challenge|test\s*run|trial", str(p.get("product") or "")):
        return True
    ref, bno = norm(mem.batch_ref or ""), norm(p.get("batch_no") or "")
    if not (ref and bno) or bno == ref:
        return False
    if bno.startswith(ref):
        return bool(re.fullmatch(r"S?T(EST)?", bno[len(ref):]))
    return True


def _bmr_vs_printout(p, mem, rule, start, stop):
    """BMR step page(s) with the same equipment ID: recorded start / end time, speed (RPM) and blending / run time
    must match the printout. Printout rows with speed 0 (start / stop / over) are not used for the speed."""
    out, page, eq = [], p["pages"][0], p["equipment"] or "equipment"
    steps = [s for s in mem.equip_steps if same_id(s.get("equipment_id"), p["equipment"])]
    if steps:                                                    # stored BMR equipment step(s): the firm source
        return _step_vs_printout(p, steps, rule, start, stop)
    linked = {pg for pg, (text, _) in mem.page_texts.items()
              if p["equipment"] and pg not in p["pages"] and _contains_id(text, p["equipment"])}
    readings = [(pg, r) for pg, r in mem.bmr_readings if pg in linked]
    if not readings:
        return out
    # start / end time: the BMR step whose time is closest to the printout (a page can hold several steps)
    for word, when, label in ((r"\bstart", start, "Start time"), (r"\bend\b|\bstop", stop, "End time")):
        times = [(pg, r) for pg, r in readings
                 if re.search(word, str(r.get("name")), re.I) and minutes(r.get("value")) is not None
                 and not re.search(r"(?i)load|transfer|sampl|clean|hold|line\s*clear", str(r.get("name")))]
        if not times or not when:
            continue
        hit = min(times, key=lambda x: abs(minutes(x[1]["value"]) - _clock(when)))
        diff = abs(minutes(hit[1]["value"]) - _clock(when))
        # far away (> 30 min) = another step of the same machine on that BMR page (air drying vs heating), and a
        # BMR end before the printout start / start after its end is not this run (e.g. unloading end time)
        other_step = diff > 30 or (
            label == "End time" and start and minutes(hit[1]["value"]) < _clock(start)) or (
            label == "Start time" and stop and minutes(hit[1]["value"]) > _clock(stop))
        if diff > 1 and not other_step:
            out.append(finding(rule, [hit[0], page], f"BMR {label} {hit[1]['value']}, printout {when:%H:%M}",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page}: {when:%H:%M:%S}",
                               hit[1]))
    # speed: every running reading (speed > 0) must equal the RPM recorded in the BMR
    hit = _bmr_value(readings, r"speed|rpm")
    v = number(hit[1].get("value")) if hit else None
    if hit and v and v[0] > 0:
        bmr = v[0]
        live = [r for r in p["rows"] if r.get("speed") and "RUN" in str(r.get("status") or "").upper()] or \
            [r for r in p["rows"] if r.get("speed")]                    # running rows; start / stop rows: ignored
        if not live and p["set_speed"] and p["set_speed"][0] > 0:
            live = [{"speed": p["set_speed"][0], "time": None}]
        bad = [r for r in live if abs(r["speed"] - bmr) > 0.5 and not _digit_slip(r["speed"], bmr)]
        slips = [r for r in live if abs(r["speed"] - bmr) > 0.5 and _digit_slip(r["speed"], bmr)]
        if bad:
            r = bad[0]
            at = f" at {r['time']:%H:%M:%S}" if r.get("time") else ""
            more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
            out.append(finding(rule, [hit[0], page], f"BMR speed {hit[1]['value']}, printout {r['speed']:g} RPM{at}{more}",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page} runs at "
                               f"{r['speed']:g} RPM (zero-speed rows ignored)", hit[1]))
        elif slips:
            mem.dropped.append({**finding(rule, [hit[0], page], f"BMR speed {hit[1]['value']}, printout read as "
                                          f"{slips[0]['speed']:g} RPM", "Check by hand",
                                          "One digit differs (OCR?)", hit[1]),
                                "verified": "probably an OCR misread of the printed speed - check by hand"})
    # blending / run time: BMR value vs printout run time (start -> stop), else the set time; 0 ignored
    hit = _bmr_value(readings, r"blend|mix|run", r"time")
    v = number(hit[1].get("value")) if hit else None
    if hit and v and v[0] > 0 and minutes(hit[1].get("value")) is None and p.get("machine") not in ("fbd", "rmg"):
        ran = ((stop - start).total_seconds() / 60 if start and stop else None) or (
            p["set_time"][0] if p["set_time"] and p["set_time"][0] > 0 else None)
        if ran and abs(v[0] - ran) > 1:
            out.append(finding(rule, [hit[0], page], f"BMR {hit[1].get('name')} {hit[1]['value']}, printout {ran:.0f} min",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page}: ran {ran:.0f} min",
                               hit[1]))
    return out


def _step_vs_printout(p, steps, rule, start, stop):
    """The stored BMR step of this machine whose start time is nearest the printout's start: start / end time
    (within 1 min), speed of the RUNNING rows (start / stop / over rows at 0 RPM are ignored - the constant running
    speed counts) and run time must match."""
    out, page, eq = [], p["pages"][0], p["equipment"] or "equipment"
    ref = start or stop
    timed = [s for s in steps if minutes(s.get("start")) is not None]
    s = min(timed, key=lambda x: abs(minutes(x["start"]) - _clock(ref))) if timed and ref else steps[0]
    box = {"bbox": s.get("box")}
    where = f"BMR page {s['page']} step {s.get('step_no') or ''}".strip()
    for key, when, label in (("start", start, "Start time"), ("end", stop, "End time")):
        m = minutes(s.get(key))
        if m is not None and when and abs(m - _clock(when)) > 1:
            out.append(finding(rule, [s["page"], page], f"BMR {label} {s[key]}, printout {when:%H:%M}",
                               "BMR entry differs from printout",
                               f"{where}: {s[key]}; {eq} printout page {page}: {when:%H:%M:%S}", box))
    v = number(s.get("speed"))
    live = [r for r in p["rows"] if r.get("speed") and "RUN" in str(r.get("status") or "").upper()] or \
        [r for r in p["rows"] if r.get("speed")]                 # running rows; 0-RPM start / stop rows ignored
    if v and v[0] > 0 and live:
        bad = [r for r in live if abs(r["speed"] - v[0]) > 0.5 and not _digit_slip(r["speed"], v[0])]
        if bad:
            r = bad[0]
            more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
            out.append(finding(rule, [s["page"], page], f"BMR speed {s['speed']}, printout {r['speed']:g} RPM "
                               f"at {r['time']:%H:%M:%S}{more}", "BMR entry differs from printout",
                               f"{where}: {s['speed']}; {eq} printout runs at {r['speed']:g} RPM "
                               "(zero-speed start / stop rows ignored)", box))
    v = number(s.get("run_time"))
    ran = (stop - start).total_seconds() / 60 if start and stop else (
        p["set_time"][0] if p["set_time"] and p["set_time"][0] > 0 else None)
    if v and v[0] > 0 and ran and abs(v[0] - ran) > 1 and p.get("machine") not in ("fbd", "rmg"):
        out.append(finding(rule, [s["page"], page], f"BMR run time {s['run_time']}, printout {ran:.0f} min",
                           "BMR entry differs from printout",
                           f"{where}: {s['run_time']}; {eq} printout ran {ran:.0f} min", box))
    return out


def _digit_slip(a, b):
    """Same length, one OCR-confusable digit different (16 / 18)."""
    x, y = f"{a:g}", f"{b:g}"
    return len(x) == len(y) and sum(i != j for i, j in zip(x, y)) == 1 and any(
        j in CONFUSABLE.get(i, "") or i in CONFUSABLE.get(j, "") for i, j in zip(x, y) if i != j)


def _contains_id(text, equipment):
    """Page text contains the equipment ID (tolerant to OCR slips)."""
    eq = norm(equipment)
    t = norm(text)
    if not eq or not t:
        return False
    if eq in t:
        return True
    if eq[-7:] not in t:                     # year + machine number ('2004007') must be there exactly
        return False
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, t, eq).find_longest_match(0, len(t), 0, len(eq))
    return m.size >= len(eq) - 3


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


# ---------------------------------------------------------------- P15: all pages present (page numbers)
def page_labels_collect(rec, mem, rule):                                             # P15 (page part: memory)
    """'Page X of Y' of this PDF page, two kinds:
    - document label in the header (BMR 'Page 5 of 16', annexure 'Page 2 of 3'): series = (document no., Y);
      readings: page form (Claude), header OCR, header Qwen look -> agreeing readings win
    - print-job label in the footer ('PRINTED BY ... Page 22 of 77'): series = ('print', Y)."""
    h16 = rec.get("p15")
    if isinstance(h16, dict):                          # focused header / footer reading: BMR pages only
        if h16.get("is_bmr_page") is False:
            return []                                   # annexure / form / printout: not counted
        hx, fx = _xy(h16.get("header_page")), _xy(h16.get("footer_page"))
        if DOC_TYPE == "bpr":
            # BPR footer = print-job count ('Page 2 of 22' on 'Page 1 of 9'): never a BPR page no., never compared.
            # Header strip not readable (title block printed sideways): the full-page reading's label
            fx = fx if hx and fx and fx[1] == hx[1] else None
            hx = hx or _xy(form(rec).get("page_label"))
        xy = hx or fx
        if xy:
            mem.bmr_pages.append((xy[0], xy[1], rec["page_no"], str(h16.get("bmr_no") or "").strip(), fx,
                                  hx, str(h16.get("confidence") or "").lower() == "low"))
        else:
            mem.unlabeled.append(rec["page_no"])
        return []
    p1, f = rec.get("p1") or {}, form(rec)
    lab = f.get("page_label") or {}
    # fallback (no focused read): BMR pages only = BMR title block in the header; annexures / printouts not counted
    head_txt = f"{f.get('title') or ''} {((rec.get('ocr') or {}).get('text') or '')[:600]}"
    if not re.search((rule.get("params") or {}).get("bmr_header", r"BATCH\s+MANUFACTURING\s+RECORD"), head_txt, re.I):
        if rec.get("p15_failed"):                       # header not read: may be a BMR page -> a gap is not sure
            mem.unlabeled.append(rec["page_no"])
        return []
    reads = []
    try:
        if 0 < int(lab.get("x") or 0) <= int(lab.get("y") or 0):
            reads.append([int(lab["x"]), int(lab["y"])])
    except (TypeError, ValueError):
        pass
    reads += [r for r in (p1.get("label_header_qwen"), p1.get("label_header_ocr")) if r]
    h = rec["ocr"].get("header") or {}
    if h.get("page_x") and h.get("page_y") and 0 < h["page_x"] <= h["page_y"]:
        reads.append([h["page_x"], h["page_y"]])
    ft = p1.get("label_footer")
    reads = [r for r in reads if not (ft and r == ft and not lab.get("y"))]     # footer print line read as header
    doc = str(lab.get("doc") or h.get("bmr_no") or "").strip()
    if reads:                                           # header label = BMR page no.; footer kept only to compare
        best = max(reads, key=lambda r: (reads.count(r), r == reads[0]))       # most readings agree; else Claude's
        foot = tuple(ft) if ft and ft[1] == best[1] else None  # a print-job count ('of 77') is not a BMR page no.
        mem.bmr_pages.append((best[0], best[1], rec["page_no"], doc, foot, tuple(best), False))
    else:
        mem.unlabeled.append(rec["page_no"])
    return []


def _xy(d):
    """{'x': 4, 'y': 64} -> (4, 64), else None."""
    try:
        x, y = int((d or {}).get("x") or 0), int((d or {}).get("y") or 0)
    except (TypeError, ValueError, AttributeError):
        return None
    return (x, y) if 0 < x <= y else None


def bmr_pages_end(mem, rule):
    """BMR pages only (header title block): per BMR no. + total Y, pages 1..Y each exactly once.
    Header and footer numbers disagree -> check by hand (one of them is misread)."""
    out, series, kind = [], {}, DOC_TYPE.upper()
    named = {}                                          # BPR: total Y -> its BPR no. (when only one series has Y)
    for x, y, p, bmr, *_ in mem.bmr_pages:
        if norm(bmr):
            named.setdefault(y, set()).add(norm(bmr))
    for x, y, p, bmr, foot, head, low in mem.bmr_pages:
        key = norm(bmr)
        if not key and DOC_TYPE == "bpr" and len(named.get(y, ())) == 1:
            key = next(iter(named[y]))                  # BPR no. not readable (sideways title block): same series
        series.setdefault((key or "bmr", y), []).append((x, p, bmr, foot, head, low))
    for (key, y), entries in sorted(series.items(), key=lambda kv: kv[0][1]):
        if y < 2 or len(entries) < 2:
            continue                                    # a stray label, not a BMR series
        mem.mark(rule["id"])
        name = next((e[2] for e in entries if e[2]), kind)
        for x, p, _, foot, head, _ in entries:
            if foot and head and foot != head:
                mem.dropped.append({**finding(rule, p, f"Page label: header {head[0]} of {head[1]}, footer {foot[0]} "
                                              f"of {foot[1]}", "Check by hand",
                                              "Header and footer page numbers differ - one is probably misread"),
                                    "verified": "page number unclear - check by hand"})
        seen = {}
        for x, p, *_ in entries:
            seen.setdefault(x, []).append(p)
        missing, unsure = [], []
        for x in range(1, y + 1):
            if x in seen:
                continue
            before = max((p for k, ps in seen.items() if k < x for p in ps), default=0)
            after = min((p for k, ps in seen.items() if k > x for p in ps), default=10 ** 6)
            (unsure if any(before < u < after for u in mem.unlabeled) else missing).append(x)
        if missing:
            out.append(finding(rule, None, f"{kind} page(s) {_ranges(missing)} of {y} not found ({name})", "Missing page",
                               f"Found {len(seen)} of {y} {kind} pages ({name}); {len(missing)} page(s) missing"))
        for x in unsure:
            mem.dropped.append({**finding(rule, None, f"{kind} page {x} of {y}: label not found", "Check by hand",
                                          "A PDF page in that place has no readable page label"),
                                "verified": "page label not readable - check by hand"})
        for x, ps in sorted(seen.items()):
            if len(ps) > 1:
                out.append(finding(rule, ps, f"{kind} page {x} of {y} appears {len(ps)} times", "Duplicate page",
                                   f"Same {kind} page label 'Page {x} of {y}' ({name}) on PDF pages "
                                   f"{', '.join(map(str, ps))}"))
    return out


def all_pages(mem, rule):                                                           # P15
    """After the last page (whole PDF only): every series 'Page X of Y' must have pages 1..Y, each once.
    A missing page whose place in the PDF holds a page with an unreadable label -> check by hand, not an error."""
    if mem.partial:
        return []
    if mem.bmr_pages:                                   # focused header / footer reading ran: BMR pages only
        return bmr_pages_end(mem, rule)
    min_total = int((rule.get("params") or {}).get("min_series_total", 3))
    series, names = {}, {}
    for x, y, p, doc in mem.page_labels:                # one series per (document, total) - forms don't mix
        key = ("print" if doc == "print" else norm(doc) or "doc", y)
        series.setdefault(key, []).append((x, p))
        names[key] = doc
    doc_totals = {(y, frozenset(p for _, p in e)) for (d, y), e in series.items() if d != "print"}
    series = {k: e for k, e in series.items()          # print footer numbering the same pages as a document: once
              if not (k[0] == "print" and any(y == k[1] and len(ps & {p for _, p in e}) >= len(e) // 2
                                              for y, ps in doc_totals))}
    out = []
    for (doc, y), entries in sorted(series.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if y < min_total or len({x for x, _ in entries}) < max(3, y // 3):
            continue                                    # a few stray labels (e.g. a form 'Page 1 of 2'): not a series
        mem.mark(rule["id"])
        seen = {}
        for x, p in entries:
            seen.setdefault(x, []).append(p)
        missing, unsure = [], []
        for x in range(1, y + 1):
            if x in seen:
                continue
            before = max((p for k, ps in seen.items() if k < x for p in ps), default=0)
            after = min((p for k, ps in seen.items() if k > x for p in ps), default=10 ** 6)
            (unsure if any(before < u < after for u in mem.unlabeled) else missing).append(x)
        if missing:
            name = "print-out numbering" if doc == "print" else (names.get((doc, y)) or "document")
            out.append(finding(rule, None, f"Page(s) {_ranges(missing)} of {y} not found ({name})", "Missing page",
                               f"Found {len(seen)} of {y} pages with the label 'Page X of {y}' ({name}); "
                               f"{len(missing)} page(s) missing"))
        for x in unsure:
            mem.dropped.append({**finding(rule, None, f"Page {x} of {y}: label not found", "Check by hand",
                                          "A PDF page in that place has no readable page label"),
                                "verified": "page label not readable - check by hand"})
        for x, ps in sorted(seen.items()):
            if len(ps) > 1:
                out.append(finding(rule, ps, f"Page {x} of {y} appears {len(ps)} times", "Duplicate page",
                                   f"Same page label on PDF pages {', '.join(map(str, ps))}"))
    return out


def _ranges(nums):
    """[3, 4, 5, 9] -> '3-5, 9'."""
    out, start = [], None
    for i, n in enumerate(nums):
        if start is None:
            start = n
        if i == len(nums) - 1 or nums[i + 1] != n + 1:
            out.append(f"{start}-{n}" if n != start else f"{n}")
            start = None
    return ", ".join(out)


# ---------------------------------------------------------------- P16: line clearance review
LC_STATUS_LABEL  = re.compile(r"(?i)status\s*by\s*(warehouse|dispensing|quality)")
LC_SUMMARY_LABEL = re.compile(r"(?i)(checked|verified)\s*by.*(warehouse|quality|dispensing)")


def _lc_outcome(text):
    """Parse the LC outcome from the summary page text.
    Returns 'satisfactory', 'not_satisfactory', or 'blank'."""
    s = str(text or "").lower()
    # Page reader annotates the circled option: '[Satisfactory circled]' or '[Not Satisfactory circled]'
    m = re.search(r"\[([^\]]*satisfact[^\]]*)\]", s)
    if m:
        return "not_satisfactory" if "not" in m.group(1) else "satisfactory"
    # Fallback: value cells of the 'found to be' markdown table row
    # Skip the form-description cell which always prints "(Satisfactory / Not Satisfactory)"
    for line in s.splitlines():
        if "found to be" not in line or "|" not in line:
            continue
        cells = [c.strip() for c in line.split("|")]
        # Keep only cells that are NOT the form-description cell
        value_cells = [c for c in cells if c and not re.search(r"\(|found\s+to\s+be", c)]
        for cell in value_cells:
            if re.search(r"satisfact", cell):
                return "not_satisfactory" if re.search(r"not\s*satisfact", cell) else "satisfactory"
            if re.search(r"struck|strike", cell):
                return "struck"
    return "blank"


LC_ANNEXURE = re.compile(r"(?i)annexure\s*no\.?\s*\|\s*([0-9a-z][0-9a-z/-]*)")
# a status cell holding 'Ok' / 'NA' (handwritten 'Ok' is often read 'OlC' / 'olc' / '6lC')
LC_STATUS_VALUE = re.compile(r"(?i)^(ok|okay|0k|o[il1][ckl]|6[il1]c|na|n/a|np|yes)$")


def _lc_status_count(rec, text):
    """Ok / NA status cells of the checklist rows on this page (a struck-off checklist has none - only stray marks
    and the signature at the end of the strike line), plus status sign-boxes signed and not struck."""
    tables = items(rec, "tables")
    if form(rec).get("page_struck") or any(t.get("struck_off") or any(
            re.search(r"(?i)status", str(c)) for c in t.get("struck_columns") or []) for t in tables):
        return 0                    # status columns struck off: the 'NA' / sign on the strike line is not a status
    struck_rows = {norm(r) for t in tables for r in t.get("struck_rows") or [] if norm(r)}
    n = 0
    for line in str(text or "").splitlines():
        m = re.match(r"\s*\|\s*(\d+(?:\.\d+)*)\s*\|", line)
        if not m or norm(m.group(1)) in struck_rows:
            continue
        for cell in [c.strip() for c in line.split("|")][3:]:
            if LC_STATUS_VALUE.match(re.sub(r"[^a-z0-9/]", "", cell.lower())):
                n += 1
    n += sum(1 for b in items(rec, "sign_boxes") if LC_STATUS_LABEL.search(str(b.get("label") or ""))
             and b.get("signed") and not b.get("struck_off") and not in_struck_table(rec, b))
    return n


def line_clearance_page(rec, mem, rule):                                            # P16
    """P16: Line clearance checklists (annexure pages only — not BMR main pages):
    1. Summary page — only when the checklist of this annexure was performed (Ok / NA in its status column since
       the last summary): the outcome must be 'Satisfactory' (not 'Not Satisfactory', blank or struck off).
       A checklist struck off as not used (no Ok / NA) -> the outcome is not checked.
    2. Checklist pages — when one status column carries a person's signature, the other column
       must also be filled (signed or struck off / NA). Pure Ok/O/C values are covered by P8.
    P2 already checks the summary 'Checked By' / 'Verified By' sign boxes."""
    if form(rec).get("page_type") != "line_clearance":
        return []
    if is_bmr_page(rec):
        return []
    out = []
    page_text = form(rec).get("page_text") or ""
    m = LC_ANNEXURE.search(page_text)
    annex = m.group(1).upper() if m else ""
    mem.lc_status[annex] = mem.lc_status.get(annex, 0) + _lc_status_count(rec, page_text)
    # Is this the summary / conclusion page?
    is_summary = any(LC_SUMMARY_LABEL.search(str(b.get("label") or ""))
                     for b in items(rec, "sign_boxes"))
    if is_summary:
        mem.mark(rule["id"])
        used = mem.lc_status.pop(annex, 0) >= 3        # the next use of this annexure starts a new count
        if not used:
            return out                                  # checklist struck off / not used: no outcome to check
        outcome = _lc_outcome(page_text)
        # Prefer the "found to be" blank field bbox extended to full section row width
        _ftb = next((bl for bl in items(rec, "blanks")
                     if re.search(r"found\s+to\s+be", str(bl.get("field") or ""), re.I)), None)
        if _ftb:
            _fb = fix_bbox(_ftb.get("bbox"))
            _sb = fix_bbox(_ftb.get("section_bbox"))
            bbox = ([_sb[0], _fb[1], _sb[2], _fb[3]] if (_fb and _sb)
                    else _fb or sign_bbox(None))
        else:
            bbox = sign_bbox(next((b for b in items(rec, "sign_boxes")
                                   if LC_SUMMARY_LABEL.search(str(b.get("label") or ""))), None))
        if outcome == "not_satisfactory":
            out.append(finding(rule, rec, "Line clearance outcome: Not Satisfactory",
                               "Line clearance failed",
                               "Line clearance found to be 'Not Satisfactory'; "
                               "a deviation must be logged before this batch proceeds",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        elif outcome == "struck":
            out.append(finding(rule, rec, "Line clearance outcome struck off",
                               "Line clearance outcome struck off",
                               "The checklist was performed (Ok / NA recorded) but the 'found to be "
                               "(Satisfactory / Not Satisfactory)' field is struck off",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        elif outcome == "blank":
            out.append(finding(rule, rec, "Line clearance outcome not recorded",
                               "Line clearance outcome missing",
                               "The checklist was performed (Ok / NA recorded) but the 'found to be "
                               "(Satisfactory / Not Satisfactory)' field is not filled",
                               {"bbox": bbox, "label": "found to be (Satisfactory / Not Satisfactory)"}, verify=True))
        return out
    # Checklist page: group sign-boxes by row, flag when one column is signed but another is not
    by_row = {}
    for b in items(rec, "sign_boxes"):
        if not LC_STATUS_LABEL.search(str(b.get("label") or "")):
            continue
        row_key = str(b.get("row") or "").strip()
        if row_key:
            by_row.setdefault(row_key, []).append(b)
    for row_key, boxes in by_row.items():
        if not any(b.get("signed") for b in boxes):
            continue   # No actual signature in this row's boxes: rely on P8 for blank cells
        for b in boxes:
            if not b.get("signed") and not b.get("struck_off"):
                col_label = str(b.get("label") or "status column")
                mem.mark(rule["id"])
                out.append(finding(rule, rec,
                                   f"Row '{row_key}': '{col_label}' not checked",
                                   "Line clearance column not checked",
                                   f"One status column is signed but '{col_label}' "
                                   f"for checkpoint '{row_key}' is neither signed nor struck off (NA)",
                                   {"bbox": sign_bbox(b), "label": col_label, "row": row_key}, verify=True))
    return out


# ---------------------------------------------------------------- P17: BMR ↔ Annexure ↔ Audit Trail linkage
# ---------------------------------------------------------------- P17: BMR / Annexure / Audit Trail linkage
# All logic lives in p17_linkage.py — imported and wired here.
import p17_linkage as _p17

_p17.register(form, finding, stage_of)

record_linkage_page = _p17.record_linkage_page   # page pass (collection)
record_linkage_end  = _p17.record_linkage_end    # end check (findings)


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
