"""P11 - equipment printout matches the BMR."""
import re
from datetime import datetime

from rules.common import CONFUSABLE, finding, form, is_printout, minutes, norm, number


# ---------------------------------------------------------------- P11: equipment printouts (Python OCR only)
DT_ROW = re.compile(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2}:\d{2})\s*(.*)")
# the same row when OCR lost the colons: "09/04/2023 125536", "12:56 36", "13.07.06"
LOOSE_ROW = re.compile(r"(\d{2}/\d{2}/\d{4})\s+(\d{2})[:.\-\s]?(\d{2})[:.\-\s]?(\d{2})(?!\d)\s*(.*)")
# a row whose date is damaged or missing: "?1:06/2024 12 48 04 15 16 STEP 1 RUNNING", "12 4604 13 16 STEP 1 RUNNING"
NO_DATE_ROW = re.compile(r"(?i)^\W*(\d{2})[:.\-\s]?(\d{2})[:.\-\s]?(\d{2})\s+(\d.*(?:RUN|START|STOP).*)$")
HEADER_WORDS = re.compile(r"(?i)SAP\s*ID|BATCH\s*SIZE|PRINTED|CAPACITY|EXPIRY")


def _dt(d, t):
    try:
        return datetime.strptime(f"{d} {t}", "%d/%m/%Y %H:%M:%S")
    except ValueError:
        return None


def _grab(rx, text):
    m = re.search(rx, text, re.I)
    return m.group(1).strip() if m else None


def parse_printout(text):
    """Machine-printed equipment report -> header fields, data rows, alarms."""
    p = {"kind": "alarm" if re.search(r"(?i)alarm\s*report", text) else "audit" if re.search(r"(?i)audit\s*report", text)
         else "batch",
         "equipment": _grab(r"EQUIPMENT\s*ID\s*[:;=+]?\s*([A-Z0-9][A-Z0-9/\-]{5,})", text),
         "batch_no": _grab(r"BATCH\s*NO\s*[:;=+]?\s*([A-Z0-9]{5,})", text),
         "product": _grab(r"PRODUCT\s*NAME\s*[:;=+]?\s*([^\n]{3,40})", text),
         "set_time": number(_grab(r"STEP\s*1\s*\w*\s*TIME\s*[—\-]?\s*(\d+)", text)),
         "set_speed": number(_grab(r"STEP\s*1\s*\w*\s*RPM\s*[—\-]?\s*(\d+)", text)),
         # set time of every step of the recipe: {step number: minutes}, steps with 0 are not used
         "set_times": {int(n): float(v) for n, v in re.findall(r"(?i)STEP\s*(\d)\s*[A-Z ]*?TIME\s*[—\-]?\s*(\d+)", text) if float(v) > 0},
         "interval": [max(int(x) for x in re.findall(r"(?i)PRINT\s*INTERVAL\W{0,4}(?:\w{1,2}\W{1,3})?(\d+)\s*MIN", text))]
         if re.search(r"(?i)PRINT\s*INTERVAL\W{0,4}(?:\w{1,2}\W{1,3})?(\d+)\s*MIN", text)
         else number(_grab(r"PRINT\s*INTERVAL\s*[—\-]?\s*(\d+)", text)),   # FBD: two blocks (1 / 5 min) -> larger
         "start": None, "end": None, "rows": [], "alarms": []}
    for key, word in (("start", "START"), ("end", "END")):
        m = re.search(rf"{word}\s*TIME\s*[:;+]?\s*(\d{{2}}/\d{{2}}/\d{{4}})\s+(\d{{1,2}}:\d{{2}}:\d{{2}})", text, re.I)
        p[key] = _dt(*m.groups()) if m else None
    p["machine"] = ("blender" if re.search(r"(?i)blender", text) else "fbd" if re.search(r"(?i)fluid\s*bed|\bFBD\b", text)
                    else "rmg" if re.search(r"(?i)mixer\s*granulator|\bRMG\b", text) else "other")
    p["unparsed"] = []                                  # clock times of lines OCR could not read as a full row
    for line in text.splitlines():
        m = DT_ROW.search(line)
        if HEADER_WORDS.search(line) or re.search(r"(?i)(START|END)\s*TIME", line):
            continue
        loose = LOOSE_ROW.search(line) if not m and p["kind"] == "batch" else None
        if loose and _dt(loose.group(1), ":".join(loose.group(2, 3, 4))):
            p["rows"].append({"time": _dt(loose.group(1), ":".join(loose.group(2, 3, 4))), **_row(loose.group(5)), "loose": True})
            continue
        bare = NO_DATE_ROW.search(re.sub(r"^[^A-Za-z]*?/\s?20\d\d\s+", "", line)) if not m and p["kind"] == "batch" else None
        day = next((d for d in re.findall(r"\d{2}/\d{2}/20\d{2}(?=\s+\d{1,2}\W?\d{2})", text)), None) if bare else None
        if day and not p["rows"]:
            before = _dt(day, ":".join(bare.group(1, 2, 3)))
        elif day:
            before = _dt(p["rows"][-1]["time"].strftime("%d/%m/%Y"), ":".join(bare.group(1, 2, 3)))
        if day and before:                              # counts only when it fits its neighbours and the elapsed minutes (_only_sure_rows)
            p["rows"].append({"time": before, **_row(bare.group(4)), "loose": True})
            continue
        if not m:
            t = re.search(r"(\d{1,2})[:.](\d{2})[:.](\d{2})", line)
            if t:
                p["unparsed"].append(int(t.group(1)) * 3600 + int(t.group(2)) * 60 + int(t.group(3)))
            continue
        when, rest = _dt(m.group(1), m.group(2)), m.group(3)
        if not when:
            p["unparsed"].append(sum(int(x) * k for x, k in zip(m.group(2).split(":"), (3600, 60, 1))))
            continue
        if p["kind"] == "alarm":
            state = _grab(r"\b(OUTGOING|INCOMING|ACKNOWLEDGED|ACK\w*|ACTIVE)\b", rest)
            text_ = re.sub(r"(?i)\b(OUTGOING|INCOMING|ACK\w*|ACTIVE)\b.*", "", re.sub(r"^\W*\d+\W*", "", rest)).strip(" |")
            p["alarms"].append({"time": when, "text": text_, "state": state})
        else:
            p["rows"].append({"time": when, **_row(rest)})
    _only_sure_rows(p)
    return p


