"""Check recruitment follow-ups and save completed Hair Project consent PDFs."""

import argparse
from datetime import datetime
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import pymupdf
from openpyxl import load_workbook

from check_hair_project_inbox import (
    DATA_FOLDER,
    FIRST_EMAIL_SENT,
    MAILBOX,
    OL_FOLDER_SENT_MAIL,
    OL_MAIL,
    ON_BEHALF_SMTP_PROPERTY,
    REPORT,
    SMTP_PROPERTY,
    mapi_address,
    open_inbox,
    open_study_sent_items,
    sender_email,
)
from send_hair_project_replies import ATTACHMENT, SUBJECT


SIGNATURE_FOLDER = DATA_FOLDER / "Signatures"
SECOND_EMAIL = "Second email received"
SIGNED_PDF = "Signed consent PDF"
FORM_PAGE = 3
# Regions on page 4 of the study 3419-1 template, in PDF points.
FORM_REGIONS = (
    (330, 169, 525, 186.5),  # Participant name
    (231, 169, 297, 186.5),  # Participant signature
    (83, 169, 212, 186.5),   # Participant ID
    (527, 396, 538, 407.5),  # Inside the approval checkbox
)
# Printed labels used to confirm page alignment.
FORM_ANCHORS = (
    ("3419-1", 263, 94),
    ("הסכמת", 511, 139),
    ("חתימה", 300, 177),
    ("מאשר", 496, 397),
)


def normalize(value):
    return str(value or "").strip().casefold()


def outlook_datetime(value):
    """Use the local clock fields in Outlook's date and time."""
    return datetime(value.year, value.month, value.day,
                    value.hour, value.minute, value.second)


def recruitment_sent_times(session, inbox, tracked, com_error):
    """Find the first matching recruitment email sent to each tracked address."""
    study_sent = open_study_sent_items(inbox)
    default_sent = session.GetDefaultFolder(OL_FOLDER_SENT_MAIL)
    folders = [(study_sent, False)]
    if default_sent is not None and default_sent.EntryID != study_sent.EntryID:
        folders.append((default_sent, True))

    sent_times = {}
    for folder, check_sender in folders:
        for message in folder.Items:
            if message.Class != OL_MAIL or normalize(message.Subject) != normalize(SUBJECT):
                continue
            if check_sender:
                address = mapi_address(message, ON_BEHALF_SMTP_PROPERTY, com_error)
                if not address:
                    address = normalize(sender_email(message))
                if address != MAILBOX.casefold():
                    continue

            for recipient in message.Recipients:
                address = normalize(recipient.Address)
                if "@" not in address:
                    address = mapi_address(recipient, SMTP_PROPERTY, com_error)
                if address in tracked:
                    sent = outlook_datetime(message.SentOn)
                    sent_times[address] = min(sent, sent_times.get(address, sent))
    return sent_times


def form_page(document):
    """Locate page 4 and check the expected size and printed labels."""
    if len(document) != 4:
        return None
    page = document[FORM_PAGE]
    if page.rotation or tuple(page.rect) != (0, 0, 612, 792):
        return None

    words = page.get_text("words")
    for label, x, y in FORM_ANCHORS:
        if not any(word in (label, label[::-1]) and abs(left - x) < 2
                   and abs(top - y) < 2 for left, top, _, _, word, *_ in words):
            return None
    return page


def region_pixels(page):
    """Render only the four participant fields, including visible annotations."""
    return tuple(
        page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY,
                        clip=pymupdf.Rect(region), annots=True).samples
        for region in FORM_REGIONS
    )


def blank_reference(path):
    with pymupdf.open(path) as document:
        page = form_page(document)
        if page is None:
            raise ValueError("The consent template does not match the expected page layout.")
        reference = region_pixels(page)
    if any(sum(pixel < 200 for pixel in region) >= 12 for region in reference):
        raise ValueError("Use a blank consent template with the four participant fields empty.")
    return reference


def has_completed_fields(path, reference):
    """Check for visible entries in all four areas of the matching form."""
    with pymupdf.open(path) as document:
        page = form_page(document)
        if page is None:
            return False
        return all(
            sum(old > 235 and new < 200 for old, new in zip(blank, filled)) >= 12
            for blank, filled in zip(reference, region_pixels(page))
        )


