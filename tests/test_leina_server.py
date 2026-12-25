"""Fetching requests from the rented server (utils/database/leina_server.py) and
the command that hands them over there (wired/musicdatabase_wired/handover.py):
a request is confirmed only once it's safe in the inbox, one that isn't what the
sharing server would take stays on the server, a connection lost at any point
loses and doubles nothing, and a fetched file never acts as an account. The
command runs for real, without ssh in between, where wired/venv is installed."""

import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

import auto_resolve_requests
from musicdatabase_core import handover as protocol
from utils.common import automation_settings
from utils.database import inbox_requests as pr
from utils.database import leina_server as ls
from utils.database import request_packages as rp

SQLITE = b"SQLite format 3\x00" + b"\x00" * 100
NAME = "ania_2026-12-25_12-00-00_001.db"
OTHER = "olek_2026-12-25_12-00-01_001.db"
REPO = Path(__file__).resolve().parents[1]
WIRED_PYTHON = REPO / "wired/venv/bin/python"


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    inbox = tmp_path / "Inbox"
    (inbox / "new").mkdir(parents=True)
    monkeypatch.setattr(pr, "INBOX_DIR", inbox)
    monkeypatch.setattr(pr, "inbox_available", lambda: True)
    monkeypatch.setattr(ls, "FOLDER", tmp_path / "leina-server")
    ls.save_config(ls.ServerConfig("server.example", 10123, "wired"))
    ls.known_hosts_path().write_text("server.example ssh-ed25519 AAAA\n")
    ls.key_path().write_text("key")
    return inbox


class FakeServer:
    """The other end: what it holds, and what goes wrong with the connection."""

    def __init__(self, files):
        self.waiting, self.processed, self.calls = dict(files), {}, []
        self.lose_the_confirmation = False
        self.answer = None

    def __call__(self, command, sent=b""):
        self.calls.append(command)
        if self.answer is not None:
            return self.answer
        if command == protocol.TAKE:
            batch = list(self.waiting.items())[:protocol.MAX_FILES]
            return json.dumps({"format": protocol.FORMAT, "waiting": len(self.waiting), "requests": [
                {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode()}
                for name, data in batch]}).encode()
        if command == protocol.DONE:
            if self.lose_the_confirmation:
                raise ls.LeinaServerError("the connection was lost")
            done = [entry["name"] for entry in json.loads(sent)["done"]]
            for name in done:
                self.processed[name] = self.waiting.pop(name)
            return json.dumps({"format": protocol.FORMAT, "done": done}).encode()
        return json.dumps({"format": protocol.FORMAT, "waiting": len(self.waiting)}).encode()


@pytest.fixture
def server(monkeypatch):
    fake = FakeServer({NAME: SQLITE, OTHER: SQLITE + b"\x01"})
    monkeypatch.setattr(ls, "_run", fake)
    return fake


def _new(inbox):
    return sorted(p.name for p in (inbox / "new").iterdir())


def test_requests_are_stored_and_then_confirmed(inbox, server):
    result = ls.fetch_requests()
    assert result.added == [NAME, OTHER] and _new(inbox) == [NAME, OTHER]
    assert (inbox / "new" / NAME).read_bytes() == SQLITE
    assert server.waiting == {} and sorted(server.processed) == [NAME, OTHER]
    assert ls.status()["last_ok"] and "failing_since" not in ls.status()


def test_a_fetched_request_never_acts_as_an_account(inbox, server):
    ls.fetch_requests()
    request = pr.read_request_file(inbox / "new" / NAME)
    assert request.sender is None and request.package["sender"] == "ania"
    assert pr.describe_files([NAME]) == f"{NAME} (from ania, fetched from the Leina server)"

    from utils.database import inbox_auto as ia

    class Case:
        class latest:
            file_name = NAME

    assert ia.field_correction_verdict(None, Case, None, False) == (
        "fetched from the Leina server - no account's permissions apply to it")