def _row(rest):
    """"1 16 STEP 1 RUNNING" -> elapsed minutes, speed (the numbers before the first real word) and the status text."""
    tokens = re.findall(r"[A-Za-z]+|\d+(?:\.\d+)?", rest)
    first_word = next((i for i, t in enumerate(tokens) if t.isalpha() and len(t) >= 3), len(tokens))
    nums = [float(t) for t in tokens[:first_word] if not t.isalpha()]
    return {"speed": (nums[1] if len(nums) > 2 else nums[-1]) if nums else None, "elapsed": nums[0] if len(nums) >= 2 else None,
            "status": " ".join(tokens[first_word:])}


def _only_sure_rows(p):
    """A time that OCR gave without its colons counts only when it stands in order between its neighbours and fits the elapsed minutes."""
    rows, keep, begin = p["rows"], [], None
    seconds = lambda t: t.hour * 3600 + t.minute * 60 + t.second
    for i, r in enumerate(rows):
        sure = [x["time"] for x in rows[i + 1:] if not x.get("loose")][:1]
        fits = (not keep or keep[-1]["time"] <= r["time"]) and (not sure or r["time"] <= sure[0]) and \
            (not p["start"] or p["start"] <= r["time"]) and (not p["end"] or r["time"] <= p["end"])
        if "START" in r["status"].upper():
            begin = r["time"] if fits else None
        elif fits and r.get("loose") and begin and r.get("elapsed"):
            fits = abs((r["time"] - begin).total_seconds() / 60 - r["elapsed"]) <= 0.5
        if fits or not r.get("loose"):
            keep.append(r)
        else:
            p["unparsed"].append(seconds(keep[-1]["time"]) + 1 if keep else seconds(r["time"]))       # a line stands here, only its time is misread
    p["rows"] = keep


