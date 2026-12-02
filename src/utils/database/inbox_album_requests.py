"""
Whole albums Leina Radio asked to have added (the `album_requests` table of a
request file, app hand-off docs/handoffs/musicdatabase-album-requests.md,
answer docs/handoffs/album-requests-for-musicdatabaseapp.md): a song list on
the phone named "Artist - Album [album]" and music.db had neither that full
album nor songs of it. Nothing here asks anything (ADR-0001); the review is
utils/ui/inbox_request_review.py, the fetching utils/ui/album_tracks_review.py.

Never automatic: the owner fetches the album (its tracklist looked up, the
missing songs added with their places), skips it for later, or rejects it. A
rejected album goes to music.db's rejected_album_requests (migration 0029),
which the phone reads, so it doesn't ask for it again.

Cases: one per album, by normalized artist + album, from every report of
every file. Settled without asking (the automatic pass too):
- it was rejected before (a rejected_album_requests row with the same names);
- music.db has it whole already: the artist's album row of that title with
  as many songs as its albums.total_tracks, or the artist's full album
  recording of that title (the phone's music.db was older).
"""

from dataclasses import dataclass

from config.constants import SINGLES_ALBUM
from utils.common.debug import mlog
from utils.common.normalizer import normalize
from utils.database.album_tracks import find_album_row, song_count
from utils.database.datatables import RejectedAlbumRequest, Song
from utils.database.inbox_requests import (
    DECIDED,
    OPEN,
    AlbumRequestReport,
    RequestFile,
    load_decisions,
    now_iso,
    parse_time,
    save_decision,
)
from utils.database.song_kinds import is_full_album

ALREADY_IN_DATABASE = "already in the database"
REJECTED_BEFORE = "rejected before"

# decisions
FETCHED = "fetched"
REJECT = "rejected"

SOURCE_LABELS = {"song_list_file": "a song list file in Leina Radio"}


def album_request_key(artist: str | None, album: str | None) -> str:
    # The names as sent, never sanitize()d: the case id decisions are saved
    # under ("album:<key>") and how rejected_album_requests rows are matched
    return f"{normalize(artist or '')}|{normalize(album or '')}"


@dataclass
class AlbumRequestCase:
    """Every request for one album (same artist and album)."""
    reports: list
    status: str = OPEN
    note: str | None = None  # why it was settled without asking
    auto_note: str | None = "a whole album is always the owner's to fetch"  # for the review (save_case_checks())

    @property
    def pending(self) -> bool:
        return self.status == OPEN

    @property
    def key(self) -> str:
        return f"album:{album_request_key(self.latest.artist, self.latest.album)}"

    @property
    def latest(self) -> AlbumRequestReport:
        def when(report):
            t = parse_time(report.requested_at)
            return t.timestamp() if t else float("-inf")
        return max(self.reports, key=when)

    def _first(self, attribute):
        for report in [self.latest, *self.reports]:
            value = getattr(report, attribute)
            if value not in (None, ""):
                return value
        return None

    @property
    def year(self) -> int | None:
        return self._first("year")

    @property
    def spotify_album_id(self) -> str | None:
        return self._first("spotify_album_id")

    @property
    def youtube_playlist_id(self) -> str | None:
        return self._first("youtube_playlist_id")

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(SOURCE_LABELS.get(r.source, r.source) for r in self.reports))


def _rejected_keys(session) -> set:
    return {album_request_key(artist, album)
            for artist, album in session.query(RejectedAlbumRequest.artist, RejectedAlbumRequest.album)}


def album_in_database(session, artist_name: str, album_title: str) -> bool:
    """music.db has the album whole: a full album recording of the artist with
    that title, or the artist's album row with as many songs as its total."""
    from utils.discoveries.import_engine import find_matching_artist
    artist = find_matching_artist(artist_name, session)
    if artist is None:
        return False
    wanted = normalize(album_title)
    if any(is_full_album(song) and normalize(song.title) == wanted
           for song in session.query(Song).filter(Song.artist_id == artist.id)):
        return True
    album = find_album_row(session, artist, album_title)
    return (album is not None and album.title != SINGLES_ALBUM and album.total_tracks is not None
            and song_count(session, album) >= album.total_tracks)


def collect_album_request_cases(session, requests: list[RequestFile]) -> list[AlbumRequestCase]:
    """One case per album asked for in `requests`, those settled without asking
    (module docstring) marked DECIDED with their note; an album decided
    earlier (decisions.json) is left out."""
    grouped = {}
    for request in requests:
        if not request.supported:
            continue
        for report in request.album_requests:
            if report.artist and report.album:
                grouped.setdefault(album_request_key(report.artist, report.album), []).append(report)
    decisions = load_decisions()
    rejected = _rejected_keys(session)
    cases = []
    for key, reports in grouped.items():
        case = AlbumRequestCase(reports)
        if case.key in decisions:
            case.status, case.note = DECIDED, decisions[case.key].get("decision")
        elif key in rejected:
            case.status, case.note = DECIDED, REJECTED_BEFORE
        elif album_in_database(session, case.latest.artist, case.latest.album):
            case.status, case.note = DECIDED, ALREADY_IN_DATABASE
        cases.append(case)
    return cases


def reject_album_request(session, case: AlbumRequestCase) -> None:
    """The owner doesn't want the album: published in rejected_album_requests
    (one row per spelling the phone sent); the decision is saved when
    `session` commits (the caller commits)."""
    seen = set()
    for report in case.reports:
        row = (report.artist, report.album)
        if row in seen:
            continue
        seen.add(row)
        session.add(RejectedAlbumRequest(artist=report.artist, album=report.album,
                                         spotify_album_id=report.spotify_album_id, rejected_at=now_iso()))
    _decided(case, REJECT, session)


def mark_album_fetched(session, case: AlbumRequestCase, artist: str, album: str, song_ids: list[int]) -> None:
    """The album was fetched as `artist` - `album`: `song_ids` are its songs now."""
    _decided(case, FETCHED, session, fetched_as={"artist": artist, "album": album, "song_ids": sorted(song_ids)})


def _decided(case: AlbumRequestCase, decision: str, session=None, **extra) -> None:
    save_decision(case.key, {
        "decision": decision,
        "artist": case.latest.artist,
        "album": case.latest.album,
        "decided_at": now_iso(),
        "files": sorted({r.file_name for r in case.reports if r.file_name}),
        **extra,
    }, session)
    case.status = DECIDED
    mlog(f"Inbox request: album {case.latest.artist} - {case.latest.album} -> {decision}")
