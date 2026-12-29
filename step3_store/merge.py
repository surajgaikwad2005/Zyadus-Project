"""Step 3, part 1: one page as ONE table of cells, from step 1 (boxes, print), step 2 (Qwen) and the second look (close-ups).

Every cell gets: box, value, sure, own / above / left (printed words), section, row, and what it is: written, empty, grey, struck.
Values of the close-ups win. A value the readings do not agree on stays "sure = False": a finding on it is shown as 'check by hand'."""
import re
from collections import Counter

import numpy as np

from step1_page.find_cells import tables
from step1_page.render import page_image
from step2_read import plan
from step2_read.clean import DATE, SIGN, in_struck_area, norm
from step4_confirm.second_look import same, vote

DPI = 300
LIMIT = re.compile(r"(?i)limit|\bN[ML][TI1]\s*-?\d|\bN[ML]T\b|±|not\s*(more|less)\s*than|acceptance|standard")
NUMBERED = re.compile(r"^\W{0,2}([\d$S]{1,2}\.\d{1,2}(?:\.\d{1,2})*)\s*\.?\s*[A-Z][A-Za-z]")
DATE_ONLY = re.compile(r"\W*(?:s\s+)?\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{2,4}\W*")
BY = re.compile(r"(?i)[a-z]{2,}\W{0,3}by\b")
NA = re.compile(r"(?i)^\W*(n\s*[./]?\s*a|nil|x)\b\W*(\d.*)?$")


def lines(words, least=30):
    """OCR words -> printed lines [(text, box)] from top to bottom."""
    out, last = [], None
    for t, b, c in words:
        if c < least:
            continue
        if last is None or b[0] < last[0] - 5 and b[1] > last[1] - 5:
            out.append([])
        out[-1].append((t, b))
        last = b
    return [(" ".join(t for t, _ in x), [min(b[0] for _, b in x), min(b[1] for _, b in x), max(b[2] for _, b in x), max(b[3] for _, b in x)]) for x in out]


def _in(b, c):
    return c[0] <= (b[0] + b[2]) / 2 <= c[2] and c[1] <= (b[1] + b[3]) / 2 <= c[3]


def picture(pdf, r):
    """The page upright at 300 dpi."""
    return np.ascontiguousarray(np.rot90(page_image(str(pdf), r["page"], DPI), r["turn"]))


def value_of(first, look, printed, sign, year):
    """The value of a written cell from all readings -> (value, sure, readings). printed = the print in and beside the cell."""
    readings = [str(v) for v in (look or {}).get("readings") or [first]]
    # 20106124 = 20/06/24: a slash read as 1
    readings = [re.sub(r"\b([0-3]\d)1([01]\d)1(\d\d)\b", r"\1/\2/\3", v) if sign else v for v in readings]
    label = norm(printed)
    options = [norm(o) for part in re.findall(r"\(([^()]*/[^()]*)\)", printed) for o in part.split("/")]
    if not sign and norm(readings[0]) and norm(readings[0]) in options:          # "(Satisfactory / Not Satisfactory)": one of the printed choices is written
        return readings[0], len({norm(v) for v in readings}) == 1, readings
    seen = str((look or {}).get("value") or "")
    if look and look.get("sure") and not sign and re.search(r"\d", readings[0]) and not re.search(r"\d", seen) and len(norm(seen)) >= 4:
        return "-", True, readings                                          # both close-ups show only a printed word: the first look slipped to a neighbour cell
    kept = [v for v in readings if not (len(norm(v)) >= 4 and norm(v) in label and not DATE.search(v))]       # only the print of the cell was read
    if not kept:
        return "-", True, readings
    if len(kept) < len(readings):
        value, sure = vote(kept, year, sign) if len(kept) > 1 else (kept[0], False)
    elif look and not sign:
        return look["value"], bool(look["sure"]), readings
    else:
        value, sure = vote(kept, year, sign) if len(kept) > 1 else (kept[0], len(readings) == 1)
    if value == "-" and any(re.search(r"\d\s*/\s*\d", v) for v in readings[1:]):       # print and signature share the cell
        value, sure = next(v for v in readings[1:] if re.search(r"\d\s*/\s*\d", v)), False
    if sign and not DATE.search(value) and DATE.search(readings[0]):          # one reading has a date, the close-ups have none: not sure
        value, sure = readings[0], False
    d = DATE.search(value) if sign and not sure else None
    if d and year and d.group(0)[-2:] != year:                             # a badly written year: the year of the other dates of the page
        value = value.replace(d.group(0), d.group(0)[:-2] + year)
    return value, sure, readings


