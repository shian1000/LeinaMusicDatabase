"""Settings -> "Automation" (utils/common/automation_settings.py): the intervals
with their defaults and minimums, when a task is due (with the timer's slack),
the rules turned off, the steps the timer runs (Languages and Fill incomplete
albums off until switched on) and the terminal window it may run in
(utils/common/automation_window.py); and the decision log (utils/common/decision_log.py) every
checkbox list and yes/no question of utils/ui/prompts.py appends to, under the
step it was asked in. Temp files only (conftest.py)."""
import json
from datetime import datetime, timedelta

import pytest
import questionary

from config.constants import AUTOMATION_INTERVALS, AUTOMATION_RULE_LABELS
from utils.common import automation_settings as automation
from utils.common import decision_log
from utils.ui import prompts


@pytest.fixture(autouse=True)
def fresh_files():
    paths = (automation.CONFIG_PATH, automation.STATE_PATH, decision_log.LOG_PATH)
    for path in paths:
        path.unlink(missing_ok=True)
    yield
    # Every other test runs the defaults
    for path in paths:
        path.unlink(missing_ok=True)


def _logged() -> list:
    return [json.loads(line) for line in decision_log.LOG_PATH.read_text().splitlines()]


def test_intervals_default_save_and_refuse_below_their_minimum():
    assert automation.interval_minutes("requests") == AUTOMATION_INTERVALS["requests"][1]
    automation.save_interval("requests", 30)
    assert automation.interval_minutes("requests") == 30
    with pytest.raises(ValueError):
        automation.save_interval("github", 5)
    assert automation.interval_minutes("github") == AUTOMATION_INTERVALS["github"][1]
    assert automation.minutes_text(90) == "1 h 30 min" and automation.minutes_text(15) == "15 min"


def test_a_task_is_due_once_its_interval_is_up_give_or_take_the_slack():
    now = datetime.now().astimezone()
    assert automation.due("requests")  # never run
    automation.mark_run("requests")
    assert not automation.due("requests")
    last = (now - timedelta(minutes=14)).isoformat()
    assert automation.due("requests", last, now)  # the timer started a little early
    assert not automation.due("requests", (now - timedelta(minutes=10)).isoformat(), now)
    assert automation.due("requests", "not a time", now)


def test_rules_keep_their_default_until_switched():
    from config.constants import AUTOMATION_RULES_ON_BY_DEFAULT

    assert {key for key in AUTOMATION_RULE_LABELS if automation.rule_on(key)} == AUTOMATION_RULES_ON_BY_DEFAULT
    automation.save_rules_on(["covers"])
    assert automation.rule_on("covers") and not automation.rule_on("dead_link_same_video")


def test_unattended_lists_take_what_their_rule_allows_and_ask_nothing(monkeypatch):
    monkeypatch.setattr(questionary, "checkbox", lambda *a, **k: pytest.fail("asked"))
    monkeypatch.setattr(questionary, "confirm", lambda *a, **k: pytest.fail("asked"))
    items = ["sure", "guess"]
    automation.save_rules_on(["covers"])
    with prompts.unattended() as taken, decision_log.step("Find covers"):
        picked = prompts.tick_items("Which?", items, str, checked=lambda item: item == "sure", rule="covers")
        assert picked == ["sure"] and prompts.decided(items, picked) == ["sure"]
        # A rule that is off, or none at all: nothing taken
        assert prompts.tick_items("Which?", items, str, checked=True, rule="versions") == []
        assert prompts.tick_items("Which?", items, str, checked=True) == []
        assert prompts.ask_yes_no("Rename?", rule="covers") is True
        assert prompts.ask_yes_no("Remember the rest?") is False
        assert prompts.choose("Pick:", ["a"]) is None and prompts.type_each(items, str, "?", print) == 0
    assert taken == [("Find covers", "sure"), ("Find covers", "Rename?")]
    assert prompts.decided(items, picked) == items  # answered by someone: all of them decided
    assert not decision_log.LOG_PATH.exists()  # nobody answered anything


