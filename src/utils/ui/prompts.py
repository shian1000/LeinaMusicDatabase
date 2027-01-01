"""Shared prompts. Every yes/no question goes through ask_yes_no(), so a bare
Enter means yes everywhere in the app - not questionary.confirm() directly.
The answers of ask_yes_no() and tick_items() go into the decision log.

unattended(): the automation timer runs the clean-up steps with nobody to ask.
A checkbox list then takes the items it would tick at first when its built-in
`rule` is on in Settings -> "Automation", and any item whose `facts` one of
the owner's own rules for that question (`rule`) holds for; a yes/no question
is answered yes the same two ways, else no; typing and picking ask nothing.
The facts also go into the decision log with the owner's answers.
A step marking proposals as looked at marks only decided() ones; the rest
wait in the owner's pending questions (`later=`, below). A long loop (a lookup song by
song) asks stop_requested() before each item and stops, keeping what it has,
once its time_limit() is up or MusicDatabase is waiting to start.

scripted(answers): unattended(), with answers given ahead (mdcli's answers
file, src/agent_cli/): each question looks for one first - by its kind
(the rule, else "<module>.<function>" asking it) or a piece of its text -
and every question reached is logged with what it got, given or the
unattended default, so the caller sees what it didn't answer."""

import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar

import questionary

from utils.common import decision_log
from utils.common.automation_settings import rule_names_fact, rule_on, user_rule_taking

# The items taken without asking, as (step, text), while unattended(); else None
_unattended = ContextVar("prompts_unattended", default=None)
# time.monotonic() after which an unattended loop stops (time_limit())
_deadline = ContextVar("prompts_deadline", default=None)
_also_waiting: ContextVar = ContextVar("also_waiting", default=None)
_making_way: ContextVar = ContextVar("making_way", default=False)
# The answers given ahead and the log of what was asked, inside scripted()
_script = ContextVar("prompts_script", default=None)

NOT_GIVEN = object()


