"""The automation, run every INBOX_AUTO_TICK by the musicdatabase-inbox systemd
user timer (installed with Settings -> Server -> "Setup this PC for database
sharing"). Each run does only what Settings -> "Automation"'s intervals make
due (utils/common/automation_settings.py), in this order:
0. new requests fetched from the rented server, when switched on in Settings
   -> Server -> "Leina server" (utils/database/leina_server.py; off by default);
   then the owner's answers sent from MDB Portable (agent_cli/phone_review.py;
   nothing until that app has asked for the requests once), and those that came
   meanwhile, with the list it shows, once more at the end of the run;
1. the automatic pass over new requests (utils/database/inbox_auto.py), by
   the built-in rules turned on there and the owner's own ("My rules") -
   which may also add a song Leina Radio asked for;
2. Manage database -> "Run all"'s steps turned on in Settings -> "Automation"
   -> "Steps", nobody asked (run_unattended_steps()) - each list takes what
   its rule allows, the rest waits for the owner: the clean-ups, which need
   no internet, only when the databases or the settings changed since their
   last run; the lookups (spell check, albums, incomplete albums, years,
   genres, lyrics, languages) on their own interval, only while MusicBrainz answers;
3. the copy for Leina Radio, when a database changed;
4. the public database on GitHub (public_database.publish_if_due()).
What 1 and 2 changed is shown at the app's next start (Inbox/auto_report.json),
and each run with its changes is kept for MDB Portable in
Inbox/automation_log.db (utils/database/automation_log.py).
Does nothing while the app is open (the app's own "Resolve new requests" runs
the same pass, and it publishes at start when due), while the data drive
isn't mounted, or while music.db waits for a migration the app hasn't
applied. An app starting during a run makes the steps stop after the song
they're on (app_lock.app_waiting()) and the run end without the GitHub
publish; each lookup step stops after Settings -> "Automation"'s minutes
anyway, keeping what it found.
Another writer waiting for the databases (mdcli) gets them between two steps,
the lookups stopping for it the same way; the run goes on afterwards
(app_lock.make_way()).
Output goes to the journal: journalctl --user -u musicdatabase-inbox - or,
with Settings -> "Automation" -> "Show each run in a terminal window" on, a
run with something to do opens a terminal window on the desktop and runs
there (utils/common/automation_window.py; hidden as before without a desktop
session)."""

import contextlib
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config.constants import AUTOMATION_CONFIG_FILE, RUN_ALL_CONFIG_FILE, SANITIZE_CONFIG_FILE
from utils.common import automation_window
from utils.common.automation_settings import due, files_changed, mark_run, visible_terminal
from utils.database.app_lock import app_waiting, busy_reason, make_way, try_exclusive_lock
from utils.database.backup import DB_FILES
from utils.database.inbox_requests import new_request_paths

# A change to any of these can give the clean-ups something new to do
CLEAN_UP_INPUTS = (DB_FILES["music"], DB_FILES["tag"], AUTOMATION_CONFIG_FILE, RUN_ALL_CONFIG_FILE,
                   SANITIZE_CONFIG_FILE)


def _fetch_from_leina_server() -> None:
    """Never stops the run: the rest doesn't depend on that server."""
    from utils.database import leina_server

    if not leina_server.automatic() or not due("leina_server"):
        return

    @contextlib.contextmanager
    def storing():
        lock = try_exclusive_lock()
        if lock is None:
            raise leina_server.StoringPostponed("MusicDatabase was opened, fetching is left for later")
        with lock:
            yield

    probe = try_exclusive_lock()
    if probe is None:
        return
    probe.close()
    mark_run("leina_server")
    try:
        result = leina_server.fetch_requests(storing)
        print(f"Leina server: {leina_server.result_text(result)}")
    except leina_server.LeinaServerError as exc:
        print(f"Leina server: {exc}")
        leina_server.report_long_silence()


def _resolve_requests(log) -> None:
    from utils.database.automation_log import request_entries
    from utils.database.inbox_auto import auto_resolve
    from utils.database.inbox_requests import read_new_requests
    from utils.database.music_db_manager import get_music_session

    from utils.database.database_sessions import close_global_database_sessions

    session = get_music_session()
    try:
        result = auto_resolve(session, read_new_requests())
        log.add(request_entries(session, result.changes))
    finally:
        session.close()
        # Opened by the import when a rule of the owner's added a requested song
        close_global_database_sessions()
    for request in result.rejected:
        print(f"Rejected {request.name}: {request.error}")
    for change in result.changes:
        print(f"Changed: {change['text']}")
    print(f"{len(result.moved)} file(s) done, {len(result.left)} left for review "
          f"({result.to_review} case(s)).")


def _online() -> bool:
    """Whether the lookups can reach the internet: offline, each would end as
    "nothing found" and marked done, or wait in the pending questions (done_checks)."""
    try:
        socket.create_connection(("musicbrainz.org", 443), timeout=10).close()
        return True
    except OSError:
        return False


