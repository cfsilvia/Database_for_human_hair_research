import json
import os
import sys
from argparse import ArgumentParser
from base64 import b64encode
from contextlib import closing
from getpass import getpass
from http.client import HTTPSConnection, HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CORRECTION_DIR = Path(r"D:\HairProject\SmartSurvey\auxiliary data")
SUBJECT_ID_WORKBOOK = PROJECT_ROOT / "data" / "smartsurvey_questionnaire_completion.xlsx"
QUESTIONNAIRE_1 = 1781743
QUESTIONNAIRE_2 = 1781777
QUESTIONNAIRES = (
    (QUESTIONNAIRE_1, "First_Questionnarie_Correction.xlsx"),
    (QUESTIONNAIRE_2, "Second_Questionnarie_Correction.xlsx"),
)
API_HOSTS = {
    "uk": "api.smartsurvey.io",
    "eu": "api-eu.smartsurvey.io",
    "us": "api-us.smartsurvey.io",
}
EXPORT_PAGE_SIZE = 100


# Input comes from the process environment or the project's .env file.
# Output is the token and secret as a tuple. Missing credentials raise RuntimeError.
def load_smartsurvey_credentials():
    config = dotenv_values(PROJECT_ROOT / ".env", interpolate=False)
    token_name = "SMARTSURVEY_API_TOKEN"
    secret_name = "SMARTSURVEY_API_SECRET"
    token = os.environ.get(token_name, config.get(token_name))
    secret = os.environ.get(secret_name, config.get(secret_name))

    missing = [name for name, value in ((token_name, token), (secret_name, secret)) if not value]
    if missing:
        raise RuntimeError(f"Missing SmartSurvey credentials: {', '.join(missing)}")

    return token, secret


# Inputs are credentials, a survey API path, query parameters, and an optional status flag.
# Output is the parsed JSON payload. The status flag prints only the HTTP status.
def get_survey_json(credentials, path, params, *, report_status=False):
    region = os.environ.get("SMARTSURVEY_API_REGION", "uk").strip().lower()
    if region not in API_HOSTS:
        raise RuntimeError("SMARTSURVEY_API_REGION must be uk, eu, or us.")

    token, secret = credentials
    auth = b64encode(f"{token}:{secret}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {auth}", "Accept": "application/json"}
    request_path = f"/v2/surveys/{path}?{urlencode(params)}"

    try:
        with closing(HTTPSConnection(API_HOSTS[region], timeout=15)) as connection:
            connection.request("GET", request_path, headers=headers)
            response = connection.getresponse()
            status = response.status
            if report_status:
                print(f"HTTP status: {status}")
            if status != 200:
                detail = "" if report_status else f" (HTTP {status})"
                raise RuntimeError(f"SmartSurvey request failed{detail}.")

            return json.loads(response.read())
    except (OSError, HTTPException):
        raise RuntimeError("Could not complete the SmartSurvey request.") from None
    except ValueError:
        raise RuntimeError("SmartSurvey returned invalid JSON.") from None


# Input is a paginated SmartSurvey JSON payload.
# Output is its list of records. An invalid payload raises RuntimeError.
def get_records(data):
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise RuntimeError("SmartSurvey returned an unexpected response format.")
    return records


# Inputs are credentials and the Unique ID of a Questionnaire 1 test submission.
# Output is the completed response or None if the API returns no match.
def fetch_completed_test_response(credentials, test_unique_id):
    if not test_unique_id:
        raise RuntimeError("A known test response Unique ID is required.")

    data = get_survey_json(credentials, f"{QUESTIONNAIRE_1}/responses", {
        "completed": 1,
        "page_size": 1,
        "include_labels": "true",
        "unique_id": test_unique_id,
    }, report_status=True)
    records = get_records(data)
    if len(records) > 1:
        raise RuntimeError("SmartSurvey returned an unexpected response format.")

    return records[0] if records else None


