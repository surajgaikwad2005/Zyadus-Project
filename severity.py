"""Rule severities from rules/severity.yaml (Critical / Major / Minor) - one place for the business to change them.
Read fresh on every call, so an edited file is used at once (web page) and by the next review (reports)."""
from pathlib import Path

import yaml

LEVELS = ("Critical", "Major", "Minor")
FILE = Path(__file__).resolve().parent / "rules" / "severity.yaml"


def load():
    """{rule id: severity} from the YAML file; a missing / broken file or a wrong value is skipped (never a crash)."""
    try:
        data = yaml.safe_load(FILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        print(f"  ! {FILE.name} not read: {e}")
        return {}
    out = {}
    for rid, sev in (data.items() if isinstance(data, dict) else []):
        s = str(sev or "").strip().capitalize()
        if s in LEVELS:
            out[str(rid).strip()] = s
        else:
            print(f"  ! {FILE.name}: '{rid}: {sev}' is not Critical / Major / Minor - ignored")
    return out


def apply(rules):
    """Set each rule's 'severity' from the YAML file (in place) and return the rules."""
    sev = load()
    for r in rules:
        if r.get("id") in sev:
            r["severity"] = sev[r["id"]]
    return rules
