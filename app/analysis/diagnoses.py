"""Load and match the ICD-11 inventory used by the diagnosis follow-up."""

from collections import defaultdict
import re
import unicodedata

from openpyxl import load_workbook
from sqlalchemy import delete, insert, select, text

from app.database.models import (
    CanonicalQuestion, ICD11Diagnosis, ICD11Group, Participant, Questionnaire,
    QuestionnaireSession, QuestionVariant, Response, ResponseDiagnosis,
)


DIAGNOSIS_QUESTION = "DEMOG_HEALTH_21"
DIAGNOSIS_VARIANTS = {
    "Q13.detail": ("male", "אם כן, אנא פרט"),
    "Q94.detail": ("female", "אם כן, אנא פרטי"),
}
DIAGNOSIS_COLUMNS = [
    {"key": "icd11_label", "label": "Diagnosis"},
    {"key": "icd11_group", "label": "ICD-11 group"},
    {"key": "icd11_diagnosis", "label": "ICD-11 diagnosis"},
]


def workbook_rows(workbook, sheet_name, fields):
    if sheet_name not in workbook:
        raise ValueError(f"Missing {sheet_name!r} sheet.")
    rows = workbook[sheet_name].values
    headers = next(rows, ())
    for heading in fields.values():
        if headers.count(heading) != 1:
            raise ValueError(f"{sheet_name}: expected one {heading!r} header.")
    indexes = {field: headers.index(heading) for field, heading in fields.items()}
    for number, row in enumerate(rows, 2):
        if any(value is not None for value in row):
            yield f"{sheet_name} row {number}", {
                field: str(row[index]).strip() if row[index] is not None else ""
                for field, index in indexes.items()
            }


def split_terms(value):
    return [term.strip() for term in re.split(r"[;/\n]", value) if term.strip()]


def abbreviations(value):
    return [re.sub(r"\s*\(historical\)$", "", term, flags=re.I) for term in split_terms(value)]


def load_icd11_catalog(path):
    groups = {}
    diagnoses = {}
    parents = []
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for where, row in workbook_rows(workbook, "ICD-11 groups", {
            "id": "Group ID", "name": "WHO ICD-11 group", "parent": "Parent block ID",
        }):
            if not row["id"] or not row["name"] or row["id"] in groups:
                raise ValueError(f"{where}: missing or duplicate group identifier or name.")
            parents.append((where, row["id"], row.pop("parent")))
            groups[row["id"]] = dict(row, survey_terms=[])
        for where, group_id, parent in parents:
            if parent and (parent not in groups or parent == group_id):
                raise ValueError(f"{where}: invalid parent group {parent!r}.")

        for where, row in workbook_rows(workbook, "ICD-11 diagnoses", {
            "code": "WHO ICD-11 code", "title": "WHO ICD-11 title",
            "wording_he": "Hebrew lookup wording", "search_terms": "Hebrew search terms",
            "abbreviations": "Common abbreviations", "group_id": "Group ID",
            "group_name": "WHO ICD-11 group",
        }):
            if not row["code"] or not row["title"] or row["code"] in diagnoses:
                raise ValueError(f"{where}: missing or duplicate diagnosis code or title.")
            if groups.get(row["group_id"], {}).get("name") != row.pop("group_name"):
                raise ValueError(f"{where}: unknown group or inconsistent group name.")
            diagnoses[row["code"]] = dict(
                row, wording_he=row["wording_he"] or None,
                search_terms=split_terms(row["search_terms"]),
                abbreviations=abbreviations(row["abbreviations"]),
                survey_terms=[], review_terms=[],
            )

        for where, row in workbook_rows(workbook, "Hair Project", {
            "terms": "Survey wording or alias", "abbreviations": "Common abbreviations",
            "code": "WHO ICD-11 code", "title": "WHO ICD-11 title",
            "group_id": "Group ID", "group_name": "WHO ICD-11 group", "status": "Code type or status",
        }):
            group = groups.get(row["group_id"])
            terms = split_terms(row["terms"])
            short_names = abbreviations(row["abbreviations"])
            if not group or group["name"] != row["group_name"] or not terms:
                raise ValueError(f"{where}: invalid group or missing survey wording.")
            if row["status"] == "Group only":
                if row["code"] or row["title"]:
                    raise ValueError(f"{where}: group-only entry must have an empty code and title.")
                group["survey_terms"].extend([*terms, *short_names])
                continue
            diagnosis = diagnoses.get(row["code"])
            if (not diagnosis or diagnosis["group_id"] != row["group_id"]
                    or diagnosis["title"] != row["title"]):
                raise ValueError(f"{where}: unknown diagnosis or inconsistent group or title.")
            if row["status"] == "Review match":
                diagnosis["review_terms"].extend([*terms, *short_names])
            else:
                diagnosis["survey_terms"].extend(terms)
                diagnosis["abbreviations"] = list(dict.fromkeys(
                    short_names + diagnosis["abbreviations"]
                ))
    finally:
        workbook.close()
    if not groups or not diagnoses:
        raise ValueError("The ICD-11 inventory must contain groups and diagnoses.")
    return list(groups.values()), list(diagnoses.values())


