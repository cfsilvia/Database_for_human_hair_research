"""Import the Medicines workbook into the drugs reference table."""

import argparse
from pathlib import Path
import re
import sys

from openpyxl import load_workbook
from sqlalchemy.dialects.postgresql import insert

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.database.models import Drug


DEFAULT_FILE = PROJECT_ROOT / "data" / "incoming" / "Medicines classified.xlsx"
FIELDS = {
    "registration_number": "מספר רישום",
    "name_he": "שם מסחרי בעברית",
    "name_en": "שם מסחרי באנגלית",
    "active_ingredients": "מרכיב פעיל",
    "atc_main_group_code": "ATC main group code",
    "atc_main_group": "ATC main group",
    "atc_therapeutic_subgroup_code": "ATC therapeutic subgroup code",
    "atc_therapeutic_subgroup": "ATC therapeutic subgroup",
    "atc_chemical_subgroup_code": "ATC chemical subgroup code",
    "atc_chemical_subgroup": "ATC chemical subgroup",
    "atc_product_code": "ATC product code",
    "atc_product_class": "ATC product class",
    "atc_classification_status": "ATC classification status",
    "candidate_atc_codes": "Candidate ATC codes",
}


# Input: Path or file-like object for an Excel workbook with a Medicines sheet.
# Output: List of validated drug records as dictionaries keyed by database field.
def read_drugs(file_path):
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    try:
        if "Medicines" not in workbook.sheetnames:
            raise ValueError("Missing Medicines sheet.")
        rows = workbook["Medicines"].iter_rows(values_only=True)
        headers = next(rows, ())
        for header in FIELDS.values():
            if headers.count(header) != 1:
                raise ValueError(f"Expected exactly one Medicines header named {header!r}.")
        indexes = {field: headers.index(header) for field, header in FIELDS.items()}

        records = []
        seen = set()
        for row_number, row in enumerate(rows, start=2):
            if all(value is None for value in row):
                continue
            raw_number = row[indexes["registration_number"]]
            number = "".join(raw_number.split()) if isinstance(raw_number, str) else ""
            if not re.fullmatch(r"[0-9]+", number):
                raise ValueError(f"Invalid registration number at Excel row {row_number}.")
            if number in seen:
                raise ValueError(f"Duplicate registration number at Excel row {row_number}: {number}.")
            seen.add(number)

            record = {}
            for field, index in indexes.items():
                value = row[index]
                record[field] = (str(value).strip() or None) if value is not None else None
            record["registration_number"] = number
            records.append(record)

        if not records:
            raise ValueError("No medicine records found.")
        return records
    finally:
        workbook.close()


# Input: Excel workbook path or file-like object and an optional database session factory.
# Output: Number of drug records inserted or updated in one transaction.
def import_drugs(file_path, *, session_factory=None):
    records = read_drugs(file_path)
    if session_factory is None:
        from app.database.connection import SessionLocal

        session_factory = SessionLocal

    statement = insert(Drug.__table__)
    statement = statement.on_conflict_do_update(
        index_elements=[Drug.registration_number],
        set_={field: statement.excluded[field] for field in FIELDS
              if field != "registration_number"},
    )
    with session_factory.begin() as db:
        db.execute(statement, records)
    return len(records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, nargs="?", default=DEFAULT_FILE)
    count = import_drugs(parser.parse_args().file_path)
    print(f"Imported {count} medicine reference records (inserted or updated).")
