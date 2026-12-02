"""Preview or send questionnaire 2 after SmartSurvey confirms questionnaire 1."""

import argparse
from contextlib import closing
from html import escape
import sqlite3
import sys
from urllib.parse import parse_qs, urlsplit

from openpyxl import load_workbook

from check_first_questionnaire_completion import (
    REPORT,
    fetch_completed_numbers,
    participant_number,
    read_invited_addresses,
    read_tracker_numbers,
)
from check_hair_project_inbox import MAILBOX, TRACKER, send_log_path
from send_hair_project_questionnaire import build_recipients, participant_details
from send_hair_project_replies import EMAIL_ADDRESS, reserve_address


SUBJECT = "השאלון השני במסגרת מחקר השיער"
BOOKING_LINK = "https://calendly.com/kimchi_hair-weizmann/meet-with-me"


'''
Input: report, the Excel report path, and addresses, the eligible email addresses.
Output: a dictionary mapping eligible email addresses to usable first names.
'''
def read_names(report, addresses):
    names = {}
    with closing(load_workbook(report, read_only=True, data_only=True)) as workbook:
        rows = workbook["Unlisted emails"].values
        headers = next(rows, ())
        email_col = headers.index("Sender email")
        name_col = headers.index("Sender name")
        for row in rows:
            address = str(row[email_col] or "").strip().casefold()
            if address not in addresses or not EMAIL_ADDRESS.fullmatch(address):
                continue
            words = str(row[name_col] or "").split(maxsplit=1)
            if words:
                name = words[0].rstrip(",")
                if name and "@" not in name:
                    names.setdefault(address, name)
    return names


'''
Input: report and tracker, the paths to the unlisted report and participant tracker.
Output: a dictionary mapping eligible emails to (first name, participant number,
personal questionnaire 2 link) after SmartSurvey confirms questionnaire 1 completion.
'''
def questionnaire_two_recipients(report, tracker):
    invited = read_invited_addresses(report)
    numbers = read_tracker_numbers(tracker, invited) if invited else {}
    if not numbers:
        return {}

    completed = fetch_completed_numbers()
    eligible = {address: number for address, number in numbers.items() if number in completed}
    names = read_names(report, eligible)
    if len(names) != len(eligible):
        print(f"Skipped {len(eligible) - len(names)} participant(s) without a usable sender name or email.")
    details = participant_details(tracker, names, 3, 11)
    recipients = build_recipients(names, details)

    verified = {}
    for address, values in recipients.items():
        _, number, link = values
        url = urlsplit(link)
        link_ids = parse_qs(url.query).get("ID", [])
        if (url.hostname != "www.smartsurvey.co.uk" or url.path.rstrip("/") != "/t/600LIX"
                or len(link_ids) != 1
                or participant_number(link_ids[0]) != eligible[address]
                or participant_number(number) != eligible[address]):
            print(f"Skipped {address}: column K does not have the expected questionnaire 2 link and ID.")
            continue
        verified[address] = values
    return verified


'''
Input: the participant's first name, number, personal link, and optional highlight text.
Output: the questionnaire 2 email body as an HTML string in Hebrew.
'''
def questionnaire_body(name, number, link, highlight):
    link = escape(link)
    note = f"<p><strong>{escape(highlight)}</strong></p>" if highlight else ""
    return f"""<html lang="he"><body dir="rtl" style="text-align: right">
<p>היי {escape(name)},</p>
<p>אנחנו שמחים לשלוח לך את השאלון השני למילוי במסגרת המחקר.</p>
<p>מספר הנבדק שלך:</p>
<p>{escape(number)}</p>
<p>להלן הקישור לשאלון:</p>
<p dir="ltr" style="text-align: right"><a href="{link}">{link}</a></p>
<p>הקישור הינו אישי.</p>
<p>אנא מלאו את השאלון בקשב ובתשומת לב. משך המענה המשוער אינו עולה על כ-10 דקות.</p>
<p>לאחר השלמת השאלון, יש לקבוע מועד להגעה למעבדה במכון ויצמן לצורך מתן דגימת שיער, דרך הקישור:</p>
<p dir="ltr" style="text-align: right"><a href="{BOOKING_LINK}">{BOOKING_LINK}</a></p>
<p>לתשומת ליבך, בעת קביעת המועד יש להזין מספר טלפון נייד, מספר תעודת זהות ומספר רכב, לצורך אישור כניסה למכון.</p>
{note}
<p>תודה רבה על שיתוף הפעולה,</p>
<p>בברכה,</p>
<p>גילי</p>
</body></html>"""


