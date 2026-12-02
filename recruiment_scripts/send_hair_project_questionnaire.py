"""Preview or send the first questionnaire to participants with a signed consent flag."""

import argparse
from contextlib import closing
from html import escape
import sqlite3
import sys
from urllib.parse import urlsplit

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from check_first_questionnaire_completion import read_invited_addresses
from check_hair_project_consent import SIGNED_PDF
from check_hair_project_inbox import MAILBOX, REPORT, SHEET_NAME, TRACKER, send_log_path, submitted_addresses
from send_hair_project_replies import EMAIL_ADDRESS, reserve_address, update_sent_column


SUBJECT = "השאלון הראשון במסגרת מחקר השיער"
EMAIL_COLUMN = 5
FIRST_QUESTIONNAIRE_SENT = "first_questionnarie_sent"


def signed_names(report):
    """Read the sender's first name from each row with signed consent flagged."""
    with closing(load_workbook(report, read_only=True, data_only=True)) as book:
        rows = book["Unlisted emails"].values
        headers = next(rows, ())
        if SIGNED_PDF not in headers:
            raise ValueError("Run check_hair_project_consent.py to add the Signed consent PDF column.")
        signed_col = headers.index(SIGNED_PDF)
        address_col = headers.index("Sender email")
        name_col = headers.index("Sender name")
        names = {}
        for row in rows:
            if row[signed_col] != 1:
                continue
            address = str(row[address_col] or "").strip().casefold()
            name = str(row[name_col] or "").strip()
            first_name = name.split(maxsplit=1)[0].rstrip(",") if name else ""
            if EMAIL_ADDRESS.fullmatch(address) and first_name and "@" not in first_name:
                names.setdefault(address, first_name)
            else:
                print("Skipped a signed row with a missing sender name or invalid email address.")
        return names


def participant_details(tracker, addresses, number_col, link_col):
    """Read the number and questionnaire link from the row with the matching email."""
    with closing(load_workbook(tracker, data_only=True)) as book:
        sheet = book[SHEET_NAME]
        matches = {}
        for row in sheet.iter_rows(min_col=1, max_col=max(EMAIL_COLUMN, number_col, link_col)):
            address = str(row[EMAIL_COLUMN - 1].value or "").strip().casefold()
            if address not in addresses:
                continue

            number = str(row[number_col - 1].value or "").strip()
            link_cell = row[link_col - 1]
            link = link_cell.hyperlink.target if link_cell.hyperlink else link_cell.value
            link = str(link or "").strip()
            if address in matches and matches[address] != (number, link):
                raise ValueError(f"Conflicting tracker rows for {address}. Check the number and link.")
            matches[address] = (number, link)
        return matches


def build_recipients(names, details):
    """Keep signed senders whose tracker row has both required values."""
    recipients = {}
    for address, name in names.items():
        number, link = details.get(address, ("", ""))
        try:
            url = urlsplit(link)
            valid_link = url.scheme == "https" and url.hostname and not any(c.isspace() for c in link)
        except ValueError:
            valid_link = False
        if not number or not valid_link:
            print(f"Skipped {address}: no participant number and usable HTTPS link in the tracker.")
            continue
        recipients[address] = (name, number, link)
    return recipients


def questionnaire_body(name, number, link, highlight):
    """Format the personalized Hebrew questionnaire message."""
    link = escape(link)
    note = f"<p><strong>{escape(highlight)}</strong></p>" if highlight else ""
    return f"""<html lang="he"><body dir="rtl" style="text-align: right">
<p>היי {escape(name)},</p>
<p>אנחנו שמחים לצאת לדרך ולשלוח את השאלון הראשון למילוי במסגרת המחקר.</p>
<p>מספר הנבדק אותו תצטרכו להזין בשאלון:</p>
<p>{escape(number)}</p>
<p>להלן הקישור לשאלון:</p>
<p dir="ltr" style="text-align: right"><a href="{link}">{link}</a></p>
<p>הקישור הינו אישי ואינו ניתן להעברה.</p>
<p>אנא מלאו את השאלון בקשב ובתשומת לב. משך המענה המשוער אינו עולה על כ-15 דקות.</p>
<p>קישור לשאלון השני יישלח עם סיום השאלון. לפיכך, נודה אם תמלאו את השאלון הראשון במהלך היומיים הקרובים.</p>
<p>לאחר השלמת שני השאלונים, נתאם מפגש לצורך לקיחת דגימה במעבדה שלנו במכון ויצמן.</p>
{note}
<p>תודה רבה על שיתוף הפעולה,</p>
<p>בברכה,</p>
<p>גילי</p>
</body></html>"""


