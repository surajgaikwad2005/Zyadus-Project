"""The strong second look: Qwen gets the reported errors of a page with their reasons and the enlarged places, and says for each one what it sees
and whether the error is correct. 10 errors in one call, the calls of all pages at the same time. Saved in check_errors.json.

Only "wrong" can remove an error, and only when a second question about this one error alone says "wrong" too. A misread value never removes
an error by itself: the value is given back and the rule decides again."""
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

VERSION = "1"
PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "confirm"
TOGETHER, WIDTH, DPI = 10, 1500, 220
ASKED = ("P1", "P6", "P13", "P14", "P17")                  # rules this look may correct in the app. P8: the code is better (tested); P2 / P7 not proved yet
NOT_ASKED = ("P5",)                                       # hangs on the attendance register / signature log, not on what the page shows
RED = (230, 0, 0)


def place(f, turn):
    """The box of a finding on the upright page, or None. turn = quarter turns when the box is given as the page is stored."""
    b = f.get("bbox")
    if not isinstance(b, list) or len(b) != 4 or (b[2] - b[0]) * (b[3] - b[1]) > 300000:
        return None
    for _ in range(turn or 0):
        b = [b[1], 1000 - b[2], b[3], 1000 - b[0]]
    return b


def _text(name):
    return (PROMPTS / name).read_text(encoding="utf-8")


def _rule(f):
    file = PROMPTS / "check" / f"{f['rule_id']}.txt"
    return file.read_text(encoding="utf-8").strip() if file.exists() else _text("check/other.txt").replace("{rule}", f"{f['rule_id']} {f.get('rule_text', '')}").strip()


def prompt(group):
    """group = [(number, finding, box)]"""
    errors = "\n".join(f"{n}. {f['rule_id']} {f['error']}: {f['finding']} | reason: {f['reason']}{'' if box else ' | no frame'}" for n, f, box in group)
    return _text("check_errors.txt").replace("{rules}", "\n".join(dict.fromkeys(_rule(f) for _, f, _ in group))).replace("{errors}", errors)


def _number(im, text, x, y, size):
    (w, h), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, size, 2)
    x, y = int(max(0, x)), int(max(h + 2, y))
    cv2.rectangle(im, (x, y - h - 2), (x + w, y + 3), (255, 255, 255), -1)
    cv2.putText(im, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, RED, 2, cv2.LINE_AA)


