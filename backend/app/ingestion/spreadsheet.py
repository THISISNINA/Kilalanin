"""
Batch upload parser — CSV, XLSX and legacy XLS.

Reads an uploaded roster (any of the three formats) into normalized screening
records using the hybrid template:

  Case ID* | Reference / Report ID* | EntityType* (Individual/Corporate) |
  [Individual: Full Name, Date of Birth, Nationality, National ID Number,
   Passport No.] | [Corporate: Entity Name, Registry / Tax ID,
   Country of Registration, Aliases]

The other block may be left entirely blank depending on EntityType — the parser
handles that gracefully and validates each row, returning per-row errors rather
than failing the whole file.

MEMORY DISCIPLINE
Rows are pulled through a generator (`iter_rows`) and validated one at a time, so
a rejected file is abandoned at the row that breaks the limit instead of after
materialising the whole sheet. Exceeding the row cap raises BatchTooLarge rather
than silently truncating: an analyst who uploads 1,500 names and is handed 1,000
screening results with no warning has a compliance gap — 500 unscreened subjects
they believe were checked.
"""

from __future__ import annotations

import csv
import io
from typing import Iterator

from .. import config

# Header aliases → canonical field. All matched case-insensitively.
_COLS = {
    "case id": "client_case_id", "case id*": "client_case_id", "caseid": "client_case_id",
    "reference / report id": "inquiry_ref", "reference / report id*": "inquiry_ref",
    "reference": "inquiry_ref", "report id": "inquiry_ref", "reference id": "inquiry_ref",
    "entitytype": "entity_type", "entitytype*": "entity_type", "entity type": "entity_type",
    "entitytype* (individual/corporate)": "entity_type",
    "entity type (individual/corporate)": "entity_type", "type": "entity_type",
    # individual block
    "full name": "full_name", "name": "full_name", "subject name": "full_name",
    "date of birth": "date_of_birth", "dob": "date_of_birth", "birth date": "date_of_birth",
    "nationality": "nationality", "citizenship": "nationality",
    "national id number": "national_id", "national id": "national_id", "id number": "national_id",
    "passport no.": "passport_no", "passport no": "passport_no", "passport": "passport_no",
    # corporate block
    "entity name": "entity_name", "registered entity name": "entity_name",
    "registry / tax id": "registry_code", "registry/tax id": "registry_code",
    "registry": "registry_code", "tax id": "registry_code",
    "country of registration": "country_registration", "aliases": "aliases",
    "known aliases / trade names": "aliases",
}

TEMPLATE_HEADERS = [
    "Case ID*", "Reference / Report ID*", "EntityType* (Individual/Corporate)",
    "Full Name", "Date of Birth", "Nationality", "National ID Number", "Passport No.",
    "Entity Name", "Registry / Tax ID", "Country of Registration", "Aliases",
]

# Kept as a module alias so existing importers keep working; the tunable of
# record is config.BATCH_MAX_ROWS.
MAX_ROWS = config.BATCH_MAX_ROWS


class BatchTooLarge(ValueError):
    """The roster exceeds the row cap. Carries the cap for the caller's 400."""

    def __init__(self, max_rows: int) -> None:
        self.max_rows = max_rows
        super().__init__(
            f"This file exceeds the {max_rows:,}-row limit for a single upload. "
            f"Split it into files of {max_rows:,} rows or fewer and upload them separately."
        )


class BatchUnreadable(ValueError):
    """The file could not be decoded as CSV/XLSX/XLS at all."""


def _parse_dob(raw: str | None):
    if not raw:
        return None
    raw = str(raw).strip()
    import re
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", raw)      # YYYY-MM-DD
    if m:
        return {"year": m.group(1), "month": m.group(2), "day": m.group(3)}
    m = re.match(r"^(\d{1,2})[/.](\d{1,2})[/.](\d{4})", raw)  # DD/MM/YYYY
    if m:
        return {"day": m.group(1), "month": m.group(2), "year": m.group(3)}
    return None


def _rows_from_csv(data: bytes) -> Iterator[list[str]]:
    # csv.reader over a stream yields one row at a time; only the decoded text is
    # held, never a list of every parsed row.
    text = data.decode("utf-8-sig", errors="replace")
    yield from csv.reader(io.StringIO(text))


