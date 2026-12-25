"""
Requested songs the owner doesn't want: rejecting a request, the requests of a
song deleted since, and reopening rejections. Rejections are music.db's
rejected_song_requests rows (Leina Radio reads them) and decisions.json's.
"""

from dataclasses import dataclass

from utils.common.debug import mlog
from utils.database.datatables import RejectedSongRequest, SettledSongRequest, Song, SongIdChange
from utils.database.inbox_requests import (
    SongRequestReport,
    find_request_file,
    load_decisions,
    now_iso,
    read_request_file,
    resolve_song_id,
)
from utils.database.song_request_case import ADD, REJECT, SongRequestCase, case_key, is_generic_title, song_key


def request_rows(session, model) -> dict:
    """"name:<song_key()>", "video:<id>" and "spotify:<id>" of every row of
    rejected_song_requests / settled_song_requests (`model`) -> its song_id
    (None for a rejection); the oldest row of each stays."""
    rows = {}
    for row in session.query(model).order_by(model.id).all():
        song_id = getattr(row, "song_id", None)
        for key in request_keys(row.artist, row.title, row.youtube_video_id, row.spotify_track_id):
            rows.setdefault(key, song_id)
    return rows


def request_keys(artist, title, video_id=None, track_id=None) -> list[str]:
    """What a request is recognised by. Not its names when they name no song
    (is_generic_title()) and it has a video."""
    named = not (video_id and is_generic_title(title))
    return [*([f"name:{song_key(artist, title)}"] if named else []), *([f"video:{video_id}"] if video_id else []),
            *([f"spotify:{track_id}"] if track_id else [])]


def reject_song_request(session, case: SongRequestCase, **extra) -> None:
    """The owner doesn't want the song: published in rejected_song_requests,
    one row per distinct way the phone named it; `extra` goes into the
    decision. The caller commits."""
    seen = set()
    for report in case.reports:
        row = (report.artist, report.title, report.youtube_video_id, report.spotify_track_id)
        if row in seen:
            continue
        seen.add(row)
        session.add(RejectedSongRequest(artist=report.artist, title=report.title,
                                        youtube_video_id=report.youtube_video_id,
                                        spotify_track_id=report.spotify_track_id, rejected_at=now_iso()))
    case.decide(REJECT, session, **extra)


# --------------------
# Requested songs that get deleted
# --------------------
# Leina Radio asks for a song once (any request it sent, answered or not,
# blocks asking again - app handoff musicdatabase-song-requests.md), and the
# trigger of migration 0024 drops a song's settled_song_requests rows with
# the song. So a requested song deleted plainly leaves its track outside the
# database for good: never asked for again, and never rejected unless
# MusicDatabase rejects it (2026-11-24, #6969 / #6970). Removing the settled
# row wouldn't make Leina Radio ask again, so the only answer is a rejection.
def reject_settled_requests(session, song_id: int, decisions: dict | None = None) -> int:
    """Song `song_id` is about to be deleted and the owner doesn't want it
    back: each request settled as it (settled_song_requests) is rejected the
    way reject_song_request() rejects one - its rows in rejected_song_requests,
    as the phone named it, the decision saved when `session` commits (the
    files and what it was added as kept from the old answer in `decisions`,
    default decisions.json) - and its settled rows removed. How many
    requests (one per artist + title); the caller deletes the song and
    commits."""
    rows = (session.query(SettledSongRequest).filter(SettledSongRequest.song_id == song_id)
            .order_by(SettledSongRequest.id).all())
    if not rows:
        return 0
    decisions = load_decisions() if decisions is None else decisions
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(case_key(row.artist, row.title, row.youtube_video_id), []).append(row)
    for key, group in groups.items():
        # A decision older than case_key() is under the names alone
        earlier = decisions.get(f"song:{key}") or decisions.get(f"song:{song_key(group[0].artist, group[0].title)}") or {}
        case = SongRequestCase([SongRequestReport(
            file_name="", title=row.title, artist=row.artist, album=None, year=None, duration_s=None,
            youtube_video_id=row.youtube_video_id, spotify_track_id=row.spotify_track_id, source="",
            requested_at=row.settled_at) for row in group])
        reject_song_request(session, case, deleted_song_id=song_id, files=earlier.get("files") or [],
                            **({"was_added_as": earlier["added_as"]} if earlier.get("added_as") else {}))
        for row in group:
            session.delete(row)
    # Before the song's deletion is flushed: its song_id_changes row fires the
    # trigger deleting these rows, and an ORM delete matching none then fails
    session.flush()
    return len(groups)


