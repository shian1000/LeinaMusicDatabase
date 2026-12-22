"""
Field corrections from the phone (the `field_corrections` table of a request
file, app handoff docs/handoffs/musicdatabase-field-corrections.md): the user
corrected a value of music.db in the phone's song info. Never applied without
review - Manage database -> "Resolve new requests"
(utils/ui/inbox_request_review.py) asks; nothing here asks anything (ADR-0001).
Reading the files, decisions.json and moving finished files are shared with
dead link reports (inbox_requests.py).

Cases: reports are grouped by (table, current row, column) - repeats of one
field from several files are asked about once, and the newest `corrected_at`
is the value offered. songs ids follow merges through song_id_changes;
artists and albums have no such log, so a row that's gone (merged or
deleted) settles the case. Settled without asking:
- the row is gone;
- the database already holds the new value;
- the owner answered that field after the newest report was made.
Still asked, but flagged: the value changed since the phone's music.db
(`changed_since`), or the song no longer has that artist / album.

Applying is an ordinary edit through the ORM, so the album listener does
what it does after any edit: a corrected songs.album moves the song to the
album row of the new name (or the owner renames the whole album instead,
rename_album()), and a corrected albums.title retitles its songs' album text.
Latin forms (title_latin / name_latin, utils/database/latin_names.py) are
plain text fields; a one-song "Singles" album copies its song's form through
the same listener. A renamed title or name keeps its Latin form -
latin_form_to_check() lets the review point at it.

A genre (songs.genre, migration 0013) is stored in the database's spelling
(genres.clean_genres(): trimmed, repeats dropped, known synonyms mapped), so
"Synthpop , Indie Pop" is offered and saved as "synth-pop, indie pop".

A song's kind (songs.kind, migration 0014): "full_album" marks a row that is
really a whole album, empty makes it a song again (app handoff
song-kind-for-musicdatabaseapp.md). Applied through song_kinds.set_song_kind(),
which also files a full album with no album under its own title.

YouTube links set by hand (app handoff musicdatabase-youtube-links-by-hand.md):
songs.youtube_video_id (a video id, "N/A" or empty) and
songs.music_video_youtube_id (a video id or empty, migration 0012). The phone
plays / opens its user's link at once and keeps doing so until music.db's
value stops being the old_value - a rejected one keeps that phone on the
user's link. Accepting a youtube_video_id is a manual pick: the video comes
off bad_youtube_videos, and the owner may have the replaced video remembered
as wrong for the song. check_correction_videos() asks YouTube whether the
new videos play, for the automatic pass and the review. A newer
youtube_video_id correction settles older dead link / found link reports of
that song (inbox_requests.links_set_by_hand()).

The song's artist (songs.artist_id, app handoff
musicdatabase-song-artist.md): the phone sends the artist id it had as
old_value and the NAME of the artist the song really is by as new_value. It
is not a rename - an Artist row is shared by all its songs - but crediting
this one song to another artist (artist_reassignment.set_primary_artist()):
an existing one of that name (artist_choices()) or a new one. The old artist
keeps its other songs; one left with none is the review's question. Taken
back, new_value is the old artist's name: ALREADY_SET as soon as the song's
artist is called that.

A cover (app handoff musicdatabase-cover-songs.md): songs.covered_artist_id
comes like songs.artist_id, the covered artist's NAME as new_value, or NULL =
not a cover of an artist; answered with the same decisions, applied by
covers.set_covered_artist() - an existing artist of that name, else a new one
(it may have no songs of its own). Never the song's own artist
(covered_artist_error()). songs.covered_title is plain text
(covers.set_covered_title()). The title is never touched; a song left with
neither is no cover, and loses its translated-cover mark.

A version (app handoff musicdatabase-song-versions.md): songs.version_kind is
one of constants.VERSION_KINDS or empty = not a version, applied by
versions.correct_version_kind(), which finds the original and cuts a marker
left in the title. songs.version_label is plain text, only for a version
(version_label_error()): a song's kind is settled before its label, and
emptying the kind empties the label (settled_meanwhile()).

An artists.name correction (a rename of the row, all its songs) whose new
name doesn't resemble the old one ("Paramore" -> "David Byrne") is more
likely meant as "this song is another artist's": the review then offers
crediting only the correction's song to that artist first
(credit_target_song()), and the automatic pass never saves it.

Taking a correction back: the phone sends a newer report with new_value ==
old_value. It's ALREADY_SET, and that is recorded in decisions.json as of the
newest report, so an older report of the field waiting in another file (in
review/ while the takeback is in new/) is then ANSWERED_EARLIER, never
offered on its own.
"""

