"""Second look: every finding that came from Qwen's reading is re-checked on a close-up crop.
If the second look says the claim is wrong (e.g. the "empty" box has initials), the finding is dropped
and listed in the report's 'Dropped' sheet with what was seen.
"""
import hashlib
import json
import re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

import pymupdf

from page_reader import parse_json
from rules_check import calc_inputs, duration_hours, end_before_start, minutes, number, out_of_sequence, parse_date, parse_month, readable, result_ok, review_issues, solve, time_inputs, time_result, within_limit


WIDE_CHECKS = {"signatures", "no_blanks", "area_certification"}


def valid_bbox(b):
    return (isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
            and 0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000)


class Verifier:
    def __init__(self, cfg, base_dir, reader):
        self.reader = reader
        self.dpi = cfg.getint("run", "verify_dpi")
        self.workers = cfg.getint("run", "workers")
        self.prompt = (base_dir / cfg.get("paths", "prompts") / "verify.txt").read_text(encoding="utf-8")
        self.sig_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_signature.txt").read_text(encoding="utf-8")
        self.corr_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_correction.txt").read_text(encoding="utf-8")
        self.sign_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_sign.txt").read_text(encoding="utf-8")
        self.p2_strict = cfg.getboolean("run", "p2_strict", fallback=True)     # P2 error only when 100 % sure
        self.done_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_completion.txt").read_text(encoding="utf-8")
        self.mfg_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_mfg.txt").read_text(encoding="utf-8")
        self.limit_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_limit.txt").read_text(encoding="utf-8")
        self.calc_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_calc.txt").read_text(encoding="utf-8")
        self.blank_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_blank.txt").read_text(encoding="utf-8")
        self.blank_page_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_blank_page.txt").read_text(encoding="utf-8")
        self.review_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_review.txt").read_text(encoding="utf-8")
        self.hold_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_hold.txt").read_text(encoding="utf-8")
        self.step_prompt = (base_dir / cfg.get("paths", "prompts") / "verify_step.txt").read_text(encoding="utf-8")
        self.version = cfg.get("run", "prompt_version")

    def check_signature(self, f):
        """P5: is the signature on the page the same person as the matched specimen in the signature log?"""
        p5 = f["p5"]
        key = hashlib.sha1(json.dumps([self.version, self.sig_prompt, "row_strip", f["page"], f.get("bbox"), p5],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_sig_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        spec = p5.get("specimen_bbox")
        if not (valid_bbox(f.get("bbox")) and valid_bbox(spec)):
            return {"correct": True, "seen": "signature or specimen position unknown - kept for QA"}
        row = [0, spec[1], 1000, spec[3]]                                  # whole log row: name + specimen + date
        images = [self.reader.row_strip(f["page"], f["bbox"]), self.reader.crop(p5["log_page"], row, pad=8)]
        text = (self.sig_prompt.replace("{person}", str(p5.get("person") or "the matched person"))
                .replace("{box}", str(f.get("location") or "")))
        verdict = parse_json(self.reader.ask(images, text, 600))
        if not verdict or "same_person" not in verdict:
            return {"correct": True, "seen": "signature comparison not readable - kept for QA"}
        out = {"correct": bool(verdict["same_person"]),
               "seen": ("same person as " if verdict["same_person"] else "NOT the same person as ")
                       + f"{p5.get('person')}: {verdict.get('seen', '')}"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_correction(self, f):
        """P13: can a CHANGE really be seen (old value under / beside the new one)? Strict yes / no."""
        key = hashlib.sha1(json.dumps([self.version, self.corr_prompt, f["page"], f["finding"], f.get("bbox")],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p13_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": False, "seen": "position of the correction unknown - not reported"}
        x0, y0, x1, y1 = f["bbox"]
        image = self.reader.crop(f["page"], [0, max(0, y0 - 25), 1000, min(1000, y1 + 25)],    # whole row: sign may
                                 pad=0, dpi=260)                                                    # be in the next cell
        text = self.corr_prompt.replace("{finding}", str(f["finding"])).replace("{location}", str(f.get("location") or ""))
        v = parse_json(self.reader.ask(image, text, 600))
        if not v or "changed" not in v:
            return {"correct": False, "seen": "second look not readable - not reported"}
        old, new = str(v.get("old_value") or "").strip(), str(v.get("new_value") or "").strip()
        real = bool(v["changed"]) and bool(old) and old.lower() != new.lower() and not v.get("asterisk")
        if real and (v.get("justified") or (str(v.get("method")).startswith("struck") and v.get("initials_date_nearby"))):
            real = False                                # single-line correction with initials / date: proper GDP
        out = {"correct": real, "seen": f"{v.get('seen', '')} (old: '{old}', new: '{new}'"
                                        + (", '*' = justified correction)" if v.get("asterisk") else ")")}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_sign_date(self, f):
        """P5 'signed before signing the log': read the date in the sign box again (blind, close crop). Kept only if
        the new reading is still before the earliest log date of that role."""
        key = hashlib.sha1(json.dumps([self.version, "p5date", f["page"], f["finding"], f.get("bbox")],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p5d_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "box position unknown - kept for QA"}
        b = f["bbox"]
        image = self.reader.crop(f["page"], [0, max(0, b[1] - 60), 1000, min(1000, b[3] + 60)], pad=20, dpi=260)
        text = ("The image shows part of a scanned batch record around the sign box '" + str(f.get("location") or "") +
                "'. Read the DATE written in that sign box (often under or after the initials), digit by digit as "
                "day/month/year. Look twice at digits that look alike (1/7, 0/6, 2/7, 6/8). Also read the other dates "
                "written in the same row.\nReturn JSON only: {\"seen\": \"short sentence\", \"date\": \"dd/mm/yy or empty\", "
                "\"row_dates\": [\"dd/mm/yy\"]}")
        v = parse_json(self.reader.ask(image, text, 300))
        if not v or "date" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}
        d, early = parse_date(v.get("date")), parse_date(f["p5d"]["earliest"])
        rows = [parse_date(x) for x in (v.get("row_dates") or []) if parse_date(x)]
        if not d:
            out = {"correct": False, "seen": f"{v.get('seen', '')} - sign date not readable, check by hand"}
        elif d >= early:
            out = {"correct": False, "seen": f"{v.get('seen', '')} (date read again: {v.get('date')} - not before the log)"}
        elif any(x >= early and (x - d).days > 3 for x in rows):
            out = {"correct": False, "seen": f"{v.get('seen', '')} (row dates {v.get('row_dates')} are after the log: "
                                             f"sign date probably misread - check by hand)"}
        else:
            out = {"correct": True, "seen": f"{v.get('seen', '')} (date read again: {v.get('date')})"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_sign_box(self, f):
        """P2: strict yes / no on the box: signature? date? struck off? (full-width strip, strike lines visible)."""
        key = hashlib.sha1(json.dumps([self.version, self.sign_prompt, f["page"], f["finding"], f.get("bbox")],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p2_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            if self.p2_strict:                          # strict: no exact box = not sure -> check by hand, no error
                return {"correct": False, "seen": "box position unknown - check by hand"}
            return {"correct": True, "seen": "box position unknown - kept for QA"}
        b = f["bbox"]                                   # rows above / below too: a merged signature may sit there
        image = self.reader.crop(f["page"], [0, max(0, b[1] - 120), 1000, min(1000, b[3] + 120)], pad=20, dpi=230)
        text = self.sign_prompt.replace("{finding}", str(f["finding"])).replace("{location}", str(f.get("location") or ""))
        v = parse_json(self.reader.ask(image, text, 400))
        if not v or "signature" not in v:
            if self.p2_strict:
                return {"correct": False, "seen": "second look not readable - check by hand"}
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        if v.get("struck_off"):
            real = False
        elif self.p2_strict and str(v.get("confidence") or "").lower() != "high":
            real = False                                # strict: only a 100 % sure second look keeps the error
        elif f["error"] in ("Missing signature", "Polybag verification not signed"):
            real = not v["signature"] and not v.get("ink")     # any handwriting = approved; only a blank box fails
        else:                                                               # Date missing
            real = bool(v["signature"]) and not v.get("date")
        out = {"correct": real, "seen": f"{v.get('seen', '')} (signature: {v['signature']}, date: {v.get('date')}, "
                                        f"struck off: {v.get('struck_off')})"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_completion(self, f):
        """P3: read the completion date again on a sharp crop; decide with that reading."""
        key = hashlib.sha1(json.dumps([self.version, self.done_prompt, f["page"], f["finding"], f.get("bbox")],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p3_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "field position unknown - kept for QA"}
        x0, y0, x1, y1 = f["bbox"]
        image = self.reader.crop(f["page"], [max(0, x0 - 150), y0, min(1000, x1 + 150), y1], pad=40, dpi=250)
        v = parse_json(self.reader.ask(image, self.done_prompt.replace("{finding}", str(f["finding"])), 300))
        if not v or "date_written" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        if f["error"] == "Completion date missing":
            real = not v["date_written"]
        else:                                                       # not correct: decide again with the new reading
            d, after = parse_date(v.get("date")), parse_date(f.get("p3_after"))
            if f.get("p3_before"):                                  # after its own sign date: both read again
                sd = parse_date(v.get("sign_date")) or parse_date(f["p3_before"])
                real = True if not (d and sd) else d > sd
            else:
                real = True if not (d and after) else d < after
        out = {"correct": real, "seen": f"{v.get('seen', '')} (date read: '{v.get('date', '')}'"
                                        + (f", sign date: '{v.get('sign_date', '')}')" if f.get("p3_before") else ")")}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_mfg(self, f):
        """P4: read the mfg date and the mixing step date again on two crops; decide with those readings."""
        p4 = f["p4"]
        key = hashlib.sha1(json.dumps([self.version, self.mfg_prompt, f["page"], f["finding"], f.get("bbox"), p4],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p4_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not (valid_bbox(f.get("bbox")) and valid_bbox(p4.get("mix_bbox"))):
            return {"correct": True, "seen": "date positions unknown - kept for QA"}
        b, m = f["bbox"], p4["mix_bbox"]
        images = [self.reader.crop(f["page"], [max(0, b[0] - 150), b[1], min(1000, b[2] + 150), b[3]], pad=40, dpi=250),
                  self.reader.crop(p4["mix_page"], [0, m[1], 1000, m[3]], pad=40, dpi=220)]
        v = parse_json(self.reader.ask(images, self.mfg_prompt.replace("{step}", str(p4.get("mix_step"))), 300))
        if not v or "mfg_date" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        mix = parse_date(v.get("mixing_date"))
        if p4.get("full"):
            mfg = parse_date(v.get("mfg_date"))
            real = True if not (mfg and mix) else mfg != mix
        else:
            mfg = parse_month(v.get("mfg_date"))
            real = True if not (mfg and mix) else mfg != (mix.year, mix.month)
        out = {"correct": real, "seen": f"{v.get('seen', '')} (mfg: '{v.get('mfg_date')}', mixing: '{v.get('mixing_date')}')"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_limit(self, f):
        """P6: read the value and its limit again on a full-width strip; Python re-checks them."""
        p6 = f["p6"]
        key = hashlib.sha1(json.dumps([self.version, self.limit_prompt, f["page"], f["finding"], f.get("bbox"), p6],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p6_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "reading position unknown - kept for QA"}
        image = self.reader.crop(f["page"], [0, f["bbox"][1], 1000, f["bbox"][3]], pad=80, dpi=230)
        value = f["finding"].split(": ", 1)[-1]
        text = (self.limit_prompt.replace("{name}", str(p6.get("name"))).replace("{row}", str(p6.get("row") or "-"))
                .replace("{value}", value).replace("{limit}", str(p6.get("limit"))))
        v = parse_json(self.reader.ask(image, text, 300))
        if not v or "value" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        ok = within_limit(v.get("limit") or p6.get("limit"), v.get("value"), p6.get("tol", 2.0))
        out = {"correct": ok is not True, "seen": f"{v.get('seen', '')} (value: '{v.get('value')}', "
                                                 f"limit: '{v.get('limit') or p6.get('limit')}')"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    @staticmethod
    def both_wrong(out):
        """P7: the second reading saw an input differently but ALSO found the calculation wrong - both readings say
        error, so it stays an error (user 2026-12-09: Extra IPA Addition Time I = H - G was hidden). Applied to saved
        answers too, so no new LLM call is needed."""
        seen = str(out.get("seen") or "")
        if out.get("correct") is False and "inputs read differently twice" in seen:
            return {"correct": True, "seen": seen.replace(" - check by hand", "")
                    + " - both readings find the calculation wrong"}
        return out

    def check_calc(self, f):
        """P7: read the inputs and the written answer again; Python puts them into the formula and recomputes."""
        p7 = f["p7"]
        key = hashlib.sha1(json.dumps([self.version, "clock-v2", self.calc_prompt, f["page"], f["finding"], f.get("bbox"), p7],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p7_{f['page']:04d}_{key}.json"
        if cache.exists():
            return self.both_wrong(json.loads(cache.read_text(encoding="utf-8")))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "calculation position unknown - kept for QA"}
        symbols = [i for i in p7["inputs"] if isinstance(i, dict) and i.get("symbol")]
        if symbols:
            lines = "\n".join(f"- {i['symbol']}: {i.get('means') or ''}" for i in symbols)      # blind re-read: no first value shown
            lines += "\n- expression = \"\""
        else:
            lines = (f"- inputs = {{}}\n- expression = the same calculation with the numbers as YOU read them "
                     f"(first reading: {p7['formula']})")
        b = f["bbox"]
        # the whole table above the result (row-referenced inputs such as rows 1-3 sit above it)
        image = self.reader.crop(f["page"], [0, max(0, b[1] - 420), 1000, min(1000, b[3] + 40)], pad=20, dpi=220)
        text = (self.calc_prompt.replace("{label}", str(f["finding"].split(":")[0]))
                .replace("{formula}", str(p7["formula"])).replace("{symbols}", lines))
        v = parse_json(self.reader.ask(image, text, 500))
        if not v or "written_result" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        written = number(v.get("written_result"))
        again_conv, r_unit = {}, None
        if symbols:
            again = [{"symbol": k, "value": val} for k, val in (v.get("inputs") or {}).items()]
            calc, r_unit = time_inputs({"inputs": again or p7["inputs"], "written_result": v.get("written_result")})
            again_conv = {str(i.get("symbol")): i.get("value") for i in calc["inputs"]}   # same units as the first read
            names, rows = calc_inputs(calc)
            expr, value = solve(p7["formula"], {**p7["variables"], **names}, rows, p7["printed"])
            value = time_result(value, r_unit)
        else:
            expr, value = solve(v.get("expression") or p7["formula"], p7["variables"])
        if value is None or not written:
            return {"correct": True, "seen": f"{v.get('seen', '')} - could not recompute, kept for QA"}
        real = not result_ok(value, written[0], written[1], r_unit)
        first = {str(i.get("symbol")): number(i.get("value")) for i in symbols}
        changed = [k for k, val in (again_conv or v.get("inputs") or {}).items()
                   if first.get(str(k)) and number(val) and abs(first[str(k)][0] - number(val)[0]) > 1e-9]
        if real and changed:                            # the two readings disagree on an input value
            out = {"correct": False, "seen": f"{v.get('seen', '')} - inputs read differently twice "
                                             f"({', '.join(map(str, changed))}) - check by hand"}
            cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            return self.both_wrong(out)
        out = {"correct": real, "seen": f"{v.get('seen', '')} (read again: {readable(expr)} = {value:.3f}, "
                                        f"written {v.get('written_result')})"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_blank_page(self, found):
        """P8 on the FULL page: every blank of the page listed; per blank: struck off (any hand-drawn line / NA across
        it or its section), written, printed only. Returns {id(finding): verdict}."""
        page = found[0]["page"]
        listing = "\n".join(f"  B{n}: {f.get('location') or f['finding']} (section: {f.get('section') or '-'})"
                             for n, f in enumerate(found, 1))
        key = hashlib.sha1(json.dumps([self.version, self.blank_page_prompt, page, listing],
                                      default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p8page_{page:04d}_{key}.json"
        if cache.exists():
            saved = json.loads(cache.read_text(encoding="utf-8"))
        else:
            images = [self.reader.image(page, 170)]
            seen_tables = []
            for f in found:                                 # + a sharp zoom of each table: rows read in line
                sb = f.get("section_bbox")
                if not valid_bbox(sb) and valid_bbox(f.get("bbox")):  # no table box: the area around the cell
                    sb = [0, max(0, f["bbox"][1] - 250), 1000, min(1000, f["bbox"][3] + 250)]
                if valid_bbox(sb) and sb not in seen_tables:
                    seen_tables.append(sb)
                    images += [("text", "ZOOM of the table '" + str(f.get("section") or "") + "' (read its rows here):"),
                               self.reader.crop(page, [0, max(0, sb[1] - 40), 1000, min(1000, sb[3] + 40)], pad=0, dpi=230)]
            v = parse_json(self.reader.ask(images, self.blank_page_prompt.replace("{blanks}", listing), 2500))
            items = (v or {}).get("blanks")
            if not isinstance(items, list):
                return {id(f): {"correct": True, "seen": "second look not readable - kept for QA"} for f in found}
            saved = {str(i.get("id")): i for i in items if isinstance(i, dict)}
            cache.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        out = {}
        for n, f in enumerate(found, 1):
            i = saved.get(f"B{n}") or saved.get(str(n))
            if not i:
                out[id(f)] = {"correct": True, "seen": "not answered - kept for QA"}
                continue
            real = not i.get("struck_off") and not i.get("written") and not i.get("printed")
            out[id(f)] = {"correct": real, "seen": f"{i.get('seen', '')} (written: {i.get('written')}, struck off: "
                                                  f"{i.get('struck_off')}, printed: {i.get('printed')})"}
        return out

    def check_blank(self, f):
        """P8: strict yes / no on the cell (full-width strip so long strike lines are visible). Real blank only if
        nothing is written, it is not struck off and has no printed text. Unclear twice -> check by hand."""
        key = hashlib.sha1(json.dumps([self.version, "wide-crop", self.blank_prompt, f["page"], f.get("bbox"), f.get("section_bbox")],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p8_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": False, "seen": "cell position unknown - check by hand"}
        b, sec = f["bbox"], f.get("section_bbox")                  # the WHOLE section: a strike line may be far away
        y0, y1 = (min(b[1], sec[1]), max(b[3], sec[3])) if valid_bbox(sec) else (b[1], b[3])
        image = self.reader.crop(f["page"], [0, max(0, y0 - 150), 1000, min(1000, y1 + 200)], pad=0, dpi=170)
        text = (self.blank_prompt.replace("{location}", str(f.get("location") or f["finding"]))
                .replace("{section}", str(f.get("section") or "the table / section around it")))
        v = None
        for _ in range(2):                                          # one retry if the answer is not readable
            v = parse_json(self.reader.ask(image, text, 300))
            if v and "written" in v:
                break
        if not v or "written" not in v:
            return {"correct": False, "seen": "second look not readable twice - check by hand"}
        real = not v["written"] and not v.get("struck_off") and not v.get("printed")
        out = {"correct": real, "seen": f"{v.get('seen', '')} (written: {v['written']}, struck off: "
                                        f"{v.get('struck_off')}, printed: {v.get('printed')})"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_review(self, f):
        """P9: read the review block again; the same checks run on that reading - kept only if the error is still there."""
        p9 = f["p9"]
        key = hashlib.sha1(json.dumps([self.version, self.review_prompt, f["page"], f["finding"], f.get("bbox"), p9],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p9_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if valid_bbox(f.get("bbox")):
            b = f["bbox"]
            image = self.reader.crop(f["page"], [0, max(0, b[1] - 40), 1000, min(1000, b[3] + 40)], pad=20, dpi=220)
        else:
            image = self.reader.image(f["page"], self.reader.image_dpi)
        v = parse_json(self.reader.ask(image, self.review_prompt.replace("{finding}", str(f["finding"])), 500))
        if not v or "qa_review_signed" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        last = p9.get("last")
        last = (parse_date(last[0]), last[1]) if last else None
        again = review_issues(v, p9["stage"], last, f["rule"].get("params") or {})
        real = any(err == p9["error"] for err, _, _ in again)
        out = {"correct": real, "seen": f"{v.get('seen', '')} (read again: {', '.join(w for _, w, _ in again) or 'no problem'})"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_hold(self, f):
        """P10: read the hold time period and the standard period again; Python re-compares."""
        p10 = f["p10"]
        key = hashlib.sha1(json.dumps([self.version, self.hold_prompt, f["page"], f.get("bbox"), p10],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p10_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "row position unknown - kept for QA"}
        image = self.reader.crop(f["page"], [0, f["bbox"][1], 1000, f["bbox"][3]], pad=70, dpi=230)
        text = (self.hold_prompt.replace("{label}", str(p10.get("label") or "-"))
                .replace("{recorded}", str(p10.get("recorded"))).replace("{limit}", str(p10.get("limit"))))
        v = parse_json(self.reader.ask(image, text, 300))
        if not v or "recorded" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        period, standard = duration_hours(v.get("recorded")), duration_hours(v.get("limit") or p10.get("limit"))
        d0, d1 = parse_date(v.get("from_date")), parse_date(v.get("to_date"))
        by_dates = (d1 - d0).days * 24 if d0 and d1 and 0 <= (d1 - d0).days <= 400 else None
        if standard is None:
            real = True
        else:                                           # written period OR the row's dates over the standard
            real = (period is not None and period > standard + 1e-9) or                    (by_dates is not None and by_dates > standard + 24)
        out = {"correct": real, "seen": f"{v.get('seen', '')} (hold: '{v.get('recorded')}', standard: '{v.get('limit')}')"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check_step(self, f):
        """P14: read the step's date / times again; Python re-checks (end before start, or earlier than the previous)."""
        p14 = f["p14"]
        key = hashlib.sha1(json.dumps([self.version, self.step_prompt, f["page"], f["finding"], f.get("bbox"), p14],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_p14_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        if not valid_bbox(f.get("bbox")):
            return {"correct": True, "seen": "step position unknown - kept for QA"}
        image = self.reader.crop(f["page"], [0, f["bbox"][1], 1000, f["bbox"][3]], pad=60, dpi=220)
        v = parse_json(self.reader.ask(image, self.step_prompt.replace("{finding}", str(f["finding"])), 300))
        if not v or "date" not in v:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        if p14["kind"] == "end":
            real = end_before_start(v.get("start"), v.get("end"), p14.get("night", 12))
        elif p14["kind"] == "page":                     # page date out of the run: still a different date when read again?
            d = parse_date(v.get("date"))
            dates = [parse_date(x.strip()) for x in str(p14.get("around", "")).split("-")]
            dates = [x for x in dates if x]
            real = True if not (d and dates) else not (min(dates) <= d <= max(dates))
        else:
            d, a = parse_date(v.get("date")), minutes(v.get("start"))
            if not d:
                real = True
            else:
                when = datetime(d.year, d.month, d.day) if a is None else datetime(d.year, d.month, d.day, a // 60, a % 60)
                real = out_of_sequence(when, a is not None, datetime.fromisoformat(p14["prev"]), p14["prev_time"], p14["tol"])
        out = {"correct": real, "seen": f"{v.get('seen', '')} (date: '{v.get('date')}', start: '{v.get('start')}', "
                                        f"end: '{v.get('end')}')"}
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def check(self, f):
        if f.get("p14"):
            return self.check_step(f)
        if f.get("p10"):
            return self.check_hold(f)
        if f.get("p9"):
            return self.check_review(f)
        if f["rule"]["check"] == "no_blanks":
            return self.check_blank(f)
        if f.get("p7"):
            return self.check_calc(f)
        if f.get("p6"):
            return self.check_limit(f)
        if f.get("p4"):
            return self.check_mfg(f)
        if f["rule"]["check"] == "completion_date":
            return self.check_completion(f)
        if f.get("p5d"):
            return self.check_sign_date(f)
        if f.get("p5"):
            return self.check_signature(f)
        if f["rule"]["check"] in ("signatures", "polybag_signs"):
            return self.check_sign_box(f)
        if f["rule"]["check"] == "gdp_corrections" and f["error"] in ("Overwriting", "Correction without sign/date"):
            return self.check_correction(f)
        wide = f["rule"]["check"] in WIDE_CHECKS
        key = hashlib.sha1(json.dumps([self.version, f["page"], f["finding"], f["evidence"], f.get("bbox"), wide],
                                      sort_keys=True, default=str).encode()).hexdigest()[:12]
        cache = self.reader.cache_dir / f"verify_{f['page']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        page = pymupdf.open(self.reader.pdf_path)[f["page"] - 1]
        if valid_bbox(f.get("bbox")):
            W, H = page.rect.width, page.rect.height
            x0, y0, x1, y1 = f["bbox"]
            if wide:        # blank / signature: whole width + rows around it, so a strike line across the table is visible
                clip = pymupdf.Rect(0, max(0, (y0 - 180) * H / 1000), W, min(H, (y1 + 180) * H / 1000))
            else:
                clip = pymupdf.Rect(max(0, (x0 - 80) * W / 1000), max(0, (y0 - 60) * H / 1000),
                                    min(W, (x1 + 80) * W / 1000), min(H, (y1 + 60) * H / 1000))
            image, what = self.reader.image(f["page"], self.dpi, clip), "a crop"
        else:
            image, what = self.reader.image(f["page"], self.reader.image_dpi), "the whole page"
        text = (self.prompt.replace("{what}", what).replace("{finding}", str(f["finding"]))
                .replace("{evidence}", str(f["evidence"])).replace("{location}", str(f.get("location") or "")))
        verdict = parse_json(self.reader.ask(image, text, 1000))
        if not verdict or "correct" not in verdict:
            return {"correct": True, "seen": "second look not readable - kept for QA"}     # not cached: retried next run
        cache.write_text(json.dumps(verdict, ensure_ascii=False), encoding="utf-8")
        return verdict

    def run(self, findings):
        """Returns (kept, dropped)."""
        todo = [f for f in findings if f.get("verify") and isinstance(f["page"], int) and self.reader.client]
        blanks = {}                                     # P8: one full-page look per page for all its blanks
        for f in todo:
            if f["rule"]["check"] == "no_blanks":
                blanks.setdefault(f["page"], []).append(f)
        others = [f for f in todo if f["rule"]["check"] != "no_blanks"]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            verdicts = dict(zip(map(id, others), pool.map(self.check, others)))
            # P8 per TABLE: one full-page call per table ("is this table crossed by a strike line anywhere?")
            per_table = {}
            for group in blanks.values():
                for f in group:
                    per_table.setdefault((f["page"], _section_key(f)), []).append(f)
            for res in pool.map(self.check_blank_page, list(per_table.values())):
                verdicts.update(res)
        # P8: one section struck off = the whole section struck off (the user's rule) - if the second look saw the
        # strike line for ANY blank of a section, all blanks of that section on that page are dropped
        struck = {(f["page"], _section_key(f)) for f in todo
                  if f["rule"]["check"] == "no_blanks" and "struck off: True" in str(verdicts[id(f)].get("seen"))}
        kept, dropped = [], []
        for f in findings:
            v = verdicts.get(id(f))
            if v is None:
                kept.append(f)
                continue
            f["verified"] = v.get("seen", "")
            if f["rule"]["check"] == "no_blanks" and (f["page"], _section_key(f)) in struck and v.get("correct"):
                f["verified"] += " - same section is struck off (strike line seen for another blank of it)"
                dropped.append(f)
                continue
            (dropped if v.get("correct") is False else kept).append(f)     # yes / no answers decide, no word matching
        return kept, dropped


def _section_key(f):
    """Section of a P8 blank: its section box (rounded), else its section name."""
    b = f.get("section_bbox")
    if valid_bbox(b):
        return tuple(round(v / 20) for v in b)
    return str(f.get("section") or "").strip().lower() or None