def caller_kind(skip: tuple = ()) -> str:
    """"<module>.<function>" of the code asking - the first frame outside
    this module and the modules named in `skip`."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__") in (__name__, *skip):
        frame = frame.f_back
    if frame is None:
        return "?"
    return f"{frame.f_globals.get('__name__', '?').rsplit('.', 1)[-1]}.{frame.f_code.co_name}"


class Script:
    """Answers given ahead for a run with nobody to ask (scripted()), and
    the log of every question it reached. `answers`: a list of
    {"kind": ..., "question": ..., "answer": ...} (a question matches when
    its kind - the rule, or "<module>.<function>" - is "kind" and its text
    holds "question", whichever of the two are given; the first match wins),
    or a dict {kind or piece of the question: answer}."""

    def __init__(self, answers=None, menu_defaults=()):
        if isinstance(answers, dict):
            answers = [{"match": key, "answer": value} for key, value in answers.items()]
        self.answers = [a for a in answers or [] if isinstance(a, dict) and "answer" in a]
        self.log = []
        # Rules whose checkbox lists, unanswered, take what the menu ticks
        # at first rather than the unattended default (scripted())
        self.menu_defaults = frozenset(menu_defaults or ())

    def given(self, kinds: tuple, question: str):
        """The answer given for a question of one of `kinds` worded
        `question`, else NOT_GIVEN."""
        text = (question or "").casefold()
        for entry in self.answers:
            if "match" in entry:
                wanted = str(entry["match"])
                if wanted in kinds or (wanted.casefold() in text and wanted):
                    return entry["answer"]
                continue
            kind, piece = entry.get("kind"), entry.get("question")
            if kind is None and piece is None:
                continue
            if (kind is None or kind in kinds) and (piece is None or str(piece).casefold() in text):
                return entry["answer"]
        return NOT_GIVEN

    def record(self, prompt: str, kind: str, question: str, answer, source: str, **extra) -> None:
        self.log.append({"prompt": prompt, "kind": kind, "question": question, **extra,
                         "answer": answer, "source": source})


@contextmanager
def scripted(answers=None, menu_defaults=()):
    """unattended(), each question first looking for an answer in `answers`
    (Script). Yields the Script: its `log` lists every question asked and
    its `taken` what the unattended defaults took. `menu_defaults`: rules
    (tick_items()' `rule=`) whose lists, when no answer is given, take what
    the menu ticks at first - mdcli's `requests answer` stands in for the
    owner at the menu there (the import's "split_artists": "Mezo & Tabb
    feat. Kasia Wilk" stayed one artist, 2026-12-02)."""
    script = Script(answers, menu_defaults)
    token = _script.set(script)
    try:
        with unattended() as taken:
            script.taken = taken
            yield script
    finally:
        _script.reset(token)


def _given(prompt: str, question: str, rule: str | None, about: str | None = None):
    """(Script, kind, answer given or NOT_GIVEN); Script None outside
    scripted(). A followup's "question" piece may also match `about` (what
    the question is about: the entry and the song or artist it names)."""
    script = _script.get()
    if script is None:
        return None, None, NOT_GIVEN
    kind = caller_kind()
    return script, kind, script.given((kind, *([rule] if rule else [])), f"{question}\n{about}" if about else question)


def _pick_labels(answer, labels: list, checked: list) -> list[int] | None:
    """The positions a given checkbox answer picks: "all", "none", "checked"
    (what the list ticks at first), or a list of positions / pieces of the
    labels. None for an answer that can't be read."""
    if answer in ("all", True):
        return list(range(len(labels)))
    if answer in ("none", False, None):
        return []
    if answer in ("checked", "menu"):
        return [i for i, on in enumerate(checked) if on]
    if isinstance(answer, list):
        picked = []
        for wanted in answer:
            for i, label in enumerate(labels):
                if (wanted == i if isinstance(wanted, int) else str(wanted).casefold() in label.casefold()) \
                        and i not in picked:
                    picked.append(i)
        return sorted(picked)
    return None


def pick_choice(answer, titles: list) -> int | None:
    """The position a given select answer picks: a position, or a piece of
    a title (the first title holding it); None for none."""
    if isinstance(answer, bool) or answer is None:
        return None
    if isinstance(answer, int):
        return answer if 0 <= answer < len(titles) else None
    wanted = str(answer).casefold()
    return next((i for i, title in enumerate(titles) if wanted in title.casefold()), None)


@contextmanager
def unattended():
    """Inside, nothing is asked (see the module docstring). Yields the list of
    what checkbox lists took, (step, label text) each, as it fills."""
    taken = []
    token = _unattended.set(taken)
    try:
        yield taken
    finally:
        _unattended.reset(token)


def unattended_now() -> bool:
    return _unattended.get() is not None


def leave_for_later(questions) -> None:
    """done_checks.ask_later() of these Questions (None ones left out)."""
    questions = [q for q in questions or () if q is not None]
    if questions:
        from utils.database.done_checks import ask_later
        ask_later(questions)


@contextmanager
def time_limit(seconds: float):
    """Unattended loops inside stop once `seconds` are up (stop_requested())."""
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def app_is_waiting() -> bool:
    """Unattended: MusicDatabase is starting and waits for the automation, or
    what stopping_for() names does."""
    from utils.database.app_lock import app_waiting
    also = _also_waiting.get()
    return _unattended.get() is not None and (app_waiting() or (also is not None and also()))


@contextmanager
def stopping_for(waiting):
    """Unattended loops inside stop as for the app when `waiting()` is true
    (the automation: an answer sent from MDB Portable)."""
    token = _also_waiting.set(waiting)
    try:
        yield
    finally:
        _also_waiting.reset(token)


@contextmanager
def making_way():
    """Unattended loops inside stop for another writer waiting for the
    databases too (app_lock.writer_waiting()) - only the automation's, which
    hands them over between its steps: mdcli's own run never stops for the
    next mdcli."""
    token = _making_way.set(True)
    try:
        yield
    finally:
        _making_way.reset(token)


def writer_is_waiting() -> bool:
    """Inside making_way(): whether another writer waits for the databases."""
    from utils.database.app_lock import writer_waiting
    return _making_way.get() and writer_waiting()


def stop_requested() -> bool:
    """Whether an unattended loop should stop now, keeping what it has: its
    time_limit() is up, MusicDatabase waits to start, or another writer
    waits for the automation (making_way()). Never with someone there - they
    stop with Ctrl+C."""
    if _unattended.get() is None:
        return False
    deadline = _deadline.get()
    return (deadline is not None and time.monotonic() >= deadline) or app_is_waiting() or writer_is_waiting()


def decided(items: list, picked: list) -> list:
    """The items answered: all of them when someone answered the list, only
    the `picked` ones when nobody did (unattended())."""
    return items if _unattended.get() is None else list(picked)


def _taken_by(rule: str | None, facts: dict | None, built_in: bool, hold: str | None = None) -> str | None:
    """Unattended: what takes an item - "" for the built-in rule `rule`
    (`built_in`: the item is one it takes), the name of the owner's rule
    holding for `facts`, or None. An item whose fact `hold` is true is left to
    the owner, unless a rule of theirs names that fact."""
    if rule is None:
        return None
    held = bool(hold and (facts or {}).get(hold))
    if built_in and not held and rule_on(rule):
        return ""
    by = user_rule_taking(rule, facts) if facts else None
    return None if held and by is not None and not rule_names_fact(rule, by, hold) else by


class Taken(tuple):
    """(step label, text) of what an unattended question took, as listed in
    auto_report.json; for the automation log (utils/database/automation_log.py)
    also the built-in `rule` asked by, the owner's rule's name that took it
    (`owner`, None = the built-in rule), its `facts`, and `item` - the list's
    item or the yes/no question's `subject` -, which automation_log.settle()
    turns into `subject` (its songs / album / artist) once the step is done."""

    def __new__(cls, step, text, rule=None, owner=None, facts=None, item=None):
        taken = super().__new__(cls, (step, text))
        taken.rule, taken.owner, taken.facts, taken.item, taken.subject = rule, owner, facts, item, None
        return taken


def _report(label: str, by: str, rule: str | None, facts: dict | None, item) -> Taken:
    return Taken(decision_log.current_step(), f"{label}  [rule: {by}]" if by else label, rule, by or None,
                 facts, item)


def ask_yes_no(message: str, rule: str | None = None, about: str | None = None,
               facts: dict | None = None, later=None, subject=None, hold: str | None = None) -> bool | None:
    """Ask a yes/no question; Enter alone answers yes. None when cancelled
    (Ctrl+C), which callers treat like no. Unattended: yes when the built-in
    `rule` is on or one of the owner's rules holds for `facts`, reported as
    `about` (what it changes; else the question). `later`: the Questions
    (done_checks) kept for the owner unless the answer is yes. `subject`:
    what it is about (a Song, Album, Artist or an object holding them), for
    the automation log. `hold`: as in tick_items(), the fact with which only
    a rule of the owner's naming it says yes."""
    answer = _yes_no(message, rule, about, facts, subject, hold)
    if answer is not True:
        leave_for_later(_with_facts(question, facts, rule) for question in (later or ()))
    return answer


def _yes_no(message, rule, about, facts, subject, hold=None) -> bool | None:
    taken = _unattended.get()
    if taken is not None:
        script, kind, given = _given("yes_no", message, rule, about)
        # Which entry / song the question is about, so an answers file can
        # answer it for one of them (mdcli: Ewa Farna's "Ticho (Fraction)"
        # went into "Cicho" by a blanket answer, 2026-12-02)
        extra = {**({"about": about} if about else {}), **({"facts": facts} if facts else {})}
        if given is not NOT_GIVEN:
            script.record("yes_no", kind, message, bool(given), "answers", rule=rule, menu_default=True, **extra)
            return bool(given)
        by = _taken_by(rule, facts, True, hold)
        if by is not None:
            taken.append(_report(about or message, by, rule, facts, subject))
        if script is not None:
            script.record("yes_no", kind, message, by is not None,
                          "default" if by is None else f"rule {by or rule}", rule=rule, menu_default=True, **extra)
        return by is not None
    answer = questionary.confirm(message, default=True).ask()
    if answer is not None:
        decision_log.record("yes_no", question=message, answer=answer, **({"rule": rule} if rule else {}),
                            **({"about": about} if about else {}), **({"facts": facts} if facts else {}))
    return answer


def tick_items(question: str, items: list, label, checked=False, rule: str | None = None,
               facts=None, later=None, hold: str | None = None) -> list | None:
    """One checkbox list of `items`, each shown as `label(item)` (text or
    prompt_toolkit tokens) and ticked at first when `checked` - a bool, or a
    function of the item. Returns the ticked items in their order, None when
    cancelled (Ctrl+C). Unattended: those ticked at first when the built-in
    automation rule `rule` is on, and those `facts(item)` (a dict of
    constants.AUTOMATION_QUESTIONS[rule]'s facts) make one of the owner's
    rules hold for. `later(item)`: the Question (done_checks) kept for the
    owner about an item not picked (all of them on a cancel). `hold`: the
    fact whose items start unticked and which only a rule of the owner's
    naming it takes."""
    if hold is not None:
        ticked = checked if callable(checked) else lambda _item: checked
        checked = lambda item: ticked(item) and not facts(item).get(hold)  # noqa: E731
    picked = _tick(question, items, label, checked, rule, facts, hold)
    if later is not None:
        chosen = {id(item) for item in picked or ()}
        leave_for_later(_with_facts(later(item), facts(item) if facts else None, rule)
                        for item in items if id(item) not in chosen)
    return picked


def _with_facts(question, facts: dict | None, rule: str | None):
    """A question kept for the owner, with the facts and rule it was asked
    under when its step gave none: a rule the owner adds later can still
    answer it (pending_review.apply_rules())."""
    if question is not None:
        if question.facts is None and facts:
            question.facts = facts
        if question.rule is None and rule:
            question.rule = rule
    return question


def _tick(question, items, label, checked, rule, facts, hold=None) -> list | None:
    is_checked = checked if callable(checked) else lambda _item: checked
    taken = _unattended.get()
    if taken is not None:
        script, kind, given = _given("tick", question, rule)
        labels = [decision_log.plain(label(item)) for item in items] if script is not None else []
        ticked = [bool(is_checked(item)) for item in items] if script is not None else []
        if given is not NOT_GIVEN:
            positions = _pick_labels(given, labels, ticked)
            if positions is not None:
                script.record("tick", kind, question, [labels[i] for i in positions], "answers", rule=rule,
                              options=labels, menu_default=[l for l, on in zip(labels, ticked) if on])
                return [items[i] for i in positions]
        if script is not None and rule in script.menu_defaults:
            picked = [item for item, on in zip(items, ticked) if on]
            script.record("tick", kind, question, [labels[i] for i, on in enumerate(ticked) if on],
                          "menu default", rule=rule, options=labels,
                          menu_default=[l for l, on in zip(labels, ticked) if on])
            return picked
        picked = []
        for item in items:
            item_facts = facts(item) if facts else None
            by = _taken_by(rule, item_facts, is_checked(item), hold)
            if by is not None:
                picked.append(item)
                taken.append(_report(decision_log.plain(label(item)), by, rule, item_facts, item))
        if script is not None:
            script.record("tick", kind, question, [decision_log.plain(label(item)) for item in picked],
                          "default", rule=rule, options=labels,
                          menu_default=[l for l, on in zip(labels, ticked) if on])
        return picked
    choices = [questionary.Choice(title=label(item), value=i, checked=is_checked(item))
               for i, item in enumerate(items)]
    picked = questionary.checkbox(question, choices=choices).ask()
    if picked is None:
        return None
    decision_log.record("tick", question=question, **({"rule": rule} if rule else {}), items=[
        {"label": decision_log.plain(choice.title), "proposed": bool(choice.checked), "picked": choice.value in picked,
         **({"facts": facts(items[choice.value])} if facts else {})}
        for choice in choices])
    return [items[i] for i in picked]


def type_each(items: list, describe, question: str, save, default=None, later=None) -> int:
    """One text question per item, below `describe(item)` (rich markup) and
    its position; `save(item, typed)` for each answer - empty skips that
    item, Ctrl+C stops. Returns how many were saved.
    `default(item)` fills it in. `later(item)`: the Question (done_checks)
    kept for the owner about an item nothing was typed for (empty, not
    reached after a Ctrl+C, or unattended)."""
    saved = []

    def keep(item, typed):
        save(item, typed)
        saved.append(id(item))

    count = _type_each(items, describe, question, keep, default)
    if later is not None:
        leave_for_later(later(item) for item in items if id(item) not in saved)
    return count


def _type_each(items, describe, question, save, default) -> int:
    from utils.common.output import show
    if _unattended.get() is not None:
        script, kind, given = _given("type_each", question, None)
        if script is None:
            return 0
        typed_all = given if isinstance(given, list) else []
        saved = 0
        for item, typed in zip(items, typed_all):
            if isinstance(typed, str) and typed.strip():
                save(item, typed)
                saved += 1
        script.record("type_each", kind, question, typed_all[:len(items)],
                      "answers" if given is not NOT_GIVEN else "default", items=len(items))
        return saved
    saved = 0
    for position, item in enumerate(items, 1):
        show(f"\n[{position}/{len(items)}] {describe(item)}")
        typed = questionary.text(question, default=default(item) if default else "").ask()
        if typed is None:
            break
        if typed.strip():
            save(item, typed)
            saved += 1
    return saved


def ask_typed(label: str, question: str, shown: str | None = None) -> str | None:
    """Show `shown` (else `label`), put `label` on the clipboard to search
    for and ask for a value; None, after saying so, when nothing is typed."""
    from utils.common.text_utils import copy_to_clipboard
    if _unattended.get() is not None:
        script, kind, given = _given("typed", f"{shown or label} {question}", None)
        if script is None:
            return None
        value = given.strip() if isinstance(given, str) else ""
        script.record("typed", kind, f"{shown or label} {question}", value or None,
                      "answers" if given is not NOT_GIVEN else "default")
        return value or None
    print(shown or label)
    copy_to_clipboard(label)
    value = input(question).strip()
    if not value:
        print(f"Skipped {label}")
    return value or None


def choose(question: str, choices: list, back: str = "Back", about: str | None = None, default=None):
    """questionary.select with `back` as the last entry; the picked value, or
    None for `back` and Esc / Ctrl+C. `choices`: texts or questionary.Choice.
    `about`: which item the question is about (a per-item question - logged
    and matched by a followup's "question" piece, as for ask_yes_no());
    `default`: where the menu's cursor starts (a choice's text or value)."""
    if _unattended.get() is not None:
        script, kind, given = _given("choose", question, None, about)
        if script is None:
            return None
        titles = [c if isinstance(c, str) else decision_log.plain(c.title) for c in choices]
        position = pick_choice(given, titles) if given is not NOT_GIVEN else None
        script.record("choose", kind, question, titles[position] if position is not None else back,
                      "answers" if given is not NOT_GIVEN else "default", options=[*titles, back],
                      menu_default=(default if isinstance(default, str) else titles[0] if titles else back),
                      **({"about": about} if about else {}))
        if position is None:
            return None
        picked = choices[position]
        return picked if isinstance(picked, str) else picked.value
    # The same kind of entry as the rest: a text among texts, else a Choice
    back_entry = back if all(isinstance(c, str) for c in choices) else questionary.Choice(title=back, value=back)
    picked = questionary.select(question, choices=[*choices, back_entry],
                                **({"default": default} if default is not None else {})).ask()
    return None if picked in (None, back) else picked