from dataclasses import dataclass, field

from config.constants import ALBUM_TYPE_SINGLE, ALBUM_TYPES, BAD_VIDEO_WRONG_FOR_SONG, SONG_KINDS, VERSION_KINDS
from utils.common.debug import mlog
from utils.common.language_names import clean_language
from utils.common.normalizer import normalize
from utils.common.text_utils import title_resembles
from utils.database.albums import album_key, album_twin, rename_album
from utils.database.artist_reassignment import artists_named, set_primary_artist
from utils.database.covers import set_covered_artist, set_covered_title
from utils.database.datatables import Album, Artist, Song
from utils.database.genres import clean_genres, set_song_genre
from utils.database.inbox_requests import (
    DECIDED,
    FieldCorrection,
    RequestFile,
    load_bad_videos,
    load_decisions,
    mark_bad_videos,
    now_iso,
    parse_time,
    reported_title_differs,
    resolve_song_id,
    AUTO,
    save_decision,
    unmark_bad_video,
)
from utils.database.latin_names import LATIN_COLUMNS, artist_own_names, latin_of
from utils.database.song_artists import count_artist_songs, song_all_artists
from utils.database.song_kinds import set_song_kind
from utils.database.song_references import load_changes
from utils.database.versions import correct_version_kind
from config.constants import NO_VIDEO_SENTINEL
from utils.youtube.manage_youtube_playlists import extract_video_id

TABLES = {"songs": Song, "artists": Artist, "albums": Album}

TEXT = "text"
INTEGER = "integer"
ALBUM_TYPE = "album type"
YOUTUBE_LINK = "youtube link"  # a video id or NO_VIDEO_SENTINEL
MUSIC_VIDEO = "music video"  # a video id
GENRE = "genre"  # comma-separated genres, see utils/database/genres.py
SONG_KIND = "song kind"  # constants.SONG_KINDS, empty = an ordinary song
VERSION_KIND = "version kind"  # constants.VERSION_KINDS, empty = not a version
ARTIST = "artist"  # an artist's name: the song is credited to that artist
COVERED_ARTIST = "covered artist"  # an artist's name: the song is a cover of that artist
VIDEO_KINDS = (YOUTUBE_LINK, MUSIC_VIDEO)

# What the phone may correct: (table, column) -> (kind, may be emptied).
# Nothing else is ever sent; anything else is kept for a later version.
FIELDS = {
    ("songs", "title"): (TEXT, False),
    ("songs", "title_latin"): (TEXT, True),
    ("songs", "album"): (TEXT, True),
    ("songs", "language"): (TEXT, True),
    ("songs", "year"): (INTEGER, True),
    ("songs", "track_number"): (INTEGER, True),
    ("songs", "disc_number"): (INTEGER, True),
    ("songs", "youtube_video_id"): (YOUTUBE_LINK, True),
    ("songs", "music_video_youtube_id"): (MUSIC_VIDEO, True),
    ("songs", "genre"): (GENRE, True),
    ("songs", "kind"): (SONG_KIND, True),
    ("songs", "artist_id"): (ARTIST, False),
    ("songs", "covered_artist_id"): (COVERED_ARTIST, True),
    ("songs", "covered_title"): (TEXT, True),
    ("songs", "version_kind"): (VERSION_KIND, True),
    ("songs", "version_label"): (TEXT, True),
    ("artists", "name"): (TEXT, False),
    ("artists", "name_latin"): (TEXT, True),
    ("artists", "origin"): (TEXT, True),
    ("artists", "synonyms"): (TEXT, True),
    ("albums", "title"): (TEXT, False),
    ("albums", "title_latin"): (TEXT, True),
    ("albums", "year"): (INTEGER, True),
    ("albums", "type"): (ALBUM_TYPE, True),
}

