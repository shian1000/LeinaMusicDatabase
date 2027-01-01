"""
Requests from the MusicDatabaseApp phone client: reading the inbox the
sharing server fills, deciding what is still worth asking about, and
applying the user's answers. The review screen is
utils/ui/inbox_request_review.py (Manage database -> "Resolve new requests");
nothing here asks anything, so a later intake can reuse it (ADR-0001).

Inbox (Settings.phone_inbox_dir, on the data drive):
- new/        - what the sharing server stored (PUT /inbox/<name>.db), not
                looked at yet. The automatic pass (inbox_auto.py) takes them
                from here.
- review/     - files the automatic pass couldn't settle on its own, waiting
                for the owner. new/ + review/ count towards the server's size
                limit, so only settling a file frees room for more.
- processed/  - files whose every row has been settled; kept, not deleted.
                The server answers a resend of one of these with 200.
- rejected/   - files that aren't readable request files.
- decisions.json - every answer given, keyed "<song id>:<dead video id>"
                (found links: "found:<song id>:<video id>").
                Only "kept" answers are looked up again: they leave the
                database unchanged, so without the record the same report
                (from a file still waiting on a skipped row, or another
                phone) would be asked about again.
- auto_checks.json - per case: the automatic pass's YouTube check and why it
                left the case to the owner, shown in the review.
- auto_report.json - what the automatic pass changed; main.py shows the
                entries not shown yet at startup.
- packages.json - the files imported from request packages (a .zip sent by
                hand, request_packages.py): file name -> the sender name
                typed on the phone, the package, when; also those fetched
                from the rented server (leina_server.py). Their user part is
                nobody's verified account, so RequestFile.sender is None for
                them (no permission ever applies) and the review shows them
                as from that name, from a package.

Videos found bad are kept in music.db's bad_youtube_videos (migration 0010),
which the phone reads too, so a later request naming one is turned down
without asking YouTube again (load_bad_videos()): for every song (removed,
doesn't play here, a dead link that was replaced) or for one song (the owner
turned it down or chose "N/A"). Choosing a video takes it off.

One request file is one SQLite file with a one-row `request` table and one
table per request type (app ADR 0005; format described in the app's
docs/handoffs/musicdatabase-outbox.md). Known types: dead_youtube_links,
field_corrections (handled in inbox_field_corrections.py),
found_youtube_links (inbox_found_links.py), song_requests
(inbox_song_requests.py), album_requests (inbox_album_requests.py) and
lyrics_offsets (lyrics_offsets.py, taken into lyrics.db as they come) and
recording_trims / recording_tracklists (recording_trims.py, taken as they come). A file with a
table this version doesn't know stays in new/, so a later version can still
handle that part.

A dead link report is settled without asking when:
- its song was deleted since the phone downloaded music.db;
- songs.youtube_video_id already holds another link or "N/A";
- the user kept that link after the report was made;
- a newer youtube_video_id correction of the song is in the same batch (the
  phone's user set the link by hand; that correction is asked about instead).
song_id follows merges through song_id_changes. Reports of the same
(song, dead video) from several files are asked about once. Suggestions
found bad before are left out (LinkCase.bad).
"""

import json
import os
import re
import sqlite3
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Callable

from sqlalchemy import event, or_
from sqlalchemy.orm import object_session

from config.constants import (
    ADDITIONAL_VIDEO_INBOX_REVIEW,
    BAD_VIDEO_NO_VIDEO_FOR_SONG,
    BAD_VIDEO_REASONS,
    BAD_VIDEO_REMOVED,
    BAD_VIDEO_REPLACED_DEAD_LINK,
    BAD_VIDEO_UNPLAYABLE,
    PHONE_REQUEST_FORMAT,
)
from settings import Settings, drive_unavailable_message, sharing_dir_available
from utils.common.project_names import search_title
from musicdatabase_core.file_tools import now_iso  # noqa: F401 - the inbox modules import it from here
from utils.common import decision_log
from utils.common.debug import flog, mlog
from utils.common.json_file import write_json
from utils.common.normalizer import normalize
from utils.database.additional_videos import add_additional_video, drop_additional_videos, song_for_video
from utils.database.datatables import BadYoutubeVideo, Song
from utils.database.latin_names import artist_match_synonyms
from utils.database.song_artists import song_artist_credits, song_main_artist_label
from utils.database.song_references import load_changes
from utils.database.playlist_sync import follow_song_id_changes
from utils.database.song_kinds import is_full_album
from config.constants import NO_VIDEO_SENTINEL
from musicdatabase_core.file_tools import connect_read_only
from musicdatabase_core.lyrics_timing import MAX_OFFSET_MS, RECORDING_KINDS
from musicdatabase_core.recording_tracklists import tracklist_problem
from musicdatabase_core.recording_trims import trim_problem

INBOX_DIR = Path(str(Settings.phone_inbox_dir)) if Settings.phone_inbox_dir else None
INBOX_DRIVE_MOUNT = Path(str(Settings.sharing_drive_mount)) if Settings.sharing_drive_mount else None
INBOX_SHARING_DIR = Path(str(Settings.sharing_dir)) if Settings.sharing_dir else None
NEW = "new"
VALID = "valid"
REVIEW = "review"
PROCESSED = "processed"
REJECTED = "rejected"
DECISIONS_FILE = "decisions.json"
# `by` of an answer the automatic pass gave (inbox_auto.py); the owner's have none
AUTO = "auto"
CHECKS_FILE = "auto_checks.json"
REPORT_FILE = "auto_report.json"
PACKAGES_FILE = "packages.json"
# The user part of a request file name - the server only takes a named file
# from that user's token, so it is a verified sender
_SENDER_RE = re.compile(r"^(?P<user>[a-z0-9][a-z0-9_-]{1,31})_\d{4}-\d{2}-\d{2}_")

DEAD_LINKS_TABLE = "dead_youtube_links"
FIELD_CORRECTIONS_TABLE = "field_corrections"
FOUND_LINKS_TABLE = "found_youtube_links"
SONG_REQUESTS_TABLE = "song_requests"
ALBUM_REQUESTS_TABLE = "album_requests"
LYRICS_OFFSETS_TABLE = "lyrics_offsets"
RECORDING_TRIMS_TABLE = "recording_trims"
RECORDING_TRACKLISTS_TABLE = "recording_tracklists"
KNOWN_TABLES = {"request", DEAD_LINKS_TABLE, FIELD_CORRECTIONS_TABLE, FOUND_LINKS_TABLE, SONG_REQUESTS_TABLE,
                ALBUM_REQUESTS_TABLE, LYRICS_OFFSETS_TABLE, RECORDING_TRIMS_TABLE, RECORDING_TRACKLISTS_TABLE}