def save_completed_pdf(path, output_folder):
    """Save the original PDF once, with a filename that contains no personal details."""
    contents = path.read_bytes()
    digest = hashlib.sha256(contents).hexdigest()
    output_folder.mkdir(parents=True, exist_ok=True)
    destination = output_folder / f"Consent_{digest}.pdf"
    if not destination.exists():
        with TemporaryDirectory(dir=output_folder) as folder:
            staged = Path(folder) / destination.name
            staged.write_bytes(contents)
            staged.replace(destination)
    return destination


def check_attachments(message, reference, output_folder, com_error):
    """Save the first PDF on the message that passes all four checks."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "attachment.pdf"
        for attachment in message.Attachments:
            if not attachment.FileName.casefold().endswith(".pdf"):
                continue
            try:
                attachment.SaveAsFile(str(path))
                if has_completed_fields(path, reference):
                    return save_completed_pdf(path, output_folder)
                print("A follow-up PDF needs manual review.")
            except (com_error, pymupdf.FileDataError, ValueError):
                print("A follow-up PDF could not be checked. Review the Outlook attachment.")
            finally:
                path.unlink(missing_ok=True)
    return None


def check_follow_ups(inbox, sent_times, reference, output_folder, com_error):
    """Match Inbox mail received after the first recruitment email."""
    replies = set()
    signed = {}
    for message in inbox.Items:
        if message.Class != OL_MAIL:
            continue
        try:
            address = normalize(sender_email(message))
        except com_error:
            continue
        if address not in sent_times or outlook_datetime(message.ReceivedTime) <= sent_times[address]:
            continue

        replies.add(address)
        if address not in signed:
            saved = check_attachments(message, reference, output_folder, com_error)
            if saved:
                signed[address] = saved
    return replies, signed


def find_tracked_rows(sheet):
    """Get Excel row numbers and addresses marked First email sent = 1."""
    columns = {cell.value: cell.column for cell in sheet[1] if cell.value is not None}
    tracked = {}
    for row in range(2, sheet.max_row + 1):
        sent_flag = sheet.cell(row, columns[FIRST_EMAIL_SENT]).value
        address = normalize(sheet.cell(row, columns["Sender email"]).value)
        if sent_flag == 1 and address:
            tracked[row] = address
    return columns, tracked


def save_results(workbook, sheet, columns, tracked, replies, signed):
    """Update the two Excel columns and link accepted PDFs from the signed flag."""
    for header in (SECOND_EMAIL, SIGNED_PDF):
        if header not in columns:
            columns[header] = sheet.max_column + 1
            sheet.cell(1, columns[header], header)
            sheet.column_dimensions[sheet.cell(1, columns[header]).column_letter].width = 24

    for row, address in tracked.items():
        if address in replies:
            sheet.cell(row, columns[SECOND_EMAIL], 1)
        if address in signed:
            cell = sheet.cell(row, columns[SIGNED_PDF], 1)
            cell.hyperlink = signed[address].resolve().as_uri()

    sheet.auto_filter.ref = sheet.dimensions
    with TemporaryDirectory(dir=REPORT.parent) as folder:
        staged = Path(folder) / REPORT.name
        workbook.save(staged)
        staged.replace(REPORT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signature-folder", type=Path, default=SIGNATURE_FOLDER,
                        help="Folder where checked consent PDFs are saved.")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Run this script on Windows with classic Outlook.")

    from pywintypes import com_error
    from win32com.client import Dispatch

    try:
        workbook = load_workbook(REPORT)
        try:
            sheet = workbook["Unlisted emails"]
            columns, tracked = find_tracked_rows(sheet)
            replies, signed = set(), {}
            if tracked:
                reference = blank_reference(ATTACHMENT)
                session = Dispatch("Outlook.Application").GetNamespace("MAPI")
                inbox = open_inbox(session)
                sent_times = recruitment_sent_times(session, inbox, set(tracked.values()), com_error)
                replies, signed = check_follow_ups(
                    inbox, sent_times, reference, args.signature_folder, com_error
                )
                missing = len(set(tracked.values()) - sent_times.keys())
                if missing:
                    print(f"No matching recruitment email in Sent Items for {missing} address(es).")
            save_results(workbook, sheet, columns, tracked, replies, signed)
        finally:
            workbook.close()
    except (OSError, KeyError, RuntimeError, ValueError, com_error) as error:
        raise SystemExit(f"Could not check the consent replies: {error}") from error

    print(f"Follow-ups found: {len(replies)}. Completed PDFs found: {len(signed)}.")
    print(f"Updated report: {REPORT}")


if __name__ == "__main__":
    main()
