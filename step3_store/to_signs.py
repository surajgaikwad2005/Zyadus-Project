"""Step 3: places to sign and empty cells, for P2, P3, P5, P8, P12."""
import re

from step1_page import join_cells
from step2_read import plan
from step2_read.clean import DATE, SIGN
from step3_store import blanks, merge


def _date(v):
    d = DATE.search(v or "")
    return d.group(0).replace(" ", "") if d else ""


def _date_cell(pg, c):
    """The date written in its own Date column of the same row, else ""."""
    for k in merge.row(pg["cells"], c):
        if k["value"] and merge.DATE_ONLY.fullmatch(k["value"]) and re.search(r"(?i)date", k["head"] + k["above"]):
            return _date(k["value"])
    return ""


def _label_below(pg, c, wide=False):
    """Some forms print 'Checked By (...)' under the place to sign. wide = also a label much wider than the cell: that one belongs to the next row."""
    b = c["box"]
    under = [k for k in pg["cells"] if k["n"] is None and 0 <= k["box"][1] - b[3] + 6 <= 12 and min(b[2], k["box"][2]) - max(b[0], k["box"][0]) > 0.7 * (b[2] - b[0] if wide else max(b[2] - b[0], k["box"][2] - k["box"][0]))]      # about as wide: a side cell above a wide label is no place to sign
    return next((k["print"] for k in under if merge.BY.search(k["print"]) and len(k["print"]) <= 90), "")


def _halves(pg):
    """A long pen stroke of a signature can look like a table line and cut its cell in two: {id(half): the other half}. Both stand under one
    printed heading, side by side, and both hold a piece of the signature or the date."""
    out = {}
    for c in pg["cells"]:
        if c["n"] is None or not merge.is_sign(c):
            continue
        for k in merge.row(pg["cells"], c):
            if not (merge.is_sign(k) if k["n"] is not None else k["ink"] and not re.search("[A-Za-z]{3}", k["print"])) or min(abs(k["box"][0] - c["box"][2]), abs(c["box"][0] - k["box"][2])) > 5:
                continue
            over = [h for h in pg["cells"] if (h["n"] is None or h["value"] == "-") and h["table"] == c["table"] and h["box"][3] <= c["box"][1] + 6 and h["print"] and h["print"] in (c["above"], k["above"])]
            if any(h["box"][0] <= min(c["box"][0], k["box"][0]) + 6 and h["box"][2] >= max(c["box"][2], k["box"][2]) - 6 for h in over):
                out[id(c)], out[id(k)] = k, c
    return out


def _part_of_date(c, cut=False):
    """A close-up saw a piece of a date ('04/23'): a date is written, only not readable as a whole. cut = half a cell: '04123' is enough."""
    return any(re.search(r"\d{1,2}\s*/\s*\d{2}(?!\d)" if not cut else r"\d\s*/\s*\d|\d{3}", v) for v in c["readings"][1:])


def sign_boxes(pg, log_cells=()):
    """-> (boxes in the format of the rules, boxes whose date is not sure)."""
    out, unsure, halves = [], [], _halves(pg)
    for c in pg["cells"]:
        if id(c) in log_cells or c["grey"] and not c["value"]:
            continue
        label = merge.label_of(c)
        signed = c["n"] is not None and merge.is_sign(c) and c["value"] not in ("-", "", "X") and not c["na"]
        if not (label or signed) or not signed and re.search("[A-Za-z]{3}", c["print"]) and c["value"] in ("", "-"):
            continue                                                   # a printed heading, not a place to sign
        if c["n"] is not None and c["value"] in ("-", "") and c["ink"] and not c["struck"]:
            continue                                                   # something is there, but Qwen saw only print
        if not signed and c["n"] is not None and not (c["struck"] or c["na"] or c["value"] == "X"):
            continue                                                   # a written word (Yes, Intact ...), no signature
        half = halves.get(id(c))
        date = (_date(c["value"]) or half and _date(half["value"]) or "") if signed else ""
        seen = signed and not date and (_part_of_date(c, half is not None) or half is not None and _part_of_date(half, True))
        others = [k for k in merge.row(pg["cells"], c) if k["n"] is not None and k["value"] not in ("", "-", "X") and not k["na"]]
        out.append({"label": label or _label_below(pg, c) or "Sign", "section": c["section"], "row": merge.row_name(pg["cells"], c), "signed": bool(signed),
                    "struck_off": bool(c["struck"] or c["na"] or c["value"] == "X"), "name": pg["names"].get(tuple(c["box"]), "") if signed else "", "date": date,
                    "date_field": bool(re.search(r"(?i)dat[eé]", label)) and not seen, "row_date": _date_cell(pg, c), "row_used": bool(others), "bbox": c["box"], "box_from": "ocr+lines"})
        if signed and not c["sure"]:
            unsure.append(c["box"])
    for s in pg["read"].get("S", []):                                    # places outside the numbered cells
        if s["label"].lower() == "margin" or not s["signed"]:
            continue
        box, date = merge.words_box(pg, s["label"]), _date(s["date"])
        if any(b["signed"] and (b["date"] == date or not date) and merge.norm(s["label"])[:10] in merge.norm(b["label"] + b["row"]) for b in out):
            continue                                                   # already there as a cell
        out.append({"label": s["label"], "section": pg["sections"][-1][0] if pg["sections"] else "", "row": "", "signed": s["signed"][0].lower() == "y", "struck_off": s["signed"][0].lower() == "x",
                    "name": "", "date": date, "date_field": bool(re.search(r"(?i)date", s["label"])), "row_date": "", "row_used": True, "bbox": box})
        if box:
            unsure.append(box)                                         # read once only, no close-up
    return out, unsure