# Android's SQLiteDatabase adds this to every file it creates (just the locale) -
# not a request, so it never keeps a file in the inbox
PLATFORM_TABLES = {"android_metadata"}

# Case statuses: OPEN needs an answer; the others are settled
OPEN = "open"
SONG_DELETED = "song deleted"
LINK_ALREADY_CHANGED = "link already changed"
ALREADY_KEPT = "link kept earlier"
LINK_SET_BY_HAND = "a newer link was set by hand"
DECIDED = "decided"

# Answers
USE_VIDEO = "replaced"
NO_VIDEO = "no_video"
KEEP = "kept"


@dataclass
class DeadLinkReport:
    file_name: str
    song_id: int
    title: str
    artist: str
    dead_video_id: str
    detected_at: str
    replacement_video_id: str | None = None
    replacement_title: str | None = None
    replacement_channel: str | None = None
    replacement_found_at: str | None = None


@dataclass
class FieldCorrection:
    """A value of music.db the user corrected on the phone (app handoff
    musicdatabase-field-corrections.md)."""
    file_name: str
    table_name: str
    row_id: int
    column_name: str
    old_value: object  # as the phone's music.db had it; None = empty
    new_value: object  # None = the user emptied the field
    song_id: int  # the song whose info it was corrected from
    title: str
    artist: str
    corrected_at: str


@dataclass
class FoundLinkReport:
    """A video the phone found for a song music.db had no link for (app
    handoff musicdatabase-found-youtube-links.md)."""
    file_name: str
    song_id: int
    title: str
    artist: str
    video_id: str
    video_title: str | None
    video_channel: str | None
    found_at: str


@dataclass
class SongRequestReport:
    """A song Leina Radio had that music.db didn't (app handoff
    musicdatabase-song-requests.md): a YouTube video, a Spotify track or a
    file on the phone, by its title and artist as the phone showed them."""
    file_name: str
    title: str
    artist: str | None  # None = the phone knew no artist
    album: str | None
    year: int | None
    duration_s: int | None
    youtube_video_id: str | None
    spotify_track_id: str | None
    source: str  # "youtube", "spotify" or "phone_file"
    requested_at: str


@dataclass
class AlbumRequestReport:
    """A whole album a song list on the phone named that music.db has neither
    as a full album nor by its songs (app hand-off
    musicdatabase-album-requests.md). The ids are only hints from the phone's
    quick lookup - maybe a deluxe edition, maybe another album."""
    file_name: str
    artist: str
    album: str
    year: int | None
    spotify_album_id: str | None
    youtube_playlist_id: str | None
    source: str  # "song_list_file"
    requested_at: str


@dataclass
class LyricsOffsetReport:
    """How far Leina Radio's user shifted a song's synced lines for one
    recording (docs/handoffs/lyrics-offsets-for-musicdatabaseapp.md)."""
    file_name: str
    song_id: int | None  # None = the song isn't in music.db (a song request names it)
    title: str
    artist: str | None
    recording_kind: str  # lyrics_timing.RECORDING_KINDS
    recording_id: str
    offset_ms: int
    synced_hash: str
    lrclib_id: int | None  # None = the lines came from the server
    set_at: str


@dataclass
class RecordingTrimReport:
    """Where the music of one recording starts and ends, as Leina Radio's
    user set it (app hand-off musicdatabase-recording-trims.md); both times
    None = the trim was cleared."""
    file_name: str
    song_id: int | None  # None = the song isn't in music.db (a song request names it)
    title: str
    artist: str | None
    recording_kind: str  # lyrics_timing.RECORDING_KINDS
    recording_id: str
    start_ms: int | None
    end_ms: int | None
    duration_ms: int | None
    set_at: str


@dataclass
class RecordingTracklistReport:
    """The songs inside one recording, as Leina Radio's user set them (app
    hand-off musicdatabase-recording-tracklists.md)."""
    file_name: str
    song_id: int | None  # the compilation's; None = it isn't in music.db
    title: str
    artist: str | None
    recording_kind: str  # lyrics_timing.RECORDING_KINDS
    recording_id: str
    tracks: str  # JSON (recording_tracklists.parse_tracks()); "[]" = the list was cleared
    duration_ms: int | None
    set_at: str


@dataclass
class RequestFile:
    path: Path
    format: int | None = None
    created_at: str | None = None
    user_name: str | None = None
    app: str | None = None
    dead_links: list[DeadLinkReport] = field(default_factory=list)
    field_corrections: list[FieldCorrection] = field(default_factory=list)
    found_links: list[FoundLinkReport] = field(default_factory=list)
    song_requests: list[SongRequestReport] = field(default_factory=list)
    album_requests: list[AlbumRequestReport] = field(default_factory=list)
    lyrics_offsets: list[LyricsOffsetReport] = field(default_factory=list)
    recording_trims: list[RecordingTrimReport] = field(default_factory=list)
    recording_tracklists: list[RecordingTracklistReport] = field(default_factory=list)
    unknown_tables: list[str] = field(default_factory=list)
    error: str | None = None  # not a readable request file
    package: dict | None = None  # packages.json's entry: imported from a request package

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def supported(self) -> bool:
        return self.error is None and self.format == PHONE_REQUEST_FORMAT

    @property
    def sender(self) -> str | None:
        """The logged-in user who sent it (from the file name); None =
        anonymous, or imported from a package (its name is only typed) or
        fetched from the rented server (whoever took it over could name a
        file after any account - ADR-0006)."""
        if self.package is not None:
            return None
        match = _SENDER_RE.match(self.name)
        return match.group("user") if match else None


class NamedRequestCase:
    """What a song's and an album's requests share (inbox_song_requests.
    SongRequestCase, inbox_album_requests.AlbumRequestCase): `reports`
    naming the same one, and the `status`."""
    TITLE_FIELD: str  # the report's field naming it: "title" / "album"
    SOURCE_LABELS: dict

    @property
    def pending(self) -> bool:
        return self.status == OPEN

    @property
    def latest(self):
        """The newest report (its spelling is shown and suggested)."""
        def when(report):
            t = parse_time(report.requested_at)
            return t.timestamp() if t else float("-inf")
        return max(self.reports, key=when)

    def _first(self, attribute):
        """The newest report's value, else any report's."""
        for report in [self.latest, *self.reports]:
            value = getattr(report, attribute)
            if value not in (None, ""):
                return value
        return None

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(self.SOURCE_LABELS.get(r.source, r.source) for r in self.reports))

    def decide(self, decision: str, session=None, **extra) -> None:
        """Settle the case, `decision` (and `extra`) kept with the names it was asked by."""
        field_name, latest = self.TITLE_FIELD, self.latest
        name = getattr(latest, field_name)
        save_decision(self.key, {
            "decision": decision,
            "artist": latest.artist,
            field_name: name,
            "decided_at": now_iso(),
            "files": sorted({r.file_name for r in self.reports if r.file_name}),
            **extra,
        }, session)
        self.status = DECIDED
        mlog(f"Inbox request: {self.key.partition(':')[0]} {latest.artist} - {name} -> {decision}")


