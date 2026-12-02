"""Guided desktop workflow for Hair Project recruitment."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText


PROJECT = Path(__file__).resolve().parent
HELPER = PROJECT / "recruiment_scripts" / "review_recruitment_messages.py"
RESULT_PREFIX = "RECRUITMENT_RESULT "
STEPS = (
    ("scan", "Check the recruitment inbox"),
    ("prepare-first", "Prepare first replies in Outlook"),
    ("consent", "Check consent replies"),
    ("prepare-q1", "Add eligible participants and prepare questionnaire 1"),
    ("check-q1", "Check questionnaire 1 completion"),
    ("review-q2", "Prepare questionnaire 2"),
)
REVIEWS = {
    "prepare-first": "review-first",
    "prepare-q1": "review-q1",
    "review-q2": "review-q2",
}


def python_command():
    prefix = Path(sys.prefix)
    if prefix.name.casefold() == "hair_database":
        python = prefix / "python.exe" if sys.platform == "win32" else Path(sys.executable)
        return [str(python)]
    roots = [Path.home(), Path(os.environ.get("ProgramData", r"C:\ProgramData"))]
    candidates = [os.environ.get("CONDA_EXE"), shutil.which("conda.exe")]
    candidates.extend(
        root / distribution / "Scripts" / "conda.exe"
        for root in roots for distribution in ("miniconda3", "anaconda3", "miniforge3")
    )
    conda = next((str(path) for path in candidates if path and Path(path).is_file()), None)
    if conda is None:
        raise RuntimeError("Conda was not found. Activate hair_database in an Anaconda Prompt and reopen this window there.")
    return [conda, "run", "--no-capture-output", "-n", "hair_database", "python"]


def run_action(action, payload):
    if not HELPER.is_file():
        raise FileNotFoundError("Copy the recruiment_scripts folder from the ZIP into the same project folder as this window.")
    result = subprocess.run(
        [*python_command(), str(HELPER), action],
        input=json.dumps(payload),
        cwd=PROJECT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    data = None
    result_found = False
    log = []
    for line in result.stdout.splitlines():
        if line.startswith(RESULT_PREFIX):
            data = json.loads(line[len(RESULT_PREFIX):])
            result_found = True
        else:
            log.append(line)
    return result.returncode == 0 and result_found, "\n".join(log), data


def replace_text(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("end", text)
    widget.configure(state="disabled")


class RecruitmentWindow:
    def __init__(self, root):
        self.root = root
        self.step = 0
        self.automatic = False
        self.send_automatically = False
        self.auto_send = tk.BooleanVar(value=False)
        self.review = None
        self.messages = {}
        self.busy = False
        self.results = Queue()

        root.title("Hair Project Recruitment")
        root.minsize(740, 520)
        frame = ttk.Frame(root, padding=15)
        frame.pack(fill="both", expand=True)
        self.heading = ttk.Label(frame, font=("Segoe UI", 13, "bold"))
        self.heading.pack(anchor="w")
        self.status = ttk.Label(frame, text="Choose how you want to run the workflow.")
        self.status.pack(anchor="w", pady=(4, 10))

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(0, 8))
        self.next_button = ttk.Button(controls, command=self.next_step)
        self.next_button.pack(side="left")
        self.auto_button = ttk.Button(controls, text="Run all checks", command=self.start_auto)
        self.auto_button.pack(side="left", padx=8)
        self.auto_option = ttk.Checkbutton(
            controls, text="Send questionnaires automatically in Run all", variable=self.auto_send
        )
        self.auto_option.pack(side="left")

        self.tabs = ttk.Notebook(frame)
        self.tabs.pack(fill="both", expand=True)
        review_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(review_tab, text="Messages")
        activity_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(activity_tab, text="Activity")
        self.activity = ScrolledText(activity_tab, wrap="word", state="disabled")
        self.activity.pack(fill="both", expand=True)

        self.inbox_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.inbox_tab, text="Inbox")
        self.inbox_listing = ttk.Treeview(self.inbox_tab, columns=("sender", "subject", "sent_at"), show="headings")
        self.inbox_listing.heading("sender", text="Sender email")
        self.inbox_listing.heading("subject", text="Subject")
        self.inbox_listing.heading("sent_at", text="Sent at")
        self.inbox_listing.column("sender", width=230)
        self.inbox_listing.column("subject", width=315)
        self.inbox_listing.column("sent_at", width=140, stretch=False)
        self.inbox_listing.pack(side="left", fill="both", expand=True)
        inbox_scrollbar = ttk.Scrollbar(self.inbox_tab, orient="vertical", command=self.inbox_listing.yview)
        inbox_scrollbar.pack(side="right", fill="y")
        self.inbox_listing.configure(yscrollcommand=inbox_scrollbar.set)

        self.instructions = ttk.Label(review_tab, wraplength=680)
        self.instructions.pack(anchor="w", pady=(0, 5))
        message_list = ttk.Frame(review_tab)
        message_list.pack(fill="x")
        self.listing = ttk.Treeview(message_list, columns=("recipient", "subject"), show="headings", height=5)
        self.listing.heading("recipient", text="To")
        self.listing.heading("subject", text="Subject")
        self.listing.column("recipient", width=230)
        self.listing.column("subject", width=400)
        self.listing.pack(side="left", fill="x", expand=True)
        scrollbar = ttk.Scrollbar(message_list, orient="vertical", command=self.listing.yview)
        scrollbar.pack(side="right", fill="y")
        self.listing.configure(yscrollcommand=scrollbar.set)
        self.listing.bind("<<TreeviewSelect>>", self.preview)
        self.body = ScrolledText(review_tab, wrap="word", state="disabled", height=10)
        self.body.pack(fill="both", expand=True, pady=8)

        self.review_controls = ttk.Frame(review_tab)
        self.review_controls.pack(fill="x")
        self.open_button = ttk.Button(self.review_controls, text="Open in Outlook", command=self.open_draft)
        self.remove_button = ttk.Button(self.review_controls, text="Remove selected", command=self.remove_drafts)
        self.send_button = ttk.Button(self.review_controls, text="Send selected", command=self.send_selected)
        self.send_all_button = ttk.Button(self.review_controls, text="Send all shown", command=self.send_all)
        self.refresh_button = ttk.Button(self.review_controls, text="Refresh list", command=self.refresh_review)
        self.continue_button = ttk.Button(self.review_controls, text="Continue", command=self.leave_review)
        self.tabs.select(1)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.update_controls()

    def update_controls(self):
        done = self.step == len(STEPS)
        if done:
            self.heading.configure(text="Recruitment run complete")
        else:
            self.heading.configure(text=f"Step {self.step + 1} of {len(STEPS)} · {STEPS[self.step][1]}")
        can_step = not self.busy and not self.review
        self.next_button.configure(
            text="Start another run" if done else "Run next step", state="normal" if can_step else "disabled"
        )
        self.auto_button.configure(state="normal" if can_step and not done else "disabled")
        self.auto_option.configure(state="normal" if can_step and not done else "disabled")

        selected = self.listing.selection()
        for button in (self.open_button, self.remove_button, self.send_button, self.send_all_button,
                       self.refresh_button, self.continue_button):
            button.pack_forget()
        if not self.review:
            return
        if self.review == "review-first":
            self.open_button.pack(side="left")
            self.open_button.configure(state="normal" if len(selected) == 1 and not self.busy else "disabled")
            self.remove_button.pack(side="left", padx=(6, 0))
            self.remove_button.configure(state="normal" if selected and not self.busy else "disabled")
        else:
            self.send_button.pack(side="left")
            self.send_all_button.pack(side="left", padx=6)
            self.send_button.configure(state="normal" if selected and not self.busy else "disabled")
            self.send_all_button.configure(state="normal" if self.messages and not self.busy else "disabled")
        self.refresh_button.pack(side="left", padx=6)
        self.continue_button.pack(side="right")
        self.refresh_button.configure(state="disabled" if self.busy else "normal")
        self.continue_button.configure(state="disabled" if self.busy else "normal")

    def next_step(self):
        if self.step == len(STEPS):
            self.step = 0
            self.status.configure(text="Ready for another run.")
            replace_text(self.activity, "")
            self.update_controls()
            return
        self.automatic = False
        self.send_automatically = False
        self.run_step()

    def start_auto(self):
        send = self.auto_send.get()
        if send and not messagebox.askyesno(
            "Automatic questionnaire emails",
            "Send questionnaire 1 and 2 emails automatically in this run? "
            "First replies still need your review in Outlook. "
            "The consent check reads completed PDF fields. Review any separate eligibility answers yourself.",
            parent=self.root,
        ):
            return
        self.automatic = True
        self.send_automatically = send
        self.run_step()

    def run_step(self):
        action, label = STEPS[self.step]
        self.tabs.select(1)
        self.start_action(action, self.step_done, label)

    def step_done(self, messages):
        action = STEPS[self.step][0]
        if action == "scan":
            self.inbox_listing.delete(*self.inbox_listing.get_children())
            for row in messages or ():
                self.inbox_listing.insert("", "end", values=row)
            if not self.automatic:
                self.tabs.select(self.inbox_tab)
        elif messages:
            self.review = REVIEWS[action]
            self.show_review(messages)
            if self.automatic and self.send_automatically and self.review != "review-first":
                self.submit(self.messages.values())
            return
        self.advance()

    def advance(self):
        self.step += 1
        self.update_controls()
        if self.step == len(STEPS):
            self.status.configure(text="Finished. See Activity for the run results.")
        elif self.automatic:
            self.run_step()
        else:
            self.status.configure(text="Step complete. Click Run next step when ready.")

    def show_review(self, messages):
        self.messages = {message["id"]: message for message in messages}
        self.listing.delete(*self.listing.get_children())
        for key, message in self.messages.items():
            self.listing.insert("", "end", iid=key, values=(message["recipient"], message["subject"]))
        replace_text(self.body, "")
        is_first = self.review == "review-first"
        instruction = (
            "Select a draft to preview it. Open it in Outlook to edit and send the reply, then refresh the list."
            if is_first else
            "Select one or more recipients to send their emails, send all shown, or continue and leave these emails pending."
        )
        self.instructions.configure(text=instruction)
        self.status.configure(text=f"{len(messages)} message(s) to review." if messages else "No messages left on this screen.")
        self.tabs.select(0)
        self.update_controls()

    def preview(self, _event=None):
        selections = self.listing.selection()
        message = self.messages.get(selections[0]) if selections else None
        if message:
            text = f"To: {message['recipient']}\nSubject: {message['subject']}\n"
            if message.get("attachments"):
                text += "Attachments: " + ", ".join(message["attachments"]) + "\n"
            replace_text(self.body, text + "\n" + message["body"])
        else:
            replace_text(self.body, "")
        self.update_controls()

    def refresh_review(self):
        self.start_action(self.review, self.show_review, "Refreshing messages")

    def open_draft(self):
        selected = self.listing.selection()
        if len(selected) == 1:
            self.start_action("open-first", self.draft_opened, "Opening Outlook draft", selected[0])

    def draft_opened(self, _result):
        self.status.configure(text="Draft opened. Review it in Outlook, then refresh or continue.")

    def remove_drafts(self):
        selected = self.listing.selection()
        if selected and messagebox.askyesno(
            "Remove selected drafts", f"Move {len(selected)} selected draft(s) to Outlook Deleted Items?",
            parent=self.root,
        ):
            self.start_action("remove-first", self.show_review, "Removing Outlook drafts", selected)

    def send_selected(self):
        self.confirm_send([self.messages[key] for key in self.listing.selection()])

    def send_all(self):
        self.confirm_send(list(self.messages.values()))

    def confirm_send(self, messages):
        if messages and messagebox.askyesno(
            "Send questionnaire emails", f"Send {len(messages)} questionnaire email(s) through Outlook?",
            parent=self.root,
        ):
            self.submit(messages)

    def submit(self, messages):
        approvals = {message["id"]: message["signature"] for message in messages}
        action = self.review.replace("review-", "send-")
        self.start_action(action, self.sent, "Sending approved emails", approvals)

    def sent(self, remaining):
        if self.automatic and self.send_automatically and not remaining:
            self.leave_review()
        else:
            self.show_review(remaining)
            self.status.configure(text=f"Outlook accepted the approved emails. {len(remaining)} pending on this screen.")

    def leave_review(self):
        self.review = None
        self.messages = {}
        self.listing.delete(*self.listing.get_children())
        replace_text(self.body, "")
        self.instructions.configure(text="")
        self.tabs.select(1)
        self.advance()

    def start_action(self, action, on_success, label, payload=None):
        self.busy = True
        self.status.configure(text=label + "…")
        self.update_controls()

        def worker():
            try:
                self.results.put(run_action(action, payload))
            except (OSError, RuntimeError, ValueError) as error:
                self.results.put((False, str(error), None))

        Thread(target=worker, daemon=True).start()
        self.root.after(80, self.read_result, label, on_success)

    def read_result(self, label, on_success):
        try:
            success, log, data = self.results.get_nowait()
        except Empty:
            self.root.after(80, self.read_result, label, on_success)
            return
        self.busy = False
        self.activity.configure(state="normal")
        self.activity.insert("end", label + "\n" + (log + "\n" if log else "") + "\n")
        self.activity.see("end")
        self.activity.configure(state="disabled")
        if success:
            on_success(data)
        else:
            self.automatic = False
            self.send_automatically = False
            self.tabs.select(1)
            self.status.configure(text="Step stopped. See Activity, then retry or refresh messages.")
        self.update_controls()

    def close(self):
        if self.busy:
            self.status.configure(text="Wait for the current action to finish before closing.")
        else:
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    RecruitmentWindow(root)
    root.mainloop()