def pictures(im, group):
    """-> [the whole page with the numbered places, one cut-out per place: its whole row, the lines around it, the place framed]"""
    h, w = im.shape[:2]
    f = 1100 / min(h, w)
    page = cv2.resize(im, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    ph, pw = page.shape[:2]
    out = []
    for n, _, b in group:
        if not b:
            continue
        x0, y0, x1, y1 = b[0] * pw / 1000, b[1] * ph / 1000, b[2] * pw / 1000, b[3] * ph / 1000
        cv2.rectangle(page, (int(x0) - 2, int(y0) - 2), (int(x1) + 2, int(y1) + 2), RED, 1)
        _number(page, str(n), x0 - 22, y0 + 12, 0.55)
        tall = max(22, 0.6 * (b[3] - b[1]))
        a, u = int(max(0, b[1] - tall) * h / 1000), int(min(1000, b[3] + tall) * h / 1000)
        middle, half = (b[0] + b[2]) / 2, max(330, (b[2] - b[0]) / 2 + 60)
        left, right = max(0, middle - half), min(1000, middle + half)
        left, right = (max(0, right - 2 * half), right) if right == 1000 else (left, min(1000, left + 2 * half))
        cut = im[a:u, int(left * w / 1000):int(right * w / 1000)].copy()
        cv2.rectangle(cut, (int((b[0] - left) * w / 1000) - 3, int(b[1] * h / 1000) - a - 3), (int((b[2] - left) * w / 1000) + 3, int(b[3] * h / 1000) - a + 3), RED, 2)
        k = min((WIDTH - 60) / cut.shape[1], 700 / cut.shape[0])
        cut = cv2.resize(cut, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        tile = np.full((cut.shape[0] + 14, WIDTH, 3), 255, np.uint8)
        tile[7:7 + cut.shape[0], 60:60 + cut.shape[1]] = cut
        _number(tile, str(n), 4, 40, 1.0)
        out.append(tile)
    sheets, now = [], []
    for t in out:                                            # cut-outs one below the other, a picture not higher than 1500
        if now and sum(x.shape[0] for x in now) + t.shape[0] > 1500:
            sheets.append(np.vstack(now))
            now = []
        now.append(t)
    return [page] + sheets + ([np.vstack(now)] if now else [])


def parse(answer, wanted):
    """-> {number: {"sees", "verdict", "cause", "value"}}; a line that is not in the asked form counts as unsure."""
    out = {}
    for line in answer.splitlines():
        v = [x.strip() for x in line.strip().strip("`").split("|")] + [""] * 4
        n = re.sub(r"\D", "", v[0])
        if n and int(n) in wanted and int(n) not in out and v[2].lower() in ("correct", "wrong", "unsure"):
            out[int(n)] = {"sees": v[1], "verdict": v[2].lower(), "cause": v[3].lower() or "-", "value": v[4]}
    return {n: out.get(n, {"sees": "", "verdict": "unsure", "cause": "-", "value": ""}) for n in wanted}


def outcome(first, second):
    """-> "show" | "remove" | "read again" (the rule decides with the new value)."""
    if first["verdict"] != "wrong" or not second or second["verdict"] != "wrong":
        return "show"
    if "misread" in (first["cause"], second["cause"]):
        return "read again"
    return "remove" if first["cause"] == second["cause"] else "show"       # two different explanations: not proved


def run(pdf, step1, findings, cache_dir, stored=False, again=False, at_once=8, progress=print):
    """findings = errors of apply_rules.apply (rule_id, error, finding, reason, page, bbox) -> [{"outcome", "first", "second"}] in the same order.
    stored = True: the boxes are as the page lies in the PDF (findings of a finished review); False: upright, as apply_rules.apply gives them.
    Errors without one page (a missing page of the record) are not asked: outcome "show"."""
    from step1_page.render import page_image
    from step2_read.images import _jpg
    from step2_read.run import Qwen
    file = Path(cache_dir) / "check_errors.json"
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() and not again else {}
    pages, result = {}, [{"outcome": "show", "first": None, "second": None} for _ in findings]
    for i, f in enumerate(findings):
        p = f["page"][0] if isinstance(f["page"], list) and len(f["page"]) == 1 else f["page"]
        if isinstance(p, int) and p in step1 and f["rule_id"] not in NOT_ASKED:
            pages.setdefault(p, []).append(i)
    qwen, t, asked = [], time.time(), [0]

    def ask(p, group):
        """group = [index of a finding] -> {index: answer}"""
        numbered = [(n, findings[i], place(findings[i], step1[p]["turn"] if stored else 0)) for n, i in enumerate(group, 1)]
        text = prompt(numbered)
        key = hashlib.sha1(f"{VERSION}|{p}|{step1[p]['turn']}|{text}|{[b for _, _, b in numbered]}".encode()).hexdigest()[:16]
        if key not in saved:
            im = np.ascontiguousarray(np.rot90(page_image(str(pdf), p, DPI), step1[p]["turn"]))
            answer, end, _ = qwen[0].ask([_jpg(x) for x in pictures(im, numbered)], text, 110 * len(group) + 60)
            saved[key], asked[0] = answer, asked[0] + 1
        return {group[n - 1]: v for n, v in parse(saved[key], range(1, len(group) + 1)).items()}

    def safe(job):
        try:
            return ask(*job)
        except Exception as e:                               # not saved: these errors stay as they are
            progress(f"  ! page {job[0]}: errors not checked: {type(e).__name__}: {e}"[:200])
            return {}
    qwen.append(Qwen())
    with ThreadPoolExecutor(at_once) as pool:
        for part in pool.map(safe, [(p, ids[k:k + TOGETHER]) for p, ids in pages.items() for k in range(0, len(ids), TOGETHER)]):
            for i, v in part.items():
                result[i]["first"] = v
        doubt = [(p, [i]) for p, ids in pages.items() for i in ids if (result[i]["first"] or {}).get("verdict") == "wrong"]
        for part in pool.map(safe, doubt):
            for i, v in part.items():
                result[i]["second"] = v
    for r in result:
        if r["first"]:
            r["outcome"] = outcome(r["first"], r["second"])
    file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    progress(f"Errors checked: {len(findings)} on {len(pages)} page(s), {asked[0]} Qwen call(s) in {time.time() - t:.0f}s")
    return result


def _cell(looks, step1, step2, f):
    """-> (number, box) of the handwritten cell in which the finding stands, or None."""
    from step2_read.plan import written_cells
    b, p = f.get("bbox"), f["page"]
    if not isinstance(b, list) or len(b) != 4 or step2.get(p, {}).get("mode") != "full":
        return None
    near = [(abs(c[0] - b[0]) + abs(c[1] - b[1]) + abs(c[2] - b[2]) + abs(c[3] - b[3]), n, c) for n, c in enumerate(written_cells(step1[p]), 1)]
    best = min(near, default=None)
    return best[1:] if best and best[0] <= 12 else None


def _number_is_there(f, r, batch):
    """P1 "Batch number not present", but both looks say it is wrong and name the number of this PDF: it is on the page, OCR lost it.
    Only for this error. "Another number" (P1 mismatch, P17) stays: there the right number can stand on the page beside the wrong one."""
    from rules.p17_linkage import _norm_batch, numbers, same_batch
    if f["rule_id"] != "P1" or f["error"] != "Batch number not present" or not batch or not r["first"] or not r["second"]:
        return False
    named = lambda a: any(same_batch(v, batch) for v in [a["value"], *numbers(a["sees"])]) or _norm_batch(batch) in _norm_batch(a["sees"])
    denied = lambda a: bool(re.search(r"(?i)\bnot\b|\bno batch|\bmissing|\bempty|\bblank|n't\b", a["sees"]))
    return all(a["verdict"] == "wrong" and named(a) and not denied(a) for a in (r["first"], r["second"]))


def final(pdf, step1, step2, looks, errors, batch, cache_dir, progress=print):
    """The last look of a review, at the errors that are left. errors = errors of apply_rules.apply (boxes upright), batch = number of this PDF
    -> ({page: [(rule_id, finding, why)]} that are no errors, {page: {cell: value}} read wrongly before: the rules decide again)."""
    from rules.p17_linkage import same_batch
    from step4_confirm.second_look import same
    ask = [f if isinstance(f["page"], int) else {**f, "page": f["page"][0]} for f in errors
           if f["rule_id"] in ASKED and (isinstance(f["page"], int) or isinstance(f["page"], list) and len(f["page"]) == 1)]
    gone, values, log = {}, {}, []
    for f, r in zip(ask, run(pdf, step1, ask, cache_dir, progress=progress) if ask else []):
        done = r["outcome"]
        if done == "read again":
            done, (a, b) = "show", (r["first"]["value"], r["second"]["value"])
            if f["rule_id"] in ("P1", "P17"):
                if same_batch(a, batch) and same_batch(b, batch):
                    done = "remove"
            elif re.search(r"\d", a) and same(a) == same(b) and (cell := _cell(looks, step1, step2, f)):
                values.setdefault(f["page"], {})[cell[0]] = (a, cell[1])
                done = "new value"
        if done == "show" and _number_is_there(f, r, batch):
            done = "remove"
        if done == "remove":
            gone.setdefault(f["page"], []).append((f["rule_id"], f["finding"], r["first"]["sees"]))
        log.append({"page": f["page"], "rule": f["rule_id"], "finding": f["finding"], "reason": f["reason"], "result": done, "first": r["first"], "second": r["second"]})
    (Path(cache_dir) / "checked_errors.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")       # what was removed and why
    return gone, values


def with_values(looks, values):
    """The second looks with the newly read values (a copy)."""
    out = dict(looks)
    for p, cells in values.items():
        page = json.loads(json.dumps(out.get(p) or {"cells": {}, "changes": []}))
        for n, (value, box) in cells.items():
            key = next((k for k in page["cells"] if int(k) == n), n)
            before = page["cells"].get(key, {}).get("readings", [])
            page["cells"][key] = {"value": value, "sure": True, "readings": [*before, value, value], "box": box}
        out[p] = page
    return out
