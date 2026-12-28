"""Does the page have a calculation for P7? (OCR text only, no LLM) -> yes | no | not sure, and the printed words that decided.

A calculation leaves a printed pattern on the form: a formula, a yield / reconciliation table, Gross-Tare-Net, a start and an end
time, a total quantity, an average. Single words ("total", "calculation") in an instruction or a note decide nothing.
"no" is only said on a page that OCR could read well: P7 is skipped there."""
import re

RX = lambda p: re.compile(p, re.I)
V = r"\(?(?:[A-Z]|[0-9]{1,2})\)?"                                   # a letter or row number of a printed formula
FORMULA = [re.compile(p) for p in (
    rf"=\s*[\[{{(]*\s*{V}\s*[+*/xX×—–-]\s*{V}(?![A-Za-z0-9])",         # C = B - A, (2 + 3) x 100 / 1
    rf"\(\s*[A-Z]\s*[+—–-]\s*[A-Z]\s*(?:[+—–-]\s*[A-Z]\s*)*\)",        # (B+C)
    r"\bX\s*\+\s*Y\b|[xX×]\s*100\s*(?:/|[xX×])|\d\s*[xX×]\s*100\b(?!\s*%)",
    r"[=]\s*\d+\.\d+\s*[—–-]\s*[A-Z]\b",
    r"\+\s*1\s*\)\s*[—–-]",                                   # {(X + 1) - Y}
    r"(?m)(?<![A-Za-z])[A-Z]\s*=\s*(?:\||$)")] + [RX(r"used\s*\+|unused\s*\+|\+\s*unused|lot[\s-]*a\s*\+")]
TABLE = {"yield": RX(r"yield\s*(calculation|details)|%\s*(actual\s*)?yield|reconciliation\s*of\s*yield|actual\s*yield"),
         "reconciliation": RX(r"(?m)^[\W\d]*reconciliation\s*of\s*(silica|packaging|material|label|poly|annexure)|%\s*variance"),
         "calculation sheet": RX(r"calculation\s*(sheet|for\s*quantity|of\s*quantity)|calculate\s*(the|range)|gain\s*calculation|weight\s*gain\b.*="),
         "total quantity": RX(r"total\s*(net\s*)?(quantity|qty|weight|wt|gross|rejected\s*bottles)\b|total\s*of\b.{0,20}\bkg\b"),
         "total row": re.compile(r"(?m)^\W*(?:Sub\s*)?T(?:otal|OTAL)\b\W*\d[\d,.]*"),
         "used + left over": RX(r"left\s*over"),
         "accepted + rejected": RX(r"accept\w*\s*/\s*reject|\b(good|total)\s*tablets\b|bottles?\s*accepted|total\s*(issued|no\.?\s*of\s*pages)"),
         "average": RX(r"\bmean\b|\bx\s?m(ax|in)\b|average\s*(weight\s*)?(\(mg\)|=)|average\s*\(mg|\btotal\s*observation|\bs\s*rel\b|\bsum\s+\d")}
WEIGHT = RX(r"\bgr[oa]ss\b|\btare\b|\bnet\s*(qty|quantity)|\b[gtn]\.\s*o?wt\b")      # Gross / Tare / Net: one is enough, OCR loses the rest
TIME = RX(r"\b(st[a-z]{0,4}t|end|stop)\w*\s*[tf]ime\b|\bstart\s*(date|on)\b")          # Start time, 'Stat fime', 'Stttime'
MINUTES = RX(r"\b(for|nlt|nmt|of)\s*\d+\s*(minutes|min\b|seconds|sec\b)|calculate\s*(the\s*)?average")
RATE = RX(r"\b(spray|flow)\s*rate\b|w(eigh)?t\.?\s*(of\s*)?per\s*minute|accept\w*\s*/\s*reject\w*\s*(qua|qty)")
HEADING = re.compile(r"\bCALCULATION\b")
LENGTH = RX(r"(?<!/)\b(drying|mixing|blending|addition|kneading|granulation|milling|sifting|stirring|cooling|total)\s*time\b|\bduration\b")
WORD = re.compile(r"[A-Za-z]{4,}")


def text_lines(words):
    """OCR words in reading order -> lines (a new line starts where x jumps back)."""
    out, last = [], None
    for t, b in words:
        if last is None or b[0] < last[0] - 5 and b[1] > last[1] - 5:
            out.append([])
        out[-1].append(t)
        last = b
    return [" ".join(x) for x in out]


def sentence(line):
    """An instruction or a note, not a label / header / table row."""
    w = re.findall(r"[A-Za-z]+", line)
    return len(w) >= 9 and sum(x.islower() for x in w) >= 0.6 * len(w) and "=" not in line


def calculation(lines, readable, kind=""):
    """-> (yes / no, sure, why). readable = False: OCR could not read the page well enough to say no.
    kind = page type: the handwritten weights of a label, or an unknown page, are never a sure no."""
    lines = [x.replace("_", " ") for x in lines]
    every = "\n".join(lines)
    lines = [x for x in lines if not sentence(x)]
    text = "\n".join(lines)
    for rx in FORMULA:
        for m in rx.finditer(text):
            if not re.fullmatch(r"=?[\s\[{]*\d+\s*[/—–-]\s*\d+", m.group()):    # 8/07, 29-2: a date
                return True, True, "formula " + " ".join(m.group().split())
    for name, rx in TABLE.items():
        m = rx.search(text)
        if m:
            return True, True, f"{name}: {m.group().strip()[:30]}"
    if WEIGHT.search(text):
        return True, True, "weights: " + WEIGHT.search(text).group()
    if TIME.search(text):
        return True, True, "times: " + TIME.search(text).group()
    if LENGTH.search(text):
        return True, True, "duration: " + LENGTH.search(text).group()
    for rx in (HEADING, MINUTES, RATE):                           # these also stand in instructions
        if rx.search(every):
            return True, True, rx.search(every).group()
    if kind in ("label", "unknown"):
        return True, False, f"{kind} page"
    return (False, True, "no calculation pattern") if readable else (True, False, "page not read well by OCR")


def readable(text):
    """Enough clear normal words, and most of what OCR gave is words."""
    tok = [t for t in text.split() if re.search(r"\w", t)]
    good = sum(1 for t in tok if re.fullmatch(r"[(\[]?[A-Za-z]{4,}[.,:;)\]]?", t))
    return good >= 25 and good >= 0.25 * len(tok)
