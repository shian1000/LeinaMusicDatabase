"""
Leina Radio's lyrics timing per recording: how far its user shifted a song's
synced lines for one recording of it - a library file the server plays
(files.id) or a YouTube video - sent as the `lyrics_offsets` table of a
request file (docs/handoffs/lyrics-offsets-for-musicdatabaseapp.md) and
served back with the lyrics (GET /lyrics/<song id>, "offsets"). A recording,
not a song: one song's uploads and files differ by seconds (a live take or a
remix is a song row of its own already). Phone-only files never come here.

Not the owner's to review: a timing changes no catalog data, only when
Leina Radio shows lines MusicDatabase holds, the next one replaces it, and the
lyrics a case fetches pass the Lyrics step's own rules. Every offset is taken
into lyrics.db's waiting_lyrics_offsets as its file is read (take_offsets()),
so the file is done with, then settled by settle_waiting_offsets() at each
automatic pass over the requests (inbox_auto.py) - or left waiting for its
song or for LRCLIB, at most LYRICS_OFFSET_WAIT_DAYS:
1. lines the server sent (lrclib_id NULL): stored for (song, recording) while
   the song's synced lines still have the offset's synced_hash, else dropped;
2. lines Leina Radio took from LRCLIB for a song music.db has: stored when
   MusicDatabase's own lines are the same (same hash); when it has lyrics of
   its own otherwise, its own win and the offset is dropped; when it has none,
   LRCLIB's record is fetched, checked by the Lyrics step's rules (same title,
   resembling artist, length within LYRICS_DURATION_TOLERANCE_S of ours, the
   lines still those of the hash) and stored as the song's lyrics, then the
   offset; a record that doesn't pass drops the offset (Lyrics looks the song
   up anyway), and so does LRCLIB's text the owner once turned down;
3. a song not in music.db (song_id NULL): waits until the song is there -
   the video is a song's (its link or an additional video), a settled song
   request named the video or the same artist and title, the library file
   got a song - then as 2; a request the owner rejected drops it.
Several offsets for one recording: the latest set_at wins, from any sender.
An offset set against lines the song no longer has stays in the table and
isn't served (lyrics_timing.served_offsets()). song_id follows merges and
deletions through song_references (musicdatabase_core/song_id_replay.py).
Nothing here asks anything (ADR-0001).
"""

from datetime import datetime, timedelta, timezone

from config.constants import LYRICS_MISS_REJECTED, LYRICS_OFFSET_WAIT_DAYS
from musicdatabase_core.lyrics_timing import RECORDING_SERVER, RECORDING_YOUTUBE, synced_hash
from utils.common.debug import flog, mlog
from utils.common.normalizer import normalize
from utils.database import lyrics_store
from utils.database.additional_videos import song_for_video
from utils.database.datatables import RejectedSongRequest, SettledSongRequest, Song
from utils.database.inbox_requests import merged_song_ids, now_iso, parse_time, resolve_song_id
from utils.database.lyrics_store import (
    Lyrics,
    LyricsOffset,
    ModuleMiss,
    WaitingLyricsOffset,
    save_lyrics,
    song_durations,
    stored_lyrics,
)

LRCLIB_MODULE = "lrclib_fetcher"
_GONE = object()  # the song was deleted or its request rejected
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def take_offsets(lyrics_session, requests) -> int:
    """Every offset of the files read whole (supported, nothing unknown) into
    waiting_lyrics_offsets; a file read twice (a pass stopped before moving
    it) replaces its own rows. Returns how many. Caller commits."""
    taken = 0
    received = datetime.now(timezone.utc).strftime(_TIME_FORMAT)
    for request in requests:
        if not request.supported or request.unknown_tables:
            continue
        for report in request.lyrics_offsets:
            lyrics_session.merge(WaitingLyricsOffset(
                request_file=report.file_name, recording_kind=report.recording_kind,
                recording_id=report.recording_id, song_id=report.song_id, title=report.title,
                artist=report.artist, offset_ms=report.offset_ms, synced_hash=report.synced_hash,
                lrclib_id=report.lrclib_id, set_by=request.sender, set_at=report.set_at, received_at=received))
            taken += 1
    return taken