def _rows_from_xlsx(data: bytes) -> Iterator[list[str]]:
    import openpyxl
    # read_only + values_only streams the sheet's XML rather than building a cell
    # object graph — the difference between ~10 MB and hundreds of MB of RAM on a
    # large roster. Closing the workbook releases the parser's buffers.
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.active
        for row in ws.iter_rows(values_only=True):
            yield ["" if c is None else str(c) for c in row]
    finally:
        wb.close()


def _rows_from_xls(data: bytes) -> Iterator[list[str]]:
    import xlrd
    # Legacy .xls has no streaming reader — xlrd builds the whole book in memory.
    # The upload size cap is the real protection for this format; we still yield
    # row-by-row so the caller's early abort avoids building records on top of it.
    book = xlrd.open_workbook(file_contents=data)
    try:
        sheet = book.sheet_by_index(0)
        for r in range(sheet.nrows):
            yield ["" if v is None else str(v) for v in sheet.row_values(r)]
    finally:
        book.release_resources()


def iter_rows(filename: str, data: bytes) -> Iterator[list[str]]:
    """Yield raw rows from a CSV / XLSX / XLS upload, one at a time."""
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        return _rows_from_xlsx(data)
    if name.endswith(".xls"):
        return _rows_from_xls(data)
    return _rows_from_csv(data)


def parse_upload(filename: str, data: bytes, max_rows: int | None = None) -> dict:
    """Parse an uploaded file into {records, errors, count}.

    `records` are ScreenIn-shaped dicts ready to POST to /v1/screen/batch;
    `errors` list per-row validation problems (blank-field logic is tolerated).

    Raises BatchTooLarge if the roster has more than `max_rows` data rows, and
    BatchUnreadable if the file can't be decoded. Both are the caller's 400.
    """
    cap = config.BATCH_MAX_ROWS if max_rows is None else max_rows
    try:
        rows = iter_rows(filename, data)
        # Skip fully-blank rows without materialising the sheet.
        rows = (r for r in rows if any((c or "").strip() for c in r))
        try:
            header_row = next(rows)
        except StopIteration:
            return {"records": [], "errors": [{"row": 0, "error": "The file is empty."}], "count": 0}
    except BatchTooLarge:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BatchUnreadable(f"Could not read file: {exc}") from exc

    header = [(_COLS.get((h or "").strip().lower())) for h in header_row]
    records, errors = [], []
    seen = 0
    for i, raw in enumerate(rows, start=2):
        seen += 1
        if seen > cap:
            # Reject the upload outright. Truncating here would hand back a
            # partial result the analyst has no way to distinguish from a
            # complete one — subjects would go unscreened silently.
            raise BatchTooLarge(cap)
        row = {header[j]: (raw[j] if j < len(raw) else "") for j in range(len(header)) if header[j]}
        etype_raw = (row.get("entity_type") or "").strip().lower()
        is_corp = etype_raw.startswith("corp") or etype_raw in ("entity", "company", "business")
        subject_type = "entity" if is_corp else "individual"

        problems = []
        if not (row.get("client_case_id") or "").strip():
            problems.append("missing Case ID")
        if not (row.get("inquiry_ref") or "").strip():
            problems.append("missing Reference / Report ID")
        if not etype_raw:
            problems.append("missing EntityType")

        if is_corp:
            name_val = (row.get("entity_name") or "").strip()
            if not name_val:
                problems.append("missing Entity Name")
            rec = {
                "subject_type": "entity", "full_name": name_val,
                "registry_code": (row.get("registry_code") or "").strip() or None,
                "country_registration": (row.get("country_registration") or "").strip() or None,
                "aliases": [a.strip() for a in (row.get("aliases") or "").split(",") if a.strip()],
            }
        else:
            name_val = (row.get("full_name") or "").strip()
            if not name_val:
                problems.append("missing Full Name")
            rec = {
                "subject_type": "individual", "full_name": name_val,
                "date_of_birth": _parse_dob(row.get("date_of_birth")),
                "nationality": (row.get("nationality") or "").strip() or None,
                "national_id": (row.get("national_id") or "").strip() or None,
                "passport_no": (row.get("passport_no") or "").strip() or None,
            }

        rec["client_case_id"] = (row.get("client_case_id") or "").strip() or None
        rec["inquiry_ref"] = (row.get("inquiry_ref") or "").strip() or None

        if problems:
            errors.append({"row": i, "subject": name_val or "(blank)", "error": "; ".join(problems)})
            continue
        records.append(rec)

    return {"records": records, "errors": errors, "count": len(records), "rows_read": seen}