FIELD_LABELS = {
    ("songs", "title"): "title",
    ("songs", "title_latin"): "song title in Latin letters",
    ("songs", "album"): "album",
    ("songs", "language"): "language",
    ("songs", "year"): "year",
    ("songs", "track_number"): "track number",
    ("songs", "disc_number"): "disc number",
    ("songs", "youtube_video_id"): "YouTube video",
    ("songs", "music_video_youtube_id"): "music video",
    ("songs", "genre"): "song genre",
    ("songs", "kind"): "song or full album",
    ("songs", "artist_id"): "song's artist",
    ("songs", "covered_artist_id"): "covered artist",
    ("songs", "covered_title"): "original's title",
    ("songs", "version_kind"): "kind of version",
    ("songs", "version_label"): "version's marker",
    ("artists", "name"): "artist's name",
    ("artists", "name_latin"): "artist's name in Latin letters",
    ("artists", "origin"): "artist's origin",
    ("artists", "synonyms"): "artist's synonyms",
    ("albums", "title"): "album's title",
    ("albums", "title_latin"): "album title in Latin letters",
    ("albums", "year"): "album's year",
    ("albums", "type"): "album's type",
}

# Case statuses: OPEN needs an answer, UNSUPPORTED is kept for a later
# version (both keep their files in new/); the rest are settled
OPEN = "open"
UNSUPPORTED = "field this version can't correct"
ROW_GONE = "no longer in the database"
ALREADY_SET = "database already has that value"
ANSWERED_EARLIER = "answered earlier"

# Answers
ACCEPT = "accepted"
EDIT = "edited"
RENAME_ALBUM = "renamed album"  # a songs.album correction applied to its whole album
MERGE_ARTIST = "merged artist"  # an artists.name correction naming another artist
# A songs.artist_id / covered_artist_id correction, value = the existing Artist
MOVE_TO_ARTIST = "credited to artist"
# The same, value = the new artist's name
NEW_ARTIST = "credited to new artist"
REJECT = "rejected"


def coerce_field_value(table: str, column: str, value):
    """(value as it would be stored, error or None). Text is trimmed, "" is
    empty; integers may come as digit strings."""
    kind, nullable = FIELDS[(table, column)]
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            value = None
    if value is None:
        return (None, None) if nullable else (None, "can't be empty")
    if kind == INTEGER:
        if isinstance(value, bool):
            return None, f"{value!r} isn't a number"
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, str) and value.lstrip("-").isdigit():
            value = int(value)
        if not isinstance(value, int):
            return None, f"{value!r} isn't a whole number"
        return value, None
    value = str(value)
    if kind == GENRE:
        return clean_genres(value), None
    if kind in VIDEO_KINDS:
        if kind == YOUTUBE_LINK and value == NO_VIDEO_SENTINEL:
            return value, None
        # The phone sends bare ids; a link is accepted for the owner's own edit
        video_id = extract_video_id(value)
        if video_id is None:
            return None, f"{value!r} isn't a YouTube video id or link"
        return video_id, None
    if kind == ALBUM_TYPE and value not in ALBUM_TYPES:
        return None, f"{value!r} isn't one of {', '.join(ALBUM_TYPES)}"
    if kind == SONG_KIND and value not in SONG_KINDS:
        return None, f"{value!r} isn't one of {', '.join(SONG_KINDS)} (or empty for a song)"
    if kind == VERSION_KIND and value not in VERSION_KINDS:
        return None, f"{value!r} isn't one of {', '.join(VERSION_KINDS)} (or empty: not a version)"
    return value, None


def same_value(a, b, column: str | None = None) -> bool:
    """Equal as stored values: empty == empty, 1990 == "1990", text exact
    (a case-only fix is a real correction); a language as its codes, so
    Leina Radio's "Polish" is the stored "pol"."""
    if column == "language":
        a, b = clean_language(a), clean_language(b)
    a = a.strip() if isinstance(a, str) else a
    b = b.strip() if isinstance(b, str) else b
    a = None if a == "" else a
    b = None if b == "" else b
    if a is None or b is None:
        return a is b
    return str(a) == str(b)


