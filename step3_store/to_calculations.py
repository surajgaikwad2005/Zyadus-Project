"""Step 3: calculations for P7. Qwen wrote formula and inputs; the numbers come from the merged cells. The rule itself does the arithmetic."""
import itertools
import re
from collections import Counter
from types import SimpleNamespace

from rules.common import number
from step3_store import merge
from step4_confirm.second_look import same


ROW = re.compile(r"\bR(\d{1,2}(?:\.\d{1,2})?)\b")


def _cell(pg, n):
    return next((c for c in pg["cells"] if c["n"] == n), None) if n else None


def _value(pg, n, said):
    """(value, sure, other readings) of an input or a result."""
    c = _cell(pg, n)
    if not c or not re.search(r"\d", c["value"] or ""):
        return said, c is None and n == 0, []
    if same(said) != same(c["value"]) and same(said) not in {same(v) for v in c["readings"]} and not re.search(r"\d\.\d+\.\d", said):
        return said, False, [c["value"]]                                  # Qwen named the wrong cell
    return c["value"], c["sure"], [v for v in c["readings"] + c.get("said", []) if same(v) != same(c["value"]) and number(v) and re.fullmatch(r"\W*[\d.,:]+\s*[A-Za-z%/ ]{0,8}", v)]


def _result(pg, c):
    """The written result. Qwen sometimes calculates it instead of copying it: what it read in the cell itself counts."""
    cell = _cell(pg, c["cell"])
    named = {int(n) for n in re.findall(r"@\s*(\d+)", c["inputs"])}
    elsewhere = any(k["n"] and k["n"] != c["cell"] and k["n"] not in named and same(k["value"]) == same(c["result"]) for k in pg["cells"])      # only the cell number is wrong
    given = {same(v) for v in re.findall(r"=\s*(\d{3,}(?:\.\d+)?)", c["inputs"])}
    if cell and not elsewhere and same(cell["value"]) not in given and c["cell"] not in named and number(c["result"]) and same(cell["value"]) != same(c["result"]) and re.fullmatch(r"\W*\d+(?:\.\d+)?\s*[A-Za-z%]{0,8}\.?\W*", cell["value"] or "") \
            and not re.fullmatch(r"\W*" + re.escape(cell["value"].strip()) + r"\W*", cell["print"] or "-") and not re.search(r"[:/]", c["result"]):
        return cell["value"], cell["sure"], [v for v in cell["readings"] if same(v) != same(cell["value"]) and number(v)]
    return _value(pg, c["cell"], c["result"])


def _remark(pg, cell):
    """What is written in the Remark cell of the same row."""
    cells = [k for k in merge.row(pg["cells"], cell) if k["n"] is not None and re.search(r"(?i)remark", k["above"] + k["head"])] if cell else []
    near = [k for k in pg["cells"] if cell and k["n"] is not None and re.search(r"(?i)remark", k["print"] + k["above"] + k["head"]) and k["table"] == cell["table"] and k["box"][3] > cell["box"][1] - 10 and k["box"][1] < cell["box"][3] + 5]
    texts = [str(k["first"]) for k in cells + near] + [v["value"] for v in pg["read"].get("V", []) if re.search(r"(?i)remark", v["label"])]
    return next((t for t in texts if re.search("[A-Za-z]{3}", t) and re.search(r"\d", t)), "")


def _verdict(calc, rule):
    """What P7 says about one calculation: ok | wrong | not judged."""
    from rules.p07_calculations import calculations
    mem = SimpleNamespace(dropped=[], checked=Counter())
    mem.mark = lambda r: mem.checked.update([r])
    found = calculations({"page_no": 0, "llm": {"calculations": [calc]}, "ocr": {"text": ""}}, mem, rule)
    return "wrong" if found else "doubt" if mem.dropped else "ok" if mem.checked else "not judged"


def _one_digit(calc, rule):
    """True = one other digit in the written result makes it right."""
    w = calc["written_result"]
    return any(_verdict({**calc, "written_result": w[:i] + d + w[i + 1:]}, rule) == "ok" for i, ch in enumerate(w) if ch.isdigit() for d in "0123456789" if d != ch)


def _numbers(c, value):
    """Every number that was read in this cell, in any look: '60 50 46' -> also 60, 50 and 46 alone."""
    texts = [str(value)] + [str(v) for v in (c["readings"] + c.get("said", []) if c else [])]
    parts = [n for t in texts if not re.search(r"[:/]", t) for n in re.findall(r"\d+(?:\.\d+)?", t)]
    return list(dict.fromkeys([str(value)] + [t for t in texts if number(t) and re.fullmatch(r"\W*[\d.,:]+\s*[A-Za-z%/ ]{0,8}", t)] + parts))


