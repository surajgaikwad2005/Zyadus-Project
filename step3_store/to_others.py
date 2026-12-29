"""Step 3: header, batch number, dates, steps, hold time, review, polybags, events and printouts (P1, P3, P4, P9 - P12, P14 - P17)."""
import re

from rules.common import clock_minutes, stage_name
from step2_read.clean import DATE, norm
from rules.p17_linkage import numbers
from step1_page.batch_no import fields
from step2_read.outcome import LABEL, meaning
from step3_store import merge

EQUIP_ID = re.compile(r"\b[A-Z]{2}\s*/\s*[A-Z]{2,4}\s*/\s*[A-Z0-9]{2,6}\s*/\s*\d{3,4}\s*/\s*\d{2,4}\b")        # as in rules/p11_equip_step.py
PAGE = re.compile(r"(?i)page\s*(\d{1,3})\s*(?:of|0f)\s*(\d{1,3})")
RECORD_NO = re.compile(r"(?i)B[MP]R\s*No\.?\s*[:;.]?\s*(B[MP]R[A-Z0-9/\-]{5,})")
MIX = re.compile(r"(?i)blend|mix|granulat|lubric|binder|knead")
none = lambda v: "" if str(v or "").strip() in ("-", "?", "none") else str(v or "").strip()
yes = lambda v: str(v or "").strip().lower().startswith("y")


def product(r):
    """The product printed in the title block: 'PRODUCT: ...', all its lines."""
    top = [(t, b) for t, b, c in r["words"] if c >= 40 and b[1] < 230]
    start = next((b for t, b in top if re.match(r"(?i)product\b", t)), None)
    cell = next((c for c in r["cells"] if start and c[0] <= (start[0] + start[2]) / 2 <= c[2] and c[1] <= (start[1] + start[3]) / 2 <= c[3]), None)
    if not cell:
        return ""
    text = " ".join(t for t, b in top if cell[0] <= (b[0] + b[2]) / 2 <= cell[2] and cell[1] <= (b[1] + b[3]) / 2 <= cell[3])
    return re.sub(r"(?i)^.*?\bproduct(\s*name)?\s*[:.\-]\s*", "", text)[:160] if re.search(r"(?i)\bproduct(\s*name)?\s*[:.\-]", text) else ""


def codes(r):
    """Words of the upper page that look like a batch number, also those OCR was not sure of: used only when they equal the batch of this PDF."""
    return [w for t, b, c in r["words"] if b[1] < 330 and re.fullmatch(r"[A-Z]{1,3}[0-9OISB]{4,8}", w := t.strip(".,:;|()").upper())]


def header(pg):
    r = pg["r"]
    foot = [m for t, b in pg["lines"] if b[1] > 900 for m in PAGE.finditer(t)]
    no = r.get("record_no") or next((m.group(1).upper() for t, b in pg["lines"] if b[1] < 230 and (m := RECORD_NO.search(t))), "")
    xy = lambda v: {"x": int(v[0]), "y": int(v[1])} if v and 0 < int(v[0]) <= int(v[1]) else {"x": 0, "y": 0}
    page, mine, q = xy(r["page_x_of_y"]), r["type"] in ("bmr", "bpr"), r.get("header_read") or {}
    if q and (mine or q["record"] != "NO" and q["number"] and q["page"]):     # OCR was in doubt here: Qwen read the title block (step4_confirm/read_header.py)
        mine, no = True, q["number"] or no
        page = {"x": q["page"], "y": q["total"]} if q["page"] else page
    if q and q["record"] == "NO" and not no:                # Qwen saw no title block, OCR no number: a form that only has these words in its title
        mine = False
    return {"is_bmr_page": mine, "bmr_no": no, "header_page": page, "footer_page": xy(foot[-1].groups() if foot else None),
            "confidence": "high" if page["x"] else "low", "batch_no": r["batch_no"], "product": product(r)}


