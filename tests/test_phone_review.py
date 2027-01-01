"""The worker behind MDB Portable's request review (agent_cli/phone_review.py):
answers queued as the sharing server queues them, applied to temp databases."""

import fcntl
from types import SimpleNamespace

import pytest

from agent_cli import phone_review as worker
from agent_cli import request_review as rr
from musicdatabase_core.request_review import Refused, Store
from test_agent_cli import _folder, _request, env  # noqa: F401 - the fixture
from utils.database import app_lock
from utils.database.datatables import Song
from utils.discoveries import import_engine as ie
from utils.ui import prompts
from utils.youtube import manage_youtube_playlists as yt


@pytest.fixture
def phone(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(yt, "videos_exist_via_api", lambda ids, streams=None, details=None: (
        details.update({v: {"title": f"Video {v}", "channel": "Example", "description": "d" * 900,
                            "duration_s": 215} for v in ids}) if details is not None else None) or dict.fromkeys(ids, True))
    monkeypatch.setattr(worker, "_share", lambda: None)
    store = Store(env["inbox"])
    env["store"] = store

    def send(answer_id, case_id, option, **more):
        store.queue(answer_id, {"case_id": case_id, "option": option, **more})
    env["send"] = send
    env["states"] = lambda: {a["answer_id"]: a for a in store.snapshot()["answers"]}
    return env


def _asking_import(entries):
    if prompts.ask_yes_no("Use the song already there?", rule="import_existing_song", about=entries[0].title):
        entries[0].song_id = 950
        return ie.ImportResult([SimpleNamespace(id=950)], {})
    return ie.ImportResult([], {})


def test_nothing_happens_until_a_phone_asked(phone):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")])
    worker.process()
    assert not phone["store"].exists()


def test_the_list_is_prepared_with_what_tells_recordings_apart(phone):
    _request(phone["inbox"], dead=[(4601, "Chromatic", "dead0", "newvideo001")], songs=[("Cory Wong", "Golden")])
    phone["store"].snapshot()
    worker.process(prepare=False)
    assert phone["store"].snapshot()["prepared_at"] is None
    worker.process()
    listed = phone["store"].snapshot()
    cases = {c["kind"]: c for c in listed["cases"]}
    link = cases["dead_link"]
    assert link["videos"][0]["youtube"]["duration_s"] == 215
    assert len(link["videos"][0]["youtube"]["description"]) == rr.DESCRIPTION_SHOWN
    assert link["dead_video"]["video_id"] == "dead0"
    assert link["song"]["year"] == 2023 and "duration_s" in link["song"]
    assert cases["song_request"]["request"]["videos"] == []
    assert listed["worker"]["state"] == "idle"


def test_a_correction_names_its_target(phone):
    _request(phone["inbox"], fields=[(4603, "artist_id", 11, "Elise Trouw")])
    phone["store"].snapshot()
    worker.process()
    options = {o["key"]: o for o in phone["store"].snapshot()["cases"][0]["options"]}
    assert options["move_to_artist:10"]["target"] == {"id": 10, "name": "Elise Trouw", "songs": 2}


def test_a_batch_ends_done_error_and_gone(phone):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")], songs=[("Cory Wong", "Golden")])
    phone["store"].snapshot()
    worker.process()
    phone["send"]("a", "found:4602", "use:newvideo001")
    phone["send"]("b", "song:cory wong|golden", "no_such_option")
    phone["send"]("c", "found:9999", "na")
    worker.process()
    states = phone["states"]()
    assert {k: v["state"] for k, v in states.items()} == {"a": "done", "b": "error", "c": "gone"}
    assert states["b"]["code"] == "unknown_option"
    assert phone["factory"]().get(Song, 4602).youtube_video_id == "newvideo001"
    assert [c["case_id"] for c in phone["store"].snapshot()["cases"]] == ["song:cory wong|golden"]


def test_a_question_is_answered_in_a_second_round_by_its_case_only(phone, monkeypatch):
    monkeypatch.setattr(ie, "run_import_batch", _asking_import)
    _request(phone["inbox"], songs=[("Cory Wong", "Golden"), ("Cory Wong", "Lunchtime")])
    phone["store"].snapshot()
    phone["send"]("a", "song:cory wong|golden", "add")
    phone["send"]("b", "song:cory wong|lunchtime", "add")
    worker.process()
    states = phone["states"]()
    assert [states[k]["state"] for k in "ab"] == ["question", "question"]
    assert [q["about"] for q in states["a"]["questions"]] == ["Golden"]
    phone["send"]("a2", "song:cory wong|golden", "add",
                  followups=[{"kind": "import_existing_song", "answer": True}])
    phone["send"]("b2", "song:cory wong|lunchtime", "add")
    worker.process()
    states = phone["states"]()
    assert (states["a2"]["state"], states["b2"]["state"]) == ("done", "question")
    assert states["a2"]["result"]["song_id"] == 950


def test_a_held_lock_leaves_the_answers_waiting(phone):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")])
    phone["send"]("a", "found:4602", "use:newvideo001")
    for kind, blocked_by in ((fcntl.LOCK_SH, "app"), (fcntl.LOCK_EX, "other")):
        with open(app_lock.LOCK_FILE, "a") as holder:
            fcntl.flock(holder, kind)
            worker.process()
        shown = phone["store"].snapshot()
        assert shown["answers"][0]["state"] == "waiting"
        assert (shown["worker"]["state"], shown["worker"]["blocked_by"]) == ("blocked", blocked_by)
    worker.process()
    assert phone["states"]()["a"]["state"] == "done"
    assert _folder(phone, "review") == []


def test_a_lock_taken_in_between_puts_the_answer_back(phone, monkeypatch):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")])
    phone["send"]("a", "found:4602", "use:newvideo001")

    def locked(*args, **kwargs):
        raise rr.CliError("busy", code="locked")
    monkeypatch.setattr(rr, "apply_answers", locked)
    worker.process()
    assert phone["states"]()["a"]["state"] == "waiting"
    assert phone["store"].snapshot()["worker"]["state"] == "blocked"


def test_what_a_dead_worker_had_is_applied_again(phone):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")])
    phone["send"]("a", "found:4602", "use:newvideo001")
    phone["store"].take(["a"])
    with pytest.raises(Refused):
        phone["store"].withdraw("a")
    worker.process()
    assert phone["states"]()["a"]["state"] == "done"


def test_one_failing_answer_does_not_take_the_others_along(phone, monkeypatch):
    _request(phone["inbox"], found=[(4602, "Losing Sleep", "newvideo001")])
    phone["send"]("a", "found:4602", "use:newvideo001")
    phone["send"]("b", "found:1", "na")
    real = rr.apply_answers

    def apply(data, fill_missing=None):
        if any(a["case_id"] == "found:1" for a in data["answers"]):
            raise RuntimeError("broken")
        return real(data, fill_missing)
    monkeypatch.setattr(rr, "apply_answers", apply)
    worker.process()
    states = phone["states"]()
    assert (states["a"]["state"], states["b"]["state"], states["b"]["code"]) == ("done", "error", "failed")


def test_the_automation_makes_way_for_the_first_list(phone):
    with worker.automation_running(), prompts.unattended():
        assert not prompts.stop_requested()
        phone["store"].snapshot()
        assert prompts.stop_requested()
        shown = phone["store"].snapshot()["worker"]
        assert (shown["state"], shown["blocked_by"]) == ("blocked", "automation")
    with worker.automation_running(), prompts.unattended():
        assert not prompts.stop_requested()  # still not prepared, but asked for before this run


def test_the_automations_own_pass_is_said_and_cleared(phone):
    phone["store"].snapshot()
    with worker.automation_running():
        shown = phone["store"].snapshot()["worker"]
        assert (shown["state"], shown["blocked_by"]) == ("blocked", "automation")
        with prompts.unattended():
            assert not prompts.stop_requested()
            phone["send"]("a", "found:4602", "na")
            assert prompts.stop_requested()  # its loops end after the song they're on
        assert not prompts.stop_requested()
    with prompts.unattended():
        assert not prompts.stop_requested()  # an answer being applied isn't stopped by the next
    assert phone["store"].snapshot()["worker"]["state"] == "idle"