DASHES = str.maketrans({dash: "-" for dash in "־‐‑‒–—−"})
CLAUSE_BOUNDARY = re.compile(r"[.!?;\n]|\b(?:but|however|rather than|אבל|אך|אלא)\b")
NEGATED = re.compile(
    r"\b(?:no|not(?!\s+only\b)|never|without|den(?:y|ies|ied)|ruled out|negative for|"
    r"אין|ללא|בלי|לא(?!\s+(?:רק\b|פסיכ(?:יאטר|ולוג)))|נשלל[הו]?|שולל[ת]?)\b"
)
UNCERTAIN = re.compile(
    r"\b(?:possible|possibly|maybe|suspect(?:ed)?|might|uncertain|unsure|"
    r"rule out|being evaluated|screening for|חשד(?:ות)?|אולי|ייתכן|יתכן|"
    r"כנראה|ב?בירור|לא בטוח[ה]?)\b"
)
AFFIRMED = re.compile(
    r"\b(?:diagnosed with|(?:i|we) have|אובחנתי|מאובחנ(?:ת|ים)?|יש לי)\b"
)
AFTER_NEGATIVE = re.compile(
    r"^\s+(?:(?:was |were |is )?(?:ruled out|negative|not diagnosed)|"
    r"לא אובחנ(?:תי|ה|ו)?|נשלל[הו]?)(?!\w)"
)
AFTER_UNCERTAIN = re.compile(
    r"^\s+(?:(?:is |was )?(?:suspected|possible|uncertain|unconfirmed)|בספק)(?!\w)"
)
ENGLISH_HOMOGRAPHS = {"ad", "add", "bed", "did", "et", "ms", "odd", "sad", "se"}
FILLER = {
    "a", "also", "am", "an", "and", "been", "diagnosed", "for", "had", "have", "i", "is",
    "my", "of", "or", "the", "with", "yes", "ו", "או", "וגם", "גם", "כן", "יש", "לי", "אני",
    "אובחנתי", "מאובחן", "מאובחנת", "עם",
}


def diagnosis_answer(value):
    value = str(value).strip() if value is not None else ""
    return value if value.translate(DASHES).strip("- \t\r\n") else ""


def normalize(value):
    value = unicodedata.normalize("NFKC", value).translate(DASHES)
    value = "".join(char for char in value if unicodedata.category(char) not in {"Mn", "Cf"})
    return re.sub(r"[^\S\n]+", " ", value)


def term_key(value):
    return re.sub(r"[-\s]+", " ", normalize(value).casefold()).strip()