def test_ticks_and_yes_no_answers_are_logged_under_their_step(monkeypatch):
    class Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: Answer([1]))
    monkeypatch.setattr(questionary, "confirm", lambda message, default: Answer(False))
    with decision_log.step("Find covers"):
        picked = prompts.tick_items("Which songs?", ["a", "b"], lambda item: [("", item), ("", "!")],
                                    checked=lambda item: item == "a")
        assert prompts.ask_yes_no("Name them now?") is False
    assert picked == ["b"]
    tick, yes_no = _logged()
    assert tick["step"] == "Find covers" and tick["question"] == "Which songs?"
    assert tick["items"] == [{"label": "a!", "proposed": True, "picked": False},
                             {"label": "b!", "proposed": False, "picked": True}]
    assert yes_no == {**yes_no, "kind": "yes_no", "question": "Name them now?", "answer": False}


def test_a_cancelled_question_isnt_logged(monkeypatch):
    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: type("A", (), {"ask": lambda self: None})())
    assert prompts.tick_items("Which?", ["a"], str) is None
    assert not decision_log.LOG_PATH.exists()


def test_unattended_steps_skip_the_ones_turned_off_and_drop_a_failed_steps_items(monkeypatch):
    import menu.main_menu  # noqa: F401 - before the menu package (circular import)
    manage = __import__("importlib").import_module("menu.main_menu.enter_database.manage_database")

    automation.save_rules_on(["covers", "versions"])
    ran = []

    def step(name, fail=False):
        def run():
            ran.append(name)
            prompts.tick_items("?", [name], str, checked=True, rule=name)
            if fail:
                raise RuntimeError("broken")
        return run

    monkeypatch.setattr(manage, "RUN_ALL_STEPS", {"covers": step("covers", fail=True), "versions": step("versions"),
                                                  "projects": step("projects")})
    monkeypatch.setattr(manage, "_undo_unsaved_changes", lambda: None)
    monkeypatch.setattr(manage, "steps_turned_off", lambda: {"projects"})
    assert manage.run_unattended_steps({"covers", "versions", "projects"}) == [("Find versions", "versions")]
    assert ran == ["covers", "versions"]


def test_what_no_rule_took_waits_in_the_pending_questions(monkeypatch):
    # Unattended, a list's item no rule takes - and a yes/no question answered
    # no - is kept for the owner instead of the 14-day automation_misses.json
    from utils.database.done_checks import Question, done_ids, pending_questions
    monkeypatch.setattr(automation, "_config", lambda: {"rules": {"covers": True}})
    with prompts.unattended():
        picked = prompts.tick_items("Mark?", [1, 2], str, checked=lambda i: i == 1, rule="covers",
                                    later=lambda i: Question("covers", [i], f"song {i}", "Mark?"))
        assert prompts.ask_yes_no("Fill in?", later=[Question("albums", [3], "song 3", "Album?", saves="album",
                                                               typed=True)]) is False
    assert picked == [1]
    assert [(q.step, q.ids, q.label) for q in pending_questions()] == [("covers", [2], "song 2"),
                                                                        ("albums", [3], "song 3")]
    assert done_ids("covers") == {2} and done_ids("albums") == {3}  # their steps skip them


# ==================== the owner's own rules ====================

def _rule(question, *conditions, on=True, name="mine"):
    return {"name": name, "question": question, "on": on,
            "conditions": [{"fact": f, "op": op, "value": v} for f, op, v in conditions]}


@pytest.mark.parametrize("condition, facts, holds", [
    (("similarity", ">=", 0.9), {"similarity": 0.95}, True),
    (("similarity", ">=", 0.9), {"similarity": 0.85}, False),
    (("similarity", "<=", 0.9), {"similarity": None}, False),  # unknown never holds
    (("similarity", "=", 1), {}, False),
    (("certain", "is", True), {"certain": True}, True),
    (("certain", "is", False), {"certain": True}, False),
    (("kind", "is", "Live"), {"kind": "live"}, True),
    (("kind", "contains", "mix"), {"kind": "remix"}, True),
    (("kind", "doesn't contain", "mix"), {"kind": "remix"}, False),
    (("kind", "is not", "live"), {"kind": "remix"}, True),
])
def test_a_block_compares_its_fact_by_kind(condition, facts, holds):
    fact, op, value = condition
    assert automation.condition_holds({"fact": fact, "op": op, "value": value}, facts) is holds


def test_a_rule_holds_when_it_is_on_for_that_question_and_every_block_holds():
    automation.save_user_rules([
        _rule("spell_check_title", ("similarity", ">=", 0.9), ("same_when_normalized", "is", True), name="close"),
        _rule("spell_check_title", ("similarity", ">=", 0.5), on=False, name="off"),
        _rule("spell_check_title", name="empty"),
    ])
    both = {"similarity": 0.95, "same_when_normalized": True}
    assert automation.user_rule_taking("spell_check_title", both) == "close"
    assert automation.user_rule_taking("spell_check_artist", both) is None
    assert automation.user_rule_taking("spell_check_title", {"similarity": 0.95, "same_when_normalized": False}) is None


