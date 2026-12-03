"""The automation's log, for MDB Portable (the owner's phone app): one record
per run of auto_resolve_requests.py that had something to do, and one entry
per change it made - the same changes auto_report.json gets, with the run,
step, rule and the songs / album / artist each is about. Kept in
<inbox>/automation_log.db (SQLite, never deleted from), written by
MusicDatabase (utils/database/automation_log.py turns its changes into
entries) and read by the sharing server's GET /automation/runs and
/automation/entries (view_automation permission).

The schema is this module's own (PRAGMA user_version), not a migration
track: the file is a log in the inbox, not one of the app's databases.

A run / entry is stored as its JSON as written; the columns beside it are
only what the queries need. Standard library only (the server imports it)."""

import json
import os
import re
import secrets
import sqlite3
import sys
from datetime import datetime

from .file_tools import connect_read_only, now_iso

LOG_FILE = "automation_log.db"
SCHEMA_VERSION = 1
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ENTRY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}:[0-9]{1,9}$")
# GET /automation/runs and /automation/entries: (default, cap) of `limit`
RUNS_LIMIT = (50, 200)
ENTRIES_LIMIT = (500, 2000)
# A run's "ended"
DONE, APP_WAITING, FAILED = "done", "app_waiting", "failed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    seq INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    changes INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    run_seq INTEGER NOT NULL REFERENCES runs(seq),
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_entries_run ON entries (run_seq, seq);
-- The song ids an entry names, as written (the song filter follows merges)
CREATE TABLE IF NOT EXISTS entry_songs (
    entry_seq INTEGER NOT NULL REFERENCES entries(seq),
    song_id INTEGER NOT NULL,
    PRIMARY KEY (song_id, entry_seq)
);
"""


class UnknownId(LookupError):
    """A run or entry id the log doesn't have."""


def new_run_id() -> str:
    """Sortable by time, unique: "20261203T164903-4f2a"."""
    return f"{datetime.now().strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(2)}"


