"""Preview or send Hair Project recruitment emails from the Outlook report."""

import argparse
from contextlib import closing
from datetime import date, datetime
from html import escape
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
from pywintypes import com_error
from win32com.client import Dispatch

from openpyxl import load_workbook

from check_hair_project_inbox import (
    DATA_FOLDER,
    FIRST_EMAIL_SENT,
    MAILBOX,
    REPORT,
    TRACKER,
    earliest_report_date,
    find_unlisted_messages,
    first_time_unanswered,
    open_inbox,
    read_participant_emails,
    send_log_path,
    sent_to_addresses,
    submitted_addresses,
)


ATTACHMENT = DATA_FOLDER / "Templates" / "הסכמה.pdf"
START_DATE = date(2026, 11, 1)
SUBJECT = "מחקר השיער במכון ויצמן למדע"
FIRST_REPLY_PROPERTY = "http://schemas.microsoft.com/mapi/string/{00020329-0000-0000-C000-000000000046}/HairProjectFirstReply"
EMAIL_ADDRESS = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


def on_or_after_start(value):
    """Check the incoming email date against the inclusive cutoff."""
    if isinstance(value, datetime):
        value = value.date()
    return isinstance(value, date) and value >= START_DATE


def read_candidates(report):
    """Read distinct unanswered senders with no recorded first reply."""
    workbook = load_workbook(report, read_only=True, data_only=True)
    try:
        rows = workbook["Unlisted emails"].values
        headers = next(rows, ())
        name_col = headers.index("Sender name")
        address_col = headers.index("Sender email")
        flag_col = headers.index("First-time unanswered")
        date_col = headers.index("Sent at")
        sent_col = headers.index(FIRST_EMAIL_SENT) if FIRST_EMAIL_SENT in headers else None
        candidates = {}
        sent = set()
        for row in rows:
            address = str(row[address_col] or "").strip().casefold()
            if sent_col is not None and row[sent_col] in (1, "1"):
                sent.add(address)
            if type(row[flag_col]) is not int or row[flag_col] != 1:
                continue
            if not on_or_after_start(row[date_col]):
                continue
            if not EMAIL_ADDRESS.fullmatch(address):
                raise ValueError(f"Invalid sender address in the report: {address!r}")
            candidates.setdefault(address, str(row[name_col] or "").strip())
        return {address: name for address, name in candidates.items() if address not in sent}
    finally:
        workbook.close()


def message_body(name):
    """Personalize the greeting and format the Hebrew message right to left."""
    greeting = f"היי {escape(name)}," if name else "היי,"
    return f"""<div lang="he" dir="rtl" style="text-align: right">
<p>{greeting}</p>
<p>תודה על פנייתך, המחקר מתבצע במכון ויצמן למדע, והוא בוחן קשר בין סמנים ביולוגיים בשיער למאפייני אישיות.</p>
<p>ההשתתפות כוללת:</p>
<ul>
<li>מילוי שני שאלונים מהבית (כ-10 דקות כל אחד)</li>
<li>מתן דגימת שיער במכון</li>
</ul>
<p>התגמול הינו 80 ₪.</p>
<p>נשמח לוודא כמה פרטים:</p>
<ol>
<li>האם תוכלו להגיע למעבדה במכון ויצמן?</li>
<li>האם השיער שלכם טבעי (לא עבר צביעה או טיפול כימי לאחרונה)?</li>
<li>האם השיער שלכם הוא באורך של לפחות 2 ס"מ?</li>
<li>האם גילכם בין 18 ל-45?</li>
</ol>
<p><strong>אם זה רלוונטי עבורכם, מצרפת טופס הסכמה, לאחר שתחתמו עליו נוכל להתקדם לשלב מילוי השאלונים.</strong></p>
<p>תודה רבה,<br>רותי</p>
</div>"""


