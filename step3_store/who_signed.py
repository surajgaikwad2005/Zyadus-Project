"""Who signed a box: the badly written name is compared only with the people it can be - in the attendance sheet, of the department the
box asks for, and already in the signature log on the sign date. No clear person = no name: better no check than the wrong person."""
import re
from difflib import SequenceMatcher

# handwriting: n, m, u, i, r, v, w are the same short strokes ("nutan" is read as "mitm", "nutm")
STROKES = {"m": "iii", "w": "iii", "n": "ii", "u": "ii", "v": "ii", "h": "li", "r": "i", "j": "i", "e": "c", "o": "a", "y": "g", "q": "g", "b": "l", "k": "l", "f": "t"}
CLEAR, ONLY_ONE, LEAD = 0.75, 0.65, 0.1


def _shape(word):
    return "".join(STROKES.get(x, x) for x in re.sub("[^a-z]", "", word.lower()))


def likeness(written, name):
    """0-1: how well the written letters fit the name (one of its words, or the whole)."""
    w = _shape(written)
    if len(re.sub("[^A-Za-z]", "", written)) < 3 or not w:
        return 0                                                        # initials and marks fit too many people
    return max((SequenceMatcher(None, w, _shape(x), autojunk=False).ratio() for x in [name, *name.split()] if len(x) > 2), default=0)


def person(box, sign_date, people):
    """people = [{"name", "depts", "since"}] -> the name in the sheet, or ""."""
    from rules.p05_signature_log import box_depts
    want = box_depts(box)
    can = [p for p in people if p["since"] and sign_date and p["since"] <= sign_date and (not want or want & p["depts"])]
    fit = sorted(((likeness(box.get("name") or "", p["name"]), p["name"]) for p in can), reverse=True)
    if not fit or fit[0][0] < (ONLY_ONE if len(can) == 1 else CLEAR) or len(fit) > 1 and fit[0][0] - fit[1][0] < LEAD:
        return ""
    return fit[0][1]


def fill(records, sheet, logs):
    """Names in the sign boxes and of the signature match -> the names of the attendance sheet (by employee ID of the log)."""
    from rules.common import parse_date
    from rules.p05_signature_log import person_depts
    staff, people, by_log_name = {str(e["emp_id"]): e for e in sheet._employees}, {}, {}
    for log in logs:
        for r in log.get("rows") or []:
            e, d = staff.get(str(r.get("emp_id") or "")), parse_date(r.get("date"))
            by_log_name[r.get("name")] = e["name"] if e else ""
            if e and d:
                p = people.setdefault(e["name"], {"name": e["name"], "depts": person_depts({"department": e.get("department") or r.get("department")}), "since": d})
                p["since"] = min(p["since"], d)
    for rec in records:
        printed = set(re.findall("[a-z]{3,}", (rec["ocr"]["text"] + " " + " ".join(b["label"] for b in rec["llm"]["sign_boxes"])).lower()))
        for box in rec["llm"]["sign_boxes"]:
            if box.get("name"):
                box["written"] = box["name"]
                if set(re.findall("[a-z]{3,}", box["written"].lower())) & printed:       # a printed word of the form was copied, no signature
                    box["name"] = ""
                box["name"] = person(box, parse_date(box.get("date")), people.values())
        for m in (rec.get("p5_sign") or {}).values():
            m["name"] = by_log_name.get(m.get("name"), "")
