"""P14 - activities in the correct order."""
import re
from datetime import datetime, timedelta

from rules.common import CONFUSABLE, finding, fix_bbox, form, is_bmr_page, items, minutes, norm, parse_date, valid_box


# ---------------------------------------------------------------- P14: sequence of activities (page part + end part)
def end_before_start(start, end, overnight_hours=12):
    """End clock time before start, unless it is an overnight run of at most overnight_hours."""
    a, b = minutes(start), minutes(end)
    return a is not None and b is not None and b < a and (b + 1440 - a) > overnight_hours * 60


def out_of_sequence(when, has_time, prev, prev_has_time, tolerance_min):
    """Step earlier than a previous step: a whole day earlier, or (both with times) the same day more than
    tolerance minutes earlier (parallel activities may overlap a little)."""
    days = (prev.date() - when.date()).days
    if days >= 1:
        return True
    return days == 0 and has_time and prev_has_time and (prev - when).total_seconds() / 60 > tolerance_min


def lot_of(step, name=""):
    """Lot / part of a step ('Lot-A', 'Lot B', 'Lot 1', 'Part-II') - steps are ordered only within the same lot."""
    bare = re.fullmatch(r"(?i)\s*([A-Z]|\d{1,2}|[IVX]{1,4})\s*\.?\s*", str(step.get("lot") or ""))
    if bare:                                            # lot column holds just 'A' / 'B' / '2' / 'II'
        return bare.group(1).upper()
    m = re.search(r"(?i)\b(lot|part|batch\s*part)\s*[-:#]?\s*([A-Z0-9]{1,3})\b", f"{step.get('lot') or ''} {name} {step.get('row') or ''}")
    return m.group(2).upper() if m else ""


def _step_box(s):
    """A step's box for the PDF mark; a box covering most of the page is dropped (mark goes to the reason box)."""
    b = fix_bbox(s.get("bbox"))
    if valid_box(b) and (b[2] - b[0]) * (b[3] - b[1]) > 250000:
        return {**s, "bbox": None}
    return s