def _runs(p):
    """The runs of the machine on one printout: START to the next STOP, pieces of the same step ("STEP 2 RUNNING") put together ->
    [{"step", "start", "end", "minutes", "rows"}], or [] when they are not certain: their number must be that of the set times."""
    pieces, now = [], None
    for r in p["rows"]:
        s = r["status"].upper()
        if "START" in s:
            if now:
                return []                                             # a STOP line is missing
            now = {"start": r["time"], "rows": []}
        elif now and "STOP" in s:
            pieces.append({**now, "end": r["time"], "minutes": (r["time"] - now["start"]).total_seconds() / 60})
            now = None
        elif now:
            now["rows"].append(r)
    if now:
        return []
    runs = []
    for q in pieces:
        no = next((int(m.group(1)) for r in q["rows"] if (m := re.search(r"(?i)STEP\s*(\d)", r["status"]))), None)
        q["step"] = no
        if runs and no is not None and runs[-1]["step"] == no:        # stopped and started again within the same step
            runs[-1].update(end=q["end"], minutes=runs[-1]["minutes"] + q["minutes"], rows=runs[-1]["rows"] + q["rows"])
        else:
            runs.append(q)
    steps = sorted(p.get("set_times") or {})
    if not runs or len(steps) != len(runs) or any(q["step"] not in (None, n) for q, n in zip(runs, steps)):
        return []
    for q, n in zip(runs, steps):
        q["step"] = n
    return runs


def same_id(a, b):
    """Equipment IDs equal, tolerating OCR slips such as 'ZBIMC' for 'ZB/MC'."""
    from difflib import SequenceMatcher
    x, y = norm(a), norm(b)
    if not (x and y) or _id_tail(x) != _id_tail(y):        # 2004/001, 2004/004, 2004/007 = different machines
        return False
    return x == y or SequenceMatcher(None, x, y).ratio() >= 0.85


def _id_tail(text):
    """Last 3 digits of an equipment ID (its own number): 'ZB/MC/TAB/2004/007' -> '007'."""
    return re.sub(r"\D", "", str(text or ""))[-3:]


def printout_vs_bmr(rec, mem, rule):                                                # P11 (page part: collect)
    mem.equip_steps += [s for s in rec.get("equip_steps") or [] if isinstance(s, dict)]   # BMR side, stored
    if not is_printout(rec):
        return []
    text = rec["ocr"]["printout_text"]
    p = parse_printout(text)
    p["pages"] = [rec["page_no"]]
    _fill_from_llm(p, form(rec).get("printout") or {})        # Claude's reading fills what OCR missed
    last = mem.printouts[-1] if mem.printouts else None
    if (not p["equipment"] and last and last["kind"] == p["kind"]
            and last["pages"][-1] == rec["page_no"] - 1):                          # page 2 of the same report
        last["rows"] += p["rows"]
        last["alarms"] += p["alarms"]
        last["unparsed"] += p["unparsed"]
        last["pages"].append(rec["page_no"])
    elif p["equipment"] or p["rows"] or p["alarms"]:
        mem.printouts.append(p)
    return []


def _llm_dt(value):
    m = re.search(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2}(?::\d{2})?)", str(value or ""))
    if not m:
        return None
    t = m.group(2) if m.group(2).count(":") == 2 else m.group(2) + ":00"
    return _dt(m.group(1), t)


def _fill_from_llm(p, lp):
    """Printout fields OCR could not read are taken from the page form's printout reading (Claude)."""
    if not isinstance(lp, dict) or not lp:
        return
    lid = str(lp.get("equipment_id") or "").strip()
    if lid and p.get("equipment") and _id_tail(lid) != _id_tail(p["equipment"]):
        p["equipment"] = lid                             # OCR slip in the machine number (001 read as 004)
    for key, src in (("equipment", "equipment_id"), ("batch_no", "batch_no"), ("product", "product")):
        if not p.get(key) and str(lp.get(src) or "").strip():
            p[key] = str(lp[src]).strip()
    for key, src in (("start", "start"), ("end", "end")):
        if not p.get(key):
            p[key] = _llm_dt(lp.get(src))
    for key, src in (("set_time", "set_time_min"), ("set_speed", "set_speed_rpm"), ("interval", "print_interval_min")):
        if not p.get(key):
            p[key] = number(lp.get(src))
    if p["kind"] == "batch" and len(lp.get("rows") or []) > len(p["rows"]):   # Claude saw more data rows
        rows = []
        for r in lp.get("rows") or []:
            when = _llm_dt(r.get("time")) if isinstance(r, dict) else None
            if when:
                v = number(r.get("speed_rpm"))
                rows.append({"time": when, "speed": v[0] if v else None, "status": str(r.get("status") or "")})
        if len(rows) > len(p["rows"]):
            p["rows"], p["unparsed"] = rows, []
    if p["kind"] == "alarm" and len(lp.get("alarms") or []) > len(p["alarms"]):
        p["alarms"] = [{"time": _llm_dt(a.get("time")), "text": str(a.get("text") or ""), "state": a.get("state")}
                       for a in lp["alarms"] if isinstance(a, dict) and _llm_dt(a.get("time"))]