'''
Input: an Outlook application, recipient email, (name, number, link), and optional highlight text.
Output: an unsent Outlook message with the sender, recipient, subject, and HTML body set.
'''
def prepare_message(outlook, address, values, highlight):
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


'''
Input: log_path, the path to the SQLite send log.
Output: a set of email addresses with recorded send attempts, or an empty set if
the log file or attempts table is absent. The log is opened in read-only mode.
'''
def previous_attempts(log_path):
    if not log_path.is_file():
        return set()
    with closing(sqlite3.connect(log_path.as_uri() + "?mode=ro", uri=True)) as log:
        if not log.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'attempts'"
        ).fetchone():
            return set()
        return {address for (address,) in log.execute("SELECT address FROM attempts")}


'''
Input: an Outlook application, a mapping of emails to (name, number, link),
optional highlight text, and the SQLite send log path.
Output: submits eligible messages to Outlook, records attempts and successful
submissions in the log, and prints the number submitted. Returns None.
'''
def send_questionnaires(outlook, recipients, highlight, log_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(log_path)) as log:
        log.execute(
            "CREATE TABLE IF NOT EXISTS attempts "
            "(address TEXT PRIMARY KEY, submitted INTEGER NOT NULL DEFAULT 0)"
        )
        submitted = 0
        for address, values in recipients.items():
            message = prepare_message(outlook, address, values, highlight)
            if not reserve_address(log, address):
                print(f"Skipped {address}: a questionnaire 2 attempt is already recorded.")
                continue
            try:
                message.Send()
            except Exception as error:
                raise RuntimeError(
                    f"Outlook did not confirm submission to {address}. Check Outbox and Sent Items."
                ) from error
            with log:
                log.execute("UPDATE attempts SET submitted = 1 WHERE address = ?", (address,))
            submitted += 1
    print(f"Submitted {submitted} questionnaire 2 email(s) to Outlook.")


'''
Input: the configured Excel files, SmartSurvey responses, the send log, and the
optional --send and --highlight command-line flags.
Output: prints a preview by default or submits eligible messages through Outlook
with --send. Returns None.
'''
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--highlight", default="", help="Optional bold note in the email.")
    parser.add_argument("--send", action="store_true", help="Submit emails through classic Outlook.")
    args = parser.parse_args()

    try:
        recipients = questionnaire_two_recipients(REPORT, TRACKER)
        if not recipients:
            print("No eligible questionnaire 2 recipients matched.")
            return
        log_path = send_log_path().with_name("questionnaire_2_send_log.sqlite3").resolve()
        attempted = previous_attempts(log_path)
        recipients = {address: values for address, values in recipients.items()
                      if address not in attempted}
        if not recipients:
            print("All eligible recipients already have a questionnaire 2 send attempt.")
            return
        if not args.send:
            print(f"Preview of {len(recipients)} questionnaire 2 email(s).")
            for address, (name, number, link) in recipients.items():
                print(f"  {name} <{address}> | {number} | {link}")
            if args.highlight:
                print(f"Highlight: {args.highlight}")
            return
        if sys.platform != "win32":
            raise RuntimeError("Sending requires Windows with classic Outlook.")

        from pywintypes import com_error
        from win32com.client import Dispatch

        try:
            send_questionnaires(Dispatch("Outlook.Application"), recipients, args.highlight, log_path)
        except com_error as error:
            raise RuntimeError(f"Outlook returned an error: {error}") from error
    except (OSError, KeyError, ValueError, RuntimeError, sqlite3.Error) as error:
        raise SystemExit(f"Could not prepare questionnaire 2: {error}") from error


if __name__ == "__main__":
    main()
