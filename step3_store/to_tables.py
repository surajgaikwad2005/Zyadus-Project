"""Step 3: measured values with their printed limit, for P6 (and P11)."""
import re

from rules.common import limit_range, number, within_limit
from rules.engine import clock_minutes, time_unit
from step2_read import plan
from step3_store import merge

NUMBER_ONLY = re.compile(r"^\W*-?\d+(?:\.\d+)?\s*[A-Za-z°%/.]{0,12}\W*$")
LIMIT_WORD = re.compile(r"(?i)limit|nmt|nlt|not\s*(more|less)|target|max|min|±|\+/-|approx|standard|"
                        r"\d\s*(-|to)\s*-?\d")
TEMP = re.compile(r"°|\bdeg|\bc\b|celsius|temp", re.I)
OTHER = re.compile(r"(?i)cfm|rpm|pa(scal)?\b|kg|mg|%|min|sec|hour|hrs?\b|day|amp|\ba\b")


def plausible(r):
    """Python guard against a value paired with a limit that is not its own (the reader's typical mistake)."""
    lim, val, name = (str(r.get(k) or "") for k in ("limit", "value", "name"))
    if not LIMIT_WORD.search(lim):
        return False                                    # bare number ('15.00', '138.00 Kg'): a value, not a limit
    if clock_minutes(val) is not None and time_unit(lim):
        return False                                    # clock time (18:36) vs a duration limit: no relation
    v_temp = bool(TEMP.search(f"{val} {r.get('unit') or ''} {name}"))
    l_temp = bool(TEMP.search(lim)) and not OTHER.search(re.sub(r"(?i)°\s*c", "", lim))
    if l_temp and not v_temp:
        return False                                    # temperature limit on a flow / speed / weight / time
    return True


def _limit(text):
    """The limit in a printed heading: 'DP Limit: NMT -5 Pascal' -> 'NMT -5 Pascal'; '' = none that can be used."""
    text = re.sub(r"\S*[A-Z]{2,}\s*-\s*\d{3,}\s*-\s*\d+\S*", " ", text)          # 0302-SOP-QA-00007-01: a document number, no range
    own = re.search(r"\bL\s*[:=]", text)
    if own:
        text = text[own.end():]                                        # "T: 20 - 40, L: 20 - 100": T is the target, L the limit
    elif re.match(r"\W*T\s*[:=]", text) and not re.search(r"±|\+/-|\bN[ML]T|CL\b", text):
        return ""
    t = re.sub(r"\bN([ML])[TI1l]\s*(?=-?\s*\d|\b)", r"N\1T ", text.replace("—", "-").replace("–", "-").replace("|", " "))
    t = re.sub(r"(?<=\d)\s*[°º*]\s*C?", " °C", t)
    # "NMT 2.00 - 3.00%": two numbers, the smaller one first, are a range - the NMT / NLT before it is a slip of the form
    both = re.search(r"(?i)\b(?:NMT|NLT|not\s*(?:more|less)\s*than)\s*((\d+(?:\.\d+)?)\s*%?\s*(?:-|to)\s*(\d+(?:\.\d+)?)(?![\d.]*\s*/\s*\d)\s*[°%A-Za-z]*)", t)
    if both and float(both.group(2)) < float(both.group(3)) and limit_range(both.group(1)):
        return both.group(1).strip()
    m = re.search(r"(?i)\b(NMT|NLT|not\s*(?:more|less)\s*than)\s*(-?\s*\d+(?:\.\d+)?)\s*([°%A-Za-z]*)", t) or \
        re.search(r"(-?\d+(?:\.\d+)?)\s*[°%A-Za-z]*\s*(?:-|to)\s*(-?\d+(?:\.\d+)?)\s*([°%A-Za-z]*)", t) or re.search(r"(\d+(?:\.\d+)?)\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*([°%A-Za-z]*)", t)
    return re.sub(r"-\s+(?=\d)", "-", m.group(0)).strip() if m and limit_range(m.group(0)) else ""


def _checked(head):
    """The limit of a heading cell -> (limit, sure). Not sure when OCR and Qwen read two different numbers."""
    limit, other = _limit(head["print"]), _limit(head["ocr"])
    return limit or other, not (limit and other) or number(limit) == number(other)