def _continued(pg):
    """Empty rests of a field that is already filled: a long entry (its slashes) or a strike line cut the field into pieces."""
    out, cells = set(), pg["cells"]
    for c in sorted(cells, key=lambda c: c["box"][0]):
        if c["value"] or c["ink"] or not c["head"]:
            continue
        b, line = c["box"], merge.row(cells, c)
        before = next((k for k in line if abs(k["box"][2] - b[0]) <= 6 and k["n"] is not None or id(k) in out and abs(k["box"][2] - b[0]) <= 6), None)
        if not before or not (id(before) in out or before["value"] not in ("", "-", "X")):
            continue
        # an edge between two column headings runs through the cell: this row is not divided into columns
        undivided = any(k["head"] == "" and k["table"] == c["table"] and b[0] + 8 < k["box"][0] < b[2] - 8 and k["box"][3] <= b[1] and re.search("[A-Za-z]{2}", k["print"]) for k in cells)
        # a printed heading of exactly this width stands above it: a column of its own, so nothing can run on into it
        own = c["above"] != before["above"] and any(k["table"] == c["table"] and k["n"] is None and k["print"] and k["print"] == c["above"] and k["box"][3] <= b[1] + 6 and
                                                    abs(k["box"][0] - b[0]) <= 8 and abs(k["box"][2] - b[2]) <= 8 for k in cells)
        if undivided and not own or before["head"] == c["head"] and before["above"] == c["above"]:
            out.add(id(c))
    return out


def _untouched(pg, b):
    """No pen mark, no pen line and no word that OCR read in this box."""
    r = pg["r"]
    over = lambda m: min(b[2], m[2]) - max(b[0], m[0]) > 0 and min(b[3], m[3]) - max(b[1], m[1]) > 2
    word = lambda w: b[0] <= (w[0] + w[2]) / 2 <= b[2] and b[1] <= (w[1] + w[3]) / 2 <= b[3]
    return not any(over(m) for m in r["pen_marks"]) and not any(word(w) for t, w, _ in r["words"] if re.search("[A-Za-z0-9]", t)) and \
        not any(merge._crossed([{"box": b}], q) for q in r["strikes"])


def _only_background(pg, c):
    """The edge of the watermark was taken for ink: Qwen saw nothing, no pen mark, and nothing else in this row is written by hand
    (a long flat pen line leaves no mark either, but it comes with NA or with more such boxes)."""
    return bool(c["left"]) and c["beside"] and not c["struck"] and not any(k["n"] is not None or k["struck"] for k in merge.row(pg["cells"], c)) and _untouched(pg, c["box"])


def _numbered(pg, c):
    """One box of a grid that carries printed running numbers (tablet 1 - 26) and holds no entry anywhere: the result is written once, elsewhere."""
    size = lambda k: (k["box"][2] - k["box"][0], k["box"][3] - k["box"][1])
    w, h = size(c)
    same = [k for k in pg["cells"] if k["table"] == c["table"] and abs(size(k)[0] - w) <= 6 and abs(size(k)[1] - h) <= 6]
    if any(k["n"] is not None and k["value"] not in ("", "-") for k in same):
        return False
    numbers = [int(m.group(1)) for k in sorted(same, key=lambda k: (round(k["box"][1] / 10), k["box"][0])) if k["n"] is None and (m := re.fullmatch(r"\W*(\d{1,2})\W*", k["print"]))]
    return len(numbers) >= 8 and len(numbers) >= 0.5 * len(same) and sum(b > a for a, b in zip(numbers, numbers[1:])) >= 0.9 * (len(numbers) - 1)