def test_a_lost_confirmation_loses_and_doubles_nothing(inbox, server):
    server.lose_the_confirmation = True
    with pytest.raises(ls.LeinaServerError):
        ls.fetch_requests()
    assert _new(inbox) == [NAME, OTHER] and sorted(server.waiting) == [NAME, OTHER]
    (inbox / "processed").mkdir()
    (inbox / "new" / NAME).rename(inbox / "processed" / NAME)

    server.lose_the_confirmation = False
    result = ls.fetch_requests()
    assert result.added == [] and result.already_there == [NAME, OTHER]
    assert server.waiting == {} and _new(inbox) == [OTHER]


def test_a_stop_while_storing_leaves_the_rest_on_the_server(inbox, server, monkeypatch):
    real_replace, count = os.replace, []

    def replace(source, target):
        if Path(target).parent.name == "new":
            count.append(target)
            if len(count) == 2:
                raise OSError("disk full")
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(ls.LeinaServerError, match="disk full"):
        ls.fetch_requests()
    assert _new(inbox) == [NAME] and sorted(server.waiting) == [NAME, OTHER]
    monkeypatch.setattr(os, "replace", real_replace)
    assert ls.fetch_requests().added == [OTHER]
    assert server.waiting == {}


@pytest.mark.parametrize("name, data", [
    ("../" + NAME, SQLITE), ("notes.txt", SQLITE), (NAME, b"not sqlite"),
    (NAME, SQLITE + b"\x00" * (1024 * 1024)),
])
def test_what_isnt_a_request_stays_on_the_server(inbox, server, name, data):
    server.waiting = {name: data, OTHER: SQLITE}
    result = ls.fetch_requests()
    assert result.added == [OTHER] and _new(inbox) == [OTHER]
    assert [refused for refused, _why in result.refused] == [name]
    assert list(server.waiting) == [name]


def test_damaged_data_is_refused(inbox, server):
    server.answer = json.dumps({"format": protocol.FORMAT, "waiting": 1, "requests": [
        {"name": NAME, "sha256": "0" * 64, "data": base64.b64encode(SQLITE).decode()}]}).encode()
    result = ls.fetch_requests()
    assert result.added == [] and "damaged" in result.refused[0][1]
    assert protocol.DONE not in server.calls


@pytest.mark.parametrize("answer", [
    b"", b"Welcome!\n{}", b"[]", b'{"format": 99, "waiting": 0, "requests": []}',
    b'{"format": 1, "waiting": 1, "requests": [5]}', b'{"format": 1, "waiting": 1, "requests": "x"}',
])
def test_an_answer_that_makes_no_sense_changes_nothing(inbox, server, answer):
    server.answer = answer
    with pytest.raises(ls.LeinaServerError):
        ls.fetch_requests()
    assert _new(inbox) == [] and protocol.DONE not in server.calls


def test_more_than_one_batch_is_fetched(inbox, server, monkeypatch):
    monkeypatch.setattr(protocol, "MAX_FILES", 1)
    assert ls.fetch_requests().added == [NAME, OTHER]
    assert server.calls == [protocol.TAKE, protocol.DONE] * 2


def test_a_full_inbox_confirms_nothing(inbox, server, monkeypatch):
    monkeypatch.setattr(rp, "PHONE_INBOX_LIMIT_BYTES", 10)
    with pytest.raises(ls.LeinaServerError, match="inbox is full"):
        ls.fetch_requests()
    assert sorted(server.waiting) == [NAME, OTHER]


def test_without_the_drive_the_server_isnt_asked(inbox, server, monkeypatch):
    monkeypatch.setattr(pr, "inbox_available", lambda: False)
    with pytest.raises(ls.LeinaServerError, match="inbox isn't available"):
        ls.fetch_requests()
    assert server.calls == []


def test_a_failure_is_remembered_from_its_first_time_until_it_works_again(inbox, server):
    server.answer = b""
    for _ in range(2):
        with pytest.raises(ls.LeinaServerError):
            ls.fetch_requests()
    since = ls.status()["failing_since"]
    assert ls.silent_too_long() is None
    state = json.loads(ls.state_path().read_text())
    ls.state_path().write_text(json.dumps({**state, "failing_since": "2026-12-01T10:00:00+01:00"}))
    assert since and "2026-12-01" in ls.silent_too_long()
    server.answer = None
    ls.fetch_requests()
    assert ls.silent_too_long() is None


