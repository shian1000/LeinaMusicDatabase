"""The songs inside one recording (Leina Radio's `recording_tracklists`
requests; app hand-off musicdatabase-recording-tracklists.md, ours
docs/handoffs/recording-tracklists-for-musicdatabaseapp.md): reading a list's
JSON and the one check of it, shared by MDHS's inbox
(utils/database/recording_tracklists.py) and MDW's vetting. Standard library only."""

import json

from .recording_trims import MAX_TRIM_MS, trim_problem

# What one entry may say; MDW holds a list saying more (a newer app's)
TRACK_KEYS = frozenset({"start_ms", "title", "artist", "song_id", "muted"})
MAX_TRACKS = 2000
MAX_TRACKS_TEXT = 500_000
MAX_NAME = 1000


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def tracks_problem(tracks) -> str | None:
    """Why the entries can't be stored, or None. Never names the values (it
    goes to logs and the phone)."""
    if not isinstance(tracks, list) or len(tracks) > MAX_TRACKS:
        return f"tracks that aren't a list of at most {MAX_TRACKS}"
    starts = set()
    for track in tracks:
        if not isinstance(track, dict):
            return "a track that isn't an object"
        start, title, artist, song_id = (track.get(key) for key in ("start_ms", "title", "artist", "song_id"))
        if not _whole(start) or not 0 <= start <= MAX_TRIM_MS:
            return f"a track's start that isn't 0 - {MAX_TRIM_MS} whole milliseconds"
        if start in starts:
            return "two tracks starting at once"
        starts.add(start)
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_NAME or "\x00" in title:
            return "a track without a readable title"
        if artist is not None and (not isinstance(artist, str) or len(artist) > MAX_NAME or "\x00" in artist):
            return "a track's artist that isn't text"
        if song_id is not None and (not _whole(song_id) or not 0 < song_id < 2 ** 63):
            return "a track's song id that isn't a positive number"
        if track.get("muted") not in (None, True, False):
            return "a track's muted that isn't true / false"
    return None


def parse_tracks(text) -> list[dict]:
    """The entries of a request's `tracks` JSON, sorted by start;
    ValueError says what's wrong with it."""
    if not isinstance(text, str) or len(text) > MAX_TRACKS_TEXT:
        raise ValueError("tracks that aren't JSON text")
    try:
        tracks = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError("tracks that aren't JSON") from None
    if problem := tracks_problem(tracks):
        raise ValueError(problem)
    return sorted(tracks, key=lambda track: track["start_ms"])


def tracklist_problem(kind, recording_id, tracks_text, duration_ms=None, set_at=None) -> str | None:
    """Why a request's row can't be taken, or None. A start past the
    recording's length isn't a reason: a list pasted from another upload's
    comments may run longer, and the rest of it is right."""
    if problem := trim_problem(kind, recording_id, None, None, duration_ms, set_at):
        return problem
    try:
        parse_tracks(tracks_text)
    except ValueError as exc:
        return str(exc)
    return None