# ---------------------------------------------------------------- P11: printout vs BMR (end part)
def _bmr_value(readings, *patterns):
    """First BMR reading whose name matches all patterns -> (page, reading)."""
    for page, r in readings:
        if all(re.search(p, str(r.get("name")), re.I) for p in patterns):
            return page, r
    return None


def _clock(dt):
    return dt.hour * 60 + dt.minute


def printout_end(mem, rule):                                                        # P11
    out = []
    batches = [p for p in mem.printouts if p["kind"] == "batch" and (p["rows"] or p["start"])]
    for p in batches:
        page = p["pages"][0]
        eq = p["equipment"] or "equipment"
        mem.mark(rule["id"])
        if is_challenge(p, mem):
            continue                                    # equipment challenge test / other batch: not this batch's run
        running = [r for r in p["rows"] if "RUN" in r["status"].upper()]
        start = next((r["time"] for r in p["rows"] if "START" in r["status"].upper()), p["start"])
        stop = next((r["time"] for r in p["rows"] if "STOP" in r["status"].upper() and
                     (not start or r["time"] >= start)), p["end"])

        # 1. data recorded every <print interval> minute(s) while running; a gap where OCR saw an unreadable line =
        #    check by hand. Event lines (start / over / shaking ...) between interval lines are not gaps, and the
        #    time between a STOP and the next START is a pause, not a gap.
        step = (p["interval"][0] if p["interval"] else 0) * 60     # unknown (header page not read): not checked
        #    More than one set time: every run by itself, and only when the runs are certain.
        runs = _runs(p) if p.get("machine") == "blender" else []
        several = len(p.get("set_times") or {}) > 1
        parts = [(q["start"], q["end"]) for q in runs] or ([] if several else [(start, stop)])
        gaps, ocr_gaps = [], []
        for a, b in (x for t0, t1 in parts for timed in [[r for r in p["rows"] if step and t0 and t1 and t0 <= r["time"] <= t1]] for x in zip(timed, timed[1:])):
            gap = (b["time"] - a["time"]).total_seconds()
            if gap <= step + 10 or re.search(r"(?i)stop|over|end", a["status"]):
                continue
            ta, tb = _clock(a["time"]) * 60 + a["time"].second, _clock(b["time"]) * 60 + b["time"].second
            (ocr_gaps if gap > step and any(ta < u < tb for u in p.get("unparsed", [])) else gaps).append((a, b, gap))
        if gaps:
            a, b, gap = gaps[0]
            more = f" and {len(gaps) - 1} more gap(s)" if len(gaps) > 1 else ""
            out.append(finding(rule, p["pages"], f"{eq}: no reading between {a['time']:%H:%M:%S} and {b['time']:%H:%M:%S}{more}",
                               "Printout data interval not met",
                               f"Readings {gap / 60:.1f} min apart; print interval is {step / 60:g} min"))
        for a, b, gap in ocr_gaps:
            mem.dropped.append({**finding(rule, p["pages"], f"{eq}: gap {a['time']:%H:%M:%S} - {b['time']:%H:%M:%S}",
                                          "Check by hand", "A printout line there could not be read by OCR"),
                                "verified": "printout line not readable by OCR - check by hand"})
        # 2. speed while running = set speed; one OCR-confusable digit (16 / 18) = check by hand
        if p["set_speed"]:
            setv = p["set_speed"][0]
            bad, slips = [], []
            for r in running:
                if r["speed"] is None or r["speed"] == setv:
                    continue
                a_, b_ = f"{r['speed']:g}", f"{setv:g}"
                slip = len(a_) == len(b_) and sum(x != y for x, y in zip(a_, b_)) == 1 and any(
                    y in CONFUSABLE.get(x, "") or x in CONFUSABLE.get(y, "") for x, y in zip(a_, b_) if x != y)
                (slips if slip else bad).append(r)
            if bad:
                more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
                r = bad[0]
                out.append(finding(rule, p["pages"], f"{eq}: speed {r['speed']:g} RPM at {r['time']:%H:%M:%S}{more}",
                                   "Speed out of set value", f"Set speed {setv:g} RPM"))
            for r in slips:
                mem.dropped.append({**finding(rule, p["pages"], f"{eq}: speed read as {r['speed']:g} at {r['time']:%H:%M:%S}",
                                              "Check by hand", f"Set speed {setv:g} RPM; one digit differs (OCR?)"),
                                    "verified": "probably an OCR misread of the printed speed - check by hand"})
        for q in runs:
            if abs(q["minutes"] - p["set_times"][q["step"]]) > 1:
                out.append(finding(rule, p["pages"], f"{eq}: step {q['step']} ran {q['minutes']:.0f} min", "Run time not as set",
                                   f"Start {q['start']:%H:%M:%S}, stop {q['end']:%H:%M:%S}; set time of step {q['step']} is {p['set_times'][q['step']]:g} min"))
        # 3. run time = set time - blender only (its step time is fixed). FBD process time is a maximum (dry till
        #    LOD, with pauses) and RMG times are in seconds per phase, so they are not compared here.
        #    More than one set time and the runs are not certain: the whole time with its pauses says nothing.
        if p.get("machine") == "blender" and not runs and not several and p["set_time"] and p["set_time"][0] > 0 and start and stop:
            run_min = (stop - start).total_seconds() / 60
            if abs(run_min - p["set_time"][0]) > 1:
                out.append(finding(rule, p["pages"], f"{eq}: ran {run_min:.0f} min", "Run time not as set",
                                   f"Start {start:%H:%M:%S}, stop {stop:%H:%M:%S}; set time {p['set_time'][0]:g} min"))
        # 4. no CRITICAL alarm while the equipment was running (requirement meeting: "there should not be any
        #    critical alarm"). Warnings the operator acknowledges (air pressure low, lid / door open while paused)
        #    are listed as 'check by hand', not errors.
        windows = _run_windows(p)
        seen_alarm = set()
        for al in (a for x in mem.printouts if x["kind"] == "alarm" and same_id(x["equipment"], p["equipment"])
                   for a in x["alarms"]):
            if re.search(r"(?i)outgoing|ack", str(al.get("state") or "")):
                continue                                        # same alarm going away / acknowledged: count once
            if norm(al["text"]) in seen_alarm or not al.get("time"):
                continue
            if not any(a <= al["time"] <= b for a, b in windows):
                continue                                        # machine stopped / paused at that time
            seen_alarm.add(norm(al["text"]))
            f = finding(rule, p["pages"], f"{eq}: alarm '{al['text']}' at {al['time']:%H:%M:%S}",
                        "Critical alarm during operation",
                        f"Alarm while running (start {p['start']:%H:%M:%S}, end {p['end']:%H:%M:%S})"
                        if p["start"] and p["end"] else "Alarm while running")
            if CRITICAL_ALARM.search(al["text"]):
                out.append(f)
            else:
                mem.dropped.append({**f, "error": "Check by hand",
                                    "verified": "warning alarm (not critical) while running - check by hand"})
        # 5. BMR step that names this equipment (its recorded start / end / speed / time) = this printout.
        out += _bmr_vs_printout(p, mem, rule, start, stop, runs, several)
    return out


