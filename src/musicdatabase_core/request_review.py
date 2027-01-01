"""Leina Radio's requests settled from MDB Portable (the owner's phone app):
the list of open cases MusicDatabase prepared, the answers the phone queued
and what became of each. Kept in <inbox>/request_review.db (SQLite). The
sharing server reads the list and stores the answers (GET / PUT / DELETE /
POST /review/requests..., answer_requests permission); MusicDatabase's worker
(agent_cli/phone_review.py) prepares the list and applies the answers through
mdcli's functions. The server never opens music.db for this.

The file appears with the first permitted GET: until then the worker has
nothing to do, so nobody without MDB Portable pays for the lookups.

The schema is this module's own (PRAGMA user_version), not a migration
track, as in automation_log.py. Every change is one BEGIN IMMEDIATE
transaction, so taking an answer and withdrawing it exclude each other.
Standard library only (the server imports it)."""

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

from .file_tools import now_iso

REVIEW_FILE = "request_review.db"
# Rewritten by the server whenever the worker has something to do: the
# musicdatabase-inbox.path unit watches it (utils/database/sharing.py)
WAKE_FILE = "request_review.wanted"
SCHEMA_VERSION = 1
ANSWER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_BODY_BYTES = 16 * 1024
FINISHED_KEPT_DAYS = 30
FINISHED_SENT = 200

WAITING, SAVING, DONE, QUESTION, ERROR, GONE, WITHDRAWN = (
    "waiting", "saving", "done", "question", "error", "gone", "withdrawn")
IDLE, PREPARING, BLOCKED = "idle", "preparing", "blocked"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    seq INTEGER PRIMARY KEY,
    answer_id TEXT NOT NULL UNIQUE,
    case_id TEXT NOT NULL,
    body TEXT NOT NULL,
    state TEXT NOT NULL,
    finished_at TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_answers_state ON answers (state);