# Inputs are credentials, a survey ID, a one-based page number, and a page size.
# Output is the API payload containing completed responses and pagination metadata.
def fetch_completed_responses(credentials, survey_id, *, page=1, page_size=1):
    data = get_survey_json(credentials, f"{survey_id}/responses", {
        "completed": 1,
        "include_labels": "true",
        "page": page,
        "page_size": page_size,
    })
    if len(get_records(data)) > page_size:
        raise RuntimeError("SmartSurvey returned more responses than requested.")
    return data


# Inputs are credentials and a survey ID.
# Output is the integer ID of the survey's Subject ID custom-variable definition.
def fetch_subject_variable_id(credentials, survey_id):
    matches = []
    page = 1
    while True:
        data = get_survey_json(credentials, f"{survey_id}/custom-variables", {
            "page": page,
            "page_size": 100,
        })
        for variable in get_records(data):
            names = (variable.get("name", ""), variable.get("label", ""))
            normalized_names = [
                "".join(char for char in str(name).casefold() if char.isalnum())
                for name in names
            ]
            if "subjectid" in normalized_names:
                matches.append(variable.get("id"))
        pages = data.get("pages")
        if type(pages) is not int or pages < 0:
            raise RuntimeError("SmartSurvey returned invalid custom-variable pagination.")
        if page >= pages:
            break
        page += 1

    if len(matches) != 1 or type(matches[0]) is not int:
        raise RuntimeError("Expected one Subject ID custom-variable definition.")
    return matches[0]


# Input is a SmartSurvey response with nested pages and questions.
# Output is a flat list of question records from those pages.
def response_questions(response):
    questions = []
    for page in response.get("pages") or []:
        questions.extend(page.get("questions") or [])
    return questions


# Inputs are a survey ID, a response, and the custom-variable ID for Questionnaire 1.
# Output is the numeric Subject ID or None, paired with the JSON field path.
def extract_subject_id(survey_id, response, *, subject_variable_id=None):
    if survey_id == QUESTIONNAIRE_1:
        if subject_variable_id is None:
            raise RuntimeError("The Subject ID custom-variable definition is missing.")
        variables = response.get("variables") or []
        values = [
            variable.get("value") for variable in variables
            if variable.get("id") == subject_variable_id
        ]
        path = "variables[].value (Subject ID custom variable)"
    elif survey_id == QUESTIONNAIRE_2:
        path = "pages[].questions[].answers[].value (question 1)"
        questions = response_questions(response)
        first_questions = [question for question in questions if question.get("number") == 1]
        if not first_questions:
            return None, path
        first_question = first_questions[0]
        if len(first_questions) > 1 or type(first_question.get("id")) is not int:
            raise RuntimeError("Expected one question numbered 1 in the labeled response.")
        answers = first_question.get("answers") or []
        values = [answer.get("value") for answer in answers]
    else:
        raise RuntimeError("No Subject ID mapping is configured for this survey.")

    if len(values) > 1:
        raise RuntimeError("More than one answer was found at the Subject ID field.")
    value = str(values[0]).strip() if values else ""
    subject_id = int(value) if value.isdecimal() else None
    return subject_id, path


# Inputs are a survey ID, a response, and the custom-variable ID for Questionnaire 1.
# Output is the verified field path and a flag indicating whether answers were present.
def verify_subject_id_mapping(survey_id, response, *, subject_variable_id=None):
    subject_id, path = extract_subject_id(survey_id, response, subject_variable_id=subject_variable_id)
    if subject_id is None:
        raise RuntimeError("Expected exactly one numeric Subject ID at the mapped field.")
    return path, any(question.get("answers") for question in response_questions(response))