CRITICAL_ALARM = re.compile(r"(?i)emergency|e[\s.-]*stop|fail|fault|trip|overload|fire|motor|vfd|power|"
                            r"temp\w*\s*high|high\s*temp|over\s*temp")


def _run_windows(p):
    """(start, end) periods the machine was running: START row -> next STOP / OVER row. No rows: the header
    start -> end."""
    out, begin = [], None
    for r in sorted(p["rows"], key=lambda r: r["time"]):
        s = r["status"].upper()
        if "START" in s and begin is None:
            begin = r["time"]
        elif re.search(r"STOP|OVER", s) and begin is not None:
            out.append((begin, r["time"]))
            begin = None
    if begin is not None and p.get("end"):
        out.append((begin, p["end"]))
    if not out and p.get("start") and p.get("end"):
        out.append((p["start"], p["end"]))
    return out


def is_challenge(p, mem):
    """Equipment challenge test / other batch: product 'challenge test', a batch no. with a test suffix
    ('ZE40012ST' for batch ZE40012) or another batch. 'ZE30006 kneading' / 'ZE30006 (AIR DRYING)' = this batch."""
    if re.search(r"(?i)challenge|test\s*run|trial", str(p.get("product") or "")):
        return True
    ref, bno = norm(mem.batch_ref or ""), norm(p.get("batch_no") or "")
    if not (ref and bno) or bno == ref:
        return False
    if bno.startswith(ref):
        return bool(re.fullmatch(r"S?T(EST)?", bno[len(ref):]))
    return True