@dataclass
class Replacement:
    video_id: str
    title: str | None = None
    channel: str | None = None


@dataclass
class LinkCase:
    """A song's YouTube link the phone wants set: a dead link replaced
    (DeadLinkCase) or a link found for a song without one
    (inbox_found_links.FoundLinkCase). Checked with YouTube the same way."""
    song_id: int | None  # after following merges; None = song deleted
    dead_video_id: str | None  # the link being replaced; None = the song had none
    reports: list
    song: Song | None = None
    status: str = OPEN
    # Filled by check_link_cases() (slow: YouTube)
    # False = the Data API says the dead link is gone; None = not rechecked
    # (the request already says it's dead - one request fewer to YouTube)
    dead_still_plays: bool | None = None
    # Suggested and newfound videos: True plays / False gone / None unknown
    plays: dict = field(default_factory=dict)
    # Those the Data API lists as a live / upcoming stream or 0 s long: never "plays"
    streams: list = field(default_factory=list)
    our_video_id: str | None = None
    # Our search didn't answer (yt-dlp timed out): our_video_id says nothing,
    # and the check isn't kept, so the next pass searches again
    search_failed: bool = False
    # Every checked video's {"title", "channel"} as YouTube's Data API lists them (none without it)
    videos: dict = field(default_factory=dict)
    checked_at: str | None = None  # when the above was filled; None = not checked
    auto_note: str | None = None  # why the automatic pass left it to the owner
    # The phone's videos found bad before (bad_youtube_videos): video id -> why
    bad: dict = field(default_factory=dict)

    @property
    def pending(self) -> bool:
        """Keeps its files in new/."""
        return self.status == OPEN

    def all_replacements(self) -> list[Replacement]:
        """Every video the phone named for the song, known bad ones too."""
        raise NotImplementedError

    @property
    def replacements(self) -> list[Replacement]:
        """The phone's videos worth considering."""
        return [r for r in self.all_replacements() if r.video_id not in self.bad]

    @property
    def bad_replacements(self) -> list[Replacement]:
        return [r for r in self.all_replacements() if r.video_id in self.bad]

    def find_bad(self, bad_videos) -> None:
        self.bad = {r.video_id: why for r in self.all_replacements()
                    if (why := bad_videos.why(r.video_id, self.song_id))}

    @property
    def title_differs(self) -> bool:
        """The phone showed another title for this id (e.g. renamed, or merged into another song)."""
        return reported_title_differs(self.song, self.reports)


@dataclass
class DeadLinkCase(LinkCase):
    """One (song, dead video) pair, from however many reports."""

    @property
    def key(self) -> str:
        return _decision_key(self.song_id, self.dead_video_id)

    def all_replacements(self) -> list[Replacement]:
        seen = {}
        for report in self.reports:
            vid = report.replacement_video_id
            if vid and vid != self.dead_video_id and vid not in seen:
                seen[vid] = Replacement(vid, report.replacement_title, report.replacement_channel)
        return list(seen.values())


def reported_title_differs(song, reports) -> bool:
    """Whether a report showed the song under another title than it has now
    (renamed, or merged into another song); False without a song."""
    if song is None:
        return False
    return any(normalize(r.title or "") != normalize(song.title or "") for r in reports)


def _decision_key(song_id, video_id) -> str:
    return f"{song_id}:{video_id}"


# ==================== inbox ====================

def inbox_available() -> bool:
    # Never create inbox folders under an unmounted mount point (system disk)
    return INBOX_DIR is not None and sharing_dir_available(INBOX_DRIVE_MOUNT, INBOX_SHARING_DIR)


def inbox_unavailable_message() -> str:
    return drive_unavailable_message(INBOX_DRIVE_MOUNT, INBOX_SHARING_DIR)


def _request_paths(folder: str) -> list[Path]:
    if not inbox_available():
        return []
    directory = INBOX_DIR / folder
    if not directory.is_dir():
        return []
    # Dot files are uploads still being written by the server
    return sorted(p for p in directory.iterdir()
                  if p.is_file() and p.suffix == ".db" and not p.name.startswith("."))


def find_request_file(name: str) -> Path | None:
    """The request file of that name in whichever inbox folder holds it
    (processed/ first - where a settled request's file is), else None."""
    if not inbox_available() or not name or Path(name).name != name:
        return None
    for folder in (PROCESSED, REVIEW, VALID, NEW):
        path = INBOX_DIR / folder / name
        if path.is_file():
            return path
    return None


def new_request_paths() -> list[Path]:
    """Request files no step has settled yet (new/ and valid/), oldest name
    first; [] when the data drive isn't there."""
    return sorted(_request_paths(NEW) + _request_paths(VALID), key=lambda path: path.name)


def review_request_paths() -> list[Path]:
    """Request files the automatic pass left to the owner (review/)."""
    return _request_paths(REVIEW)


def count_new_requests() -> int:
    """Request files not settled yet: new/ and review/."""
    try:
        return len(new_request_paths()) + len(review_request_paths())
    except OSError:
        return 0


def _columns(conn, table: str) -> set:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _with_ids(row, positions, table: str, columns) -> tuple:
    """The row with the id columns at `positions` as int. SQLite keeps any
    type in any column, and an id stored as text ("12") would never match a
    song, so the case would be closed as gone. A digit string is taken as
    its number; anything else that isn't NULL makes the file unreadable
    (ValueError)."""
    row = list(row)
    for i in positions:
        value = row[i]
        if value is None or (isinstance(value, int) and not isinstance(value, bool)):
            continue
        if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
            row[i] = int(value.strip())
            continue
        raise ValueError(f"{table}.{columns[i]} {value!r} isn't a whole number")
    return tuple(row)


