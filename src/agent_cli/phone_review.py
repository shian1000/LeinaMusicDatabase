"""Leina Radio's requests answered in MDB Portable: the worker behind the
sharing server's /review/requests (musicdatabase_core/request_review.py has
the list, the queue and the states). Run by auto_resolve_requests.py - every
INBOX_AUTO_TICK, and at once by the musicdatabase-inbox.path unit when an
answer comes: the answers before its own pass, so its rules don't get to a
case first, and what came meanwhile and the list after it.

Answers go through request_review.apply_answers(), as `mdcli requests answer`
applies them; the list is `requests list`'s. Both take the exclusive lock
themselves, so process() is called without holding it. While the app is open
or another program writes, the answers simply wait.

An answer that may ask the import something, or brings answers to such
questions, is applied alone: its questions are its own, and what it was told
reaches no other case. The rest goes in one batch."""

import fcntl
import unicodedata
from contextlib import contextmanager

from musicdatabase_core import request_review as queue
from utils.common.debug import flog
from utils.database import app_lock
from utils.database import inbox_requests as ir

# Outcomes of apply_answers() (its results' "status") that saved something
SAVED = ("done", "added", "settled", "rejected", "fetched")
# Nothing wrong with the answer: it is tried again at the next run
TRY_AGAIN = ("locked", "migration_pending", "no_inbox")
# These import songs or fetch an album, which can ask
_ASKING_OPTIONS = ("add", "add_full_album", "correct", "fetch")
QUESTION_FIELDS = ("prompt", "kind", "question", "about", "options", "menu_default")


def _store() -> queue.Store | None:
    """None without an inbox, or while no phone has ever asked for the list."""
    if not ir.inbox_available():
        return None
    store = queue.Store(ir.INBOX_DIR)
    return store if store.exists() else None


def review_files() -> list:
    """What the list depends on: the request files and the answers saved."""
    paths = [*ir.review_request_paths(), *ir.new_request_paths(), ir.INBOX_DIR / ir.DECISIONS_FILE]
    return [[p.name, p.stat().st_size, p.stat().st_mtime_ns] for p in paths if p.exists()]


@contextmanager
def _only_worker(store):
    """False when another worker runs (a run by hand beside the timer's)."""
    with open(f"{store.path}.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _blocked_by() -> str | None:
    """Who keeps the databases, None when they are free."""
    return {app_lock.APP: "app", app_lock.WRITER: "other"}.get(app_lock.lock_holder())


def _alone(answer: dict) -> bool:
    return bool(answer["followups"]) or answer["option"] in _ASKING_OPTIONS or answer["option"].startswith("add_as:")


def _same_case(a: str, b: str) -> bool:
    return unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)


def _outcome(answer: dict, applied: dict, alone: bool) -> tuple[dict, str, dict]:
    """The answer's new state from what apply_answers() returned."""
    row = next((r for r in applied["results"] if _same_case(r["case_id"], answer["case_id"])), None)
    if row is None:
        return answer, queue.GONE, {}
    if row["status"] in SAVED:
        return answer, queue.DONE, {"result": row}
    questions = [{key: asked.get(key) for key in QUESTION_FIELDS} for asked in applied["followups"]
                 if str(asked.get("source", "")).startswith("default")
                 and (alone or _same_case(asked.get("case_id") or "", answer["case_id"]))]
    if row["status"] != "error" and questions:
        return answer, queue.QUESTION, {"result": row, "questions": questions}
    return answer, queue.ERROR, {"result": row, "error": row.get("error") or row.get("why") or row["status"],
                                 "code": row.get("code") or row["status"]}


def _apply(store, answers: list[dict]) -> bool:
    """Applies the answers still waiting in one go. False = the databases
    were taken meanwhile, all of them wait again."""
    from agent_cli import request_review
    from agent_cli.context import CliError

    taken = store.take([a["answer_id"] for a in answers])
    if not taken:
        return True
    data = {"answers": [{**a["params"], "case_id": a["case_id"], "option": a["option"]} for a in taken],
            "followups": [f for a in taken for f in a["followups"]]}
    try:
        # The albums and years come with the automation's lookups
        applied = request_review.apply_answers(data, fill_missing=False)
    except CliError as exc:
        if exc.code in TRY_AGAIN:
            store.put_back(taken)
            return False
        store.finish([(a, queue.ERROR, {"error": str(exc), "code": exc.code}) for a in taken])
        return True
    except Exception as exc:
        flog(f"Answers from the phone: applying {len(taken)} failed: {exc!r}")
        if len(taken) > 1:  # one of them; those already saved end as "gone"
            store.put_back(taken)
            return all([_apply(store, [a]) for a in taken])
        store.finish([(taken[0], queue.ERROR, {"error": f"{type(exc).__name__}: {exc}", "code": "failed"})])
        return True
    outcomes = [_outcome(a, applied, len(taken) == 1) for a in taken]
    store.finish(outcomes)
    for answer, state, _ in outcomes:
        print(f"From the phone: {answer['title']}: {answer['option']} - {state}")
    if any(state == queue.ERROR for _, state, _ in outcomes):
        store.ask_refresh(wake=False)  # what the case offers may have changed
    return True