def _run_steps(clean_ups: bool, lookups: bool, log, lock) -> bool:
    """False when the databases were handed to another writer and not given
    back: nothing may be written to them in this run any more."""
    import menu.main_menu  # noqa: F401 - before the menu package below (circular import)
    from menu.main_menu.enter_database.manage_database import (CLEAN_UP_STEPS, LOOKUP_STEPS, DatabasesGivenAway,
                                                               run_unattended_steps)
    from musicdatabase_core.file_tools import now_iso
    from utils.database.automation_log import step_entries
    from utils.database.database_sessions import close_global_database_sessions, open_and_set_global_database_sessions
    from utils.database.inbox_requests import InboxFileError, add_auto_report

    open_and_set_global_database_sessions()
    ours = True
    try:
        taken = run_unattended_steps({*(CLEAN_UP_STEPS if clean_ups else ()), *(LOOKUP_STEPS if lookups else ())},
                                     make_way=lambda: make_way(lock))
    except DatabasesGivenAway as given:
        taken, ours = given.taken, False
    finally:
        close_global_database_sessions(commit=ours)  # all saved already when handed over
    at = now_iso()
    log.add(step_entries(taken, at))
    for step, item in taken:
        print(f"Changed: {step}: {item}")
    print(f"Run all steps: {len(taken)} change(s) by the rules.")
    try:
        add_auto_report([{"at": at, "kind": "clean_up", "text": f"{step}: {item}"} for step, item in taken])
    except InboxFileError as exc:  # the changes are saved already; only the report is missing
        print(exc)
    return ours


def main() -> int:
    if automation_window.in_window():
        automation_window.mark_started()
        try:
            return _main()
        finally:
            automation_window.linger()
    return _main()


def _main() -> int:
    from agent_cli import phone_review

    _fetch_from_leina_server()
    phone_review.process(prepare=False)
    try:
        return _automation()
    finally:
        phone_review.process()


def _automation() -> int:
    from agent_cli.phone_review import automation_running
    from utils.database.public_database import publish_due

    requests = due("requests") and bool(new_request_paths())
    clean_ups = due("clean_ups") and files_changed("clean_ups", CLEAN_UP_INPUTS)
    lookups = due("lookups")
    github = publish_due()
    if not (requests or clean_ups or lookups or github):
        return 0
    if visible_terminal() and not automation_window.in_window():
        lock = try_exclusive_lock()
        if lock is None:
            print(f"Skipped: {busy_reason()} - the automation runs again at its next tick.")
            return 0
        lock.close()  # the window's run takes it
        if automation_window.run_in_window(os.path.abspath(__file__)):
            return 0
    lock = try_exclusive_lock()
    if lock is None:
        print(f"Skipped: {busy_reason()} - the automation runs again at its next tick.")
        return 0
    try:
        from utils.database.automation_log import logged_run
        from utils.database.migrations import has_pending_migrations
        # lyrics.db: the pass takes Leina Radio's lyrics timing into it
        waiting = [name for name in ("music", "lyrics") if has_pending_migrations(name)]
        if waiting:
            print(f"{' and '.join(f'{name}.db' for name in waiting)} wait(s) for a migration - "
                  f"start MusicDatabase once first; skipped.")
            return 0
        databases = {path: path.stat().st_mtime_ns if path.exists() else None for path in DB_FILES.values()}
        # MDB Portable's timeline (utils/database/automation_log.py)
        with automation_running(), logged_run() as log:
            if requests:
                mark_run("requests")
                log.part("requests")
                _resolve_requests(log)
            if lookups:
                mark_run("lookups")
                if not _online():
                    print("MusicBrainz doesn't answer - the lookups wait for the next interval.")
                    lookups = False
            if clean_ups or lookups:
                for part, runs in (("clean_ups", clean_ups), ("lookups", lookups)):
                    if runs:
                        log.part(part)
                ours = _run_steps(clean_ups, lookups, log, lock)
                if lookups:
                    # Counted from their end: a run of them outlasts its interval, so the
                    # next one followed at once and the databases were never free (2027-01-01)
                    mark_run("lookups")
                if not ours:
                    print("The databases are another program's now - the rest waits for the next run.")
                    return 0
            if clean_ups:
                mark_run("clean_ups", files=CLEAN_UP_INPUTS)
            # The phones should see the changes without waiting a day
            if any((path.stat().st_mtime_ns if path.exists() else None) != stamp for path, stamp in databases.items()):
                from utils.database.sharing import share_databases_quietly
                log.part("copy")
                share_databases_quietly()
            # The app publishes at its start when it's due: it doesn't wait for an upload
            if github and not app_waiting():
                from utils.database.public_database import publish_if_due
                log.part("github")
                published = publish_if_due()
                if published is not None:
                    print(f"Public database on GitHub: {published.status}: {published.message}")
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