# Input is the SmartSurvey credentials tuple.
# Output is a CLI exit code. Prints the mapping check for one response per questionnaire.
def verify_api(credentials):
    exit_code = 0
    for number, (survey_id, _) in enumerate(QUESTIONNAIRES, start=1):
        try:
            data = fetch_completed_responses(credentials, survey_id)
            if not data["records"]:
                raise RuntimeError("No completed response returned.")
            response = data["records"][0]
            if response.get("survey_id") != survey_id or response.get("status") != "completed":
                raise RuntimeError("The response did not match the requested survey and status.")
            variable_id = None
            if survey_id == QUESTIONNAIRE_1:
                variable_id = fetch_subject_variable_id(credentials, survey_id)
            path, answers_readable = verify_subject_id_mapping(
                survey_id, response, subject_variable_id=variable_id,
            )
            print(f"Questionnaire {number}: Subject ID verified at {path}.")
            print(f"Questionnaire {number}: Answers readable: {'yes' if answers_readable else 'no'}.")
            if not answers_readable:
                exit_code = 1
        except RuntimeError as error:
            print(f"Questionnaire {number}: {error}")
            exit_code = 1
    return exit_code


# Inputs are credentials, a survey ID, and the custom-variable ID for Questionnaire 1.
# Output is a list of response ID, Subject ID, start time, and end time tuples.
def collect_subject_id_rows(credentials, survey_id, *, subject_variable_id=None):
    rows = []
    response_ids = set()
    page = 1
    while True:
        data = fetch_completed_responses(credentials, survey_id, page=page, page_size=EXPORT_PAGE_SIZE)
        pages = data.get("pages")
        total = data.get("total")
        # API requests count pages from 1. The response index starts at 0.
        if (
            type(pages) is not int or pages < 0
            or type(total) is not int or total < 0
            or data.get("page_index") != page - 1
        ):
            raise RuntimeError("SmartSurvey returned invalid response pagination.")
        if page == 1:
            expected_pages, expected_total = pages, total
        elif (pages, total) != (expected_pages, expected_total):
            raise RuntimeError("The response list changed during retrieval. Run the export again.")

        for response in data["records"]:
            response_id = response.get("id")
            if response.get("survey_id") != survey_id or response.get("status") != "completed":
                raise RuntimeError("SmartSurvey returned a response outside the requested survey and status.")
            if type(response_id) is not int or response_id in response_ids:
                raise RuntimeError("SmartSurvey returned an invalid or repeated response ID.")
            response_ids.add(response_id)
            subject_id, _ = extract_subject_id(
                survey_id, response, subject_variable_id=subject_variable_id,
            )
            started = response.get("date_started")
            ended = response.get("date_ended")
            rows.append((response_id, subject_id, started, ended))

        if page >= pages:
            break
        page += 1

    if len(rows) != expected_total:
        raise RuntimeError("SmartSurvey returned fewer responses than its reported total.")
    return rows


# Inputs are API response tuples and the path to the local correction workbook.
# Output is the set of corrected Subject IDs and the count of responses still missing an ID.
def corrected_subject_ids(rows, correction_file):
    import pandas as pd

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from app.importers.subject_id_corrector import correct_subject_ids

    responses = pd.DataFrame(rows, columns=["userid", "subject id", "started", "ended"])
    corrections = pd.read_excel(correction_file)
    corrections.columns = corrections.columns.str.strip().str.lower()
    for column in ("started", "ended"):
        responses[column] = (
            pd.to_datetime(responses[column], format="ISO8601", utc=True)
            .dt.tz_convert("Asia/Jerusalem").dt.tz_localize(None)
        )
        corrections[column] = pd.to_datetime(corrections[column], format="%d/%m/%Y %H:%M:%S")

    # Check that each applicable correction still points to the same response and timestamps.
    has_corrected_id = pd.to_numeric(corrections.iloc[:, 11], errors="coerce").notna()
    response_is_present = corrections["userid"].isin(responses["userid"])
    applicable = corrections.loc[has_corrected_id & response_is_present]
    time_columns = ["started", "ended"]
    response_times = responses.set_index("userid").loc[applicable["userid"], time_columns]
    same_times = response_times.to_numpy() == applicable[time_columns].to_numpy()
    if not same_times.all():
        raise RuntimeError("API timestamps did not match the Subject ID correction workbook.")

    corrected, correction_count = correct_subject_ids(responses, corrections)
    if correction_count != len(applicable):
        raise RuntimeError("Some Subject ID corrections could not be matched unambiguously.")
    ids = corrected["subject id"]
    return set(ids.dropna().astype(int)), int(ids.isna().sum())


