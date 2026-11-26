"""Classify answers using the saved ICD-11 catalog, or upload a catalog workbook."""

import argparse
import json
from pathlib import Path
import sys

from openpyxl import load_workbook
from sqlalchemy import delete, insert, select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from app.analysis.diagnoses import (
    DIAGNOSIS_VARIANTS, build_diagnosis_matcher, diagnosis_answer, get_diagnosis_responses,
    get_diagnosis_variant_ids, get_stored_icd11_catalog, load_icd11_catalog, lock_diagnosis_refresh,
    refresh_diagnosis_classifications,
)
from app.database.models import ICD11Diagnosis, ICD11Group, Participant, ResponseDiagnosis


DEFAULT_FILE = PROJECT_ROOT / "data" / "incoming" / "ICD11_Diagnosis_Inventory.xlsx"


# Read the optional Participants export into a dictionary of answers by subject ID.
def read_reference_export(path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if "Participants" not in workbook:
            raise ValueError("Reference export must contain a Participants sheet.")
        rows = workbook["Participants"].values
        for row_number, row in enumerate(rows, 1):
            if row_number > 5:
                raise ValueError("Could not find the subject ID and diagnosis answer headings.")
            ids = [i for i, value in enumerate(row) if isinstance(value, str)
                   and value.strip().casefold() in {"participant/subject_id", "subject_id", "subject id"}]
            if ids:
                if len(ids) != 1:
                    raise ValueError("Reference export has duplicate subject ID headings.")
                id_column = ids[0]
                break
        else:
            raise ValueError("Reference export has no subject ID heading.")
        wording = {value[1] for value in DIAGNOSIS_VARIANTS.values()}
        while True:
            answers = [
                i for i, value in enumerate(row)
                if isinstance(value, str) and value.strip() and value.strip().splitlines()[-1] in wording
            ]
            if answers:
                if len(answers) != 1:
                    raise ValueError("Reference export has duplicate diagnosis answer headings.")
                break
            row_number += 1
            if row_number > 5:
                raise ValueError("Reference export has no diagnosis answer heading.")
            row = next(rows, ())

        participants = {}
        for number, row in enumerate(rows, row_number + 1):
            subject_id = row[id_column]
            value = diagnosis_answer(row[answers[0]])
            if subject_id is None and not value:
                continue
            key = str(subject_id).strip() if subject_id is not None else ""
            if not key or key in participants:
                raise ValueError(f"Reference export row {number} has a missing or duplicate subject ID.")
            participants[key] = value
        return participants
    finally:
        workbook.close()


# Compare the export with the database and raise an error if IDs or answers differ.
def verify_reference_export(reference, subject_ids, responses):
    current = dict.fromkeys((str(subject_id) for subject_id in subject_ids), "")
    for _, subject_id, value in responses:
        key = str(subject_id)
        # Match the first populated cell used by the Participants table.
        if not current[key] and value is not None and value != "":
            current[key] = value
    current = {key: diagnosis_answer(value) for key, value in current.items()}
    missing = reference.keys() - current.keys()
    extra = current.keys() - reference.keys()
    changed = sum(reference[key] != current[key] for key in reference.keys() & current.keys())
    if missing or extra or changed:
        raise ValueError(
            f"Reference export differs from PostgreSQL: {len(missing)} missing IDs, "
            f"{len(extra)} extra IDs, {changed} different answers."
        )


# Classify saved responses with the database catalog. A workbook path requests a catalog upload.
def import_icd11(path=None, *, apply=False, reference_path=None):
    catalog = load_icd11_catalog(path) if path is not None else None
    reference = read_reference_export(reference_path) if reference_path else None

    from app.database.connection import SessionLocal

    with SessionLocal.begin() as db:
        if apply:
            lock_diagnosis_refresh(db)
        else:
            db.connection().exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        variant_ids = get_diagnosis_variant_ids(db)
        responses = get_diagnosis_responses(db, variant_ids)
        subject_ids = db.scalars(select(Participant.subject_id)).all()
        if reference is not None:
            verify_reference_export(reference, subject_ids, responses)
        if catalog is not None:
            groups, diagnoses = catalog
            if not apply:
                return {"groups": len(groups), "codes": len(diagnoses), "participants": len(subject_ids)}
            db.execute(delete(ResponseDiagnosis))
            db.execute(delete(ICD11Diagnosis))
            db.execute(delete(ICD11Group))
            db.execute(insert(ICD11Group), groups)
            db.execute(insert(ICD11Diagnosis), diagnoses)
        groups, diagnoses = get_stored_icd11_catalog(db)
        matcher = build_diagnosis_matcher(groups, diagnoses)
        result = refresh_diagnosis_classifications(db, responses, matcher, apply=apply)

    return dict(result, groups=len(groups), codes=len(diagnoses), participants=len(subject_ids))


# Parse command-line options, run the import, and print the summary.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workbook", type=Path, nargs="?", const=DEFAULT_FILE,
        help="Validate a catalog workbook or upload it with --apply. Omit to use PostgreSQL.",
    )
    parser.add_argument("--reference-export", type=Path, help="Compare a Participants export with the database.")
    parser.add_argument("--review", type=Path, help="Write a JSON report of answers that need review.")
    parser.add_argument("--apply", action="store_true", help="Save classifications and upload any supplied catalog.")
    options = parser.parse_args()
    if options.review and any(
        options.review.resolve() == path.resolve()
        for path in (options.workbook, options.reference_export) if path is not None
    ):
        parser.error("The review file must be separate from the input workbooks.")
    result = import_icd11(
        options.workbook, apply=options.apply, reference_path=options.reference_export
    )
    review = result.pop("review", None)
    if review is not None:
        if options.review:
            options.review.write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
        result.update(
            unmatched=sum(row["status"] == "unmatched" for row in review),
            partial=sum(row["status"] == "partial" for row in review),
        )
    print(json.dumps(dict(result, reference_verified=options.reference_export is not None, applied=options.apply)))


if __name__ == "__main__":
    main()
