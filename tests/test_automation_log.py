"""The automation log for MDB Portable (utils/database/automation_log.py,
musicdatabase_core/automation_log.py): how a run ends, what an entry holds,
and that auto_report.json stays as it was. The endpoints reading it:
tests/contract/test_contract_automation.py. Temp folders only."""

import pytest

from musicdatabase_core import automation_log as core
from utils.common import automation_settings, decision_log
from utils.database import automation_log, inbox_requests
from utils.database.datatables import Album, Artist, Song
from utils.ui import prompts


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox_requests, "INBOX_DIR", tmp_path)
    monkeypatch.setattr("utils.database.app_lock.app_waiting", lambda: False)
    return tmp_path


def _runs(inbox):
    return core.list_runs(inbox / core.LOG_FILE, empty=True)[0]


def test_a_run_with_changes_and_one_without(inbox):
    with automation_log.logged_run() as log:
        log.part("requests")
        log.add([{"at": "now", "kind": "song_request", "text": "A - B: added"}])
    with automation_log.logged_run() as log:
        log.part("lookups")
    newest, oldest = _runs(inbox)
    assert oldest["ended"] == "done" and oldest["changes"] == 1 and oldest["parts"] == ["requests"]
    assert oldest["ended_at"] and newest["changes"] == 0
    assert core.list_runs(inbox / core.LOG_FILE)[0] == [oldest]  # the empty one left out
    entries, more = core.run_entries(inbox / core.LOG_FILE, oldest["run_id"])
    assert entries == [{"id": f"{oldest['run_id']}:1", "run_id": oldest["run_id"], "at": "now",
                        "kind": "song_request", "text": "A - B: added"}] and not more


def test_a_failed_run_and_one_the_app_stopped(inbox, monkeypatch):
    with pytest.raises(RuntimeError), automation_log.logged_run():
        raise RuntimeError("drive gone")
    monkeypatch.setattr("utils.database.app_lock.app_waiting", lambda: True)
    with automation_log.logged_run():
        pass
    stopped, failed = _runs(inbox)
    assert failed["ended"] == "failed" and failed["error"] == "RuntimeError: drive gone"
    assert stopped["ended"] == "app_waiting"


def test_nothing_is_written_without_an_inbox(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox_requests, "INBOX_DIR", None)
    monkeypatch.setattr("utils.database.app_lock.app_waiting", lambda: False)
    with automation_log.logged_run() as log:
        log.add([{"text": "x"}])
    assert not list(tmp_path.iterdir())


def _song():
    artist = Artist(id=7, name="Example Artist")
    album = Album(id=3, title="Example Album", artist=artist, artist_id=7)
    return Song(id=12, title="First Track", artist=artist, artist_id=7, album_entry=album, album_id=3)


def test_an_item_taken_by_a_rule_becomes_an_entry_naming_its_song_album_and_rule(monkeypatch):
    song = _song()
    monkeypatch.setattr(automation_settings, "_config", lambda: {"rules": {}, "user_rules": [
        {"name": "Wszystkie utwory albumu", "question": "album_tracks",
         "conditions": [{"fact": "new_song", "op": "is", "value": True}]}]})
    with prompts.unattended() as taken, decision_log.step("Fill incomplete albums"):
        prompts.tick_items("?", [(object(), song)], lambda item: "track 1", checked=True, rule="album_tracks",
                           facts=lambda item: {"new_song": True})
    automation_log.settle(taken)
    entry, = automation_log.step_entries(taken, "now")
    assert entry == {
        "at": "now", "kind": "clean_up", "step": "incomplete_albums", "step_label": "Fill incomplete albums",
        "text": "Fill incomplete albums: track 1  [rule: Wszystkie utwory albumu]",
        "rule": "album_tracks", "rule_label": "Wszystkie utwory albumu", "rule_owner": True,
        "album": {"id": 3, "title": "Example Album", "artist": "Example Artist"},
        "artist": {"id": 7, "name": "Example Artist"},
        "songs": [{"id": 12, "artist": "Example Artist", "title": "First Track"}],
        "facts": {"new_song": True}}
    assert taken == [("Fill incomplete albums", "track 1  [rule: Wszystkie utwory albumu]")]


def test_a_request_change_keeps_its_log_out_of_auto_report(inbox, monkeypatch):
    song = _song()
    session = type("S", (), {"get": lambda self, model, key: song})()
    change = {"at": "now", "kind": "found_link", "song_id": 12, "text": "Example Artist - First Track: YouTube link",
              "files": ["r.db"], "log": automation_log.rule_fields("found_link_same_video", None)}
    entry, = automation_log.request_entries(session, [change])
    assert entry["step"] == "requests" and entry["rule"] == "found_link_same_video" and not entry["rule_owner"]
    assert entry["rule_label"].startswith("Requests - song without a link")
    assert entry["songs"] == [{"id": 12, "artist": "Example Artist", "title": "First Track"}]
    inbox_requests.add_auto_report([change])
    assert inbox_requests.auto_report() == [{"at": "now", "kind": "found_link", "song_id": 12, "files": ["r.db"],
                                             "text": "Example Artist - First Track: YouTube link", "shown": False}]


def test_a_song_is_found_by_every_id_it_had():
    moved = {2: 4, 4: 9, 5: None}
    assert core.ids_of_song(9, moved) == {2, 4, 9}
    assert core.ids_of_song(2, moved) == {2, 4, 9}
    assert core.ids_of_song(5, moved) == {5}
