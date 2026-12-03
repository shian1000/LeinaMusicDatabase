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
  against stays the same (Name cleanup's switches, the showcase word list).
- Song actions -> "Remove check protection" forgets every step of the songs.

Its own file, not tag.db: Leina Radio downloads tag.db and music.db whole,
and this holds a row per song and step. Created on first use, with tag.db's
old markers and the data/*.json "remembered" lists moved in
(import_old_marks()).
"""

import hashlib
import sqlite3
import weakref
from collections import defaultdict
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


def _apply(conn, op) -> None:
    what, step, kind, ids = op
    if what == "mark":
        now = datetime.now(timezone.utc).strftime(_TIME_FORMAT)
        conn.executemany("INSERT OR REPLACE INTO done_checks (step, kind, item_id, done_at) VALUES (?, ?, ?, ?)",
                         [(step, kind, item_id, now) for item_id in ids])
    elif what == "forget" and step is None:
        conn.executemany("DELETE FROM done_checks WHERE kind = ? AND item_id = ?", [(kind, i) for i in ids])
    elif what == "forget":
        conn.executemany("DELETE FROM done_checks WHERE step = ? AND kind = ? AND item_id = ?",
                         [(step, kind, i) for i in ids])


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


def forget(ids, kind: str = DONE_CHECK_SONG, step: str | None = None, session=None) -> None:
    """The marks of `ids` - of `step`, or every step - gone at the commit."""
    _queue(("forget", step, kind, sorted({i for i in ids if i is not None})), session)


def done_ids(step: str, kind: str = DONE_CHECK_SONG, session=None) -> set[int]:
    """The ids `step` is done with, those waiting for a commit included."""
    done = set()
    conn = _connect(create=False)
    if conn is not None:
        try:
            done = {i for (i,) in conn.execute(
                "SELECT item_id FROM done_checks WHERE step = ? AND kind = ?", (step, kind))}
        except sqlite3.Error as exc:
            flog(f"done_checks: reading {step} failed: {exc!r}")
        finally:
            conn.close()
    session = _session(session)
    pending = session.info.get(_PENDING_KEY) if session is not None else None
    for what, op_step, op_kind, ids in (pending or {}).get("ops", []):
        if op_kind != kind or op_step not in (step, None):
            continue
        if what == "mark":
            done |= set(ids)
        else:
            done -= set(ids)
    return done


def forget_step(step: str) -> None:
    """Every mark of `step`, at once (the projects' dictionary changed)."""
    try:
        conn = _connect(create=False)
        if conn is not None:
            with conn:
                conn.execute("DELETE FROM done_checks WHERE step = ?", (step,))
            conn.close()
    except sqlite3.Error as exc:
        flog(f"done_checks: forgetting {step} failed: {exc!r}")


def fingerprint(*parts) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def forget_when_changed(step: str, current: str) -> None:
    """`step`'s marks forgotten when `current` (fingerprint() of what it
    compares against) differs from what it was the last time; remembered now."""
    try:
        conn = _connect()
        if conn is None:
            return
        with conn:
            row = conn.execute("SELECT fingerprint FROM step_inputs WHERE step = ?", (step,)).fetchone()
            if row is not None and row[0] != current:
                conn.execute("DELETE FROM done_checks WHERE step = ?", (step,))
                mlog(f"done_checks: {step} looks at everything again (what it compares against changed)")
            conn.execute("INSERT OR REPLACE INTO step_inputs (step, fingerprint) VALUES (?, ?)", (step, current))
        conn.close()
    except sqlite3.Error as exc:
        flog(f"done_checks: checking {step}'s inputs failed: {exc!r}")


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
