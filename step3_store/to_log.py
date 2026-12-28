"""Step 3: the signature log for P5. The people come from the direct reading of the whole table (step4_confirm/read_log.py). The numbered
cells of the table give its place on the page, a second reading of the employee numbers, and the people when the direct reading failed."""
import re
from collections import Counter

from step2_read.clean import norm
from step3_store.merge import DATE_ONLY

DEPT = re.compile(r"(?i)^\W*(qa|q\.a\.?|ipqa|dpqa|qc|quality.*|production|prod\.?|ware\s*house|wh|stores?|engineering|central\s*pharmacy)\W*$")
KINDS = ("emp_id", "department", "date", "signature")


def _kind(v):
    v = v.strip()
    return "emp_id" if re.fullmatch(r"\d{4,7}", v) else "department" if DEPT.match(v) else "signature" if re.match(r"s\b", v) else "date" if DATE_ONLY.fullmatch(v) else ""


def _checked(people, rows, sure):
    """The direct reading with the place of each row, and one wrong digit of an employee no. corrected by the close-up of that cell."""
    ids, out = {e["emp_id"] for e in rows if e["emp_id"] in sure}, []
    taken = {p["emp_id"] for p in people}
    for i, p in enumerate(people):
        e = {**p}
        if e["emp_id"] not in ids:
            near = [x for x in ids - taken if len(x) == len(e["emp_id"]) and sum(a != b for a, b in zip(x, e["emp_id"])) == 1]
            e["emp_id"] = near[0] if len(near) == 1 else e["emp_id"]
        same = next((x for x in rows if x["emp_id"] == e["emp_id"]), rows[i] if len(rows) == len(people) else None)
        e["bbox"] = same["bbox"] if same else []
        e["department_read"] = bool(DEPT.match(e["department"]) or re.search("[A-Za-z]{5}", e["department"]))        # "" or "?" or an unknown word: nobody can say which department
        out.append(e)
    return out


def signature_log(pg, people=()):
    """people = the direct reading.
    -> (log, ids of its cells, boxes of rows with a value that is not sure)."""
    if not people and not pg["r"]["signature_log"] and not pg["read"].get("T"):
        return {"title": "", "area": "", "columns": [], "has_activity_column": False, "table_bbox": [], "rows": []}, set(), []
    cells = pg["cells"]
    count = Counter(c["table"] for c in cells if c["n"] is not None and _kind(c["value"]) == "emp_id")
    written = [c for c in cells if c["n"] is not None and count and c["table"] == count.most_common(1)[0][0]]
    tops, rows = sorted({round(c["box"][1]) for c in written if _kind(c["value"]) == "emp_id"}), []
    for y in tops:
        r = sorted((c for c in written if abs(c["box"][1] - y) <= 7), key=lambda c: c["box"][0])
        if len(r) >= 4:
            rows.append(r)
    cols = {}
    for r in rows:                                                       # the kind of each column, by the votes of its rows
        for c in r:
            cols.setdefault(next((x for x in cols if abs(x - c["box"][0]) <= 12), c["box"][0]), Counter())[_kind(c["first"]) or _kind(c["value"])] += 1
    col = lambda c: next(x for x in cols if abs(x - c["box"][0]) <= 12)
    kind = {x: n.most_common(1)[0][0] for x, n in cols.items()}
    dept = next((x for x, k in sorted(kind.items()) if k == "department"), 0)
    date = next((x for x, k in sorted(kind.items(), reverse=True) if k == "date"), 0)
    out, unsure, sure = [], [], set()
    for r in rows:
        e = {"emp_id": "", "name": "", "department": "", "date": "", "activity": "", "bbox": [r[0]["box"][0], min(c["box"][1] for c in r), r[-1]["box"][2], max(c["box"][3] for c in r)]}
        for c in r:
            x, v = col(c), "" if c["value"] in ("-", "X") else c["value"]
            k = kind[x] if kind[x] else "name" if dept and x < dept else "activity" if date and x > date else "signature" if dept and date else "name"
            if k == "signature":
                continue
            e[k] = v
            if k in ("department", "activity") and not _kind(v) and c["first"]:
                e[k] = c["first"]                                        # words: the first reading sees the whole table and is the better one
            if c["sure"] and k == "emp_id":
                sure.add(v)
            if not c["sure"] and k in ("date", "emp_id"):
                unsure.append(e["bbox"])
        e["department_read"] = bool(DEPT.match(e["department"]) or re.search("[A-Za-z]{5}", e["department"]))
        out.append(e)
    if people:
        out, unsure = _checked(people, out, sure), []
    box = [min(c["box"][0] for r in rows for c in r), min(c["box"][1] for r in rows for c in r), max(c["box"][2] for r in rows for c in r), max(c["box"][3] for r in rows for c in r)] if rows else []
    # every cell inside the log's columns and rows, also its empty rows: no places to sign
    mine = {id(c) for c in cells if box and c["box"][1] >= box[1] - 6 and c["table"] == rows[0][0]["table"] and any(abs(c["box"][0] - x) <= 12 for x in cols)}
    t = (pg["read"].get("T") or [{}])[0]
    title = t.get("title", "")
    stage = [s for s in pg["stage_lines"] if norm(s) not in norm(title) and norm(title) not in norm(s)]
    return {"title": " / ".join(stage[-1:] + [title]), "area": "", "columns": [], "has_activity_column": t.get("activity_column", "").lower().startswith("y"), "table_bbox": box, "rows": out}, mine, unsure
