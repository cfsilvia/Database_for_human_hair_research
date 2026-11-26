import re
import unicodedata
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import select

from app.database.models import Drug


DRUG_REVIEW_PATH = (
    Path(__file__).resolve().parents[2]
    / "data" / "participants_table_2026-11-20_ATC_AI_review.xlsx"
)
ATC_FIELDS = (
    ("atc_main_group_code", "atc_main_group"),
    ("atc_therapeutic_subgroup_code", "atc_therapeutic_subgroup"),
    ("atc_chemical_subgroup_code", "atc_chemical_subgroup"),
    ("atc_product_code", "atc_product_class"),
)
NO_MEDICATION_ANSWERS = {
    "no", "none", "no medication", "no medications", "no medicines",
    "i don't take medication", "i do not take any medication",
    "לא", "אין", "ללא", "ללא תרופות", "אין תרופות",
    "לא לוקח תרופות", "לא לוקחת תרופות", "לא נוטל תרופות", "לא נוטלת תרופות",
    "איני משתמש בתרופות", "איני משתמשת בתרופות",
}
AMOUNT = r"\d+(?:[.,]\d+)?"
MG_UNIT = r'(?:mg|מ["׳״\x27]?ג)'
MG_DOSE = re.compile(
    rf"(?<![\w.,])({AMOUNT})[ \t]*{MG_UNIT}(?!\w|[ \t]*(?:/|per\b))"
)
NAME_STRENGTH = re.compile(
    rf"(?<!\w){AMOUNT}(?: */ *{AMOUNT})* *(?:{MG_UNIT}|mcg|µg|g|מק[\"׳״\x27]?ג)(?!\w)"
)
DOSAGE_FORM = re.compile(
    r"\s+(?:tablets?|caplets?|capsules?|syrup|טבליות|קפליות|כמוסות|סירופ)\b.*$"
)
LIST_SEPARATOR = re.compile(r"[;\n]+|(?<!\d),|,(?!\d)")
DOSE_GAP = re.compile(r"[ \t():-]*")


# Input: Medication name, ingredient text, questionnaire answer, or None.
# Output: Normalized text with lowercase letters, consistent spacing, and preserved line breaks.
def normalize_drug_text(text):
    text = unicodedata.normalize("NFKC", (text or "").replace("®", " ").replace("™", " "))
    text = re.sub(r"[\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7]", "", text.casefold())
    text = text.translate(str.maketrans({"’": "'", "“": '"', "”": '"', "–": "-", "—": "-"}))
    return "\n".join(" ".join(line.split()) for line in text.splitlines())


# Input: A regular expression match from MG_DOSE.
# Output: The dose in milligrams as a Decimal.
def mg_amount(match):
    return Decimal(match.group(1).replace(",", "."))


# Input: Iterable of Drug reference rows.
# Output: A compiled name pattern and a dictionary of candidates by normalized name.
def build_drug_lookup(drugs):
    by_name = {}
    by_first_word = {}
    for drug in drugs:
        names = {normalize_drug_text(drug.name_he), normalize_drug_text(drug.name_en)} - {""}
        sources = [*names, normalize_drug_text(drug.active_ingredients)]
        strengths = {mg_amount(match) for text in sources for match in MG_DOSE.finditer(text)}
        classifications = tuple((getattr(drug, code), getattr(drug, label))
                                for code, label in ATC_FIELDS)
        candidate = (frozenset(strengths), classifications)

        for name in names:
            short_name = NAME_STRENGTH.split(name, maxsplit=1)[0].strip(" -")
            short_name = DOSAGE_FORM.sub("", short_name)
            for alias in {name, short_name} - {""}:
                by_name.setdefault(alias, set()).add(candidate)
            first_word = re.match(r"[^\W\d_]+", name)
            if first_word and len(first_word[0]) >= 4:
                brand_names, brand_candidates = by_first_word.setdefault(first_word[0], (set(), set()))
                brand_names.add(name)
                brand_candidates.add(candidate)

    # A standalone brand can be used when its catalog variants agree on the product.
    for brand, (brand_names, candidates) in by_first_word.items():
        products = {classifications[-1][0] for _, classifications in candidates}
        if len(brand_names) > 1 and len(products) == 1 and None not in products:
            by_name.setdefault(brand, set()).update(candidates)

    names = "|".join(re.escape(name) for name in sorted(by_name, key=lambda name: (-len(name), name)))
    # Hebrew can attach the conjunction ו directly to the next medication.
    pattern = re.compile(rf"(?=(?:(?<!\w)|(?<=\bו)(?=[א-ת]))({names})(?!\w))") if names else None
    return pattern, by_name