def _decision_key(table: str, row_id, column: str) -> str:
    return f"field:{table}:{row_id}:{column}"


@dataclass
class FieldCorrectionCase:
    """One field of one row, from however many reports (oldest first)."""
    table_name: str
    row_id: int | None  # current id; None = the row is gone
    column_name: str
    reports: list[FieldCorrection]
    row: object = None  # the Song / Artist / Album
    song: Song | None = None  # where the newest report was made from, after merges
    status: str = OPEN
    auto_note: str | None = None  # why the automatic pass left it to the owner
    # YouTube columns: why the new video was found bad before (for this song)
    bad: str | None = None
    # Filled by check_correction_videos(): {video id: True plays / False gone / None unknown}
    plays: dict = field(default_factory=dict)
    checked_at: str | None = None

    @property
    def latest(self) -> FieldCorrection:
        return self.reports[-1]

    @property
    def label(self) -> str:
        return FIELD_LABELS.get((self.table_name, self.column_name),
                                f"{self.table_name}.{self.column_name}")

    @property
    def key(self) -> str:
        return _decision_key(self.table_name, self.row_id, self.column_name)

    @property
    def pending(self) -> bool:
        return self.status in (OPEN, UNSUPPORTED)

    @property
    def current(self):
        return getattr(self.row, self.column_name) if self.row is not None else None

    @property
    def new_value(self):
        return coerce_field_value(self.table_name, self.column_name, self.latest.new_value)[0]

    @property
    def error(self) -> str | None:
        """The phone's value can't be stored as it is (only editing is offered)."""
        value, error = coerce_field_value(self.table_name, self.column_name, self.latest.new_value)
        return error or covered_artist_error(self, value) or version_label_error(self, value)

    @property
    def is_video(self) -> bool:
        """One of the YouTube link columns."""
        return FIELDS.get((self.table_name, self.column_name), (None,))[0] in VIDEO_KINDS

    @property
    def is_artist(self) -> bool:
        """songs.artist_id: the value is an artist's name, not the id."""
        return (self.table_name, self.column_name) == ("songs", "artist_id")

    @property
    def is_covered_artist(self) -> bool:
        """songs.covered_artist_id: an artist's name too, or empty."""
        return (self.table_name, self.column_name) == ("songs", "covered_artist_id")

    @property
    def names_artist(self) -> bool:
        """Either: the value names the artist to put on the song."""
        return self.is_artist or self.is_covered_artist

    @property
    def video_id(self) -> str | None:
        """The video the correction sets (not "N/A" or empty), else None."""
        if not self.is_video or self.error:
            return None
        value = self.new_value
        return value if value and value != NO_VIDEO_SENTINEL else None

    @property
    def changed_since(self) -> bool:
        """The database's value isn't the one the phone had any more (fixed
        here already, or another phone's correction)."""
        return not same_value(self.current, self.latest.old_value, self.column_name)

    @property
    def earlier_values(self) -> list:
        """Other values older reports asked for (the newest wins)."""
        seen = []
        for report in self.reports[:-1]:
            if not same_value(report.new_value, self.latest.new_value, self.column_name) and \
                    not any(same_value(report.new_value, v, self.column_name) for v in seen):
                seen.append(report.new_value)
        return seen

    @property
    def title_differs(self) -> bool:
        """The phone showed another title for the song (renamed, or merged)."""
        return reported_title_differs(self.song, self.reports)

    @property
    def not_on_song(self) -> bool:
        """The artist / album is no longer that song's - row_id may not be
        what the user meant."""
        if self.song is None or self.row is None:
            return False
        if self.table_name == "artists":
            return self.row not in song_all_artists(self.song)
        if self.table_name == "albums":
            return self.song.album_id != self.row.id
        return False


def _answered_after(decision: dict | None, reports: list[FieldCorrection]) -> bool:
    if not decision:
        return False
    decided = parse_time(decision.get("decided_at"))
    made = [t for t in (parse_time(r.corrected_at) for r in reports) if t]
    return decided is not None and len(made) == len(reports) and all(t <= decided for t in made)


