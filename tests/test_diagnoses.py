from io import BytesIO

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session

from app.analysis.diagnoses import (
    DIAGNOSIS_COLUMNS, DIAGNOSIS_QUESTION, DIAGNOSIS_VARIANTS, build_diagnosis_matcher,
    get_diagnosis_responses, get_diagnosis_variant_ids, get_stored_icd11_catalog, load_icd11_catalog, match_diagnoses,
    refresh_diagnosis_classifications,
)
from app.database.models import (
    Base, CanonicalQuestion, ICD11Diagnosis, ICD11Group, Participant, Questionnaire,
    QuestionnaireSession, QuestionVariant, Response, ResponseDiagnosis,
)
from app.importers.response_importer import import_responses
from app.participants_export import ParticipantsTableExport, build_participants_workbook
from scripts.import_icd11 import import_icd11, read_reference_export, verify_reference_export


def catalog_workbook():
    book = Workbook()
    groups = book.active
    groups.title = "ICD-11 groups"
    groups.append(["Group ID", "WHO ICD-11 group", "Parent block ID"])
    groups.append(["attention", "Neurodevelopmental disorders", None])
    groups.append(["stress", "Disorders specifically associated with stress", None])
    groups.append(["mood", "Mood disorders", None])
    diagnoses = book.create_sheet("ICD-11 diagnoses")
    diagnoses.append([
        "WHO ICD-11 code", "WHO ICD-11 title", "Hebrew lookup wording",
        "Hebrew search terms", "Common abbreviations", "Group ID", "WHO ICD-11 group",
    ])
    diagnoses.append([
        "6A05.Z", "Attention deficit hyperactivity disorder, presentation unspecified",
        "הפרעת קשב וריכוז", "הפרעת קשב", "ADHD; ADD (historical)", "attention",
        "Neurodevelopmental disorders",
    ])
    diagnoses.append([
        "6A03.1", "Developmental learning disorder with impairment in written expression",
        "דיסגרפיה", None, None, "attention", "Neurodevelopmental disorders",
    ])
    diagnoses.append([
        "6B40", "Post traumatic stress disorder", "פוסט טראומה", None, "PTSD", "stress",
        "Disorders specifically associated with stress",
    ])
    diagnoses.append([
        "6B41", "Complex post traumatic stress disorder", "פוסט טראומה מורכבת", None,
        "CPTSD; C-PTSD", "stress", "Disorders specifically associated with stress",
    ])
    hair = book.create_sheet("Hair Project")
    hair.append([
        "Survey wording or alias", "Common abbreviations", "WHO ICD-11 code", "WHO ICD-11 title",
        "Group ID", "WHO ICD-11 group", "Code type or status",
    ])
    hair.append(["דיכאון", None, None, None, "mood", "Mood disorders", "Group only"])
    hair.append([
        "דיסגרפיה", None, "6A03.1",
        "Developmental learning disorder with impairment in written expression",
        "attention", "Neurodevelopmental disorders", "Review match",
    ])
    return book


def as_file(book):
    file = BytesIO()
    book.save(file)
    file.seek(0)
    return file


@pytest.fixture
def catalog():
    return load_icd11_catalog(as_file(catalog_workbook()))


@pytest.mark.parametrize("answer, codes", [
    ("I have complex PTSD, adhd, and depression, plus PTSD and ADHD.", ["6B41", "6A05.Z", None, "6B40"]),
    ("אובחנתי בהפרעת קשב וריכוז ובפוסט־טראומה מורכבת ודכאון", ["6A05.Z", "6B41", None]),
    ("C–PTSD and CPTSD", ["6B41"]),
    ("subADHD, ADHDlike and sad", []),
    ("No ADHD or depression, but I have PTSD.", ["6B40"]),
    ("Not only ADHD but also PTSD", ["6A05.Z", "6B40"]),
    ("Possible diagnoses: ADHD and PTSD", []),
    ("possibly ADHD, PTSD ruled out", []),
    ("PTSD? ADHD", ["6A05.Z"]),
    ("אין לי דיכאון והפרעת קשב, אבל יש לי פוסט טראומה", ["6B40"]),
    ("חשד לדיכאון והפרעת קשב", []),
    ("דיסגרפיה", []),
    (None, []),
    (" - ", []),
])
def test_matches(catalog, answer, codes):
    matches, _, _ = match_diagnoses(answer, build_diagnosis_matcher(*catalog))
    assert [match["diagnosis_code"] for match in matches] == codes


def test_reports_partial_and_ambiguous(catalog):
    groups, diagnoses = catalog
    diagnoses[1]["abbreviations"] = ["PTSD"]
    result = refresh_diagnosis_classifications(
        None, [(1, 1001, "ADHD and unknown condition"), (2, 1002, "PTSD")],
        build_diagnosis_matcher(groups, diagnoses),
    )
    assert result["classifications"] == 1
    partial, unmatched = result["review"]
    assert partial["status"] == "partial"
    assert partial["unmatched"] == ["and unknown condition"]
    assert unmatched["skipped"] == [{"text": "PTSD", "reason": "ambiguous"}]