def page_type(pg):
    r, text = pg["r"], " ".join(t for t, _ in pg["lines"])
    if r["type"] in ("bmr", "bpr"):
        first = (r["page_x_of_y"] or [0])[0] == 1 or re.search(r"(?i)product\s*information\s*sheet", text)
        return "product_info" if first else "dispensing" if any(stage_name(s) == "Dispensing" for s in pg["stage_lines"]) else "bmr_step"
    if r["type"] == "printout":
        return "equipment_printout" if re.search(r"(?i)batch\s*report|alarm\s*report|audit\s*report|audit\s*viewer|print\s*interval|elapsed\s*time", text) else "printout"
    title = r["title"]
    return "line_clearance" if re.search(r"(?i)line\s*clearance", title) else "polybag_record" if re.search(r"(?i)poly\s*bag", title) else r["type"]


def page_text(pg):
    """The page as text: print and entries, one line per table row, cells separated by | ."""
    out = [(b[1], t) for t, b in pg["lines"] if not any(c["box"][0] <= (b[0] + b[2]) / 2 <= c["box"][2] and c["box"][1] <= (b[1] + b[3]) / 2 <= c["box"][3] for c in pg["cells"])]
    done = set()
    for c in sorted(pg["cells"], key=lambda c: (c["box"][1], c["box"][0])):
        if id(c) in done:
            continue
        r = sorted([c] + [k for k in merge.row(pg["cells"], c) if id(k) not in done], key=lambda k: k["box"][0])
        done |= {id(k) for k in r}
        say = lambda k: " ".join(x for x in (k["print"] if k["n"] is None or k["value"] in ("-", "") else "", "[struck]" if k["struck"] else k["value"].lstrip("-")) if x)
        out.append((c["box"][1], "| " + " | ".join(say(k) for k in r) + " |"))
    return annexure_line("\n".join(t for _, t in sorted(out, key=lambda x: x[0])))


def annexure_line(text):
    """'Annexure No. 0302-...' without the cell line that OCR did not see: written like the other pages."""
    return re.sub(r"(?i)\b(annexure\s*no\.?)\s+(?=\d{3,}-)", r"\1 | ", text)


def batches(pg, r, *more):
    """P17: batch numbers of an annexure page -> {"here": {number: [who read it]}, "previous": [...], "campaign": [...], "printed": the number
    printed alone at the top, "line": the number in the field 'Batch No.', "again": two readings of it from an enlarged cut-out,
    "only_previous": the form asks only for the batch of the previous product}.
    more = batch lines of Qwen. "here" has no number that stands beside 'Previous ...'."""
    own, other = fields(r["words"])
    only = bool(other) and not own
    out = {"here": {}, "previous": [], "campaign": [], "printed": r.get("top_no", ""), "line": "" if only else next((none(v) for v in more if none(v)), ""), "again": r.get("batch_read") or [],
           "only_previous": only, "field": bool(own)}
    if only:                                                # the number of the row 'Previous Product' is another batch
        out["previous"] = [v for t in (*more, r["batch_no"]) for v in numbers(none(t))]
        more, r = (), {**r, "batch_no": ""}

    def add(label, text, who):
        for v in numbers(text):
            if re.search(r"(?i)campaign|previous|prev\b|last\s+batch", label):
                out["campaign" if re.search("(?i)campaign", label) else "previous"].append(v)
            elif re.search(r"(?i)batch", label):
                out["here"].setdefault(v, []).append(who)
    for c in pg["cells"]:
        if c["n"] is not None:
            for v in {t for t in [*c["readings"], c["value"]] if t}:
                add(c["left"] if re.search(r"(?i)batch|campaign", c["left"]) else c["above"], v, "cell")
    for v in pg["read"].get("V", []):
        add(v["label"], v["value"], "line")
    for v in more:
        add("batch", v, "batch line")
    add("batch", r["batch_no"], "ocr")
    for t, b, c in r["words"]:                              # printed in the title block without a label, on the later pages of a form
        v = t.strip(".,:;|()")
        if c >= 80 and b[1] < 330 and re.fullmatch(r"[A-Z]{1,3}\d{4,8}", v) and not any(re.match(r"(?i)^\W*previous", w[0]) and abs(w[1][1] - b[1]) < 12 for w in r["words"]):
            out["here"].setdefault(v, []).extend(["print", "clear print"])
    out["here"] = {v: sorted(set(who)) for v, who in out["here"].items() if v not in out["previous"]}
    return out


