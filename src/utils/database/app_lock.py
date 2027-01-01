"""
Keeps the automatic inbox pass (auto_resolve_requests.py) and the app apart:
both write music.db, and an open app holds ORM objects that a background
write would make stale (a live edit has been clobbered by an out-of-band
write before - AGENTS.md, Database safety).

An flock on <database_dir>/.musicdatabase.lock: every running app holds it
shared (two apps open at once is fine), the pass needs it exclusive and
skips its run when it can't have it. An app started during a run waits for
the run to end - and says so: while it waits it holds a second flock, on
<database_dir>/.musicdatabase.waiting, which the pass checks between songs
(app_waiting()) to save what it has and stop. A flock, not a flag file, so
an app that is killed while waiting leaves nothing behind.

Another writer (mdcli) waits the same way, on .musicdatabase.writer
(wait_for_exclusive_lock()). The pass's lookups stop for it after the song
they're on, keeping what they found, and the pass hands it the databases and
goes on with its next step afterwards (make_way()): a pass of lookups takes
half an hour, and mdcli's changes waited for all of it (2027-01-01). The lock is
given away only there, between two steps with everything saved - not during
each lookup, whose late answer could overwrite what the other writer saved.
"""

import fcntl
import time
from pathlib import Path

from config.constants import LOCK_POLL_SECONDS, MAKE_WAY_MAX_SECONDS, MAKE_WAY_QUIET_SECONDS
from settings import Settings

LOCK_FILE = Path(str(Settings.database_dir)) / ".musicdatabase.lock"
WAITING_FILE = LOCK_FILE.with_name(".musicdatabase.waiting")
WRITER_FILE = LOCK_FILE.with_name(".musicdatabase.writer")

_held = []  # keeps the app's lock open for the life of the process


def _open(path: Path = None):
    path = path or LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "a")


def hold_app_lock(on_wait=None) -> None:
    """For main.py: hold the shared lock until the process ends.
    `on_wait()` is called once if an automatic pass is running."""
    handle = _open()
    try:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        if on_wait:
            on_wait()
        waiting = _open(WAITING_FILE)
        try:
            fcntl.flock(waiting, fcntl.LOCK_SH)  # the pass sees it and stops
            fcntl.flock(handle, fcntl.LOCK_SH)
        finally:
            waiting.close()
    _held.append(handle)


def app_waiting() -> bool:
    """For the automatic pass: whether an app is waiting for it to end."""
    return _someone_holds(WAITING_FILE)


def writer_waiting() -> bool:
    """For the automatic pass: whether another writer waits for the databases."""
    return _someone_holds(WRITER_FILE)


def _someone_holds(path: Path) -> bool:
    handle = _open(path)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        handle.close()
    return False


def try_exclusive_lock():
    """For the automatic pass: the locked file (close it to release), or
    None while an app is open or another writer has it (lock_holder())."""
    handle = _open()
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def wait_for_exclusive_lock(seconds: float, on_wait=None):
    """try_exclusive_lock(), waiting up to `seconds` while another writer has
    it and asking the automatic pass to make way (writer_waiting()); None
    when that didn't do, or at once while an app is open - that can take all
    day. `on_wait()` is called once if it has to wait."""
    lock = try_exclusive_lock()
    if lock is not None or seconds <= 0 or _app_open():
        return lock
    if on_wait:
        on_wait()
    until = time.monotonic() + seconds
    waiting = _open(WRITER_FILE)
    try:
        fcntl.flock(waiting, fcntl.LOCK_SH)
        while lock is None and time.monotonic() < until and not _app_open():
            time.sleep(LOCK_POLL_SECONDS)
            lock = try_exclusive_lock()
    finally:
        waiting.close()
    return lock


def make_way(handle) -> bool:
    """For the automatic pass, with everything saved: hand the databases to
    the writers waiting for them and take `handle`'s lock back once none has
    wanted them for MAKE_WAY_QUIET_SECONDS (commands often come in a row).
    False when they weren't given back in MAKE_WAY_MAX_SECONDS or an app
    opened: the lock is gone and the pass must end, writing nothing more."""
    fcntl.flock(handle, fcntl.LOCK_UN)
    until = time.monotonic() + MAKE_WAY_MAX_SECONDS
    quiet_since = None
    while time.monotonic() < until:
        time.sleep(LOCK_POLL_SECONDS)
        if app_waiting() or _app_open():
            return False
        if lock_holder() == WRITER or writer_waiting():
            quiet_since = None
            continue
        quiet_since = quiet_since or time.monotonic()
        if time.monotonic() - quiet_since < MAKE_WAY_QUIET_SECONDS:
            continue
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            quiet_since = None
    return False


APP, WRITER = "app", "writer"


def lock_holder() -> str | None:
    """Who keeps try_exclusive_lock() from having the lock: APP (a running app
    holds it shared), WRITER (the automatic pass, mdcli or a script holds it
    exclusive), None when nobody does - so a refusal can say which, rather
    than "MusicDatabase is open" while only the timer runs."""
    handle = _open()
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return None
        except BlockingIOError:
            pass
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return APP
        except BlockingIOError:
            return WRITER
    finally:
        handle.close()


def _app_open() -> bool:
    """lock_holder() == APP, looked at three times: another process taking the
    lock for a moment to look at it can read as an app once."""
    for attempt in range(3):
        if attempt:
            time.sleep(0.01)
        if lock_holder() != APP:
            return False
    return True


def busy_reason() -> str:
    """Why try_exclusive_lock() was refused, for the user."""
    if lock_holder() == WRITER:
        return "the automation, mdcli or a script is writing the databases right now"
    return "MusicDatabase is open"
