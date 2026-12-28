"""The result of a line clearance, 'found to be (Satisfactory / Not Satisfactory)', as written by hand (P16)."""
import re
from difflib import SequenceMatcher

LABEL = re.compile(r"(?i)found\s+to\s+be|satisf\w*\W*/\W*not\s*satisf|\bnot\s*satisf\w*\s*\)")      # not the note 'is found not satisfactory than ...'


def meaning(text):
    """'Satisfactory' -> "satisfactory", 'Not Satisfactory' -> "not_satisfactory", anything else (also the printed choice of both) -> ""."""
    if LABEL.search(str(text or "")):
        return ""
    words = re.findall(r"[a-z]+", str(text or "").lower())
    stem = [re.sub(r"^(not|non|un|dis)(?=s)", "", w) for w in words]
    if not any(re.match(r"sati[sf]f?", w) or SequenceMatcher(None, w, "satisfactory").ratio() >= 0.7 for w in stem):
        return ""
    return "not_satisfactory" if stem != words or any(w in ("not", "no", "non", "un") for w in words) else "satisfactory"
