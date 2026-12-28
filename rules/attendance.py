"""RM-03: Attendance register loader and lookup.

Reads an Excel file (one column per batch date) built by HR / admin and answers:
  attendance.check(name, sign_date) -> (status, emp_id, matched_name) or None

Expected column layout (see output/attendance_register_dummy.xlsx for reference):
  Emp. ID | Employee Name | Department | Role | DD/MM/YYYY … | Remarks
  Values: 'Shift A', 'Shift B', 'Shift C', 'Absent', 'Leave', 'Weekly Off', '-'

Configure in config.ini:
  [run]
  attendance_file = input/attendance_ZE40012.xlsx
"""
import re
from datetime import date as _date
from pathlib import Path

try:
    import openpyxl
    _HAVE_OPENPYXL = True
except ImportError:
    _HAVE_OPENPYXL = False

SHIFT_HOURS = {
    "shift a": (6, 14),
    "shift b": (14, 22),
    "shift c": (22, 30),   # 22:00–06:00 next day: use 30 for arithmetic
}
PRESENT_STATUSES  = {"shift a", "shift b", "shift c"}
ABSENT_STATUSES   = {"absent", "leave", "weekly off"}


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _parse_date_col(header):
    m = re.search(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", str(header or ""))
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    y += 2000 if y < 100 else 0
    try:
        return _date(y, mo, d)
    except ValueError:
        return None


def _name_score(written, full_name):
    """How well a written name / initials matches a full name. 0 = no match."""
    from collections import Counter
    t = re.sub(r"[^a-z]", "", str(written or "").lower())
    if len(t) < 2:
        return 0
    words = [w for w in re.findall(r"[a-z]+", full_name.lower()) if len(w) > 1]
    if not words:
        return 0
    initials = "".join(w[0] for w in words)
    if t == initials:
        return 2
    if len(t) >= 3 and any(w.startswith(t) or (len(w) >= 3 and t.startswith(w)) for w in words):
        return 3
    if len(t) >= 4 and t in "".join(words):
        return 1
    # fuzzy: OCR often garbles handwritten signatures ("Nutm", "Nitrm" for "Nutan").
    # tier-1: same first letter + length within 2 + >=40% bag overlap in one name word
    # tier-2: >=70% bag overlap in one name word (no other requirement)
    if len(t) >= 3:
        ct = Counter(t)
        for w in words:
            if len(w) < 3:
                continue
            cw = Counter(w)
            overlap = sum(min(ct[c], cw[c]) for c in ct) / len(t)
            if overlap >= 0.70:
                return 1
            if t[0] == w[0] and abs(len(t) - len(w)) <= 2 and overlap >= 0.40:
                return 1
    return 0


class AttendanceRegister:
    def __init__(self, employees):
        self._employees = employees   # list of {emp_id, name, attendance: {date -> status}}

    def check(self, name, sign_date):
        """Return (status, emp_id, matched_name) if the name matches an employee and that employee
        has an attendance entry for sign_date; else None.
        status is lowercase: 'shift a' / 'absent' / 'leave' / 'weekly off'."""
        best, best_score = None, 0
        for emp in self._employees:
            score = _name_score(name, emp["name"])
            if score > best_score:
                best, best_score = emp, score
        if best is None or best_score == 0:
            return None
        status = best["attendance"].get(sign_date)
        if status is None:
            return None
        return status, best["emp_id"], best["name"]

    def shift_hours(self, status):
        """(start_hour, end_hour) for a shift status, else None. Shift C end = 30 (06:00 next day)."""
        return SHIFT_HOURS.get(str(status or "").lower())


def load(path):
    """Load an attendance Excel file; return AttendanceRegister or None on failure."""
    if not _HAVE_OPENPYXL:
        return None
    p = Path(path)
    if not p.exists():
        return None
    try:
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.values)
        wb.close()
    except Exception:
        return None
    if len(rows) < 3:
        return None
    # find the header row (contains 'Employee Name' or 'Emp. ID')
    hdr_idx = None
    for i, row in enumerate(rows):
        if any("employee" in _norm(str(c or "")) or "empid" in _norm(str(c or "")) for c in row):
            hdr_idx = i
            break
    if hdr_idx is None:
        return None
    hdr = rows[hdr_idx]
    id_col = name_col = dept_col = None
    date_cols = {}
    for ci, h in enumerate(hdr):
        hn = _norm(str(h or ""))
        if re.match(r"emp.*id", hn) or hn in ("empid", "employeeid"):
            id_col = ci
        elif "employee" in hn and "name" in hn:
            name_col = ci
        elif hn.startswith("dep"):
            dept_col = ci
        d = _parse_date_col(h)
        if d:
            date_cols[ci] = d
    if not date_cols or name_col is None:
        return None
    employees = []
    for row in rows[hdr_idx + 1:]:
        if not row or all(c is None for c in row):
            if employees:
                break                                  # end of the table: the legend lines below are not people
            continue
        name = str(row[name_col] or "").strip() if name_col < len(row) else ""
        if not name:
            continue
        emp_id = row[id_col] if id_col is not None and id_col < len(row) else None
        attendance = {}
        for ci, d in date_cols.items():
            val = str(row[ci] or "").strip().lower() if ci < len(row) else ""
            if val and val != "-":
                attendance[d] = val
        employees.append({"emp_id": emp_id, "name": name, "attendance": attendance,
                          "department": str(row[dept_col] or "").strip() if dept_col is not None and dept_col < len(row) else ""})
    if not employees:
        return None
    reg = AttendanceRegister(employees)
    # the batch this register was made for: title line 'Batch No.: ZE40012 | Product: ...' above the header
    m = next((re.search(r"(?i)batch\s*no\.?\s*[:\-]\s*([A-Z0-9]+)", str(c)) for row in rows[:hdr_idx] for c in row
              if c and re.search(r"(?i)batch\s*no\.?\s*[:\-]\s*[A-Z0-9]", str(c))), None)
    reg.batch = m.group(1).upper() if m else ""
    return reg
