"""List Hair Project Inbox messages from senders absent from column E."""

from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
import os
import sqlite3
import sys

from openpyxl import Workbook, load_workbook


MAILBOX = "kimchi_hair@weizmann.ac.il"
DATA_FOLDER = Path(r"C:\Users\Administrator\OneDrive - weizmann.ac.il (1)\recruiment_automatic")
TRACKER = DATA_FOLDER / "Follow_participants_hair_project.xlsm"
REPORT = TRACKER.with_name("Hair_Project_Unlisted_Emails.xlsx")
FIRST_EMAIL_SENT = "First email sent"
SHEET_NAME = "קישורים לשאלונים"
EXCLUDED_SENDERS = ("smartsurvey", "calendly", "kimchi_h", "chatgpt")

OL_FOLDER_SENT_MAIL = 5
OL_FOLDER_INBOX = 6
OL_MAIL = 43
SMTP_PROPERTY = "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"
ON_BEHALF_SMTP_PROPERTY = "http://schemas.microsoft.com/mapi/proptag/0x5D02001F"


def read_participant_emails(path):
    """Read email addresses from column E of the tracker."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook[SHEET_NAME] if SHEET_NAME else workbook.worksheets[0]
        cells = sheet.iter_rows(min_col=5, max_col=5, values_only=True)
        return {value.strip().casefold() for (value,) in cells
                if isinstance(value, str) and "@" in value}
    finally:
        workbook.close()


def open_inbox(outlook):
    """Open the study Inbox from the current Outlook profile."""
    for account in outlook.Accounts:
        if (account.SmtpAddress or "").casefold() == MAILBOX.casefold():
            return account.DeliveryStore.GetDefaultFolder(OL_FOLDER_INBOX)

    recipient = outlook.CreateRecipient(MAILBOX)
    if not recipient.Resolve():
        raise RuntimeError(f"Outlook could not resolve {MAILBOX}.")
    return outlook.GetSharedDefaultFolder(recipient, OL_FOLDER_INBOX)


def sender_email(message):
    """Get the sender's SMTP address, including for Exchange senders."""
    address = message.SenderEmailAddress or ""
    if message.SenderEmailType == "EX":
        sender = message.Sender
        if sender is not None:
            user = sender.GetExchangeUser()
            if user is not None and user.PrimarySmtpAddress:
                address = user.PrimarySmtpAddress
            elif "@" not in address:
                address = sender.PropertyAccessor.GetProperty(SMTP_PROPERTY)
    return (address or "").strip()


def find_unlisted_messages(inbox, participant_emails, com_error):
    """Return matching rows, Inbox counts by sender, and unreadable address count."""
    rows = []
    received_counts = Counter()
    skipped = 0
    for message in inbox.Items:
        if message.Class != OL_MAIL:
            continue
        try:
            address = sender_email(message)
        except com_error:
            address = ""
        if "@" not in address:
            skipped += 1
            continue
        address_lower = address.casefold()
        received_counts[address_lower] += 1
        if address_lower in participant_emails:
            continue

        name = message.SenderName or ""
        name_lower = name.casefold()
        if any(sender in name_lower or sender in address_lower
               for sender in EXCLUDED_SENDERS):
            continue

        sent = message.SentOn
        sent_at = datetime(sent.year, sent.month, sent.day,
                           sent.hour, sent.minute, sent.second)
        rows.append((name, address, message.Subject or "", sent_at))

    rows.sort(key=lambda row: row[3], reverse=True)
    return rows, received_counts, skipped


def open_study_sent_items(inbox):
    """Open Sent Items in the same mailbox as the study Inbox."""
    store = inbox.Store or inbox.Parent.Store
    if store is not None:
        sent = store.GetDefaultFolder(OL_FOLDER_SENT_MAIL)
        if sent is not None:
            return sent

    for folder in inbox.Parent.Folders:
        if folder.Name.casefold() in ("sent items", "פריטים שנשלחו"):
            return folder
    raise RuntimeError("The study mailbox's Sent Items folder is unavailable.")


def mapi_address(item, property_name, com_error):
    """Read and normalize an Outlook SMTP property if present."""
    try:
        address = item.PropertyAccessor.GetProperty(property_name)
    except com_error:
        return ""
    return (address or "").strip().casefold()


