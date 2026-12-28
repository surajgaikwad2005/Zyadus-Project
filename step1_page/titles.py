"""The complete printed title line of a page, and the signature log heading (OCR text only, no LLM)."""
import re

GAP = 45                                                    # a wider gap in a line = the next cell or the next label


def rows(words):
    """OCR words (text, box) -> pieces of lines [(text, [x0, y0, x1, y1])], cut at wide gaps."""
    out = []
    for t, b in sorted(words, key=lambda q: (q[1][1] + q[1][3]) / 2):
        mid = (b[1] + b[3]) / 2
        row = next((r for r in out[-6:] if abs(r[0] - mid) <= 5), None)
        if row is None:
            out.append(row := [mid, []])
        row[1].append((t, b))
        row[0] = mid
    pieces = []
    for _, ws in out:
        cur = []
        for t, b in sorted(ws, key=lambda q: q[1][0]):
            if cur and (b[0] - cur[-1][1][2] > GAP or t in ("|", "[", "]")):
                pieces.append(cur)
                cur = []
            if re.search(r"\w", t):
                cur.append((t, b))
        if cur:
            pieces.append(cur)
    return [(" ".join(t for t, _ in p), [min(b[0] for _, b in p), min(b[1] for _, b in p), max(b[2] for _, b in p), max(b[3] for _, b in p)])
            for p in pieces if p]


TITLE = re.compile(r"(?i)\b(report|record|certificate|note|check\s*list|checklist|form|sheet|control|verification|label|calculation|slip)\b")


def full_title(words, kind):
    """The value of 'Annexure Title' when printed, else the whole line that holds the words that decided the page type, else the
    first line of the page top that names a document. kind = page_type.page_type."""
    if kind["type"] in ("bmr", "bpr"):
        return "BATCH MANUFACTURING RECORD" if kind["type"] == "bmr" else "BATCH PACKING RECORD"
    lines, why = rows([(t, b) for t, b in words if b[1] < 300]), kind["why"]
    for text, b in lines:
        m = re.search(r"(?i)annexure\s*title\W*(.*)", text)
        if m:
            right = [m.group(1)] + [t for t, q in sorted(lines, key=lambda z: z[1][0]) if q[0] >= b[2] and abs(q[1] + q[3] - b[1] - b[3]) <= 12]
            right = " ".join(x for x in right if x).strip(" _|")
            if len(right) >= 5:
                return right
    key = re.sub(r"\W", "", why).lower()
    found = next((t for t, _ in lines if key and key in re.sub(r"\W", "", t).lower()), "")
    if found and not re.match(r"(?i)printed|annexure\s*no|\d+\.", found) and kind["sure"]:
        return found.strip(" _|")
    if kind["type"] == "unknown":
        why = "(no title found)"
    named = next((t for t, _ in lines if TITLE.search(t) and len(t) >= 10 and not t.endswith(":") and not re.match(r"(?i)annexure\s*(no|title)", t)), "")
    return (named or found or why).strip(" _|")


def signature_log(words, page_type):
    """A signature log table (its heading in capitals, or its specimen column), only on pages of the record itself."""
    if page_type not in ("bmr", "bpr"):
        return False
    text = " ".join(t for t, _ in words)
    return bool(re.search(r"SIGNATURE\s*LOG\b", text) or re.search(r"(?i)\bspecimen\b", text) and re.search(r"(?i)\bemp(loyee|\.)", text))