def _open_for_writing(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.executescript(_SCHEMA + f"PRAGMA user_version = {SCHEMA_VERSION};")
    return conn


class RunLog:
    """One run, written as it goes: start() when it starts, part() for each
    part that ran, add() for its changes, end() when it ends. A log that
    can't be written is reported on stderr once and then left alone - the
    automation's changes are saved already, only their log would be missing."""

    def __init__(self, path):
        self.path = path
        self.run = {"run_id": new_run_id(), "started_at": now_iso(), "ended_at": None, "parts": [],
                    "ended": None, "changes": 0}
        self.broken = False

    def _write(self, work) -> None:
        if self.broken:
            return
        try:
            conn = _open_for_writing(self.path)
            try:
                with conn:
                    work(conn)
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            self.broken = True
            print(f"The automation log ({self.path}) can't be written: {exc}", file=sys.stderr)

    def _save_run(self, conn) -> None:
        conn.execute("INSERT INTO runs (run_id, changes, data) VALUES (?, ?, ?) ON CONFLICT (run_id) DO UPDATE "
                     "SET changes = excluded.changes, data = excluded.data",
                     (self.run["run_id"], self.run["changes"], json.dumps(self.run, ensure_ascii=False)))

    def start(self) -> None:
        self._write(self._save_run)

    def part(self, name: str) -> None:
        self.run["parts"].append(name)
        self._write(self._save_run)

    def add(self, entries: list[dict]) -> None:
        """Store `entries` (each a dict: "at", "kind", "text", ... - see the
        handoff for the keys), numbered in this run."""
        if not entries:
            return
        first = self.run["changes"]
        self.run["changes"] += len(entries)

        def work(conn):
            run_seq = conn.execute("SELECT seq FROM runs WHERE run_id = ?", (self.run["run_id"],)).fetchone()
            if run_seq is None:
                self._save_run(conn)
                run_seq = conn.execute("SELECT seq FROM runs WHERE run_id = ?", (self.run["run_id"],)).fetchone()
            for n, entry in enumerate(entries, first + 1):
                entry = {"id": f"{self.run['run_id']}:{n}", "run_id": self.run["run_id"], **entry}
                seq = conn.execute("INSERT INTO entries (id, run_seq, data) VALUES (?, ?, ?)",
                                   (entry["id"], run_seq[0], json.dumps(entry, ensure_ascii=False,
                                                                         default=str))).lastrowid
                ids = {s.get("id") for s in entry.get("songs") or () if isinstance(s, dict)}
                conn.executemany("INSERT OR IGNORE INTO entry_songs (entry_seq, song_id) VALUES (?, ?)",
                                 [(seq, i) for i in ids if isinstance(i, int) and not isinstance(i, bool)])
            self._save_run(conn)

        self._write(work)

    def end(self, ended: str, error: str | None = None, **extra) -> None:
        self.run.update(ended_at=now_iso(), ended=ended, **extra, **({"error": error} if error else {}))
        self._write(self._save_run)


# ---- reading (the sharing server) ----

def _rows(path, sql: str, params: tuple) -> list:
    """sqlite3.Error when the log can't be read; [] when there is none yet."""
    if not os.path.exists(path):
        return []
    conn = connect_read_only(path)
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            return []
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _seq(path, table: str, id_column: str, value: str) -> int:
    rows = _rows(path, f"SELECT seq FROM {table} WHERE {id_column} = ?", (value,))
    if not rows:
        raise UnknownId(value)
    return rows[0][0]


def _page(rows: list, limit: int) -> tuple[list, bool]:
    return [json.loads(data) for (data,) in rows[:limit]], len(rows) > limit


def list_runs(path, before: str | None = None, limit: int = RUNS_LIMIT[0], empty: bool = False) -> tuple[list, bool]:
    """(runs newest first, more). `before`: a run_id (UnknownId if unknown)."""
    below = _seq(path, "runs", "run_id", before) if before else None
    sql = "SELECT data FROM runs WHERE 1"
    params = []
    if below is not None:
        sql += " AND seq < ?"
        params.append(below)
    if not empty:
        # A run still going is listed: its changes may come
        sql += " AND (changes > 0 OR json_extract(data, '$.ended') IS NULL)"
    return _page(_rows(path, sql + " ORDER BY seq DESC LIMIT ?", (*params, limit + 1)), limit)


def run_entries(path, run_id: str, after: str | None = None, limit: int = ENTRIES_LIMIT[0]) -> tuple[list, bool]:
    """(one run's entries oldest first, more). UnknownId for an unknown run
    or `after` entry."""
    run_seq = _seq(path, "runs", "run_id", run_id)
    start = _seq(path, "entries", "id", after) if after else 0
    return _page(_rows(path, "SELECT data FROM entries WHERE run_seq = ? AND seq > ? ORDER BY seq LIMIT ?",
                       (run_seq, start, limit + 1)), limit)


def song_entries(path, song_ids, before: str | None = None, limit: int = ENTRIES_LIMIT[0]) -> tuple[list, bool]:
    """(entries naming any of `song_ids` newest first, more)."""
    ids = sorted(set(song_ids))
    if not ids:
        return [], False
    below = _seq(path, "entries", "id", before) if before else None
    sql = (f"SELECT data FROM entries WHERE seq IN (SELECT entry_seq FROM entry_songs WHERE song_id IN "
           f"({', '.join('?' * len(ids))}))")
    params = list(ids)
    if below is not None:
        sql += " AND seq < ?"
        params.append(below)
    return _page(_rows(path, sql + " ORDER BY seq DESC LIMIT ?", (*params, limit + 1)), limit)


def ids_of_song(song_id: int, moved: dict) -> set:
    """Every id an entry may name `song_id` by: the song's id now (merges
    followed, playlist_sync.follow_song_id_changes()) and every id merged
    into it; a deleted song only by its own."""
    from .playlist_sync import follow_song_id_changes
    now = follow_song_id_changes(song_id, moved)
    if now is None:
        return {song_id}
    return {song_id, now, *(old for old in moved if follow_song_id_changes(old, moved) == now)}
