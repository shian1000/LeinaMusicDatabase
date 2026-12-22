"""
checks.db: which clean-up or lookup step is done with which song, artist or
album (constants.DONE_CHECK_LABELS), so that step never looks at it again -
whether "Run all", a menu or the automation runs it. A step marks what it
looked at once nothing about it waits for an answer: nothing to propose, a
lookup that found something or nothing, a proposal the owner (or a rule)
answered. A proposal nobody answered (unattended) stays unmarked.

- Marks and forgets wait on the music.db session they're given (the global
  one by default) and reach checks.db only when it commits; a rollback drops
  them, so a step stopped half way marks nothing it didn't save.
- A song whose title or main artist changes, an artist renamed (and its
  songs; its other names alone: only the artist), an album retitled lose
  every mark at that commit (a song's album text: the album steps' marks) - the steps look
  at the new name. The step making the change marks after it, so its own
  mark stays. New and deleted artists and albums lose theirs too: SQLite may
  hand their ids out again (songs' never are - song_references.py).
- forget_when_changed(): a step whose marks hold only while what it compares
  against stays the same (Name cleanup's switches, the showcase word list,
  Find versions' words).
- Song actions -> "Remove check protection" forgets every step of the songs.
- ask_later(): a question about an item that the owner left unanswered ("no",
  empty, unticked, cancelled, or the automation with no rule taking it) waits
  in pending_questions for Manage database -> "Pending questions"
  (utils/ui/pending_review.py). Its step skips it like a done item
  (done_ids()); answering or dismissing it there marks it done (settle()).
  Saved at the commit like the marks; forgetting an item's marks drops its
  questions too (a renamed song is asked about as it's named now).

Its own file, not tag.db: Leina Radio downloads tag.db and music.db whole,
and this holds a row per song and step. Created on first use, with tag.db's
old markers and the data/*.json "remembered" lists moved in
(import_old_marks()).
"""

import hashlib
import json
import sqlite3
import weakref
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import event, inspect, select

from config.constants import (
    ALBUM_TRACKS_CHECKED_FILE,
    ARTIST_SPLIT_IGNORE_FILE,
    AUTOMATION_MISSES_FILE,
    DONE_CHECK_ALBUM,
    DONE_CHECK_ARTIST,
    DONE_CHECK_SONG,
    FULL_ALBUM_IGNORE_FILE,
    SHOWCASE_IGNORE_FILE,
    SONG_DUPLICATE_IGNORE_FILE,
    SONGLESS_ARTIST_IGNORE_FILE,
    SWAPPED_SONG_IGNORE_FILE,
)
from utils.common.debug import flog, mlog
from utils.common.json_file import read_json
from utils.database.backup import DB_FILES
from utils.database.datatables import Album, Artist, Song
from utils.database.migrations import CHECKS_TRACK, initialize_db

CHECKS_DB_PATH = DB_FILES[CHECKS_TRACK]
_PENDING_KEY = "done_checks"
_LISTENING_KEY = "done_checks_listening"
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _session(session):
    """`session`, else the global music.db session, else None (written at once)."""
    if session is not None:
        return session
    from utils.database.database_sessions import get_global_database_sessions
    sessions = get_global_database_sessions()
    return sessions[0] if sessions else None


def _pending(session) -> dict:
    return session.info.setdefault(_PENDING_KEY, {"renamed": [], "ops": []})


def _connect(create: bool = True) -> sqlite3.Connection | None:
    """checks.db, created (with the old marks moved in) when missing and its
    folder exists; None when it can't be."""
    path = Path(CHECKS_DB_PATH)
    if not path.exists():
        if not create or not path.parent.is_dir():
            return None
        initialize_db(path, CHECKS_TRACK, path.name)
        mlog(f"Created {path}")
        conn = sqlite3.connect(str(path), timeout=30)
        try:
            import_old_marks(conn)
        except Exception as exc:
            flog(f"done_checks: moving the old marks into {path.name} failed: {exc!r}")
        return conn
    return sqlite3.connect(str(path), timeout=30)


# A pending question holding the item `?` (its ids are a JSON list)
_HOLDS_ITEM = "EXISTS (SELECT 1 FROM json_each(item_ids) WHERE value = ?)"