NOT_MEASURED = re.compile(r"(?i)sample\s*size|\bs(r|l|erial)?\.?\s*(no|number)\b|equipment|\bid\b|room\s*no|batch|lot\s*no|seal\s*no|quantity\s*of\s*sample|tare|gross")
NO_LIMIT = re.compile(r"(?i)to\s*(be\s*)?record")
UNITS = {"temp": r"°|celsius|deg", "share": r"%", "weight": r"\bk?gs?\b|\bmg\b|\bgm\b", "time": r"\bmin|\bsec|\bhou?r|\bdays?\b", "length": r"\bmm\b|\bcm\b|inch", "speed": r"rpm",
         "pressure": r"pascal|\bpa\b|\bbar\b|mmwc|kg\s*/\s*cm", "force": r"\bkn\b|\bkp\b"}


def _units(text):
    t = re.sub(r"(?i)kg\s*/\s*cm\S*", "bar", re.sub(r"(?i)%?\s*w\s*/\s*w", "%", str(text)))
    return {k for k, rx in UNITS.items() if re.search(rx, re.sub(r"(?<=\d)(?=[A-Za-z])", " ", t), re.I)}


def units_fit(value, limit):
    """False when both carry a unit and none is the same: 7 mmwc has nothing to do with 25 - 35 °C."""
    a, b = _units(value), _units(limit)
    return not (a and b) or bool(a & b)


def _bare(text):
    """Only "15-45": can be a written time or weight. It needs a heading that says limit."""
    return bool(re.fullmatch(r"[\W\d]*", text)) and not re.search(r"[±%°<>≤≥]", text)


def _has_limit(k):
    return bool(_limit(k["print"])) and not plan.NO_LIMIT.search(k["print"]) and \
        not (_bare(k["print"]) and not re.search(r"(?i)limit|criteria|accept|standard|specif|range", " ".join((k["above"], k["head"]))))


def _is_measured(pg, c):
    """A number written as a result: no sample size, serial number, printed number of a box."""
    if c["value"] in ("", "-"):
        return False
    if any(_limit(h) and not plan.NO_LIMIT.search(h) and not _bare(h) for h in (c["above"], c["print"])):
        return True                                                    # the heading of its column gives a limit: a result
    if any(NOT_MEASURED.search(h) for h in (c["above"], c["head"])):
        return False
    line = merge.row(pg["cells"], c)
    first = all(c["box"][0] < k["box"][0] for k in line)
    if first and re.fullmatch(r"\W*\d{1,2}(\.\d{1,2}){0,2}\W*", c["value"]):
        return False                                                   # 6.13 in the first column: the number of the row
    if re.fullmatch(r"\W*\d{1,2}\W*", c["value"]):                     # one box of a grid with running numbers, or a column of them
        small = [k for k in pg["cells"] if k is not c and k["table"] == c["table"] and abs((k["box"][2] - k["box"][0]) - (c["box"][2] - c["box"][0])) <= 8 and
                 abs((k["box"][3] - k["box"][1]) - (c["box"][3] - c["box"][1])) <= 5 and re.fullmatch(r"\W*\d{1,2}\W*", k["value"] if k["n"] is not None else k["print"])]
        if len(small) >= 5:
            return False
    return True


def _limit_cell(pg, c):
    """The printed cell with the limit of this value: the nearest one in its own row, else the nearest heading of its own column.
    None = no limit of its own ("To Record" in the row, or only a title, a frequency or an instruction)."""
    table = [k["box"] for k in pg["cells"] if k["table"] == c["table"]]
    wide = max(b[2] for b in table) - min(b[0] for b in table)
    prints = lambda k: k["n"] is None or k["value"] == "-"
    left = sorted((k for k in merge.row(pg["cells"], c) if prints(k) and k["box"][2] <= c["box"][0] + 6), key=lambda k: -k["box"][2])
    for k in left:
        if NO_LIMIT.search(k["print"]):
            return None
        if _has_limit(k):
            return k
    above = sorted((k for k in pg["cells"] if id(k) in c["heads"] and prints(k) and k["box"][3] <= c["box"][1] + 6), key=lambda k: -k["box"][3])
    for k in above:
        title = k["box"][2] - k["box"][0] > 0.8 * wide and wide > 1.5 * (c["box"][2] - c["box"][0])
        if not title and _has_limit(k):
            return k
    return None


