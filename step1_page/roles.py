"""What every table cell is for, from what steps before it found (no LLM, no picture).

role:  title    the title block of the form (company, annexure no., version, page)
       heading  printed, says what the cells below it hold - or a section line over the whole table
       label    printed text to read, nothing to fill in
       entry    to be filled in: empty, written in, or with only a unit / a place holder ("%", "__:__") printed
       choice   printed choices to tick or circle ("Yes / No", "Complies / Does not comply")
       both     label and room to write in one cell ("Batch No.: ____")
       grey     shaded and empty: not to be filled in
       none     a gap between tables, too small to write in
state: filled | blank | struck | "" (nothing to fill in)
sure:  False = the signs do not agree; Qwen decides in the call that reads the page. An empty cell is never called blank with a doubt open."""
import re

UNIT = re.compile(r"(?i)^\W*(%|°\s*c?|kgs?|gms?|g|mg|ml|l|ltrs?|nos?|rpm|kp|mm|hrs?|hours?|mins?|minutes|bar|pascal|pa|am|pm|to|tablets?|w/w)?\W*$")
PLACE = re.compile(r"[_.…\-]{4,}|_\s*[:/]\s*_")                 # ____ or .... or __:__
CHOICE = re.compile(r"(?i)\b(yes|no|n\.?a|ok|complies|comply|pass|fail|done|satisfactory|applicable|accept|reject|found)\b")
TITLE = re.compile(r"(?i)annexure\s*(no|title)|version\s*no|batch\s+(manufacturing|packing)\s+record|\b[BM]MR\s*no|\bpage\s+\d+\s+of")

NOTES = re.compile(r"(?i)remark|comment|conclusion|reason|observ|note|name|batch|date|sign|\bid\b|no\.")
NUMBER = re.compile(r"^\W*\d{1,2}(\.\d{1,2}){0,2}\W*$")


