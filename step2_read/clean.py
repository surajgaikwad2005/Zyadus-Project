"""Step 2, part 4: Python tidies Qwen's lines - no LLM. Every line taken out is kept in read["removed"] with the reason."""
import re

from step2_read import plan

DATE = re.compile(r"\b\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{2,4}\b")
SIGN = re.compile(r"(?i)\bsign|\bsien|/\s*dat|(done|checked|verified|reviewed|released|approved|recorded|prepared|compiled|issued)\s*(and\s*\w+\s*)?by\b")
norm = lambda t: re.sub(r"[^a-z0-9]", "", str(t).lower())


def _crosses(line, box):
    """Does a strike line pass through a cell?"""
    x0, y0, x1, y1 = line
    a, b = 0.0, 1.0
    for p, d, lo, hi in ((x0, x1 - x0, box[0], box[2]), (y0, y1 - y0, box[1], box[3])):
        if d == 0:
            if not lo <= p <= hi:
                return False
            continue
        t = sorted(((lo - p) / d, (hi - p) / d))
        a, b = max(a, t[0]), min(b, t[1])
    return a < b


def struck(r, box):
    return any(_crosses(q, box) for q in plan.long_strikes(r))


def in_struck_area(r, box):
    """A long slanted line strikes off the whole block of rows and columns between its two ends, not only the cells it touches."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return struck(r, box) or any(min(q[0], q[2]) - 15 <= x <= max(q[0], q[2]) + 15 and q[1] - 15 <= y <= q[3] + 15 for q in plan.long_strikes(r))


def signs(read, r):
    """Sign cells of the page, decided from pen marks and printed headings -> [{"label", "state", "date", "box"}].
    state: signed | struck | na | empty (no pen in it: a blank candidate, not yet a finding)."""
    value = {tuple(n["box"]): n["value"] for n in read.get("N", [])}
    cells = [c for c in r["cells"] if c[3] > plan.HEADER]
    out = []
    for c, (above, left) in zip(cells, plan.cell_names(r, cells)):
        label = next((x for x in (above, left) if SIGN.search(x)), "")
        v = value.get(tuple(c))
        own = " ".join(t for t, b, s in r["words"] if s >= 40 and c[0] <= (b[0] + b[2]) / 2 <= c[2] and c[1] <= (b[1] + b[3]) / 2 <= c[3])
        if v is None and re.search("[A-Za-z]{3}", own):      # printed text: a heading, no place to sign
            continue
        signed = v is not None and (re.match(r"s\b", v.strip()) or label and re.search("[A-Za-z]", v) and norm(v) not in ("na", "nil", "x"))
        if not label and not signed:
            continue
        date = DATE.search(v or "")
        state = "signed" if signed or date else "na" if v and norm(v) in ("na", "nil") else "struck" if v == "X" or v is None and in_struck_area(r, c) else \
                "empty" if v is None else "unsure"
        out.append({"label": label, "state": state, "date": date.group(0) if date else "", "box": c})
    return out


def clean(read, r):
    """Changes read in place: false and repeated lines out, "signs" added."""
    removed = read.setdefault("removed", [])
    cells = {norm(n["value"]) for n in read.get("N", []) if len(norm(n["value"])) >= 2}
    names = " ".join(norm(a + b) for a, b in plan.cell_names(r))
    printed = norm(" ".join(t for t, b, c in r["words"] if b[1] < plan.HEADER + 40 or b[1] > 930))

    def keep(code, why):
        good = []
        for row in read.get(code, []):
            reason = why(row)
            if reason:
                removed.append({"line": code, "why": reason, **row})
            else:
                good.append(row)
        if code in read:
            read[code] = good

    empty = lambda row: all(norm(v) in ("", "none") for k, v in row.items() if k != "box" and not isinstance(v, int))
    for code in [k for k in read if len(k) == 1 and k != "N"]:
        keep(code, lambda row: "nothing in it" if empty(row) else "")
    keep("V", lambda row: "printed header or footer" if "printedby" in norm(row["label"]) or (len(norm(row["value"])) >= 3 and norm(row["value"]) in printed) or not norm(row["value"]) else
         "already a numbered cell" if norm(row["value"].lstrip("= ")) in cells and (len(norm(row["value"])) >= 5 or norm(row["label"])[:12] in names) else
         "already a numbered cell" if row["value"].startswith("=") and any(len(c) >= 3 and c in norm(row["value"]) for c in cells) else "")
    keep("C", lambda row: "the result is a date" if DATE.search(row["result"]) else
         "struck off" if row.get("box") and struck(r, row["box"]) and not re.search(r"\d", next((n["value"] for n in read["N"] if n["cell"] == row["cell"]), "")) else
         "no result written" if not re.search(r"\d", row["result"]) else "")
    read["signs"] = signs(read, r)
    return read