def page(pdf, r, read, look, headings=()):
    """headings = [[box, printed text]] read by Qwen where OCR failed -> {"cells": [...], "lines", "sections", "stage"} of one page."""
    better, look_of = {tuple(b): t for b, t in headings}, {tuple(c): v for c, v in zip(r["cells"], r["look"])}
    boxes = [list(c) for c in r["cells"] if c[3] > plan.HEADER]
    first = {tuple(n["box"]): n for n in read.get("N", [])}
    looked = {int(k): v for k, v in (look.get("cells") or {}).items()}
    years = Counter(d.group(0)[-2:] for n in read.get("N", []) if (d := DATE.search(n["value"])))
    year = years.most_common(1)[0][0] if years else ""
    info_of = {tuple(c): v for c, v in zip(r["cells"], r.get("cell_info") or [])}         # only with ADI: who found the cell, does a pen line cover it
    table_of = tables(boxes)
    cells = []
    for i, b in enumerate(boxes):
        n = first.get(tuple(b))
        mine = [(t, s) for t, wb, s in r["words"] if _in(wb, b)]
        print_ = " ".join(t for t, s in mine if s >= 40)
        ink, grey, dots = look_of[tuple(b)]
        ocr, print_ = print_, better.get(tuple(b), print_)
        cells.append({"box": b, "table": table_of[i], "n": n and n["cell"], "first": n and n["value"], "print": print_, "ocr": ocr, "ink": ink, "grey": grey, "dots": dots,
                      "struck": in_struck_area(r, b), "covered": info_of.get(tuple(b), {}).get("covered") == "covered", "only_adi": info_of.get(tuple(b), {}).get("from") == "adi"})
    share = lambda a0, a1, b0, b1: (min(a1, b1) - max(a0, b0)) / max(1, a1 - a0)
    text = lines(r["words"])
    sections = [(t, b) for t, b in text if NUMBERED.match(t) and b[1] > plan.HEADER - 10 and len(t) < 160]

    def names():
        """The printed words above and left of every cell, inside its own table."""
        heads = [c for c in cells if (c["n"] is None or c.get("value") == "-") and re.search("[A-Za-z]{2}", c["print"])]
        for c in cells:
            b = c["box"]
            above = [k for k in heads if k["table"] == c["table"] and k["box"][3] <= b[1] + 6 and share(b[0], b[2], k["box"][0], k["box"][2]) >= 0.6]
            left = sorted((k for k in heads if k["table"] == c["table"] and k["box"][2] <= b[0] + 6 and share(b[1], b[3], k["box"][1], k["box"][3]) >= 0.6), key=lambda k: -k["box"][2])
            c["above"] = max(above, key=lambda k: k["box"][3])["print"] if above else ""
            c["head"] = min(above, key=lambda k: k["box"][3])["print"] if above else ""    # the top heading of the column
            c["heads"] = [id(k) for k in above + left]
            c["left"], c["lefts"] = left[0]["print"] if left else "", " | ".join(k["print"] for k in left)
            c["beside"] = bool(left) and b[0] - left[0]["box"][2] < 8
    names()
    for c in cells:
        before = [t for t, sb in sections if sb[1] <= c["box"][1] + 4]
        c["section"] = before[-1] if before else ""
        if c["n"] is not None:
            c["value"], c["sure"], c["readings"] = value_of(c["first"], looked.get(c["n"]), " ".join((c["print"], c["lefts"], c["above"], c["head"])), is_sign(c), year)
            if c["value"] == "-":                                          # only print in it
                c["print"] = better.get(tuple(c["box"])) or max([c["print"]] + [v for v in c["readings"][1:] if not re.search(r"\d\s*/", v)], key=lambda t: len(re.findall("[A-Za-z]{3,}", t)))
        else:
            c["value"], c["sure"], c["readings"] = "", True, []
        c["na"] = bool(c["value"] and NA.match(c["value"]))
    for c in cells:                                                        # a sign "seen" in a cell without any ink comes from a neighbour cell
        if c["n"] is not None and not c["ink"] and c["dots"] and c["value"] not in ("", "-", "X") and (is_sign_place(c) or c["na"] and label_of(c)):
            c["value"], c["sure"], c["na"] = "-", True, False
    doubt = [c for c in cells if pdf and c["n"] is not None and not c["sure"] and c["value"] not in ("", "-", "X") and not c["print"]]
    if doubt:                                                              # the readings do not agree: is there any pen in the box at all?
        from step3_store import blanks
        paper = blanks.shades(pdf, r)[0]
        for c in doubt:
            if blanks.no_pen(paper, c["box"]):
                c["value"], c["sure"], c["na"] = "-", True, False
    names()
    for change in look.get("changes") or []:                               # a corrected value: the new one counts
        c = next((x for x in cells if x["n"] == change["cell"]), None)
        if c and norm(change["new"]):
            c["value"], c["sure"] = change["new"], bool(change["new_sure"])
    _written_na(cells)
    _strike_bands(cells, plan.long_strikes(r) + _other_half(r))
    _strike_blocks(cells, r["strikes"])
    _strike_rows(cells)
    _strike_area(cells, r["strikes"])
    _strike_rest(cells, r["strikes"])
    _keep_single(cells, r["strikes"])
    _strike_covered(cells)
    page_picture = None
    if pdf:
        from step3_store import pen_rows
        page_picture = pen_rows.mark(pdf, r, cells)
    stage = [t for t, b in sections if re.match(r"^\W{0,2}[\d$S]{1,2}\.[0oO]\b", t) and re.search(r"(?i)\bstage\b|\barea\b", t)]
    return {"no": r["page"], "cells": cells, "lines": text, "sections": sections, "stage_lines": stage, "r": r, "read": read, "look": look, "year": year, "shades": page_picture}


