"""Add signed-consent participants and optionally send questionnaire 1."""

import argparse
from datetime import date
import sqlite3
import sys

from openpyxl.utils.datetime import to_excel

from check_first_questionnaire_completion import read_tracker_numbers
from check_hair_project_inbox import REPORT, SHEET_NAME, TRACKER, send_log_path
from send_hair_project_questionnaire import (
    build_recipients,
    participant_details,
    send_questionnaires,
    signed_names,
)


ID_COLUMN = 3
EMAIL_COLUMN = 5
FIRST_SEND_DATE_COLUMN = 7
PARTICIPANT_NUMBER_COLUMN = 8
FIRST_LINK_COLUMN = 9
SECOND_LINK_COLUMN = 11
FIRST_SURVEY = "https://www.smartsurvey.co.uk/t/GZ10BL/?ID="
SECOND_SURVEY = "https://www.smartsurvey.co.uk/t/600LIX/?ID="
XL_UP = -4162
XL_READ_WRITE = 2
RPC_E_DISCONNECTED = -2147417848
MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3


def last_tracker_row(sheet):
    """Find the last occupied row in the workbook's participant columns A:S."""
    return max(sheet.Cells(sheet.Rows.Count, column).End(XL_UP).Row
               for column in range(1, 20))


def tracker_entries(sheet, last_row):
    """Read existing numbers and addresses from columns C and E."""
    values = sheet.Range(sheet.Cells(1, ID_COLUMN), sheet.Cells(last_row, EMAIL_COLUMN)).Value2
    numbers, addresses = set(), set()
    for number, _, email in values:
        if isinstance(number, (int, float)) and not isinstance(number, bool) and number == int(number):
            numbers.add(int(number))
        elif isinstance(number, str) and number.strip().isascii() and number.strip().isdigit():
            numbers.add(int(number.strip()))
        if isinstance(email, str) and email.strip():
            addresses.add(email.strip().casefold())
    return numbers, addresses


def plan_rows(sheet, signed):
    """Assign the next available numbers to signed senders absent from the tracker."""
    last_row = last_tracker_row(sheet)
    numbers, existing = tracker_entries(sheet, last_row)
    new_addresses = [address for address in signed if address not in existing]
    if not new_addresses:
        return []
    if not numbers:
        raise ValueError("Could not find an existing participant number in column C.")
    next_number = max(numbers) + 1
    return [(last_row + i, address, f"{next_number + i - 1:04d}")
            for i, address in enumerate(new_addresses, start=1)]


def questionnaire_links(number):
    """Build both SmartSurvey links using the same participant number."""
    return FIRST_SURVEY + number, SECOND_SURVEY + number


def set_send_date(sheet, row, send_date):
    date_cell = sheet.Cells(row, FIRST_SEND_DATE_COLUMN)
    date_cell.NumberFormat = "dd/mm/yyyy"
    date_cell.Value2 = to_excel(send_date)


def add_row(sheet, row, address, number, send_date=None):
    """Write the participant details, planned send date, and questionnaire links."""
    for column in (ID_COLUMN, PARTICIPANT_NUMBER_COLUMN):
        id_cell = sheet.Cells(row, column)
        id_cell.NumberFormat = "@"
        id_cell.Value2 = number

    email_cell = sheet.Cells(row, EMAIL_COLUMN)
    email_cell.NumberFormat = "@"
    email_cell.Value2 = address

    if send_date is not None:
        set_send_date(sheet, row, send_date)

    first, second = questionnaire_links(number)
    for column, link in ((FIRST_LINK_COLUMN, first), (SECOND_LINK_COLUMN, second)):
        sheet.Hyperlinks.Add(sheet.Cells(row, column), link, "", "", link)


def ignore_disconnected(error):
    """Propagate COM errors other than an already disconnected object."""
    if error.hresult != RPC_E_DISCONNECTED:
        raise error


def request_write_access(excel, workbook, com_error):
    """Switch a read-only tracker to editing and retrieve it after Excel reloads it."""
    message = (
        f"Excel could not get editing access to {TRACKER.name}. "
        "Open the tracker in desktop Excel from OneDrive and confirm you can edit it "
        "with your signed-in account. Close the tracker after checking, then rerun the command."
    )
    try:
        try:
            workbook.ChangeFileAccess(XL_READ_WRITE, WritePassword="", Notify=False)
        except com_error as error:
            ignore_disconnected(error)

        reopened = excel.Workbooks.Item(TRACKER.name)
        if reopened.ReadOnly:
            # Excel's built-in read-only toggle acts on the active workbook.
            reopened.Activate()
            try:
                excel.CommandBars.ExecuteMso("ReadOnly")
            except com_error as error:
                ignore_disconnected(error)
            reopened = excel.Workbooks.Item(TRACKER.name)
        if not reopened.ReadOnly:
            return reopened
    except com_error as error:
        raise RuntimeError(f"{message} The edit-mode switch returned: {error}") from error
    raise RuntimeError(f"{message} Excel still reports it as read-only.")