def offset_report_readable(report: LyricsOffsetReport) -> bool:
    """The row's values have the types and sizes the hand-off names (a kind
    of recording this version doesn't know is still readable)."""
    def text(value, longest=1000):
        return isinstance(value, str) and 0 < len(value) <= longest
    return (text(report.title) and (report.artist is None or text(report.artist))
            and text(report.recording_kind, 32) and text(report.recording_id, 64) and text(report.set_at, 64)
            and isinstance(report.offset_ms, int) and abs(report.offset_ms) <= MAX_OFFSET_MS
            and text(report.synced_hash, 64) and re.fullmatch(r"[0-9a-f]{64}", report.synced_hash) is not None
            and (report.song_id is None or report.song_id > 0)
            and (report.lrclib_id is None or report.lrclib_id > 0))


def _recording_problem(request: "RequestFile", report: RecordingTrimReport | RecordingTracklistReport) -> str | None:
    """Why a trim's or tracklist's row can't be taken (the core's trim_problem()
    / tracklist_problem() plus the texts' types), or None."""
    def text(value, longest=1000):
        return isinstance(value, str) and 0 < len(value) <= longest
    if not (text(report.title) and (report.artist is None or text(report.artist)) and text(report.set_at, 64)
            and (report.song_id is None or report.song_id > 0)):
        return ": an unreadable row"
    if isinstance(report, RecordingTracklistReport):
        problem = tracklist_problem(report.recording_kind, report.recording_id, report.tracks,
                                    report.duration_ms, report.set_at)
    else:
        problem = trim_problem(report.recording_kind, report.recording_id, report.start_ms, report.end_ms,
                               report.duration_ms, report.set_at)
    return f": {problem}" if problem else None


def _offset_problem(request: "RequestFile", report: LyricsOffsetReport) -> str | None:
    if not offset_report_readable(report):
        return " has an unreadable row"
    if report.recording_kind not in RECORDING_KINDS:
        # A later kind of recording: kept for the version that knows it
        request.unknown_tables.append(f"{LYRICS_OFFSETS_TABLE} ({report.recording_kind})")
    return None


@dataclass(frozen=True)
class _RequestTable:
    """How one table of a request file is read: its columns are `report`'s
    fields after file_name, in that order."""
    name: str
    into: str  # the RequestFile list its rows go to
    report: type
    optional: tuple = ()  # columns a file may lack (read as NULL)
    ids: tuple = ()  # columns _with_ids() reads as whole numbers
    problem: Callable | None = None  # (request, report) -> what makes the file unreadable

    @property
    def columns(self) -> list[str]:
        return [f.name for f in fields(self.report)][1:]


_REQUEST_TABLES = (
    _RequestTable(DEAD_LINKS_TABLE, "dead_links", DeadLinkReport, ids=("song_id",), optional=(
        "replacement_video_id", "replacement_title", "replacement_channel", "replacement_found_at")),
    _RequestTable(FIELD_CORRECTIONS_TABLE, "field_corrections", FieldCorrection, ids=("row_id", "song_id")),
    _RequestTable(FOUND_LINKS_TABLE, "found_links", FoundLinkReport, ids=("song_id",),
                  optional=("video_title", "video_channel")),
    _RequestTable(SONG_REQUESTS_TABLE, "song_requests", SongRequestReport, optional=(
        "artist", "album", "year", "duration_s", "youtube_video_id", "spotify_track_id")),
    _RequestTable(ALBUM_REQUESTS_TABLE, "album_requests", AlbumRequestReport,
                  optional=("year", "spotify_album_id", "youtube_playlist_id")),
    _RequestTable(LYRICS_OFFSETS_TABLE, "lyrics_offsets", LyricsOffsetReport, ids=("song_id", "offset_ms", "lrclib_id"),
                  optional=("song_id", "artist", "lrclib_id"), problem=_offset_problem),
    _RequestTable(RECORDING_TRIMS_TABLE, "recording_trims", RecordingTrimReport, ids=("song_id",),
                  optional=("song_id", "artist", "start_ms", "end_ms", "duration_ms"), problem=_recording_problem),
    _RequestTable(RECORDING_TRACKLISTS_TABLE, "recording_tracklists", RecordingTracklistReport, ids=("song_id",),
                  optional=("song_id", "artist", "duration_ms"), problem=_recording_problem),
)


def read_request_file(path: Path) -> RequestFile:
    """Read one request file without changing it. Never raises for a bad file:
    RequestFile.error says what's wrong."""
    request = RequestFile(path=path, package=package_entry(path.name))
    try:
        conn = connect_read_only(path, immutable=True)
        # Someone else's file: its views and triggers may not call functions
        # with side effects
        conn.execute("PRAGMA trusted_schema=OFF")
    except sqlite3.Error as exc:
        request.error = f"can't open: {exc}"
        return request
    try:
        _read_tables(conn, request)
    except sqlite3.Error as exc:
        request.error = f"unreadable: {exc}"
    except ValueError as exc:
        request.error = str(exc)
    finally:
        conn.close()
    return request


def _read_tables(conn, request: RequestFile) -> None:
    """Fill `request` from its file; ValueError says what makes it unreadable."""
    tables = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    if "request" not in tables:
        raise ValueError("no request table")
    rows = conn.execute("SELECT format, created_at, user_name, app FROM request").fetchall()
    if len(rows) != 1:
        raise ValueError(f"request table has {len(rows)} rows, expected 1")
    request.format, request.created_at, request.user_name, request.app = rows[0]
    request.unknown_tables = sorted(t for t in tables if t not in KNOWN_TABLES and t not in PLATFORM_TABLES)
    if request.format != PHONE_REQUEST_FORMAT:
        return
    for table in _REQUEST_TABLES:
        if table.name not in tables:
            continue
        have = _columns(conn, table.name)
        if missing := [c for c in table.columns if c not in have and c not in table.optional]:
            raise ValueError(f"{table.name} lacks {', '.join(missing)}")
        select = ", ".join(c if c in have else "NULL" for c in table.columns)
        positions = [table.columns.index(c) for c in table.ids]
        for row in conn.execute(f"SELECT {select} FROM {table.name}"):
            report = table.report(request.name, *_with_ids(row, positions, table.name, table.columns))
            if table.problem and (problem := table.problem(request, report)):
                raise ValueError(f"{table.name}{problem}")
            getattr(request, table.into).append(report)


def read_new_requests() -> list[RequestFile]:
    """The first step: a readable file in new/ moves to valid/, and only what's
    in valid/ goes on to the next steps (the owner's rule, ADR-0006). A file
    that can't be read comes back with its error and never reaches valid/."""
    unreadable = []
    for path in _request_paths(NEW):
        request = read_request_file(path)
        if request.error is None:
            _move(path, VALID)
        else:
            unreadable.append(request)
    return sorted(unreadable + [read_request_file(path) for path in _request_paths(VALID)],
                  key=lambda request: request.name)