def build_diagnosis_matcher(groups, diagnoses):
    targets = defaultdict(set)
    group_terms = defaultdict(set)
    review_terms = set()
    broad_aliases = {"חרדה": ("anxiety",), "דיכאון": ("depression", "דכאון")}
    for group in groups:
        for term in group["survey_terms"]:
            for alias in (term, *broad_aliases.get(term, ())):
                group_terms[term_key(alias)].add((group["id"], None, term))

    for diagnosis in diagnoses:
        wording = split_terms(diagnosis["wording_he"] or "")
        survey_hebrew = [term for term in diagnosis["survey_terms"] if re.search(r"[א-ת]", term)]
        short_names = diagnosis["abbreviations"]
        label = (short_names or wording or survey_hebrew or [diagnosis["title"]])[0]
        target = (diagnosis["group_id"], diagnosis["code"], label)
        aliases = [diagnosis["title"], *wording, *short_names,
                   *diagnosis["search_terms"], *diagnosis["survey_terms"]]
        if "CPTSD" in short_names:
            aliases.append("complex PTSD")
        if "הפרעת קשב" in diagnosis["search_terms"]:
            aliases.append("הפרעות קשב")
        for term in aliases:
            targets[term_key(term)].add(target)
        review_terms.update(term_key(term) for term in diagnosis["review_terms"])

    targets.update(group_terms)
    for term in review_terms:
        targets[term].clear()
    terms = sorted(filter(None, targets), key=lambda term: (-len(term), term))
    alternatives = "|".join(re.escape(term).replace(r"\ ", r"[-\s]+") for term in terms)
    # Hebrew conjunctions and prepositions can attach to a whole diagnosis term.
    pattern = re.compile(
        rf"(?<!\w)(?=(?:[ובלמ]{{1,2}}?(?=[א-ת]))??({alternatives})(?!\w))",
        re.IGNORECASE,
    ) if terms else None
    return pattern, targets


def mention_status(answer, start, end, term):
    before = CLAUSE_BOUNDARY.split(answer[:start])[-1].casefold()
    after = answer[end:].casefold()
    boundary = CLAUSE_BOUNDARY.search(after)
    tail = after[:boundary.start()] if boundary else after
    # A new affirmative statement ends an earlier denial. Keep cues attached to
    # the affirmation itself, such as "not diagnosed with" or "לא אובחנתי".
    affirmations = list(AFFIRMED.finditer(before))
    if affirmations:
        affirmation = affirmations[-1]
        if before[:affirmation.start()].rstrip().endswith(","):
            before = before[affirmation.start():]
    if (UNCERTAIN.search(before) or AFTER_UNCERTAIN.search(tail)
            or (boundary and boundary.group() == "?" and tail.strip() in {"", "("})):
        return "uncertain"
    if NEGATED.search(before) or AFTER_NEGATIVE.search(tail):
        return "negated"
    if term in ENGLISH_HOMOGRAPHS and not (
        answer[start:end].isupper() or AFFIRMED.search(before)
    ):
        return "ambiguous"
    return None


def match_diagnoses(value, matcher):
    answer = normalize(diagnosis_answer(value))
    pattern, targets = matcher
    candidates = sorted(
        ((match.start(), *match.span(1)) for match in pattern.finditer(answer))
        if pattern else (),
        key=lambda span: (span[0] - span[2], span[0]),
    )
    spans = []
    for start, term_start, end in candidates:
        if all(end <= left or start >= right for left, _, right in spans):
            spans.append((start, term_start, end))

    matches = {}
    skipped = []
    remainder = []
    previous_end = 0
    for start, term_start, end in sorted(spans):
        remainder.append(answer[previous_end:start])
        previous_end = end
        mention = answer[term_start:end]
        term = term_key(mention)
        options = targets.get(term, ())
        status = mention_status(answer, start, end, term)
        if status or len(options) != 1:
            skipped.append({"text": mention, "reason": status or "ambiguous"})
            continue
        group_id, code, label = next(iter(options))
        identity = (group_id, code if code is not None else term_key(label))
        matches.setdefault(identity, {"group_id": group_id, "diagnosis_code": code, "label": label})
    remainder.append(answer[previous_end:])
    unmatched = [
        part.strip(" ,.;:!?/-") for part in remainder
        if set(re.findall(r"\w+", part.casefold())) - FILLER
    ]
    return list(matches.values()), skipped, unmatched


# Read the saved catalog for matching during a refresh or SmartSurvey sync.
def get_stored_icd11_catalog(db):
    groups = db.execute(select(ICD11Group.__table__)).mappings().all()
    diagnoses = db.execute(select(ICD11Diagnosis.__table__)).mappings().all()
    if not groups or not diagnoses:
        raise ValueError("Load the ICD-11 inventory first with scripts/import_icd11.py --workbook --apply.")
    return groups, diagnoses