def _report_order(report: FieldCorrection):
    made = parse_time(report.corrected_at)
    return (made is not None, made.timestamp() if made else 0.0, report.file_name)


def collect_field_correction_cases(session, requests: list[RequestFile]) -> list[FieldCorrectionCase]:
    """Group every supported file's field corrections by (table, current
    row, column) and settle what needs no answer. Order: as first reported."""
    merged_into = {old: new for _, old, new in load_changes()}
    decisions = load_decisions()
    cases: dict[tuple, FieldCorrectionCase] = {}
    for request in requests:
        if not request.supported:
            continue
        for report in request.field_corrections:
            row_id = report.row_id
            if report.table_name == "songs" and row_id is not None:
                row_id = resolve_song_id(row_id, merged_into)
            key = ((report.table_name, row_id, report.column_name) if row_id is not None
                   else (report.table_name, "gone", report.row_id, report.column_name))
            case = cases.get(key)
            if case is None:
                case = cases[key] = FieldCorrectionCase(report.table_name, row_id, report.column_name, [])
            case.reports.append(report)

    bad_videos = None
    for case in cases.values():
        case.reports.sort(key=_report_order)
        model = TABLES.get(case.table_name)
        if (case.table_name, case.column_name) not in FIELDS:
            case.status = UNSUPPORTED
            continue
        case.row = session.get(model, case.row_id) if case.row_id is not None else None
        song_id = resolve_song_id(case.latest.song_id, merged_into) if case.latest.song_id is not None else None
        case.song = session.get(Song, song_id) if song_id is not None else None
        if case.row is None:
            case.status = ROW_GONE
        elif case.error is None and holds(case, case.new_value):
            case.status = ALREADY_SET
            _record_already_set(decisions, case)
        elif _answered_after(decisions.get(case.key), case.reports):
            case.status = ANSWERED_EARLIER
        elif case.column_name == "youtube_video_id" and case.video_id:
            if bad_videos is None:
                bad_videos = load_bad_videos(session)
            case.bad = bad_videos.why(case.video_id, case.row_id)
    return _kinds_before_labels(list(cases.values()))


def _kinds_before_labels(cases: list[FieldCorrectionCase]) -> list[FieldCorrectionCase]:
    """`cases` with each song's version_kind before its version_label, which
    only a version can have."""
    place = {id(case): float(i) for i, case in enumerate(cases)}
    kinds = {c.row_id: c for c in cases if c.column_name == "version_kind" and c.row_id is not None}
    for label in cases:
        kind = kinds.get(label.row_id) if label.column_name == "version_label" else None
        if kind is not None:
            place[id(kind)] = min(place[id(kind)], place[id(label)] - 0.5)
    return sorted(cases, key=lambda case: place[id(case)])


def _called(artist: Artist | None, name) -> bool:
    """`artist` is called `name`, normalized, Latin form and transliterations too."""
    wanted = normalize(name or "")
    return artist is not None and bool(wanted) and wanted in {normalize(n) for n in artist_own_names(artist)}


def holds(case: FieldCorrectionCase, value) -> bool:
    """The database already has `value` (for songs.artist_id /
    covered_artist_id: that artist is called that; an empty covered artist:
    there's none)."""
    if case.names_artist:
        artist = replaced_artist(case)
        return artist is None if value is None else _called(artist, value)
    return same_value(case.current, value, case.column_name)


def covered_artist_error(case: FieldCorrectionCase, name) -> str | None:
    """Why `name` can't be the song's covered artist: it's the song's own."""
    if not case.is_covered_artist or case.row is None or not _called(case.row.artist, name):
        return None
    return f'"{name}" is the song\'s own artist'


def version_label_error(case: FieldCorrectionCase, label) -> str | None:
    """Why the song can't have the version marker `label`: it's no version."""
    if case.column_name != "version_label" or case.row is None or label is None or case.row.version_kind:
        return None
    return "the song isn't marked as a version"


def settled_meanwhile(case: FieldCorrectionCase) -> bool:
    """An open version_label case the answer to the song's version_kind has
    settled: no version, no marker. Marked so, never asked about."""
    if case.column_name != "version_label" or case.status != OPEN or case.error or not holds(case, case.new_value):
        return False
    case.status = ALREADY_SET
    return True


