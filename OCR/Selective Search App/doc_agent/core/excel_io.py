"""
core/excel_io.py - read the user's parameter Excel into a clean list.

Generic idea:
  * A "header row" is any row containing a cell like "Parameter" (names come from config).
  * The non-empty row just ABOVE a header row is the "stage" (group) title,
    e.g. "Dispensing", "Co-sift I".
  * Rows below a header row, with text in the Parameter column, are parameters
    of that stage - until the next stage title.
Nothing here knows about BMRs; all settings are passed in from config.py.
"""
import json
from dataclasses import dataclass, asdict
from pathlib import Path

import openpyxl


@dataclass
class ParamRequest:
    id: str                 # unique id, e.g. "P007"
    stage: str              # group title above the header row, e.g. "Co-sift I"
    name: str               # parameter name as typed by the user
    is_calculated: bool     # True if the name says "(calculated)"
    sheet: str              # where to write the answer back
    row: int                # Excel row number (1-based)
    cols: dict              # {"value": 2, "unit": 3, "page": 4, "section": 5} (1-based)


def _norm(v):
    """Cell value -> clean lower-case string ('' for empty)."""
    return str(v).strip().lower() if v is not None else ""


def _header_columns(row_values, col_names):
    """If this row is a header row, return {logical_name: column_number}, else None."""
    found = {}
    for idx, cell in enumerate(row_values, start=1):
        text = _norm(cell)
        for logical, accepted in col_names.items():
            if text in accepted and logical not in found:
                found[logical] = idx
    # It is a header row only if it has at least the Parameter and Value columns.
    return found if {"parameter", "value"} <= found.keys() else None


def read_parameters(xlsx_path, sheet, columns, calculated_markers):
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    markers = [m.lower() for m in calculated_markers]

    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    header_rows = {}                      # row_number -> column map
    for i, r in enumerate(rows, start=1):
        cols = _header_columns(r, columns)
        if cols:
            header_rows[i] = cols

    # A stage title = the closest non-empty row directly above a header row.
    stage_title_rows = {}
    for h in header_rows:
        j = h - 1
        while j >= 1 and not any(_norm(c) for c in rows[j - 1]):
            j -= 1
        if j >= 1:
            first_text = next((str(c).strip() for c in rows[j - 1] if _norm(c)), "")
            stage_title_rows[j] = first_text

    if not header_rows:
        return _read_plain_list(rows, ws.title, markers)

    params, stage, cols = [], "(no stage)", None
    for i, r in enumerate(rows, start=1):
        if i in header_rows:              # entering a new block
            cols = header_rows[i]
            continue
        if i in stage_title_rows:         # title of the NEXT block
            stage = stage_title_rows[i]
            continue
        if cols is None:                  # before the first header row
            continue
        name = r[cols["parameter"] - 1] if len(r) >= cols["parameter"] else None
        if not _norm(name):
            continue
        name = str(name).strip()
        params.append(ParamRequest(
            id=f"P{len(params) + 1:03d}",
            stage=stage,
            name=name,
            is_calculated=any(m in name.lower() for m in markers),
            sheet=ws.title,
            row=i,
            cols={k: v for k, v in cols.items() if k != "parameter"},
        ))
    return params


def _read_plain_list(rows, sheet_title, markers):
    """
    Plain list layout: one parameter name per row in the first non-empty column,
    no header rows, no stages. Order and repeated names are kept.
    """
    params = []
    for i, r in enumerate(rows, start=1):
        name = next((str(c).strip() for c in r if c is not None and str(c).strip()), "")
        if not name:
            continue
        params.append(ParamRequest(
            id=f"P{len(params) + 1:03d}", stage="", name=name,
            is_calculated=any(m in name.lower() for m in markers),
            sheet=sheet_title, row=i, cols={}))
    return params


def header_row_numbers(xlsx_path, sheet, columns):
    """Row numbers of all 'Parameter | Value | ...' header rows (for the output file)."""
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    return [i for i, r in enumerate(ws.iter_rows(values_only=True), start=1)
            if _header_columns(list(r), columns)]


def save_parameters(params, out_path):
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps([asdict(p) for p in params], indent=2), encoding="utf-8")