def label_of(c):
    """The printed words that ask for a signature in this cell, else "". The print in the cell and the label just left of it come first."""
    asks = lambda x: len(x) <= 90 and bool(SIGN.search(x) or BY.search(x) and len(x) <= 45)
    return next((x for x in (c["print"], c["left"] if c["beside"] else "", c["above"], c["head"] if not re.search("[A-Za-z]{3}", c["above"]) else "", c["left"]) if asks(x)), "")


def is_sign(c):
    first = c["first"] or ""
    return bool(re.match(r"s\b", first)) or bool(label_of(c)) and bool(DATE.search(first) or re.fullmatch(r"\W*[A-Za-z]{1,12}\W*", first) and not re.fullmatch(r"(?i)\W*(ok|yes|no|na|n/a|x|v|-|nil|intact|attached|complies)\W*", first))


def is_sign_place(c):
    return is_sign(c) and bool(re.match(r"s\b", c["first"] or "") or DATE.search(c["first"] or ""))


def _crossed(cells, q):
    return [c for c in cells if any(c["box"][0] < q[0] + (q[2] - q[0]) * k / 20 < c["box"][2] and c["box"][1] < q[1] + (q[3] - q[1]) * k / 20 < c["box"][3] for k in range(21))]


def _other_half(r):
    """A strike line in two pieces, one of them over printed text: step 1 is not sure of that piece alone. It counts when it leads
    straight on to a piece that is sure."""
    long, out = plan.long_strikes(r), []
    for q in r["strikes"]:
        if q in long or abs(q[2] - q[0]) < 150 or abs(q[3] - q[1]) < 100:
            continue
        slope = (q[3] - q[1]) / (q[2] - q[0])
        for k in long:
            same_way = abs(k[2] - k[0]) > 20 and 0.4 <= (k[3] - k[1]) / (k[2] - k[0]) / slope <= 2.5
            if same_way and (abs(q[2] - k[0]) <= 90 and abs(q[3] - k[1]) <= 70 or abs(k[2] - q[0]) <= 90 and abs(k[3] - q[1]) <= 70):
                out.append(q)
                break
    return out


def _own_label(c):
    """Qwen gave the printed label of the row as the value of the cell."""
    v = norm(c["value"])
    return bool(v) and (v == norm(c["left"]) or bool(re.search("[a-z]{4}", v)) and v in (norm(c["print"]), norm(c["ocr"])))