def test_a_spelling_fix_changing_a_number_is_told_apart():
    import importlib
    import menu.main_menu  # noqa: F401 - before manage_database (circular import)
    manage_database = importlib.import_module("menu.main_menu.enter_database.manage_database")
    from utils.common.text_utils import name_numbers
    assert name_numbers("Visions of a New World (Phase II)") == [2]
    assert name_numbers("Homosexuality, Pt. 1") == [1] and name_numbers("Utwór IV") == [4]
    assert name_numbers("I'm Free") == [] and name_numbers("Remix") == []  # the pronoun, a word
    # 0.95-0.99 alike, yet another song
    assert manage_database._spelling_facts("Homosexuality, Pt. 1", "Homosexuality, Pt. 2")["numbers_differ"]
    assert manage_database._spelling_facts("Phase I", "Phase II")["numbers_differ"]
    assert not manage_database._spelling_facts("Open Letter (To a Landord)",
                                               "Open Letter (To a Landlord)")["numbers_differ"]


def test_unattended_the_owners_rule_takes_items_the_built_in_one_doesnt(monkeypatch):
    automation.save_user_rules([_rule("covers", ("covered_artist_exists", "is", True), name="known artist")])
    items = [{"name": "sure", "known": True}, {"name": "guess", "known": True}, {"name": "unknown", "known": False}]
    with prompts.unattended() as taken, decision_log.step("Find covers"):
        picked = prompts.tick_items("?", items, lambda i: i["name"], checked=lambda i: i["name"] == "sure",
                                    rule="covers", facts=lambda i: {"covered_artist_exists": i["known"]})
        assert prompts.ask_yes_no("Rename?", rule="covers", facts={"covered_artist_exists": True}) is True
    assert [i["name"] for i in picked] == ["sure", "guess"]  # the built-in rule "covers" is off
    assert taken == [("Find covers", "sure  [rule: known artist]"), ("Find covers", "guess  [rule: known artist]"),
                     ("Find covers", "Rename?  [rule: known artist]")]


def test_the_facts_are_logged_with_the_owners_answer(monkeypatch):
    class Answer:
        def ask(self):
            return [0]

    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: Answer())
    prompts.tick_items("Which?", ["a", "b"], str, rule="covers", facts=lambda item: {"certain": item == "a"})
    [entry] = _logged()
    assert entry["rule"] == "covers"
    assert [(i["picked"], i["facts"]) for i in entry["items"]] == [(True, {"certain": True}),
                                                                    (False, {"certain": False})]


def test_every_questions_facts_have_a_known_kind():
    from config.constants import AUTOMATION_QUESTIONS, FACT_OPERATORS

    for question, (_label, facts) in AUTOMATION_QUESTIONS.items():
        assert facts and all(kind in FACT_OPERATORS for _label, kind in facts.values())


def test_the_rule_builder_saves_a_rule_of_blocks(monkeypatch):
    from menu.main_menu.settings import automation as menu

    picks = iter(["spell_check_title", "similarity", ">=", "same_when_normalized", True])
    monkeypatch.setattr(menu, "choose", lambda question, choices: next(picks))
    texts = iter(["Close spellings", "0,9"])
    monkeypatch.setattr(menu.questionary, "text", lambda *a, **k: type("A", (), {"ask": lambda self: next(texts)})())
    answers = iter([True, False])
    monkeypatch.setattr(menu, "ask_yes_no", lambda question: next(answers))

    rule = menu._new_rule()

    assert rule == _rule("spell_check_title", ("similarity", ">=", 0.9), ("same_when_normalized", "is", True),
                         name="Close spellings")
    assert "similarity" not in menu._rule_text(rule) and "if old and new title alike" in menu._rule_text(rule)


# ==================== giving way to the app ====================

