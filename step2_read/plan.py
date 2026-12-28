"""Step 2, part 1: what to do with each page, decided from step1.json only (no LLM).

skip  = no Qwen call (fully printed, label, certificate of analysis)
small = one very small question (page struck off as a whole, page type unknown)
full  = the one main call; "parts" = the prompt parts (prompts/read/<part>.txt) this page needs"""
import re
from collections import Counter

from step1_page.find_calc import sentence, text_lines
from step1_page.titles import TITLE

RX = lambda p: re.compile(p, re.I)
# prompt part -> printed words (outside of sentences) that call for it
HEADINGS = {
    "hold_time": RX(r"hold\s*time\s*(period|verification)|equipment\s*hold\s*time"),
    "key_dates": RX(r"date\s*of\s*(commencement|completion)|\b(mfg|exp)\.?\s*date"),
    "review": RX(r"review\s*of\s*bmr|record\s*(is\s*)?review(ed)?\b|released?\s*by.{0,25}next\s*stage"),
    "polybag": RX(r"poly\s*bag\s*tracking"),
    "events": RX(r"process\s*history|interruption|description\s*of\s*(event|deviation)|tracker"),
}
STEPS = RX(r"\b(st[a-z]{0,4}t|end)\s*[tf]ime\b|\bblend(ing)?\b|\bmixing\b|granulation|lubricat|binder")
# a printed limit with its number (P6). Not "... within limit. 14.0 Ensure ..." and not a frequency
LIMITS = RX(r"\bN[ML][TI1]\s*-?\s*\d|\b[LU]CL\s*:?\s*\d|\blimits?\s*[:(=]*\s*[<≤>≥±+-]*\s*\d|\bL\s*:\s*-?\d+(\.\d+)?\s*[-–—]|\d\s*(±|\+/-)\s*\d|"
            r"\d+(\.\d+)?\s*[°%a-z]{0,5}\s*(-|–|—|to)\s*-?\d+(\.\d+)?\s*(°|%|mg\b|kg\b|mm\b|kn\b|kp\b|rpm\b|pascal|bar\b)")
NO_LIMIT = RX(r"frequency|\bevery\b")
COA = RX(r"certificate\s*of\s*analysis")
CALC_PRINTOUT = RX(r"dispensing\s*report")                   # the one printout with handwritten weights and totals
HEADER = 175                                                 # 0-1000: the title block ends about here


def main_batch(step1):
    """The batch number printed most often in this PDF."""
    n = Counter(r["batch_no"] for r in step1.values() if r["batch_no"])
    return n.most_common(1)[0][0] if n else ""


def long_strikes(r):
    return [q for q in r["clean_strikes"] if HEADER < (q[1] + q[3]) / 2 < 930]


def written_cells(r):
    """Cells with handwriting in reading order (row by row, left to right): only these go to Qwen."""
    rows = []
    for c in sorted((r["cells"][i] for i in r["written_cells"] if r["cells"][i][3] > HEADER), key=lambda c: c[1]):
        if rows and c[1] - rows[-1][0][1] <= min(8, 0.5 * min(b[3] - b[1] for b in rows[-1])):         # 8: tilted scan
            rows[-1].append(c)
        else:
            rows.append([c])
    return [c for row in rows for c in sorted(row, key=lambda c: c[0])]


def cell_names(r, cells=None):
    """[(heading above, label left)] of each written cell (or of `cells`): printed words that OCR read for sure, "" when there are none."""
    written = {tuple(r["cells"][i]) for i in r["written_cells"]}
    text = {}
    for c in map(tuple, r["cells"]):
        if c not in written:
            t = [w for w, b, s in r["words"] if s >= 40 and c[0] <= (b[0] + b[2]) / 2 <= c[2] and c[1] <= (b[1] + b[3]) / 2 <= c[3]]
            if any(re.search("[A-Za-z]{2}", w) for w in t):
                text[c] = " ".join(t).replace("|", " ").replace('"', "")[:32].strip()
    share = lambda a0, a1, b0, b1: (min(a1, b1) - max(a0, b0)) / (a1 - a0)
    out = []
    for c in written_cells(r) if cells is None else cells:
        above = [k for k in text if k[3] <= c[1] + 6 and share(c[0], c[2], k[0], k[2]) >= 0.6]
        left = [k for k in text if k[2] <= c[0] + 6 and share(c[1], c[3], k[1], k[3]) >= 0.6]
        out.append((text[max(above, key=lambda k: k[3])] if above else "", text[max(left, key=lambda k: k[2])] if left else ""))
    return out


