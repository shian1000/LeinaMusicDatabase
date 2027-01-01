"""
The songs inside a recording - a compilation in one YouTube video or library
file: which song starts when. Set on Leina Radio (requests' `recording_tracklists`
table; app hand-off musicdatabase-recording-tracklists.md, ours
docs/handoffs/recording-tracklists-for-musicdatabaseapp.md) or by the owner
(Song actions -> "Songs inside a recording", `mdcli song tracks`), and kept
where the recording's trim is (recording_trims.py, whose inbox steps, rule and
permission these lists share):
- music.db's youtube_video_tracks (migration 0031, public), by video;
- files.db's file_tracks (files/0003, private).
Each has a table of the lists themselves (youtube_video_tracklists /
file_tracklists: set_at, set_by_owner), where a cleared list stays. A list
replaces the recording's whole one: the owner's always, Leina Radio's only
when the stored one isn't the owner's nor set later.

A track's title / artist stay as typed; song_id is the song it is: the phone's
(followed through merges), else the one LocalSongMatcher.match_exact() finds,
looked for again at the end of every import that added songs
(link_missing_tracks()). It follows merges, and a deleted song leaves NULL:
music.db by a trigger on song_id_changes, files.db by song_id_replay.
"""

import re
from contextlib import nullcontext

from musicdatabase_core.lyrics_timing import RECORDING_YOUTUBE
from musicdatabase_core.recording_tracklists import tracks_problem
from musicdatabase_core.recording_trims import trim_problem
from utils.database import files_index
from utils.database.datatables import Song, YoutubeVideoTrack, YoutubeVideoTracklist
from utils.database.files_index import FileTrack, FileTracklist
from utils.database.inbox_requests import merged_song_ids, now_iso, parse_time, resolve_song_id


# ==================== a list as text ====================

_TIME_PATTERN = r"(?:\d{1,2}:)?\d{1,3}:[0-5]\d(?:\.\d{1,3})?"
# With the brackets around it, not a part of a longer number
_TIME = re.compile(rf"[\[(]?(?<![\d:])({_TIME_PATTERN})(?![\d:])[\])]?")
_MUTED_LEGEND = re.compile(r"^\s*\*\s*[=:–-]\s*(muted|silenced|wycisz)", re.MULTILINE | re.IGNORECASE)
_TRACK_NUMBER = re.compile(r"^#?\d{1,3}[.)]\s+")
_EDGES = re.compile(r"^[\s\-–—|•·*:,]+|[\s\-–—|•·*:,]+$")


def parse_tracklist(text: str) -> list[dict]:
    """The songs of a pasted list, one in each line with a time, as people
    write them under videos ("1:04:09 White Zombie - Thunder Kiss '65",
    "3. Artist - Title (12:30)"); other lines are passed over. A star marks a
    muted song only where the list says so ("* = muted"). The same reading as
    the app's parseTracklist(). Of two songs at one time the later stays."""
    from utils.database.recording_trims import parse_ms
    stars_mute = _MUTED_LEGEND.search(text) is not None
    tracks = {}
    for line in text.splitlines():
        time = _TIME.search(line)
        if time is None:
            continue
        names = _EDGES.sub("", _TRACK_NUMBER.sub("", _EDGES.sub("", _TIME.sub(" ", line))))
        names = re.sub(r"\s{2,}", " ", names)
        if not names:
            continue
        artist, title = (re.split(r"\s+[-–—]\s+", names, maxsplit=1) if re.search(r"\s[-–—]\s", names)
                         else (None, names))
        start = parse_ms(time.group(1))
        tracks[start] = {"start_ms": start, "title": title, "artist": artist, "song_id": None,
                         "muted": stars_mute and line.lstrip().startswith("*")}
    return [tracks[start] for start in sorted(tracks)]


def tracklist_text(tracks: list[dict]) -> str:
    """The list as parse_tracklist() reads it back."""
    from utils.database.recording_trims import format_ms
    lines = ["* = muted", ""] if any(t["muted"] for t in tracks) else []
    for t in tracks:
        names = f"{t['artist']} - {t['title']}" if t["artist"] else t["title"]
        lines.append(f"{'* ' if t['muted'] else ''}{format_ms(t['start_ms'])} {names}")
    return "\n".join(lines)


def keep_song_ids(tracks: list[dict], before: list[dict]) -> list[dict]:
    """An edited list whose songs keep the ids they had under the same names."""
    known = {(t["artist"], t["title"]): t["song_id"] for t in before}
    return [{**t, "song_id": known.get((t["artist"], t["title"]))} for t in tracks]


# ==================== stored lists ====================