def test_an_app_waiting_to_start_is_seen_and_gets_the_lock_once_the_run_ends(tmp_path, monkeypatch):
    import threading
    from utils.database import app_lock

    monkeypatch.setattr(app_lock, "LOCK_FILE", tmp_path / ".musicdatabase.lock")
    monkeypatch.setattr(app_lock, "WAITING_FILE", tmp_path / ".musicdatabase.waiting")
    monkeypatch.setattr(app_lock, "_held", [])
    run = app_lock.try_exclusive_lock()
    assert not app_lock.app_waiting()
    waiting = threading.Event()
    app = threading.Thread(target=app_lock.hold_app_lock, kwargs={"on_wait": waiting.set})
    app.start()
    assert waiting.wait(5)
    for _ in range(100):  # the app takes the waiting lock right after saying so
        if app_lock.app_waiting():
            break
        threading.Event().wait(0.01)
    assert app_lock.app_waiting()
    run.close()
    app.join(5)
    assert not app.is_alive() and not app_lock.app_waiting()
    for handle in app_lock._held:
        handle.close()


def test_an_unattended_loop_stops_when_its_time_is_up_or_the_app_waits(monkeypatch):
    from utils.database import app_lock

    waiting = {"now": False}
    monkeypatch.setattr(app_lock, "app_waiting", lambda: waiting["now"])
    assert not prompts.stop_requested()  # someone is there: only Ctrl+C stops
    with prompts.unattended():
        assert not prompts.stop_requested()
        with prompts.time_limit(0):
            assert prompts.stop_requested()
        waiting["now"] = True
        assert prompts.stop_requested() and prompts.app_is_waiting()
    waiting["now"] = True
    assert not prompts.stop_requested()


def test_unattended_steps_stop_before_the_next_step_when_the_app_waits(monkeypatch):
    import menu.main_menu  # noqa: F401 - before the menu package (circular import)
    manage = __import__("importlib").import_module("menu.main_menu.enter_database.manage_database")
    ran = []
    monkeypatch.setattr(manage, "RUN_ALL_STEPS", {"covers": lambda: ran.append("covers"),
                                                  "versions": lambda: ran.append("versions")})
    monkeypatch.setattr(manage, "steps_turned_off", lambda: set())
    monkeypatch.setattr(manage, "app_is_waiting", lambda: bool(ran))
    manage.run_unattended_steps({"covers", "versions"})
    assert ran == ["covers"]


# ==================== making way for another writer ====================

@pytest.fixture
def locks(tmp_path, monkeypatch):
    from utils.database import app_lock
    for name in ("LOCK", "WAITING", "WRITER"):
        monkeypatch.setattr(app_lock, f"{name}_FILE", tmp_path / f".musicdatabase.{name.lower()}")
    monkeypatch.setattr(app_lock, "LOCK_POLL_SECONDS", 0.01)
    monkeypatch.setattr(app_lock, "MAKE_WAY_QUIET_SECONDS", 0.05)
    monkeypatch.setattr(app_lock, "MAKE_WAY_MAX_SECONDS", 5)
    return app_lock


def _until(holds):
    import time
    for _ in range(500):
        if holds():
            return True
        time.sleep(0.01)
    return False


def test_the_automation_hands_the_databases_to_a_waiting_writer_and_takes_them_back(locks):
    import threading
    run = locks.try_exclusive_lock()
    assert not locks.writer_waiting()
    got, done = [], threading.Event()

    def writer():
        got.append(locks.wait_for_exclusive_lock(5))
        done.wait(5)
        got[0].close()

    thread = threading.Thread(target=writer)
    thread.start()
    assert _until(locks.writer_waiting) and not got
    threading.Timer(0.3, done.set).start()
    assert locks.make_way(run)
    thread.join(5)
    assert got[0].closed and not locks.writer_waiting()
    assert locks.try_exclusive_lock() is None  # the automation's again
    run.close()


def test_databases_not_given_back_or_taken_by_the_app_end_the_automation(locks, monkeypatch):
    import fcntl
    monkeypatch.setattr(locks, "MAKE_WAY_MAX_SECONDS", 0.1)
    for kind in (fcntl.LOCK_EX, fcntl.LOCK_SH):  # another writer, an app
        run, other = locks.try_exclusive_lock(), open(locks.LOCK_FILE, "a")
        unlock = locks.fcntl.flock

        def handed_over(handle, operation, run=run, other=other, kind=kind):
            unlock(handle, operation)
            if handle is run and operation == fcntl.LOCK_UN:
                unlock(other, kind)
        monkeypatch.setattr(locks.fcntl, "flock", handed_over)
        assert not locks.make_way(run)
        monkeypatch.setattr(locks.fcntl, "flock", unlock)
        run.close()
        other.close()