CREATE TABLE IF NOT EXISTS facts (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
# A case's kind by its id, for an answer whose case isn't in the list
_KINDS = {"dead": "dead_link", "found": "found_link", "field": "field_correction", "song": "song_request",
          "album": "album_request", "deleted": "deleted_song_request"}


class Refused(Exception):
    """An answer or withdrawal that can't be taken: `error` for the phone,
    `answer` the state in its way (None = none)."""

    def __init__(self, error: str, answer: dict | None = None):
        super().__init__(error)
        self.error, self.answer = error, answer


def answer_problem(answer_id: str, body) -> str | None:
    """What is wrong with an answer's shape (-> 400), else None."""
    if not ANSWER_ID_RE.fullmatch(answer_id):
        return "answer id: 1-64 characters A-Z a-z 0-9 _ -"
    if not isinstance(body, dict):
        return "expected a JSON object"
    if any(not isinstance(body.get(key), str) or not body[key] for key in ("case_id", "option")):
        return "case_id and option are needed"
    if body["option"] == "skip":
        return "a skipped case isn't sent"
    followups = body.get("followups", [])
    if not isinstance(followups, list) or any(not isinstance(f, dict) or "answer" not in f for f in followups):
        return "followups: a list of objects with an answer"
    try:
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:  # half a surrogate pair: no text SQLite can store
        return "text that isn't valid Unicode"
    return None


def case_title(case: dict | None, case_id: str) -> str:
    """A line saying what the case is about."""
    case = case or {}
    song, request = case.get("song") or {}, case.get("request") or {}
    if song.get("shown_as"):
        return song["shown_as"]
    parts = [str(request[key]) for key in ("artist", "title", "album") if request.get(key)][:2]
    return " - ".join(parts) or case_id


class Store:
    """One request_review.db; every method opens it anew (the server answers
    in threads). sqlite3.Error / OSError when it can't be used."""

    def __init__(self, inbox_dir):
        self.path = os.path.join(str(inbox_dir), REVIEW_FILE)
        self.wake_path = os.path.join(str(inbox_dir), WAKE_FILE)

    def exists(self) -> bool:
        return os.path.exists(self.path)

    @contextmanager
    def _change(self):
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                for statement in filter(str.strip, _SCHEMA.split(";")):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @staticmethod
    def _fact(conn, name: str, default=None):
        row = conn.execute("SELECT value FROM facts WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def _set_fact(conn, name: str, value) -> None:
        conn.execute("INSERT INTO facts (name, value) VALUES (?, ?) ON CONFLICT (name) DO UPDATE "
                     "SET value = excluded.value", (name, json.dumps(value, ensure_ascii=False, default=str)))

    @staticmethod
    def _set_state(conn, data: dict, state: str, **changes) -> dict:
        data = {**data, **changes, "state": state,
                "finished_at": None if state in (WAITING, SAVING) else now_iso()}
        conn.execute("UPDATE answers SET state = ?, finished_at = ?, data = ? WHERE answer_id = ?",
                     (state, data["finished_at"], json.dumps(data, ensure_ascii=False, default=str),
                      data["answer_id"]))
        return data

    def _wake(self) -> None:
        with open(self.wake_path, "w", encoding="utf-8") as file:
            file.write(now_iso() + "\n")

    # ---- the server ----

    def snapshot(self, cases: bool = True) -> dict:
        """What GET answers. The first one creates the file and asks the
        worker for the list."""
        first = not self.exists()
        with self._change() as conn:
            listed = self._fact(conn, "list", {})
            since = (datetime.now().astimezone() - timedelta(days=FINISHED_KEPT_DAYS)).timestamp()
            rows = [json.loads(data) for (data,) in conn.execute("SELECT data FROM answers ORDER BY seq DESC")]
            open_ones = [a for a in rows if a["finished_at"] is None]
            finished = [a for a in rows if a["finished_at"] is not None
                        and datetime.fromisoformat(a["finished_at"]).timestamp() >= since]
            kept = {a["answer_id"] for a in open_ones + finished[:max(0, FINISHED_SENT - len(open_ones))]}
            result = {"prepared_at": listed.get("prepared_at"),
                      "new_files_not_checked": listed.get("new_files_not_checked", 0),
                      **({"cases": listed.get("cases", [])} if cases else {}),
                      "answers": [a for a in rows if a["answer_id"] in kept],
                      "worker": self._fact(conn, "worker", {"state": IDLE, "blocked_by": None, "since": None})}
        if first:
            self._wake()
        return result

    def queue(self, answer_id: str, body: dict) -> tuple[dict, bool]:
        """(the answer's state, newly queued). Refused: "id_taken",
        "already_answered". `body` passed answer_problem()."""
        text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        with self._change() as conn:
            known = conn.execute("SELECT body, data FROM answers WHERE answer_id = ?", (answer_id,)).fetchone()
            if known is not None:
                if known[0] != text:
                    raise Refused("id_taken")
                return json.loads(known[1]), False
            other = conn.execute("SELECT data FROM answers WHERE case_id = ? AND state IN (?, ?)",
                                 (body["case_id"], WAITING, SAVING)).fetchone()
            if other is not None:
                raise Refused("already_answered", json.loads(other[0]))
            case = next((c for c in self._fact(conn, "list", {}).get("cases", [])
                         if c.get("case_id") == body["case_id"]), None)
            data = {"answer_id": answer_id, "case_id": body["case_id"],
                    "kind": (case or {}).get("kind") or _KINDS.get(body["case_id"].split(":")[0]),
                    "option": body["option"],
                    "params": {k: v for k, v in body.items() if k not in ("case_id", "option", "followups")},
                    "followups": body.get("followups", []), "title": case_title(case, body["case_id"]),
                    "state": WAITING, "sent_at": now_iso(), "finished_at": None, "result": None,
                    "questions": [], "error": None, "code": None}
            conn.execute("INSERT INTO answers (answer_id, case_id, body, state, data) VALUES (?, ?, ?, ?, ?)",
                         (answer_id, body["case_id"], text, WAITING, json.dumps(data, ensure_ascii=False)))
        self._wake()
        return data, True

    def withdraw(self, answer_id: str) -> dict | None:
        """The withdrawn answer's state, None for an unknown id. Refused
        "too_late" once the worker has taken it."""
        with self._change() as conn:
            row = conn.execute("SELECT data FROM answers WHERE answer_id = ?", (answer_id,)).fetchone()
            if row is None:
                return None
            data = json.loads(row[0])
            if data["state"] == WITHDRAWN:
                return data
            if data["state"] != WAITING:
                raise Refused("too_late", data)
            return self._set_state(conn, data, WITHDRAWN)

    def ask_refresh(self, wake: bool = True) -> None:
        """`wake` False: the worker itself asks."""
        with self._change() as conn:
            self._set_fact(conn, "refresh", True)
        if wake:
            self._wake()

    # ---- the worker ----

    def set_worker(self, state: str, blocked_by: str | None = None) -> None:
        with self._change() as conn:
            now = self._fact(conn, "worker", {})
            if (now.get("state"), now.get("blocked_by")) != (state, blocked_by):
                self._set_fact(conn, "worker", {"state": state, "blocked_by": blocked_by, "since": now_iso()})

    def recover(self) -> None:
        """Answers a worker died with go back to waiting."""
        with self._change() as conn:
            for (data,) in conn.execute("SELECT data FROM answers WHERE state = ?", (SAVING,)).fetchall():
                self._set_state(conn, json.loads(data), WAITING)

    def waiting(self) -> list[dict]:
        """Oldest first."""
        with self._change() as conn:
            return [json.loads(data) for (data,) in
                    conn.execute("SELECT data FROM answers WHERE state = ? ORDER BY seq", (WAITING,))]

    def take(self, answer_ids) -> list[dict]:
        """Those of them still waiting, now saving."""
        with self._change() as conn:
            taken = []
            for answer_id in answer_ids:
                row = conn.execute("SELECT data FROM answers WHERE answer_id = ? AND state = ?",
                                   (answer_id, WAITING)).fetchone()
                if row is not None:
                    taken.append(self._set_state(conn, json.loads(row[0]), SAVING))
            return taken

    def put_back(self, answers: list[dict]) -> None:
        with self._change() as conn:
            for data in answers:
                self._set_state(conn, data, WAITING)

    def finish(self, outcomes: list[tuple[dict, str, dict]]) -> None:
        """(answer, state, its "result" / "questions" / "error" / "code") of
        each. A settled case leaves the list, so it needn't be prepared anew."""
        with self._change() as conn:
            for data, state, changes in outcomes:
                self._set_state(conn, data, state, **changes)
            settled = {data["case_id"] for data, state, _ in outcomes if state in (DONE, GONE)}
            listed = self._fact(conn, "list")
            if listed and settled:
                listed["cases"] = [c for c in listed["cases"] if c.get("case_id") not in settled]
                self._set_fact(conn, "list", listed)

    def save_list(self, cases: list[dict], new_files_not_checked: int, files) -> None:
        """`files`: the state of review/ it was made from (list_files())."""
        with self._change() as conn:
            self._set_fact(conn, "list", {"prepared_at": now_iso(), "cases": cases,
                                          "new_files_not_checked": new_files_not_checked})
            self._set_fact(conn, "files", files)
            self._set_fact(conn, "refresh", False)

    def set_files(self, files) -> None:
        """review/ changed by the phone's own answers: the list still fits."""
        with self._change() as conn:
            self._set_fact(conn, "files", files)

    def list_wanted(self, files) -> bool:
        """Never prepared, asked for, or made from another review/."""
        with self._change() as conn:
            return (self._fact(conn, "list") is None or bool(self._fact(conn, "refresh"))
                    or self._fact(conn, "files") != files)