# ---- ssh ----

def test_ssh_trusts_only_the_accepted_key_and_never_asks(inbox):
    command = ls.ssh_command(protocol.TAKE)
    options = " ".join(command)
    assert command[0] == "ssh" and command[-3:] == ["--", "server.example", protocol.TAKE]
    for wanted in ("StrictHostKeyChecking=yes", "BatchMode=yes", "IdentitiesOnly=yes", "ForwardAgent=no",
                   f"UserKnownHostsFile={ls.known_hosts_path()}", "-p 10123", "-l wired", "-F /dev/null"):
        assert wanted in options


@pytest.mark.parametrize("host, port, user", [
    ("-oProxyCommand=x", 22, "wired"), ("a b", 22, "wired"), ("server", 0, "wired"), ("server", 70000, "wired"),
    ("server", 22, "-x"), ("server", 22, ""), ("", 22, "wired"),
])
def test_an_address_that_could_be_an_option_is_refused(inbox, host, port, user):
    with pytest.raises(ValueError):
        ls.save_config(ls.ServerConfig(host, port, user))


def test_another_address_needs_its_key_accepted_again(inbox):
    ls.save_config(ls.ServerConfig("server.example", 10123, "other"))
    assert ls.missing_setup() == []
    ls.save_config(ls.ServerConfig("elsewhere.example", 10123, "other"))
    assert ls.missing_setup() == ["the server's key isn't accepted yet"]


def test_an_endless_answer_is_cut_off(inbox, monkeypatch):
    monkeypatch.setattr(ls, "ssh_command", lambda command: ["yes"])
    monkeypatch.setattr(protocol, "MAX_ANSWER_BYTES", 1000)
    with pytest.raises(ls.LeinaServerError, match="too long"):
        ls._run(protocol.TAKE)


def test_a_silent_server_is_given_up_on(inbox, monkeypatch):
    monkeypatch.setattr(ls, "ssh_command", lambda command: ["sleep", "30"])
    monkeypatch.setattr(ls, "TIMEOUT_SECONDS", 0.3)
    with pytest.raises(ls.LeinaServerError, match="didn't answer in time"):
        ls._run(protocol.TAKE)


def test_what_ssh_says_is_the_reason(inbox, monkeypatch):
    monkeypatch.setattr(ls, "ssh_command", lambda command: ["sh", "-c", "echo 'Connection refused' >&2; exit 255"])
    with pytest.raises(ls.LeinaServerError, match="Connection refused"):
        ls._run(protocol.TAKE)


def test_another_servers_key_is_told_in_plain_words(inbox, monkeypatch):
    monkeypatch.setattr(ls, "ssh_command", lambda command: [
        "sh", "-c", "echo '@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @' >&2; exit 255"])
    with pytest.raises(ls.LeinaServerError, match="its key isn't the accepted one"):
        ls._run(protocol.TAKE)


# ---- the automation ----

@pytest.fixture
def timer(inbox, server, monkeypatch):
    automation_settings.STATE_PATH.unlink(missing_ok=True)
    monkeypatch.setattr(auto_resolve_requests, "try_exclusive_lock", lambda: open(os.devnull))
    yield server
    automation_settings.STATE_PATH.unlink(missing_ok=True)


def test_the_timer_fetches_only_when_switched_on(timer, inbox):
    auto_resolve_requests._fetch_from_leina_server()
    assert timer.calls == []
    ls.set_automatic(True)
    auto_resolve_requests._fetch_from_leina_server()
    assert _new(inbox) == [NAME, OTHER]
    auto_resolve_requests._fetch_from_leina_server()  # not due again yet
    assert timer.calls == [protocol.TAKE, protocol.DONE]