def update_tracker(excel, signed, write, com_error, send_date=None, *, sent_addresses=()):
    """Open the tracker in Excel and save the new rows if requested."""
    previous_security = excel.AutomationSecurity
    workbook = None
    write_error = None
    excel.AutomationSecurity = MSO_AUTOMATION_SECURITY_FORCE_DISABLE
    step = "opening the tracker"
    try:
        workbook = excel.Workbooks.Open(
            str(TRACKER), UpdateLinks=0, ReadOnly=not write, IgnoreReadOnlyRecommended=True
        )
        if write and workbook.ReadOnly:
            try:
                workbook = request_write_access(excel, workbook, com_error)
            except RuntimeError as error:
                workbook = excel.Workbooks.Item(TRACKER.name)
                write_error = error
                write = False

        step = "reading and updating participant rows"
        sheet = workbook.Worksheets(SHEET_NAME)
        planned = plan_rows(sheet, signed) if signed else []
        for row, address, number in planned:
            first, second = questionnaire_links(number)
            print(f"Row {row} | {address} | {number}\n  {first}\n  {second}")
            if write:
                add_row(sheet, row, address, number, send_date)
        updated_dates = 0
        if write and sent_addresses:
            last_row = last_tracker_row(sheet)
            values = sheet.Range(
                sheet.Cells(1, EMAIL_COLUMN), sheet.Cells(last_row, FIRST_SEND_DATE_COLUMN)
            ).Value2
            for row, (address, _, existing_date) in enumerate(values, start=1):
                if str(address or "").strip().casefold() in sent_addresses and existing_date in (None, ""):
                    set_send_date(sheet, row, send_date)
                    updated_dates += 1
        if write and (planned or updated_dates):
            step = "saving the tracker"
            workbook.Save()
        if sent_addresses:
            print(f"Recorded {updated_dates} questionnaire 1 send date(s).")
        else:
            print(f"{'Added' if write else 'Previewed'} {len(planned)} participant row(s).")
        if write_error is not None:
            raise write_error
    except com_error as error:
        raise RuntimeError(f"Excel failed while {step}: {error}") from error
    finally:
        try:
            if workbook is not None:
                try:
                    workbook.Close(SaveChanges=False)
                except com_error as error:
                    ignore_disconnected(error)
        finally:
            try:
                excel.AutomationSecurity = previous_security
            except com_error as error:
                ignore_disconnected(error)


def send_saved_questionnaires(signed, highlight, outlook_factory):
    """Read the saved number and questionnaire 1 link, then send through Outlook."""
    verified = read_tracker_numbers(TRACKER, signed)
    names = {address: signed[address] for address in verified}
    details = participant_details(TRACKER, names, ID_COLUMN, FIRST_LINK_COLUMN)
    recipients = build_recipients(names, details)
    if not recipients:
        return
    log_path = send_log_path().with_name("questionnaire_1_send_log.sqlite3")
    send_questionnaires(outlook_factory(), recipients, highlight, log_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Save the new participant rows to Excel.")
    mode.add_argument("--send", action="store_true", help="Save the new rows, then send questionnaire 1.")
    parser.add_argument("--highlight", default="", help="Optional bold note in the questionnaire email.")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Run this script on Windows with desktop Excel installed.")

    from pywintypes import com_error
    from win32com.client import Dispatch, DispatchEx

    try:
        signed = signed_names(REPORT)
        if not signed:
            print("No sender rows are marked Signed consent PDF = 1.")
            return
        if not TRACKER.is_file():
            raise FileNotFoundError(f"Tracker not found: {TRACKER}")
        excel = DispatchEx("Excel.Application")
        try:
            excel.EnableEvents = False
            send_date = date.today() if args.send else None
            update_tracker(excel, signed, args.write or args.send, com_error, send_date)
        finally:
            try:
                excel.Quit()
            except com_error as error:
                ignore_disconnected(error)
        if args.send:
            send_saved_questionnaires(signed, args.highlight, lambda: Dispatch("Outlook.Application"))
    except (OSError, KeyError, ValueError, RuntimeError, sqlite3.Error, com_error) as error:
        raise SystemExit(f"Could not complete the participant workflow: {error}") from error


if __name__ == "__main__":
    main()
