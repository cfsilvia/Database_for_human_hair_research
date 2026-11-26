from pathlib import Path
import sys

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analysis.occupations import (
    OCCUPATION_FIELDS,
    get_occupation_answers,
    get_occupation_values,
    occupation_question_ids,
)
from app.database.connection import SessionLocal
from app.database.models import (
    Participant, ParticipantOccupation, QuestionnaireSession, QuestionVariant, Response,
)


def refresh_occupation_classifications(db):
    questions = list(db.execute(select(
        QuestionVariant.canonical_question_id.label("canonical_id"),
        QuestionVariant.question,
    )))
    question_ids = occupation_question_ids(questions)
    rows = {
        subject_id: {"subject_id": subject_id}
        for subject_id in db.scalars(select(Participant.subject_id))
    }
    responses = db.execute(
        select(Participant.subject_id, QuestionVariant.canonical_question_id,
               Response.value_numeric, Response.value_text)
        .select_from(Response)
        .join(QuestionnaireSession, Response.session_id == QuestionnaireSession.id)
        .join(Participant, QuestionnaireSession.participant_id == Participant.id)
        .join(QuestionVariant, Response.question_variant_id == QuestionVariant.id)
        .where(QuestionVariant.canonical_question_id.in_(question_ids))
        .order_by(Response.id)
    )
    for subject_id, question_id, numeric, text in responses:
        value = numeric if numeric is not None else text
        if value is not None and value != "":
            rows[subject_id].setdefault(f"canonical_{question_id}", value)

    answers = get_occupation_answers(rows.values(), questions)
    classifications = get_occupation_values(db, answers)
    if classifications:
        table = ParticipantOccupation.__table__
        statement = insert(table)
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.subject_id],
            set_={field: statement.excluded[field] for field in ("occupation_answer", *OCCUPATION_FIELDS)},
        )
        db.execute(statement, [
            {"subject_id": subject_id, "occupation_answer": answers[subject_id], **values}
            for subject_id, values in classifications.items()
        ])
    return len(classifications)


def main():
    with SessionLocal.begin() as db:
        count = refresh_occupation_classifications(db)
    print(f"Refreshed occupation classifications for {count} participants.")


if __name__ == "__main__":
    main()
