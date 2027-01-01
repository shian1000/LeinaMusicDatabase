"""/review/requests...: Leina Radio's requests settled from MDB Portable - only
MusicDatabase's own server serves them. What its worker does with the queue is
in tests/test_phone_review.py; here the shared core stands in for it."""

import pytest

from contract_helpers import answer_to_a_body_never_sent
from musicdatabase_core.request_review import DONE, IDLE, Store

pytestmark = pytest.mark.requires("review")
LIST = "/review/requests"
ANSWERS = "/review/requests/answers"
CASES = [{"case_id": "found:1", "kind": "found_link", "song": {"shown_as": "Example Artist - Track"}},
         {"case_id": "song:a|b", "kind": "song_request", "request": {"artist": "A", "title": "B"}}]


@pytest.fixture(scope="module")
def owner(server):
    return server.login(server.add_user(permissions=("answer_requests",)))


def _put(server, token, answer_id, case_id, **more):
    return server.call("PUT", f"{ANSWERS}/{answer_id}", token, {"case_id": case_id, "option": "na", **more})


def test_a_token_and_its_own_permission_are_needed(server):
    log_only = server.login(server.add_user(permissions=("view_automation",)))
    for method, path in (("GET", LIST), ("GET", ANSWERS), ("POST", f"{LIST}/refresh"),
                         ("PUT", f"{ANSWERS}/x"), ("DELETE", f"{ANSWERS}/x")):
        assert server.call(method, path).status == 401
        answer = server.call(method, path, log_only)
        assert answer.status == 403
        assert answer.json == {"error": "permission", "permission": "answer_requests"}
    # Refused without reading the body
    assert answer_to_a_body_never_sent(server, "PUT", f"{ANSWERS}/x", {"Authorization": f"Bearer {log_only}"}) == 403


def test_a_list_never_prepared_then_a_prepared_one(server, owner):
    empty = {"prepared_at": None, "new_files_not_checked": 0, "cases": [], "answers": [],
             "worker": {"state": IDLE, "blocked_by": None, "since": None}}
    answer = server.call("GET", LIST, owner)
    assert answer.status == 200 and answer.json == empty
    store = Store(server.inbox)
    assert store.list_wanted(None)
    store.save_list(CASES, 2, [])
    listed = server.call("GET", LIST, owner).json
    assert listed["cases"] == CASES and listed["prepared_at"] and listed["new_files_not_checked"] == 2
    assert "cases" not in server.call("GET", ANSWERS, owner).json
    assert not store.list_wanted([])
    assert server.call("POST", f"{LIST}/refresh", owner).status == 202
    assert server.call("POST", f"{LIST}/refresh", owner, {}).status == 202
    assert store.list_wanted([])


def test_an_answer_is_queued_once_and_one_per_case(server, owner):
    Store(server.inbox).save_list(CASES, 0, [])
    first = _put(server, owner, "one", "found:1", followups=[{"kind": "k", "answer": True}], url="x")
    assert first.status == 202
    state = first.json["answer"]
    assert (state["state"], state["title"], state["kind"], state["params"]) == (
        "waiting", "Example Artist - Track", "found_link", {"url": "x"})
    again = _put(server, owner, "one", "found:1", followups=[{"kind": "k", "answer": True}], url="x")
    assert again.status == 200 and again.json == first.json
    taken = _put(server, owner, "one", "found:1")
    assert taken.status == 409 and taken.json == {"error": "id_taken"}
    other = _put(server, owner, "two", "found:1")
    assert other.status == 409 and other.json == {"error": "already_answered", "answer": state}
    assert [a["answer_id"] for a in server.call("GET", ANSWERS, owner).json["answers"]] == ["one"]


def test_withdrawing_twice_and_too_late(server, owner):
    assert _put(server, owner, "back", "song:a|b").status == 202
    for _ in range(2):
        answer = server.call("DELETE", f"{ANSWERS}/back", owner)
        assert answer.status == 200 and answer.json["answer"]["state"] == "withdrawn"
    assert _put(server, owner, "again", "song:a|b").status == 202  # the case is free again
    store = Store(server.inbox)
    taken = store.take(["again", "back"])
    assert [a["answer_id"] for a in taken] == ["again"]
    late = server.call("DELETE", f"{ANSWERS}/again", owner)
    assert late.status == 409 and late.json["error"] == "too_late" and late.json["answer"]["state"] == "saving"
    store.finish([(taken[0], DONE, {"result": {"status": "added"}})])
    assert _put(server, owner, "again", "song:a|b").json["answer"]["state"] == "done"
    assert "song:a|b" not in [c["case_id"] for c in server.call("GET", LIST, owner).json["cases"]]
    assert server.call("DELETE", f"{ANSWERS}/unknown", owner).status == 404


def test_bad_answers_and_methods(server, owner):
    for body in (["x"], {"case_id": "found:9"}, {"option": "na"}, {"case_id": 1, "option": "na"},
                 {"case_id": "found:9", "option": "skip"}, {"case_id": "found:9", "option": "na", "followups": {}},
                 {"case_id": "found:9", "option": "na", "artist": "\ud800"}):
        assert server.call("PUT", f"{ANSWERS}/bad", owner, body).status == 400, body
    assert server.call("PUT", f"{ANSWERS}/bad", owner, raw=b"{").status == 400
    assert _put(server, owner, "a.b", "found:9").status == 400
    assert _put(server, owner, "x" * 65, "found:9").status == 400
    assert _put(server, owner, "big", "found:9", url="x" * 17000).status == 413
    for method, path, allowed in (("PUT", LIST, "GET"), ("GET", f"{LIST}/refresh", "POST"),
                                  ("GET", f"{ANSWERS}/x", "PUT, DELETE")):
        answer = server.call(method, path, owner)
        assert answer.status == 405 and answer.headers["Allow"] == allowed