def _nothing(c):
    """No entry in this cell: empty, or Qwen saw nothing in it but a pen line."""
    return c["value"] in ("", "-", "X") and not (c["n"] is None and c["ink"])


def _written_na(cells):
    """A handwritten NA is often read as N4, 1A or HA. It is NA when the rest of its row holds no entry, only the sign and date of the strike-off."""
    for c in cells:
        if c["n"] is not None and not c["na"] and re.fullmatch(r"(?i)\W*[nh1il]\s*[/.]?\s*[a4]\W*", c["value"] or ""):
            rest = row(cells, c)
            if len(rest) >= 2 and any(k["value"] == "-" for k in rest) and all(_nothing(k) or DATE.search(k["value"]) or is_sign(k) for k in rest):
                c["na"] = True


def _strike_rows(cells):
    """One flat line with one NA often stands for two rows: the pen runs through the row above or below the NA. A row with a pen line in
    it and no entry belongs to the struck row it touches."""
    rows, seen = [], set()
    _nothing = lambda k: k["value"] in ("", "-", "X") and not (k["n"] is None and k["ink"] and re.search("[A-Za-z0-9]{2}", k["print"]))      # ink that is no entry and no print: the line itself
    for c in cells:
        if id(c) not in seen and (not c["grey"] or c["na"]):               # an NA can also stand in a shaded heading row
            line = [c] + [k for k in row(cells, c) if id(k) not in seen]
            seen |= {id(k) for k in line}
            rows.append(line)

    def printed(k):                                                       # its own label, also when Qwen gave the label as the value
        return k["n"] is None and re.search("[A-Za-z]{3}", k["print"]) or _own_label(k)
    ends = lambda line: (min(k["box"][1] for k in line), max(k["box"][3] for k in line))
    off = [any(k["na"] for k in line) and all(k["na"] or _nothing(k) or printed(k) or is_sign(k) for k in line) for line in rows]
    for i, line in enumerate(rows):
        free = [k for k in line if not printed(k)]
        pen = [k for k in line if k["n"] is not None and (k["value"] in ("", "-") and k["ink"] and not k["dots"] or _own_label(k) and norm(k["value"]) == norm(k["left"]))]
        if off[i] or not pen or not free or not all(_nothing(k) or is_sign(k) and DATE.search(k["value"]) for k in free):
            continue
        a, b = ends(line)
        if any(off[j] and rows[j][0]["table"] == line[0]["table"] and (abs(ends(rows[j])[0] - b) <= 7 or abs(a - ends(rows[j])[1]) <= 7) for j in range(len(rows)) if j != i):
            for k in free:
                if _nothing(k):
                    k["struck"] = True


def _strike_end(cells, x, y):
    """NA, sign and date at the end of a strike line belong to it: -> how far down they reach (y itself when there are none)."""
    found = True
    while found:
        found = False
        for c in cells:
            b = c["box"]
            if not (c["na"] or c["n"] is not None and (is_sign(c) or DATE_ONLY.fullmatch(c["value"] or ""))) or b[3] <= y or b[1] > y + 30 or not b[0] - 40 <= x <= b[2] + 40:
                continue
            if all(_nothing(k) or k["na"] or is_sign(k) or DATE_ONLY.fullmatch(k["value"]) or k["n"] is None for k in row(cells, c)):       # a filled row is not struck
                x, y, found = (b[0] + b[2]) / 2 if not c["na"] else b[2], b[3], True
    return y


