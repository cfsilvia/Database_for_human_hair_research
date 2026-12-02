"""Open the Hair Project recruitment test in a small desktop window."""

import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
from threading import Thread
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText


PROJECT = Path(__file__).resolve().parent.parent
LAUNCHER = PROJECT / "run_recruitment_test.sh"


def find_bash():
    """Use Git Bash on Windows, since the workflow needs Windows Outlook."""
    if sys.platform != "win32":
        return shutil.which("bash")

    git = shutil.which("git")
    candidates = [Path(git).parent.parent / "bin" / "bash.exe"] if git else []
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(variable):
            candidates.append(Path(os.environ[variable]) / "Git" / "bin" / "bash.exe")
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Git" / "bin" / "bash.exe")
    return next((str(path) for path in candidates if path.is_file()), None)


def launcher_environment():
    """Allow Git Bash to find Conda when opened from a desktop Python process."""
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    if sys.platform != "win32":
        return environment

    locations = []
    conda_exe = environment.get("CONDA_EXE")
    if conda_exe:
        locations.append(Path(conda_exe))
    prefix = Path(sys.prefix)
    locations.append(prefix / "Scripts" / "conda.exe")
    if prefix.parent.name.casefold() == "envs":
        locations.append(prefix.parent.parent / "Scripts" / "conda.exe")
    for base in (Path.home(), Path(environment.get("ProgramData", r"C:\ProgramData"))):
        for distribution in ("miniconda3", "anaconda3", "miniforge3"):
            locations.append(base / distribution / "Scripts" / "conda.exe")

    conda = next((path for path in locations if path.is_file()), None)
    if conda is not None:
        environment["PATH"] = str(conda.parent) + os.pathsep + environment.get("PATH", "")
    return environment


def run_launcher(events):
    """Send subprocess output and the final exit status to the GUI."""
    exit_code = 1
    try:
        if not LAUNCHER.is_file():
            raise FileNotFoundError(f"The recruitment test launcher was not found at {LAUNCHER}.")
        bash = find_bash()
        if not bash:
            raise FileNotFoundError("Git Bash was not found. Install Git for Windows or add Git to PATH.")

        with subprocess.Popen(
            [bash, f"./{LAUNCHER.name}"],
            cwd=PROJECT,
            env=launcher_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            for line in process.stdout:
                events.put(("output", line))
            exit_code = process.wait()
    except OSError as error:
        events.put(("output", f"{error}\n"))
    finally:
        events.put(("exit", exit_code))


def main():
    root = tk.Tk()
    root.title("Hair Project Recruitment")
    root.minsize(550, 330)

    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Run the recruitment test to prepare at most one Outlook draft.").pack(anchor="w")
    status = tk.StringVar(value="Ready")
    events = Queue()
    running = False

    def start():
        nonlocal running
        running = True
        button.configure(state="disabled")
        status.set("Running…")
        output.configure(state="normal")
        output.delete("1.0", "end")
        output.configure(state="disabled")
        Thread(target=run_launcher, args=(events,), daemon=True).start()
        root.after(75, read_events)

    def read_events():
        nonlocal running
        lines = []
        try:
            while True:
                kind, value = events.get_nowait()
                if kind == "output":
                    lines.append(value)
                else:
                    running = False
                    status.set("Finished. Check Outlook Drafts." if value == 0 else f"Run failed (exit code {value}). See output.")
                    button.configure(state="normal")
        except Empty:
            pass

        if lines:
            output.configure(state="normal")
            output.insert("end", "".join(lines))
            output.see("end")
            output.configure(state="disabled")
        if running:
            root.after(75, read_events)

    def close():
        if running:
            status.set("Wait for the current run to finish before closing.")
        else:
            root.destroy()

    button = ttk.Button(frame, text="Run recruitment test", command=start)
    button.pack(anchor="w", pady=(10, 8))
    ttk.Label(frame, textvariable=status).pack(anchor="w", pady=(0, 8))
    output = ScrolledText(frame, wrap="word", state="disabled", width=85, height=15)
    output.pack(fill="both", expand=True)
    root.protocol("WM_DELETE_WINDOW", close)
    root.mainloop()


if __name__ == "__main__":
    main()