def read_review_requests() -> list[RequestFile]:
    return [read_request_file(path) for path in review_request_paths()]


def _move(path: Path, folder: str) -> Path:
    target_dir = INBOX_DIR / folder
    if path.parent == target_dir:
        return path
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / path.name
    n = 1
    while target.exists():
        target = target_dir / f"{path.stem}.{n}{path.suffix}"
        n += 1
    os.replace(path, target)
    return target


def reject_request_file(request: RequestFile) -> Path:
    flog(f"Inbox request {request.name} rejected: {request.error}")
    return _move(request.path, REJECTED)


def set_aside_unreadable(requests: list[RequestFile]) -> tuple[list[RequestFile], list[tuple[RequestFile, Path]]]:
    """(the readable requests, [(unreadable one, where its file was moved)])."""
    rejected = [(request, reject_request_file(request)) for request in requests if request.error]
    return [request for request in requests if not request.error], rejected


# ==================== request packages ====================

def package_files() -> dict:
    """packages.json: request file name -> {"sender", "package", "imported_at"},
    with "leina_server" for one fetched from there (leina_server.py)."""
    if INBOX_DIR is None:
        return {}
    return _load_json(PACKAGES_FILE, {})


def package_entry(name: str) -> dict | None:
    # _move() names a clash "<stem>.1.db"; it's still that package's file
    entry = package_files().get(re.sub(r"\.\d+\.db$", ".db", name))
    return entry if isinstance(entry, dict) else None


def origin_text(entry: dict) -> str:
    """How a packages.json entry's file got here, for the review."""
    return "fetched from the Leina server" if entry.get("leina_server") else "imported from a package"


def record_package_files(entries: dict) -> None:
    files = _load_json(PACKAGES_FILE, {}, for_update=True)
    files.update(entries)
    _save_json(PACKAGES_FILE, files)


def describe_files(names) -> str:
    """The request files' names for the review, a package's marked with its sender."""
    packages = package_files()
    labels = []
    for name in sorted(names):
        entry = packages.get(re.sub(r"\.\d+\.db$", ".db", name))
        if isinstance(entry, dict):
            labels.append(f"{name} (from {entry.get('sender') or 'no name'}, {origin_text(entry)})")
        else:
            labels.append(name)
    return ", ".join(labels)


# ==================== decisions ====================

class InboxFileError(Exception):
    """An inbox JSON file is there but can't be read: it's never overwritten,
    so its history (the owner's decisions, the automatic pass's report) isn't lost."""


def _load_json(name: str, default, for_update: bool = False):
    """The file's value, `default` when there's none. An unreadable file reads
    as `default` too, except `for_update` (about to be written back): then
    InboxFileError, the file left as it is."""
    if INBOX_DIR is None:  # no SHARING_DIR: no inbox, nothing recorded
        return default
    path = INBOX_DIR / name
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        problem = str(exc)
    else:
        if isinstance(value, type(default)):
            return value
        problem = f"not a JSON {type(default).__name__}"
    if for_update:
        raise InboxFileError(f"{path} can't be read ({problem}) - left as it is, nothing written to it. "
                             "Fix it or move it away, then try again.")
    flog(f"Inbox: {path} can't be read ({problem}), taken as empty")
    return default


def _save_json(name: str, value) -> None:
    write_json(INBOX_DIR / name, value, atomic=True)


def load_decisions() -> dict:
    return _load_json(DECISIONS_FILE, {})


_PENDING_DECISIONS = "inbox_pending_decisions"


def save_decision(key: str, entry: dict, session=None) -> None:
    """Record the answer for `key`. With `session` (the music.db session
    holding the change it decided), only once that session commits: written
    before a commit that then failed, the case would count as answered while
    music.db lacks the change, and the next pass would drop the request as
    answered earlier. A rollback forgets it. An unreadable decisions.json
    stops it here, before anything is committed (InboxFileError)."""
    if session is None:
        _write_decisions({key: entry})
        return
    _load_json(DECISIONS_FILE, {}, for_update=True)
    if _PENDING_DECISIONS not in session.info:
        session.info[_PENDING_DECISIONS] = {}
        event.listen(session, "after_commit", _write_pending_decisions)
        event.listen(session, "after_rollback", _drop_pending_decisions)
    session.info[_PENDING_DECISIONS][key] = entry


def _write_decisions(entries: dict) -> None:
    decisions = _load_json(DECISIONS_FILE, {}, for_update=True)
    decisions.update(entries)
    _save_json(DECISIONS_FILE, decisions)
    # The owner's answers, with why the automatic pass left each one
    owners = {key: entry for key, entry in entries.items() if not entry.get("by")}
    if owners:
        checks = _load_json(CHECKS_FILE, {})
        for key, entry in owners.items():
            # A found link's answer is keyed by the case and the video
            check = checks.get(key) or checks.get(key.rsplit(":", 1)[0]) or {}
            decision_log.record("request", case=key, auto_note=check.get("note"),
                                **({"facts": check["facts"]} if check.get("facts") else {}), **entry)


def move_decisions(keys: list[str], file_name: str, **extra) -> int:
    """Take the answers for `keys` out of decisions.json into `file_name`
    (next to it, merged with what it holds, each entry with `extra` added) -
    a reopened case is then asked again. How many moved. An unreadable file
    stops it before anything is written (InboxFileError)."""
    decisions = _load_json(DECISIONS_FILE, {}, for_update=True)
    moved = {key: {**decisions[key], **extra} for key in keys if key in decisions}
    if not moved:
        return 0
    kept = _load_json(file_name, {}, for_update=True)
    kept.update(moved)
    _save_json(file_name, kept)
    _save_json(DECISIONS_FILE, {key: entry for key, entry in decisions.items() if key not in moved})
    return len(moved)


def _write_pending_decisions(session) -> None:
    pending = session.info.get(_PENDING_DECISIONS)
    if not pending:
        return
    entries = dict(pending)
    pending.clear()
    try:
        _write_decisions(entries)
    except (InboxFileError, OSError) as exc:
        # music.db is committed already: raising here would look like the
        # commit failed. The cases are then asked about again.
        flog(f"Inbox: decisions {', '.join(entries)} not recorded: {exc}")
        print(f"Warning: the answers were saved in the database, but not in {DECISIONS_FILE}: {exc}")