def clearance(pg):
    """P16: the row 'Line clearance is found to be (Satisfactory / Not Satisfactory)' -> ({"value", "box"} or None = no such row, unsure boxes).
    value = "satisfactory" | "not_satisfactory" | "struck" | "blank". Qwen's readings of the box count, also when OCR took the word for print."""
    middle = lambda b: (b[1] + b[3]) / 2
    rows = [b for t, b in pg["lines"] if LABEL.search(t)] + [c["box"] for c in pg["cells"] if LABEL.search(f"{c['print']} {c['left']}")]
    if not rows:
        return None, []
    mine = [c for c in pg["cells"] if any(c["box"][1] - 3 <= middle(b) <= c["box"][3] + 3 for b in rows)]
    found = []
    for c in mine:
        said = [m for m in map(meaning, [*c["readings"], c["value"], c.get("first")]) if m] if c["n"] is not None else []
        if said:
            n = sum(m == "not_satisfactory" for m in map(meaning, c["readings"] or [c["value"]]))
            yes_n = sum(m == "satisfactory" for m in map(meaning, c["readings"] or [c["value"]]))
            found.append(("not_satisfactory" if n >= yes_n and n else "satisfactory", c["box"], n == yes_n))
    if found:
        value, box, unsure = next((f for f in found if f[0] == "not_satisfactory"), found[-1])
        return {"value": value, "box": box}, [box] if unsure else []
    answer = [c for c in mine if not LABEL.search(c["print"]) and any(c["box"][0] > b[0] for b in rows)]
    if not answer:
        return {"value": "blank", "box": rows[0]}, [rows[0]]                # the box itself was not found
    c = answer[-1]
    if any(a["struck"] for a in answer):
        return {"value": "not_used" if pg["r"].get("struck") == "full" else "struck", "box": c["box"]}, []       # the whole form is struck off: P16 has nothing to check
    written = [a for a in answer if a["ink"] or a["n"] is not None and norm(a["value"])]
    return {"value": "blank", "box": c["box"]}, [c["box"]] if written else []       # something is written there, but not readable


def key_dates(pg):
    out = {"mfg_date": "", "exp_date": "", "commencement_date": "", "completion_date": "", "completion_sign_dates": [], "completion_field": False, "completion_bbox": [], "mfg_bbox": []}
    names, unsure = {"commencement": "commencement_date", "completion": "completion_date", "mfg": "mfg_date", "exp": "exp_date"}, []
    for d in pg["read"].get("D", []):
        key = names.get(d["which"].strip().lower())
        if not key:
            continue
        words = {"commencement": "commenc", "completion": "complet", "mfg": "m[ef]g", "exp": "exp"}[d["which"].strip().lower()]
        cells = [c for c in pg["cells"] if c["n"] is not None and norm(d["date"]) and any(norm(d["date"]) == norm(v) for v in [c["value"], *c["readings"]])]
        cell = next((c for c in cells if re.search(words, c["left"] + c["above"], re.I)), cells[0] if cells else None)
        out[key] = none(cell["value"] if cell and re.search(r"\d", cell["value"]) else d["date"])
        if key == "completion_date":
            out["completion_field"], out["completion_bbox"] = True, cell["box"] if cell else []
        if key == "mfg_date":
            out["mfg_bbox"] = cell["box"] if cell else []
        if cell and not cell["sure"]:
            unsure.append(cell["box"])
    return out, unsure


LOT = re.compile(r"(?i)\blot\s*[-–:.#]?\s*([A-H]|\d{1,2})\b(?!\s*(?:&|of\b))")


