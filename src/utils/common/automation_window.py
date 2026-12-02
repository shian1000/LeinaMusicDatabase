"""Settings -> "Automation" -> "Show each run in a terminal window": the
automation timer's run (auto_resolve_requests.py) started again inside a
terminal window on the desktop, so the owner sees what it does. The timer's
own process waits for the window to close. Without a desktop session (no
DISPLAY / WAYLAND_DISPLAY in the systemd user manager's environment - nobody
logged in, a remote start), no terminal program, or a window that never
started the run, the run goes on hidden as before."""

import os
import select
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from config.constants import AUTOMATION_TERMINAL_LINGER_S

# Set in the window's run: the file it creates as it starts, so the timer
# knows the window really ran it
IN_WINDOW_ENV = "MUSICDATABASE_AUTOMATION_WINDOW"
TITLE = "MusicDatabase automation"
# Each terminal with the arguments that make it wait until its window closes, then the command
TERMINALS = (
    ("gnome-terminal", ["--wait", f"--title={TITLE}", "--"]),
    ("konsole", ["--nofork", "-p", f"tabtitle={TITLE}", "-e"]),
    ("xfce4-terminal", ["--disable-server", f"--title={TITLE}", "-x"]),
    ("xterm", ["-T", TITLE, "-e"]),
)


def in_window() -> bool:
    return bool(os.environ.get(IN_WINDOW_ENV))


def terminal_command(command: list[str], environ=None) -> list[str] | None:
    """`command` inside the first terminal program found, None without a desktop session or one."""
    environ = os.environ if environ is None else environ
    if not (environ.get("WAYLAND_DISPLAY") or environ.get("DISPLAY")):
        return None
    for program, arguments in TERMINALS:
        path = shutil.which(program, path=environ.get("PATH"))
        if path:
            return [path, *arguments, *command]
    return None


def run_in_window(script: str) -> bool:
    """Run `script` with this Python in a terminal window and wait for it.
    False when no window ran it (the caller then runs it here)."""
    with tempfile.TemporaryDirectory(prefix="musicdatabase-window-") as folder:
        marker = Path(folder) / "started"
        command = terminal_command([sys.executable, script])
        if command is None:
            return False
        try:
            subprocess.run(command, env={**os.environ, IN_WINDOW_ENV: str(marker)}, check=False)
        except OSError as exc:
            print(f"The terminal window couldn't be opened ({exc}) - running hidden.")
            return False
        if marker.exists():
            return True
        print("The terminal window didn't run the automation - running hidden.")
        return False


def mark_started() -> None:
    """In the window's run: tell the timer's process the window ran it."""
    marker = os.environ.get(IN_WINDOW_ENV)
    if marker:
        try:
            Path(marker).touch()
        except OSError:
            pass


def linger() -> None:
    """In the window's run, at its end: keep the window open a while to read it."""
    print(f"\nDone - this window closes in {AUTOMATION_TERMINAL_LINGER_S} s (Enter closes it now).", flush=True)
    try:
        select.select([sys.stdin], [], [], AUTOMATION_TERMINAL_LINGER_S)
    except (OSError, ValueError):
        pass