def _drop_pending_decisions(session) -> None:
    session.info.get(_PENDING_DECISIONS, {}).clear()


# ==================== the automatic pass's notes ====================

def save_case_checks(cases: list, merge: bool = False) -> None:
    """Remember each case's YouTube check (links, and YouTube link
    corrections) and auto_note, for the review. `cases`: link and field
    correction cases. `merge`: keep what the entry holds besides (the
    automatic pass's facts - mdcli saves a check it made for the review)."""
    checks = _load_json(CHECKS_FILE, {})
    for case in cases:
        earlier = checks.get(case.key) if merge else None
        entry = {**(earlier if isinstance(earlier, dict) else {}), "note": getattr(case, "auto_note", None)}
        if getattr(case, "auto_facts", None):
            entry["facts"] = case.auto_facts  # for the decision log, with the owner's answer
        if getattr(case, "checked_at", None):
            entry.update(checked_at=case.checked_at, plays=case.plays)
        if isinstance(case, LinkCase) and case.search_failed:
            entry.pop("checked_at", None)  # searched again next time
        elif isinstance(case, LinkCase) and case.checked_at:
            entry.update(our_video_id=case.our_video_id, dead_still_plays=case.dead_still_plays,
                         streams=case.streams, videos=case.videos)
        checks[case.key] = entry
    _save_json(CHECKS_FILE, checks)


def load_case_checks(cases: list, max_age_hours: float) -> None:
    """Fill auto_note, and a case's YouTube check while it's younger than
    `max_age_hours` (an older one is left unchecked, to be checked again)."""
    checks = _load_json(CHECKS_FILE, {})
    for case in cases:
        entry = checks.get(case.key)
        if not isinstance(entry, dict):
            continue
        case.auto_note = entry.get("note")
        if not hasattr(case, "checked_at") or not entry.get("checked_at"):
            continue
        checked = parse_time(entry["checked_at"])
        if checked is None or (datetime.now().astimezone() - checked).total_seconds() > max_age_hours * 3600:
            continue
        case.checked_at = entry["checked_at"]
        case.plays = entry.get("plays") or {}
        if isinstance(case, LinkCase):
            case.our_video_id = entry.get("our_video_id")
            case.dead_still_plays = entry.get("dead_still_plays")
            case.streams = entry.get("streams") or []
            case.videos = entry.get("videos") or {}


def add_auto_report(entries: list[dict], shown: bool = False) -> None:
    """Append what the automatic pass changed (each {"text", ...});
    `shown` = the owner has seen it already (the pass ran in the app). Also
    what the automation's clean-ups changed (auto_resolve_requests.py)."""
    if not entries or INBOX_DIR is None:
        return
    report = _load_json(REPORT_FILE, [], for_update=True)
    # "log": what only the automation log keeps (automation_log.request_entries())
    report += [{**{k: v for k, v in entry.items() if k != "log"}, "shown": shown} for entry in entries]
    _save_json(REPORT_FILE, report)


def auto_report(unshown_only: bool = False) -> list[dict]:
    return [e for e in _load_json(REPORT_FILE, [])
            if isinstance(e, dict) and not (unshown_only and e.get("shown"))]


def mark_auto_report_shown() -> None:
    report = _load_json(REPORT_FILE, [], for_update=True)
    if any(isinstance(e, dict) and not e.get("shown") for e in report):
        _save_json(REPORT_FILE, [{**e, "shown": True} if isinstance(e, dict) else e for e in report])