# Input: A normalized answer and the lookup from build_drug_lookup().
# Output: Name, optional dose, and reference candidates for each mention in answer order.
def find_medication_mentions(answer, drug_lookup):
    pattern, by_name = drug_lookup
    for fragment in LIST_SEPARATOR.split(answer):
        matches = list(pattern.finditer(fragment)) if pattern else []
        selected = []
        for match in sorted(matches, key=lambda match: -len(match[1])):
            start, end = match.span(1)
            if not any(start < other.end(1) and other.start(1) < end for other in selected):
                selected.append(match)
        selected.sort(key=lambda match: match.start(1))

        doses = list(MG_DOSE.finditer(fragment))
        if not selected and any(re.search(r"[^\W\d_]", fragment[:dose.start()]) for dose in doses):
            yield fragment.strip(), None, ()
            continue

        used_doses = set()
        for index, match in enumerate(selected):
            name = match[1]
            end = match.end(1)
            next_start = selected[index + 1].start(1) if index + 1 < len(selected) else len(fragment)
            dose = next((dose for dose in doses
                         if match.start(1) <= dose.start() < end
                         or (end <= dose.start() < next_start
                             and DOSE_GAP.fullmatch(fragment[end:dose.start()]))), None)
            if dose is None:
                dose = next((dose for dose in reversed(doses)
                             if dose not in used_doses and dose.end() <= match.start(1)
                             and DOSE_GAP.fullmatch(fragment[dose.end():match.start(1)])), None)
            if dose is not None:
                used_doses.add(dose)
            yield name, mg_amount(dose) if dose is not None else None, by_name[name]


# Input: A medication name or None, and the reason the classification is unknown.
# Output: A medication result with missing codes and labels and the reason at all four ATC levels.
def unknown_medication(name, reason):
    return {
        "name": name,
        "atc": {label: {"code": None, "label": None, "reason": reason} for _, label in ATC_FIELDS},
    }


# Input: A medication name, an optional dose in milligrams, and its reference candidates.
# Output: A medication result with a code, label, and optional review reason for each ATC level.
def classify_mention(name, dose, candidates):
    if not candidates:
        return unknown_medication(name, "Medication name did not match the reference.")

    if dose is not None:
        matching = [candidate for candidate in candidates if dose in candidate[0]]
        if matching:
            candidates = matching
        elif all(strengths for strengths, _ in candidates):
            return unknown_medication(name, "Reported strength did not match the reference.")

    atc = {}
    for index, (_, field) in enumerate(ATC_FIELDS):
        pairs = {classifications[index] for _, classifications in candidates}
        code, label, reason = None, None, None
        if len(pairs) > 1:
            reason = "Reference entries disagree at this ATC level."
        else:
            code, label = next(iter(pairs))
            if not (code and label):
                code, label = None, None
                reason = "The reference has no classification at this ATC level."
        atc[field] = {"code": code, "label": label, "reason": reason}
    return {"name": name, "atc": atc}


# Input: One free-text questionnaire answer and the lookup from build_drug_lookup().
# Output: Ordered medication results with code, label, and review reason at each ATC level.
def match_medications(answer, drug_lookup):
    answer = normalize_drug_text(answer).strip()
    if answer in ("", "-") or " ".join(answer.strip(".!").split()) in NO_MEDICATION_ANSWERS:
        return []

    results = []
    seen = set()
    for name, dose, candidates in find_medication_mentions(answer, drug_lookup):
        if (name, dose) not in seen:
            results.append(classify_mention(name, dose, candidates))
            seen.add((name, dose))
    return results or [unknown_medication(None, "No medication name matched the reference.")]


def load_reviewed_medications(path):
    if not path.is_file():
        return {}

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        reference = {
            (name, code or "-"): (labels, note)
            for name, _, code, *labels, _, note in workbook["AI Drug Lookup"].iter_rows(
                min_row=2, max_col=9, values_only=True
            )
        }
        reviewed = {}
        for row in workbook["Participants"].iter_rows(min_row=6, max_col=9, values_only=True):
            subject_id, answer, _, _, _, _, names, _, codes = row
            if subject_id is None or not answer or not names:
                continue

            medications = []
            for name, code in zip(names.splitlines(), codes.splitlines(), strict=True):
                labels, note = reference[name, code]
                if code == "-":
                    medications.append(unknown_medication(name, note or "No ATC code assigned in the review."))
                    continue

                atc = {
                    field: {"code": code[:length], "label": label, "reason": None}
                    for (_, field), label, length in zip(ATC_FIELDS, labels, (1, 3, 5, 7), strict=True)
                }
                medications.append({"name": name, "atc": atc})

            reviewed[str(subject_id), normalize_drug_text(answer).strip()] = medications
        return reviewed
    finally:
        workbook.close()


# Input: A database session and nonblank medication answers keyed by subject ID.
# Output: Ordered medication classifications keyed by subject ID for the participants API.
def get_drug_classifications(db, answers_by_subject):
    if not answers_by_subject:
        return {}

    reviewed = load_reviewed_medications(DRUG_REVIEW_PATH)
    matches = {}
    pending = {}
    for subject_id, answer in answers_by_subject.items():
        subject_id = str(subject_id)
        medications = reviewed.get((subject_id, normalize_drug_text(answer).strip()))
        if medications is None:
            pending[subject_id] = answer
        else:
            matches[subject_id] = medications

    if not pending:
        return matches

    lookup = build_drug_lookup(db.scalars(select(Drug)))
    matches_by_answer = {
        answer: match_medications(answer, lookup) for answer in set(pending.values())
    }
    matches.update({subject_id: matches_by_answer[answer] for subject_id, answer in pending.items()})
    return matches