def sequence(rec, mem, rule):                                                       # P14
    """Page by page. 1) end not before start on each step; 2) process steps in BMR order are not earlier than the
    latest previous step (day, or same day beyond the tolerance). A date far from the batch dates is a misread:
    not used, not remembered, listed for checking by hand."""
    if rec.get("seq_events") is not None:                  # focused reading ran: per-lot check across pages
        return sequence_events(rec, mem, rule)
    params = rule.get("params") or {}
    tol, night = float(params.get("same_day_tolerance_min", 60)), float(params.get("overnight_hours", 12))
    max_days = int(params.get("max_batch_days", 180))
    out = []
    for s in items(rec, "steps"):
        name = s.get("name") or "step"
        if minutes(s.get("start")) is not None and minutes(s.get("end")) is not None:
            mem.mark(rule["id"])
            if end_before_start(s.get("start"), s.get("end"), night):
                out.append(finding(rule, rec, f"{name}: start {s.get('start')}, end {s.get('end')}", "End before start",
                                   f"End time {s.get('end')} is before start time {s.get('start')}", _step_box(s), verify=True)
                           | {"p14": {"kind": "end", "night": night}})
        d = parse_date(s.get("date"))
        if not d or form(rec).get("page_type") not in ("bmr_step", "dispensing") or not is_bmr_page(rec):
            continue                                    # order only on BMR process pages (attachments are not in order)
        ref = mem.commencement[0] if mem.commencement else (sorted(mem.step_dates)[len(mem.step_dates) // 2]
                                                             if mem.step_dates else None)
        if ref and abs((d - ref).days) > max_days:                                  # e.g. '21/06/42' for 2024
            mem.dropped.append({**finding(rule, rec, f"{name}: date read as {s.get('date')}", "Check by hand",
                                          f"Far from the batch dates (around {ref:%d/%m/%y})", s),
                                "verified": "date probably misread - not used for the sequence check"})
            continue
        a = minutes(s.get("start"))
        when = datetime(d.year, d.month, d.day) if a is None else datetime(d.year, d.month, d.day, a // 60, a % 60)
        if mem.commencement and d < mem.commencement[0] and (mem.commencement[0] - d).days <= max_days:
            mem.mark(rule["id"])                        # no activity before the batch commencement date
            out.append(finding(rule, rec, f"{name} on {d:%d/%m/%y}", "Out of sequence",
                               f"Before the batch commencement date {mem.commencement[0]:%d/%m/%y} "
                               f"(page {mem.commencement[1]})", _step_box(s), verify=True)
                       | {"p14": {"kind": "order", "prev": datetime.combine(mem.commencement[0], datetime.min.time()).isoformat(),
                                  "prev_time": False, "tol": tol}})
        elif (prev_step := mem.lot_steps.get((rec["page_no"], lot_of(s, name)))):   # same page AND same lot only:
            mem.mark(rule["id"])                                        # Lot-A and Lot-B are separate runs
            prev, prev_page, prev_name, prev_time = prev_step
            same_step = norm(prev_name)[:12] == norm(name)[:12]           # same step in another column: parallel part
            night_shift = (a is not None and prev_time and prev.date() == when.date()
                           and prev.hour >= 18 and when.hour < 6)        # 22:00 then 00:14 = after midnight
            # the earlier step has only a date (no time) one digit away from this date (09/04 vs 08/04): a misread
            # handwritten digit, not a sure sequence error -> check by hand
            one_digit = not prev_time and sum(x != y for x, y in zip(f"{prev:%d%m%y}", f"{d:%d%m%y}")) == 1
            if not same_step and not night_shift and one_digit and out_of_sequence(when, a is not None, prev, prev_time, tol):
                mem.dropped.append({**finding(rule, rec, f"{name} on {d:%d/%m/%y}", "Check by hand",
                                              f"'{prev_name}' date {prev:%d/%m/%y} is one digit away", _step_box(s)),
                                    "verified": "the earlier date was probably misread by one digit - check by hand"})
            elif not same_step and not night_shift and out_of_sequence(when, a is not None, prev, prev_time, tol):
                shown = f"{when:%d/%m/%y %H:%M}" if a is not None else f"{d:%d/%m/%y}"
                was = f"{prev:%d/%m/%y %H:%M}" if prev_time else f"{prev:%d/%m/%y}"
                out.append(finding(rule, rec, f"{name} on {shown}", "Out of sequence",
                                   f"Earlier than '{prev_name}' on {was} (page {prev_page}), which comes before it in "
                                   f"the BMR", _step_box(s), verify=True)
                           | {"p14": {"kind": "order", "prev": prev.isoformat(), "prev_time": prev_time, "tol": tol}})
        mem.step_dates.append(d)
        mem.step_seq.append((rec["page_no"], d, name, _step_box(s)))
        mem.page_dates.setdefault(rec["page_no"], set()).update(
            x for x in (parse_date(b.get("date")) for b in items(rec, "sign_boxes")) if x)
        if not mem.last_step or mem.last_step[1] != rec["page_no"] or when > mem.last_step[0]:
            mem.last_step = (when, rec["page_no"], name, a is not None)
        key = (rec["page_no"], lot_of(s, name))
        if key not in mem.lot_steps or when > mem.lot_steps[key][0]:
            mem.lot_steps[key] = (when, rec["page_no"], name, a is not None)
    return out


def sequence_events(rec, mem, rule):
    """P14 with timed steps read page by page: 1) end not before start on each step (here); 2) the order, one timeline per lot, is judged
    after the last page (timelines)."""
    night = float((rule.get("params") or {}).get("overnight_hours", 12))
    out = []
    events = rec.get("seq_events") or []
    for e in _reading_order(events):
        s, t = minutes(e.get("start")), minutes(e.get("end"))
        if s is None and t is None:
            continue
        mem.mark(rule["id"])
        lot = e.get("lot_read") or ("" if e.get("lot_clear", True) and e.get("table") is not None else lot_of({"lot": e.get("lot")}))
        clear = bool(lot) or bool(e.get("lot_clear"))
        name = f"{e.get('step') or e.get('label') or 'step'}" + (f" (Lot-{lot})" if lot else "")
        if name.startswith("step") and e.get("label"):
            name = name.replace("step", e["label"], 1)
        box = {"bbox": e.get("box")}
        if s is not None and t is not None and t < s and s - t < night * 60:        # 22:30 -> 01:10 ran past midnight
            out.append(finding(rule, rec, f"{name}: start {e.get('start')}, end {e.get('end')}", "End before start",
                               f"End time {e.get('end')} is before start time {e.get('start')}", box, verify=True))
        days = [d for d in map(parse_date, e.get("dates") or []) if d]
        if s is None or not days or e.get("time_sure") is False:
            clear = False                                       # no sure date or time: this step is not compared with others
        mem.__dict__.setdefault("timeline", []).append(
            {"page": rec["page_no"], "table": e.get("table"), "lot": lot, "clear": clear, "name": name, "start": s, "end": t, "days": sorted(set(days)), "bmr": is_bmr_page(rec),
             "kind": (norm(e.get("column")), norm(e.get("label"))), "box": box, "text": e.get("start")})
    return out


def _reading_order(events):
    """Top to bottom, and left to right within a table row (the boxes of one row differ a little in height)."""
    rows = []
    for e in sorted(events, key=lambda e: (e.get("box") or [0, 0])[1]):
        y = (e.get("box") or [0, 0])[1]
        if rows and y - rows[-1][0] <= 6:
            rows[-1][1].append(e)
        else:
            rows.append((y, [e]))
    return [e for _, r in rows for e in sorted(r, key=lambda e: (e.get("box") or [0])[0])]


def _starts(e):
    """The moments at which a step can have started: on a date written for it; an evening start may be signed after midnight."""
    out = set()
    for d in e["days"]:
        out.add(datetime(d.year, d.month, d.day) + timedelta(minutes=e["start"]))
    d = e["days"][0]
    if e["start"] >= 18 * 60 or e["end"] is not None and e["end"] < e["start"]:
        out.add(datetime(d.year, d.month, d.day) + timedelta(minutes=e["start"]) - timedelta(days=1))
    return sorted(out)


def _misfits(line):
    """The longest run of steps whose start times go forward is right -> [(step that does not fit, kept step before, kept step after)]."""
    nodes = [(i, w) for i, e in enumerate(line) for w in _starts(e)]
    best, prev = [1] * len(nodes), [-1] * len(nodes)
    for b in range(len(nodes)):
        for a in range(b):
            if nodes[a][0] < nodes[b][0] and nodes[a][1] <= nodes[b][1] and best[a] + 1 > best[b]:
                best[b], prev[b] = best[a] + 1, a
    if not nodes:
        return []
    k = max(range(len(nodes)), key=lambda n: best[n])
    keep = {}
    while k != -1:
        keep[nodes[k][0]] = nodes[k][1]
        k = prev[k]
    out = []
    for i, e in enumerate(line):
        if i not in keep:
            before, after = max((n for n in keep if n < i), default=None), min((n for n in keep if n > i), default=None)
            out.append((e, None if before is None else (line[before], keep[before]), None if after is None else (line[after], keep[after])))
    return out


# a machine is tested and set up before its stage begins: an early start of such a step is right
PREPARATION = re.compile(r"(?i)challenge|\btest(ing)?\b.{0,30}\b(machine|detector|equipment)|\b(machine|equipment)\b.{0,30}\btest|\bsetting\b|set\s*-?\s*up\b|calibrat")


def timelines(mem, rule):
    """One timeline per lot in the printed order of the BMR; steps of the whole batch stand in all of them. Only the step that does not fit is
    reported, not the ones after it. Repeated runs of a batch step (machine stopped and started again) are compared among themselves: the next
    step may begin while they still go on (in-process checks). A form behind the BMR repeats steps of the BMR: its steps are compared among
    themselves, not with the last page of the BMR."""
    events = [e for e in mem.__dict__.get("timeline", []) if e["clear"]]
    forms, events = [e for e in events if not e["bmr"]], [e for e in events if e["bmr"]]
    lines, seen, runs = [], set(), {}
    for e in events:
        key = (e["page"], e["table"], e["kind"])
        e["again"] = not e["lot"] and key in seen
        seen.add(key)
        if not e["lot"]:
            runs.setdefault(key, []).append(e)
    for lot in sorted({e["lot"] for e in events if e["lot"]}) or [""]:
        lines.append([e for e in events if e["lot"] in (lot, "") and not e["again"]])
    lines += [r for r in runs.values() if len(r) > 1]
    lines += [[e for e in forms if (e["page"], e["lot"]) == k] for k in sorted({(e["page"], e["lot"]) for e in forms})]
    out, done = [], set()
    for line in lines:
        for e, before, after in _misfits(line):
            if id(e) in done:
                continue
            done.add(id(e))
            when = _starts(e)[-1]
            near = before if before and when < before[1] else after or before
            if not near:
                continue
            other, moment = near
            early = near is before
            if PREPARATION.search((e if early else other)["name"]):
                continue
            out.append(finding(rule, e["page"], f"{e['name']} starts {when:%d/%m/%y %H:%M}", "Out of sequence",
                               f"Starts {'before' if early else 'after'} '{other['name']}' started at {moment:%d/%m/%y %H:%M} (page {other['page']}), which comes "
                               f"{'before' if early else 'after'} it in the BMR", e["box"], verify=True))
    return out


def _digit_slip_date(a, b):
    """Two dates that differ in exactly one look-alike digit (12/04/23 vs 13/04/23)."""
    x, y = f"{a:%d%m%y}", f"{b:%d%m%y}"
    diff = [(i, j) for i, j in zip(x, y) if i != j]
    return len(diff) == 1 and (diff[0][1] in CONFUSABLE.get(diff[0][0], "") or diff[0][0] in CONFUSABLE.get(diff[0][1], "")
                               or {diff[0][0], diff[0][1]} == {"2", "3"})


def sequence_end(mem, rule):                                                        # P14 (after the last page)
    """Dates across BMR process pages must run in order (08 -> 09 -> 10 ...). The longest run of page dates in order
    is kept; ONLY the pages that do not fit it are flagged (e.g. one page dated 12/04 among pages dated 09-10/04) -
    not every later page."""
    if mem.__dict__.get("timeline"):
        return timelines(mem, rule)
    pages = {}
    for page, d, name, step in mem.step_seq:
        pages.setdefault(page, []).append((d, name, step))
    order = sorted(pages)
    if len(order) < 3:
        return []
    mem.mark(rule["id"])
    day = {p: min(x[0] for x in pages[p]) for p in order}          # the page's (earliest) activity date
    # longest non-decreasing subsequence of page dates (O(n^2) - a BMR has < 200 process pages)
    best, prev = [1] * len(order), [-1] * len(order)
    for i in range(len(order)):
        for j in range(i):
            if day[order[j]] <= day[order[i]] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    k = max(range(len(order)), key=lambda i: best[i])
    keep = set()
    while k != -1:
        keep.add(order[k])
        k = prev[k]
    out = []
    for i, p in enumerate(order):
        if p in keep:
            continue
        before = [day[q] for q in order[:i] if q in keep][-2:]
        after = [day[q] for q in order[i + 1:] if q in keep][:2]
        around = sorted(before + after)
        span = (f"{around[0]:%d/%m/%y}" + (f" - {around[-1]:%d/%m/%y}" if around[-1] != around[0] else "")) if around else "?"
        d, name, step = min(pages[p], key=lambda x: x[0])
        lo, hi = (min(around), max(around)) if around else (None, None)
        others = [x for x in mem.page_dates.get(p, ()) if lo and lo <= x <= hi]
        slip = lo and any(_digit_slip_date(d, x) for x in around)
        if others or slip:                              # e.g. '12/04' read for '13/04' (Checked By on that page: 13/04)
            why = (f"other dates on the page ({', '.join(f'{x:%d/%m/%y}' for x in sorted(others)[:3])}) fit the "
                   f"sequence" if others else "one look-alike digit away from the dates around it")
            mem.dropped.append({**finding(rule, p, f"{name}: date read as {d:%d/%m/%y}", "Check by hand",
                                          f"Out of the date sequence ({span}), but {why} - probably misread", step),
                                "verified": "date probably misread - check by hand"})
            continue
        out.append(finding(rule, p, f"{name} on {d:%d/%m/%y}", "Out of sequence",
                           f"Dated {d:%d/%m/%y}, but the BMR pages before and after it are dated {span}", step,
                           verify=True) | {"p14": {"kind": "page", "around": span}})
    return out