def sent_to_addresses(outlook, inbox, com_error):
    """Collect recipients of mail sent from or on behalf of the study mailbox."""
    study_sent = open_study_sent_items(inbox)
    default_sent = outlook.GetDefaultFolder(OL_FOLDER_SENT_MAIL)
    folders = [(study_sent, False)]
    if default_sent is not None and default_sent.EntryID != study_sent.EntryID:
        folders.append((default_sent, True))

    sent_to = set()
    for folder, check_sender in folders:
        for message in folder.Items:
            if message.Class != OL_MAIL:
                continue
            if check_sender:
                from_address = mapi_address(message, ON_BEHALF_SMTP_PROPERTY, com_error)
                if not from_address:
                    from_address = sender_email(message).casefold()
                if from_address != MAILBOX.casefold():
                    continue

            for recipient in message.Recipients:
                address = (recipient.Address or "").strip().casefold()
                if "@" not in address:
                    address = mapi_address(recipient, SMTP_PROPERTY, com_error)
                if "@" in address:
                    sent_to.add(address)
    return sent_to


def first_time_unanswered(address, received_counts, sent_to):
    """Flag a sender with one incoming message and no outgoing contact."""
    address = address.casefold()
    if received_counts[address] != 1:
        return 0
    if sent_to is None:
        return None
    return int(address not in sent_to)


def send_log_path():
    """Return the recruitment send log for this Windows profile."""
    return Path(os.environ["LOCALAPPDATA"]) / "HairProject" / "recruitment_send_log.sqlite3"


def submitted_addresses(log_path):
    """Read addresses for which Outlook accepted a first email."""
    if not log_path.is_file():
        return set()
    with closing(sqlite3.connect(log_path)) as log:
        if not log.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'attempts'"
        ).fetchone():
            return set()
        return {address for (address,) in log.execute(
            "SELECT address FROM attempts WHERE submitted = 1"
        )}


def save_report(rows, path, submitted=()):
    """Write the results to a separate Excel file."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Unlisted emails"
    sheet.append(["Sender name", "Sender email", "Subject", "Sent at", "First-time unanswered", FIRST_EMAIL_SENT])
    for row_number, row in enumerate(rows, start=2):
        for column, value in enumerate(row[:3], start=1):
            cell = sheet.cell(row_number, column, value)
            cell.data_type = "s"  # Keep email text literal, even if it starts with "=".
        sheet.cell(row_number, 4, row[3]).number_format = "yyyy-mm-dd hh:mm:ss"
        sheet.cell(row_number, 5, row[4])
        if row[1].casefold() in submitted:
            sheet.cell(row_number, 6, 1)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in zip("ABCDEF", (28, 38, 60, 23, 25, 20)):
        sheet.column_dimensions[column].width = width
    workbook.save(path)


def main():
    """Compare the tracker with the Outlook Inbox and save the report."""
    if sys.platform != "win32":
        raise SystemExit("Run this script on Windows with classic Outlook.")

    from pywintypes import com_error
    from win32com.client import Dispatch

    try:
        participant_emails = read_participant_emails(TRACKER)
        outlook = Dispatch("Outlook.Application").GetNamespace("MAPI")
        inbox = open_inbox(outlook)
        rows, received_counts, skipped = find_unlisted_messages(inbox, participant_emails, com_error)
        if rows:
            try:
                sent_to = sent_to_addresses(outlook, inbox, com_error)
            except (RuntimeError, com_error) as error:
                print(f"Could not check Sent Items: {error}")
                sent_to = None
            rows = [(*row, first_time_unanswered(row[1], received_counts, sent_to))
                    for row in rows]
        save_report(rows, REPORT, submitted_addresses(send_log_path()))
    except (OSError, KeyError, RuntimeError, sqlite3.Error, com_error) as error:
        raise SystemExit(f"Could not create the report: {error}") from error

    print(f"Found {len(rows)} email(s). Report saved to {REPORT}")
    if skipped:
        print(f"Skipped {skipped} message(s) whose sender address could not be read.")


if __name__ == "__main__":
    main()