def _apply(conn, op) -> None:
    what, step, kind, ids, *rest = op
    now = datetime.now(timezone.utc).strftime(_TIME_FORMAT)
    if what == "mark":
        conn.executemany("INSERT OR REPLACE INTO done_checks (step, kind, item_id, done_at) VALUES (?, ?, ?, ?)",
                         [(step, kind, item_id, now) for item_id in ids])
        return
    if what == "forget" and step is None:
        conn.executemany("DELETE FROM done_checks WHERE kind = ? AND item_id = ?", [(kind, i) for i in ids])
    elif what == "forget":
        conn.executemany("DELETE FROM done_checks WHERE step = ? AND kind = ? AND item_id = ?",
                         [(step, kind, i) for i in ids])
    # The questions apart: a checks.db the app hasn't migrated yet (the
    # automation started first) has no table for them - the marks still go in
    try:
        if what == "forget":
            conn.executemany(f"DELETE FROM pending_questions WHERE kind = ? AND {_HOLDS_ITEM}"
                             + ("" if step is None else " AND step = ?"),
                             [(kind, i, *(() if step is None else (step,))) for i in ids])
        elif what == "ask":
            q = rest[0]
            # Asked again about the same items: the newer question, keeping
            # what an older one proposed when this one proposes nothing
            conn.execute("INSERT INTO pending_questions (step, kind, item_ids, label, question, saves, proposals, "
                         "typed, facts, rule, asked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                         "ON CONFLICT (step, kind, item_ids) DO UPDATE SET label = excluded.label, "
                         "question = excluded.question, saves = excluded.saves, typed = excluded.typed, "
                         "proposals = CASE WHEN excluded.proposals = '[]' THEN proposals ELSE excluded.proposals END, "
                         "facts = COALESCE(excluded.facts, facts), rule = COALESCE(excluded.rule, rule), "
                         "asked_at = excluded.asked_at",
                         (step, kind, json.dumps(ids), q.label, q.question, q.saves,
                          json.dumps([list(p) for p in q.proposals], ensure_ascii=False, default=str),
                          int(q.typed), json.dumps(q.facts, ensure_ascii=False, default=str) if q.facts else None,
                          q.rule, now))
        elif what == "settle":
            conn.execute("DELETE FROM pending_questions WHERE step = ? AND kind = ? AND item_ids = ?",
                         (step, kind, json.dumps(ids)))
    except sqlite3.OperationalError as exc:
        flog(f"done_checks: pending questions not saved ({what} {step}): {exc!r}")


def _write(ops: list) -> None:
    if not ops:
        return
    try:
        conn = _connect()
        if conn is None:
            flog(f"done_checks: {CHECKS_DB_PATH} can't be created, {len(ops)} change(s) not saved")
            return
        try:
            with conn:
                for op in ops:
                    _apply(conn, op)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        flog(f"done_checks: saving {len(ops)} change(s) failed: {exc!r}")


def _queue(op, session) -> None:
    if not op[3]:
        return
    session = _session(session)
    if session is None:
        _write([op])
        return
    # Also for a session whose factory isn't registered (a test's): a second
    # call of a registered one finds nothing left to save. Flagged in its info,
    # not event.contains(): that goes by id(), and a new session at a collected
    # one's address looked registered (see _registered_factories)
    if not session.info.get(_LISTENING_KEY):
        event.listen(session, "after_commit", _after_commit)
        event.listen(session, "after_rollback", _after_rollback)
        session.info[_LISTENING_KEY] = True
    _pending(session)["ops"].append(op)


def mark_done(step: str, ids, kind: str = DONE_CHECK_SONG, session=None) -> None:
    """`step` is done with the items `ids` (song / artist / album ids), saved
    when `session` (default the global music.db one) commits."""
    _queue(("mark", step, kind, sorted({i for i in ids if i is not None})), session)


def mark_nothing_to_ask(step: str, session, checked: set[int], asked: set[int], *conditions) -> None:
    """`step` looked at the whole catalog (music `session`, only the songs
    meeting `conditions`): the songs it has no question about are done. `asked`:
    those it asks about now; `checked`: done already (done_ids())."""
    mark_done(step, {i for (i,) in session.query(Song.id).filter(*conditions)} - checked - asked)


def forget(ids, kind: str = DONE_CHECK_SONG, step: str | None = None, session=None) -> None:
    """The marks of `ids` - of `step`, or every step - gone at the commit."""
    _queue(("forget", step, kind, sorted({i for i in ids if i is not None})), session)