def eligible_inquiries(session, candidates, com_error):
    """Recheck Inbox, tracker, and Sent Items before using an Excel row."""
    inbox = open_inbox(session)
    participants = read_participant_emails(TRACKER)
    start_date = earliest_report_date(REPORT)
    originals = {}
    rows, counts, _ = find_unlisted_messages(
        inbox, participants, com_error, start_date=start_date, originals=originals
    )
    sent_to = sent_to_addresses(session, inbox, com_error, start_date=start_date)
    eligible = {}
    for _, sender, _, sent_at in rows:
        address = sender.casefold()
        if address in candidates and on_or_after_start(sent_at) and first_time_unanswered(address, counts, sent_to) == 1:
            eligible[address] = session.GetItemFromID(originals[address], inbox.StoreID)
    return eligible


def is_first_reply(message):
    if (message.Subject or "").strip().casefold() == SUBJECT.casefold():
        return True
    try:
        return message.PropertyAccessor.GetProperty(FIRST_REPLY_PROPERTY) == "1"
    except com_error:
        return False


def prepare_message(outlook, original, address, name):
    """Reply to the original inquiry and keep its subject and quoted body."""
    message = original.Reply()
    for account in outlook.Session.Accounts:
        if (account.SmtpAddress or "").strip().casefold() == MAILBOX.casefold():
            message.SendUsingAccount = account
            break
    else:
        message.SentOnBehalfOfName = MAILBOX

    message.To = address
    quoted_body = message.HTMLBody or ""
    if not quoted_body and message.Body:
        quoted_body = f"<pre>{escape(message.Body)}</pre>"
    message.BodyFormat = 2  # Outlook HTML format.
    response = message_body(name) + "<br>"
    body_tag = re.search(r"<body\b[^>]*>", quoted_body, re.IGNORECASE)
    if body_tag:
        insert_at = body_tag.end()
        message.HTMLBody = quoted_body[:insert_at] + response + quoted_body[insert_at:]
    else:
        message.HTMLBody = f"<html><body>{response}{quoted_body}</body></html>"
    message.PropertyAccessor.SetProperty(FIRST_REPLY_PROPERTY, "1")
    message.Attachments.Add(str(ATTACHMENT))
    return message


def reserve_address(log, address):
    """Record the attempt before submitting so an interrupted run cannot resend it."""
    with log:
        result = log.execute(
            "INSERT OR IGNORE INTO attempts (address) VALUES (?)", (address,)
        )
    return result.rowcount == 1


def send_batch(outlook, candidates, eligible, log_path):
    """Submit eligible emails, at most one attempt per address in the local log."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(log_path)) as log:
        log.execute(
            "CREATE TABLE IF NOT EXISTS attempts "
            "(address TEXT PRIMARY KEY, submitted INTEGER NOT NULL DEFAULT 0)"
        )
        submitted = 0
        for address, name in candidates.items():
            if address not in eligible:
                print(f"Skipped {address}: no longer eligible in Outlook or the tracker.")
                continue
            if log.execute("SELECT 1 FROM attempts WHERE address = ?", (address,)).fetchone():
                print(f"Skipped {address}: a previous attempt is recorded.")
                continue

            message = prepare_message(outlook, eligible[address], address, name)
            if not reserve_address(log, address):
                print(f"Skipped {address}: another attempt is recorded.")
                continue

            try:
                message.Send()
            except Exception as error:
                raise RuntimeError(
                    f"Outlook could not confirm submission to {address}. "
                    "Check Sent Items and Outbox before retrying this address manually."
                ) from error

            with log:
                log.execute("UPDATE attempts SET submitted = 1 WHERE address = ?", (address,))
            submitted += 1
            print(f"Submitted to Outlook: {address}")

    print(f"Submitted {submitted} email(s) to Outlook.")


def save_drafts(outlook, candidates, eligible, log_path, limit=None):
    """Save each first reply once for a coordinator to review in Outlook."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(log_path)) as log:
        log.execute(
            "CREATE TABLE IF NOT EXISTS draft_attempts (address TEXT PRIMARY KEY)"
        )
        has_send_log = log.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'attempts'"
        ).fetchone()
        saved = 0
        for address, name in candidates.items():
            if saved == limit:
                break
            if address not in eligible:
                continue
            if has_send_log and log.execute(
                "SELECT 1 FROM attempts WHERE address = ?", (address,)
            ).fetchone():
                continue
            if log.execute("SELECT 1 FROM draft_attempts WHERE address = ?", (address,)).fetchone():
                continue

            message = prepare_message(outlook, eligible[address], address, name)
            with log:
                reserved = log.execute(
                    "INSERT OR IGNORE INTO draft_attempts VALUES (?)", (address,)
                ).rowcount
            if not reserved:
                continue
            try:
                message.Save()
            except com_error as error:
                raise RuntimeError(
                    f"Outlook could not confirm saving a draft for {address}. "
                    "Check Drafts and prepare this reply manually if needed."
                ) from error
            saved += 1
    print(f"Saved {saved} first reply draft(s) for review in Outlook.")


