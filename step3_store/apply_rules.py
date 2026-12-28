"""All rules of rules/ on the records of step 3, exactly as the app runs them. Only addition: an error that hangs on a value the
readings do not agree on is moved to 'check by hand'."""
import configparser
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _batch(records, ref):
    from step3_store.batch_ref import batch_tokens, find_batch, same_batch
    for r in records:
        top = "\n".join(r["ocr"]["text"].splitlines()[:15])
        got = r["ocr"]["header"]["batch_no"] or ""
        if r["label"] or not r["llm"]["batch_no"] and (find_batch(top, ref) or any(same_batch(c, ref) for c in r["codes"])):  # a label is not checked; or printed without "Batch No."
            r["llm"]["batch_no"] = ref
        r["p1"] = {"ref": ref, "found_by": "OCR" if same_batch(got, ref) or find_batch(top, ref) else "page form" if r["label"] or same_batch(r["b_line"], ref) else "", "ocr_other": batch_tokens(top, ref), "form": got, "qwen": r["b_line"], "said": r.get("b_said", ""),
                   "has_header": True}


def _not_sure(f, rec):
    """The finding stands on a box whose value is not sure. An empty cell is always sure."""
    if not rec or f["error"] in ("Missing signature", "Blank") or not isinstance(f.get("bbox"), list) or len(f["bbox"]) != 4:
        return False
    if f["rule_id"] == "P7" and any(c.get("certain") and c["bbox"] == f["bbox"] and f["finding"].startswith(c["label"]) for c in rec["llm"]["calculations"]):
        return False                                                   # wrong with every value that was read
    x, y = (f["bbox"][0] + f["bbox"][2]) / 2, (f["bbox"][1] + f["bbox"][3]) / 2
    return any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in rec.get("by_hand", []))


def _attendance(cfg, ref, progress):
    """The attendance sheet of this batch: its own one (output/attendance_<batch>.xlsx) before the one in config.ini; another batch's sheet is not used."""
    from rules.attendance import load
    batch = re.sub(r"[^A-Z0-9]", "", (ref or "").upper())
    own, path = ROOT / "output" / f"attendance_{batch}.xlsx", cfg.get("run", "attendance_file", fallback="").strip()
    file = own if batch and own.exists() else ROOT / path if path else None            # an absolute path stays as it is
    sheet = load(file) if file else None
    if sheet and getattr(sheet, "batch", "") and sheet.batch != batch:
        progress(f"      RM-03: attendance not checked - the sheet is for batch {sheet.batch}, this PDF is batch {ref or '?'}")
        return None
    if sheet:
        progress(f"      RM-03: attendance register loaded from {file.name}")
    return sheet


def _same_annexure(records):
    """Pages of one annexure belong together: a page whose batch no. could not be read has the one of the page before / after it."""
    number = lambda r: (re.search(r"(?i)annexure\s*no\.?\s*[|:]\s*([0-9]+-[A-Z0-9-]+)", r["llm"]["page_text"]) or [None, ""])[1]
    for pairs in (zip(records, records[1:]), zip(records[::-1], records[-2::-1])):
        for a, b in pairs:
            if a["llm"]["batch_no"] and not b["llm"]["batch_no"] and number(a) and number(a) == number(b) and abs(a["page_no"] - b["page_no"]) == 1:
                b["llm"]["batch_no"] = a["llm"]["batch_no"]


def turn_back(findings, records):
    """Boxes of a page that was turned upright for reading -> the page as it is stored in the PDF."""
    turns = {r["page_no"]: r.get("turn", 0) for r in records}
    for f in findings:
        b = f.get("bbox")
        for _ in range(turns.get(f["page"], 0) if isinstance(f["page"], int) and isinstance(b, list) and len(b) == 4 else 0):
            b = [1000 - b[3], b[0], 1000 - b[1], b[2]]
        f["bbox"] = b