@dataclass
class DeletedSongRequest:
    """A request the owner added (or the automatic pass did) as a song that
    was deleted since, not merged: Leina Radio shows its track as outside
    the database and won't ask for it again."""
    case: SongRequestCase
    song_id: int  # the song it was added as
    added_as: dict  # the decision's added_as (artist, title, song_id)


def deleted_song_requests(session, decisions: dict | None = None) -> list[DeletedSongRequest]:
    """Every song request decisions.json (or `decisions`) records as added
    whose song is gone - song_id_changes followed (a merge is the kept song),
    the chain ending in a deletion or a song that isn't there - and that
    nothing answers since: no rejected_song_requests or settled_song_requests
    row by its names, video or Spotify track. Its reports are read from the
    request files the answer names (any inbox folder), else made of the
    decision's names. Never answered automatically. Order: decisions.json's."""
    decisions = load_decisions() if decisions is None else decisions
    added = [(key, entry) for key, entry in decisions.items()
             if key.startswith("song:") and isinstance(entry, dict) and entry.get("decision") == ADD
             and isinstance((entry.get("added_as") or {}).get("song_id"), int)]
    if not added:
        return []
    moved = {old: new for old, new in session.query(SongIdChange.old_song_id, SongIdChange.new_song_id)
             .order_by(SongIdChange.id)}
    known = request_rows(session, RejectedSongRequest), request_rows(session, SettledSongRequest)
    found = []
    for key, entry in added:
        song_id = entry["added_as"]["song_id"]
        current = resolve_song_id(song_id, moved)
        if current is not None and session.get(Song, current) is not None:
            continue
        reports = _reports_of_decision(key, entry)
        keys = [k for r in reports for k in request_keys(r.artist, r.title, r.youtube_video_id, r.spotify_track_id)]
        if any(k in rows for rows in known for k in keys):
            continue
        found.append(DeletedSongRequest(SongRequestCase(reports), song_id, entry["added_as"]))
    return found


def _decision_keys(row) -> tuple:
    """The key a request's or its row's decision is saved under, and the one
    older than case_key()."""
    return (f"song:{case_key(row.artist, row.title, row.youtube_video_id)}", f"song:{song_key(row.artist, row.title)}")


def _reports_of_decision(key: str, entry: dict) -> list[SongRequestReport]:
    """The reports of the case answered under `key` in the files `entry`
    names; one made of the answer's own names when none can be read."""
    reports = []
    for name in entry.get("files") or []:
        path = find_request_file(name) if isinstance(name, str) else None
        if path is None:
            continue
        request = read_request_file(path)
        if request.error or not request.supported:
            continue
        reports += [r for r in request.song_requests if key in _decision_keys(r)]
    if reports:
        return reports
    files = [name for name in entry.get("files") or [] if isinstance(name, str)]
    return [SongRequestReport(file_name=files[0] if files else "", title=entry.get("title") or "",
                              artist=entry.get("artist"), album=None, year=None, duration_s=None,
                              youtube_video_id=None, spotify_track_id=None, source="",
                              requested_at=entry.get("decided_at") or "")]


def reject_deleted_song_request(session, item: DeletedSongRequest) -> None:
    """The owner rejects a request whose song was deleted: as
    reject_song_request(), the answer replacing the old "added" one. The
    caller commits."""
    reject_song_request(session, item.case, deleted_song_id=item.song_id, was_added_as=item.added_as)


