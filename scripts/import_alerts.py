from collections import Counter
from datetime import datetime
from hashlib import sha256
from itertools import islice
from json import dumps
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy.dialects.postgresql import insert

from app.database.models import Alert


DEFAULT_FILE = (
    Path(__file__).resolve().parents[1]
    / "data" / "incoming" / "alerts_with_hebrew_cities.xlsx"
)
REQUIRED = ("timestamp", "city_he", "city_en")


def cell_text(value):
    return (str(value).strip() or None) if value is not None else None


def parse_timestamp(value):
    if isinstance(value, datetime):
        return value
    return datetime.strptime(value, "%d/%m/%Y %H:%M")


def read_alerts(sheet):
    rows = iter(sheet.values)
    headers = next(rows, ())
    if not set(REQUIRED).issubset(headers):
        raise ValueError("Expected timestamp, city_he, and city_en columns.")

    columns = {name: headers.index(name) for name in REQUIRED}
    id_column = headers.index("alert_id") if "alert_id" in headers else None
    occurrences = Counter()

    for row_number, row in enumerate(rows, start=2):
        if all(value is None for value in row):
            continue
        try:
            timestamp = parse_timestamp(row[columns["timestamp"]])
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"Invalid timestamp at Excel row {row_number}."
            ) from error

        locality_he = cell_text(row[columns["city_he"]])
        locality_en = cell_text(row[columns["city_en"]])
        if locality_he is None:
            raise ValueError(f"Missing city_he at Excel row {row_number}.")
        alert_id = cell_text(row[id_column]) if id_column is not None else None

        if alert_id is None:
            fields = ("workbook", timestamp.isoformat(), locality_he, locality_en)
            occurrences[fields] += 1
            identity = (*fields, occurrences[fields])
        else:
            identity = ("alert", alert_id, locality_he)

        yield {
            "alert_id": alert_id,
            "timestamp": timestamp,
            "locality_he": locality_he,
            "locality_en": locality_en,
            "import_key": sha256(dumps(identity).encode("utf-8")).hexdigest(),
        }


def import_alerts(file_path=DEFAULT_FILE):
    from app.database.connection import SessionLocal

    statement = insert(Alert.__table__).on_conflict_do_nothing(
        constraint="uq_alerts_import_key"
    )
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    processed = 0
    try:
        records = read_alerts(workbook["Alerts"])
        with SessionLocal.begin() as db:
            while batch := list(islice(records, 1_000)):
                db.execute(statement, batch)
                processed += len(batch)
    finally:
        workbook.close()
    return processed


if __name__ == "__main__":
    count = import_alerts()
    print(f"Processed {count:,} alert rows. Existing rows were skipped.")
