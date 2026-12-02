"""Check SmartSurvey for completed questionnaire 1 responses from invited participants."""

import argparse
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from openpyxl import load_workbook

from check_hair_project_inbox import SHEET_NAME, TRACKER
from send_hair_project_replies import update_sent_column

REPORT = TRACKER.with_name("Hair_Project_Unlisted_Emails.xlsx")
FIRST_QUESTIONNAIRE_SENT = "first_questionnarie_sent"
SENT_HEADERS = (FIRST_QUESTIONNAIRE_SENT, "first_questionnaire_sent", "first_questionarie_sent")
FIRST_LINK_COLUMN = 9
COMPLETED_COLUMN = "first_questionnaire_completed"


'''
Input: report, the path to the Excel report.
Output: a set of normalized email addresses marked as sent questionnaire 1.
'''
def read_invited_addresses(report):
    with closing(load_workbook(report, read_only=True, data_only=True)) as workbook:
        rows = workbook["Unlisted emails"].values
        headers = next(rows, ())
        sent_headers = {index for index, header in enumerate(headers)
                        if str(header).strip().casefold() in SENT_HEADERS}
        if not sent_headers:
            return set()
        if len(sent_headers) != 1:
            raise ValueError("Expected exactly one questionnaire 1 sent column in the report.")
        email_col = headers.index("Sender email")
        flag_col = next(iter(sent_headers))
        return {
            row[email_col].strip().casefold()
            for row in rows
            if row[flag_col] in (1, "1") and isinstance(row[email_col], str) and row[email_col].strip()
        }


'''
Input: value, a raw participant ID such as "0242" or 242.
Output: the normalized integer ID, or None if the value is invalid.
'''
def participant_number(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return int(text) if text.isascii() and text.isdecimal() else None


'''
Input: cell, the tracker cell in column I, and number, the expected participant ID.
Output: True if the cell links to questionnaire 1 with that ID, otherwise False.
'''
def has_questionnaire_one_link(cell, number):
    target = cell.hyperlink.target if cell.hyperlink else cell.value
    try:
        link = urlsplit(str(target or "").strip())
    except ValueError:
        return False
    ids = parse_qs(link.query).get("ID", [])
    return (
        link.scheme == "https"
        and link.hostname == "www.smartsurvey.co.uk"
        and link.path.rstrip("/") == "/t/GZ10BL"
        and len(ids) == 1
        and participant_number(ids[0]) == number
    )


'''
Input: tracker, the Excel workbook path, and invited, the normalized email addresses.
Output: a dictionary mapping emails in column E to unique IDs in column C when
the personal questionnaire 1 link in column I matches.
'''
def read_tracker_numbers(tracker, invited):
    with closing(load_workbook(tracker, data_only=True)) as workbook:
        sheet = workbook[SHEET_NAME]
        numbers_by_email = {}
        emails_by_number = {}
        linked = set()
        for row in sheet.iter_rows(min_col=3, max_col=FIRST_LINK_COLUMN):
            number = participant_number(row[0].value)
            email = row[2].value
            if number is None or not isinstance(email, str) or not email.strip():
                continue
            address = email.strip().casefold()
            numbers_by_email.setdefault(address, set()).add(number)
            emails_by_number.setdefault(number, set()).add(address)
            if address in invited and has_questionnaire_one_link(row[-1], number):
                linked.add((address, number))

    mapped = {}
    for address in sorted(invited):
        numbers = numbers_by_email.get(address, set())
        if len(numbers) != 1:
            print(f"Skipped {address}: no unique participant number in the tracker.")
            continue
        number = next(iter(numbers))
        if len(emails_by_number[number]) != 1:
            print(f"Skipped {address}: participant number {number:04d} is shared by multiple addresses.")
            continue
        if (address, number) not in linked:
            print(f"Skipped {address}: no matching questionnaire 1 link in tracker column I.")
            continue
        mapped[address] = number
    return mapped


'''
IMPORTANT!!
Input: SmartSurvey credentials loaded by the function.
Output: a set of usable Subject IDs from completed questionnaire 1 responses.
'''
def fetch_completed_numbers():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from scripts.test_smartsurvey_api import (
            QUESTIONNAIRE_1,
            collect_subject_id_rows,
            fetch_subject_variable_id,
            load_smartsurvey_credentials,
        )
    except ModuleNotFoundError as error:
        raise RuntimeError(
            "The SmartSurvey helper or one of its dependencies is missing. "
            f"Run from the Hair Project checkout and check the Python environment ({error})."
        ) from error

    credentials = load_smartsurvey_credentials()
    variable_id = fetch_subject_variable_id(credentials, QUESTIONNAIRE_1)
    rows = collect_subject_id_rows(credentials, QUESTIONNAIRE_1, subject_variable_id=variable_id)
    missing = sum(number is None for _, number, _, _ in rows)
    if missing:
        print(f"SmartSurvey has {missing} completed response(s) without a usable Subject ID.")
    return {number for _, number, _, _ in rows if number is not None}


'''
Input: the configured Excel files, SmartSurvey responses, and optional command-line flags.
Output: prints completion results and saves flags to the report unless --dry-run is set.
'''
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Save completion flags to the Excel report (default).")
    mode.add_argument("--dry-run", dest="write", action="store_false", help="Check completion without saving.")
    parser.set_defaults(write=True)
    args = parser.parse_args()

    try:
        invited = read_invited_addresses(REPORT)
        if not invited:
            print("No rows are marked as having been sent questionnaire 1.")
            return
        mapped = read_tracker_numbers(TRACKER, invited)
        if not mapped:
            print("No invited addresses matched a unique participant number and questionnaire 1 link.")
            return
        completed_numbers = fetch_completed_numbers()
        completed = set()
        for address, number in sorted(mapped.items(), key=lambda item: item[1]):
            if number in completed_numbers:
                completed.add(address)
                print(f"{number:04d}: completed")
            else:
                print(f"{number:04d}: no completed response matched")
        print(f"Completed matches: {len(completed)} of {len(mapped)} matched invitees ({len(invited)} invited).")
        if args.write:
            update_sent_column(REPORT, completed, header=COMPLETED_COLUMN)
            print(f"Updated {COMPLETED_COLUMN} in {REPORT}")
    except PermissionError as error:
        raise SystemExit("Close the report in Excel and check that the OneDrive files are accessible.") from error
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        raise SystemExit(f"Could not check questionnaire 1: {error}") from error


if __name__ == "__main__":
    main()