def _prepare(store) -> bool:
    """False = the databases are taken; any other failure waits for the next run."""
    from agent_cli import request_review
    from agent_cli.context import CliError

    try:
        listed = request_review.list_cases()
    except CliError as exc:
        if exc.code in TRY_AGAIN:
            return False
        flog(f"The phone's list of requests: {exc}")
        return True
    except Exception as exc:
        flog(f"The phone's list of requests couldn't be prepared: {exc!r}")
        return True
    store.save_list(listed["cases"], listed["new_files_not_checked"], review_files())
    print(f"The phone's list of requests: {len(listed['cases'])} case(s).")
    return True


def _share() -> None:
    """Leina Radio's copy, with what the answers changed."""
    from utils.database.sharing import share_databases_quietly
    lock = app_lock.try_exclusive_lock()
    if lock is not None:
        with lock:
            share_databases_quietly()


def process(prepare: bool = True) -> None:
    """Applies what waits, then (`prepare`) makes the list when it no longer fits.
    Never stops the automation: a failure is reported and left for the next run."""
    try:
        store = _store()
        if store is None:
            return
        with _only_worker(store) as mine:
            if mine:
                store.recover()
                _process(store, prepare)
    except Exception as exc:
        flog(f"Requests answered on the phone: {exc!r}")
        print(f"Requests answered on the phone: {exc}")


def _process(store, prepare: bool) -> None:
    state, applied = (queue.IDLE, None), False
    try:
        while True:
            waiting = store.waiting()
            wanted = prepare and store.list_wanted(review_files())
            if not waiting and not wanted:
                break
            blocked = _blocked_by()
            if blocked or app_lock.app_waiting():
                state = (queue.BLOCKED, blocked or "app")
                break
            if waiting:
                store.set_worker(queue.SAVING)
                together = [a for a in waiting if not _alone(a)]
                fitted = not store.list_wanted(review_files())
                if not _apply(store, together or waiting[:1]):
                    state = (queue.BLOCKED, _blocked_by() or "other")
                    break
                applied = True
                if fitted:
                    store.set_files(review_files())
            else:
                store.set_worker(queue.PREPARING)
                prepare = False  # once a run, also when it failed
                if not _prepare(store):
                    state = (queue.BLOCKED, _blocked_by() or "other")
                    break
        if applied:
            _share()
    finally:
        store.set_worker(*state)


def _say_automation(state: str) -> None:
    """Tells the phone the automation holds the databases, or no longer does."""
    try:
        store = _store()
        if store is not None:
            store.set_worker(state, "automation" if state == queue.BLOCKED else None)
    except Exception as exc:
        flog(f"Requests answered on the phone: {exc!r}")


def _last_wanted() -> int | None:
    """When the phone last wanted something: an answer applied, a list made."""
    try:
        return (ir.INBOX_DIR / queue.WAKE_FILE).stat().st_mtime_ns if ir.inbox_available() else None
    except OSError:
        return None


@contextmanager
def automation_running():
    """Around the automation's own pass, which holds the databases: after many
    new songs it goes on for half an hour, one run after another, so it stops
    after the song it's on when the phone sends an answer or asks for the list
    (the next run goes on). Only for what came since it started: something the
    worker can't do mustn't stop every run."""
    from utils.ui import prompts

    at_start = _last_wanted()
    _say_automation(queue.BLOCKED)

    def phone_waits() -> bool:
        if _last_wanted() == at_start:
            return False
        _say_automation(queue.BLOCKED)  # the phone's first request made the file meanwhile
        return True

    try:
        with prompts.stopping_for(phone_waits):
            yield
    finally:
        _say_automation(queue.IDLE)