def _mid(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _words_in(cells, words):
    """The words of every cell, a word belongs to the smallest cell around it."""
    out = [[] for _ in cells]
    for q in words:
        x, y = _mid(q[1])
        around = [i for i, c in enumerate(cells) if c[0] <= x <= c[2] and c[1] <= y <= c[3]]
        if around:
            out[min(around, key=lambda i: (cells[i][2] - cells[i][0]) * (cells[i][3] - cells[i][1]))].append(q)
    return out


def _over(a, b, k):
    """How much of the narrower of two cells lies beside the other one, along x (k = 0) or y (k = 1)."""
    return (min(a[k + 2], b[k + 2]) - max(a[k], b[k])) / max(1e-6, min(a[k + 2] - a[k], b[k + 2] - b[k]))


def roles(cells, info, words, hand, written, circled, look):
    """-> [{"role", "state", "sure", "why", "under": numbers of the headings above it, "beside": number of its label or None}].
    info = join_cells + "grey" and "covered"; words / hand = printed / handwritten words (text, box, conf); written = numbers of cells with
    handwriting; circled = [{"box"}]; look = [[has ink, ..]] of find_ink.look_at."""
    n = len(cells)
    printed, pen = _words_in(cells, words), _words_in(cells, hand)
    text = [" ".join(t for t, _, _ in q) for q in printed]
    ring = [any(c[0] <= _mid(o["box"])[0] <= c[2] and c[1] <= _mid(o["box"])[1] <= c[3] for o in circled) for c in cells]
    read = [any(re.search(r"\w", t) for t, _, _ in pen[i]) for i in range(n)]                # ADI read handwriting; "wrote" also counts ink only OpenCV saw
    wrote = [i in written or read[i] for i in range(n)]
    places = [bool(PLACE.search(t)) for t in text]
    plain = [not UNIT.match(re.sub(r"[_.…:/\-\s]+", " ", t)) for t in text]          # real print, not only a unit or a place holder
    tables = {}
    for i, q in enumerate(info):
        tables.setdefault(q["table"], []).append(i)
    out = [None] * n
    put = lambda i, role, state="", sure=True, why="": out.__setitem__(i, {"role": role, "state": state, "sure": bool(sure), "why": why, "under": [], "beside": None})
    for mine in tables.values():
        width = max(cells[i][2] for i in mine) - min(cells[i][0] for i in mine)
        first = min(cells[i][1] for i in mine)
        title = first < 230 and (len(mine) <= 16 and any(TITLE.search(text[i]) for i in mine))
        last = max((cells[i][3] for i in mine if TITLE.search(text[i])), default=0) if title else 0
        same_row = {i: [j for j in mine if j != i and _over(cells[i], cells[j], 1) > 0.6] for i in mine}
        below = {i: [j for j in mine if cells[j][1] >= cells[i][3] - 3 and _over(cells[i], cells[j], 0) > 0.6] for i in mine}
        for i in mine:
            c, q = cells[i], info[i]
            cover, grey = q.get("covered", ""), q.get("grey", "white")
            ink = look[i][0] and not look[i][2]
            if title and _mid(c)[1] <= last:
                put(i, "title", why="title block")
            elif min(c[2] - c[0], c[3] - c[1]) < 7 and not wrote[i]:
                put(i, "none", why="too small")
            elif not plain[i]:                              # nothing printed, or only a unit / a place holder
                if cover == "covered":
                    put(i, "entry", "struck", why="NA line")
                elif not wrote[i] and text[i] and not places[i] and re.search(r"[A-Za-z%]", text[i]) and any(not text[j] and cells[j][0] >= c[2] - 5 for j in same_row[i]):
                    put(i, "label", why="unit of the cell beside it")
                elif wrote[i]:
                    put(i, "entry", "filled", cover != "?" and (read[i] or not text[i]), "written" + (", NA line near" if cover else ""))
                elif cover == "?":
                    put(i, "entry", "struck", False, "at the end of an NA line")
                elif grey == "grey" and not places[i]:
                    put(i, "grey", why="shaded")
                elif ink and not text[i]:
                    put(i, "entry", "filled", False, "ink, nothing read")
                else:
                    put(i, "entry", "blank", grey == "white", "empty" if grey == "white" else "empty, perhaps shaded")
            else:
                t, same = text[i], sum(text[j] == text[i] for j in mine)
                parts = re.split(r"\s*/\s*", t)
                choices = len(t) <= 60 and len(parts) >= 2 and sum(bool(CHOICE.search(p)) for p in parts) >= 2
                asked = any(not text[j] and 0 <= cells[j][0] - c[2] <= 12 for j in same_row[i])          # the answer goes into the next cell
                if choices and not (asked and not ring[i] and not wrote[i]) and (same >= 2 or ring[i] or wrote[i]) and not (q["head"] and same < 2):
                    done = ring[i] or wrote[i]
                    put(i, "choice", "struck" if cover == "covered" else "filled" if done else "blank", done or cover == "covered" or not ink, "printed choices")
                    if not done and cover != "covered":     # a tick over the print cannot be told from the print here
                        out[i]["sure"] = False
                elif read[i] or places[i] or wrote[i] and t.rstrip().endswith(":") or ring[i] and "/" in t:
                    room = places[i] or t.rstrip().endswith(":")
                    if cover == "covered" and not wrote[i]:
                        put(i, "both", "struck", why="NA line")
                    elif wrote[i] or ring[i]:
                        put(i, "both", "filled", room or cover != "covered", "print and handwriting")
                    else:
                        put(i, "both", "blank", False, "print with a place holder")
                elif c[2] - c[0] >= 0.8 * width and len(t) <= 60 and not NOTES.search(t) and t.rstrip().endswith(":"):
                    put(i, "heading", why="section line")
                elif wrote[i] and ":" in t and NOTES.search(t):
                    put(i, "both", "filled", False, "label and ink, not read as handwriting")
                elif wrote[i]:
                    put(i, "label", "", False, "print, perhaps with a pen mark")
                elif t.rstrip().endswith((":", ":-")) and not any(not plain[j] and cells[j][0] >= c[2] - 5 for j in same_row[i]):
                    room = c[2] - max(b[2] for _, b, _ in printed[i]) >= 0.35 * (c[2] - c[0])       # "Remarks:" and no cell right of it
                    put(i, "both" if room else "label", ("struck" if cover == "covered" else "blank") if room else "", not room or cover == "covered", "ends with a colon")
                else:
                    put(i, "label", why="printed")
        # headings: a row that is (nearly) all print, and in the columns below it cells to fill in, other text or lower headings
        fill = ("entry", "choice", "both", "grey")
        for i in mine:
            below[i].sort(key=lambda j: cells[j][1])
        for _ in range(3):                                  # headings over headings: from the lowest row up
            for i in sorted(mine, key=lambda i: -cells[i][1]):
                c = cells[i]
                if out[i]["role"] in ("title", "heading", "none", "grey") or not text[i] or places[i] or text[i].rstrip().endswith(":") or NUMBER.match(text[i]):
                    continue
                if out[i]["role"] == "label" and not wrote[i] and c[2] - c[0] >= 0.85 * width and len(mine) > 2:
                    out[i].update(role="heading", sure=True, why="over the whole table")
                    continue
                row = [j for j in same_row[i] if out[j]["role"] not in ("grey", "none")] + [i]
                print_ = [j for j in row if text[j] and not places[j] and not text[j].rstrip().endswith(":") and not NUMBER.match(text[j]) and out[j]["role"] != "choice"]
                if len(row) < 2 or len(print_) < 2 or sum(plain[j] for j in print_) < 0.6 * len(print_) or not plain[i] and read[i] or len(print_) < 0.7 * len(row) or sum(read[j] for j in print_) > 0.3 * len(print_):
                    continue
                next_ = [below[j][0] for j in print_ if below[j]]
                over = [j for j in next_ if out[j]["role"] in fill or out[j]["role"] == "heading"]
                top = c[1] <= first + 5 or any(out[j]["role"] in ("title", "both") for j in mine if abs(cells[j][3] - c[1]) <= 6)
                if len(next_) >= 0.5 * len(print_) and (len(over) >= 0.6 * len(next_) or top and len(row) >= 3 and over):
                    out[i].update(role="heading", state="", sure=True, why="printed row over the cells of its columns")
        for i in mine:                                      # empty cells that belong to nothing
            c = cells[i]
            if out[i]["role"] == "entry" and not wrote[i] and not text[i]:
                heads = [j for j in same_row[i] if out[j]["role"] == "heading"]
                above = next((j for j in mine if abs(cells[j][3] - c[1]) <= 6 and _over(c, cells[j], 0) > 0.8), None)
                covers = sum(cells[j][1] >= c[1] - 3 and cells[j][3] <= c[3] + 3 and cells[j][0] >= c[2] - 5 and out[j]["role"] == "label" for j in mine)
                if len(heads) >= 2 and len(heads) >= 0.7 * len(same_row[i]) or heads and len(heads) == len(same_row[i]):
                    out[i].update(role="none", state="", sure=True, why="empty corner of the heading")
                elif above is not None and not any(cells[j][2] <= c[0] + 3 for j in same_row[i]) and covers >= 2 and (NUMBER.match(text[above]) or out[above]["role"] == "none"):
                    out[i].update(role="none", state="", sure=True, why="goes on from the number above")
        # which heading and which label belong to a cell
        for i in mine:
            if out[i]["role"] not in ("entry", "choice", "both", "grey"):
                continue
            over = sorted((j for j in mine if out[j]["role"] == "heading" and cells[j][3] <= cells[i][1] + 5 and _over(cells[i], cells[j], 0) > 0.6 and cells[j][2] - cells[j][0] < 0.85 * width),
                          key=lambda j: -cells[j][3])
            out[i]["under"] = [j for j in over if cells[j][3] >= cells[over[0]][1] - 45][:3]           # the nearest one and the one above it
            left = [j for j in same_row[i] if out[j]["role"] in ("label", "heading") and cells[j][2] <= cells[i][0] + 5]
            words_left = [j for j in left if re.search(r"[A-Za-z]{2}", text[j])] or left
            out[i]["beside"] = max(words_left, key=lambda j: cells[j][2], default=None)
            if out[i]["role"] == "entry" and out[i]["state"] == "blank" and out[i]["sure"]:
                if not out[i]["under"] and out[i]["beside"] is None:
                    out[i].update(sure=False, why="empty, no heading and no label")
                elif out[min(same_row[i] + [i], key=lambda j: cells[j][0])]["state"] == "blank" and _continued(i, mine, cells, out, same_row):
                    out[i].update(sure=False, why="empty, perhaps the next line of the entry above")
    return out


def _continued(i, mine, cells, out, same_row):
    """The row has writing in some cells but none in its first one, and so have the rows above it up to one that starts with an entry:
    a long entry that goes on over several lines."""
    row = sorted(same_row[i] + [i], key=lambda j: cells[j][0])
    for _ in range(12):
        if out[row[0]]["state"] == "filled":
            return True
        if out[row[0]]["state"] != "blank" or not any(out[j]["state"] == "filled" for j in row):
            return False
        above = [j for j in mine if abs(cells[j][3] - cells[row[0]][1]) <= 6 and _over(cells[row[0]], cells[j], 0) > 0.6]
        if not above:
            return False
        row = sorted(same_row[above[0]] + [above[0]], key=lambda j: cells[j][0])
    return False