def _heading_row(pg, c):
    """A printed heading inside a table ("For Additional Poly Bag"): one wide box over several columns, nothing written in the whole row, and right
    below it the table goes on with its columns. The boxes beside such a heading are no fields. "Total" and "Done By: ..." rows are fields."""
    line = sorted(merge.row(pg["cells"], c) + [c], key=lambda k: k["box"][0])
    head, rest = line[0], line[1:]
    if head is c or len(rest) < 3 or not re.search("[A-Za-z]{3}", head["print"]) or head["print"].rstrip(" .").endswith(":") or re.search(r"(?i)\btotal\b", head["print"]) or \
            merge.BY.search(head["print"]) or SIGN.search(head["print"]):
        return False
    if any(k["n"] is not None or k["struck"] for k in line) or any(re.search("[A-Za-z0-9]{2}", k["print"]) for k in rest):
        return False
    x0, y0, x1, y1 = head["box"]
    under = [k for k in pg["cells"] if k["table"] == c["table"] and x0 - 8 <= k["box"][0] and k["box"][2] <= x1 + 8 and -6 <= k["box"][1] - y1 <= 10]
    return len(under) >= 3 and abs(min(k["box"][0] for k in under) - x0) <= 8 and abs(max(k["box"][2] for k in under) - x1) <= 8


def _piece(pg, c):
    """A tick box, signature or long writing cut one field into pieces: other pieces hold the entry. The pieces together are exactly as wide as
    one field of another row, and no other row of the table has a column line where this piece ends."""
    b = c["box"]
    y, high = (b[1] + b[3]) / 2, b[3] - b[1]
    line = [k for k in pg["cells"] if k["box"][1] - 0.3 * high <= y <= k["box"][3] + 0.3 * high and min(b[3], k["box"][3]) - max(b[1], k["box"][1]) > 0.4 * min(high, k["box"][3] - k["box"][1])]
    rest = [k for k in pg["cells"] if k["table"] == c["table"] and not any(k is m for m in line)]
    for f in rest:
        x0, x1 = f["box"][0], f["box"][2]
        if f["n"] is None or not (x0 - 8 <= b[0] and b[2] <= x1 + 8 and x1 - x0 > b[2] - b[0] + 16):
            continue
        parts = [k for k in line if x0 - 8 <= k["box"][0] and k["box"][2] <= x1 + 8]
        if abs(min(k["box"][0] for k in parts) - x0) > 8 or abs(max(k["box"][2] for k in parts) - x1) > 8:
            continue
        if any(k["n"] is None and re.search("[A-Za-z]{3}", k["print"]) for k in parts):
            continue                                                   # a printed label between them: fields of their own
        cuts = [e for e, side in ((b[0], x0), (b[2], x1)) if abs(e - side) > 8]
        if any(abs(e - v) <= 6 for e in cuts for k in rest for v in (k["box"][0], k["box"][2])):
            continue                                                   # a real column line
        if any(k["n"] is not None and (k["value"] not in ("", "-", "X") or k["ink"] and re.search("[A-Za-z0-9]{3}", k["print"])) for k in parts if k is not c):
            return True
    return False


def _no_field(pg, c):
    """An empty box made by lines only: the gap between two printed boxes, a drawing inside a printed cell, background print at the page edge."""
    b, cells = c["box"], pg["cells"]
    size = lambda q: (q[2] - q[0]) * (q[3] - q[1])
    if any(k is not c and k["box"][0] - 3 <= b[0] and k["box"][1] - 3 <= b[1] and b[2] <= k["box"][2] + 3 and b[3] <= k["box"][3] + 3 and
           size(b) < 0.1 * size(k["box"]) and re.search("[A-Za-z]{3}", k["print"]) for k in cells):
        return True
    line = merge.row(cells, c)
    if b[2] < 100 and not c["left"] and any(k["n"] is None and k["box"][0] >= b[2] and re.search("[A-Za-z]{3}", k["print"]) for k in line):
        return True
    if line or c["left"] or merge.label_of(c):
        return False
    label = lambda q: any(w[2] <= q[0] + 3 and q[1] - 2 <= (w[1] + w[3]) / 2 <= q[3] + 2 and re.search("[A-Za-z]{2}", t) for t, w, _ in pg["r"]["words"])          # printed words left of a box
    over = [k for k in cells if k is not c and abs(k["box"][2] - b[2]) <= 6 and -6 <= b[1] - k["box"][3] <= 7 and re.search("[A-Za-z0-9]{2}", k["print"])]
    return any(label(k["box"]) and b[3] - b[1] < k["box"][3] - k["box"][1] for k in over) and not label(b)


