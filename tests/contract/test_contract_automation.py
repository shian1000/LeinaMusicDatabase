"""GET /automation/runs and /automation/entries: what the automation did, for
the owner's MDB Portable - only MusicDatabase's own server serves them. The log
is written with the shared core's writer, as MusicDatabase writes it."""

import pytest

from musicdatabase_core import automation_log

pytestmark = pytest.mark.requires("automation")


def _song(song_id, title):
    return {"id": song_id, "artist": "Example Artist", "title": title}


@pytest.fixture(scope="module")
def log(server):
    """Runs, oldest first: two changes; none; three (one naming song 2, merged
    into 4 since); one still going."""
    path = server.inbox / automation_log.LOG_FILE
    runs = []
    for changes in (2, 0, 3, None):
        run = automation_log.RunLog(path)
        run.start()
        run.part("clean_ups")
        run.add([{"at": "2026-12-03T16:52:40+01:00", "kind": "clean_up", "step": "incomplete_albums",
                  "text": f"Fill incomplete albums: track {n}",
                  "songs": [_song(2 if (changes, n) == (3, 1) else 10 + n, f"Track {n}")]}
                 for n in range(changes or 0)])
        if changes is not None:
            run.end(automation_log.DONE)
        runs.append(run.run["run_id"])
    return runs


@pytest.fixture(scope="module")
def owner(server):
    return server.login(server.add_user(permissions=("view_automation",)))


def test_a_token_and_the_permission_are_needed(server, log, owner):
    assert server.call("GET", "/automation/runs").status == 401
    _, other = server.new_user()
    answer = server.call("GET", "/automation/runs", other)
    assert answer.status == 403
    assert answer.json == {"error": "permission", "permission": "view_automation"}


def test_runs_newest_first_without_empty_ones(server, log, owner):
    answer = server.call("GET", "/automation/runs", owner)
    assert answer.status == 200
    runs = answer.json["runs"]
    assert [r["run_id"] for r in runs] == [log[3], log[2], log[0]]
    assert runs[0]["ended"] is None
    assert runs[1]["ended"] == "done" and runs[1]["changes"] == 3 and runs[1]["parts"] == ["clean_ups"]
    assert answer.json["more"] is False
    everything = server.call("GET", "/automation/runs?empty=1", owner).json["runs"]
    assert [r["run_id"] for r in everything] == log[::-1]


def test_runs_page_with_before(server, log, owner):
    first = server.call("GET", "/automation/runs?limit=1&empty=1", owner).json
    assert [r["run_id"] for r in first["runs"]] == [log[3]] and first["more"] is True
    rest = server.call("GET", f"/automation/runs?before={log[3]}&limit=2&empty=1", owner).json
    assert [r["run_id"] for r in rest["runs"]] == [log[2], log[1]] and rest["more"] is True


def test_one_runs_entries_in_order_with_after(server, log, owner):
    answer = server.call("GET", f"/automation/entries?run_id={log[2]}&limit=2", owner)
    assert answer.status == 200
    entries = answer.json["entries"]
    assert [e["id"] for e in entries] == [f"{log[2]}:1", f"{log[2]}:2"] and answer.json["more"] is True
    assert entries[0]["run_id"] == log[2] and entries[0]["step"] == "incomplete_albums"
    rest = server.call("GET", f"/automation/entries?run_id={log[2]}&after={log[2]}:2", owner).json
    assert [e["id"] for e in rest["entries"]] == [f"{log[2]}:3"] and rest["more"] is False


def test_entries_of_a_song_follow_merges(server, log, owner):
    for song_id in (4, 2):
        entries = server.call("GET", f"/automation/entries?song_id={song_id}", owner).json["entries"]
        assert [e["id"] for e in entries] == [f"{log[2]}:2"]
        assert entries[0]["songs"][0]["id"] == 2  # as written
    assert server.call("GET", "/automation/entries?song_id=6", owner).json == {"entries": [], "more": False}


def test_bad_parameters_and_unknown_runs(server, log, owner):
    assert server.call("GET", "/automation/entries?run_id=nope", owner).status == 404
    for query in ("runs?limit=0", "runs?empty=2", "runs?before=nope", "entries", "entries?song_id=x",
                  f"entries?run_id={log[0]}&song_id=4", f"entries?run_id={log[0]}&after=bad"):
        assert server.call("GET", f"/automation/{query}", owner).status == 400, query


def test_the_log_is_read_only(server, log, owner):
    answer = server.call("PUT", "/automation/runs", owner, payload={})
    assert answer.status == 405
    assert answer.headers["Allow"] == "GET"