def done_ids(step: str, kind: str = DONE_CHECK_SONG, session=None) -> set[int]:
    """The ids `step` is done with or has a pending question about (it
    doesn't look at them again), those waiting for a commit included."""
    done = set()
    conn = _connect(create=False)
    if conn is not None:
        try:
            done = {i for (i,) in conn.execute(
                "SELECT item_id FROM done_checks WHERE step = ? AND kind = ?", (step, kind))}
            done |= {i for question in _read_questions(conn, step, kind) for i in question.ids}
        except sqlite3.Error as exc:
            flog(f"done_checks: reading {step} failed: {exc!r}")
        finally:
            conn.close()
    session = _session(session)
    pending = session.info.get(_PENDING_KEY) if session is not None else None
    for what, op_step, op_kind, ids, *_ in (pending or {}).get("ops", []):
        if op_kind != kind or op_step not in (step, None) or what == "settle":
            continue
        if what in ("mark", "ask"):
            done |= set(ids)
        else:
            done -= set(ids)
    return done


# --------------------
# Questions waiting for the owner
# --------------------

@dataclass
class Question:
    """A question `step` asked about the items `ids` (of `kind`) that nobody
    answered. `saves`: how an answer is saved (utils/ui/pending_review.SAVES),
    None = the step asks it again at its next run. `proposals`: [(label,
    value)] the step offered; `typed`: a value may be typed instead."""
    step: str
    ids: list
    label: str
    question: str
    kind: str = DONE_CHECK_SONG
    saves: str | None = None
    proposals: list = field(default_factory=list)
    typed: bool = False
    facts: dict | None = None
    rule: str | None = None  # the AUTOMATION_QUESTIONS key it was asked under
    id: int | None = None  # its row, once stored
    asked_at: str | None = None


def _ids(ids) -> list[int]:
    return sorted({i for i in ids if i is not None})


def ask_later(questions, session=None) -> None:
    """Keep these Questions for the owner, saved when `session` (default
    the global music.db one) commits; one already kept about the same items
    is replaced."""
    for question in questions or ():
        if question is not None:
            _queue(("ask", question.step, question.kind, _ids(question.ids), question), session)


def settle(question: Question, session=None) -> None:
    """The question answered or dismissed: gone, and its items marked done
    by its step, at the commit."""
    _queue(("settle", question.step, question.kind, _ids(question.ids)), session)
    mark_done(question.step, question.ids, question.kind, session)


def _read_questions(conn, step=None, kind=None) -> list[Question]:
    try:
        rows = conn.execute("SELECT id, step, kind, item_ids, label, question, saves, proposals, typed, facts, "
                            "asked_at, rule FROM pending_questions WHERE (? IS NULL OR step = ?) AND (? IS NULL OR kind = ?) "
                            "ORDER BY id", (step, step, kind, kind)).fetchall()
    except sqlite3.OperationalError:  # not migrated yet: none
        return []
    return [Question(step=row[1], kind=row[2], ids=json.loads(row[3]), label=row[4], question=row[5], saves=row[6],
                     proposals=[tuple(p) for p in json.loads(row[7] or "[]")], typed=bool(row[8]),
                     facts=json.loads(row[9]) if row[9] else None, id=row[0], asked_at=row[10], rule=row[11])
            for row in rows]


def pending_questions(step: str | None = None) -> list[Question]:
    """The questions waiting for the owner (of `step`), oldest first."""
    conn = _connect(create=False)
    if conn is None:
        return []
    try:
        return _read_questions(conn, step)
    except sqlite3.Error as exc:
        flog(f"done_checks: reading the pending questions failed: {exc!r}")
        return []
    finally:
        conn.close()


def _forget_whole_step(conn, step: str) -> None:
    conn.execute("DELETE FROM done_checks WHERE step = ?", (step,))
    try:
        conn.execute("DELETE FROM pending_questions WHERE step = ?", (step,))
    except sqlite3.OperationalError:
        pass  # not migrated yet: none


def forget_step(step: str) -> None:
    """Every mark and pending question of `step`, at once (the projects'
    dictionary changed)."""
    try:
        conn = _connect(create=False)
        if conn is not None:
            with conn:
                _forget_whole_step(conn, step)
            conn.close()
    except sqlite3.Error as exc:
        flog(f"done_checks: forgetting {step} failed: {exc!r}")