def _song_of_names(session, model, artist: str | None, title: str | None):
    wanted = (normalize(artist or ""), normalize(title or ""))
    return next((row for row in session.query(model).filter(model.title.isnot(None))
                 if (normalize(row.artist or ""), normalize(row.title)) == wanted), None)


def _library_song_id(file_id: str) -> int | None:
    from utils.database.files_index import FILES_DB_PATH, LibraryFile, files_db_session
    if not file_id.isdigit() or not FILES_DB_PATH.exists():
        return None
    with files_db_session(FILES_DB_PATH) as session:
        row = session.get(LibraryFile, int(file_id))
        return row.song_id if row is not None else None


def _song(music_session, row, merged: dict):
    """The offset's song now, _GONE, or None while it isn't known yet."""
    if row.song_id is not None:
        song_id = resolve_song_id(row.song_id, merged)
        song = music_session.get(Song, song_id) if song_id is not None else None
        return song if song is not None else _GONE
    if row.recording_kind == RECORDING_YOUTUBE:
        song = song_for_video(music_session, row.recording_id)
        settled = (music_session.query(SettledSongRequest)
                   .filter(SettledSongRequest.youtube_video_id == row.recording_id).first())
        rejected = (music_session.query(RejectedSongRequest)
                    .filter(RejectedSongRequest.youtube_video_id == row.recording_id).first())
    else:
        song_id = _library_song_id(row.recording_id) if row.recording_kind == RECORDING_SERVER else None
        song = music_session.get(Song, song_id) if song_id is not None else None
        settled = rejected = None
    settled = settled or _song_of_names(music_session, SettledSongRequest, row.artist, row.title)
    if song is None and settled is not None:
        song = music_session.get(Song, settled.song_id)
    if song is not None:
        return song
    if rejected or _song_of_names(music_session, RejectedSongRequest, row.artist, row.title):
        return _GONE
    return None


def _lrclib_rejected(lyrics_session, song_id: int) -> bool:
    miss = lyrics_session.get(ModuleMiss, (song_id, LRCLIB_MODULE))
    return miss is not None and miss.reason == LYRICS_MISS_REJECTED


def _fetched_lines(music_session, song, row) -> tuple[Lyrics | None, str | None]:
    """(LRCLIB's record as the song's lyrics, None) when it passes, else
    (None, why not). Raises LookupError when LRCLIB can't be asked."""
    from utils.discoveries.discoveries_manager import check_lyrics
    from utils.discoveries.discovery_modules import lrclib_fetcher

    found = lrclib_fetcher.get_record(row.lrclib_id)
    if found is None:
        return None, f"LRCLIB has no record {row.lrclib_id}"
    if synced_hash(found.synced) != row.synced_hash:
        return None, f"LRCLIB's record {row.lrclib_id} has other lines than Leina Radio showed"
    match = check_lyrics(found, song, LRCLIB_MODULE, lrclib_fetcher.MODULE_NAME,
                         song_durations(music_session, [song]).get(song.id))
    if match is None or not match.sure:
        return None, f"LRCLIB's record {row.lrclib_id} isn't surely this song"
    if not (match.synced_fits and match.result.synced):
        return None, f"LRCLIB's record {row.lrclib_id} is of a recording of another length"
    return Lyrics(plain=match.result.plain, synced=match.result.synced, source=LRCLIB_MODULE,
                  source_ref=str(row.lrclib_id)), None


def _store(lyrics_session, song_id: int, row) -> bool:
    """The offset for (song, recording), unless one set later is there."""
    current = lyrics_session.get(LyricsOffset, (song_id, row.recording_kind, row.recording_id))
    if current is not None and current.request_file != row.request_file:
        newer, ours = parse_time(current.set_at), parse_time(row.set_at)
        if newer and ours and newer > ours:
            return False
    lyrics_session.merge(LyricsOffset(song_id=song_id, recording_kind=row.recording_kind,
                                      recording_id=row.recording_id, offset_ms=row.offset_ms,
                                      synced_hash=row.synced_hash, set_by=row.set_by, set_at=row.set_at,
                                      request_file=row.request_file))
    return True