def update_sent_column(report, submitted, *, header=FIRST_EMAIL_SENT, participant_numbers=None):
    """Mark submitted emails and write participant numbers when provided."""
    workbook = load_workbook(report)
    try:
        sheet = workbook["Unlisted emails"]
        headers = [cell.value for cell in sheet[1]]
        address_col = headers.index("Sender email") + 1
        if header in headers:
            sent_col = headers.index(header) + 1
        else:
            sent_col = len(headers) + 1
        sheet.cell(1, sent_col, header)

        if participant_numbers is not None:
            number_header = "Participant number"
            if number_header in headers:
                number_col = headers.index(number_header) + 1
            else:
                number_col = sheet.max_column + 1
                sheet.cell(1, number_col, number_header)

        for row in range(2, sheet.max_row + 1):
            address = (sheet.cell(row, address_col).value or "").strip().casefold()
            if address in submitted:
                sheet.cell(row, sent_col, 1)
                if participant_numbers is not None and address in participant_numbers:
                    cell = sheet.cell(row, number_col, participant_numbers[address])
                    cell.data_type = "s"

        sheet.auto_filter.ref = sheet.dimensions
        with TemporaryDirectory(dir=report.parent) as folder:
            staged = Path(folder) / report.name
            workbook.save(staged)
            staged.replace(report)
    finally:
        workbook.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true", help="Send emails through classic Outlook.")
    mode.add_argument("--drafts", action="store_true", help="Save replies to Outlook Drafts for review.")
    parser.add_argument("--draft-limit", type=int, help="Maximum number of new drafts this run.")
    args = parser.parse_args()
    if args.draft_limit is not None and (not args.drafts or args.draft_limit < 1):
        parser.error("--draft-limit requires --drafts and a positive number.")

    try:
        candidates = read_candidates(REPORT)
        if not candidates:
            print(f"No rows marked 1 with a sent date on or after {START_DATE}.")
            if args.send and sys.platform == "win32":
                update_sent_column(REPORT, submitted_addresses(send_log_path()))
            return
        if not ATTACHMENT.is_file():
            raise FileNotFoundError(f"Consent PDF not found: {ATTACHMENT}")

        if not (args.send or args.drafts):
            print(f"Preview: {len(candidates)} candidate(s) marked 1 on or after {START_DATE}.")
            for address, name in candidates.items():
                print(f"  {name} <{address}>" if name else f"  {address}")
            print(f"Subject: Outlook reply to the original inquiry\nAttachment: {ATTACHMENT}")
            return

        if sys.platform != "win32":
            raise RuntimeError("This mode requires Windows with classic Outlook.")

        #connection to outlook interface
        outlook = Dispatch("Outlook.Application")
        try:
            eligible = eligible_inquiries(outlook.Session, candidates, com_error)
            log_path = send_log_path()
            if args.drafts:
                save_drafts(outlook, candidates, eligible, log_path, args.draft_limit)
                return
            try:
                send_batch(outlook, candidates, eligible, log_path)
            finally:
                update_sent_column(REPORT, submitted_addresses(log_path))
        except com_error as error:
            raise RuntimeError(f"Outlook returned an error: {error}") from error
    except (OSError, KeyError, ValueError, RuntimeError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