def test_the_timer_leaves_everything_while_the_app_is_open(timer, inbox, monkeypatch):
    ls.set_automatic(True)
    monkeypatch.setattr(auto_resolve_requests, "try_exclusive_lock", lambda: None)
    auto_resolve_requests._fetch_from_leina_server()
    assert _new(inbox) == [] and sorted(timer.waiting) == [NAME, OTHER]


def test_the_timer_doesnt_hold_the_apps_lock_while_waiting_for_the_server(timer, inbox, monkeypatch):
    ls.set_automatic(True)
    held = []

    def lock():
        held.append(open(os.devnull))
        return held[-1]
    monkeypatch.setattr(auto_resolve_requests, "try_exclusive_lock", lock)

    def run(command, sent=b""):
        assert all(file.closed for file in held)
        return timer(command, sent)
    monkeypatch.setattr(ls, "_run", run)
    auto_resolve_requests._fetch_from_leina_server()
    assert len(held) == 2 and _new(inbox) == [NAME, OTHER]


def test_the_app_opened_meanwhile_postpones_storing(timer, inbox, monkeypatch):
    ls.set_automatic(True)
    locks = [open(os.devnull), None]
    monkeypatch.setattr(auto_resolve_requests, "try_exclusive_lock", lambda: locks.pop(0))
    auto_resolve_requests._fetch_from_leina_server()
    assert _new(inbox) == [] and sorted(timer.waiting) == [NAME, OTHER]
    assert "failing_since" not in ls.status()


def test_a_server_that_fails_never_stops_the_timers_run(timer, inbox, capsys):
    ls.set_automatic(True)
    timer.answer = b""
    auto_resolve_requests._fetch_from_leina_server()
    assert "Leina server" in capsys.readouterr().out


def test_a_long_silence_is_reported_once(timer, inbox):
    ls.set_automatic(True)
    timer.answer = b""
    ls.state_path().write_text(json.dumps({"failing_since": "2026-12-01T10:00:00+01:00"}))
    for _ in range(2):
        automation_settings.STATE_PATH.unlink(missing_ok=True)
        auto_resolve_requests._fetch_from_leina_server()
    assert len([e for e in pr.auto_report() if "Leina server" in e["text"]]) == 1


# ---- the command on the server ----

needs_wired = pytest.mark.skipif(not WIRED_PYTHON.exists(), reason="wired/venv isn't installed here")


def _handover(data_dir, command, sent=b""):
    return subprocess.run([WIRED_PYTHON, REPO / "wired/mdw.py", "handover"], input=sent, capture_output=True, timeout=60,
                          env={**os.environ, "WIRED_DATA_DIR": str(data_dir), "SSH_ORIGINAL_COMMAND": command})


@pytest.fixture
def wired_data(tmp_path):
    valid = tmp_path / "wired/inbox/valid"
    valid.mkdir(parents=True)
    (valid / NAME).write_bytes(SQLITE)
    (valid / OTHER).write_bytes(SQLITE + b"\x01")
    (tmp_path / "wired/users").mkdir()
    (tmp_path / "wired/users/secret.json").write_text("secret")
    return tmp_path / "wired"


@needs_wired
def test_both_ends_together(inbox, wired_data, monkeypatch):
    def run(command, sent=b""):
        answer = _handover(wired_data, command, sent)
        assert answer.returncode == 0, answer.stderr
        return answer.stdout
    monkeypatch.setattr(ls, "_run", run)
    assert ls.waiting_on_server() == 2
    assert ls.fetch_requests().added == [NAME, OTHER]
    assert (inbox / "new" / OTHER).read_bytes() == SQLITE + b"\x01"
    assert list((wired_data / "inbox/valid").iterdir()) == []
    assert sorted(p.name for p in (wired_data / "inbox/processed").iterdir()) == [NAME, OTHER]
    assert (wired_data / "inbox/processed").stat().st_mode & 0o777 == 0o700
    assert ls.waiting_on_server() == 0


@needs_wired
@pytest.mark.parametrize("command", ["", "sh", "cat ../users/secret.json", "take ../../users", "take; ls"])
def test_the_key_can_do_nothing_else(wired_data, command):
    answer = _handover(wired_data, command)
    assert answer.returncode != 0 and answer.stdout == b""


