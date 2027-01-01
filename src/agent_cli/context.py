"""What every mdcli command shares: its error, the database sessions under
the app's lock, the questions answered without anybody there."""

import builtins
import sys
from contextlib import contextmanager

import questionary

from config.constants import MDCLI_LOCK_WAIT_SECONDS
from utils.common.decision_log import plain
from utils.ui import prompts


class CliError(Exception):
    """A command that can't be done as asked: reported as {"ok": false,
    "error": message, **data}, nothing changed."""

    def __init__(self, message: str, code: str = "error", **data):
        super().__init__(message)
        self.code = code
        self.data = data


@contextmanager
def database(write: bool):
    """The menus' global sessions (open_and_set_global_database_sessions()).
    `write`: holds the automation's exclusive lock for the whole command -
    refused while MusicDatabase is open, or when the automatic pass or another
    writer doesn't make way in MDCLI_LOCK_WAIT_SECONDS - and
    commits what the command left uncommitted; read-only commands roll back.
    Refused while music.db waits for a migration the app hasn't applied."""
    from utils.database.app_lock import busy_reason, wait_for_exclusive_lock
    from utils.database.database_sessions import close_global_database_sessions, open_and_set_global_database_sessions
    from utils.database.migrations import has_pending_migrations

    lock = None
    if write:
        lock = wait_for_exclusive_lock(MDCLI_LOCK_WAIT_SECONDS, lambda: print(
            f"Waiting: {busy_reason()} - asked the automation to make way.", file=sys.stderr))
        if lock is None:
            raise CliError(f"Refused: {busy_reason()} - nothing done.", code="locked")
    try:
        if has_pending_migrations("music"):
            raise CliError("music.db waits for a migration - start MusicDatabase once first; nothing done.",
                           code="migration_pending")
        session, _ = open_and_set_global_database_sessions()
        try:
            yield session
        except BaseException:
            close_global_database_sessions(commit=False)
            raise
        close_global_database_sessions(commit=write)
    finally:
        if lock is not None:
            lock.close()


class _Asked:
    def __init__(self, value):
        self.value = value

    def ask(self, *args, **kwargs):
        return self.value

    unsafe_ask = ask


def _title(choice) -> str:
    if isinstance(choice, str):
        return choice
    return plain(getattr(choice, "title", str(choice)))


def _value(choice):
    if isinstance(choice, str):
        return choice
    value = getattr(choice, "value", None)
    return _title(choice) if value is None else value


@contextmanager
def answered_prompts(script: prompts.Script):
    """questionary and input() called directly, not through prompts (a few
    menus' own pickers): answered from `script` too, else cancelled (None,
    which every caller takes as back / no / skip; input() gets ""), each
    logged like prompts' questions. Nothing ever waits for a keyboard."""
    skip = (__name__, "questionary", "questionary.prompts.common", "prompt_toolkit")

    def given(prompt, question):
        kind = prompts.caller_kind(skip)
        return kind, script.given((kind,), question or "")

    def select(message, choices=None, default=None, **kwargs):
        choices = list(choices or [])
        titles = [_title(c) for c in choices]
        kind, answer = given("select", message)
        position = prompts.pick_choice(answer, titles) if answer is not prompts.NOT_GIVEN else None
        value = _value(choices[position]) if position is not None else None
        script.record("select", kind, message, titles[position] if position is not None else None,
                      "answers" if answer is not prompts.NOT_GIVEN else "default (cancelled)", options=titles,
                      menu_default=_title(default) if default is not None else (titles[0] if titles else None))
        return _Asked(value)

    def checkbox(message, choices=None, **kwargs):
        choices = list(choices or [])
        titles = [_title(c) for c in choices]
        checked = [bool(getattr(c, "checked", False)) for c in choices]
        kind, answer = given("checkbox", message)
        positions = prompts._pick_labels(answer, titles, checked) if answer is not prompts.NOT_GIVEN else None
        script.record("checkbox", kind, message, [titles[i] for i in positions] if positions is not None else None,
                      "answers" if positions is not None else "default (cancelled)", options=titles,
                      menu_default=[t for t, on in zip(titles, checked) if on])
        return _Asked(None if positions is None else [_value(choices[i]) for i in positions])

    def confirm(message, default=True, **kwargs):
        kind, answer = given("confirm", message)
        value = bool(answer) if answer is not prompts.NOT_GIVEN else None
        script.record("confirm", kind, message, value,
                      "answers" if value is not None else "default (cancelled)", menu_default=default)
        return _Asked(value)

    def text(message, default="", **kwargs):
        kind, answer = given("text", message)
        value = str(answer) if answer is not prompts.NOT_GIVEN and answer is not None else None
        script.record("text", kind, message, value,
                      "answers" if value is not None else "default (cancelled)", menu_default=default or None)
        return _Asked(value)

    def typed(message=""):
        kind, answer = given("input", message)
        value = str(answer) if answer is not prompts.NOT_GIVEN and answer is not None else ""
        script.record("input", kind, message, value,
                      "answers" if answer is not prompts.NOT_GIVEN else "default (empty)")
        return value

    replaced = {"select": select, "rawselect": select, "checkbox": checkbox, "confirm": confirm, "text": text,
                "autocomplete": text, "path": text, "password": text}
    saved = {name: getattr(questionary, name) for name in replaced if hasattr(questionary, name)}
    saved_input = builtins.input
    try:
        for name in saved:
            setattr(questionary, name, replaced[name])
        builtins.input = typed
        yield script
    finally:
        for name, function in saved.items():
            setattr(questionary, name, function)
        builtins.input = saved_input


@contextmanager
def nobody_asked(answers=None, menu_defaults=()):
    """prompts.scripted(answers, menu_defaults) with answered_prompts():
    yields the Script, whose `log` is every question reached and what it got."""
    with prompts.scripted(answers, menu_defaults) as script, answered_prompts(script):
        yield script


def followup(script: prompts.Script, case_id: str | None, name: str, question: str, options: list,
             default, params: dict | None = None):
    """A question the menu asks on its way for one case, which mdcli asks
    itself (the credit of a song's old artist, ...): the case's own `name`
    parameter, else the followups section's answer for `name` or the
    question, else `default` - logged with the case."""
    params = params or {}
    if name in params:
        answer, source = params[name], "case"
    else:
        answer = script.given((name,), question)
        source = "answers"
        if answer is prompts.NOT_GIVEN:
            answer, source = default, "default"
    if options and answer not in options:
        raise CliError(f"{name}: {answer!r} isn't one of {', '.join(map(str, options))}", code="bad_answer")
    script.record("followup", name, question, answer, source, case_id=case_id, options=options,
                  menu_default=options[0] if options else None)
    return answer