def _bmr_vs_printout(p, mem, rule, start, stop, runs=(), several=False):
    """BMR step page(s) with the same equipment ID: recorded start / end time, speed (RPM) and blending / run time
    must match the printout. Printout rows with speed 0 (start / stop / over) are not used for the speed."""
    out, page, eq = [], p["pages"][0], p["equipment"] or "equipment"
    steps = [s for s in mem.equip_steps if same_id(s.get("equipment_id"), p["equipment"])]
    if steps:                                                    # stored BMR equipment step(s): the firm source
        if not runs:
            return _step_vs_printout(p, steps, rule, start, None if several else stop)
        free = list(steps)
        for q in runs:                                       # every run with the BMR step that starts nearest to it
            near = [s for s in free if minutes(s.get("start")) is not None and abs(minutes(s["start"]) - _clock(q["start"])) <= 30]
            if near:
                s = min(near, key=lambda s: abs(minutes(s["start"]) - _clock(q["start"])))
                free = [x for x in free if x is not s]
                out += _step_vs_printout({**p, "rows": q["rows"]}, [s], rule, q["start"], q["end"])
        return out
    linked = {pg for pg, (text, _) in mem.page_texts.items()
              if p["equipment"] and pg not in p["pages"] and _contains_id(text, p["equipment"])}
    readings = [(pg, r) for pg, r in mem.bmr_readings if pg in linked]
    if not readings:
        return out
    # start / end time: the BMR step whose time is closest to the printout (a page can hold several steps)
    for word, when, label in ((r"\bstart", start, "Start time"), (r"\bend\b|\bstop", stop, "End time")):
        times = [(pg, r) for pg, r in readings
                 if re.search(word, str(r.get("name")), re.I) and minutes(r.get("value")) is not None
                 and not re.search(r"(?i)load|transfer|sampl|clean|hold|line\s*clear", str(r.get("name")))]
        if not times or not when:
            continue
        hit = min(times, key=lambda x: abs(minutes(x[1]["value"]) - _clock(when)))
        diff = abs(minutes(hit[1]["value"]) - _clock(when))
        # far away (> 30 min) = another step of the same machine on that BMR page (air drying vs heating), and a
        # BMR end before the printout start / start after its end is not this run (e.g. unloading end time)
        other_step = diff > 30 or (
            label == "End time" and start and minutes(hit[1]["value"]) < _clock(start)) or (
            label == "Start time" and stop and minutes(hit[1]["value"]) > _clock(stop))
        if diff > 1 and not other_step:
            out.append(finding(rule, [hit[0], page], f"BMR {label} {hit[1]['value']}, printout {when:%H:%M}",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page}: {when:%H:%M:%S}",
                               hit[1]))
    # speed: every running reading (speed > 0) must equal the RPM recorded in the BMR
    hit = _bmr_value(readings, r"speed|rpm")
    v = number(hit[1].get("value")) if hit else None
    if hit and v and v[0] > 0:
        bmr = v[0]
        live = [r for r in p["rows"] if r.get("speed") and "RUN" in str(r.get("status") or "").upper()] or \
            [r for r in p["rows"] if r.get("speed")]                    # running rows; start / stop rows: ignored
        if not live and p["set_speed"] and p["set_speed"][0] > 0:
            live = [{"speed": p["set_speed"][0], "time": None}]
        bad = [r for r in live if abs(r["speed"] - bmr) > 0.5 and not _digit_slip(r["speed"], bmr)]
        slips = [r for r in live if abs(r["speed"] - bmr) > 0.5 and _digit_slip(r["speed"], bmr)]
        if bad:
            r = bad[0]
            at = f" at {r['time']:%H:%M:%S}" if r.get("time") else ""
            more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
            out.append(finding(rule, [hit[0], page], f"BMR speed {hit[1]['value']}, printout {r['speed']:g} RPM{at}{more}",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page} runs at "
                               f"{r['speed']:g} RPM (zero-speed rows ignored)", hit[1]))
        elif slips:
            mem.dropped.append({**finding(rule, [hit[0], page], f"BMR speed {hit[1]['value']}, printout read as "
                                          f"{slips[0]['speed']:g} RPM", "Check by hand",
                                          "One digit differs (OCR?)", hit[1]),
                                "verified": "probably an OCR misread of the printed speed - check by hand"})
    # blending / run time: BMR value vs printout run time (start -> stop), else the set time; 0 ignored
    hit = _bmr_value(readings, r"blend|mix|run", r"time")
    v = number(hit[1].get("value")) if hit else None
    if hit and v and v[0] > 0 and minutes(hit[1].get("value")) is None and p.get("machine") not in ("fbd", "rmg"):
        ran = ((stop - start).total_seconds() / 60 if start and stop else None) or (
            p["set_time"][0] if p["set_time"] and p["set_time"][0] > 0 else None)
        if ran and abs(v[0] - ran) > 1:
            out.append(finding(rule, [hit[0], page], f"BMR {hit[1].get('name')} {hit[1]['value']}, printout {ran:.0f} min",
                               "BMR entry differs from printout",
                               f"BMR page {hit[0]}: {hit[1]['value']}; {eq} printout page {page}: ran {ran:.0f} min",
                               hit[1]))
    return out