def prepare_message(outlook, address, values, highlight):
    """Create one message using the study mailbox and personal questionnaire details."""
    message = outlook.CreateItem(0)
    for account in outlook.Session.Accounts:
        if (account.SmtpAddress or "").strip().casefold() == MAILBOX.casefold():
            message.SendUsingAccount = account
            break
    else:
        message.SentOnBehalfOfName = MAILBOX

    message.To = address
    message.Subject = SUBJECT
    message.HTMLBody = questionnaire_body(*values, highlight)
    return message


def submit_questionnaires(outlook, recipients, highlight, log_path):
    """Submit each questionnaire at most once per address on this Windows profile."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(log_path)) as log:
        log.execute(
            "CREATE TABLE IF NOT EXISTS attempts "
            "(address TEXT PRIMARY KEY, submitted INTEGER NOT NULL DEFAULT 0)"
        )
        submitted = 0
        for address, values in recipients.items():
            if log.execute("SELECT 1 FROM attempts WHERE address = ?", (address,)).fetchone():
                print(f"Skipped {address}: a questionnaire send attempt is already recorded.")
                continue
            message = prepare_message(outlook, address, values, highlight)
            if not reserve_address(log, address):
                continue
            try:
                message.Send()
            except Exception as error:
                raise RuntimeError(
                    f"Outlook did not confirm submission to {address}. "
                    "Check Sent Items and Outbox before retrying manually."
                ) from error
            with log:
                log.execute("UPDATE attempts SET submitted = 1 WHERE address = ?", (address,))
            submitted += 1
            print(f"Submitted to Outlook: {address}")
    print(f"Submitted {submitted} questionnaire email(s).")


def send_questionnaires(outlook, recipients, highlight, log_path, *, report=None):
    """Submit the questionnaires and sync successful submissions to Excel."""
    if report is None:
        report = REPORT
    already_invited = read_invited_addresses(report)
    pending = {address: values for address, values in recipients.items()
               if address not in already_invited}
    if not pending:
        print("Questionnaire 1 is already recorded as sent for these participants.")
        return
    try:
        submit_questionnaires(outlook, pending, highlight, log_path)
    finally:
        participant_numbers = {address: number for address, (_, number, _) in recipients.items()}
        update_sent_column(
            report, submitted_addresses(log_path), header=FIRST_QUESTIONNAIRE_SENT,
            participant_numbers=participant_numbers,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--number-column", required=True, metavar="LETTER",
                        help="Tracker column containing participant numbers.")
    parser.add_argument("--link-column", required=True, metavar="LETTER",
                        help="Tracker column containing the first questionnaire link.")
    parser.add_argument("--highlight", default="", help="Optional bold note in the message.")
    parser.add_argument("--send", action="store_true", help="Submit the emails through Outlook.")
    args = parser.parse_args()

    try:
        number_col = column_index_from_string(args.number_column.strip().upper())
        link_col = column_index_from_string(args.link_column.strip().upper())
        if max(number_col, link_col) > 16384 or len({EMAIL_COLUMN, number_col, link_col}) != 3:
            raise ValueError("Use distinct valid Excel columns for email (E), number, and link.")

        names = signed_names(REPORT)
        if not names:
            print("No sender rows are marked Signed consent PDF = 1.")
            return
        details = participant_details(TRACKER, names, number_col, link_col)
        recipients = build_recipients(names, details)
        if not args.send:
            print(f"Preview of {len(recipients)} questionnaire email(s). Subject: {SUBJECT}")
            for address, (name, number, link) in recipients.items():
                print(f"  {name} <{address}> | {number} | {link}")
            if args.highlight:
                print(f"Highlight: {args.highlight}")
            return

        if not recipients:
            return
        if sys.platform != "win32":
            raise RuntimeError("Sending requires Windows with classic Outlook.")

        from pywintypes import com_error
        from win32com.client import Dispatch

        try:
            outlook = Dispatch("Outlook.Application")
            log_path = send_log_path().with_name("questionnaire_1_send_log.sqlite3")
            send_questionnaires(outlook, recipients, args.highlight, log_path)
        except com_error as error:
            raise RuntimeError(f"Outlook returned an error: {error}") from error
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