def _strike_bands(cells, strikes):
    """People strike off a whole form with one line in pieces: line - NA - line - sign. The pieces are one strike, and it stands for every
    empty cell between its two ends, in the tables it runs through."""
    chains = []
    for q in sorted(([*q] if q[1] <= q[3] else [q[2], q[3], q[0], q[1]] for q in strikes), key=lambda q: q[1]):
        last = next((c for c in chains if abs(c[-1][2] - q[0]) <= 120 and abs(c[-1][3] - q[1]) <= 90), None)
        if last:
            last.append(q)
        else:
            chains.append([q])
    for chain in chains:
        x0, x1 = min(min(q[0], q[2]) for q in chain) - 15, max(max(q[0], q[2]) for q in chain) + 15
        low = max(chain, key=lambda q: q[3])
        y0, y1 = chain[0][1] - 12, max(low[3] + 12, _strike_end(cells, low[2], low[3]))
        touched = {c["table"] for q in chain for c in _crossed(cells, q)}
        for c in cells:
            x, y = (c["box"][0] + c["box"][2]) / 2, (c["box"][1] + c["box"][3]) / 2
            # beside its own printed label = a field of the form, not a column of its own: the strike beside it counts too
            if c["table"] in touched and y0 <= y <= y1 and (x0 <= x <= x1 or c["beside"]) and not c["grey"] and c["value"] in ("", "-", "X") and not re.search("[A-Za-z]{3}", c["print"]):
                c["struck"] = True


def _strike_blocks(cells, strikes=()):
    """A strike line over one part of an empty block strikes off the whole block of empty cells that belong together, and an NA in a
    row stands for the empty cells of that row."""
    free = [c for c in cells if (not c["ink"] or c["na"] or c["first"] in ("-", "", "X") or c["struck"]) and not c["grey"] and
            not (c["n"] is None and re.search("[A-Za-z]{3}", c["print"]) and not c["struck"])]
    near = lambda a, b: a["table"] == b["table"] and a["box"][0] <= b["box"][2] + 7 and b["box"][0] <= a["box"][2] + 7 and \
        a["box"][1] <= b["box"][3] + 7 and b["box"][1] <= a["box"][3] + 7
    side = lambda a, b: near(a, b) and (min(a["box"][2], b["box"][2]) - max(a["box"][0], b["box"][0]) > 5 or min(a["box"][3], b["box"][3]) - max(a["box"][1], b["box"][1]) > 5)
    left = list(range(len(free)))
    while left:
        block, todo = [], [left.pop()]
        while todo:
            i = todo.pop()
            block.append(i)
            more = [j for j in left if side(free[i], free[j])]
            left = [j for j in left if j not in more]
            todo += more
        inside = [free[i] for i in block]
        # a short slanted pen line from one empty cell of the block into another one
        short = any(abs(q[2] - q[0]) > 25 and abs(q[3] - q[1]) > 15 and sum(c["n"] is not None for c in _crossed(inside, q)) >= 2 for q in strikes)
        if short or any(c["struck"] or c["first"] == "X" for c in inside):
            lines = [q for q in strikes if _crossed(inside, q)]
            flat = lines and all(abs(q[3] - q[1]) <= 25 for q in lines)          # only flat lines: each strikes its own row, not a whole block
            for c in inside:
                if c["value"] not in ("", "-", "X"):
                    continue
                other = flat and not c["struck"] and c["first"] != "X" and not any(k is c or k in row(cells, c) for q in lines for k in _crossed(inside, q))
                if not (other and label_of(c) and _used(cells, c)):              # an empty place to sign in a filled row stays empty
                    c["struck"] = True
    for c in cells:
        if not c["ink"] and any(k["na"] for k in row(cells, c)) and not _used(cells, c):
            if not (label_of(c) and _used(cells, c)):       # a filled row with "NA" as one of its values: the NA does not stand for an empty place to sign
                c["struck"] = True


INSTEAD = re.compile(r"(?i)\brefer\b|print\s*-?\s*out|\battached\b|^\W*print\W*$")        # "Refer Printout", "Print Attached": written across boxes instead of values