# --------------------
# Reopening a rejection
# --------------------
# A rejection made by mistake is undone from the review's menu ("Reopen
# rejected requests"): its rejected_song_requests rows go (so neither the
# automatic pass nor the review settles it as "rejected before", and the
# phone stops showing the track as rejected), its decisions.json entry moves
# into decisions_reopened_<date>.json - as was done by hand on 2026-11-18 and
# 2026-11-21 - and its file(s) from processed/ back to review/, so the next
# review asks about it again. Leina Radio won't ask for the song again by
# itself; the review does.
REOPENED_DECISIONS_FILE = "decisions_reopened_{date}.json"


@dataclass
class RejectedRequest:
    """One rejected song request as the menu lists it: its decision (None
    for rows no decision of decisions.json names) and the rows of
    rejected_song_requests answering it."""
    key: str  # the case's "song:<case_key()>", the decision's key
    entry: dict | None
    rows: list
    reports: list

    @property
    def artist(self) -> str | None:
        return (self.entry or {}).get("artist", self.rows[0].artist if self.rows else None)

    @property
    def title(self) -> str:
        return (self.entry or {}).get("title") or (self.rows[0].title if self.rows else "")

    @property
    def rejected_at(self) -> str:
        return ((self.entry or {}).get("decided_at")
                or max((row.rejected_at or "" for row in self.rows), default=""))

    @property
    def youtube_video_ids(self) -> list[str]:
        return list(dict.fromkeys([*(r.youtube_video_id for r in self.reports if r.youtube_video_id),
                                   *(row.youtube_video_id for row in self.rows if row.youtube_video_id)]))

    @property
    def files(self) -> list[str]:
        return [name for name in (self.entry or {}).get("files") or [] if isinstance(name, str)]


def rejected_requests(session, decisions: dict | None = None) -> list[RejectedRequest]:
    """Every rejected song request, newest first: each "rejected" answer of
    decisions.json (or `decisions`) with the rows answering it (by the names,
    videos or Spotify tracks of its reports, read from its files when they're
    there), then the rows no answer names, one item per artist + title."""
    decisions = load_decisions() if decisions is None else decisions
    rows = session.query(RejectedSongRequest).order_by(RejectedSongRequest.id).all()
    keys_of = {row.id: {*request_keys(row.artist, row.title, row.youtube_video_id, row.spotify_track_id),
                        *_decision_keys(row)} for row in rows}
    claimed, items = set(), []
    for key, entry in decisions.items():
        if not (key.startswith("song:") and isinstance(entry, dict) and entry.get("decision") == REJECT):
            continue
        reports = _reports_of_decision(key, entry)
        keys = {key,
                *(k for r in reports for k in request_keys(r.artist, r.title, r.youtube_video_id,
                                                            r.spotify_track_id))}
        mine = [row for row in rows if row.id not in claimed and keys_of[row.id] & keys]
        claimed |= {row.id for row in mine}
        items.append(RejectedRequest(key, entry, mine, reports))
    unclaimed: dict[str, list] = {}
    for row in rows:
        if row.id not in claimed:
            unclaimed.setdefault(_decision_keys(row)[0], []).append(row)
    items += [RejectedRequest(key, None, group, []) for key, group in unclaimed.items()]
    return sorted(items, key=lambda item: item.rejected_at, reverse=True)


def reopen_rejected_requests(session, items: list[RejectedRequest], today: str | None = None) -> list[str]:
    """Undo the rejections `items`: their rows deleted (committed here), then
    each decision moved into decisions_reopened_<today>.json and its files
    moved from processed/ back to review/. The names of the files moved. A
    file not in processed/ (still waiting, gone) is left where it is."""
    from datetime import date
    from utils.database.inbox_requests import PROCESSED, REVIEW, _move, move_decisions

    for item in items:
        for row in item.rows:
            session.delete(row)
    session.commit()
    move_decisions([item.key for item in items if item.entry is not None],
                   REOPENED_DECISIONS_FILE.format(date=today or date.today().isoformat()),
                   reopened_at=now_iso())
    moved = []
    for item in items:
        for name in item.files:
            path = find_request_file(name)
            if path is not None and path.parent.name == PROCESSED:
                _move(path, REVIEW)
                moved.append(name)
        mlog(f"Inbox request: song {item.artist} - {item.title} reopened ({len(item.rows)} rejected row(s) "
             f"removed, files back in review: {', '.join(item.files) or 'none'})")
    return moved