def limit_cells(r):
    """The printed cells with a limit in them -> [text]."""
    out = []
    for c in r["cells"]:
        if c[3] > HEADER:
            text = " ".join(w for w, b, s in r["words"] if s >= 30 and c[0] <= (b[0] + b[2]) / 2 <= c[2] and c[1] <= (b[1] + b[3]) / 2 <= c[3])
            if LIMITS.search(text) and not NO_LIMIT.search(text) and len(text) < 200:
                out.append(re.sub(r'[|"]', " ", text)[:60].strip())
    return list(dict.fromkeys(out))


def struck_areas(r):
    """Where each strike line runs, in % of the page. Not by the text beside it: handwriting read by OCR would mislead."""
    return [f"a line from {q[1] // 10}% to {-(-q[3] // 10)}% of the page height, between {min(q[0], q[2]) // 10}% and {max(q[0], q[2]) // 10}% of the width"
            for q in long_strikes(r)]


def page_plan(r, batch):
    """r = step 1 result of one page, batch = main_batch() -> {"mode", "why", "parts"}."""
    # P1: OCR did not find the batch number of this BMR page (or read another one): Qwen is asked for it, also on pages that need nothing else
    number = ["batch_only"] if r["type"] in ("bmr", "bpr") and (not r["batch_no"] or r["batch_no"] != batch) else []
    if r["printed_only"] and r["handwriting_sure"]:
        if number:
            return {"mode": "small", "why": "fully printed, only the batch number is asked", "parts": number}
        return {"mode": "skip", "why": "fully printed", "parts": []}
    if r["type"] == "label":
        return {"mode": "skip", "why": "label", "parts": []}
    if COA.search(r["title"]):
        return {"mode": "skip", "why": "certificate of analysis", "parts": []}
    if r["struck"] == "full" and r["struck_sure"]:
        return {"mode": "small", "why": "whole page struck off", "parts": ["full_strike"] + number}
    if r["type"] == "unknown" and not TITLE.search(r["title"]):
        return {"mode": "small", "why": "page type unknown", "parts": ["unknown"]}

    printout = r["type"] == "printout"
    parts = ["common"]
    if r["struck"] != "none" and long_strikes(r):
        parts.append("struck")
    if written_cells(r):
        parts.append("cells")
    parts += ["outside", "sign"]
    if r["signature_log"]:
        parts.append("signature_log")
    if r["calculation"] and (not printout or CALC_PRINTOUT.search(r["title"])) and r["type"] != "unknown":
        parts.append("calculation")
    if r["type"] in ("bmr", "bpr", "annexure") and written_cells(r) and limit_cells(r):
        parts.append("limits")
    if printout and not CALC_PRINTOUT.search(r["title"]):
        parts.append("printout")
    text = "\n".join(x for x in text_lines([(t, b) for t, b, c in r["words"] if c >= 30]) if not sentence(x))
    if not printout:
        parts += [name for name, rx in HEADINGS.items() if rx.search(text)]
        if r["type"] in ("bmr", "bpr") and STEPS.search(text):
            parts.append("steps")
        parts.append("corrections")
    if r["batch_no"] != batch or not batch:
        parts.append("batch_no")
    return {"mode": "full", "why": "", "parts": parts}


def plan(step1):
    """step1 = {page: result} -> {page: page_plan}."""
    batch = main_batch(step1)
    return {p: page_plan(r, batch) for p, r in step1.items()}
