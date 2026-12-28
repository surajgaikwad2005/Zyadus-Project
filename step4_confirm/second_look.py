"""Step 4: a second, zoomed look at the handwritten cells of a page. Two sizes:

small (every page, before the rules): only point 3, and only when OpenCV sees a line through a value. Mostly 0 or 1 call.
deep  (only pages where the rules found an error, and pages other pages are compared with): points 1 - 3.

1. All handwritten values are read again from enlarged cut-outs, one call per page. Qwen is not told the first reading.
2. Only where the readings of a number or date differ: that cell alone once more. Two equal readings = sure, day / month / year are
   voted one by one. No agreement = "check by hand", never a finding.
3. Corrections: OpenCV picks numbers and dates with a short line through them (crossed.py). One question for all of them together picks the
   likely ones, a cell with two values is always one. Then two different questions about that one
   cut-out must both say "crossed out", a third one must see the line go through the value, not under a signature. In a group of cut-outs Qwen misses corrections or invents them (tested)."""
import hashlib
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from step1_page.render import page_image
from step2_read import plan as planner
from step2_read.clean import DATE, SIGN, norm
from step2_read.images import _jpg
from step2_read.outcome import meaning
from step4_confirm.crossed import crossed_out

VERSION = "14"
PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "confirm"
DPI, TILE, WIDTH, PER_PICTURE = 300, 130, 1500, 24
TOGETHER = 10                                                # cut-outs in one 'crossed out?' question (tested: 5 finds no more)


def same(v):
    """One form for comparing: s 21/06/2024 = 21-06-24, 28.80 stays 28.80, = 104.278 Kg = 104.278."""
    v = re.sub(r"^s\s+(?=\d)", "", str(v).strip())
    d = DATE.search(v)
    if d and len(norm(re.sub(DATE, "", v))) <= 5 and not re.search(r"\d", re.sub(DATE, "", v)):
        a = re.split(r"\D+", d.group(0).replace(" ", ""))
        return f"{int(a[0]):02d}/{int(a[1]):02d}/{a[2][-2:]}"
    clock = re.match(r"(\d{1,2})\s*:\s*(\d{2})(?!\d)", v)    # 06:31 Hours = 06:31Hrs; the badly read unit does not count
    if clock:
        return f"{int(clock.group(1)):02d}:{clock.group(2)}"
    v = re.sub(r"(?i)\s*(hours|hour|hrs|hr|kgs?|%?\s*w/w)\.?\s*$", "", v.lstrip("= "))
    return re.sub(r"[\s,]", "", v).lower()


def _frame(im, c, pad_x, pad_y, full_row=False):
    """Cut-out around a cell, the cell itself in a thin red frame just outside its border."""
    h, w = im.shape[:2]
    x0, y0, x1, y1 = c[0] * w / 1000, c[1] * h / 1000, c[2] * w / 1000, c[3] * h / 1000
    a, b = (0, w) if full_row else (max(0, int(x0 - pad_x * w / 1000)), min(w, int(x1 + pad_x * w / 1000)))
    t, u = max(0, int(y0 - pad_y * h / 1000)), min(h, int(y1 + pad_y * h / 1000))
    out = im[t:u, a:b].copy()
    cv2.rectangle(out, (int(x0) - a - 2, int(y0) - t - 2), (int(x1) - a + 2, int(y1) - t + 2), (230, 0, 0), 2)
    return out