@needs_wired
@pytest.mark.parametrize("sent", [
    b"", b"[]", b'{"done": [5]}', json.dumps({"done": [{"name": "../../users/secret.json", "sha256": "x"}]}).encode(),
    json.dumps({"done": [{"name": NAME, "sha256": "0" * 64}]}).encode(),
])
def test_a_confirmation_that_doesnt_fit_moves_nothing(wired_data, sent):
    _handover(wired_data, protocol.DONE, sent)
    assert sorted(p.name for p in (wired_data / "inbox/valid").iterdir()) == [NAME, OTHER]
    assert (wired_data / "users/secret.json").exists()


@needs_wired
def test_a_confirmation_sent_twice_is_answered_the_same(wired_data):
    sent = json.dumps({"done": [{"name": NAME, "sha256": hashlib.sha256(SQLITE).hexdigest()}]}).encode()
    for _ in range(2):
        assert json.loads(_handover(wired_data, protocol.DONE, sent).stdout)["done"] == [NAME]


# ---- the menus ----

@pytest.fixture
def answers(monkeypatch):
    """What the owner types, picks and says yes to, in order."""
    import questionary
    from menu.main_menu.settings import leina_server as menu

    given = []

    class Answer:
        def ask(self):
            return given.pop(0)
    for prompt in ("select", "text"):
        monkeypatch.setattr(questionary, prompt, lambda *args, **kwargs: Answer())
    monkeypatch.setattr(menu, "ask_yes_no", lambda *args, **kwargs: given.pop(0))
    return given


def test_the_menu_sets_the_address_and_refuses_a_bad_one(inbox, answers, capsys):
    from menu.main_menu.settings.leina_server import leina_server_menu

    answers += ["Set the address", "new.example", "20123", "wired", "Set the address", "-x", "22", "wired",
                "Set the address", "new.example", "many", "wired", "Back"]
    leina_server_menu()
    assert ls.load_config() == ls.ServerConfig("new.example", 20123, "wired")
    assert capsys.readouterr().out.count("Not saved") == 2


def test_the_servers_key_is_kept_only_when_the_owner_says_its_the_same(inbox, answers, monkeypatch):
    from menu.main_menu.settings.leina_server import leina_server_menu

    ls.known_hosts_path().unlink()
    monkeypatch.setattr(ls, "offered_server_key", lambda: ("server.example ssh-ed25519 BBBB", "SHA256:abc"))
    answers += ["Accept the server's key", False, "Turn automatic fetching on", "Back"]
    leina_server_menu()
    assert ls.missing_setup() and not ls.automatic()
    answers += ["Accept the server's key", True, "Turn automatic fetching on", "Back"]
    leina_server_menu()
    assert ls.missing_setup() == [] and ls.automatic()


def test_a_failed_check_is_told_and_the_menu_stays(inbox, server, answers, capsys):
    from menu.main_menu.settings.leina_server import leina_server_menu

    server.answer = b""
    answers += ["Check the connection", "Fetch requests now", "Back"]
    leina_server_menu()
    assert capsys.readouterr().out.count("Leina server: the server's answer can't be read") == 2


def test_fetching_in_the_menu_goes_on_to_the_review(inbox, server, monkeypatch):
    from utils.ui import leina_server_fetch as fetch

    resolved = []
    monkeypatch.setattr(fetch, "ask_yes_no", lambda *args, **kwargs: True)
    monkeypatch.setattr(fetch, "resolve_new_requests", resolved.append)
    fetch.fetch_from_leina_server("after")
    assert resolved == ["after"]
    fetch.fetch_from_leina_server("after")  # nothing new: nothing asked
    assert resolved == ["after"]


def test_fetching_is_offered_only_once_set_up(inbox):
    import importlib
    # The package also exports a function of this name
    manage_database = importlib.import_module("menu.main_menu.enter_database.manage_database")

    label = "Fetch requests from the Leina server"
    assert label in manage_database._manage_database_actions()
    ls.known_hosts_path().unlink()
    assert label not in manage_database._manage_database_actions()