def _settle(music_session, lyrics_session, row, merged: dict) -> tuple[str | None, bool, Song | None]:
    """(None, ...) = keep waiting; else (what happened, whether it's a change, the song)."""
    song = _song(music_session, row, merged)
    if song is None:
        return None, False, None
    if song is _GONE:
        return "its song was deleted or its request rejected - dropped", False, None
    stored = stored_lyrics(lyrics_session, song.id)
    fetched = None
    if not (stored is not None and synced_hash(stored.synced) == row.synced_hash):
        if row.lrclib_id is None:
            return "the song's synced lines changed since - dropped", False, song
        if stored is not None:
            return "MusicDatabase has lyrics of its own for it - dropped", False, song
        if _lrclib_rejected(lyrics_session, song.id):
            return "LRCLIB's lyrics were turned down for it - dropped", False, song
        fetched, why_not = _fetched_lines(music_session, song, row)
        if fetched is None:
            return f"{why_not} - dropped", False, song
        save_lyrics(lyrics_session, song.id, fetched)
    if not _store(lyrics_session, song.id, row):
        return "an offset set later is kept", False, song
    shift = f"{row.offset_ms / 1000:+g} s"
    recording = (f"YouTube video {row.recording_id}" if row.recording_kind == RECORDING_YOUTUBE
                 else f"library file #{row.recording_id}")
    text = f"lyrics timing {shift} for {recording}"
    if fetched is not None:
        text += f", the lyrics saved from LRCLIB (record {row.lrclib_id})"
    return f"{text} (set by {row.set_by or 'someone not logged in'})", True, song


def settle_waiting_offsets(music_session, lyrics_session, now: datetime | None = None) -> list[dict]:
    """Settle the waiting offsets that can be (module docstring); one that
    can't wait longer is dropped. Commits lyrics_session after each, so an
    LRCLIB fetch failing halfway keeps what was done. Returns auto_report
    entries for the offsets stored."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=LYRICS_OFFSET_WAIT_DAYS)).strftime(_TIME_FORMAT)
    merged = merged_song_ids()
    changes = []
    for row in lyrics_session.query(WaitingLyricsOffset).order_by(WaitingLyricsOffset.received_at).all():
        try:
            outcome, changed, song = _settle(music_session, lyrics_session, row, merged)
        except LookupError as exc:  # LRCLIB couldn't be asked: next time
            flog(f"Lyrics offset of {row.request_file} waits: {exc}")
            outcome, changed, song = None, False, None
        if outcome is None:
            if row.received_at >= cutoff:
                continue
            outcome = f"waited {LYRICS_OFFSET_WAIT_DAYS} days for its song - dropped"
        label = f"{song.artist.name} - {song.title}" if song is not None else f"{row.artist or '?'} - {row.title}"
        lyrics_session.delete(row)
        lyrics_session.commit()
        mlog(f"Lyrics offset from {row.request_file}, {label}: {outcome}")
        if changed:
            changes.append({"at": now_iso(), "kind": "lyrics_offset", "song_id": song.id,
                            "text": f"{label}: {outcome}", "files": [row.request_file]})
    return changes


def settle_lyrics_offsets(music_session, requests) -> list[dict]:
    """The automatic pass's step: take the offsets of `requests` and settle
    every waiting one. lyrics.db is opened only when there is something to
    do. Returns auto_report entries."""
    if not any(request.lyrics_offsets for request in requests) and not lyrics_store.LYRICS_DB_PATH.exists():
        return []
    with lyrics_store.lyrics_db_session() as lyrics_session:
        if take_offsets(lyrics_session, requests):
            lyrics_session.commit()
        return settle_waiting_offsets(music_session, lyrics_session)