def _record_already_set(decisions: dict, case: FieldCorrectionCase) -> None:
    """Remember that the database held the newest report's value, as of that
    report: an older report of the field in a file read another time (a
    taken-back correction waiting in review/) is then answered earlier."""
    made = parse_time(case.latest.corrected_at)
    if made is None:
        return
    when = made.isoformat(timespec="seconds")
    previous = decisions.get(case.key) or {}
    previous_time = parse_time(previous.get("decided_at"))
    if previous_time is not None and previous_time >= made:
        return
    entry = {"decision": ALREADY_SET, "value": case.new_value, "decided_at": when,
             "files": sorted({r.file_name for r in case.reports}), "by": AUTO}
    decisions[case.key] = entry
    save_decision(case.key, entry)


# ==================== YouTube links ====================

def check_correction_videos(cases: list[FieldCorrectionCase]) -> dict:
    """Whether the videos open YouTube link corrections set play: one Data
    API call for all (its "gone" is final), yt-dlp for the rest, once per
    video - as check_link_cases() does. Fills plays / checked_at. Returns
    {"api": bool, "blocked": n} for the screen."""
    from utils.youtube.manage_youtube_playlists import video_playability, videos_exist_via_api

    cases = [c for c in cases if c.video_id]
    if not cases:
        return {"api": False, "blocked": 0}
    api = videos_exist_via_api([c.video_id for c in cases])
    known, blocked = {}, 0
    for case in cases:
        video_id = case.video_id
        if video_id not in known:
            if api is not None and api.get(video_id) is False:
                known[video_id] = False
            else:
                answer = video_playability(video_id)
                if answer is None:
                    blocked += 1
                    answer = True if api is not None and api.get(video_id) else None
                known[video_id] = answer
        case.plays = {video_id: known[video_id]}
        case.checked_at = now_iso()
    return {"api": api is not None, "blocked": blocked}


def replaced_video(case: FieldCorrectionCase, value) -> str | None:
    """For a youtube_video_id answer: the video it replaces (one to maybe
    remember as wrong for the song), or None (none, "N/A", the same one)."""
    if case.column_name != "youtube_video_id" or case.row is None:
        return None
    current = case.current
    if not current or current == NO_VIDEO_SENTINEL or same_value(current, value):
        return None
    return current


# ==================== what an answer would touch ====================

def artist_twins(session, case: FieldCorrectionCase, name) -> list[Artist]:
    """Other artists already called `name` (normalized) - renaming makes
    the same artist spelt twice, for the owner to merge."""
    if case.table_name != "artists" or case.column_name != "name" or not name:
        return []
    wanted = normalize(name)
    return [a for a in session.query(Artist).filter(Artist.id != case.row.id).all()
            if normalize(a.name or "") == wanted]


def credit_target_song(case: FieldCorrectionCase) -> Song | None:
    """The song a MOVE_TO_ARTIST / NEW_ARTIST answer credits to another
    artist: a songs.artist_id / covered_artist_id correction's row, or for an artists.name
    correction the song it was made from, when this artist is that song's
    primary one (the phone may send a rename where only the song was meant).
    None when the case can't be answered that way."""
    if case.names_artist:
        return case.row
    if (case.table_name, case.column_name) == ("artists", "name") and case.row is not None \
            and case.song is not None and case.song.artist_id == case.row.id:
        return case.song
    return None


def rename_looks_like_other_artist(case: FieldCorrectionCase, name) -> bool:
    """An artists.name correction to a name that doesn't resemble the
    current one - not a spelling fix but, most likely, the song being
    another artist's."""
    if (case.table_name, case.column_name) != ("artists", "name") or case.row is None or not name:
        return False
    return not title_resembles(case.row.name or "", name, allow_subtitle=False)


def artist_choices(session, case: FieldCorrectionCase, name) -> list[Artist]:
    """For crediting the song to an artist called `name` (credit_target_song()):
    the existing artists of that name, oldest first. None of them: a new
    artist would be made."""
    song = credit_target_song(case)
    if song is None or not name:
        return []
    return artists_named(session, name, exclude=song.artist)