def fingerprint(*parts) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def forget_when_changed(step: str, current: str) -> bool:
    """`step`'s marks forgotten when `current` (fingerprint() of what it
    compares against) differs from what it was the last time; remembered now.
    Whether it differs - True also when none was remembered (the step's first
    call: nothing forgotten, a step whose older marks were made under other
    inputs forgets those it can tell itself)."""
    changed = False
    try:
        conn = _connect()
        if conn is None:
            return False
        with conn:
            row = conn.execute("SELECT fingerprint FROM step_inputs WHERE step = ?", (step,)).fetchone()
            changed = row is None or row[0] != current
            if row is not None and row[0] != current:
                _forget_whole_step(conn, step)
                mlog(f"done_checks: {step} looks at everything again (what it compares against changed)")
            conn.execute("INSERT OR REPLACE INTO step_inputs (step, fingerprint) VALUES (?, ?)", (step, current))
        conn.close()
    except sqlite3.Error as exc:
        flog(f"done_checks: checking {step}'s inputs failed: {exc!r}")
    return changed


# --------------------
# Renames forget, commits save
# --------------------

# The steps comparing songs' album texts: a song whose album text changes is
# looked at again by them only
_ALBUM_TEXT_STEPS = ("soundtracks", "shared_albums")


def _changed(obj, *names) -> bool:
    state = inspect(obj)
    return any(state.attrs[name].history.has_changes() for name in names)


def _after_flush(session, flush_context) -> None:
    songs, artists, albums, other_names, album_texts = set(), set(), set(), set(), set()
    for obj in session.dirty:
        if isinstance(obj, Song) and _changed(obj, "title", "artist_id", "artist"):
            songs.add(obj.id)
        elif isinstance(obj, Song) and _changed(obj, "album"):
            album_texts.add(obj.id)
        elif isinstance(obj, Artist) and _changed(obj, "name"):
            artists.add(obj.id)
        elif isinstance(obj, Artist) and _changed(obj, "synonyms", "name_latin"):
            other_names.add(obj.id)  # compared by the artist steps, not part of a song's name
        elif isinstance(obj, Album) and _changed(obj, "title"):
            albums.add(obj.id)
    renamed_artists = set(artists)
    artists |= other_names
    for obj in [*session.new, *session.deleted]:
        if isinstance(obj, Artist):
            artists.add(obj.id)
        elif isinstance(obj, Album):
            albums.add(obj.id)
    if renamed_artists:
        songs |= {i for (i,) in session.connection().execute(
            select(Song.id).where(Song.artist_id.in_(renamed_artists)))}
    renamed = _pending(session)["renamed"] if songs or artists or albums or album_texts else None
    for kind, ids in ((DONE_CHECK_SONG, songs), (DONE_CHECK_ARTIST, artists), (DONE_CHECK_ALBUM, albums)):
        if ids - {None}:
            renamed.append(("forget", None, kind, sorted(ids - {None})))
    for step in _ALBUM_TEXT_STEPS:
        if album_texts - songs - {None}:
            renamed.append(("forget", step, DONE_CHECK_SONG, sorted(album_texts - songs - {None})))


def _after_commit(session) -> None:
    pending = session.info.pop(_PENDING_KEY, None)
    if pending:
        # The renames first: a step marking what it just renamed keeps its mark
        _write(pending["renamed"] + pending["ops"])


def _after_rollback(session) -> None:
    session.info.pop(_PENDING_KEY, None)


# Not event.contains(): see song_references._registered_factories
_registered_factories = weakref.WeakSet()


def register_done_check_sync(session_factory) -> None:
    """Save marks on commit and forget renamed items' marks, for sessions made
    by `session_factory` (music.db's sessionmaker)."""
    if session_factory in _registered_factories:
        return
    for name, fn in (("after_flush", _after_flush), ("after_commit", _after_commit),
                     ("after_rollback", _after_rollback)):
        event.listen(session_factory, name, fn)
    _registered_factories.add(session_factory)


# --------------------
# Moving the old marks in, once
# --------------------