def _lot(pg, c):
    """-> (lot of a cell, clear). The heading of its column, its row, or the title above its table. "" and clear = the table knows no lots: a step
    of the whole batch. Not clear = the table speaks of lots, but which one cannot be read."""
    cells = [k for k in pg["cells"] if k["table"] == c["table"]]
    say = lambda k: k["print"] if k["n"] is None or not LOT.search(k["value"]) and k["print"] else k["value"]
    one = lambda text: (m[0].upper() if len(m := list(dict.fromkeys(LOT.findall(text)))) == 1 else "")
    x = (c["box"][0] + c["box"][2]) / 2
    line = sorted(merge.row(pg["cells"], c), key=lambda k: k["box"][0])
    for k in line:
        if k["box"][2] <= c["box"][0] + 6 and len(say(k)) < 60 and one(say(k)):
            return one(say(k)), True
    above = sorted((k for k in cells if k["box"][0] <= x <= k["box"][2] and k["box"][3] <= c["box"][1] + 6), key=lambda k: -k["box"][3])
    lot = next((one(say(k)) for k in above if one(say(k)) and len(say(k)) < 60), "")
    if lot:
        return lot, True
    # a column with just A, B, C at the left: a letter that cannot be read follows from its place
    if line and line[0]["box"][2] <= c["box"][0] + 6:
        f = line[0]
        column = sorted((k for k in cells if abs(k["box"][0] - f["box"][0]) <= 8 and abs(k["box"][2] - f["box"][2]) <= 8 and k["box"][3] - k["box"][1] >= 8), key=lambda k: k["box"][1])
        letter = lambda k: (m.group(1).upper() if (m := re.fullmatch(r"\W*([A-Fa-f])\W*", k["value"] if k["value"] not in ("", "-") else k["print"])) else "")
        at = next((i for i, k in enumerate(column) if letter(k)), None)
        if at is not None and at - (ord(letter(column[at])) - 65) >= 0:
            first = at - (ord(letter(column[at])) - 65)
            known = [(i - first, ord(letter(k)) - 65) for i, k in enumerate(column) if letter(k)]
            place = next(i for i, k in enumerate(column) if k is f) - first
            if all(a == b for a, b in known) and 0 <= place < 6:
                return chr(65 + place), True
    y = c["box"][1]
    section = max((b[1] for _, b in pg["sections"] if b[1] <= y), default=0)
    title = [(b[1], t_) for t_, b in pg["lines"] if section - 4 <= b[1] < y and LOT.search(t_)]
    if title:
        lot = one(max(title)[1])
        return lot, bool(lot)
    return "", not any(re.search(r"(?i)\blot\b", say(k)) for k in cells)


def _dates(c, cells):
    """The dates written for this entry: in its own row, else the first one below it in its column (Done By). Only dates that were read for sure."""
    has = lambda k: k["n"] is not None and k["sure"] and k["table"] == c["table"] and DATE.search(k["value"] or "")
    found = [DATE.search(k["value"]).group(0) for k in merge.row(cells, c) if has(k)]
    if not found:
        x = (c["box"][0] + c["box"][2]) / 2
        below = sorted((k for k in cells if has(k) and k["box"][0] <= x <= k["box"][2] and k["box"][1] >= c["box"][3] - 4), key=lambda k: k["box"][1])
        found = [DATE.search(k["value"]).group(0) for k in below[:1]]
    return list(dict.fromkeys(d.replace(" ", "") for d in found))


def _place(pg, box):
    """What the sequence check needs to know about the cell of a start time."""
    c = next((c for c in pg["cells"] if c["box"] == box), None)
    if not c:
        return {}
    lot, clear = _lot(pg, c)
    return {"lot_read": lot, "lot_clear": clear, "dates": _dates(c, pg["cells"]), "table": c["table"], "column": c["above"], "label": c["left"], "time_sure": bool(c["sure"])}


def _corrected(pg, time):
    """The time of a P line as it was corrected in its cell: read "4:37" at first, "14:37" in the second look. Not sure or two such cells = as it is."""
    t = clock_minutes(time)
    cells = [c for c in pg["cells"] if c["n"] is not None] if t is not None else []
    if any(clock_minutes(c["value"]) == t for c in cells):
        return time
    now = {clock_minutes(c["value"]): c["value"] for c in cells if c["sure"] and clock_minutes(c["first"]) == t and clock_minutes(c["value"]) is not None}
    return next(iter(now.values())) if len(now) == 1 else time