def replaced_artist(case: FieldCorrectionCase) -> Artist | None:
    """The artist an answer crediting the song elsewhere takes off it: its
    primary one, or for songs.covered_artist_id the covered one (None: none)."""
    song = credit_target_song(case)
    if song is None:
        return None
    return song.covered_artist if case.is_covered_artist else song.artist


def artist_left_empty(session, case: FieldCorrectionCase) -> bool:
    """Moving the song away would leave its artist without songs (a covered
    artist: without songs and covers)."""
    old = replaced_artist(case)
    if old is None:
        return False
    if case.is_covered_artist:
        return count_artist_songs(session, old.id) == 0 and \
            session.query(Song).filter(Song.covered_artist_id == old.id).count() <= 1
    return count_artist_songs(session, old.id) <= 1


def album_title_twin(session, case: FieldCorrectionCase, title) -> Album | None:
    """The album an albums.title correction would merge this one into."""
    if case.table_name != "albums" or case.column_name != "title" or not title:
        return None
    return album_twin(session, case.row, title)


def latin_form_to_check(case: FieldCorrectionCase, value) -> str | None:
    """For a title / name correction: the row's Latin form, which stays as
    it is - the owner may want to change it too. None when there's none."""
    if case.row is None or case.column_name not in ("title", "name") or value is None:
        return None
    if same_value(case.current, value):
        return None
    return latin_of(case.row) if type(case.row) in LATIN_COLUMNS else None


def song_album_to_rename(case: FieldCorrectionCase) -> Album | None:
    """For a songs.album correction: the song's album row when renaming
    that whole album (not just moving this song off it) is an option - a
    real album with other songs on it."""
    if case.table_name != "songs" or case.column_name != "album" or case.row is None:
        return None
    album = case.row.album_entry
    if album is None or album.type == ALBUM_TYPE_SINGLE or len(album.songs) < 2:
        return None
    if album_key(album.title) != album_key(case.row.album):
        return None
    return album


# ==================== answers ====================