# tag.db's markers -> the step that used them
_OLD_MARKERS = {
    "spellchecked": "spell_check",
    "album_checked": "clean_names",
    "project_checked": "projects",
    "cover_checked": "covers",
    "version_checked": "versions",
    "year_checked": "stored_years",
}
# automation_misses.json's kinds -> steps (the automation's "nothing found lately")
_OLD_MISS_KINDS = {"albums": "albums", "years": "years", "stored_years": "stored_years", "genres": "genres",
                   "lyrics": "lyrics", "languages": "languages"}


def _ints(values) -> list[int]:
    return [v for v in values if isinstance(v, int)]


def import_old_marks(conn: sqlite3.Connection) -> None:
    """tag.db's marker tags and the data/*.json lists of items a step was told
    to leave alone, as marks of a new checks.db; the marker tags then leave
    tag.db (the JSON files stay where they are, no longer read)."""
    marks = defaultdict(set)
    tag_db = DB_FILES["tag"]
    if tag_db.exists():
        tags = sqlite3.connect(str(tag_db), timeout=30)
        try:
            names = list(_OLD_MARKERS)
            marks_sql = (f"SELECT st.song_id, t.name FROM song_tags st JOIN tags t ON t.id = st.tag_id "
                         f"WHERE t.name IN ({','.join('?' * len(names))})")
            for song_id, name in tags.execute(marks_sql, names):
                marks[(_OLD_MARKERS[name], DONE_CHECK_SONG)].add(song_id)
        finally:
            tags.close()

    marks[("swapped_songs", DONE_CHECK_SONG)] |= set(_ints(read_json(SWAPPED_SONG_IGNORE_FILE, [])))
    marks[("full_albums", DONE_CHECK_SONG)] |= set(_ints(read_json(FULL_ALBUM_IGNORE_FILE, [])))
    marks[("songless_artists", DONE_CHECK_ARTIST)] |= set(_ints(read_json(SONGLESS_ARTIST_IGNORE_FILE, [])))
    for group in read_json(SONG_DUPLICATE_IGNORE_FILE, []):
        if isinstance(group, list):
            marks[("duplicated_songs", DONE_CHECK_SONG)] |= set(_ints(group))
    for pair in read_json(SHOWCASE_IGNORE_FILE, []):
        if isinstance(pair, list) and len(_ints(pair)) == 2:
            marks[("showcase_artists", DONE_CHECK_SONG)].add(pair[1])
    checked_albums = read_json(ALBUM_TRACKS_CHECKED_FILE, {})
    if isinstance(checked_albums, dict):
        marks[("incomplete_albums", DONE_CHECK_ALBUM)] |= {int(i) for i in checked_albums if str(i).isdigit()}
    misses = read_json(AUTOMATION_MISSES_FILE, {})
    for kind, step in _OLD_MISS_KINDS.items():
        entries = misses.get(kind) if isinstance(misses, dict) else None
        if isinstance(entries, dict):
            marks[(step, DONE_CHECK_SONG)] |= {int(i) for i in entries if str(i).isdigit()}
    split_names = {n for n in read_json(ARTIST_SPLIT_IGNORE_FILE, []) if isinstance(n, str)}
    music_db = DB_FILES["music"]
    if split_names and music_db.exists():
        from utils.common.normalizer import normalize
        music = sqlite3.connect(str(music_db), timeout=30)
        try:
            marks[("split_artists", DONE_CHECK_ARTIST)] |= {
                artist_id for artist_id, name in music.execute("SELECT id, name FROM artists")
                if normalize(name or "") in split_names}
        finally:
            music.close()

    with conn:
        for (step, kind), ids in marks.items():
            _apply(conn, ("mark", step, kind, sorted(ids)))
    total = sum(len(ids) for ids in marks.values())
    if total:
        mlog(f"done_checks: moved {total} old mark(s) into {CHECKS_DB_PATH.name}")

    if tag_db.exists():
        tags = sqlite3.connect(str(tag_db), timeout=30)
        try:
            with tags:
                names = list(_OLD_MARKERS)
                tags.execute(f"DELETE FROM song_tags WHERE tag_id IN "
                             f"(SELECT id FROM tags WHERE name IN ({','.join('?' * len(names))}))", names)
                tags.execute(f"DELETE FROM tags WHERE name IN ({','.join('?' * len(names))})", names)
        except sqlite3.Error as exc:
            flog(f"done_checks: removing the old markers from tag.db failed (they're no longer read): {exc!r}")
        finally:
            tags.close()
