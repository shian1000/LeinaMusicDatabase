"""
Where a recording's music starts and ends: Leina Radio's user marks, per
recording - a YouTube video or a library file the server plays (files.id),
never a song - the intro / outro an upload has around the song, and players
skip it (the files are never cut). Sent as the `recording_trims` table of a
request file (app hand-off musicdatabase-recording-trims.md, ours
docs/handoffs/recording-trims-for-musicdatabaseapp.md), kept and given back
where the recording's link lives:
- music.db's youtube_video_trims (migration 0030, public), by video;
- files.db's file_trims (files/0002, private: never in music.db, which would
  publish the library's file ids).
A start of None = at the very start, an end of None = at the very end; a
trim with neither is no trim, so its row is deleted (store_trim()).
MusicDatabase's value wins on every phone. Here a trim the owner set
(set_by_owner 1, also one cleared - kept as a row with neither time, which
Leina Radio ignores) is never replaced by Leina Radio's; among Leina Radio's
the latest set_at wins. Only a logged-in user with the
edit_recording_trims permission may send them (owner, 2026-12-18): the
rows of anyone else are dropped as their file is read.

The automatic pass (inbox_auto.py) takes every row of a file read whole into
Inbox/recording_trims.json (take_trims(): one entry per recording, the latest
set_at kept), so the file is done with, then settles them
(settle_waiting_trims()):
- a recording MusicDatabase knows - a song's own link, music video or
  additional video, a settled song request's video, a file in files.db - is
  stored while the built-in rule "recording_trims" is on (Settings ->
  "Automation"), else held for the owner, who takes or drops it at the end of
  "Resolve new requests" (utils/ui/trim_review.py);
- a video no song has yet (song_id None: its song request isn't settled)
  waits at most RECORDING_TRIM_WAIT_DAYS; a rejected request's video, a song
  deleted since, a video that isn't its song's any more and a file files.db
  doesn't have drop it.
The owner sets / clears a song's trims in Song actions -> "Start and end of
recordings" and `mdcli song trim`. Nothing here asks anything (ADR-0001).

The songs inside a recording (`recording_tracklists` rows, stored by
recording_tracklists.py) come from the same users for the same recordings, so
they go through the same steps, file, rule and permission: an entry with
"tracks" is one.
"""

import re
from datetime import datetime, timedelta, timezone

from config.constants import RECORDING_TRIM_WAIT_DAYS, RECORDING_TRIMS_FILE
from musicdatabase_core.lyrics_timing import RECORDING_SERVER, RECORDING_YOUTUBE, recording_key
from musicdatabase_core.recording_tracklists import parse_tracks
from musicdatabase_core.recording_trims import trim_problem
from utils.database.account_auth import PERMISSION_EDIT_RECORDING_TRIMS
from utils.common.automation_settings import rule_on
from utils.common.debug import mlog
from utils.database.additional_videos import additional_video_ids, song_for_video
from utils.database.datatables import RejectedSongRequest, SettledSongRequest, Song, YoutubeVideoTrim
from utils.database.inbox_requests import (
    _load_json,
    _save_json,
    merged_song_ids,
    now_iso,
    parse_time,
    resolve_song_id,
)
from utils.database.recording_tracklists import store_tracklist

RULE = "recording_trims"
KEPT = "the owner's or one set later is kept"
_NO_SONG = object()  # a known library file no song has (yet)


# ==================== times as text ====================

def format_ms(ms: int | None, empty: str = "") -> str:
    """3:45.5, 1:04:09 - exact, so parse_ms() reads the same time back."""
    if ms is None:
        return empty
    minutes, rest = divmod(ms, 60_000)
    seconds = f"{rest // 1000:02d}" + (f".{rest % 1000:03d}".rstrip("0") if rest % 1000 else "")
    return f"{minutes}:{seconds}" if minutes < 60 else f"{minutes // 60}:{minutes % 60:02d}:{seconds}"


def parse_ms(text: str) -> int:
    """"3:45.5" / "225.5" / "1:02:03" -> milliseconds; ValueError otherwise."""
    text = text.strip().replace(",", ".")
    if not re.fullmatch(r"(\d+:){0,2}\d+(\.\d+)?", text):
        raise ValueError(f"{text!r} isn't a time like 3:45.5")
    *whole, seconds = text.split(":")
    total = 0
    for part in whole:
        total = total * 60 + int(part)
    return round((total * 60 + float(seconds)) * 1000)