def _strike_area(cells, strikes):
    """A pen line together with NA (or "Refer Printout") strikes off all empty cells of the area they cover, also the ones beside the line.
    Only empty cells that hang together count, and only between the outer ends of line, NA and struck cells."""
    text = lambda c: re.search("[A-Za-z0-9]{2}", c["print"])
    mark = lambda c: c["na"] or c["n"] is not None and bool(INSTEAD.search(c["value"] or ""))
    line = lambda c: c["n"] is not None and (c["value"] in ("-", "X") or not c["value"] and c["ink"] and not c["dots"]) and not text(c)
    free = [c for c in cells if not c["grey"] and (c["struck"] and not re.search("[A-Za-z]{3}", c["print"]) or mark(c) or c["value"] in ("", "-", "X") and not text(c))]
    side = lambda a, b: a["table"] == b["table"] and (
        min(a["box"][2], b["box"][2]) - max(a["box"][0], b["box"][0]) > 5 and max(a["box"][1], b["box"][1]) - min(a["box"][3], b["box"][3]) <= 7 or
        min(a["box"][3], b["box"][3]) - max(a["box"][1], b["box"][1]) > 5 and max(a["box"][0], b["box"][0]) - min(a["box"][2], b["box"][2]) <= 7)
    left = list(free)
    while left:
        area, todo = [], [left.pop()]
        while todo:
            c = todo.pop()
            area.append(c)
            more = [k for k in left if side(c, k)]
            left = [k for k in left if not any(k is m for m in more)]
            todo += more
        slanted = [k for q in strikes if abs(q[2] - q[0]) > 60 and abs(q[3] - q[1]) > 25 for hit in [_crossed(area, q)] if len(hit) >= 2 for k in hit]
        pen = [c for c in area if line(c)]
        if not any(c["struck"] for c in area) and not (any(map(mark, area)) and (len(pen) >= 2 or slanted)):
            continue
        sure = [c for c in area if c["struck"] or mark(c) or line(c)] + slanted
        x0, y0, x1, y1 = (f(c["box"][i] for c in sure) for i, f in enumerate((min, min, max, max)))
        for c in area:
            x, y = (c["box"][0] + c["box"][2]) / 2, (c["box"][1] + c["box"][3]) / 2
            if c["struck"] or mark(c) or c["value"] not in ("", "-", "X") or not (x0 <= x <= x1 and y0 - 4 <= y <= y1 + 4 + (c["box"][3] - c["box"][1])):
                continue
            if label_of(c) and not any(k is not c and any(k is m for m in area) for k in row(cells, c)):
                continue                                             # alone in its own labelled row: only a line through it strikes it off
            if not (label_of(c) and _used(cells, c)):                # an empty place to sign in a filled row stays empty
                c["struck"] = True


def _strike_rest(cells, strikes):
    """People stop the pen line a little before the last box. Row: empty boxes next to struck ones are struck too, up to the next entry or print.
    Column: when everything above in a column is struck (date, time, values), the column was not used and its empty place to sign is struck too."""
    word = lambda c: bool(re.search("[A-Za-z]{3}", c["print"]))
    empty = lambda c: c["value"] in ("", "-", "X") and not word(c) and (c["n"] is not None or not re.search("[A-Za-z0-9]{2}", c["print"]))
    pen = lambda c: c["n"] is not None and empty(c) and (c["value"] in ("-", "X") or c["ink"] and not c["dots"])
    hit = {id(c) for q in strikes for c in _crossed(cells, q)}
    more, done = [], set()
    for c in cells:
        if id(c) in done or c["grey"] or not c["struck"] or not empty(c):
            continue
        line = sorted(row(cells, c) + [c], key=lambda k: k["box"][0])
        i = j = next(n for n, k in enumerate(line) if k is c)
        open_ = lambda k: (not k["grey"] or k["n"] is not None) and (empty(k) or k["na"])          # a thick pen line also makes a box look shaded
        while i > 0 and open_(line[i - 1]):
            i -= 1
        while j < len(line) - 1 and open_(line[j + 1]):
            j += 1
        run = line[i:j + 1]
        done |= {id(k) for k in run}
        if sum(k["struck"] or pen(k) for k in run) >= 2 and any(pen(k) or k["struck"] and id(k) in hit for k in run):      # a pen line, not only one NA
            more += [k for k in run if not k["struck"] and not k["na"] and not (label_of(k) and _used(cells, k))]
    for c in more:
        c["struck"] = True
    for c in cells:
        if c["struck"] or c["grey"] or c["value"] or word(c) or not label_of(c):
            continue
        x, wide, struck = (c["box"][0] + c["box"][2]) / 2, c["box"][2] - c["box"][0], 0
        above = sorted((k for k in cells if k["table"] == c["table"] and k["box"][0] <= x <= k["box"][2] and k["box"][3] <= c["box"][1] + 4), key=lambda k: -k["box"][1])
        for k in above:
            if word(k) or k["grey"]:
                break
            if k["box"][2] - k["box"][0] > 1.6 * wide:               # a box over several columns says nothing about this one
                continue
            if wide > 1.6 * (k["box"][2] - k["box"][0]) or not (k["struck"] or k["na"] or empty(k)):
                struck = 0
                break
            struck += k["struck"]
        if struck >= 3:
            c["struck"] = True