def steps(pg):
    """-> (steps, timed events, equipment steps). Qwen's P lines, and every Start / End pair of the cells that it left out."""
    found = []
    batch = norm(pg["r"]["batch_no"])
    for s in pg["read"].get("P", []):
        start, end = _corrected(pg, none(s["start"])), _corrected(pg, none(s["end"]))
        if not (start or end) and not yes(s["mixing"]):
            continue                                                   # a table with a date is no process step
        c = merge.find(pg, start) or merge.find(pg, end)
        found.append({"name": s["step"], "lot": "" if norm(s["lot"]) == batch else none(s["lot"]), "date": none(s["date"]), "start": start, "end": end, "mixes_materials": yes(s["mixing"]),
                      "bbox": c["box"] if c else [], "sure": bool(c and c["sure"])})
    timed = [c for c in pg["cells"] if c["n"] is not None and clock_minutes(c["value"]) is not None]
    label = lambda c: f"{c['lefts']} {c['above']}"
    for a in (c for c in timed if re.search(r"(?i)\bst[a-z]{0,4}t\s*[tf]ime", label(c))):
        ends = [c for c in timed if c["table"] == a["table"] and c is not a and re.search(r"(?i)\b(end|finish|stop)\s*time", label(c)) and
                (c["box"][1] >= a["box"][1] - 5 and abs(c["box"][0] - a["box"][0]) < 40 or abs(c["box"][1] - a["box"][1]) < 8)]
        known = [s for s in found if clock_minutes(s["start"]) == clock_minutes(a["value"])]
        for s in known:                                        # the same time in two columns of one row (Lot-A and Lot-B): entered twice, the lot is not certain
            s["twice"] = s.get("twice") or bool(s["bbox"]) and s["bbox"] != a["box"] and abs(s["bbox"][1] - a["box"][1]) <= 6 and s["bbox"][0] != a["box"][0]
        if not ends or known:
            continue
        e = min(ends, key=lambda c: abs(c["box"][1] - a["box"][1]) + abs(c["box"][0] - a["box"][0]))
        near = [m.group(0) for c in sorted(pg["cells"], key=lambda c: abs(c["box"][1] - e["box"][1])) if c["n"] is not None and (m := DATE.search(c["value"] or ""))]
        above = re.match(r"\W*(\d+\.\d+)\.\d+", a["section"])              # 5.8.1 belongs to "5.8 BLENDING"
        parent = next((t for t, _ in pg["sections"] if above and re.match(rf"\W*{re.escape(above.group(1))}\s", t)), "")
        name = " ".join(x for x in (parent, a["section"]) if x)
        found.append({"name": name or "step", "lot": "", "date": near[0] if near else "", "start": a["value"], "end": e["value"], "mixes_materials": bool(MIX.search(name)) and
                      not re.search(r"(?i)unload|intimation", a["section"] + label(a)), "bbox": a["box"], "sure": a["sure"] and e["sure"]})
    found.sort(key=lambda s: s["bbox"][1] if s["bbox"] else 0)
    unsure = [s["bbox"] for s in found if s["bbox"] and not s["sure"]]
    events = [{"order": i, "step": s["name"], "lot": s["lot"], "date": s["date"], "start": s["start"], "end": s["end"], "box": s["bbox"], **_place(pg, s["bbox"]), **({"lot_clear": False, "lot_read": ""} if s.get("twice") else {})} for i, s in enumerate(found) if s["start"] or s["end"]]
    ids = list(dict.fromkeys(m.group(0) for t, _ in pg["lines"] for m in EQUIP_ID.finditer(t)))
    machine = []
    if len(ids) == 1 and pg["r"]["type"] in ("bmr", "bpr"):              # with more machines on the page nobody knows which one a time belongs to
        def written(s, rx):
            """The speed / time of this step: below its start time in the same column, before the next start time."""
            a = next((c for c in pg["cells"] if c["box"] == s["bbox"]), None)
            if not a:
                return ""
            x = (a["box"][0] + a["box"][2]) / 2
            below = sorted((c for c in pg["cells"] if c["table"] == a["table"] and c["box"][0] <= x <= c["box"][2] and c["box"][1] > a["box"][1] + 4), key=lambda c: c["box"][1])
            stop = next((c["box"][1] for c in below if any(o["bbox"] == c["box"] for o in found)), 1001)
            # neat handwriting that OCR read as print ("16 RPM"): Qwen gives "-" for it
            say = lambda c: c["print"] if c["value"] == "-" and re.fullmatch(r"\W*\d{1,4}\s*[A-Za-z]{3,7}\W*", c["print"]) else c["value"] if c["sure"] else ""
            return next((say(c) for c in below if c["box"][1] < stop and c["n"] is not None and re.search(rx, say(c) or "")), "")

        def mixes(s):
            """The step mixes, or the printed instruction beside its start time says so ("Blend material of step 5.12.3 for 05 Minutes")."""
            a = next((c for c in pg["cells"] if c["box"] == s["bbox"]), None)
            return s["mixes_materials"] or bool(a) and bool(re.search(r"(?i)\bblend\b|\bmix\b", a["lefts"])) and not re.search(r"(?i)unload", s["name"] + a["lefts"])
        machine = [{"equipment_id": ids[0], "step_no": s["name"], "start": s["start"], "end": s["end"], "speed": written(s, r"(?i)\d\s*rpm"),
                    "run_time": written(s, r"(?i)^\W*\d+\s*min"), "page": pg["no"], "box": s["bbox"]} for s in found if s["start"] and mixes(s)]
    return found, events, machine, unsure