def _framed(pg, c):
    """Is a line printed on all four sides of this box? Asked only for boxes that ADI alone found: it also makes boxes out of the gap between two lines."""
    if not pg.get("pdf"):
        return True                                                    # no picture to look at
    pg["shades"] = pg.get("shades") or blanks.shades(pg["pdf"], pg["r"])
    if pg.get("dark") is None:
        pg["dark"] = join_cells.dark_print(pg["shades"][0])
    x0, y0, x1, y1 = c["box"]
    sides = ((x0, y0, y1, True), (x1, y0, y1, True), (y0, x0, x1, False), (y1, x0, x1, False))
    return all(join_cells.line_share(pg["dark"], at, a, b, upright, 6) >= 0.75 for at, a, b, upright in sides)        # ADI's borders lie a little beside the line


REMARK = re.compile(r"(?i)^\W*remarks?\s*(\(?\s*if\s*any\s*\)?)?\s*:\W*\w?\W*$")


def _remark_field(pg, c):
    """'Remark (if any):' with its writing space in the same wide cell and nothing written in it -> box of the empty part, else None.
    A Remark COLUMN of a table is something else: it has no colon and its cells stand below it."""
    if not REMARK.match(c["print"]) or c["value"] not in ("", "-") or c["na"]:
        return None
    if c["box"][2] - c["box"][0] < 300:                                # only the label: step 1 found no box for the writing space right of it
        x0, y0, x1, y1 = c["box"]
        end = max(k["box"][2] for k in pg["cells"] if k["table"] == c["table"])
        beside = any(k["box"][0] >= x1 - 3 and (k["box"][1] <= (y0 + y1) / 2 <= k["box"][3] or y0 <= (k["box"][1] + k["box"][3]) / 2 <= y1) for k in pg["cells"])
        space = [x1 + 3, y0, end, y1]
        return space if end - x1 >= 200 and not beside and _untouched(pg, space) else None
    label = [b for t, b, s in pg["r"]["words"] if c["box"][0] <= (b[0] + b[2]) / 2 <= c["box"][2] and c["box"][1] <= (b[1] + b[3]) / 2 <= c["box"][3] and re.search("[A-Za-z]{2}", t)]
    return [max(b[2] for b in label) + 5, *c["box"][1:]] if label else None


def _not_to_sign(pg, c):
    """An empty cell under a sign heading where no signature is missing: the row is no entry of its own."""
    cells, line, label = pg["cells"], merge.row(pg["cells"], c), merge.label_of(c)
    filled = lambda k: k["n"] is not None and k["value"] not in ("", "-")
    beside = c["beside"] and label == c["left"]
    # a label with its own entry beside it ("Verified by (QA) | sign") is no heading of the cells below it
    if label and not beside and any(k["table"] == c["table"] and k["print"] == label and k["box"][3] <= c["box"][1] + 6 and
                                    any(filled(q) and not re.search("[A-Za-z]{3}", q["print"]) and not re.search("[A-Za-z]{4}", q["value"]) and -3 <= q["box"][0] - k["box"][2] <= 6
                                        for q in merge.row(cells, k)) for k in cells):
        return True
    # the first column numbers the entries, and this row has no number: a further line of the entry above, or an unused row
    first = min(line + [c], key=lambda k: k["box"][0])
    if first is not c and not filled(first) and not first["ink"] and not re.search(r"\w", first["print"]):
        column = [k for k in cells if k["table"] == c["table"] and k is not first and abs(k["box"][0] - first["box"][0]) <= 6 and abs(k["box"][2] - first["box"][2]) <= 6]
        if any(re.fullmatch(r"\W*\d{1,3}\W*", k["value"] or k["print"]) for k in column):
            return True
    # nothing in the row, or only the sign of an NA line: the empty values of the row are the finding (P8), not every sign
    values = [k["value"] for k in line if filled(k) and k["value"] != "X" and not k["na"] and not (k is first and re.fullmatch(r"\W*\d{1,3}\W*", k["value"]))]
    missing = [k for k in line if k["n"] is None and not k["ink"] and not k["grey"] and not re.search(r"\w", k["print"]) and not merge.label_of(k)]
    return not beside and bool(missing) and (not values or len(values) == 1 and len(missing) >= 3 and bool(re.match(r"s\b", values[0]) or merge.DATE_ONLY.fullmatch(values[0])))