def _step_vs_printout(p, steps, rule, start, stop):
    """The stored BMR step of this machine whose start time is nearest the printout's start: start / end time
    (within 1 min), speed of the RUNNING rows (start / stop / over rows at 0 RPM are ignored - the constant running
    speed counts) and run time must match."""
    out, page, eq = [], p["pages"][0], p["equipment"] or "equipment"
    ref = start or stop
    timed = [s for s in steps if minutes(s.get("start")) is not None]
    s = min(timed, key=lambda x: abs(minutes(x["start"]) - _clock(ref))) if timed and ref else steps[0]
    box = {"bbox": s.get("box")}
    where = f"BMR page {s['page']} step {s.get('step_no') or ''}".strip()
    for key, when, label in (("start", start, "Start time"), ("end", stop, "End time")):
        m = minutes(s.get(key))
        if m is not None and when and abs(m - _clock(when)) > 1:
            out.append(finding(rule, [s["page"], page], f"BMR {label} {s[key]}, printout {when:%H:%M}",
                               "BMR entry differs from printout",
                               f"{where}: {s[key]}; {eq} printout page {page}: {when:%H:%M:%S}", box))
    v = number(s.get("speed"))
    live = [r for r in p["rows"] if r.get("speed") and "RUN" in str(r.get("status") or "").upper()] or \
        [r for r in p["rows"] if r.get("speed")]                 # running rows; 0-RPM start / stop rows ignored
    if v and v[0] > 0 and live:
        bad = [r for r in live if abs(r["speed"] - v[0]) > 0.5 and not _digit_slip(r["speed"], v[0])]
        if bad:
            r = bad[0]
            more = f" (+{len(bad) - 1} more reading(s))" if len(bad) > 1 else ""
            out.append(finding(rule, [s["page"], page], f"BMR speed {s['speed']}, printout {r['speed']:g} RPM "
                               f"at {r['time']:%H:%M:%S}{more}", "BMR entry differs from printout",
                               f"{where}: {s['speed']}; {eq} printout runs at {r['speed']:g} RPM "
                               "(zero-speed start / stop rows ignored)", box))
    v = number(s.get("run_time"))
    ran = (stop - start).total_seconds() / 60 if start and stop else (
        p["set_time"][0] if p["set_time"] and p["set_time"][0] > 0 else None)
    if v and v[0] > 0 and ran and abs(v[0] - ran) > 1 and p.get("machine") not in ("fbd", "rmg"):
        out.append(finding(rule, [s["page"], page], f"BMR run time {s['run_time']}, printout {ran:.0f} min",
                           "BMR entry differs from printout",
                           f"{where}: {s['run_time']}; {eq} printout ran {ran:.0f} min", box))
    return out


def _digit_slip(a, b):
    """Same length, one OCR-confusable digit different (16 / 18)."""
    x, y = f"{a:g}", f"{b:g}"
    return len(x) == len(y) and sum(i != j for i, j in zip(x, y)) == 1 and any(
        j in CONFUSABLE.get(i, "") or i in CONFUSABLE.get(j, "") for i, j in zip(x, y) if i != j)


def _contains_id(text, equipment):
    """Page text contains the equipment ID (tolerant to OCR slips)."""
    eq = norm(equipment)
    t = norm(text)
    if not eq or not t:
        return False
    if eq in t:
        return True
    if eq[-7:] not in t:                     # year + machine number ('2004007') must be there exactly
        return False
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, t, eq).find_longest_match(0, len(t), 0, len(eq))
    return m.size >= len(eq) - 3
