"""Run one recruitment action for the desktop review window."""

import argparse
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys

from pywintypes import com_error
from win32com.client import Dispatch, DispatchEx

import add_hair_project_participants as participants
from check_first_questionnaire_completion import read_invited_addresses, read_tracker_numbers
from check_hair_project_inbox import REPORT, TRACKER, send_log_path, submitted_addresses
from check_hair_project_inbox import main as scan_inbox
import send_hair_project_questionnaire as questionnaire_one
import send_hair_project_replies as first_reply
import send_second_questionnaire as questionnaire_two


SCRIPT_FOLDER = Path(__file__).resolve().parent
RESULT_PREFIX = "RECRUITMENT_RESULT "
OUTLOOK_DRAFTS = 16

SCRIPTS = {
    "consent": ("check_hair_project_consent.py",),
    "check-q1": ("check_first_questionnaire_completion.py",),
}


def run_script(script, *arguments):
    subprocess.run([sys.executable, str(SCRIPT_FOLDER / script), *arguments], check=True)


def open_outlook():
    outlook = Dispatch("Outlook.Application")
    if outlook.Session.Offline:
        raise RuntimeError("Outlook is offline. Reconnect Outlook and retry this step.")
    return outlook


def first_reply_drafts(session):
    folder = session.GetDefaultFolder(OUTLOOK_DRAFTS)
    return {
        item.EntryID: item for item in folder.Items
        if item.Class == 43 and not item.Sent and first_reply.is_first_reply(item)
    }


def draft_previews():
    return [
        {
            "id": entry,
            "recipient": item.To or "",
            "subject": item.Subject,
            "body": item.Body or "",
            "attachments": [attachment.FileName for attachment in item.Attachments],
        }
        for entry, item in first_reply_drafts(open_outlook().Session).items()
    ]


class EmailText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n• ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "a":
            self.link = dict(attrs).get("href", "")

    def handle_endtag(self, tag):
        if tag == "a" and getattr(self, "link", ""):
            if not self.parts or self.parts[-1].strip() != self.link:
                self.parts.append("\n" + self.link)
            self.link = ""
        elif tag in ("p", "ol", "ul"):
            self.parts.append("\n\n")

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data)


def questionnaire_preview(module, address, values):
    html = module.questionnaire_body(*values, "")
    fingerprint = sha256(json.dumps([address, module.SUBJECT, html], ensure_ascii=False).encode()).hexdigest()
    text = EmailText()
    text.feed(html)
    return {
        "id": address,
        "recipient": address,
        "subject": module.SUBJECT,
        "body": "".join(text.parts).strip(),
        "signature": fingerprint,
    }


def questionnaire_candidates(stage):
    log_path = send_log_path().with_name(f"questionnaire_{stage}_send_log.sqlite3").resolve()
    attempted = questionnaire_two.previous_attempts(log_path)
    if stage == 1:
        names = questionnaire_one.signed_names(REPORT)
        invited = read_invited_addresses(REPORT)
        pending = {address: name for address, name in names.items() if address not in invited | attempted}
        verified = read_tracker_numbers(TRACKER, pending) if pending else {}
        names = {address: name for address, name in pending.items() if address in verified}
        details = questionnaire_one.participant_details(
            TRACKER, names, participants.ID_COLUMN, participants.FIRST_LINK_COLUMN
        ) if names else {}
        return questionnaire_one, questionnaire_one.build_recipients(names, details), log_path

    recipients = questionnaire_two.questionnaire_two_recipients(REPORT, TRACKER)
    return questionnaire_two, {address: data for address, data in recipients.items() if address not in attempted}, log_path


def questionnaire_action(stage, approvals=None):
    module, recipients, log_path = questionnaire_candidates(stage)
    messages = {address: questionnaire_preview(module, address, data)
                for address, data in recipients.items()}
    if approvals is None:
        return list(messages.values())

    if not approvals:
        raise ValueError("Select at least one email to send.")
    if any(address not in messages or messages[address]["signature"] != signature
           for address, signature in approvals.items()):
        raise ValueError("The selected messages changed or were already processed. Refresh the list before sending.")
    selected = {address: recipients[address] for address in approvals}
    try:
        module.send_questionnaires(open_outlook(), selected, "", log_path)
    finally:
        if stage == 1:
            submitted = submitted_addresses(log_path) & selected.keys()
            if submitted:
                record_send_dates(submitted)
    return [message for address, message in messages.items() if address not in selected]


def record_send_dates(addresses):
    excel = DispatchEx("Excel.Application")
    try:
        excel.EnableEvents = False
        participants.update_tracker(excel, {}, True, com_error, date.today(), sent_addresses=addresses)
    except (OSError, RuntimeError, com_error) as error:
        raise RuntimeError(f"Outlook accepted questionnaire 1, but the tracker send dates could not be saved: {error}") from error
    finally:
        try:
            excel.Quit()
        except com_error as error:
            participants.ignore_disconnected(error)


def run_action(action, payload):
    if action == "scan":
        return [(address, subject, f"{sent_at:%Y-%m-%d %H:%M}") for _, address, subject, sent_at, _ in scan_inbox()]
    if action in SCRIPTS:
        run_script(*SCRIPTS[action])
        return None
    if action == "prepare-first":
        open_outlook()
        run_script("send_hair_project_replies.py", "--drafts")
        return draft_previews()
    if action == "review-first":
        return draft_previews()
    if action == "open-first":
        drafts = first_reply_drafts(open_outlook().Session)
        if payload not in drafts:
            raise ValueError("This draft is no longer in Outlook Drafts. Refresh the list.")
        drafts[payload].Display(False)
        return None
    if action == "remove-first":
        if not isinstance(payload, list) or not payload or any(not isinstance(entry, str) for entry in payload):
            raise ValueError("Select at least one draft to remove.")
        drafts = first_reply_drafts(open_outlook().Session)
        if any(entry not in drafts for entry in payload):
            raise ValueError("A selected draft is no longer in Outlook Drafts. Refresh the list.")
        for entry in dict.fromkeys(payload):
            drafts[entry].Delete()
        return draft_previews()
    if action == "prepare-q1":
        run_script("add_hair_project_participants.py", "--write")
        return questionnaire_action(1)

    stage = int(action[-1])
    if action.startswith("send") and not isinstance(payload, dict):
        raise ValueError("Sending requires the selected message approvals.")
    return questionnaire_action(stage, payload if action.startswith("send") else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(
        "scan", *SCRIPTS, "prepare-first", "review-first", "open-first", "remove-first", "prepare-q1",
        "review-q1", "review-q2", "send-q1", "send-q2",
    ))
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Run this workflow on the Windows PC with classic Outlook and desktop Excel.")

    import msvcrt

    try:
        payload = json.load(sys.stdin)
        folder = send_log_path().parent
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "recruitment_workflow.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("A recruitment run is already active. Try again when it finishes.") from error
            result = run_action(args.action, payload)
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=True))
    except (OSError, ValueError, RuntimeError, com_error, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