def trim_label(start_ms: int | None, end_ms: int | None) -> str:
    if start_ms is None and end_ms is None:
        return "whole recording"
    return f"{format_ms(start_ms, 'start')} - {format_ms(end_ms, 'end')}"


# ==================== stored trims ====================

def _files_session():
    from utils.database.files_index import ensure_files_db, files_db_session
    return files_db_session(ensure_files_db())


def recording_trim(music_session, kind: str, recording_id: str) -> dict | None:
    """The recording's stored trim {"start_ms", "end_ms", "set_at",
    "by_owner"}, or None."""
    if kind == RECORDING_YOUTUBE:
        row = music_session.get(YoutubeVideoTrim, recording_id)
    else:
        from utils.database.files_index import FILES_DB_PATH, FileTrim
        if not FILES_DB_PATH.exists() or not str(recording_id).isdigit():
            return None
        with _files_session() as session:
            row = session.get(FileTrim, int(recording_id))
    if row is None:
        return None
    return {"start_ms": row.start_ms, "end_ms": row.end_ms, "set_at": row.set_at,
            "by_owner": bool(row.set_by_owner)}


def store_trim(music_session, kind: str, recording_id: str, start_ms: int | None, end_ms: int | None,
               set_at: str | None = None, by_owner: bool = True) -> bool:
    """Store the recording's trim. The owner's (`by_owner`) always, kept
    even with neither time (a cleared trim stays the owner's: no later one
    from Leina Radio replaces it, owner 2026-12-18); Leina Radio's only when
    the stored one isn't the owner's nor set later, both times None deleting
    the row. A YouTube trim waits on music_session's commit (the caller's); a
    file's is committed into files.db here (its own session). ValueError for
    values trim_problem() refuses. Returns whether it was stored."""
    problem = trim_problem(kind, str(recording_id), start_ms, end_ms)
    if problem:
        raise ValueError(problem)
    set_at = set_at or now_iso()
    if not by_owner:
        current = recording_trim(music_session, kind, str(recording_id))
        if current and current["by_owner"]:
            return False
        newer, ours = parse_time(current["set_at"]) if current else None, parse_time(set_at)
        if newer and ours and newer > ours:
            return False
    values = {"start_ms": start_ms, "end_ms": end_ms, "set_at": set_at, "set_by_owner": 1 if by_owner else None}
    delete = not by_owner and start_ms is None and end_ms is None
    if kind == RECORDING_YOUTUBE:
        row = music_session.get(YoutubeVideoTrim, recording_id)
        if delete:
            if row is not None:
                music_session.delete(row)
        else:
            music_session.merge(YoutubeVideoTrim(video_id=recording_id, **values))
        music_session.flush()
        return True
    from utils.database.files_index import FileTrim
    with _files_session() as session:
        row = session.get(FileTrim, int(recording_id))
        if delete:
            if row is not None:
                session.delete(row)
        else:
            session.merge(FileTrim(file_id=int(recording_id), **values))
        session.commit()
    return True


def song_recordings(music_session, song) -> list[dict]:
    """The song's recordings a trim can be set for, each {"kind", "id",
    "what", "start_ms", "end_ms", "set_at", "by_owner"}: its link, music video and
    additional videos, then its library files."""
    videos = [(song.youtube_video_id, "its YouTube link"), (song.music_video_youtube_id, "its music video")]
    videos += [(v, "an additional video") for v in additional_video_ids(music_session, song.id)]
    found = [(RECORDING_YOUTUBE, video, what) for video, what in videos
             if video and trim_problem(RECORDING_YOUTUBE, video, None, None) is None]
    from utils.database.files_index import FILES_DB_PATH, LibraryFile
    if FILES_DB_PATH.exists():
        with _files_session() as session:
            found += [(RECORDING_SERVER, str(f.id), f"library file {f.path}")
                      for f in session.query(LibraryFile).filter(LibraryFile.song_id == song.id)
                      .order_by(LibraryFile.path)]
    result = []
    for kind, recording_id, what in dict(((k, i), (k, i, w)) for k, i, w in found).values():
        stored = recording_trim(music_session, kind, recording_id) or {
            "start_ms": None, "end_ms": None, "set_at": None, "by_owner": False}
        result.append({"kind": kind, "id": recording_id, "what": what, **stored})
    return result