def hold_times(pg):
    out, unsure = [], []
    for h in pg["read"].get("H", []):
        c = merge.find(pg, h["hold_time"])
        out.append({"label": h["row"], "from_date": none(h["previous_completed"]), "to_date": none(h["next_started"]), "recorded": c["value"] if c else none(h["hold_time"]), "limit": none(h["standard"]), "bbox": c["box"] if c else []})
        if not c or not c["sure"]:
            unsure.append(out[-1]["bbox"])
    return out, unsure


def review(pg):
    out = {"heading": "", "stage": "", "production_review_signed": False, "production_review_date": "", "qa_review_signed": False, "qa_review_date": "", "released_signed": False, "release_date": "", "released_to": "",
           "decision": "", "review_sheet_attached": "", "review_sheet_ref": "", "struck_off": False, "bbox": []}
    unsure = []
    for x in pg["read"].get("R", [])[:1]:
        out["struck_off"] = x["stage"].strip().lower() == "x"
        head = next((t for t, b in pg["lines"] if re.search(r"(?i)review\s*of\s*b[mp]r|record\s*(is\s*)?review", t)), "")
        out.update(heading=head, stage=x["stage"], production_review_signed=yes(x["production"]), production_review_date=none(x["production_date"]), qa_review_signed=yes(x["qa"]), qa_review_date=none(x["qa_date"]),
                   released_signed=yes(x["released"]), release_date=none(x["released_date"]), released_to=none(x["released_to"]), review_sheet_attached=none(x["review_sheet"]), review_sheet_ref=none(x["number"]))
        top = next((b[1] for t, b in pg["lines"] if t == head), 0)
        cells = [c for c in pg["cells"] if c["box"][1] >= top - 5 and c["n"] is not None and merge.is_sign(c)]
        if cells:
            b = [c["box"] for c in cells]
            out["bbox"] = [min(q[0] for q in b), min(q[1] for q in b), max(q[2] for q in b), max(q[3] for q in b)]
            if not all(c["sure"] for c in cells):
                unsure.append(out["bbox"])
    return out, unsure


def polybag_rows(pg):
    return [{**{k: none(y[k]) for k in ("stage", "requested", "issued", "used", "left_over", "destroyed", "remark")}, "remark_signed": yes(y["remark_signed"]), "struck_off": False} for y in pg["read"].get("Y", [])]


def printout(pg):
    m, r = (pg["read"].get("M") or [{}])[0], pg["r"]
    return {"report": r["title"] if r["type"] == "printout" else "", "equipment_id": none(m.get("equipment")), "batch_no": none(m.get("batch_no")), "product": none(m.get("product")), "start": none(m.get("start")), "end": none(m.get("end")),
            "set_time_min": none(m.get("set_minutes")), "set_speed_rpm": none(m.get("set_rpm")), "print_interval_min": "", "rows": [], "alarms": [{"time": a["time"], "text": a["text"], "state": a["state"]} for a in pg["read"].get("A", [])]}


def events(pg):
    e = pg["read"].get("E", [])
    return {"events_mentioned": bool(e), "events": [{"text": x["text"], "where": "", "bbox": []} for x in e], "numbers": [x["number"] for x in e if none(x["number"])]}