def apply(pdf, records, total, cfg=None, doc_type="auto", progress=lambda text: None):
    """-> {"errors", "by_hand", "status", "doc_type", "batch"}."""
    import main
    from memory import Memory
    from step3_store.batch_ref import pick_batch_ref
    from rules import engine as rules_check
    if cfg is None:
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(ROOT / "config.ini", encoding="utf-8")
    found_type, n_bmr, n_bpr = rules_check.detect_doc_type(records)
    kind = doc_type if doc_type in ("bmr", "bpr") else found_type
    rules_check.common.DOC_TYPE = kind
    rules = main.load_rules(cfg, kind)
    ref, src = pick_batch_ref(Path(pdf).name, records)
    progress(f"      Document type: {kind.upper()} ({n_bmr} BMR / {n_bpr} BPR header pages) - {len(rules)} rules, batch {ref or '?'} (from {src})")
    _batch(records, ref)
    _same_annexure(records)
    p5 = any(r["check"] == "signature_log" for r in rules)
    assigned, logs = rules_check.p5_assignments(records) if p5 else ({}, {})
    for rec in records:
        rec["p5_boxes"] = [{"index": i, "log_page": lp, "log": logs[lp], "all": logs.get(0)} for lp, idx in assigned.get(rec["page_no"], {}).items() for i in idx]
    if p5 and cfg.getboolean("run", "signature_match", fallback=False):                # signature against the specimen of the log (SigNet, no Qwen)
        progress("      P5: signature match against the signature log specimens ...")
        from rules import p05_signature_match
        p05_signature_match.run(cfg, ROOT, str(pdf), [r for r in records if not r.get("turn")],
                                lambda box, rows: [r for r in rows if rules_check.person_depts(r) & rules_check.box_depts(box)], {lp: lg for lp, lg in logs.items() if lp})
    mem, found = Memory(total, partial=len(records) < total), []
    mem.attendance = _attendance(cfg, ref, progress)
    if mem.attendance:
        from step3_store import who_signed
        who_signed.fill(records, mem.attendance, [r["llm"]["signature_log"] for r in records])
    for rec in records:
        found += rules_check.check_page(rec, mem, rules)
    found += rules_check.check_end(mem, rules)
    signs = {r["page_no"]: [b["bbox"] for b in r["llm"]["sign_boxes"] if b.get("box_from") and b["bbox"]] for r in records}
    for f in found:                                                                     # the mark sits on the sign cell itself
        b = f.get("bbox")
        if b and len(b) == 4 and not f.get("box_from") and isinstance(f["page"], int):
            cell = next((c for c in signs.get(f["page"], []) if max(abs(b[k] - c[k]) for k in (0, 1, 2)) < 2), None)      # the rule only makes it taller
            if cell and f["rule_id"] in ("P2", "P5"):
                f["bbox"], f["box_from"] = list(cell), "ocr+lines"
    by_page, errors, hand = {r["page_no"]: r for r in records}, [], list(mem.dropped)
    for f in found:
        page = f["page"][0] if isinstance(f["page"], list) and f["page"] else f["page"]
        no_error = next((why for rule, finding, why in by_page.get(page, {}).get("no_errors", ()) if (rule, finding) == (f["rule_id"], f["finding"])), None)
        if no_error is not None:                                       # step4_confirm/check_errors.py: seen twice on the page that it is none
            hand.append({**f, "error": "Check by hand", "verified": f"{f['error']}? Second look: {no_error}"})
        elif mem.partial and f["error"] in ("Referenced annexure not attached", "Audit trail review missing"):
            hand.append({**f, "error": "Check by hand", "verified": "only some pages were reviewed: it may be on the other pages"})
        elif _not_sure(f, by_page.get(page)):
            hand.append({**f, "error": "Check by hand", "verified": f"{f['error']}? The written value could not be read for sure"})
        else:
            errors.append(f)
    errors = rules_check.merge_repeats(errors)
    errors += rules_check.release_decisions(errors, mem, rules)
    return {"errors": errors, "by_hand": hand, "status": rules_check.rule_status(rules, errors, mem, True), "doc_type": kind, "batch": ref}


def show(res):
    errors, hand, status = res["errors"], res["by_hand"], res["status"]
    num = lambda r: int(re.sub(r"\D", "", r) or 0)
    for title, items in (("ERRORS", errors), ("CHECK BY HAND", hand)):
        print(f"\n{title} ({len(items)})")
        for f in sorted(items, key=lambda f: num(f["rule_id"])):
            print(f"  {f['rule_id']:<4} page {str(f['page']):<9} {f['error']}: {f['finding'][:150]}\n{'':17}{(f.get('verified') if title != 'ERRORS' else f['reason'])[:190]}")
    print("\nRULES")
    for s in status:
        print(f"  {s['rule']['id']:<4} {s['status']:<12} {s['note']}")