@pytest.mark.parametrize("sheet, cell, value", [
    ("ICD-11 diagnoses", "F2", "missing-group"),
    ("ICD-11 groups", "C2", "missing-parent"),
    ("Hair Project", "C3", "missing-code"),
    ("Hair Project", "C2", "6B40"),
])
def test_invalid_catalog_fails_before_db(sheet, cell, value, monkeypatch):
    from app.database import connection

    def fail_if_connected():
        pytest.fail("Invalid inventory reached the database.")

    monkeypatch.setattr(connection, "SessionLocal", fail_if_connected)
    book = catalog_workbook()
    book[sheet][cell] = value
    with pytest.raises(ValueError):
        import_icd11(as_file(book), apply=True)


def test_reference_export():
    book = Workbook()
    sheet = book.active
    sheet.title = "Participants"
    sheet["A4"] = "participant/subject_id"
    sheet["B5"] = "Diagnosis question\n\nאם כן, אנא פרטי"
    sheet.append([1001, "ADHD"])
    sheet.append([1002, "-"])
    reference = read_reference_export(as_file(book))
    assert reference == {"1001": "ADHD", "1002": ""}
    verify_reference_export(reference, [1001, 1002], [(1, 1001, "ADHD"), (2, 1002, None)])
    with pytest.raises(ValueError, match="1 different answers"):
        verify_reference_export(reference, [1001, 1002], [(1, 1001, "PTSD")])


def test_response_edits_refresh_and_export(catalog):
    from app.main import get_participants_table

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        questionnaire = Questionnaire(code="first-questionnaire", name="Questionnaire 1")
        question = CanonicalQuestion(
            questionnaire=questionnaire, code=DIAGNOSIS_QUESTION, test_psicolog="demog-health",
        )
        variants = [
            QuestionVariant(questionnaire=questionnaire, canonical_question=question,
                            question_number=number, gender_form=gender, question=wording,
                            parent_question="האם יש לך אבחנה שניתנה על ידי פסיכיאטר/נוירולוג")
            for number, (gender, wording) in DIAGNOSIS_VARIANTS.items()
        ]
        sessions = [
            QuestionnaireSession(
                participant=Participant(subject_id=subject), questionnaire=questionnaire, wording_form=gender,
            )
            for subject, gender in [(1001, "male"), (1002, "female")]
        ]
        db.add_all([*sessions, *variants])
        db.flush()
        groups, diagnoses = catalog
        db.execute(insert(ICD11Group), groups)
        db.execute(insert(ICD11Diagnosis), diagnoses)
        matcher = build_diagnosis_matcher(*get_stored_icd11_catalog(db))
        variant_ids = get_diagnosis_variant_ids(db)

        def sync(male_answer, female_answer, new_sessions=()):
            survey = pd.DataFrame({
                "subject id": [1001, 1002], "Q13.detail": [male_answer, None],
                "Q94.detail": [None, female_answer],
            })
            import_responses(
                db, survey, questionnaire.code, new_sessions, diagnosis_variant_ids=variant_ids,
            )
            refresh_diagnosis_classifications(
                db, get_diagnosis_responses(db, variant_ids), matcher, apply=True,
            )

        sync("ADHD", "PTSD", [session.id for session in sessions])
        sync("CPTSD and depression", None)
        sync("CPTSD and depression", None)
        stored = db.scalars(select(ResponseDiagnosis).order_by(ResponseDiagnosis.position)).all()
        assert [(row.position, row.diagnosis_code) for row in stored] == [(1, "6B41"), (2, None)]
        assert db.get(Response, stored[0].response_id).value_text == "CPTSD and depression"

        table = get_participants_table(db)
        groups = {group["test"]: group for group in table["groups"]}
        assert groups["Demographics"]["columns"][0]["canonical_code"] == DIAGNOSIS_QUESTION
        assert groups["Neurological diseases"]["columns"] == DIAGNOSIS_COLUMNS
        expected_codes = ["CPTSD\nדיכאון", "stress\nmood", "6B41\n—"]
        expected_words = [
            expected_codes[0], "Disorders specifically associated with stress\nMood disorders",
            "Complex post traumatic stress disorder\n—",
        ]
        keys = [column["key"] for column in DIAGNOSIS_COLUMNS]
        assert [table["rows"][0][key] for key in keys] == expected_codes
        assert [table["rows"][1][key] for key in keys] == ["", "", ""]
        for words, expected in [(False, expected_codes), (True, expected_words)]:
            rows = [dict(row) for row in table["rows"]]
            if words:
                rows[0].update(table["answer_labels"]["1001"])
            export = ParticipantsTableExport(
                fixed_columns=[], groups=[groups["Demographics"], groups["Neurological diseases"]],
                rows=rows, save_date="2026-11-22",
            )
            sheet = load_workbook(BytesIO(build_participants_workbook(export))).active
            assert [cell.value for cell in sheet[6][2:5]] == expected
            assert all(cell.alignment.wrap_text for cell in sheet[6][2:5])
            assert [cell.value for cell in sheet[7][2:5]] == [None, None, None]