# ==================== Leina Radio's requests ====================

def take_trims(requests, may=lambda sender, permission: False) -> int:
    """Every trim and tracklist of the files read whole into RECORDING_TRIMS_FILE, the
    latest set_at per recording kept - only from a logged-in sender with
    the edit_recording_trims permission (`may(sender, permission)`, the
    automatic pass's), the rest dropped (owner, 2026-12-18). Returns how many
    rows were taken."""
    rows = []
    for request in requests:
        if not request.supported or request.unknown_tables:
            continue
        reports = request.recording_trims + request.recording_tracklists
        if reports and not may(request.sender, PERMISSION_EDIT_RECORDING_TRIMS):
            mlog(f"Recording trims / tracklists of {request.name} dropped: its sender "
                 f"{request.sender or '(not logged in)'} lacks the {PERMISSION_EDIT_RECORDING_TRIMS} permission")
            continue
        rows += [(request, report) for report in reports]
    if not rows:
        return 0
    waiting = _load_json(RECORDING_TRIMS_FILE, {}, for_update=True)
    received = now_iso()
    for request, report in rows:
        tracks = getattr(report, "tracks", None)
        key = ("" if tracks is None else "tracks:") + recording_key(report.recording_kind, report.recording_id)
        current = waiting.get(key)
        if current and (parse_time(current.get("set_at")) or datetime.min.replace(tzinfo=timezone.utc)) > (
                parse_time(report.set_at)):
            continue
        waiting[key] = {"kind": report.recording_kind, "id": report.recording_id, "song_id": report.song_id,
                        "title": report.title, "artist": report.artist, "duration_ms": report.duration_ms,
                        "set_at": report.set_at, "set_by": request.sender, "file": report.file_name,
                        "received_at": received,
                        **({"start_ms": report.start_ms, "end_ms": report.end_ms} if tracks is None
                           else {"tracks": parse_tracks(tracks)})}
    _save_json(RECORDING_TRIMS_FILE, waiting)
    return len(rows)


def _library_file(file_id: str):
    from utils.database.files_index import FILES_DB_PATH, LibraryFile
    if not FILES_DB_PATH.exists():
        return None
    with _files_session() as session:
        row = session.get(LibraryFile, int(file_id))
        return (row.song_id, row.path) if row is not None else None


def _recording_song(music_session, entry: dict, merged: dict):
    """(song or None, why it's dropped or None); (None, None) = wait."""
    if entry["kind"] == RECORDING_SERVER:
        library_file = _library_file(entry["id"])
        if library_file is None:
            return None, "files.db has no such library file"
        song = music_session.get(Song, library_file[0]) if library_file[0] else None
        return song or _NO_SONG, None
    video = entry["id"]
    if entry.get("song_id") is not None:
        song_id = resolve_song_id(entry["song_id"], merged)
        song = music_session.get(Song, song_id) if song_id is not None else None
        if song is None:
            return None, "its song was deleted"
    owner = song_for_video(music_session, video) or (
        music_session.query(Song).filter(Song.music_video_youtube_id == video).order_by(Song.id).first())
    if owner is None:
        settled = (music_session.query(SettledSongRequest)
                   .filter(SettledSongRequest.youtube_video_id == video).first())
        owner = music_session.get(Song, settled.song_id) if settled is not None and settled.song_id else None
    if owner is not None:
        return owner, None
    if entry.get("song_id") is not None:
        return None, "the video isn't its song's any more"
    if music_session.query(RejectedSongRequest).filter(RejectedSongRequest.youtube_video_id == video).first():
        return None, "its song request was rejected"
    return None, None


def _label(song, entry: dict) -> str:
    from utils.database.song_artists import song_artist_label
    if song is not None and song is not _NO_SONG:
        return f"{song_artist_label(song)} - {song.title}"
    return f"{entry.get('artist') or '?'} - {entry.get('title')}"