def apply_field_correction(session, case: FieldCorrectionCase, decision: str, value=None,
                           by: str | None = None, old_video_wrong: bool = False,
                           keep_old_as: str | None = None) -> None:
    """Store the answer: ACCEPT the phone's value, EDIT = `value` instead
    (already coerce_field_value()d), RENAME_ALBUM = a songs.album value
    (`value`, or the phone's) given to the song's whole album, REJECT = keep
    the database's, MERGE_ARTIST = an artists.name correction that names
    another artist (`value` = that Artist, from artist_twins()): this one is
    merged into it, the usual artist merge. `by` = "auto" for the automatic
    pass. A youtube_video_id set is a manual pick: the video comes off
    bad_youtube_videos, and with `old_video_wrong` the replaced one goes on
    it as wrong for the song. The caller commits the music
    session (MERGE_ARTIST merges in it too). A songs.artist_id correction is answered with MOVE_TO_ARTIST
    (`value` = the existing Artist), NEW_ARTIST (`value` = a name, else the
    phone's) or ACCEPT (the one artist of the phone's name, a new one when
    there is none); `keep_old_as` keeps the old artist on the song as an
    additional one (set_primary_artist()). A songs.covered_artist_id one the
    same way, the song marked as a cover of that artist (ACCEPT of an empty
    value: of none). The old artist is left as it is, even with no songs. An artists.name correction may be answered with
    MOVE_TO_ARTIST / NEW_ARTIST too (credit_target_song()): only its song
    moves, the artist isn't renamed."""
    if case.names_artist and decision in (ACCEPT, NEW_ARTIST, MOVE_TO_ARTIST):
        if decision == ACCEPT and case.error:
            raise ValueError(f"Leina Radio's value can't be stored: {case.error}")
        if decision == ACCEPT and case.new_value is None:
            value = None  # songs.covered_artist_id: not a cover of an artist
        elif decision == ACCEPT:
            matches = artist_choices(session, case, case.new_value)
            if len(matches) > 1:
                raise ValueError(f'Several artists are called "{case.new_value}" - pick one')
            decision, value = (MOVE_TO_ARTIST, matches[0]) if matches else (NEW_ARTIST, case.new_value)
        elif decision == NEW_ARTIST:
            value, error = coerce_field_value(case.table_name, case.column_name,
                                              case.new_value if value is None else value)
            error = error or ("can't be empty" if value is None else covered_artist_error(case, value))
            if error:
                raise ValueError(error)
        elif not isinstance(value, Artist):
            raise ValueError("MOVE_TO_ARTIST needs the Artist to credit the song to")
    elif decision in (MOVE_TO_ARTIST, NEW_ARTIST):
        if credit_target_song(case) is None:
            raise ValueError(f"{decision!r} is only for the song's artist")
        if decision == NEW_ARTIST:
            value, error = coerce_field_value("songs", "artist_id", case.new_value if value is None else value)
            if error:
                raise ValueError(error)
        elif not isinstance(value, Artist):
            raise ValueError("MOVE_TO_ARTIST needs the Artist to credit the song to")
    elif case.names_artist and decision != REJECT:
        raise ValueError(f"The {case.label} is answered with MOVE_TO_ARTIST or NEW_ARTIST")
    elif decision == ACCEPT:
        if case.error:
            raise ValueError(f"Leina Radio's value can't be stored: {case.error}")
        value = case.new_value
    elif decision in (EDIT, RENAME_ALBUM):
        if decision == RENAME_ALBUM and value is None:
            value = case.new_value
        value, error = coerce_field_value(case.table_name, case.column_name, value)
        error = error or version_label_error(case, value)
        if error:
            raise ValueError(error)
    elif decision == MERGE_ARTIST:
        if not isinstance(value, Artist) or case.table_name != "artists":
            raise ValueError("MERGE_ARTIST needs the Artist to merge into")
    elif decision != REJECT:
        raise ValueError(f"Unknown decision {decision!r}")

    old = case.current
    if decision in (MOVE_TO_ARTIST, NEW_ARTIST):
        if decision == NEW_ARTIST:
            target = Artist(name=value)
            session.add(target)
            session.flush()
        else:
            target = value
        if case.is_covered_artist:
            set_covered_artist([case.row], target)
        else:
            set_primary_artist(session, credit_target_song(case), target, keep_old_as)
        session.flush()
        value = target.id
    elif decision == MERGE_ARTIST:
        from utils.database.database_management import merge_artists_in_db
        merge_artists_in_db(case.row, value, session)
        value = value.id
    elif decision == RENAME_ALBUM:
        album = song_album_to_rename(case)
        if album is None or value is None:
            raise ValueError("Nothing to rename: the song isn't on an album with other songs")
        rename_album(session, album, value)
    elif decision != REJECT:
        if case.table_name == "albums" and case.column_name == "title":
            case.row = rename_album(session, case.row, value)
        elif case.column_name == "genre":
            # Against the spellings music.db already uses
            set_song_genre(session, case.row, value)
            value = case.row.genre
        elif case.column_name == "kind":
            set_song_kind([case.row], value)
        elif case.is_covered_artist:
            set_covered_artist([case.row], None)
        elif case.column_name == "covered_title":
            set_covered_title([case.row], value)
        elif case.column_name == "version_kind":
            correct_version_kind(session, case.row, value)
        else:
            setattr(case.row, case.column_name, value)
        if case.column_name == "youtube_video_id":
            if value and value != NO_VIDEO_SENTINEL:
                unmark_bad_video(session, value, case.row.id)
            if old_video_wrong and old and old != NO_VIDEO_SENTINEL and old != value:
                mark_bad_videos(session, [old], BAD_VIDEO_WRONG_FOR_SONG, case.row.id)
        session.flush()

    save_decision(case.key, {
        "decision": decision,
        "value": value if decision != REJECT else case.new_value,
        "decided_at": now_iso(),
        "files": sorted({r.file_name for r in case.reports}),
        **({"by": by} if by else {}),
        **({"old_video_wrong": old} if old_video_wrong and decision != REJECT else {}),
    }, session)
    case.status = DECIDED
    mlog(f"Inbox request: {case.table_name} {case.row_id} {case.column_name}: {old!r} -> {decision} {value!r}")