def _always_wrong(calc, cells, remarks, rule):
    """True = the result is wrong with EVERY value that was read, so it does not matter which reading is right."""
    values = [i["value"] for i in calc["inputs"]] + [calc["written_result"]]
    if not all(cells) or not all(number(v) for v in values):               # a value without its own cell: nothing to compare
        return False
    choices = [_numbers(c, v) for c, v in zip(cells, values)]
    size = len(remarks)
    for x in choices:
        size *= len(x)
    return size <= 400 and all(_verdict({**calc, "inputs": [{**i, "value": v} for i, v in zip(calc["inputs"], pick)], "written_result": pick[-1], "remark": note}, rule) == "wrong"
                               for note in remarks for pick in itertools.product(*choices))


def _shifted(c):
    """Qwen sometimes writes the printed formula and the same one with numbers: one field too many, all others one place later."""
    if not re.search(r"@\s*\d+\s*$", c["result"]):
        return c
    right = c["formula"].split("=")[-1].strip()
    letters = [x for x in set(re.findall(r"\b[A-Z]\b", right)) if x != "X"]
    if len(letters) != 1:
        return c
    source, _, remark = c["remark"].partition(" ")
    return {**c, "formula": "Q = " + right.replace("X", "x"), "inputs": f"{letters[0]}={c['result']}", "result": c["limit"], "limit": c["source"], "source": source, "remark": remark or "-"}


def _footnote(pg, c):
    """'* 14 bags to the next stage' belongs to the marked value 'x ≠ 46', and so to the result 46 itself."""
    notes = [v["label"] + " " + v["value"] for v in pg["read"].get("V", []) + [x for x in pg["read"].get("removed", []) if x["line"] == "V"] if re.match(r"\s*[*#@$]\s*\S", v["label"]) and re.search(r"\d", v["label"])]
    marked = any("≠" in v["value"] and c["result"] in re.findall(r"\d+(?:\.\d+)?", v["value"]) for v in pg["read"].get("V", []))
    return notes[0].strip(" *#@$") if len(notes) == 1 and marked else ""


def _made_up(pg, c):
    """A total that is not on the page: Qwen added up a column by itself. It has no cell, no written line, and no "Total" is printed."""
    n = number(c["result"])
    written = n and any(n[0] == float(x) for v in pg["read"].get("V", []) for x in re.findall(r"\d+(?:\.\d+)?", v["value"]))
    return not c["cell"] and bool(re.search(r"(?i)total|\bsum\b", c["label"])) and not written and not any(re.search(r"(?i)total", w[0]) for w in pg["r"]["words"])


def _row_of(pg, name):
    """The printed (or copied) cell with this step number: 6.11 -> its box. None = the row is not on this page."""
    hit = [k for k in pg["cells"] if re.match(rf"\W*{re.escape(name)}(?![\d.]*\d)", k["print"] or k["value"]) and len((k["print"] or k["value"]).split()) <= 3]
    return min(hit, key=lambda k: k["box"][0])["box"] if hit else None


def _own_row(pg, c):
    """Qwen named one cell as input AND as result (A = 40 and C = 40): the result stands in the row where "C = A + B" is printed, same column."""
    named = {int(n) for n in re.findall(r"@\s*(\d+)", c["inputs"])}
    cell = _cell(pg, c["cell"])
    if not cell or c["cell"] not in named:
        return c
    plain = lambda t: re.sub(r"[^a-z0-9=+*/-]", "", re.sub(r"[–—−]", "-", re.sub(r"[×÷]", lambda m: "*" if m.group(0) == "×" else "/", str(t).lower())))
    formula = plain(c["formula"])
    x = (cell["box"][0] + cell["box"][2]) / 2
    there = [k for k in pg["cells"] if k["n"] and k["n"] != c["cell"] and k["table"] == cell["table"] and k["box"][0] <= x <= k["box"][2] and "=" in formula and formula in plain(k["left"])]
    if len(there) != 1 or not number(there[0]["value"]):
        return None                                                        # no result to compare with
    return {**c, "cell": there[0]["n"], "result": there[0]["value"]}