def parse_time(value: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    # A time without an offset is taken as this machine's local time
    return parsed if parsed.tzinfo else parsed.astimezone()


def _kept_after_reports(decision: dict | None, reports: list[DeadLinkReport]) -> bool:
    if not decision or decision.get("decision") != KEEP:
        return False
    decided = parse_time(decision.get("decided_at"))
    detected = [t for t in (parse_time(r.detected_at) for r in reports) if t]
    # A report made after the user kept the link means it may have died since
    return decided is not None and all(t <= decided for t in detected)


# ==================== videos found bad ====================

def merged_song_ids() -> dict:
    """song_id_changes as {old id: new id, or None = deleted}."""
    return {old: new for _, old, new in load_changes()}


def _reason_label(reason: str | None) -> str:
    return BAD_VIDEO_REASONS.get(reason, reason or "found bad before")


class BadVideos:
    """music.db's bad_youtube_videos as read once per pass. A video is bad for
    every song (song_id NULL) or for one song (wrong for it, not broken);
    song_id is kept current through merges by a trigger (migration 0010)."""

    def __init__(self, rows):
        self.gone = {}
        self.wrong = {}
        for row in rows:
            if row.song_id is None:
                self.gone[row.video_id] = row.reason
            else:
                self.wrong.setdefault(row.song_id, {})[row.video_id] = row.reason

    def why(self, video_id: str | None, song_id: int | None = None) -> str | None:
        """Why this video is no good (for this song), as shown, or None."""
        if not video_id:
            return None
        if video_id in self.gone:
            return _reason_label(self.gone[video_id])
        if song_id is not None and video_id in self.wrong.get(song_id, {}):
            return _reason_label(self.wrong[song_id][video_id])
        return None


def load_bad_videos(session) -> BadVideos:
    return BadVideos(session.query(BadYoutubeVideo).all())


def mark_bad_videos(session, video_ids, reason: str, song_id: int | None = None) -> int:
    """Remember these videos as bad (a BAD_VIDEO_REASONS code): for every
    song, or with `song_id` only for that song (then it stops being that
    song's additional video too). A row already there stays.
    The caller commits. Returns how many were added."""
    video_ids = [v for v in dict.fromkeys(video_ids) if v and v != NO_VIDEO_SENTINEL]
    if not video_ids:
        return 0
    query = session.query(BadYoutubeVideo.video_id).filter(BadYoutubeVideo.video_id.in_(video_ids))
    query = query.filter(BadYoutubeVideo.song_id.is_(None) if song_id is None
                         else BadYoutubeVideo.song_id == song_id)
    there = {v for (v,) in query}
    added = [v for v in video_ids if v not in there]
    if song_id is not None:
        drop_additional_videos(session, video_ids, song_id)  # not that song's video after all
    for video_id in added:
        session.add(BadYoutubeVideo(video_id=video_id, song_id=song_id, reason=reason, marked_at=now_iso()))
    if added:
        mlog(f"Inbox: bad video(s) {', '.join(added)}{f' for song {song_id}' if song_id else ''}: {reason}")
    return len(added)


def unmark_bad_video(session, video_id: str | None, song_id: int | None) -> None:
    """The owner chose or kept this video for this song: it's not bad (for
    every song either - they know better than a check that said it doesn't
    play). The caller commits."""
    if not video_id:
        return
    session.query(BadYoutubeVideo).filter(
        BadYoutubeVideo.video_id == video_id,
        or_(BadYoutubeVideo.song_id.is_(None), BadYoutubeVideo.song_id == song_id),
    ).delete(synchronize_session=False)


# ==================== cases ====================

def resolve_song_id(song_id: int, merged_into: dict) -> int | None:
    """The id this song has now: followed through merges, None if deleted
    (playlist_sync.follow_song_id_changes(), the one rule)."""
    return follow_song_id_changes(song_id, merged_into)


def links_set_by_hand(requests: list[RequestFile], merged_into: dict) -> dict:
    """{current song id: when its newest songs.youtube_video_id correction
    was made (None = unreadable time)} from these files - the phone's user
    set the link by hand, which says more than an older dead link or found
    link report of that song (app handoff musicdatabase-youtube-links-by-hand.md)."""
    newest = {}
    for request in requests:
        if not request.supported:
            continue
        for report in request.field_corrections:
            if report.table_name != "songs" or report.column_name != "youtube_video_id" or report.row_id is None:
                continue
            song_id = resolve_song_id(report.row_id, merged_into)
            if song_id is None:
                continue
            made = parse_time(report.corrected_at)
            if song_id not in newest or (newest[song_id] is not None and (made is None or made > newest[song_id])):
                newest[song_id] = made
    return newest


def superseded_by_hand(set_at: dict, song_id, report_times) -> bool:
    """A link report of this song is older than the link its user set by
    hand (an unreadable time counts as older than the correction)."""
    if song_id not in set_at:
        return False
    corrected = set_at[song_id]
    if corrected is None:
        return True
    return all(t is None or t <= corrected for t in (parse_time(x) for x in report_times))


def group_link_reports(session, requests: list[RequestFile], reports_of, key_of, new_case) -> tuple[list, dict]:
    """Every supported file's reports (`reports_of(request)`) grouped into
    cases by `key_of(current song id, report)`, `new_case(song id, report)`
    making one, its song loaded - SONG_DELETED when it's gone. Order: first
    report first. Also links_set_by_hand() of these files."""
    merged_into = merged_song_ids()
    cases: dict = {}
    for request in requests:
        if not request.supported:
            continue
        for report in reports_of(request):
            song_id = resolve_song_id(report.song_id, merged_into)
            key = key_of(song_id, report)
            if key not in cases:
                cases[key] = new_case(song_id, report)
            cases[key].reports.append(report)
    for case in cases.values():
        case.song = session.get(Song, case.song_id) if case.song_id is not None else None
        if case.song is None:
            case.status = SONG_DELETED
    return list(cases.values()), links_set_by_hand(requests, merged_into)


def collect_dead_link_cases(session, requests: list[RequestFile]) -> list[DeadLinkCase]:
    """Group every supported file's dead link reports by (current song, dead
    video) and settle what needs no answer. Order: first report first."""
    cases, set_by_hand = group_link_reports(
        session, requests, lambda request: request.dead_links,
        lambda song_id, r: (song_id, r.dead_video_id) if song_id is not None else (None, r.song_id, r.dead_video_id),
        lambda song_id, r: DeadLinkCase(song_id, r.dead_video_id, []))
    bad_videos = load_bad_videos(session)
    decisions = load_decisions()
    for case in cases:
        if case.status == SONG_DELETED:
            continue
        if case.song.youtube_video_id and case.song.youtube_video_id != case.dead_video_id:
            # Fixed already, or "N/A". An empty link stays open: the phone's
            # video may still be worth taking.
            case.status = LINK_ALREADY_CHANGED
        elif _kept_after_reports(decisions.get(case.key), case.reports):
            case.status = ALREADY_KEPT
        elif superseded_by_hand(set_by_hand, case.song_id,
                                [r.replacement_found_at or r.detected_at for r in case.reports]):
            case.status = LINK_SET_BY_HAND
        else:
            case.find_bad(bad_videos)
    return cases


def check_link_cases(cases: list[LinkCase], on_case=None) -> dict:
    """Find our own candidate for every case (dead links and found links) and
    check whether the candidates
    play, asking YouTube as little as possible - yt-dlp gets rate-limited and
    then hits a "confirm you're not a bot" wall (2026-10-13):
    1. our matcher's search (yt-dlp), per case - the phone's matcher has less
       to go on (app ADR 0003), so ours is a second opinion;
    2. one Data API call for every id at once (videos_exist_via_api(), no
       bot wall): a "gone" there is final;
    3. yt-dlp only for suggested/newfound ids the API didn't rule out, once
       per id - the API lists some videos YouTube won't play. A live,
       upcoming or 0-second stream (case.streams) isn't asked: it counts as
       unknown (None), never as playing - an ended stream is listed fine.
    The dead link itself isn't played again; only the API's answer is kept.
    A video found bad before is never our candidate, and what this finds gone
    or not playing goes to bad_youtube_videos, so the phones learn it
    with the next copy of music.db. The caller commits, right away (the
    checks are slow) - but the read-only `mdcli requests list`, whose checks
    mark_checked_videos() takes from auto_checks.json later.
    `on_case(i, case)` is called before each search, for progress. Fills
    checked_at, and `videos` (each video's YouTube title and channel, from
    the same API call), so save_case_checks() can keep them for the review.
    Returns counts for the screen: {"api": bool, "blocked": n, "marked": n}
    (n videos newly found bad)."""
    from utils.youtube.manage_youtube_playlists import (
        SearchUnavailable, search_video_ytdlp, video_playability, videos_exist_via_api,
    )

    if not cases:
        return {"api": False, "blocked": 0, "marked": 0}
    session = object_session(cases[0].song)
    bad_videos = load_bad_videos(session)
    for i, case in enumerate(cases, 1):
        if on_case:
            on_case(i, case)
        song = case.song
        case.search_failed = False
        try:
            found = search_video_ytdlp(
                song_main_artist_label(song), search_title(song),
                artist_synonyms=artist_match_synonyms(song.artist), language=song.language,
                artist_credits=song_artist_credits(song), title_latin=song.title_latin,
                full_album=is_full_album(song) and not song.project_id, raise_unavailable=True,
            )
        except Exception as exc:
            case.search_failed = True
            flog(f"Search for inbox request {song.artist.name} - {song.title} failed: {exc}")
            found = None
        if found == case.dead_video_id or bad_videos.why(found, case.song_id):
            found = None
        case.our_video_id = found

    candidates = [[r.video_id for r in case.replacements] + ([case.our_video_id] if case.our_video_id else [])
                  for case in cases]
    streams, details = set(), {}
    checked = [case.dead_video_id for case in cases if case.dead_video_id] + [v for ids in candidates for v in ids]
    # Videos found bad before only for their titles: not marked again
    api = videos_exist_via_api(checked + [r.video_id for case in cases for r in case.bad_replacements],
                               streams=streams, details=details)
    known = {}
    blocked = 0
    for case, ids in zip(cases, candidates):
        case.videos = {v: {key: details[v][key] for key in ("title", "channel")} for v in [case.dead_video_id, *ids, *(r.video_id for r in case.bad_replacements)]
                       if v in details}
        if api is not None and api.get(case.dead_video_id) is False:
            case.dead_still_plays = False
        case.streams = [v for v in ids if v in streams]
        for video_id in ids:
            if video_id not in known:
                if api is not None and api.get(video_id) is False:
                    known[video_id] = False
                elif video_id in streams:
                    known[video_id] = None
                else:
                    answer = video_playability(video_id)
                    if answer is None:
                        blocked += 1
                        # Listed by the API is the best we know then
                        answer = True if api is not None and api.get(video_id) else None
                    known[video_id] = answer
            case.plays[video_id] = known[video_id]
        case.checked_at = now_iso()

    removed = [v for v, exists in (api or {}).items() if exists is False and v in checked]
    marked = mark_bad_videos(session, removed, BAD_VIDEO_REMOVED)
    marked += mark_bad_videos(session, [v for v, plays in known.items() if plays is False and v not in removed],
                              BAD_VIDEO_UNPLAYABLE)
    return {"api": api is not None, "blocked": blocked, "marked": marked}


def mark_checked_videos(cases: list[LinkCase]) -> None:
    """Remembers in bad_youtube_videos what an earlier check, loaded by
    load_case_checks(), found not playing (one already there stays). The
    caller commits."""
    for case in cases:
        session = object_session(case.song)
        if case.dead_still_plays is False:
            mark_bad_videos(session, [case.dead_video_id], BAD_VIDEO_REMOVED)
        mark_bad_videos(session, [v for v, plays in case.plays.items() if plays is False], BAD_VIDEO_UNPLAYABLE)


def videos_correct_together(case: LinkCase) -> list[str]:
    """The videos of this case that can be saved together as the song's:
    Leina Radio's and our search's, without one that doesn't play here or is
    another song's video (a video belongs to one song)."""
    session = object_session(case.song)
    videos = []
    for video_id in dict.fromkeys([r.video_id for r in case.replacements]
                                  + ([case.our_video_id] if case.our_video_id else [])):
        owner = song_for_video(session, video_id)
        if case.plays.get(video_id) is not False and (owner is None or owner.id == case.song_id):
            videos.append(video_id)
    return videos


def set_link_decision(case: LinkCase, decision: str, video_id: str | None, bad_ids: list) -> bool:
    """USE_VIDEO (`video_id` becomes the link) or NO_VIDEO ("N/A", `bad_ids`
    marked bad for the song) on the case's song. False for any other
    decision, which the caller handles."""
    session = object_session(case.song)
    if decision == USE_VIDEO:
        if not video_id:
            raise ValueError("USE_VIDEO needs a video id")
        case.song.youtube_video_id = video_id
        unmark_bad_video(session, video_id, case.song_id)
    elif decision == NO_VIDEO:
        case.song.youtube_video_id = NO_VIDEO_SENTINEL
        mark_bad_videos(session, bad_ids, BAD_VIDEO_NO_VIDEO_FOR_SONG, case.song_id)
    else:
        return False
    return True


def record_link_decision(case: LinkCase, key: str, decision: str, video_id: str | None, by: str | None,
                         additional, **extra) -> None:
    """After the song's link is set: the link isn't repeated among its
    additional videos, the other videos marked correct join them, and the
    answer is saved under `key` (`extra` added to it)."""
    session = object_session(case.song)
    if video_id:
        drop_additional_videos(session, [video_id], case.song_id)
    for other in additional:
        add_additional_video(session, case.song, other, ADDITIONAL_VIDEO_INBOX_REVIEW)
    save_decision(key, {
        "decision": decision,
        "video_id": video_id,
        **({"additional_video_ids": list(additional)} if additional else {}),
        **extra,
        "decided_at": now_iso(),
        "files": sorted({r.file_name for r in case.reports}),
        **({"by": by} if by else {}),
    }, session)
    case.status = DECIDED


def apply_dead_link_decision(case: DeadLinkCase, decision: str, video_id: str | None = None,
                             by: str | None = None, additional=()) -> None:
    """Change the song's link as the user decided and record the answer
    (`by` = "auto" for the automatic pass). `additional`: other videos marked
    correct, with USE_VIDEO or KEEP. The caller commits the music session."""
    session = object_session(case.song)
    if decision == KEEP:
        unmark_bad_video(session, case.dead_video_id, case.song_id)
    elif set_link_decision(case, decision, video_id, [r.video_id for r in case.all_replacements()]):
        mark_bad_videos(session, [case.dead_video_id], BAD_VIDEO_REPLACED_DEAD_LINK)
    else:
        raise ValueError(f"Unknown decision {decision!r}")
    record_link_decision(case, case.key, decision, video_id, by, additional)
    mlog(f"Inbox request: song {case.song_id} dead link {case.dead_video_id} -> {decision} {video_id or ''}")


def finish_request_files(requests: list[RequestFile], cases: list,
                         left_to: str | None = None) -> tuple[list, list]:
    """Move every file with nothing left to answer to processed/, the rest
    to `left_to` (REVIEW for the automatic pass) or nowhere. `cases`: every
    case of every type (anything with `.reports` and `.pending`).
    Returns (moved, left) as RequestFiles."""
    open_reports = {id(report) for case in cases if case.pending for report in case.reports}
    moved, left = [], []
    for request in requests:
        if request.error is not None:
            continue
        done = (request.supported and not request.unknown_tables
                and not any(id(report) in open_reports
                            for report in request.dead_links + request.field_corrections
                            + request.found_links + request.song_requests + request.album_requests
                            + request.lyrics_offsets + request.recording_trims
                            + request.recording_tracklists))
        if done:
            request.path = _move(request.path, PROCESSED)
            moved.append(request)
        else:
            if left_to:
                request.path = _move(request.path, left_to)
            left.append(request)
    return moved, left