def recording_text(kind: str, recording_id: str) -> str:
    return f"YouTube video {recording_id}" if kind == RECORDING_YOUTUBE else f"library file #{recording_id}"


def entry_text(entry: dict) -> str:
    what = (f"{len(entry['tracks'])} song(s) inside" if "tracks" in entry
            else trim_label(entry["start_ms"], entry["end_ms"]))
    return (f"{recording_text(entry['kind'], entry['id'])}: {what} "
            f"(set by {entry.get('set_by') or 'someone not logged in'})")


def apply_trim_entry(music_session, entry: dict) -> str:
    """Store a waiting entry (unless the owner's or a later one is stored);
    what happened. Caller commits music_session."""
    store, value = ((store_tracklist, (entry["tracks"],)) if "tracks" in entry
                    else (store_trim, (entry["start_ms"], entry["end_ms"])))
    if not store(music_session, entry["kind"], entry["id"], *value, entry["set_at"], by_owner=False):
        return KEPT
    return entry_text(entry)


def settle_waiting_trims(music_session, now: datetime | None = None) -> list[dict]:
    """Settle the waiting trims that can be (module docstring); commits
    music_session. Returns auto_report entries for the trims stored."""
    waiting = _load_json(RECORDING_TRIMS_FILE, {}, for_update=True)
    if not waiting:
        return []
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=RECORDING_TRIM_WAIT_DAYS)
    merged = merged_song_ids()
    changes = []
    for key, entry in list(waiting.items()):
        song, dropped = _recording_song(music_session, entry, merged)
        if dropped is None and song is None:
            received = parse_time(entry.get("received_at"))
            if received is None or received >= cutoff:
                continue
            dropped = f"waited {RECORDING_TRIM_WAIT_DAYS} days for its song"
        if dropped is None and not rule_on(RULE):
            entry["held"] = ("the rule for Leina Radio's start and end times and song lists is off in "
                             "Settings -> Automation")
            continue
        label = _label(song, entry)
        if dropped is not None:
            outcome, changed = f"{dropped} - dropped", False
        else:
            outcome = apply_trim_entry(music_session, entry)
            changed = outcome != KEPT
        del waiting[key]
        mlog(f"Recording {'tracklist' if 'tracks' in entry else 'trim'} from {entry.get('file')}, {label}: {outcome}")
        if changed:
            inside = "tracks" in entry
            changes.append({"at": now_iso(), "kind": "recording_tracklist" if inside else "recording_trim",
                            "song_id": song.id if song is not None and song is not _NO_SONG else None,
                            "text": f"{label}: {'songs' if inside else 'start and end'} of {outcome}",
                            "files": [entry.get("file")]})
    music_session.commit()
    _save_json(RECORDING_TRIMS_FILE, waiting)
    return changes


def settle_recording_trims(music_session, requests, may) -> list[dict]:
    """The automatic pass's step: take the trims of `requests` (`may`: see
    take_trims()) and settle every waiting one. Returns auto_report entries."""
    take_trims(requests, may)
    return settle_waiting_trims(music_session)


def held_trims() -> list[dict]:
    """Entries waiting for the owner (the rule off), each with its "key"."""
    return [{**entry, "key": key} for key, entry in _load_json(RECORDING_TRIMS_FILE, {}).items()
            if isinstance(entry, dict) and entry.get("held")]


def answer_held_trims(music_session, taken: list[dict], dropped: list[dict]) -> list[str]:
    """The owner's answer about held entries: `taken` stored, `dropped`
    forgotten. Commits music_session. Returns what was done, one line each."""
    waiting = _load_json(RECORDING_TRIMS_FILE, {}, for_update=True)
    done = []
    for entry in taken:
        if waiting.pop(entry["key"], None) is not None:
            done.append(f"{entry.get('artist') or '?'} - {entry['title']}: {apply_trim_entry(music_session, entry)}")
    for entry in dropped:
        if waiting.pop(entry["key"], None) is not None:
            done.append(f"{entry.get('artist') or '?'} - {entry['title']}: "
                        f"{recording_text(entry['kind'], entry['id'])} - dropped")
    music_session.commit()
    _save_json(RECORDING_TRIMS_FILE, waiting)
    return done