def _tile(cut, n, height, widest):
    f = min(height / cut.shape[0], widest / cut.shape[1])
    cut = cv2.resize(cut, None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
    out = np.full((cut.shape[0] + 8, cut.shape[1] + 62, 3), 255, np.uint8)
    out[4:4 + cut.shape[0], 54:54 + cut.shape[1]] = cut
    cv2.putText(out, str(n), (4, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (230, 0, 0), 2, cv2.LINE_AA)
    return out


def _sheet(tiles):
    """Tiles side by side, row after row, on white."""
    rows, row, x = [], [], 0
    for t in tiles:
        if row and x + t.shape[1] > WIDTH:
            rows.append(row)
            row, x = [], 0
        row.append(t)
        x += t.shape[1]
    rows.append(row)
    out = []
    for row in rows:
        line = np.full((max(t.shape[0] for t in row), WIDTH, 3), 255, np.uint8)
        x = 0
        for t in row:
            line[:t.shape[0], x:x + t.shape[1]] = t[:, :WIDTH - x]
            x += t.shape[1]
        out.append(line)
    return np.vstack(out)


def _lines(answer, wanted):
    out = {}
    for line in answer.splitlines():
        v = [x.strip() for x in line.strip().strip("`").split("|")]
        while v[0].isdigit() and str(int(v[0]) + 1) in v[2:]:            # several answers in one line: "1|Nitin|2|Ram|3|CP"
            k = v.index(str(int(v[0]) + 1), 2)
            if int(v[0]) in wanted:
                out[int(v[0])] = " ".join(x for x in v[1:k] if x)
            v = v[k:]
        if v[0].isdigit() and int(v[0]) in wanted and len(v) > 1:
            out[int(v[0])] = " ".join(x for x in v[1:] if x)        # "Name|05/11/31": the date must not get lost
    return out


def _date(v):
    s = same(v)
    return s.split("/") if re.fullmatch(r"\d\d/\d\d/\d\d", s) else None


def vote(readings, year, sign=False):
    """Readings of one cell -> (value, sure). sign = a signature cell: only its date counts, "s" = signed without a date. year = the page's usual year (two digits): it decides between two readings of a year."""
    if any(SIGN.search(v) and len(v) > 12 for v in readings[1:]):          # only the printed heading is there
        return "-", True
    dates = [d for d in map(_date, readings) if d]
    if sign and len(readings) >= 2 and not any(DATE.search(v) for v in readings[1:]):
        first, short = _date(readings[0]), [m.groups() for v in readings[1:] if (m := re.search(r"\b(\d{1,2})\s*/\s*(\d{1,2})(?!\d)", v))]
        if first and year and first[2] == year and any((int(d), int(m)) == (int(first[0]), int(first[1])) for d, m in short):
            return readings[0], True                                        # only the year is cut off, and it is the year of the page
        # the close-ups show no full date: the first date came from a neighbour cell, or it is written too badly
        return ("s", True) if not any(re.search(r"\d\s*/", v) for v in readings[1:]) else (readings[0], False)
    if len(dates) >= 2:
        parts, sure = [], True
        for k in range(3):
            seen = Counter(d[k] for d in dates).most_common()
            if k == 2 and year in dict(seen):
                parts.append(year)
                continue
            sure &= len(seen) == 1 or seen[0][1] >= 2 and seen[0][1] > seen[1][1]
            parts.append(seen[0][0])
        return "/".join(parts), bool(sure)
    seen = Counter(same(v) for v in readings).most_common()
    return next(v for v in readings if same(v) == seen[0][0]), seen[0][1] >= 2


def _note(answer):
    """"WE|y|21/06/24|n" -> the note of a correction; anything else = no note found."""
    for line in answer.splitlines():
        v = [x.strip() for x in line.split("|")]
        if len(v) >= 4 and v[1].lower()[:1] in ("y", "n"):
            return {"signed": v[1].lower()[0], "reason": v[0], "date": v[2], "asterisk": v[3].lower()[:1]}
    return {"signed": "n", "reason": "-", "date": "-", "asterisk": "-"}


def two_values(readings):
    """Two numbers in one cell, as in "0.54 1.08" or "0.450.9"."""
    return any(re.search(r"\d+\.\d+\.\d|^\s*-?\d+(\.\d+)?\s+-?\d+(\.\d+)?\b", v) and not re.search(r"[/:]", v) for v in readings)


def no_date(r, read):
    """Numbers of the cells that ask for a sign and a date where only a sign was read."""
    names = planner.cell_names(r)
    return [n["cell"] for n in read.get("N", []) if n["cell"] and n["cell"] <= len(names) and re.fullmatch(r"\W*s\W*", n["value"]) and
            any(re.search(r"(?i)\bby\b|\bsign\b", x) and not re.search("(?i)specimen", x) for x in names[n["cell"] - 1])]


def _likely(qwen, cut, suspects, sure, text):
    """The suspects of OpenCV in one question per 10 cut-outs -> those with a crossed-out value. sure = two values in the cell: no question needed."""
    ask, out, calls = [n for n in suspects if n not in sure], set(sure), 0
    for i in range(0, len(ask), TOGETHER):
        part = ask[i:i + TOGETHER]
        sheet = _jpg(_sheet([_tile(cut(n), n, 170, 1000) for n in part]))
        answer = _lines(qwen.ask([sheet], text.replace("{numbers}", ", ".join(map(str, part))), 40 * len(part) + 50)[0], set(part))
        out |= {n for n, v in answer.items() if v.lower().startswith("yes")}
        calls += 1
    return [n for n in suspects if n in out], calls


def one_page(qwen, pdf, r, read, drawing, pool, deep=True, picked=None):
    """r = step 1 result, read = cleaned step 2 answer of the page -> {"cells": {n: ...}, "changes": [...], "calls", "seconds"}
    deep = False: only the cells with a line through the value. picked = the answer of that small look, not asked again."""
    t = time.time()
    dateless = no_date(r, read)
    first = {n["cell"]: n for n in read.get("N", []) if norm(n["value"]) not in ("", "x", "v", "na", "nil", "s") or n["cell"] in dateless}
    if not first:
        return {"cells": {}, "changes": [], "calls": 0, "seconds": 0}
    with drawing:
        im = np.ascontiguousarray(np.rot90(page_image(str(pdf), r["page"], DPI), r["turn"]))
    h, w = im.shape[:2]
    text = lambda name: (PROMPTS / f"{name}.txt").read_text(encoding="utf-8")
    cut = lambda n: _frame(im, first[n]["box"], 8, 7)
    tall = lambda n: (first[n]["box"][3] - first[n]["box"][1]) * h > 1.2 * (first[n]["box"][2] - first[n]["box"][0]) * w
    answer = ""
    if deep:
        tiles = [_tile(cut(n), n, 3 * TILE if tall(n) else TILE, 700) for n in first]
        sheets = [_jpg(_sheet(tiles[i:i + PER_PICTURE])) for i in range(0, len(tiles), PER_PICTURE)]
        answer, _, _ = qwen.ask(sheets, text("cells").replace("{numbers}", ", ".join(map(str, first))), 3000)
    second = {n: v for n, v in _lines(answer, first).items() if norm(v)}
    single = {}

    def alone(n):
        if n not in single:
            single[n] = _jpg(_tile(cut(n), n, 2 * TILE, 1200))
        return single[n]

    years = Counter(d[2] for d in (_date(x) for x in [v["value"] for v in first.values()] + list(second.values())) if d)
    year = years.most_common(1)[0][0] if years else ""
    readings = {n: [first[n]["value"]] + ([second[n]] if n in second else []) for n in first}
    names = dict(zip((tuple(c) for c in planner.written_cells(r)), planner.cell_names(r)))
    is_sign = lambda n: bool(re.match(r"s\b", first[n]["value"]) or DATE.search(first[n]["value"]) and
                             (any(SIGN.search(x) for x in names.get(tuple(first[n]["box"]), ())) or
                              re.search("[A-Za-z]", DATE.sub("", first[n]["value"]))))       # a name and a date = a signature
    digits = lambda n: any(re.search(r"\d", v) for v in readings[n])
    differ = [] if not deep else [n for n in first if digits(n) and len({same(v) for v in readings[n]}) != 1 or digits(n) and n not in second]
    differ += [n for n in first if n not in differ and {meaning(v) for v in readings[n]} >= {"satisfactory", "not_satisfactory"}]     # P16: once more
    plain = lambda n: _jpg(_tile(cut(n), "", 2 * TILE, 1200))                # no number beside it: Qwen would read it as part of the value
    third = {n: pool.submit(qwen.ask, [plain(n)], text("one_value"), 60) for n in differ}

    def inside(b):
        return im[int(b[1] * h / 1000) + 7:int(b[3] * h / 1000) - 5, int(b[0] * w / 1000) + 8:int(b[2] * w / 1000) - 6].copy()
    # signature cells stay out: the line under a signature looks like a crossed-out value (tested: only false alarms)
    suspects = [n for n in first if digits(n) and not is_sign(n) and not tall(n) and min(inside(first[n]["box"]).shape[:2]) > 20 and (two_values(readings[n]) or crossed_out(inside(first[n]["box"])) >= 28)]
    double = [n for n in suspects if two_values(readings[n])]
    picked, asked_together = (picked + [n for n in double if n not in picked], 0) if picked is not None else _likely(qwen, cut, suspects, double, text("crossed_many"))

    def crossed(n):                                          # the second question only after a "yes"
        a = qwen.ask([alone(n)], text("crossed").replace("{numbers}", str(n)), 60)[0]
        first_line = [x.strip() for x in (a.strip().splitlines() or [""])[0].split("|")] + [""] * 4
        yes = first_line[1].lower().startswith("yes") and norm(first_line[2])
        return first_line, qwen.ask([alone(n)], text("copy_all").replace("{numbers}", str(n)), 60)[0] if yes else None
    asked = {n: pool.submit(crossed, n) for n in picked if n in suspects}
    for n, f in third.items():
        v = f.result()[0].strip().splitlines()
        v = " ".join(v)
        d = DATE.search(v) if is_sign(n) else None
        if norm(v):
            readings[n].append(d.group(0) if d else v.strip())
    cells = {}
    for n in first:
        value, sure = vote(readings[n], year, is_sign(n))
        cells[n] = {"value": value, "sure": sure, "readings": readings[n], "box": first[n]["box"]}
    changes, calls = [], int(deep) + asked_together + len(third) + len(asked)
    for n, f in asked.items():
        a, b = f.result()
        if b is None:
            continue
        calls += 1
        copied = (b.strip().splitlines() or [""])[0].split("|", 1)[-1]
        crossed = "".join(re.findall(r"\[([^\]]*)\]", copied))
        if not a[1].lower().startswith("yes") or not norm(crossed) or not (norm(a[2]) in norm(crossed) or norm(crossed) in norm(a[2] + a[3])) or not norm(a[2]):
            continue
        # a line under a signature is no correction: two more questions about the line itself (tested wording, do not change it lightly)
        through = [qwen.ask([plain(n)], text(q), 40)[0].strip().lower().startswith("yes") for q in ("line_through", "line_through_front")]
        calls += 2
        # a small old value stuck to the new one, "[13]21/06/24": without the crossed-out part exactly the valid value is left -> by hand
        rest = re.sub(r"\[[^\]]*\]", "", copied)
        if not any(through) and not (norm(rest) and same(rest) == same(cells[n]["value"])):
            continue
        old = a[2]
        if norm(a[3]) == norm(cells[n]["value"]) == norm(copied):             # nothing but the value itself is there: no old value
            continue
        if _date(cells[n]["value"]) and len(re.sub(r"\D", "", old)) >= 4:      # "24061" for 21/06/24: the date itself read badly, no old value
            continue
        # the valid value can also stand just below or above the cell; sure = a second question or an earlier reading says the same
        box, before = first[n]["box"], dict(cells[n])
        near = _jpg(_tile(_frame(im, box, 12, 24), "", 420, 1300))
        new = (qwen.ask([near], text("new_value").replace("{old}", old), 40)[0].strip().splitlines() or ["?"])[0].strip()
        rows = [x.strip() for x in qwen.ask([near], text("new_value_list"), 120)[0].splitlines()]
        listed = [x.split("|")[0].strip() for x in rows if x.lower().endswith("|valid")]
        gone = [norm(x.split("|")[0]) for x in rows if x.lower().endswith("|crossed")]
        alone_valid = [v for v in listed if re.fullmatch(r"\W*\d+(?:\.\d+)?\W*", v)]
        # "60 50" both crossed out, 46 below: the 50 is an old value too. The one value without a line counts, when an earlier look saw it as well
        if norm(new) and any(norm(new) in g and norm(old) in g and g != norm(old) for g in ["".join(gone), *gone]) and len(alone_valid) == 1 == len(listed) and \
                any(same(alone_valid[0]) in {same(p) for p in v.split()} for v in readings[n]):
            new = alone_valid[0]
            readings[n].append(new)
        same_as_old = same(new) == same(old) or norm(new).startswith(norm(old)) and re.match(r"\W*\d+\D*$", new) is not None
        good = bool(norm(new)) and (not re.search(r"\d", old) or bool(re.search(r"\d", new)))
        if good:
            sure = not same_as_old and same(new) in {same(v) for v in listed + readings[n]}
            cells[n].update(value=new, sure=sure)
        else:
            cells[n]["sure"] = False
        # who signed it and why: the row and the whole page (a * can point to a note at the bottom); then the page alone, to be checked by hand
        row = _jpg(_tile(_frame(im, box, 0, 30, full_row=True), "", 420, 1700))
        whole = _frame(im, box, 1000, 1000)
        f = 1500 / max(whole.shape[:2])
        whole = _jpg(cv2.resize(whole, None, fx=f, fy=f, interpolation=cv2.INTER_AREA))
        note, by_hand = _note(qwen.ask([row, whole], "Picture 1 = the row of the form, picture 2 = the whole page.\n" + text("changes"), 90)[0]), False
        calls += 3
        if note["signed"] != "y":                            # "no signed note" is a finding: only when 2 more looks see none either
            x, y0, y1 = int(box[0] * w / 1000), int(max(0, box[1] - 50) * h / 1000), int(min(1000, box[3] + 50) * h / 1000)
            to_margin = _jpg(_tile(_frame(im, box, 1000, 1000)[y0:y1, x:], "", 600, 1500))
            calls += 2
            for pic in (whole, to_margin):
                other = _note(qwen.ask([pic], text("changes"), 90)[0])
                if other["signed"] == "y" and re.search("[A-Za-z]{2}", DATE.sub("", other["reason"])):
                    note, by_hand = other, True
                    break
        if not through[0]:
            # no line seen through the value: only a written note (WE, CE, WR ...) or a * still makes it a possible correction.
            # Otherwise it is a normal entry, mostly a signature. The value read before stays as it was.
            cells[n] = before
            code = re.search("[A-Za-z]{2}", DATE.sub("", note["reason"]))
            if not (note["signed"] == "y" and code or note["asterisk"] == "y"):
                continue
        changes.append({"cell": n, "sure": through[0], "old": old, "new": cells[n]["value"], "new_sure": cells[n]["sure"], **note, "note_by_hand": by_hand,
                        "answers": [a[1:4], copied], "box": box})
    if not deep:                                             # the other values were read only once: the first reading stays
        cells = {c["cell"]: cells[c["cell"]] for c in changes}
    return {"cells": cells, "changes": changes, "suspects": suspects, "picked": picked, "calls": calls, "seconds": round(time.time() - t, 1)}


def run(pdf, step1, step2, cache_dir, again=False, at_once=8, progress=print, deep=True, small=None):
    """step2 = {page: result of step2_read.run} -> {page: second look}. Saved in step4.json, the small look in step4_small.json.
    small = {page: result of the small look}: what is crossed out is not asked again."""
    from step2_read.run import Qwen
    file = Path(cache_dir) / ("step4.json" if deep else "step4_small.json")
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    prompts = "".join((PROMPTS / f"{n}.txt").read_text(encoding="utf-8") for n in ("cells", "one_value", "crossed", "crossed_many", "copy_all", "changes", "new_value", "new_value_list", "line_through", "line_through_front"))
    full = [p for p, r in step2.items() if r["mode"] == "full" and r.get("read")]
    extra = {p: "".join(f"|{n}" for n in no_date(step1[p], step2[p]["read"])) for p in full}
    key = lambda p: hashlib.sha1(f"{VERSION}|{prompts}|{step2[p]['answer']}{extra[p]}".encode()).hexdigest()[:12]
    todo = [p for p in full if again or saved.get(str(p), {}).get("key") != key(p)]
    if todo:
        qwen, lock, drawing, t = Qwen(), threading.Lock(), threading.Lock(), time.time()

        def one(p):
            try:
                res = {"key": key(p), **one_page(qwen, pdf, step1[p], step2[p]["read"], drawing, single, deep, (small or {}).get(p, {}).get("picked"))}
            except Exception as e:                           # not saved: asked again next time
                return p, {"cells": {}, "changes": [], "calls": 0, "seconds": 0, "error": f"{type(e).__name__}: {e}"[:200]}
            with lock:
                saved[str(p)] = res
                file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
            return p, res
        progress(f"Step 4: second look at {len(todo)} page(s) ...")
        with ThreadPoolExecutor(8) as single, ThreadPoolExecutor(at_once) as pool:
            fresh = dict(pool.map(one, todo))
        progress(f"Step 4: done in {time.time() - t:.0f}s")
    else:
        fresh = {}
    return {p: json.loads(json.dumps(fresh.get(p) or saved[str(p)])) for p in full}