def places(pg, log_cells=()):
    """Cells with nothing in them -> the places of P2 / P8 / P12: struck, or blank."""
    out, cut = [], _continued(pg)
    for c in pg["cells"]:
        rest = _remark_field(pg, c) if pg["r"]["type"] != "printout" else None
        if rest and (rest[2] - rest[0] < 25 or rest[3] - rest[1] < 9):
            continue                                                   # no room to write beside the label: the entry stands in the next box
        if rest:
            out.append({"kind": "cell", "table": c["section"], "label": "", "row": c["print"].split(":")[0].strip(), "row_no": None, "column": "", "decision": "struck" if c["struck"] else "blank",
                        "bbox": rest, "box_from": "ocr+lines"})
            continue
        if id(c) in cut or pg["r"]["type"] == "printout" and not merge.BY.search(merge.label_of(c)):
            continue                                                   # the machine left it empty: only places to sign count on a printout
        nothing = c["value"] in ("-", "") and (c["n"] is not None and c["dots"] or (c["ink"] or c["n"] is not None) and _only_background(pg, c))       # marked as written because of dots only, and Qwen saw no entry
        below = _label_below(pg, c) if not c["print"] and not merge.label_of(c) else ""
        # OCR often makes a scrap like "a3" out of the background: in an empty place to sign it is no print
        if not below and not c["print"] and not merge.label_of(c) and _label_below(pg, c, True):
            continue                                                   # an empty side cell, the label starts the next row
        scrap = merge.label_of(c) and not c["ink"] and len(c["print"]) <= 3 and not re.fullmatch(r"(?i)\W*n\W*a\W*", c["print"])
        if (c["ink"] or c["n"] is not None) and not nothing or c["grey"] or id(c) in log_cells or re.search("[A-Za-z0-9]{2}", c["print"]) and not scrap:
            continue
        column = "" if c["beside"] and c["left"].rstrip(" .").endswith(":") else c["above"] or c["head"]
        column = below or column
        if not column and not c["left"]:
            continue                                                   # no printed heading: not a field
        w, h = c["box"][2] - c["box"][0], c["box"][3] - c["box"][1]
        if w < 25 or h < 9:
            continue
        if _piece(pg, c) or _no_field(pg, c) or _numbered(pg, c) or _heading_row(pg, c):
            continue
        if c["only_adi"] and not c["struck"] and not _framed(pg, c):
            continue                                                   # only ADI has this box, and no lines are printed around it: not a field
        if not c["struck"] and SIGN.search(column) and _not_to_sign(pg, c):
            continue
        if not c["struck"] and not SIGN.search(column) and pg.get("pdf"):          # P8: is it really a field left empty? (places to sign: P2 has its own checks)
            pg["shades"] = pg.get("shades") or blanks.shades(pg["pdf"], pg["r"])
            if blanks.why_not(pg, c, column, pg["shades"]):
                continue
        name = merge.row_name(pg["cells"], c)
        out.append({"kind": "cell", "table": c["section"], "label": "", "row": name, "row_no": None, "column": column[:60], "decision": "struck" if c["struck"] else "blank",
                    "bbox": c["box"], "box_from": "ocr+lines"})
    for s in pg["read"].get("S", []):
        if s["signed"].lower().startswith("n") and SIGN.search(s["label"]):
            out.append({"kind": "sign", "table": "", "label": s["label"], "row": "", "column": "", "decision": "check", "bbox": merge.words_box(pg, s["label"]) or None})
    return out


def tables(pg):
    """Tables of the page that are struck off as a whole (strike map of the rules)."""
    out = []
    for t in {c["table"] for c in pg["cells"]}:
        cells = [c for c in pg["cells"] if c["table"] == t]
        fill = [c for c in cells if c["n"] is not None or not c["ink"] and not c["grey"]]
        b = [c["box"] for c in cells]
        out.append({"title": cells[0]["section"], "struck_off": len(fill) >= 2 and all(c["struck"] or c["na"] for c in fill), "struck_columns": [], "struck_rows": [], "strike": "",
                    "bbox": [min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)]})
    return out