def _not_usable(pg, c):
    """Why this line of Qwen cannot be a calculation ("" = it can). Every value must really stand where Qwen says."""
    right = c["formula"].split("=")[-1]
    parts = [m for m in (re.match(r"\s*(.+?)\s*=\s*([^=@]*?)\s*(?:@\s*(\d+))?\s*$", p) for p in c["inputs"].split(";")) if m]
    if len(re.findall(r"[A-Za-z]\w*|\d+(?:\.\d+)*", right)) < 2 or not re.search(r"[-+*/×÷–—−]|\bx\b|\d\s*[xX]\s*\d|\)\s*[xX]", right):
        return "one value alone is no calculation"
    if any(m.group(1).strip(" ()R") == m.group(2).strip() and re.fullmatch(r"\d{1,2}\.\d{1,2}", m.group(2).strip()) for m in parts):
        return "a row number is not its value"
    seen = {}
    for m in parts:                                                       # 6.11, 6.4 and 1.1 all from cell 34
        n = int(m.group(3) or 0)
        if n and seen.setdefault(n, (m.group(1), m.group(2)))[0] != m.group(1) and same(seen[n][1]) == same(m.group(2)):
            return "two symbols from one cell"
    for m in parts:
        cell, name = _cell(pg, int(m.group(3) or 0)), m.group(1).strip(" ()R")
        if re.fullmatch(r"\d{1,2}\.\d{1,2}", name) and cell:               # the value of row 6.11 stands in row 6.11
            row = _row_of(pg, name)
            if not row or not row[1] - 8 <= (cell["box"][1] + cell["box"][3]) / 2 <= row[3] + 8:
                return f"value of {name} does not stand in its row"
        minus = re.search(rf"[-–—−/]\s*\(?\s*{re.escape(m.group(1).strip())}(?!\w)", right)
        if minus and (not cell or cell["na"] or cell["struck"] or cell["value"] in ("", "-")) and (number(m.group(2)) or (0,))[0] == 0:
            return "NA is no 0 in a difference"
    n = number(c["result"])
    if not c["cell"] and n:                                               # no own cell: it must at least be written somewhere
        texts = [v["value"] + " " + v["label"] for v in pg["read"].get("V", [])] + [k["value"] for k in pg["cells"] if k["n"]] + [t for t, _ in pg["lines"]]
        digits = re.findall(r"\d+(?:\.\d+)?", c["result"])
        if not any(all(re.search(rf"(?<![\d.:/]){re.escape(d)}(?![\d:/]|\.\d)", t) for d in digits) for t in texts):
            return "the result is not on the page"
    return ""


def calculations(pg, rule):
    """-> (calculations, boxes of those that hang on a value that is not sure). calc["certain"] = wrong with every reading."""
    out, unsure = [], []
    lines = [c for c in map(_shifted, pg["read"].get("C", [])) if not _made_up(pg, c)]
    lines = [c for c in (_own_row(pg, c) for c in lines) if c and not _not_usable(pg, c)]
    said = Counter((int(n), v.strip()) for c in lines for v, n in re.findall(r"=\s*([\d.]+)\s*@\s*(\d+)", c["inputs"]))
    for c in pg["cells"]:                                                 # the same other value named twice for a cell: one more reading of it
        c["said"] = [v for (n, v), k in said.items() if n == c["n"] and k >= 2 and same(v) != same(c["value"])]
    for c in lines:
        c = {**c, "formula": ROW.sub(r"\1", c["formula"]), "inputs": re.sub(r"(^|;)\s*R(?=\d+\s*=)", r"\1", c["inputs"])}       # R2 = row 2: the rule writes it as 2
        inputs, others, used, sure = [], [], [], True
        for part in c["inputs"].split(";"):
            m = re.match(r"\s*(.+?)\s*=\s*([^=@]*?)\s*(?:@\s*(\d+))?\s*$", part)
            if not m:
                continue
            v, ok, alt = _value(pg, int(m.group(3) or 0), m.group(2))
            cell = _cell(pg, int(m.group(3) or 0))
            place = " ".join(x for x in (cell["left"], cell["above"]) if x) if cell else ""
            inputs.append({"symbol": m.group(1), "means": place, "read_from": place, "value": v, "source": place})
            others.append(alt)
            used.append(cell)
            sure &= ok
        res, ok, alt = _result(pg, c)
        cell = _cell(pg, c["cell"])
        calc = {"label": c["label"], "row_label": c["label"], "result_name": c["formula"].split("=")[0].strip().strip("()") if "=" in c["formula"] else "", "formula": c["formula"],
                "inputs": inputs, "written_result": res, "formula_printed": c["source"].lower().startswith("p"), "limit": "" if c["limit"] == "-" else c["limit"], "remark": _footnote(pg, c) or (_remark(pg, cell) if c["remark"].strip() in ("-", "") else c["remark"]),
                "bbox": cell["box"] if cell else [], "box_from": "ocr+lines" if cell else ""}
        sure &= ok
        if not cell and _verdict(calc, rule) == "wrong" and _one_digit(calc, rule):
            continue                                                       # a result without its own cell cannot be read again: one digit decides nothing
        if _verdict(calc, rule) in ("wrong", "doubt"):
            # another reading of the SAME cells makes it right: the first one was misread (only values that were really read)
            choices = [[i["value"], *a] for i, a in zip(inputs, others)] + [[res, *alt]]
            size = 1
            for x in choices:
                size *= len(x)
            for pick in itertools.islice(itertools.product(*choices), 1, 400) if size <= 400 else ():
                test = {**calc, "inputs": [{**i, "value": v} for i, v in zip(inputs, pick)], "written_result": pick[-1]}
                if _verdict(test, rule) == "ok":
                    calc = test
                    break
        if not sure:
            notes = [k for k in merge.row(pg["cells"], cell) if k["n"] is not None and re.search(r"(?i)remark", k["above"] + k["head"])] if cell else []
            calc["certain"] = _always_wrong(calc, used + [cell], [calc["remark"]] + [str(v) for k in notes for v in k["readings"]], rule)
        out.append(calc)
        if not sure and calc["bbox"]:
            unsure.append(calc["bbox"])
    return out, unsure