# Inputs are SmartSurvey credentials and a new Excel output path.
# Output is an Excel workbook with a Subject ID and two completion flags per row, plus a success code.
def export_completed_subject_ids(credentials, output_path):
    if output_path.exists():
        raise RuntimeError("The output workbook already exists. Choose a new output path.")

    subject_lists = []
    variable_id = fetch_subject_variable_id(credentials, QUESTIONNAIRE_1)
    for number, (survey_id, correction_name) in enumerate(QUESTIONNAIRES, start=1):
        try:
            rows = collect_subject_id_rows(credentials, survey_id, subject_variable_id=variable_id)
            subject_ids, missing = corrected_subject_ids(rows, CORRECTION_DIR / correction_name)
        except RuntimeError as error:
            raise RuntimeError(f"Questionnaire {number}: {error}") from None
        except (KeyError, ValueError, OSError):
            raise RuntimeError(f"Questionnaire {number}: Could not apply the local Subject ID corrections.") from None
        subject_lists.append(subject_ids)
        print(f"Questionnaire {number}: {len(rows)} completed responses, {missing} without a usable Subject ID.")

    first_ids, second_ids = subject_lists
    total = write_completion_workbook(output_path, first_ids, second_ids)
    print(f"Participants who completed at least one questionnaire: {total}.")
    print(f"Participants who completed both questionnaires: {len(first_ids & second_ids)}.")
    return 0


# Inputs are a new Excel output path and the set of completed Subject IDs for each questionnaire.
# Output is the number of participant rows written to the workbook.
def write_completion_workbook(output_path, first_ids, second_ids):
    from openpyxl import Workbook, load_workbook

    headers = ("subject_id", "questionnaire1", "questionnaire2")
    completion_rows = [
        (subject_id, subject_id in first_ids, subject_id in second_ids)
        for subject_id in sorted(first_ids | second_ids)
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Questionnaire completion"
    sheet.append(headers)
    for row in completion_rows:
        sheet.append(row)

    with BytesIO() as buffer:
        workbook.save(buffer)
        buffer.seek(0)
        checked = load_workbook(buffer, read_only=True)
        try:
            rows = checked.active.values
            if next(rows) != headers or list(rows) != completion_rows:
                raise RuntimeError("The generated workbook did not match the verified completion data.")
        finally:
            checked.close()
        try:
            with output_path.open("xb") as output:
                output.write(buffer.getbuffer())
        except OSError:
            raise RuntimeError("Could not save the output workbook. Choose a new, writable path.") from None
    return len(completion_rows)


# Input is an optional list of CLI arguments. If omitted, arguments come from the command line.
# Output is a CLI exit code for verification, a single-response lookup, or the Excel export.
def main(argv=None):
    parser = ArgumentParser(description="Read completed SmartSurvey responses.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-api", action="store_true", help="Verify both questionnaire mappings (default).")
    mode.add_argument("--test-response", action="store_true", help="Look up a test response by Unique ID.")
    mode.add_argument("--export-subject-ids", action="store_true", help="Export Subject IDs and questionnaire completion flags.")
    parser.add_argument("--output", type=Path, default=SUBJECT_ID_WORKBOOK, help="Path for the Excel export.")
    args = parser.parse_args(argv)
    try:
        credentials = load_smartsurvey_credentials()
        if args.export_subject_ids:
            return export_completed_subject_ids(credentials, args.output)
        if not args.test_response:
            return verify_api(credentials)
        test_unique_id = getpass("Known test response Unique ID: ").strip()
        record = fetch_completed_test_response(credentials, test_unique_id)
    except RuntimeError as error:
        print(error)
        return 1

    print(f"Completed test response found: {'yes' if record is not None else 'no'}")
    return 0 if record is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