def _same_limit(a, b):
    x, y = limit_range(a), limit_range(b)
    return bool(x and y) and x == y


def _by_size(text, value, limit):
    """"<= 30 kg: 95.0 - 102.0 %, > 30 kg: 98.0 - 102.0 %": the batch size decides. A value inside one of them is no error."""
    if not re.search(r"(?i)[<>≤≥]\s*=?\s*\d+(\.\d+)?\s*k?g\b|up\s*to\s*\d+\s*kg|(above|below|more\s*than|less\s*than)\s*\d+\s*kg", text):
        return limit
    for m in re.finditer(r"\d+(?:\.\d+)?\s*%?\s*(?:-|–|—|to)\s*\d+(?:\.\d+)?\s*%?", text):
        if within_limit(m.group(0), value, 0):
            return m.group(0)
    return limit


def readings(pg):
    """-> (readings, boxes of values or limits that are not sure). The limit is found twice: here from the table, and by Qwen (W lines)."""
    out, unsure, known = [], [], {}
    if pg["r"]["type"] not in ("bmr", "bpr", "annexure"):
        return out, unsure
    asked = "W" in pg.get("asked", ())
    said = {w["cell"]: w for w in pg["read"].get("W", []) if w.get("cell")}
    for c in pg["cells"]:
        if c["n"] is None or c["struck"] or c["na"] or not NUMBER_ONLY.match(c["value"] or "") or not _is_measured(pg, c):
            continue
        head, w, limit, sure = _limit_cell(pg, c), said.get(c["n"]), "", False
        if head:
            if id(head) not in known:
                known[id(head)] = _checked(head)
            limit, sure = known[id(head)]
        theirs = _limit(w["limit"]) if w else ""
        if asked:                                                      # an error needs both: the same limit from the table and from Qwen
            if not limit and not theirs:
                continue
            sure = sure and bool(theirs) and _same_limit(limit, theirs)
        limit = _by_size(head["print"] if head else theirs, c["value"], limit or theirs)
        name = re.sub(r"(?i)\blimits?\b.*|\bNMT\b.*|\bNLT\b.*", "", head["print"]).strip(" *:“”\"") if head else ""
        name = (w or {}).get("parameter") or name or (head["print"][:30] if head else "")
        text = " ".join((name, head["print"] if head else ""))
        r = {"name": name, "row": merge.row_name(pg["cells"], c), "limit": limit, "value": c["value"], "unit": "",
             "kind": "environment" if re.search(r"(?i)temp|humid|RH|DP|pressure|pascal|°", text) else "process", "bbox": c["box"], "box_from": "ocr+lines"}
        if limit and units_fit(c["value"], limit) and plausible({**r, "value": f"{c['value']} °C" if "°" in limit else c["value"]}):
            out.append(r)
            if not (c["sure"] and sure):
                unsure.append(c["box"])
    for x in pg["read"].get("C", []):                                     # a printed limit of a calculated result
        c = next((k for k in pg["cells"] if k["n"] == x["cell"]), None)
        if not c or not _limit(x["limit"]) or any(r["bbox"] == c["box"] for r in out) or not units_fit(x["result"], x["limit"]):
            continue
        got = number(x["result"])                                       # the result itself, not the first number of the written formula
        if got and re.search(rf"(?<![\d.]){got[0]:g}(?!\d)", re.sub(r"(\.\d*?)0+(?!\d)", r"\1", c["value"]).replace(". ", " ")):
            out.append({"name": x["label"], "row": "", "limit": _by_size(x["limit"], x["result"], x["limit"]), "value": x["result"], "unit": "", "kind": "process", "bbox": c["box"], "box_from": "ocr+lines"})
            if not c["sure"]:
                unsure.append(c["box"])
    return out, unsure
