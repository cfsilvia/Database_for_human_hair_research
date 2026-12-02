"""Run the Hair Project recruitment steps in order on the lab's Windows PC."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


SCRIPT_FOLDER = Path(__file__).resolve().parent


def run_steps(options):
    drafts = ["--drafts"]
    if options.draft_limit is not None:
        drafts.extend(("--draft-limit", str(options.draft_limit)))
    questionnaire_mode = ["--send"] if options.send_questionnaires else []
    steps = [
        ("check_hair_project_inbox.py", []),
        ("send_hair_project_replies.py", drafts),
        ("check_hair_project_consent.py", []),
        ("add_hair_project_participants.py", questionnaire_mode),
        ("check_first_questionnaire_completion.py", []),
        ("send_second_questionnaire.py", questionnaire_mode),
    ]
    if options.export_new_inquiries:
        steps.append(("find_new_inquiries.py", []))

    for script, arguments in steps:
        print(f"Running {script}", flush=True)
        result = subprocess.run(
            [sys.executable, str(SCRIPT_FOLDER / script), *arguments],
            cwd=SCRIPT_FOLDER.parent,
        )
        if result.returncode:
            raise SystemExit(
                f"{script} exited with code {result.returncode}. "
                "Later steps were skipped. See the error above before running again."
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft-limit", type=int, help="Maximum new first-reply drafts per run.")
    parser.add_argument(
        "--send-questionnaires", action="store_true",
        help="Add eligible participants and send questionnaires 1 and 2 when due.",
    )
    parser.add_argument(
        "--export-new-inquiries", action="store_true",
        help="Also update the separate New_Inquiries.xlsx export.",
    )
    options = parser.parse_args()
    if options.draft_limit is not None and options.draft_limit < 1:
        parser.error("--draft-limit must be a positive number.")
    if sys.platform != "win32":
        raise SystemExit("Run this workflow on the Windows PC with classic Outlook and desktop Excel.")

    import msvcrt
    from win32com.client import Dispatch

    state_folder = Path(os.environ["LOCALAPPDATA"]) / "HairProject"
    state_folder.mkdir(parents=True, exist_ok=True)
    with (state_folder / "recruitment_workflow.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("Could not acquire the recruitment lock. Check for another running copy.")
        if Dispatch("Outlook.Application").Session.Offline:
            raise SystemExit("Outlook is offline. Reconnect it before running recruitment.")
        run_steps(options)


if __name__ == "__main__":
    main()