def get_diagnosis_variant_ids(db):
    rows = db.execute(
        select(QuestionVariant.id, QuestionVariant.question_number, QuestionVariant.gender_form,
               QuestionVariant.question, QuestionVariant.parent_question)
        .join(CanonicalQuestion)
        .join(Questionnaire, Questionnaire.id == CanonicalQuestion.questionnaire_id)
        .where(
            Questionnaire.code == "first-questionnaire",
            CanonicalQuestion.code == DIAGNOSIS_QUESTION,
            QuestionVariant.questionnaire_id == Questionnaire.id,
        )
    ).all()
    if (len(rows) != len(DIAGNOSIS_VARIANTS)
            or {row.question_number: (row.gender_form, row.question) for row in rows} != DIAGNOSIS_VARIANTS
            or any("אבחנה שניתנה על ידי פסיכיאטר/נוירולוג" not in (row.parent_question or "")
                   for row in rows)):
        raise ValueError(f"Unexpected {DIAGNOSIS_QUESTION} wording or variant mapping in Questionnaire 1.")
    return [row.id for row in rows]


def get_diagnosis_responses(db, variant_ids):
    return db.execute(
        select(Response.id, Participant.subject_id, Response.value_text)
        .join(QuestionnaireSession, QuestionnaireSession.id == Response.session_id)
        .join(Participant, Participant.id == QuestionnaireSession.participant_id)
        .join(Questionnaire, Questionnaire.id == QuestionnaireSession.questionnaire_id)
        .where(
            Response.question_variant_id.in_(variant_ids), Questionnaire.code == "first-questionnaire"
        )
        .order_by(Participant.subject_id, Response.id)
    ).all()


def lock_diagnosis_refresh(db):
    # Serialize the backfill and sync before either reads or updates diagnosis answers.
    db.execute(text("LOCK TABLE response_diagnoses IN SHARE ROW EXCLUSIVE MODE"))


def refresh_diagnosis_classifications(db, responses, matcher, *, apply=False):
    classifications = []
    review = []
    answer_count = 0
    for response_id, subject_id, raw_answer in responses:
        answer = diagnosis_answer(raw_answer)
        if not answer:
            continue
        answer_count += 1
        matches, skipped, unmatched = match_diagnoses(answer, matcher)
        classifications.extend(
            dict(match, response_id=response_id, position=position)
            for position, match in enumerate(matches, 1)
        )
        if not matches or skipped or unmatched:
            review.append({
                "subject_id": subject_id, "response_id": response_id, "answer": answer,
                "status": "partial" if matches else "unmatched",
                "skipped": skipped, "unmatched": unmatched,
            })
    if apply:
        db.execute(delete(ResponseDiagnosis))
        if classifications:
            db.execute(insert(ResponseDiagnosis), classifications)
    return {
        "answers": answer_count, "classifications": len(classifications), "review": review,
    }


def add_diagnosis_cells(db, rows, shown_responses, answer_labels):
    if not shown_responses:
        return
    lines = defaultdict(list)
    for match, group_name, title in db.execute(
        select(ResponseDiagnosis, ICD11Group.name, ICD11Diagnosis.title)
        .join(ICD11Group, ICD11Group.id == ResponseDiagnosis.group_id)
        .outerjoin(ICD11Diagnosis, ICD11Diagnosis.code == ResponseDiagnosis.diagnosis_code)
        .where(ResponseDiagnosis.response_id.in_(shown_responses.values()))
        .order_by(ResponseDiagnosis.response_id, ResponseDiagnosis.position)
    ):
        lines[match.response_id].append((match, group_name, title))
    for row in rows:
        entries = lines.get(shown_responses.get(row["subject_id"]), [])
        if entries:
            row["icd11_label"] = "\n".join(match.label for match, _, _ in entries)
            row["icd11_group"] = "\n".join(match.group_id for match, _, _ in entries)
            row["icd11_diagnosis"] = "\n".join(match.diagnosis_code or "—" for match, _, _ in entries)
            answer_labels.setdefault(str(row["subject_id"]), {}).update(
                icd11_group="\n".join(name for _, name, _ in entries),
                icd11_diagnosis="\n".join(title or "—" for _, _, title in entries),
            )