def test_a_writer_doesnt_wait_for_an_open_app_nor_for_ever(locks):
    import fcntl
    import time
    waits = []
    app = open(locks.LOCK_FILE, "a")
    fcntl.flock(app, fcntl.LOCK_SH)
    assert locks.wait_for_exclusive_lock(60, lambda: waits.append("app")) is None and waits == []
    app.close()
    run = locks.try_exclusive_lock()
    started = time.monotonic()
    assert locks.wait_for_exclusive_lock(0.1, lambda: waits.append("run")) is None and waits == ["run"]
    assert time.monotonic() - started < 2 and not locks.writer_waiting()
    run.close()


def _two_steps(monkeypatch, ran):
    import menu.main_menu  # noqa: F401 - before the menu package (circular import)
    manage = __import__("importlib").import_module("menu.main_menu.enter_database.manage_database")
    monkeypatch.setattr(manage, "RUN_ALL_STEPS", {
        "covers": lambda: ran.append(("covers", prompts.stop_requested())),
        "versions": lambda: ran.append(("versions", prompts.stop_requested()))})
    monkeypatch.setattr(manage, "steps_turned_off", lambda: set())
    return manage


def test_steps_stop_for_a_waiting_writer_and_go_on_once_it_is_done(locks, monkeypatch):
    ran, waiting = [], {"now": True}
    manage = _two_steps(monkeypatch, ran)
    monkeypatch.setattr(locks, "writer_waiting", lambda: waiting["now"])

    def make_way():
        ran.append("made way")
        waiting["now"] = False
        return True
    manage.run_unattended_steps({"covers", "versions"}, make_way=make_way)
    assert ran == [("covers", True), "made way", ("versions", False)]