def _keep_single(cells, strikes):
    """An empty box in a filled row, no line through it and nothing struck left or right of it: a forgotten entry. The struck empty rows
    above or below it do not reach into this row. (Struck boxes above or below in filled rows are a struck column: that one goes on.)"""
    hit = {id(c) for q in strikes for c in _crossed(cells, q)}
    keep = []
    for c in cells:
        if not c["struck"] or c["n"] is not None or c["ink"] or id(c) in hit or not _used(cells, c, dates=False):       # a sign or date alone can be the one of the strike-off
            continue
        x0, y0, x1, y1 = c["box"]
        beside = lambda k: min(y1, k["box"][3]) - max(y0, k["box"][1]) > 5 and k["box"][0] <= x1 + 7 and x0 <= k["box"][2] + 7
        below = lambda k: min(x1, k["box"][2]) - max(x0, k["box"][0]) > 5 and k["box"][1] <= y1 + 7 and y0 <= k["box"][3] + 7
        near = [k for k in cells if k is not c and k["struck"] and k["table"] == c["table"]]
        if not any(beside(k) or below(k) and _used(cells, k) for k in near):
            keep.append(c)
    for c in keep:
        c["struck"] = False


def _strike_covered(cells):
    """Step 1 (covered.py) is sure that an NA line covers this cell: without an entry it is struck off. "?" (not sure) changes nothing."""
    for c in cells:
        if not c["covered"] or c["struck"] or c["grey"] or c["value"] not in ("", "-", "X") or re.search("[A-Za-z]{3}", c["print"]):
            continue
        if not (label_of(c) and _used(cells, c)):                    # an empty place to sign in a filled row stays empty
            c["struck"] = True


def _used(cells, c, dates=True):
    """The row of this cell holds an entry other than NA and signatures. The first cell does not count: it only names the row."""
    line = sorted(row(cells, c) + [c], key=lambda k: k["box"][0])[1:]
    only_na = lambda k: bool(re.search(r"(?i)\bN\s*/?\s*A\b", k["value"])) and not re.search(r"\d", k["value"])          # "NA of NA, Point no. NA"
    return any(k["n"] is not None and not k["na"] and not _nothing(k) and not only_na(k) and not is_sign(k) and not _own_label(k) and (dates or not re.match(r"\W*[a-z]{1,2}\b\W*$|s\b", k["value"]) and not DATE.search(k["value"]) and not DATE.search(k["first"] or "")) for k in line)


def row(cells, c):
    """The other cells of the same table row."""
    y = (c["box"][1] + c["box"][3]) / 2
    return [k for k in cells if k is not c and k["table"] == c["table"] and k["box"][1] <= y <= k["box"][3]]


def row_name(cells, c):
    """Printed row label, else the first written entries of the row."""
    if c["left"]:
        return c["left"][:80]
    before = sorted((k for k in row(cells, c) if k["value"] and k["value"] not in ("-", "X") and not is_sign(k)), key=lambda k: k["box"][0])
    return " ".join(k["value"] for k in before[:2])[:60]


def find(pg, value, box_near=None):
    """The cell that holds this value (compared without units / blanks), else None."""
    hits = [c for c in pg["cells"] if c["n"] is not None and value and value != "-" and (same(c["value"]) == same(value) or same(value) in {same(v) for v in c["readings"]})]
    return hits[0] if hits else None


def words_box(pg, label):
    """Where a printed label stands on the page (for entries outside the numbered cells), else []."""
    want = set(re.findall(r"[a-z]{2,}", str(label).lower()))
    fit = lambda x: len(want & (has := set(re.findall(r"[a-z]{2,}", x[0].lower())))) / max(1, len(want)) + 0.5 * len(want & has) / max(1, len(has))
    best = max(pg["lines"], key=fit, default=None) if want else None
    if not best or fit(best) < 0.6:
        return []
    b = best[1]
    return [max(0, b[0] - 5), max(0, b[1] - 12), min(1000, b[2] + 120), min(1000, b[3] + 14)]
