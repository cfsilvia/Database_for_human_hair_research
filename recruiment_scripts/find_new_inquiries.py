"""Export first-time inquiry senders from the study's classic Outlook mailbox."""

import argparse
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import NAMESPACE_URL, uuid5

import win32com.client
import win32event
from openpyxl import Workbook, load_workbook
from openpyxl.utils.cell import get_column_letter, range_boundaries
from openpyxl.worksheet.table import Table, TableStyleInfo
from pywintypes import com_error


MAILBOX = "kimchi_hair@weizmann.ac.il"
INBOX = 6
SENT_ITEMS = 5
MAIL_ITEM = 43
SHEET_NAME = "New Inquiries"
TABLE_NAME = "New_Inquiries"
HEADERS = ("Full Name", "Email Address", "First Inquiry Date")
RECRUITMENT_FOLDER = Path(
    r"C:\Users\Administrator\OneDrive - weizmann.ac.il\Kimhi_H's files - recruiment_automatic"
)
MAPI = "http://schemas.microsoft.com/mapi/proptag/"


def smtp(value):
    address = str(value or "").strip()
    local, _, domain = address.rpartition("@")
    if local and domain and not any(c.isspace() or c in "<>@" for c in local + domain):
        return address
    return ""


def mapi_property(obj, tag):
    try:
        return obj.PropertyAccessor.GetProperty(MAPI + tag)
    except com_error:
        return None


def entry_smtp(entry):
    if entry is None:
        return ""
    address = smtp(mapi_property(entry, "0x39FE001F")) or smtp(entry.Address)
    if not address and entry.Type == "EX":
        user = entry.GetExchangeUser()
        if user is not None:
            address = smtp(user.PrimarySmtpAddress)
    return address


def sender_smtp(item):
    return (
        smtp(mapi_property(item, "0x5D01001F"))
        or smtp(item.SenderEmailAddress)
        or entry_smtp(item.Sender)
    )


def represented_smtp(item):
    return smtp(mapi_property(item, "0x5D02001F")) or smtp(mapi_property(item, "0x0065001F"))


def open_mailbox():
    try:
        try:
            outlook = win32com.client.GetActiveObject("Outlook.Application")
        except com_error:
            outlook = win32com.client.Dispatch("Outlook.Application")
        session = outlook.GetNamespace("MAPI")
    except com_error as exc:
        code = f"0x{exc.hresult & 0xFFFFFFFF:08X}"
        raise RuntimeError(
            f"Cannot connect to classic Outlook ({code}: {exc.strerror}). Open the study "
            "mailbox in classic Outlook and run PowerShell under the same Windows account "
            "and with the same administrator privileges as Outlook."
        ) from exc

    for account in session.Accounts:
        if smtp(account.SmtpAddress).casefold() == MAILBOX:
            store = account.DeliveryStore
            return session, store.GetDefaultFolder(INBOX), store

    recipient = session.CreateRecipient(MAILBOX)
    if not recipient.Resolve() or entry_smtp(recipient.AddressEntry).casefold() != MAILBOX:
        raise RuntimeError(f"Outlook could not resolve {MAILBOX}.")
    inbox = session.GetSharedDefaultFolder(recipient, INBOX)
    store = next((store for store in session.Stores if store.StoreID == inbox.StoreID), None)
    return session, inbox, store


def mail_items(folder):
    for item in folder.Items:
        if item.Class == MAIL_ITEM and item.Sent:
            yield item


def message_id(item):
    return mapi_property(item, "0x1035001F") or item.EntryID


def read_inbox(inbox):
    inquiries = {}
    issues = []
    try:
        for item in mail_items(inbox):
            address = sender_smtp(item)
            if not address:
                issues.append(f"Inbox sender without a resolvable SMTP address ({item.SenderName!r})")
                continue
            represented = represented_smtp(item)
            if MAILBOX in (address.casefold(), represented.casefold()):
                continue
            key = message_id(item)
            received = item.ReceivedTime.replace(tzinfo=None)
            messages = inquiries.setdefault(address.casefold(), {})
            if key not in messages or received < messages[key][2]:
                messages[key] = (item.SenderName or "", address, received)
    except com_error:
        issues.append("An Outlook error prevented reading the entire Inbox")
    return inquiries, issues


def walk_folders(folder, search_ids):
    if folder.EntryID not in search_ids:
        yield folder
        for child in folder.Folders:
            yield from walk_folders(child, search_ids)


def check_folder(folder, sent_folder_id, candidates, contacted, issues):
    is_sent_folder = folder.EntryID == sent_folder_id
    for item in mail_items(folder):
        sender = "" if is_sent_folder else sender_smtp(item).casefold()
        represented = represented_smtp(item).casefold()
        if is_sent_folder or MAILBOX in (sender, represented):
            for recipient in item.Recipients:
                address = smtp(mapi_property(recipient, "0x39FE001F"))
                address = address or smtp(recipient.Address) or entry_smtp(recipient.AddressEntry)
                if address.casefold() in candidates:
                    contacted.add(address.casefold())
                elif not address:
                    issues.add("Some recipients of study mail could not be resolved")
        elif sender in candidates:
            if message_id(item) not in candidates[sender]:
                contacted.add(sender)
        elif not sender:
            issues.add("Some senders in mailbox history could not be resolved")