def test_spell_check_answers_another_program_saved_meanwhile_are_kept(tmp_path, monkeypatch):
    import json
    from utils.common import spellcheck_cache as cache
    monkeypatch.setattr(cache, "_CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(cache, "_cache", None)
    monkeypatch.setattr(cache, "_dirty", False)
    cache.put("Ours", "One", {"found": True})
    cache.read_again()
    saved = json.loads((tmp_path / "cache.json").read_text())
    (tmp_path / "cache.json").write_text(json.dumps({**saved, "theirs\x1ftwo": {"found": True}}))
    cache.put("Ours", "Three", {"found": True})
    cache.save()
    assert len(json.loads((tmp_path / "cache.json").read_text())) == 3


def test_steps_end_when_the_databases_arent_given_back(locks, monkeypatch):
    ran = []
    manage = _two_steps(monkeypatch, ran)
    monkeypatch.setattr(locks, "writer_waiting", lambda: True)
    monkeypatch.setattr(manage, "_answer_pending_by_rules", lambda taken: ran.append("pending"))
    with pytest.raises(manage.DatabasesGivenAway):
        manage.run_unattended_steps({"covers", "versions"}, make_way=lambda: False)
    assert ran == [("covers", True)]


def test_only_the_automation_stops_for_a_waiting_writer(locks, monkeypatch):
    """mdcli's own run is unattended too: it mustn't stop for the next mdcli."""
    ran = []
    manage = _two_steps(monkeypatch, ran)
    monkeypatch.setattr(locks, "writer_waiting", lambda: True)
    manage.run_unattended_steps({"covers", "versions"})
    assert ran == [("covers", False), ("versions", False)]


@pytest.mark.parametrize("given_back", [True, False])
def test_the_lookups_interval_counts_from_their_end(locks, monkeypatch, given_back):
    import contextlib
    import auto_resolve_requests as auto
    happened = []
    monkeypatch.setattr(auto, "due", lambda key: key == "lookups")
    monkeypatch.setattr(auto, "visible_terminal", lambda: False)
    monkeypatch.setattr(auto, "_online", lambda: True)
    monkeypatch.setattr(auto, "mark_run", lambda key, files=None: happened.append(key))
    monkeypatch.setattr(auto, "_run_steps", lambda *args: happened.append("steps") or given_back)
    monkeypatch.setattr(auto, "DB_FILES", {})
    monkeypatch.setattr("utils.database.public_database.publish_due", lambda: False)
    monkeypatch.setattr("utils.database.migrations.has_pending_migrations", lambda name: False)
    monkeypatch.setattr("agent_cli.phone_review.automation_running", contextlib.nullcontext)
    monkeypatch.setattr("utils.database.automation_log.logged_run",
                        lambda: contextlib.nullcontext(type("Log", (), {"part": lambda self, name: None})()))
    assert auto._automation() == 0
    assert happened == ["lookups", "steps", "lookups"]


# ==================== the steps the timer runs, its window ====================

def test_a_step_runs_as_in_run_all_until_switched_except_the_ones_off_by_default():
    assert automation.step_on("albums") and not automation.step_on("albums", {"albums"})
    assert not automation.step_on("incomplete_albums") and not automation.step_on("languages")
    automation.save_steps_on(["incomplete_albums"], ["incomplete_albums", "albums"])
    assert automation.step_on("incomplete_albums")
    assert not automation.step_on("albums")  # switched here: Run all's switch no longer counts
    assert automation.step_on("years")


def test_every_step_the_timer_may_run_is_a_run_all_step_and_the_off_ones_are_offered(monkeypatch):
    import menu.main_menu  # noqa: F401 - before the menu package (circular import)
    from config.constants import AUTOMATION_STEPS_OFF_BY_DEFAULT, RUN_ALL_STEP_LABELS
    manage = __import__("importlib").import_module("menu.main_menu.enter_database.manage_database")
    assert set(manage.AUTOMATION_STEPS) <= set(RUN_ALL_STEP_LABELS) and len(set(manage.AUTOMATION_STEPS)) == len(
        manage.AUTOMATION_STEPS)
    assert AUTOMATION_STEPS_OFF_BY_DEFAULT <= set(manage.AUTOMATION_STEPS)


def test_the_timer_runs_only_the_steps_switched_on_for_it(monkeypatch):
    import menu.main_menu  # noqa: F401 - before the menu package (circular import)
    manage = __import__("importlib").import_module("menu.main_menu.enter_database.manage_database")
    ran = []
    monkeypatch.setattr(manage, "RUN_ALL_STEPS", {key: (lambda key=key: ran.append(key))
                                                  for key in ("albums", "incomplete_albums", "years")})
    monkeypatch.setattr(manage, "steps_turned_off", lambda: set())
    manage.run_unattended_steps({"albums", "incomplete_albums", "years"})
    assert ran == ["albums", "years"]
    ran.clear()
    automation.save_steps_on(["incomplete_albums", "years"], ["albums", "incomplete_albums", "years"])
    manage.run_unattended_steps({"albums", "incomplete_albums", "years"})
    assert ran == ["incomplete_albums", "years"]


def test_the_steps_menu_saves_what_is_ticked(monkeypatch):
    from menu.main_menu.settings import automation as menu
    monkeypatch.setattr(menu, "steps_turned_off", lambda: set())
    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: type("A", (), {"ask": lambda self: [
        c.value for c in choices]})())
    menu._set_steps()  # everything ticked
    assert automation.step_on("incomplete_albums") and automation.step_on("languages")


def test_no_window_without_a_desktop_session_or_a_terminal(monkeypatch):
    from utils.common import automation_window as window
    assert window.terminal_command(["x"], environ={"PATH": "/usr/bin"}) is None
    monkeypatch.setattr(window.shutil, "which", lambda program, path=None: None)
    assert window.terminal_command(["x"], environ={"WAYLAND_DISPLAY": "wayland-0"}) is None
    monkeypatch.setattr(window.shutil, "which",
                        lambda program, path=None: f"/usr/bin/{program}" if program == "xterm" else None)
    assert window.terminal_command(["run"], environ={"DISPLAY": ":0"}) == [
        "/usr/bin/xterm", "-T", window.TITLE, "-e", "run"]


def test_a_window_that_didnt_start_the_run_leaves_it_to_run_hidden(monkeypatch):
    from pathlib import Path
    from utils.common import automation_window as window
    monkeypatch.setattr(window, "terminal_command", lambda command: ["terminal", *command])
    monkeypatch.setattr(window.subprocess, "run", lambda command, env, check: None)
    assert window.run_in_window("script.py") is False

    monkeypatch.setattr(window.subprocess, "run", lambda command, env, check: Path(env[window.IN_WINDOW_ENV]).touch())
    assert window.run_in_window("script.py") is True


def test_the_terminal_switch_is_off_until_turned_on():
    assert not automation.visible_terminal()
    automation.save_visible_terminal(True)
    assert automation.visible_terminal()
