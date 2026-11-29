"""Convert the SOP PDFs into rules JSON (and RULES.md).

    python tools/sop_to_json.py                 # read "BMR REVITALIZATION/", update rules/sop/ and docs/RULES.md
    python tools/sop_to_json.py --sop-dir <folder>
    python tools/sop_to_json.py --dry-run       # show what would change, write nothing

What it does
  1. Reads every SOP PDF of 0302-SOP-QA-00139 (main SOP + annexures) - digital text, no OCR.
  2. Takes the document details (number, title, version) from the PDF header.
  3. Takes every check point word for word:
       - Annexures -01..-06 (review sheets): numbered points, GDP sub-points a)..f), extra checkpoints.
       - Main SOP: the procedure clauses 6.x.
     Annexures -07/-08/-09 are blank tables with no numbered points; their rules are kept as they are.
  4. Merges into rules/<file>.json:
       - existing rule  -> only "sop_text" (exact SOP wording) and the source version are updated;
                           check_by / method / severity / params you set are never overwritten
       - new check point -> added with "needs_review": true (fill check_by / method / severity)
       - rule no longer in the SOP -> reported (not deleted)
  5. Regenerates RULES.md from the JSON.
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent      # project root (this file is in tools/)
SOP_NO = "0302-SOP-QA-00139"

# annexure code -> rules file name (existing files are matched by this prefix)
FILE_NAMES = {
    "": f"{SOP_NO}_procedure.json",
    "01": f"{SOP_NO}-01_dispensing.json",
    "02": f"{SOP_NO}-02_granulation.json",
    "03": f"{SOP_NO}-03_compression.json",
    "04": f"{SOP_NO}-04_coating.json",
    "05": f"{SOP_NO}-05_inspection.json",
    "06": f"{SOP_NO}-06_packing.json",
    "07": f"{SOP_NO}-07_bmr_reconciliation.json",
    "08": f"{SOP_NO}-08_bpr_reconciliation.json",
    "09": f"{SOP_NO}-09_page_availability.json",
}
CHECKLIST_ANNEXURES = {"01", "02", "03", "04", "05", "06"}

NOISE = re.compile(
    r"^(Complies/?\s*Does|not|not\s*comply(/\s*NA)?|comply/?|NA|\d{1,2}|"
    r"Observation|Sr\.?|No\.?|Check ?Points?|Production|QA|Cont\W*|Annexure (No\.?|Title)|Version No\.?|"
    r"CURRENT|4\.0,?|5\.0,?|3\.0,?|Name of Product:?|Batch No\.?:?|ZYDUS LIFESCIENCES LIMITED|"
    r"0302-SOP-QA-00139-0\d)$", re.I)


# ---------------------------------------------------------------- PDF reading
def read_pdf(path):
    """Return (metadata, list of body lines) - signature and document-history pages are skipped."""
    doc = pymupdf.open(path)
    full = "\n".join(p.get_text() for p in doc)
    meta = {
        "document": re.search(r"Document Number:\s*(\S+)", full).group(1),
        "title": re.sub(r"\s+", " ", re.search(r"Title:\s*(.+?)\s*Document Number:", full, re.S).group(1)).strip(),
        "version": re.search(r"Version:\s*([\d.]+)", full).group(1),
        "effective_date": (re.search(r"Effective Date:\s*(\S+)", full) or [None, None])[1],
    }
    lines = []
    for page in doc:
        text = page.get_text()
        if any(k in text for k in ("Electronic Signatures", "Document History", "Reason for Revision", "Prepared On:")):
            continue                                    # signature / revision-history pages
        in_footer = in_header = False
        for line in text.splitlines():
            line = re.sub(r"[\uf0b7\u2022\u00b7\ufffd]", " ", line).strip()   # bullets / bad glyphs
            line = re.sub(r"\s+", " ", line)
            if not line:
                continue
            # page footer "Uncontrolled Copy ... Effective" and repeated page header
            if line.startswith("Uncontrolled Copy"):
                in_footer = True
            if line == "STANDARD OPERATING PROCEDURE":
                in_header = True
            if in_footer or in_header:
                if line == "Effective":
                    in_footer = False
                if line.startswith("Department:"):
                    in_header = False
                continue
            if line != meta["title"]:                   # repeated "Annexure Title" on each page
                lines.append(line)
    return meta, lines


def parse_checklist(lines):
    """Review-sheet annexure -> {point: text}. Sub-points become '2a', '2b'..., extra checkpoints 'COA1'."""
    points, order = {}, []
    current, parent, parent_text, in_extra = None, None, "", False
    for line in lines:
        if line.startswith("Reviewed by") or line.startswith("Remarks"):
            current = None
            continue
        if re.match(r"^\*?Checkpoint for verification", line, re.I):
            in_extra, current = True, None
            continue
        if line.startswith("Verified By"):              # end of the extra checkpoint block
            current = None
            continue
        if line.startswith("Title:") or NOISE.match(line):
            continue
        m = re.match(r"^(\d{1,2})\.\s*(.*)$", line)
        if m and int(m.group(1)) <= 40:
            num = m.group(1)
            key = f"COA{num}" if in_extra else num
            points[key], current, parent, parent_text = m.group(2), key, key, m.group(2)
            order.append(key)
            continue
        m = re.match(r"^([a-f])\)\s*(.*)$", line)
        if m and parent:
            key = f"{parent}{m.group(1)}"
            points[key] = m.group(2)
            order.append(key)
            current = key
            continue
        if current:
            points[current] = (points[current] + " " + line).strip()
            if current == parent:
                parent_text = points[current]
    # a point that has sub-points is only a heading: keep the sub-points, prefix them with the heading
    result = {}
    for key in order:
        subs = [k for k in order if re.fullmatch(rf"{key}[a-f]", k)]
        if subs:
            continue
        head = re.match(r"^(\d+)[a-f]$", key)
        text = points[key]
        if head and head.group(1) in points:
            text = f"{points[head.group(1)]} - {text}"
        result[key] = clean(text)
    return result


def parse_procedure(lines):
    """Main SOP -> {'6.1': text, ...} for the procedure section."""
    text = " ".join(lines)
    body = text.split("6.0 PROCEDURE", 1)[-1].split("7.0 ANNEXURE", 1)[0]
    body = re.sub(r"STANDARD OPERATING PROCEDURE.*?Department: Quality Assurance", " ", body)
    body = re.sub(r"Uncontrolled Copy Print Date.*?Effective", " ", body)
    parts = re.split(r"\s(6\.\d{1,2})\s", " " + body + " ")
    clauses = {}
    for i in range(1, len(parts) - 1, 2):
        clauses[parts[i]] = clean(parts[i + 1])
    return clauses


def clean(text):
    text = re.sub(r"(Complies/?\s*Does\s*)?not\s*comply/?\s*(NA)?", " ", text)     # tick-box text
    text = re.sub(r"\s+", " ", text).strip(" .;")
    text = re.sub(r"\bi\s*n\s*c\s*a\s*s\s*e\s*i\s*f\s*a\s*n\s*y\b", "in case if any", text)   # spaced-out PDF text
    return re.sub(r"\s*-\s*\n", "-", text)


# ---------------------------------------------------------------- merge into JSON
def rule_id(code, point):
    if code == "":
        return f"SOP-{point}"
    m = re.match(r"^(\d+)([a-f]?)$", point)
    return f"{code}-{int(m.group(1)):02d}{m.group(2)}" if m else f"{code}-{point}"


def merge(code, meta, points, rules_dir, dry_run):
    path = rules_dir / FILE_NAMES[code]
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "source": {}, "notes": [], "rules": []}
    src = data["source"]
    changes = []
    for k in ("document", "title", "version"):
        if src.get(k) != meta[k]:
            changes.append(f"source.{k}: {src.get(k)!r} -> {meta[k]!r}")
            src[k] = meta[k]
    src["effective_date"] = meta["effective_date"]

    by_id = {r["id"]: r for r in data["rules"]}
    found = set()
    for point, text in points.items():
        if code == "":
            # procedure rules use ids like SOP-6.15a -> clause 6.15
            targets = [r for r in data["rules"] if re.fullmatch(rf"SOP-{re.escape(point)}[a-z]?", r["id"])]
        else:
            rid = rule_id(code, point)
            targets = [by_id[rid]] if rid in by_id else []
            if not targets:
                new = {"id": rid, "sop_point": point, "check": text, "sop_text": text,
                       "check_by": "", "method": "", "severity": "", "needs_review": True}
                data["rules"].append(new)
                targets = [new]
                changes.append(f"NEW rule {rid}: {text[:70]}")
        for r in targets:
            found.add(r["id"])
            if r.get("sop_text") != text:
                r["sop_text"] = text
    if code in CHECKLIST_ANNEXURES:
        missing = [r["id"] for r in data["rules"]
                   if r["id"] not in found and not r["id"].endswith("SIGN")]
        changes += [f"rule {rid} not found in the SOP text (kept - please check)" for rid in missing]

    if not dry_run:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path.name, len(points), changes


# ---------------------------------------------------------------- RULES.md
def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_rules_md(rules_dir, out_path):
    files = sorted(rules_dir.glob("*.json"))
    docs = sorted(((f, json.loads(f.read_text(encoding="utf-8"))) for f in files),
                  key=lambda x: (x[1]["source"]["document"] != SOP_NO, x[1]["source"]["document"]))
    rules = [r for _, d in docs for r in d["rules"]]
    by, sev = Counter(r.get("check_by") for r in rules), Counter(r.get("severity") for r in rules)
    out = [
        "# Batch Record Review Rules", "",
        f"Rules extracted from SOP **{SOP_NO}** and its Annexures I-IX. "
        "Generated by `tools/sop_to_json.py` from the JSON files in `rules/sop/` - edit the JSON, not this file.", "",
        "## Summary", "",
        f"- **Total rules:** {len(rules)}",
        f"- **Checked by:** Python {by['python']} · Python + LLM {by['python+llm']} · LLM {by['llm']}"
        + (f" · not set {by['']}" if by[""] else ""),
        f"- **Severity (proposed - QA to confirm):** Critical {sev['Critical']} · Major {sev['Major']} · Minor {sev['Minor']}",
        "", "| Document | Title | Version | Stage | Rules |", "|---|---|---|---|---|",
    ]
    for f, d in docs:
        s = d["source"]
        out.append(f"| [{s['document']}](#{s['document'].lower()}) | {cell(s['title'])} | {s['version']} | "
                   f"{cell(s.get('stage', ''))} | {len(d['rules'])} |")
    out += ["", "### Columns", "",
            "- **ID** - annexure number + SOP point (`02-15` = Annexure II, point 15).",
            "- **Check** - the rule in short; the exact SOP wording is in `sop_text` in the JSON.",
            "- **Checked by** - `python` code only · `llm` LLM judgement · `python+llm` LLM reads, Python decides.",
            "- **Severity** - proposed; the SOP does not define severity.", ""]
    for f, d in docs:
        s = d["source"]
        out += [f"## {s['document']}", "",
                f"**{s['title']}** - version {s['version']} - stage: {s.get('stage', '')} - file: `rules/sop/{f.name}`", ""]
        if s.get("scope_keywords"):
            out += [f"Applies only to pages containing: {', '.join(s['scope_keywords'])}", ""]
        out += ["| ID | SOP point | Check | Checked by | Severity |", "|---|---|---|---|---|"]
        for r in d["rules"]:
            flags = (" *(NA allowed)*" if r.get("allow_na") else "") + (" **(needs review)**" if r.get("needs_review") else "")
            out.append(f"| `{r['id']}` | {cell(r['sop_point'])} | {cell(r['check'])}{flags} | "
                       f"{r.get('check_by', '')} | {r.get('severity', '')} |")
        out.append("")
    out_path.write_text("\n".join(out), encoding="utf-8")
    return len(rules)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Convert SOP PDFs to rules JSON + RULES.md")
    ap.add_argument("--sop-dir", default=str(BASE / "BMR REVITALIZATION"))
    ap.add_argument("--rules-dir", default=str(BASE / "rules" / "sop"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sop_dir, rules_dir = Path(args.sop_dir), Path(args.rules_dir)
    rules_dir.mkdir(exist_ok=True)

    for pdf in sorted(sop_dir.glob(f"{SOP_NO}*.pdf")):
        m = re.fullmatch(rf"{SOP_NO}(?:-(\d\d))?", pdf.stem)
        if not m:
            continue
        code = m.group(1) or ""
        meta, lines = read_pdf(pdf)
        if code == "":
            points = parse_procedure(lines)
        elif code in CHECKLIST_ANNEXURES:
            points = parse_checklist(lines)
        else:
            points = {}            # -07/-08/-09: table forms, rules maintained by hand
        name, n, changes = merge(code, meta, points, rules_dir, args.dry_run)
        print(f"{pdf.name:32s} v{meta['version']:4s} {n:3d} points -> {name}")
        for c in changes:
            print(f"    - {c}")

    if not args.dry_run:
        n = write_rules_md(rules_dir, BASE / "docs" / "RULES.md")
        print(f"\nRULES.md written ({n} rules)")


if __name__ == "__main__":
    main()