def check_history(store, candidates):
    contacted = set()
    issues = set()
    if store is None:
        return contacted, {"Outlook only exposed the shared Inbox"}

    try:
        sent = store.GetDefaultFolder(SENT_ITEMS)
        if sent is None:
            return contacted, {"Sent Items is unavailable for the study mailbox"}
        sent_folder_id = sent.EntryID
        try:
            check_folder(sent, sent_folder_id, candidates, contacted, issues)
        except com_error:
            issues.add("Study Sent Items could not be read completely")
        search_ids = {folder.EntryID for folder in store.GetSearchFolders()}
        root = store.GetRootFolder()
        for folder in walk_folders(root, search_ids):
            if folder.EntryID in (root.EntryID, sent_folder_id):
                continue
            try:
                check_folder(folder, sent_folder_id, candidates, contacted, issues)
            except com_error:
                issues.add("At least one mailbox folder could not be read completely")
    except com_error:
        issues.add("Outlook could not enumerate the study mailbox history")
    return contacted, issues


def verified_inquiries(session, inbox, store):
    inquiries, inbox_issues = read_inbox(inbox)
    for issue in inbox_issues:
        print(f"FLAG: {issue}", flush=True)
    candidates = {address: messages for address, messages in inquiries.items() if len(messages) == 1}
    print(f"Inbox senders skipped for repeat messages: {len(inquiries) - len(candidates)}")
    if not candidates:
        print("No senders with exactly one distinct Inbox message.")
        return []

    contacted, issues = check_history(store, candidates)
    if session.Offline:
        issues.add("Outlook is offline")
    if inbox_issues:
        issues.add("Some Inbox messages could not be verified")

    print(f"Senders skipped for other incoming or outgoing mail: {len(contacted)}")
    rows = [next(iter(candidates[address].values())) for address in sorted(candidates.keys() - contacted)]
    if issues and rows:
        for _, address, _ in rows:
            print(f"FLAG: {address!r}", flush=True)
        print(f"Senders flagged for unverified history: {len(rows)}")
        for issue in sorted(issues):
            print(f"History check: {issue}")
        return []
    return sorted(rows, key=lambda row: row[2])


def get_table_area(workbook):
    for sheet in workbook.worksheets:
        if TABLE_NAME in sheet.tables:
            table = sheet.tables[TABLE_NAME]
            left, top, right, bottom = range_boundaries(table.ref)
            if right - left != 2 or table.totalsRowCount or table.totalsRowShown:
                raise ValueError("The existing inquiries table has an unsupported layout.")
            return sheet, table, left, top, bottom
    if SHEET_NAME not in workbook:
        sheet = workbook.create_sheet(SHEET_NAME)
        sheet.append(HEADERS)
    else:
        sheet = workbook[SHEET_NAME]
        if sheet.tables:
            raise ValueError("The New Inquiries worksheet already contains a differently named table.")
    return sheet, None, 1, 1, sheet.max_row


def add_rows(workbook, rows):
    sheet, table, left, top, bottom = get_table_area(workbook)
    if tuple(sheet.cell(top, col).value for col in range(left, left + 3)) != HEADERS:
        raise ValueError("The existing inquiries headers do not match the expected columns.")
    existing = {smtp(sheet.cell(row, left + 1).value).casefold() for row in range(top + 1, bottom + 1)}
    added = 0
    for name, address, received in rows:
        key = address.casefold()
        if key in existing:
            continue
        row = bottom + added + 1
        if any(sheet.cell(row, col).value is not None for col in range(left, left + 3)):
            raise ValueError("Existing worksheet data occupies the space below the inquiries table.")
        for col, value in enumerate((name, address), left):
            cell = sheet.cell(row, col, value)
            cell.data_type = "s"
        sheet.cell(row, left + 2, received.date()).number_format = "yyyy-mm-dd"
        existing.add(key)
        added += 1

    ref = f"{get_column_letter(left)}{top}:{get_column_letter(left + 2)}{bottom + added}"
    table_created = table is None
    if table_created:
        table = Table(displayName=TABLE_NAME, ref=ref)
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        sheet.add_table(table)
    else:
        table.ref = ref
        if table.autoFilter is not None:
            table.autoFilter.ref = ref
    return added, table_created


def update_workbook(path, rows):
    mutex = win32event.CreateMutex(None, False, f"NewInquiries-{uuid5(NAMESPACE_URL, str(path).casefold())}")
    wait = win32event.WaitForSingleObject(mutex, 0)
    if wait not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
        raise RuntimeError("Another run is already updating the workbook.")
    try:
        exists = path.exists()
        workbook = load_workbook(path) if exists else Workbook()
        if not exists:
            workbook.active.title = SHEET_NAME
            workbook.active.append(HEADERS)
        added, table_created = add_rows(workbook, rows)
        if added or table_created or not exists:
            with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as file:
                temp_path = Path(file.name)
            try:
                workbook.save(temp_path)
                os.replace(temp_path, path)
            finally:
                temp_path.unlink(missing_ok=True)
        return added
    finally:
        win32event.ReleaseMutex(mutex)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "recruitment_folder",
        nargs="?",
        type=Path,
        default=RECRUITMENT_FOLDER,
        help="Override the lab recruitment folder outside Git.",
    )
    args = parser.parse_args()
    try:
        folder = args.recruitment_folder.resolve()
        project = Path(__file__).resolve().parents[1]
        path = (folder / "New_Inquiries.xlsx").resolve()
        if path.is_relative_to(project) or any((parent / ".git").exists() for parent in path.parents):
            raise ValueError("The workbook must be saved outside Git.")
        if not folder.is_dir() or path.parent != folder:
            raise ValueError("Specify the existing lab recruitment folder.")

        session, inbox, store = open_mailbox()
        rows = verified_inquiries(session, inbox, store)
        added = update_workbook(path, rows)
        print(f"Verified senders already in the workbook: {len(rows) - added}")
        print(f"Rows added: {added}")
    except (RuntimeError, OSError, ValueError, com_error) as exc:
        parser.exit(1, f"Export failed: {exc}\n")


if __name__ == "__main__":
    main()