def _tables(music_session, kind: str):
    """(context manager of the session, the lists' model, the tracks' model,
    the name of their id column) of a kind of recording."""
    if kind == RECORDING_YOUTUBE:
        return nullcontext(music_session), YoutubeVideoTracklist, YoutubeVideoTrack, "video_id"
    return files_index.files_db_session(files_index.ensure_files_db()), FileTracklist, FileTrack, "file_id"


def recording_tracklist(music_session, kind: str, recording_id: str) -> dict:
    """{"tracks": [{"start_ms", "title", "artist", "song_id", "muted"}],
    "set_at", "by_owner"}; no tracks and set_at None when none was ever set."""
    nothing = {"tracks": [], "set_at": None, "by_owner": False}
    if kind != RECORDING_YOUTUBE:
        if not files_index.FILES_DB_PATH.exists() or not str(recording_id).isdigit():
            return nothing
        recording_id = int(recording_id)
    context, lists, tracks, column = _tables(music_session, kind)
    with context as session:
        stored = session.get(lists, recording_id)
        if stored is None:
            return nothing
        rows = session.query(tracks).filter(getattr(tracks, column) == recording_id).order_by(tracks.start_ms)
        return {"tracks": [{"start_ms": r.start_ms, "title": r.title, "artist": r.artist, "song_id": r.song_id,
                            "muted": bool(r.muted)} for r in rows],
                "set_at": stored.set_at, "by_owner": bool(stored.set_by_owner)}


def store_tracklist(music_session, kind: str, recording_id: str, tracks: list[dict], set_at: str | None = None,
                    by_owner: bool = True, replaceable: bool = False) -> bool:
    """Replace the recording's whole list ([] clears it), each track with
    its song (module docstring). Returns whether it was stored: Leina Radio's
    (not `by_owner`) isn't over the owner's or a later one; `replaceable`, the
    owner's own may be replaced by a later one of Leina Radio's. A video's waits
    on music_session's commit (the caller's), a file's is committed into
    files.db here. ValueError for a list the shared check refuses."""
    if problem := trim_problem(kind, str(recording_id), None, None) or tracks_problem(tracks):
        raise ValueError(problem)
    set_at = set_at or now_iso()
    if not by_owner:
        current = recording_tracklist(music_session, kind, recording_id)
        newer, ours = parse_time(current["set_at"]), parse_time(set_at)
        if current["by_owner"] or (newer and ours and newer > ours):
            return False
    song_ids = _song_ids(music_session, tracks)
    context, lists, model, column = _tables(music_session, kind)
    key = {column: recording_id if kind == RECORDING_YOUTUBE else int(recording_id)}
    with context as session:
        session.query(model).filter_by(**key).delete(synchronize_session="fetch")
        session.merge(lists(**key, set_at=set_at, set_by_owner=1 if by_owner and not replaceable else None))
        session.add_all(model(**key, start_ms=t["start_ms"], title=t["title"].strip(),
                              artist=(t.get("artist") or "").strip() or None, song_id=song_id,
                              muted=1 if t.get("muted") else None) for t, song_id in zip(tracks, song_ids))
        session.flush()
        if session is not music_session:
            session.commit()
    return True


# ==================== which songs they are ====================

def _matcher(music_session):
    """(artist, title) -> the id of the song that is, or None."""
    from utils.discoveries.import_engine import LocalSongMatcher
    matcher = LocalSongMatcher(music_session)

    def song_id(artist: str | None, title: str) -> int | None:
        song = matcher.match_exact({"artist_name": artist, "title": title}) if artist else None
        # Never a compilation as a song inside one
        return song.id if song is not None and song.kind is None else None
    return song_id


def _song_ids(music_session, tracks: list[dict]) -> list[int | None]:
    merged, match = merged_song_ids(), _matcher(music_session)
    found = []
    for track in tracks:
        song_id = track.get("song_id")
        song_id = resolve_song_id(song_id, merged) if song_id is not None else None
        if song_id is None or music_session.get(Song, song_id) is None:
            song_id = match(track.get("artist"), track["title"])
        found.append(song_id)
    return found


def link_missing_tracks(music_session) -> int:
    """Look again for the songs of tracks without one (~10 ms each); how many
    were found. The caller commits music_session, files.db is committed here."""
    match = _matcher(music_session)

    def link(session, model) -> int:
        found = 0
        for row in session.query(model).filter(model.song_id.is_(None)).all():
            row.song_id = match(row.artist, row.title)
            found += row.song_id is not None
        return found

    linked = link(music_session, YoutubeVideoTrack)
    if files_index.FILES_DB_PATH.exists():
        with files_index.files_db_session() as session:
            linked += link(session, FileTrack)
            session.commit()
    return linked
