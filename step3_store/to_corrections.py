"""Step 3: corrected values for P13, from the second look."""
import re

from step2_read.clean import DATE, norm


def _sign_date(new, pg):
    """"20106" = 20/06, the date of a signature on this page, with its slash read as a 1: no changed value."""
    m = re.fullmatch(r"(\d{2})[1/|]?(\d{2})(?:[1/|]?(?:20)?\d{2})?", new.strip())
    if not m or len(re.sub(r"\D", "", new)) < 5:
        return False
    days = {tuple(int(x) for x in re.split(r"\D+", d.group(0).strip())[:2]) for c in pg["cells"] if c["n"] is not None and (d := DATE.search(c["value"] or ""))}
    return (int(m[1]), int(m[2])) in days

def corrections(pg):
    """-> (corrections, boxes that a person has to check)."""
    out, unsure = [], []
    if pg["r"].get("struck") == "full":                      # the whole page is cancelled: nothing on it is corrected
        return out, unsure
    for x in pg["look"].get("changes") or []:
        if _sign_date(x["new"], pg):
            continue
        c = next((k for k in pg["cells"] if k["n"] == x["cell"]), None)
        signed = x["signed"] == "y"
        out.append({"field": " / ".join(t for t in (c["left"][:60], (c["above"] or c["head"])[:40]) if t) if c else "entry", "old_value": x["old"], "new_value": x["new"], "method": "strike",
                    "initials": signed, "reason": "" if x["reason"] == "-" else x["reason"], "date": "" if x["date"] == "-" else x["date"], "asterisk": x["asterisk"] == "y",
                    "evidence": f"'{x['old']}' is crossed out, '{x['new']}' stands beside it", "confidence": "high", "bbox": x["box"], "box_from": "ocr+lines"})
        part = norm(x["old"]).startswith(norm(x["new"])) and len(norm(x["new"])) < len(norm(x["old"]))       # "3" for the new value of "3.904": not read to its end
        if not x["sure"] or not x["new_sure"] or part:
            unsure.append(x["box"])
    return out, unsure
