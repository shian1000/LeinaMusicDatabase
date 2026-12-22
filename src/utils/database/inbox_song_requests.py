"""
Songs Leina Radio asked to have added (the `song_requests` table of a request
file, app handoff docs/handoffs/musicdatabase-song-requests.md, answer
docs/handoffs/song-requests-for-musicdatabaseapp.md): a track the phone
played that music.db doesn't have - a YouTube video, a Spotify track or a file
on the phone - by its title and artist as the phone showed them. Nothing here
asks anything (ADR-0001); the review is utils/ui/inbox_request_review.py.

Adding a song was never automatic (the owner's decision, 2026-10-18) until
the owner's own rules (2026-11-13): the automatic pass (inbox_auto.py) adds
one only when a rule of the owner's for "song_request" (Settings ->
Automation -> "My rules") holds for its facts (song_request_facts()). Else
the owner adds it (through the import, run_import_batch(), which looks it up
like any other import), skips it for later, or rejects it. A rejected song goes to
music.db's rejected_song_requests (migration 0015), which the phone reads, so
it doesn't ask for that song again. A song found in the database or added goes
to settled_song_requests (migration 0024) with the song's id, one row per way
the phone named it: Leina Radio recognises its track as that song from the
next copy on even when nothing else connects them (a file on the phone with
no video, names its matcher can't reconcile), and a later request matching a
row is settled as that song without matching again. A requested song being
deleted can take its requests along as rejections (reject_settled_requests());
the ones added as a song deleted earlier are found again for the review by
deleted_song_requests() - see "Requested songs that get deleted" below.

Cases: one per song, by normalized artist + title, from every report of
every file. Settled without asking (the automatic pass too):
- the song is in the database already (the phone's music.db was older, or
  the phone didn't recognise it) - LocalSongMatcher, or its YouTube video is
  a song's link; the request's videos become that song's (its link when it
  has none, else additional videos, as plan_video_links() allows), so Leina
  Radio recognises them from the next copy on (owner's choice, 2026-11-17:
  "Renata Przemyk - Aniolek" was settled so, its video kept nowhere, and
  the playlist holding it showed the song as not in the database);
- it was rejected before (a rejected_song_requests row with the same artist +
  title, YouTube video or Spotify track);
- it was settled before (a settled_song_requests row matching so) - as that
  song.

A request may carry a YouTube video's channel as the artist and the whole
video title as the title ("familyboombox" / "Бумбокс - Твiй на 100%"; Leina
Radio's YouTube search results did that), or a label's channel ("Fueled By
Ramen" / "Travie McCoy: Billionaire ft. Bruno Mars"). When the title is
"<artist> - <title>" or "<artist>: <title>" and the request's artist is none
the database knows (or none at all), the case suggests the split
(`suggested`), the artist from the title known to the database or not; when
the request's artist is a known one, only if the title names that same
artist (a synonym, as with familyboombox). A title naming no artist with a
channel that is one of a known artist's other names ("familyboombox" /
"Ангела (feat. Крихітка)") suggests that artist as the database spells it.
A title with no separator at all that starts with artists the database
knows by exactly that name, joined by "і" / "&" / "x" / ... ("фан Тіна
кароль" / "Бумбокс і Тіна Кароль Безодня" -> "Бумбокс & Тіна Кароль" /
"Безодня") suggests that split too; an artist the database doesn't know
counts only when the channel's name holds it (here "Тіна Кароль"), and at
least one must be known - where an unknown name ends is a guess otherwise.
A request with no artist at all (a file on the phone whose tags have none,
named "Title Artist") whose title ends with an artist the database knows by
exactly that name ("Arriving somewhere but not here Porcupine Tree") suggests
that split as well - only then, since a channel's own name is the likelier
artist. A whole title that is an artist the database knows by exactly that
name (brackets aside), with an artist it doesn't know, suggests the two swapped. When the
database knows neither, the owner's review (never the automatic pass) asks MusicBrainz for those
two readings, a swap or an artist the title starts with (musicbrainz_suggestion()). A request from
Spotify gets none of those - its artist is a real credit, not a channel - only
the same names without the artists Spotify also lists that the title already
credits, a guest or the remixer (spotify_credits()); its track page goes on
the song (spotify_url) when it has none. The review offers it first, and the "already in the database" check uses it
too.

A YouTube request whose artist is a generic Topic channel ("Release" - YouTube
files an auto-generated upload there when it can't attach it to an artist's
channel) has the real artists only in the video's description, on a
"<Title> · <Artist> · <Artist 2>" line (Leina Radio sends just the bare
title). When nothing else settles such a case, the description is fetched
(yt-dlp) and each credited artist is suggested as the main one, the others
as featured in the title (`suggested`, then `also_suggested`): the one with
most songs in the database first, since the description's order isn't the
main artist first ("Śniadanie · Natalia Przybysz · Fisz Emade Tworzywo").
Each is spelt as the database spells it, and a name it doesn't know that is
known artists side by side is split into them ("Fisz Emade Tworzywo" ->
"Fisz / Emade / Tworzywo Sztuczne"). The rejected-before and "already in the
database" checks try every suggestion.

A YouTube request whose title is only an upload annotation ("Glow" /
"Lyric Video (English / French)": Leina Radio split "Glow - Lyric Video
(English / French)" as "Artist - Title", the artist being only the
channel, "Attic Ocean") gets the video's title and channel fetched (yt-dlp)
and read the way the playlist import reads them (build_metadata_from_item()),
suggesting "Attic Ocean" / "Glow". Also only when nothing else settles it.
"""

import re
from dataclasses import dataclass, field
from functools import cache

from sqlalchemy import inspect as sa_inspect

from config.constants import (
    ADDITIONAL_VIDEO_IMPORT,
    ARTIST_JOINING_WORDS,
    SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS,
    SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY,
    DUPLICATE_TITLE_EXTRA_JUNK,
    DUPLICATE_VERSION_WORDS,
    MIX_MIN_DURATION_S,
    SONG_REQUEST_JOINED_TITLE_MIN_CHARS,
    SONG_REQUEST_RESEMBLING_TITLE_MIN_RATIO,
    SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY,
    SONG_REQUEST_SURNAME_MIN_CHARS,
    GENERIC_TOPIC_CHANNELS,
    RECORD_LABEL_CHANNELS,
    LANGUAGE_UNKNOWN,
    SONG_REQUEST_COLON_ARTIST_MAX_WORDS,
    SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS,
    SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS,
    SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS,
    SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY,
    SONG_REQUEST_TITLE_ARTIST_MAX_WORDS,
    SUBTITLE_LANGUAGE_WORDS,
    SUBTITLE_UPLOAD_MARKER_WORDS,
    SUBTITLE_UPLOAD_WORDS,
    TITLE_JUNK_SUFFIXES,
)
from utils.common.debug import flog, mlog
from utils.common.normalizer import fold_diacritics, name_key, normalize, normalize_apostrophes
from utils.common.version_names import read_version
from utils.common.text_utils import remove_brackets, strip_track_number_prefix
from utils.common.title_patterns import FEAT_WORD
from utils.database.additional_videos import apply_video_links, plan_video_links, song_for_video
from utils.database.datatables import AdditionalSongArtist, RejectedSongRequest, SettledSongRequest, Song, SongIdChange
from utils.database.latin_names import artist_synonyms
from utils.database.inbox_requests import (
    DECIDED,
    OPEN,
    RequestFile,
    SongRequestReport,
    find_request_file,
    load_decisions,
    now_iso,
    parse_time,
    read_request_file,
    resolve_song_id,
    save_decision,
)
from utils.common.sanitize import SOURCE_REQUEST, sanitize_metadata, strip_producer_credit, strip_trailing_junk_suffix
from utils.common.song_entry import SongEntry

# Settled statuses of their own
ALREADY_IN_DATABASE = "already in the database"
REJECTED_BEFORE = "rejected before"

# Where a suggestion comes from (shown in the review)
SUGGESTED_FROM_TITLE = "the title starts with the artist"
SUGGESTED_FROM_SWAP = "the title is a known artist's name"
SUGGESTED_FROM_DESCRIPTION = "credited in the YouTube video's description"
SUGGESTED_FROM_CHANNEL = "the YouTube video's title and channel"
SUGGESTED_FROM_SPOTIFY = "Spotify's other artists are the title's guests"
SUGGESTED_FROM_MUSICBRAINZ_SWAP = "MusicBrainz has it with the artist and title swapped"
SUGGESTED_FROM_MUSICBRAINZ_TITLE = "MusicBrainz: the title starts with the artist"
SUGGESTED_FROM_MUSICBRAINZ_CHANNEL = "MusicBrainz knows the artist the channel is named after"
SUGGESTED_FROM_CHANNEL_START = "the channel's name starts with a known artist's"
SUGGESTED_FROM_JOINED = "the request's artist and title are one title of the database"
SUGGESTED_FROM_CLEANED = "the title without what an upload adds"
SUGGESTED_FROM_CO_ARTIST = "the title starts with another known artist"
SUGGESTED_FROM_TAGGED = "the request's artist is the start of the video's title, the channel its artist"
SUGGESTED_FROM_DESCRIBED = "the title only describes the song, the artist part is its title, the channel its artist"
SUGGESTED_FROM_PIPE = "the video's title names them at its \"|\""
SUGGESTED_FROM_CHANNEL_SPELLING = "the request's artist is the video's channel name spelt otherwise"

# Answers
ADD = "added"
REJECT = "rejected"

# What separates the artist from the title inside a video's title
_TITLE_ARTIST_SEPARATOR = re.compile(r"\s+[-–—]\s+")
# ... or, when there's no dash, a colon right after the artist
_TITLE_ARTIST_COLON = re.compile(r":\s+")
# ... or, with neither, the words of a title starting with artists ("," apart)
_TITLE_WORD = re.compile(r"[^\s,]+|,")
_BRACKETED = re.compile(r"\([^)]*\)?|\[[^\]]*\]?")
_TITLE_ARTIST_JOINERS = {*ARTIST_JOINING_WORDS, "&", "x", ",", "+", "/", "vs", "vs."}

SOURCE_SPOTIFY = "spotify"
SOURCE_LABELS = {"youtube": "YouTube", SOURCE_SPOTIFY: "Spotify", "phone_file": "a file on the phone"}
# How Spotify joins a track's artists
_SPOTIFY_ARTIST_SEPARATOR = ", "


def song_key(artist: str | None, title: str | None) -> str:
    # A comparison key of the names as sent, never sanitize()d: it groups the
    # requests, finds rejected / settled_song_requests rows (stored as sent) and, as
    # "song:<key>", is the case id decisions are saved under - a cleanup
    # step turned on later must not change it
    return f"{normalize(artist or '')}|{normalize(title or '')}"


@dataclass
class SongRequestCase:
    """Every request for one song (same artist and title)."""
    reports: list
    status: str = OPEN
    existing: Song | None = None  # the song it already is, for ALREADY_IN_DATABASE
    videos_saved: tuple = (0, 0)  # (own links set, additional videos added) on `existing`
    auto_note: str | None = None  # why the automatic pass left it to the owner
    suggested: tuple | None = None  # (artist, title) read out of the title or the description, see the module docstring
    also_suggested: list = field(default_factory=list)  # the description's other readings, (artist, title) each
    suggested_from: str | None = None  # SUGGESTED_FROM_TITLE / _DESCRIPTION / _CHANNEL / _MUSICBRAINZ_*
    # (Song, why) the request may be although nothing settled it - offered
    # first in the review, never taken by the automatic pass (possible_song())
    possible: tuple | None = None
    # Why `suggested` isn't pre-selected - the names as asked are (the review
    # sets it: doubt_title_split())
    reading_doubt: str | None = None
    # Why `possible` isn't pre-selected: the request names another known
    # performer (another_artist_named(); "Песняры" for Багдановіч's "Пагоня")
    possible_doubt: str | None = None
    # The length music.db / YouTube's Data API knows for one of its videos,
    # when Leina Radio sent none (fill_video_lengths())
    video_length_s: int | None = None
    # Its videos not saved on `existing` because they don't play (_playable_links())
    videos_unplayable: list = field(default_factory=list)

    @property
    def suggestions(self) -> list[tuple]:
        return ([self.suggested] if self.suggested else []) + self.also_suggested

    @property
    def pending(self) -> bool:
        return self.status == OPEN

    @property
    def key(self) -> str:
        return f"song:{song_key(self.latest.artist, self.latest.title)}"

    @property
    def latest(self) -> SongRequestReport:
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
    def youtube_video_ids(self) -> list[str]:
        return list(dict.fromkeys(r.youtube_video_id for r in self.reports if r.youtube_video_id))

    @property
    def spotify_track_ids(self) -> list[str]:
        return list(dict.fromkeys(r.spotify_track_id for r in self.reports if r.spotify_track_id))

    @property
    def duration_s(self) -> int | None:
        """The video's length as Leina Radio sent it (since 2026-11-21), else
        the one fill_video_lengths() found, else None (never 0)."""
        value = self._first("duration_s")
        return int(value) if value else self.video_length_s

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(SOURCE_LABELS.get(r.source, r.source) for r in self.reports))

    def metadata(self, artist: str | None = None, title: str | None = None, full_album: bool = False) -> SongEntry:
        """An import_engine metadata dict (run_import_batch()); `artist` /
        `title` as the owner corrected them, else the request's. A
        featured-artist credit leaves the title for `feat_artists`, which the
        import credits on the new song ("Billionaire ft. Bruno Mars" ->
        "Billionaire", Bruno Mars as feat) - sanitize's "request" steps
        (its feat_to_credits). `full_album`: added as a full album / mix
        (songs.kind, set by create_song_entry(); "... Mix" stays its title)."""
        latest = self.latest
        entry = self._metadata(latest, artist, title)
        if full_album:
            entry["full_album"] = True
        return entry

    def _metadata(self, latest, artist, title) -> SongEntry:
        return sanitize_metadata(SongEntry({
            "artist_name": artist if artist is not None else latest.artist,
            "title": title if title is not None else latest.title or "",
            "feat_artists": [],  # filled from the title by the "request" cleanup
            "album": self._first("album"),
            "year": self._first("year"),
            "language": LANGUAGE_UNKNOWN,
            "origin": None,
            # Never one that doesn't play (unplayable_videos())
            "youtube_video_id": next((v for v in self.youtube_video_ids if v not in self.videos_unplayable), None),
            "spotify_url": spotify_track_url(self.spotify_track_ids[0]) if self.spotify_track_ids else None,
            "duration_s": self.duration_s,
        }, source=SOURCE_REQUEST, raw_text=latest.title, originals={
            field: value for field, value in (("artist", latest.artist), ("title", latest.title),
                                              ("album", latest.album)) if value is not None}), SOURCE_REQUEST)


# A mix's or a compilation's name in a request's title ("Masayoshi Takanaka
# mix", "sad indie kid (...) // playlist pt. 1") - a word of its own, not "remix"
_MIX_TITLE_RE = re.compile(r"(?:^| )(?:mix|megamix|mixtape|minimix|playlist|compilation|skladanka|skladanki)(?: |$)")
# ... but a version's "<kind> Mix" is no compilation ("Club Mix", "Radio Mix",
# "Extended Mix"), even a long one
_VERSION_MIX_RE = re.compile(r"(?:^| )(?:club|radio|extended|original|dub|vocal|instrumental|edit|house|vip|short|"
                             r"long|single|album|video|main|clean|dirty|12|7|12 inch|remix|re|alternate|alt|"
                             r"bonus|special|acoustic|live) mix(?: |$)")


# A record's own word in a request's title ("Feng Suave" / "EP", 17 min, 2026-12-11)
_RECORD_TITLE_RE = re.compile(r"(?:^| )(?:ep|lp|album)(?: |$)")


def _names_a_mix(title: str | None) -> bool:
    """Whether a request's title names a mix, a playlist or a compilation
    as a word of its own ("MIX DO ROBIENIA WSTYDU NA WSI", "Masayoshi
    Takanaka mix", "składanka") - not a remix, nor a version's "Club Mix"."""
    key = normalize(title or "")
    return bool(_MIX_TITLE_RE.search(key)) and not _VERSION_MIX_RE.search(key)


def full_album_offer(case: SongRequestCase) -> bool | None:
    """Whether the review offers adding the request as a full album / mix
    (songs.kind; mixes and compilations are added, not rejected - owner,
    2026-11-26): True = offered first, the recording being as long as a full
    album or a mix, or its title saying it's a whole album
    (looks_like_full_album()), or naming a mix / compilation with at least
    MIX_MIN_DURATION_S of recording (a 14-minute "MIX DO ROBIENIA WSTYDU NA
    WSI", 2026-12-02), or "EP" / "LP" / "album" with as much ("Feng Suave"
    / "EP", 17 min, 2026-12-11); None = offered, not first, when no length is known
    and its title names a mix, a playlist or a compilation (a song may be
    called "... Mix"); False = not offered."""
    from utils.database.song_kinds import looks_like_full_album

    if looks_like_full_album(case.latest.title, case.duration_s):
        return True
    if (_RECORD_TITLE_RE.search(normalize(case.latest.title or "")) and case.duration_s
            and case.duration_s >= MIX_MIN_DURATION_S):
        # "EP" / "LP" / "album" in a title 10 min+ long: a record played through
        return True
    if not _names_a_mix(case.latest.title):
        return False
    if case.duration_s is None:
        return None
    return True if case.duration_s >= MIX_MIN_DURATION_S else False


def _request_rows(session, model) -> dict:
    """"name:<song_key()>", "video:<id>" and "spotify:<id>" of every row of
    rejected_song_requests / settled_song_requests (`model`) -> its song_id
    (None for a rejection); the oldest row of each stays."""
    rows = {}
    for row in session.query(model).order_by(model.id).all():
        song_id = getattr(row, "song_id", None)
        for key in _request_keys(row.artist, row.title, row.youtube_video_id, row.spotify_track_id):
            rows.setdefault(key, song_id)
    return rows


def _request_keys(artist, title, video_id=None, track_id=None) -> list[str]:
    return [f"name:{song_key(artist, title)}", *([f"video:{video_id}"] if video_id else []),
            *([f"spotify:{track_id}"] if track_id else [])]


def suggested_artist_title(artist: str | None, title: str | None, matcher) -> tuple | None:
    """(artist, title) when `title` is "<artist> - <title>" (or "<artist>:
    <title>", the artist part short) and `artist` is one the database doesn't
    know (a YouTube channel, a label) or the same artist as the title's:
    "familyboombox" (Бумбокс's synonym) / "Бумбокс - Твiй на 100%" ->
    ("Бумбокс", "Твiй на 100%"); "Fueled By Ramen" / "Travie McCoy:
    Billionaire ft. Bruno Mars" -> ("Travie McCoy", "Billionaire ft. Bruno
    Mars"). The title's artist is given as the database spells it when it
    knows it. A title with no artist in it keeps the title, with the artist
    as the database spells it when `artist` is one of its other names
    ("familyboombox" / "Ангела" -> ("Бумбокс", "Ангела")), unless it starts
    with known artists (_artists_at_start()), or - asked with no artist at
    all, a file on the phone named "Title Artist", or by a channel the
    database doesn't know ("sonka1965" / "Zacznij od Bacha Zbigniew
    Wodecki") - ends with one (_artist_at_end()), or is swapped with an unknown artist
    (_swapped_artist_title()). A channel named a known artist's name and a
    channel affix ("PomplamooseMusic", "OfficialClutch":
    channel_base_name()) is that artist too. A title is read without its
    edge punctuation and a record label's part ("- Eslabon Armado y Peso
    Pluma - DEL Records 2023": without_label_parts()), and split at a colon
    only when `artist` doesn't credit several artists ("Sandfall Interactive
    and Lorien Testard" / "Clair Obscur: Expedition 33" is a work's title -
    the review asks MusicBrainz instead, musicbrainz_suggestion()). None
    otherwise - a known artist's channel uploading another artist's song is
    left as asked. Never a reading whose title is only a version word
    ("Gothic" / "REMIX" out of "[REMIX] SIEKAM CEBULKĘ" / "GOTHIC REMIX",
    2026-12-02), nor one for a request whose artist starts with a junk tag
    ("[REMIX] ...": the start of a video title, read by
    tagged_channel_suggestion() instead)."""
    if leading_tag(artist) is not None:
        return None
    reading = _suggested_artist_title(artist, title, matcher)
    if reading is None or is_version_only(reading[1]) or not _BRACKETED.sub("", reading[0] or "").strip():
        return None
    # A side cut out of a bracket is no name: "Need for speed Underground 2
    # (Snoop dogg feat. the doors" / "Riders on the Storm)" (2026-12-09)
    if not all(_brackets_balanced(side) for side in reading):
        return None
    return None if _no_title_left(reading[1]) else reading


# What leaves no title: punctuation, and years beside a bracket ("(Audio
# 1994)", "(audio) - 1995" split off "Đurđevdan - ..." / "Kalashnjikov - ...";
# "1979" alone is a title)
_PUNCTUATION_RE = re.compile(r"[\W_]+")
_YEAR_WORD_RE = re.compile(r"\b(?:19|20)\d\d\b")
_JUNK_ONLY_KEYS = {normalize(p) for p in TITLE_JUNK_SUFFIXES}


def _subtitle_upload_only(text: str) -> bool:
    """Whether `text` is only a subtitled / lyrics upload's words, one of
    them a marker ("English Sub & Singable Lyrics", "Eng Subs"); "Lyrics"
    alone isn't."""
    words = normalize(text).split()
    return (bool(words) and all(w in SUBTITLE_UPLOAD_WORDS for w in words)
            and any(w in SUBTITLE_UPLOAD_MARKER_WORDS for w in words))


def _no_title_left(title: str | None) -> bool:
    # Upload junk counts as none: "(Controlling Crowds) *CD Quality*", "(Live) HD",
    # "English Sub & Singable Lyrics"
    bare = _STARRED_UPLOAD_TAG_RE.sub("", _BRACKETED.sub("", title or ""))
    if not _PUNCTUATION_RE.sub("", bare) or normalize(bare) in _JUNK_ONLY_KEYS or _subtitle_upload_only(bare):
        return True
    return bare != (title or "") and not _PUNCTUATION_RE.sub("", _YEAR_WORD_RE.sub("", bare))


def _suggested_artist_title(artist: str | None, title: str | None, matcher) -> tuple | None:
    title = without_label_parts(title or "")
    parts = _split_title(title, colon=not credits_several_artists(artist))
    if parts is None:
        at_start = _artists_at_start(artist, title, matcher)
        if at_start is not None:
            return at_start
        swapped = _swapped_artist_title(artist, title, matcher)
        if swapped is not None:
            return swapped
        # A channel music.db doesn't know may be an uploader's, a known
        # artist's name ending the title the likelier artist: "sonka1965" /
        # "Zacznij od Bacha Zbigniew Wodecki" (2026-12-01)
        uploader = artist and not is_generic_channel_artist(artist) and matcher.artist(artist) is None
        at_end = _artist_at_end(title, matcher) if not artist or uploader else None
        if at_end is not None:
            return at_end
        co_artist = _co_artist_reading(artist, title, matcher)
        if co_artist is not None:
            return co_artist
        known = (_known_by_other_name(artist, matcher) or _known_by_channel_name(artist, matcher)
                 or known_at_channel_start(artist, matcher))
        return (known.name, title) if known is not None and title else None
    in_title = matcher.artist(parts[0])
    asked = matcher.artist(artist) if artist else None
    if asked is not None and (in_title is None or asked.id != in_title.id):
        return None
    # "<title> - <known artist>": "L'homme armé" / "The Armed Man - Karl
    # Jenkins" was read as the artist "The Armed Man" (2026-12-11)
    if in_title is None and (at_end := _known_exactly(parts[1], matcher)) is not None \
            and _known_exactly(parts[0], matcher) is None:
        return at_end.name, parts[0]
    return (in_title.name if in_title is not None else parts[0]), parts[1]


# Words a title made only of them names a version, not a song ("GOTHIC
# REMIX" alone, "Live"): never a reading's title
_VERSION_ONLY_WORDS = DUPLICATE_VERSION_WORDS | {"remixed", "mixed", "cover", "covered", "reprise", "vip", "bootleg",
                                                 "mashup", "nightcore", "slowed", "reverb", "sped", "up", "official",
                                                 "original", "club", "short", "long", "full", "verzija", "wersja",
                                                 "versija", "versione", "versión", "remastered"}


def is_version_only(title: str | None) -> bool:
    """Whether `title`, brackets aside, is a version word ("REMIX", "Live",
    "Club Mix", "Edit") with at most one other word before it ("GOTHIC
    REMIX": a remix's name, not the song's) - no song's title."""
    words = normalize(_BRACKETED.sub(" ", title or "")).split() or normalize(title or "").split()
    if not words:
        return False
    if all(w in _VERSION_ONLY_WORDS for w in words):
        return True
    return len(words) == 2 and words[-1] in DUPLICATE_VERSION_WORDS


# A tag in brackets heading a request's artist: "[REMIX] SIEKAM CEBULKĘ"
# (Leina Radio cut "[REMIX] SIEKAM CEBULKĘ - GOTHIC REMIX" at its dash, the
# real artist being the channel), "[OFFICIAL VIDEO] ..."
_LEADING_TAG_RE = re.compile(r"^\s*[\[(【]([^\])】]{1,30})[\])】]\s*(\S.*)$")
_TAG_WORDS = _VERSION_ONLY_WORDS | {"video", "audio", "lyrics", "lyric", "hd", "hq", "4k", "new", "premiere",
                                    "nowosc", "teledysk", "clip", "music", "mv", "visualizer", "visualiser", "explicit",
                                    "free", "download", "out", "now"}


def leading_tag(artist: str | None) -> tuple[str, str] | None:
    """(tag, the rest) when `artist` starts with a bracket of version or
    upload words only ("[REMIX] SIEKAM CEBULKĘ" -> ("REMIX", "SIEKAM
    CEBULKĘ")) - junk, never an artist's name; else None."""
    match = _LEADING_TAG_RE.match(artist or "")
    if match is None:
        return None
    words = normalize(match[1]).split()
    return (match[1].strip(), match[2].strip()) if words and all(w in _TAG_WORDS for w in words) else None


def known_at_channel_start(artist: str | None, matcher):
    """The database artist a channel's name starts with, by exactly its
    name / Latin form / synonym, followed by a channel affix or a quoted or
    bracketed title: "Miki Matsubara Official "stay with me"" -> 松原みき
    (Latin form "Miki Matsubara", 2026-12-02). None for anything else, a
    known artist's whole name or a short one."""
    words = (artist or "").split()
    for count in range(min(len(words) - 1, SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), 0, -1):
        head, after = " ".join(words[:count]), words[count]
        if not (after.casefold() in ("official", "music", "vevo", "topic", "-") or after[:1] in "\"'“”„«([【"):
            continue
        if len(name_key(head)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            return None
        known = _known_exactly(head, matcher)
        if known is not None:
            return known if _known_exactly(artist, matcher) is None else None
    return None


# "Bregovic -Byłam Różą": a dash with no space after it (or before it)
_ATTACHED_DASH_RE = re.compile(r"^(?P<head>[^\-–—]*?\S)\s*[-–—]\s*(?P<rest>\S.*)$")


def _co_artist_reading(artist: str | None, title: str, matcher) -> tuple | None:
    """("<artist> & <other>", rest) for a known artist's request whose title
    is "<other artist> -<title>" with the dash run into a word (Leina Radio
    split only at " - ") and the other artist known by exactly its name or by
    its surname alone ("Kayah" / "Bregovic -Byłam Różą" -> "Kayah & Goran
    Bregović" / "Byłam Różą", 2026-12-02; the split review makes them two
    artists). None otherwise."""
    asked = _known_exactly(artist, matcher) if artist else None
    match = _ATTACHED_DASH_RE.match(title or "")
    if asked is None or match is None or _TITLE_ARTIST_SEPARATOR.search(title):
        return None
    head, rest = match["head"].strip(), match["rest"].strip()
    other = _known_exactly(head, matcher) or _known_by_surname(head, matcher)
    if other is None or other.id == asked.id or not _BRACKETED.sub("", rest).strip():
        return None
    return f"{asked.name} & {other.name}", rest


def _known_by_surname(name: str, matcher):
    """The one database artist whose name ends with `name` as a whole last
    word, at least SONG_REQUEST_SURNAME_MIN_CHARS long ("Bregovic" -> "Goran
    Bregović"); None for none, several, or a name of more words."""
    session = getattr(matcher, "session", None)
    key = normalize(name)
    if session is None or " " in key or len(key) < SONG_REQUEST_SURNAME_MIN_CHARS:
        return None
    from utils.database.datatables import Artist
    found = [a for a in session.query(Artist).all() if normalize(a.name or "").endswith(" " + key)]
    return found[0] if len(found) == 1 else None


def spotify_track_url(track_id: str) -> str:
    """The track's page, in the form "Set Spotify link" stores (Years reads its year off it)."""
    return f"https://open.spotify.com/track/{track_id}"


def spotify_credits(artist: str | None, title: str | None) -> tuple | None:
    """(artist, title) of a Spotify request without the artists its title
    already credits - a guest ("Petite Meller, Oslo Green" / "Watson (feat.
    Oslo Green)") or the remixer ("Petite Meller, Marlon Hoffstadt" / "High
    Forever - Marlon Hoffstadt Remix"): Spotify lists them among the
    artists too. The first artist always stays; None when nothing goes."""
    parts = (artist or "").split(_SPOTIFY_ARTIST_SEPARATOR)
    title_words = f" {normalize(title or '')} "
    kept = [parts[0], *(p for p in parts[1:] if f" {normalize(p)} " not in title_words)]
    return (_SPOTIFY_ARTIST_SEPARATOR.join(kept), title) if len(kept) < len(parts) else None


def _known_by_other_name(artist: str | None, matcher):
    """The database artist `artist` is a synonym or the Latin form of - not
    just its name spelt another way, and never a fuzzy guess - else None."""
    known = matcher.artist(artist) if artist else None
    if known is None or name_key(artist) == name_key(known.name):
        return None
    return known if name_key(artist) in {name_key(n) for n in artist_synonyms(known)} else None


# A channel's name around an artist's (owner's cases 2026-11-26:
# "PomplamooseMusic", "OfficialClutch") - only these affixes: "Records",
# "TV", "Band" also end real names. Spaced any case, or run on CamelCase
_CHANNEL_AFFIX_RES = (
    re.compile(r"^official[\s_.-]+(?P<name>\S.*)$", re.IGNORECASE),
    re.compile(r"^(?:Official|OFFICIAL)(?P<name>[A-Z0-9].*)$"),
    re.compile(r"^(?P<name>.*\S)[\s_.-]+(?:official|music|vevo)$", re.IGNORECASE),
    re.compile(r"^(?P<name>.*[a-z0-9])(?:Official|Music)$"),
    re.compile(r"^(?P<name>.*\S)(?:VEVO|Vevo)$"),
)


def channel_base_name(artist: str | None) -> str | None:
    """The name a channel's name is made of with a channel affix -
    "Official" before or after it, "Music" or "VEVO" after it, spaced or
    CamelCase ("PomplamooseMusic" -> "Pomplamoose", "OfficialClutch" ->
    "Clutch", "AdeleVEVO" -> "Adele"); None for any other name or too short
    a rest."""
    for pattern in _CHANNEL_AFFIX_RES:
        match = pattern.match((artist or "").strip())
        if match and len(name_key(match["name"])) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            return match["name"].strip(" _.-")
    return None


def _known_by_channel_name(artist: str | None, matcher):
    """The database artist named exactly as the channel `artist` without its
    affix (channel_base_name()), when `artist` itself isn't a known artist."""
    base = channel_base_name(artist)
    if base is None or _known_exactly(artist, matcher) is not None:
        return None
    return _known_exactly(base, matcher)


def credits_several_artists(artist: str | None) -> bool:
    """Whether a request's artist reads as a credit of several artists
    ("Sandfall Interactive and Lorien Testard", "A & B") - real artists,
    not a channel's name."""
    if not artist:
        return False
    from utils.common.artist_credits import JOINING_WORD_SEPARATOR, propose_artist_split
    proposal = propose_artist_split(JOINING_WORD_SEPARATOR.sub(" & ", artist))
    return proposal is not None and len(proposal.names) >= 2


# What a cut video title may still have at its ends: Leina Radio cut "Ella
# Baila Sola - Eslabon Armado y Peso Pluma - DEL Records 2023" at its first
# dash. No dots: "APT." ends in one
_EDGE_PUNCTUATION_RE = re.compile(r"^[\s\-–—|:•·]+|[\s\-–—|:•·]+$")
# A part naming only a record label and a year, never a song: "DEL Records
# 2023" (without the year it may be one: "Broken Records")
_LABEL = r"[^\s\-–—|][^\-–—|]{0,40}?\s(?:records|recordings)\s*[(\[]?(?:19|20)\d\d[)\]]?"
_TRAILING_LABEL_RE = re.compile(r"\s+[-–—|]\s+" + _LABEL + r"$", re.IGNORECASE)
_LEADING_LABEL_RE = re.compile(r"^" + _LABEL + r"\s+[-–—|]\s+", re.IGNORECASE)
# An upload's quality tag between stars at the end: "Bullets - Archive
# (Controlling Crowds) *CD Quality*" (2026-12-03: read as the title "(Controlling
# Crowds) *CD Quality*")
_STARRED_UPLOAD_TAG_RE = re.compile(
    r"(?:\s*\*+\s*(?:cd quality|high quality|best quality|hq|hd|4k|flac|lossless|320\s*kbps|new|official)\s*\*+)+\s*$",
    re.IGNORECASE)


def without_label_parts(title: str) -> str:
    """`title` without the punctuation at its ends, a starred quality tag
    at its end ("*CD Quality*") and a first or last
    " - " part that only names a record label and a year: "- Eslabon Armado y Peso
    Pluma - DEL Records 2023" -> "Eslabon Armado y Peso Pluma". `title`
    itself when nothing would be left."""
    cut = _EDGE_PUNCTUATION_RE.sub("", _STARRED_UPLOAD_TAG_RE.sub("", title or ""))
    cut = _LEADING_LABEL_RE.sub("", _TRAILING_LABEL_RE.sub("", cut))
    cut = _EDGE_PUNCTUATION_RE.sub("", cut)
    return cut or title


def _artists_at_start(artist: str | None, title: str, matcher) -> tuple | None:
    """("A & B", title) when a title with no separator starts with artists
    joined by _TITLE_ARTIST_JOINERS, at least one known to the database by
    exactly that name (the rest may be in the channel's name `artist`):
    "фан Тіна кароль" / "Бумбокс і Тіна Кароль Безодня" -> ("Бумбокс & Тіна
    Кароль", "Безодня"). None when a joiner is followed by no artist it can
    tell ("Бумбокс і Тіна Кароль Безодня" with Тіна Кароль unknown to both),
    for one short lone artist, for nothing but a bracket left as the title,
    or when `artist` is another known artist."""
    words = list(_TITLE_WORD.finditer(title))
    names, known, i = [], [], 0
    while True:
        found = _artist_words(words, i, title, artist, matcher)
        if found is None:
            return None
        i, name, db_artist = found
        names.append(name)
        if db_artist is not None:
            known.append(db_artist)
        if words[i].group().lower() not in _TITLE_ARTIST_JOINERS:
            break
        i += 1
        if i >= len(words):
            return None
    if not known or (len(names) == 1 and len(name_key(names[0])) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS):
        return None
    asked = matcher.artist(artist) if artist else None
    if asked is not None and asked.id not in {a.id for a in known}:
        return None
    rest = title[words[i].start():].strip()
    # "Lykke Li (La Vie d'Adèle)" with the song's title as the artist: no title
    # left, nor in "Walk off the Earth (Lady Gaga Cover) Ft. Roomie"
    if _credits_only(rest):
        return None
    return " & ".join(names), rest


def _credits_only(title: str | None) -> bool:
    """Whether `title` is nothing but brackets (a cover's credit, a version)
    and a guest's credit: "(Lady Gaga Cover) Ft. Roomie" is no title."""
    from utils.common.artist_credits import strip_feat_credits
    bare = _BRACKETED.sub("", title or "").strip()
    # "x " first: a title of nothing but a credit comes back unchanged
    return not bare or strip_feat_credits(f"x {bare}") == "x"


def _artist_at_end(title: str, matcher) -> tuple | None:
    """(artist, title) when a title with no separator ends with an artist the
    database knows by exactly that name: "Arriving somewhere but not here
    Porcupine Tree" -> ("Porcupine Tree", "Arriving somewhere but not here").
    The longest such run of words, leaving a word for the title; None for a
    short lone name ("Air") or nothing but a bracket left."""
    words = list(_TITLE_WORD.finditer(title))
    for i in range(max(1, len(words) - SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), len(words)):
        span = title[words[i].start():]
        db_artist = _known_exactly(span, matcher)
        if db_artist is None or len(name_key(span)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            continue
        rest = title[:words[i].start()].strip().rstrip(",").strip()
        if not _BRACKETED.sub("", rest).strip():
            return None
        if words[i - 1].group().lower() in _TITLE_ARTIST_JOINERS - {","}:
            return None  # "Eslabon Armado y Peso Pluma": one of several artists, no title
        return db_artist.name, rest
    return None


def _swapped_artist_title(artist: str | None, title: str, matcher) -> tuple | None:
    """(title as the database's artist, artist) when the whole title is an
    artist the database knows by exactly that name (or known artists joined
    by "&", "y", ...: "Ella Baila Sola" / "Eslabon Armado y Peso Pluma" ->
    "Eslabon Armado & Peso Pluma") and `artist` is one it
    doesn't: "Chciałem być" / "Krzysztof Krawczyk" -> ("Krzysztof Krawczyk",
    "Chciałem być"). Brackets don't count ("Summer Vibe" / "Walk off the
    Earth (Original)"); one naming a version or a cover goes to the title,
    and so does a guest's credit: "The Edge of Glory" / "Walk off the Earth
    (Lady Gaga Cover) Ft. Roomie" -> ("Walk off the Earth", "The Edge of
    Glory (Lady Gaga Cover) ft. Roomie") (2026-12-17). None for a short lone
    name ("Air"), which too many songs are called, and for a generic Topic
    channel, which is no song title."""
    from utils.common.artist_credits import split_feat_credits
    from utils.common.cover_names import read_cover

    if not artist or is_generic_channel_artist(artist) or matcher.artist(artist) is not None:
        return None
    name, guests = split_feat_credits(_BRACKETED.sub("", title).strip())
    if len(name_key(name)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
        return None
    db_artist = _known_exactly(name, matcher)
    joined = [db_artist.name] if db_artist is not None else _joined_known_artists(name, matcher)
    if not joined:
        return None
    kept = [b for b in _BRACKETED.findall(title)
            if read_version(f"{artist} {b}") or read_cover(None, f"{artist} {b}") is not None]
    return " & ".join(joined), " ".join([artist, *kept, *([f"ft. {', '.join(guests)}"] if guests else [])])


def _joined_known_artists(name: str, matcher) -> list[str] | None:
    """The database's names of the artists `name` is, joined by
    _TITLE_ARTIST_JOINERS, each known by exactly its words ("Eslabon Armado y
    Peso Pluma" -> ["Eslabon Armado", "Peso Pluma"]); None when one isn't."""
    names, part = [], []
    for word in [*_TITLE_WORD.findall(name), None]:
        if word is not None and word.lower() not in _TITLE_ARTIST_JOINERS:
            part.append(word)
            continue
        known = _known_exactly(" ".join(part), matcher) if part else None
        if known is None:
            return None
        names.append(known.name)
        part = []
    return names if len(names) >= 2 else None


def _artist_words(words: list, i: int, title: str, channel: str | None, matcher) -> tuple | None:
    """(index after, name, database artist or None) of the longest run of
    words from `i` that a database artist is named exactly, else that the
    channel's name holds - always leaving a word for the title."""
    spans = [title[words[i].start():words[j - 1].end()]
             for j in range(min(len(words) - 1, i + SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), i, -1)
             if words[i].group().lower() not in _TITLE_ARTIST_JOINERS
             and words[j - 1].group().lower() not in _TITLE_ARTIST_JOINERS]
    for span in spans:
        db_artist = _known_exactly(span, matcher)
        if db_artist is not None:
            return i + len(_TITLE_WORD.findall(span)), db_artist.name, db_artist
    channel_words = f" {normalize(channel or '')} "
    for span in spans:
        if (len(name_key(span)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
                and f" {normalize(span)} " in channel_words):
            return i + len(_TITLE_WORD.findall(span)), span, None
    return None


def _known_exactly(name: str, matcher):
    """The database artist named `name` (or with it as a synonym / Latin
    form), not a fuzzy guess nor a part of a joined name - else None."""
    known = matcher.artist(name)
    if known is None:
        return None
    names = [known.name, getattr(known, "name_latin", None), *artist_synonyms(known)]
    return known if name_key(name) in {name_key(n) for n in names if n} else None


_CLOSING_BRACKETS = {"(": ")", "[": "]", "{": "}"}


def _bracket_depth(text: str) -> int:
    """How many brackets ((), [], {}) are open at the end of `text`; a
    closing one without its opening one is skipped."""
    stack = []
    for char in text:
        if char in _CLOSING_BRACKETS:
            stack.append(_CLOSING_BRACKETS[char])
        elif stack and char == stack[-1]:
            stack.pop()
    return len(stack)


def _brackets_balanced(text: str | None) -> bool:
    """Whether every (), [] and {} of `text` is closed in order."""
    stack = []
    for char in text or "":
        if char in _CLOSING_BRACKETS:
            stack.append(_CLOSING_BRACKETS[char])
        elif char in ")]}":
            if not stack or stack.pop() != char:
                return False
    return not stack


def _split_outside_brackets(separator: re.Pattern, title: str) -> list[str]:
    """`title` split at the first `separator` outside any bracket - a dash
    inside one never splits ("Summer Paradise (Future Funk - Vaporwave
    Mix)", "Need for speed Underground 2 (Snoop dogg feat. the doors -
    Riders on the Storm)", 2026-12-09); [title] when there's none."""
    for match in separator.finditer(title):
        if _bracket_depth(title[:match.start()]) == 0:
            return [title[:match.start()], title[match.end():]]
    return [title]


def _split_title(title: str, colon: bool = True) -> tuple[str, str] | None:
    """(artist part, title part) of a video title, by " - " first, else
    (`colon`) by ": " after at most SONG_REQUEST_COLON_ARTIST_MAX_WORDS words;
    never inside a bracket, nor into a side with unbalanced brackets."""
    parts = _split_outside_brackets(_TITLE_ARTIST_SEPARATOR, title)
    if len(parts) < 2:
        if not colon:
            return None
        parts = _split_outside_brackets(_TITLE_ARTIST_COLON, title)
        if len(parts) < 2 or len(parts[0].split()) > SONG_REQUEST_COLON_ARTIST_MAX_WORDS:
            return None
    left, right = parts[0].strip(), parts[1].strip()
    if not (left and right and _brackets_balanced(left) and _brackets_balanced(right)):
        return None
    return left, right


def fetch_video_description(video_id: str) -> str | None:
    """The video's description (yt-dlp), None when it can't be had."""
    from utils.youtube.import_from_playlist import _fetch_video_description
    return _fetch_video_description(video_id)


# video id -> topic_description_credits() of its description, for this run
_credits_by_video: dict = {}


def is_generic_channel_artist(artist: str | None) -> bool:
    """Whether a request's artist is a generic Topic channel ("Release",
    "Release - Topic"), not an artist."""
    base = re.sub(r"\s*-\s*topic$", "", artist or "", flags=re.IGNORECASE).strip().lower()
    return base in GENERIC_TOPIC_CHANNELS


# A record label's channel by its name's last words ("Nuclear Blast Records",
# "SM ENTERTAINMENT"); "Music" alone ends artists' channels too
_LABEL_CHANNEL_RE = re.compile(r"(?:^|\s)(?:records|recordings|music group|entertainment|labels?)\s*$", re.IGNORECASE)


def is_label_channel(channel: str | None, matcher=None) -> bool:
    """Whether a video's channel is a record label's (RECORD_LABEL_CHANNELS,
    or named "... Records" / "... Entertainment"), never the artist: earMUSIC
    uploaded "JENNIFER PAIGE 'CRUSH' - Original Version" (2026-12-11: offered
    as the artist "earMUSIC"). Not when the database knows an artist named so."""
    from utils.common.sanitize.text import strip_topic_channel
    name = strip_topic_channel(channel or "").strip()
    if not name or (normalize(name) not in RECORD_LABEL_CHANNELS and not _LABEL_CHANNEL_RE.search(name)):
        return False
    return matcher is None or _known_exactly(name, matcher) is None


def _description_credits(case: SongRequestCase, nameless: bool = False) -> list[str] | None:
    """The artists the description of the case's YouTube video credits, for
    a request by a generic Topic channel - only when its credit line names
    the requested title. `nameless`: also for a request with no artist (a
    Topic channel without a name, " - Topic")."""
    artist = case.latest.artist
    if not is_generic_channel_artist(artist) and not (
            nameless and not re.sub(r"\s*-\s*topic$", "", artist or "", flags=re.IGNORECASE).strip()):
        return None
    from utils.youtube.import_from_playlist import topic_description_credits
    for video_id in case.youtube_video_ids:
        if video_id not in _credits_by_video:
            description = fetch_video_description(video_id)
            _credits_by_video[video_id] = topic_description_credits(description) if description else None
        credits = _credits_by_video[video_id]
        if credits and normalize(credits[0]) == normalize(case.latest.title or ""):
            return credits[1]
    return None


# video id -> its (artist, title) read by build_metadata_from_item(), for this run
_channel_readings: dict = {}


def fetch_video_info(video_id: str) -> dict | None:
    """The video's yt-dlp metadata, None when it can't be had."""
    from utils.youtube.import_from_playlist import fetch_video_info as fetch
    return fetch(video_id)


def _junk_only_request(case: SongRequestCase) -> bool:
    """Whether the case's title (or the title its suggestion split off) is
    only an upload annotation ("Lyric Video (English / French)"); the part
    after the request title's own dash too, a reading of junk only being
    no suggestion (_no_title_left())."""
    from utils.youtube.import_from_playlist import is_junk_only_title
    split = _split_title(case.latest.title or "", colon=False)
    titles = [case.latest.title, *(s[1] for s in case.suggestions), *(split[1:] if split else ())]
    return any(is_junk_only_title(t) for t in titles)


def channel_suggestion(case: SongRequestCase) -> tuple | None:
    """(artist, title) of the case's YouTube video as the playlist import
    reads its title and channel, for a request whose title is junk only -
    None otherwise, or when the video's data can't be had or gives no
    artist and title."""
    if not case.youtube_video_ids or not _junk_only_request(case):
        return None
    from utils.youtube.import_from_playlist import build_metadata_from_item, is_junk_only_title
    for video_id in case.youtube_video_ids:
        if video_id not in _channel_readings:
            info = fetch_video_info(video_id)
            reading = None
            if info:
                metadata = build_metadata_from_item(
                    {"title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
                     "video_id": video_id})
                artist, title = metadata.artist, metadata.title
                if artist and title and not is_junk_only_title(title):
                    reading = (artist, title)
            _channel_readings[video_id] = reading
        if _channel_readings[video_id]:
            return _channel_readings[video_id]
    return None


def description_suggestions(session, credits: list[str], title: str, matcher) -> list[tuple]:
    """(artist, title) with each credited artist as the main one and the
    others featured in the title, the one with most songs in the database
    first (ties in the description's order). Names as the database spells
    them (_database_spelling())."""
    names = [_database_spelling(name, matcher) for name in credits]
    counts = [_song_count(session, matcher.artist(name)) for name in names]
    suggestions = []
    for i in sorted(range(len(names)), key=lambda i: -counts[i]):
        others = [name for j, name in enumerate(names) if j != i]
        suggestions.append((names[i], f"{title} (feat. {', '.join(others)})" if others else title))
    return suggestions


def _database_spelling(name: str, matcher) -> str:
    """`name` as the database knows it, else as the known artists it is
    side by side ("Fisz Emade Tworzywo" -> "Fisz / Emade / Tworzywo
    Sztuczne"), else as it is."""
    known = _known_exactly(name, matcher)
    if known is not None:
        return known.name
    parts = _known_side_by_side(name, matcher)
    return " / ".join(a.name for a in parts) if parts else name


def _known_side_by_side(name: str, matcher) -> tuple | None:
    """The database artists (_known_exactly()) whose names, one after
    another, are all of `name`'s words - as many as possible, so "Fisz Emade
    Tworzywo" is Fisz, Emade and Tworzywo Sztuczne even though "Fisz Emade"
    is an artist too. None when its words aren't all such names."""
    words = name.split()
    if not 2 <= len(words) <= SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS:
        return None

    @cache
    def most_parts(i: int) -> tuple | None:
        if i == len(words):
            return ()
        best = None
        for j in range(i + 1, len(words) + 1):
            if (i, j) == (0, len(words)):
                continue
            artist = _known_exactly(" ".join(words[i:j]), matcher)
            rest = most_parts(j) if artist is not None else None
            if rest is not None and (best is None or len(rest) + 1 > len(best)):
                best = (artist, *rest)
        return best

    return most_parts(0)


def _song_count(session, artist) -> int:
    """How many songs credit `artist` (main or additional); 0 for None."""
    if artist is None:
        return 0
    return (session.query(Song).filter(Song.artist_id == artist.id).count()
            + session.query(AdditionalSongArtist).filter(AdditionalSongArtist.artist_id == artist.id).count())


# What a requested title may carry that the stored one doesn't, cut only to
# look the song up - never stored (the cleanup keeps these: "Lyrics" may end
# a title, "prod" start a word): a producer credit with no bracket ("Czarne
# lustra prod. White House"), an upload word left at the end
# (DUPLICATE_TITLE_EXTRA_JUNK: "Bloom lyrics"), a bracket naming the song a
# cover is of ("Adam dał imiona zwierzętom (Bob Dylan's 'Man Gave Names to
# All the Animals')"), and the artist heading it before a colon. 2026-11-22:
# the three were added again or left to the owner
_UNBRACKETED_PRODUCER_CREDIT_RE = re.compile(r"\s+(?:prod\b\.?|produced\s+by\b)\s*[^\s()\[\]].*$", re.IGNORECASE)
_TRAILING_UPLOAD_WORDS_RE = re.compile(
    r"[\s\-–—|:]+(?:" + "|".join(map(re.escape, sorted(DUPLICATE_TITLE_EXTRA_JUNK, key=len, reverse=True)))
    + r")\s*$", re.IGNORECASE)
_ORIGINAL_SONG_BRACKET_RE = re.compile(
    r"\s*[(\[][^()\[\]]*?\w['’]s\s+['‘’\"“”„«][^()\[\]]+['‘’\"“”»]\s*[)\]]\s*$")


def title_without_request_junk(title: str | None, artist: str | None) -> str | None:
    """`title` without what only a request's title carries
    (_UNBRACKETED_PRODUCER_CREDIT_RE and the rest) - for finding the song in
    the database, never for storing; `title` itself when nothing is cut or
    nothing would be left."""
    if not title:
        return title
    cut = title
    head, colon, rest = cut.partition(":")
    if colon and rest.strip() and artist and name_key(head) == name_key(artist):
        cut = rest.strip()
    cut = _ORIGINAL_SONG_BRACKET_RE.sub("", cut)
    cut = strip_producer_credit(_UNBRACKETED_PRODUCER_CREDIT_RE.sub("", cut))
    cut = strip_trailing_junk_suffix(_TRAILING_UPLOAD_WORDS_RE.sub("", cut))
    cut = _without_subtitle_tail(cut)
    return cut.strip() or title


_TAIL_WORD_RE = re.compile(r"[^\s()\[\]\-–—|]+")
_UNCLOSED_BRACKET_TAIL_RE = re.compile(r"[(\[][^()\[\]]*$")


def _without_subtitle_tail(title: str) -> str:
    """`title` without a subtitled upload's trailing words
    (SUBTITLE_UPLOAD_WORDS, brackets or not) when they hold a marker word
    ("PL (polskie napisy)", "napisy PL") or are language words ending in a
    bracket Leina Radio cut ("PL (polskie"): "The Hammer Has Fallen PL
    (polskie" is Sabaton's "The Hammer Has Fallen" (2026-12-19). Unchanged
    when nothing would be left."""
    words = list(_TAIL_WORD_RE.finditer(title))
    start = len(words)
    while start > 0 and normalize(words[start - 1][0]) in SUBTITLE_UPLOAD_WORDS:
        start -= 1
    tail = [normalize(w[0]) for w in words[start:]]
    if not tail or start == 0:
        return title
    unclosed = _UNCLOSED_BRACKET_TAIL_RE.search(title)
    if not any(w in SUBTITLE_UPLOAD_MARKER_WORDS for w in tail) and not (
            unclosed and unclosed.start() >= words[start - 1].end()
            and all(w in SUBTITLE_LANGUAGE_WORDS for w in tail)):
        return title
    return title[:words[start].start()].rstrip(" -–—|([")


def _song_in_database(session, case: SongRequestCase, matcher) -> Song | None:
    for video_id in case.youtube_video_ids:
        song = song_for_video(session, video_id)
        if song is not None:
            return song
    song = _song_by_names(case, matcher)
    return None if song is not None and _names_another_version(case, song) else song


def _names_another_version(case: SongRequestCase, song: Song):
    """The version (read_version()) the request's title (as asked or read)
    names when the song found by its names isn't one, else None. Matching
    keeps a plain "<word> Version" with the originals (song_kinds.sure_version():
    "Best Version Ever" may be a title), so "While My Guitar Gently Weeps
    [Love Version]" found the 1968 song and got its video (2026-12-03) - such
    a request goes to the owner instead."""
    from utils.database.song_kinds import sure_version

    if getattr(song, "version_kind", None) or read_version(song.title):
        return None
    stored = normalize(song.title or "")
    for title in (case.latest.title, *(s[1] for s in case.suggestions)):
        if reading := read_version(title):
            return reading
        # A marker run on after the song's title ("... Like Mine 1976 Extended
        # Meow Mix", 2026-12-18), which read_version() can't cut
        asked = normalize(title or "")
        if stored and asked.startswith(stored + " ") \
                and (reading := read_version(f"{song.title} ({asked[len(stored):].strip()})")) \
                and sure_version(reading):
            return reading
    return None


def _possible_doubt(case: SongRequestCase, song: Song, names: "ArtistNames", fetch: bool) -> str | None:
    """Why the song a request may be (case.possible) isn't pre-selected: the
    request names another performer (another_artist_named()), its unknown
    artist looks like a real one (_performer_named()) or it names a version
    the song isn't - "Nullizmatyka - Chyba ją znałem [Live Session]" was
    offered the studio song first (2026-12-18), the owner added the live
    one. None when nothing doubts it."""
    from config.constants import VERSION_LIVE
    if other := another_artist_named(case, song, names, fetch):
        return f'the request names another artist, "{other}"'
    if case.possible is not None and case.possible[1].endswith(_UPLOADER_READING) \
            and (performer := _performer_named(case, fetch)) is not None:
        return f'"{case.latest.artist}" may be a real performer - {performer}'
    if (version := _names_another_version(case, song)) is not None:
        kind = "live version" if version.kind == VERSION_LIVE else f"version ({version.kind})"
        return (f'the request names a {kind}, "{version.label or version.kind}"; this is the '
                + ("studio song" if version.kind == VERSION_LIVE else "original"))
    return None


def _song_by_names(case: SongRequestCase, matcher) -> Song | None:
    metadata = case.metadata()
    readings = [case.metadata(*suggestion) for suggestion in case.suggestions]
    for reading in readings:
        song = matcher.match(reading)
        if song is not None:
            return song
    if is_generic_channel_artist(metadata.artist):
        return _without_request_junk(readings, matcher)
    if not metadata.artist:
        return _without_request_junk(readings, matcher)
    readings.append(metadata)
    song = matcher.match(metadata)
    # The phone cut the artist off a video title at its first dash, so a
    # second one may start a description: "K. Pronko" / "Jestes Lekiem Na
    # Cale Zlo - a great Polish song". Not when it names a version ("- Live"),
    # a project or a cover, which the title alone would lose
    # a title made only of junk ("(HQ)") is None once cleaned
    title_part = (_TITLE_ARTIST_SEPARATOR.split(metadata.title, maxsplit=1)[0]
                  if metadata.title else metadata.title)
    if song is None and title_part != metadata.title and not (
            read_version(metadata.title) or metadata.project or metadata.is_cover):
        song = matcher.match(metadata.copy_with(title=title_part))
    if song is None:
        # Known artists written side by side, "Fisz Emade": the song of one
        # of them - when only one has it
        found = {s.id: s for a in _known_side_by_side(metadata.artist, matcher) or ()
                 if (s := matcher.match(metadata.copy_with(artist=a.name)))}
        song = next(iter(found.values())) if len(found) == 1 else None
    return song or _without_request_junk(readings, matcher)


def _without_request_junk(readings: list, matcher) -> Song | None:
    """The song one of `readings` is with its title's request junk cut
    (title_without_request_junk()) - tried last, after the names as read."""
    for reading in readings:
        cut = title_without_request_junk(reading.title, reading.artist)
        if cut != reading.title and (song := matcher.match(reading.copy_with(title=cut))) is not None:
            return song
    return None


def collect_song_request_cases(session, requests: list[RequestFile], matcher=None,
                               fetch: bool = True, video_check=None) -> list[SongRequestCase]:
    """Group every supported file's song requests by song and settle what
    needs no answer (the videos of songs found in the database saved on
    them, see _settle(); the caller commits). Order: first report first. `matcher`: a
    LocalSongMatcher to use (tests); made here otherwise. `fetch` = False
    asks YouTube nothing (a video's description or title and channel).
    MusicBrainz isn't asked here: the review asks it for one case at a time,
    right before showing it (suggest_from_musicbrainz()) - asked for every
    case first, 24 requests kept the owner waiting ~12 minutes (2026-11-26).
    `video_check` (video id -> plays: True / False / None unknown, e.g.
    VideoCheck()): asked before a request's video is saved on the song it
    already is - one that doesn't play isn't saved (_settle()); None saves
    them unasked (the read-only `mdcli requests list`, tests)."""
    cases: dict[str, SongRequestCase] = {}
    for request in requests:
        if not request.supported:
            continue
        for report in request.song_requests:
            key = song_key(report.artist, report.title)
            cases.setdefault(key, SongRequestCase([])).reports.append(report)
    if not cases:
        return []
    fill_video_lengths(session, cases.values(), ask_youtube=fetch)

    if matcher is None:
        from utils.discoveries.import_engine import LocalSongMatcher
        matcher = LocalSongMatcher(session)
    known = _request_rows(session, RejectedSongRequest), _request_rows(session, SettledSongRequest)
    titles = TitleIndex(session)
    names = ArtistNames(session)
    for key, case in cases.items():
        if case.latest.source == SOURCE_SPOTIFY:
            # Spotify's artist is a real credit, never a channel: nothing
            # to read out of the title ("Petite Meller" / "High Forever"
            # was "The High - Forever")
            case.suggested = spotify_credits(case.latest.artist, case.latest.title)
            case.suggested_from = SUGGESTED_FROM_SPOTIFY if case.suggested else None
        else:
            case.suggested = suggested_artist_title(case.latest.artist, case.latest.title, matcher)
            if case.suggested:
                case.suggested_from = _suggestion_source(case, matcher)
            elif (joined := joined_title_song(case, matcher, titles)) is not None:
                song, sure = joined
                if sure:
                    case.suggested, case.suggested_from = (song.artist.name, song.title), SUGGESTED_FROM_JOINED
                else:
                    case.possible = song, SUGGESTED_FROM_JOINED
        if not case.suggested and (cleaned := cleaned_reading(case)) is not None:
            case.suggested, case.suggested_from = cleaned, SUGGESTED_FROM_CLEANED
        if _settle(session, case, known, matcher, video_check):
            continue
        case.possible = case.possible or possible_song(case, matcher, titles)
        if not fetch:
            continue
        # Only now, the description fetch being slow
        credits = _description_credits(case)
        if credits:
            case.suggested, *case.also_suggested = description_suggestions(
                session, credits, case.latest.title, matcher)
            case.suggested_from = SUGGESTED_FROM_DESCRIPTION
            _settle(session, case, known, matcher, video_check)
            continue
        reading = channel_suggestion(case)
        if reading:
            case.suggested, case.also_suggested = (_database_spelling(reading[0], matcher), reading[1]), []
            case.suggested_from = SUGGESTED_FROM_CHANNEL
            _settle(session, case, known, matcher, video_check)
            continue
        reading = tagged_channel_suggestion(case, matcher) or described_channel_suggestion(case, matcher)
        if reading:
            (case.suggested, case.suggested_from), case.also_suggested = reading, []
            _settle(session, case, known, matcher, video_check)
            continue
        reading = pipe_title_suggestion(case, matcher)
        if reading:
            case.suggested, case.suggested_from, case.also_suggested = reading, SUGGESTED_FROM_PIPE, []
            if _settle(session, case, known, matcher, video_check):
                continue
        _drop_channel_titled(case)
    for case in cases.values():
        if not case.pending:
            continue
        # Last, with the video data the steps above fetched
        case.possible = ((_performers_cover_inside(case, matcher, by_channel=True) if fetch else None)
                         or case.possible or named_artist_song(case, names, titles, fetch))
        if case.possible is not None:
            case.possible_doubt = _possible_doubt(case, case.possible[0], names, fetch) or case.possible_doubt
        drop_implausible_readings(case)
    return list(cases.values())


def _drop_channel_titled(case: SongRequestCase) -> None:
    """The case's readings less those titled with its video's channel name
    (without_channel_titled()); the channel is asked of yt-dlp only when a
    reading is titled with the request's artist, as a swap is."""
    asked = normalize(case.latest.artist or "")
    if not asked or not any(normalize(_BRACKETED.sub("", t or "")) == asked for _, t in case.suggestions):
        return
    left = without_channel_titled(case.suggestions, _video_channel(case))
    if len(left) == len(case.suggestions):
        return
    if case.suggested not in left:
        case.suggested, case.suggested_from = (left[0], case.suggested_from) if left else (None, None)
        left = left[1:]
    case.also_suggested = [r for r in left if r != case.suggested]


def fill_video_lengths(session, cases, ask_youtube: bool = True) -> None:
    """Gives the cases whose length Leina Radio didn't send (140 of 341 added
    requests by 2026-12-03) their video's length, so the owner's rules on
    video_minutes can hold: music.db's youtube_video_durations first, then
    YouTube's Data API for the rest, all cases' videos in one batched
    videos.list (video_durations.video_durations(); what it gets is stored
    in `session`, which the caller commits - or rolls back). Without the API
    (no key or token, an error) the rest stays unknown; a live stream's 0
    isn't a length. `ask_youtube` False reads only music.db."""
    from utils.database.video_durations import stored_video_durations, video_durations

    wanted = [c for c in cases if c.duration_s is None and c.youtube_video_ids]
    ids = [v for c in wanted for v in c.youtube_video_ids]
    if not ids:
        return
    lengths = None
    if ask_youtube:
        try:
            lengths = video_durations(session, ids, commit=False)
        except Exception as exc:
            flog(f"Inbox song requests: the videos' lengths couldn't be asked: {exc}")
    if lengths is None:  # what was stored before an error counts
        try:
            lengths = stored_video_durations(session, ids)
        except Exception as exc:
            flog(f"Inbox song requests: music.db's video lengths couldn't be read: {exc}")
            return
    for case in wanted:
        case.video_length_s = next((lengths[v] for v in case.youtube_video_ids if (lengths.get(v) or 0) > 0), None)


def _suggestion_source(case: SongRequestCase, matcher) -> str:
    """Where suggested_artist_title()'s reading of the case comes from."""
    artist, title = case.latest.artist, case.latest.title
    if _BRACKETED.sub("", case.suggested[1]).strip() == artist:
        return SUGGESTED_FROM_SWAP
    if (title and case.suggested[1] == title and (known := known_at_channel_start(artist, matcher)) is not None
            and case.suggested[0] == known.name):
        return SUGGESTED_FROM_CHANNEL_START
    if _co_artist_reading(artist, title or "", matcher) == case.suggested:
        return SUGGESTED_FROM_CO_ARTIST
    return SUGGESTED_FROM_TITLE


class TitleIndex:
    """Every song by its titles (latin_names.song_titles(), normalize()d),
    read at the first lookup - for one run's requests."""

    def __init__(self, session):
        self.session = session
        self._by_title = None

    def songs(self, title: str | None) -> list[Song]:
        if self._by_title is None:
            self._by_title = {}
            from utils.database.latin_names import song_titles
            for song in self.session.query(Song).all():
                for key in {normalize(t) for t in song_titles(song)} - {""}:
                    self._by_title.setdefault(key, []).append(song)
        return list(self._by_title.get(normalize(title or ""), []))

    def resembling(self, title: str) -> list[Song]:
        """The songs titled a spelling variant of `title`
        (title_spelling_variant(): "All About The Money" for "All 'Bout The
        Money"), not titled `title` itself."""
        from rapidfuzz import fuzz, process
        from utils.common.text_utils import title_spelling_variant

        self.songs(None)
        key = normalize(title)
        # rapidfuzz first: comparing every title by SequenceMatcher takes seconds
        close = process.extract(key, list(self._by_title), scorer=fuzz.ratio, limit=None,
                                score_cutoff=SONG_REQUEST_RESEMBLING_TITLE_MIN_RATIO)
        return list({song.id: song for found, _, _ in close if found != key for song in self._by_title[found]
                     if title_spelling_variant(title, song.title)}.values())


def _kind_fits(case: SongRequestCase, songs: list) -> list:
    """`songs` less the full albums unless the request looks like one (its
    title's marker or its length, song_kinds.looks_like_full_album()) -
    songs_for_entry()'s rule, for the songs a request may be: "Original
    Soundtrack" / "The Last of Us Part II", 206 s, was offered Gustavo
    Santaolalla's full album of that title, pre-selected (2026-12-17)."""
    from utils.database.song_kinds import is_full_album, looks_like_full_album
    whole = looks_like_full_album(case.latest.title, case.duration_s)
    return [s for s in songs if whole or not is_full_album(s)]


def joined_title_song(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, sure) when the request's artist - one the database doesn't
    know - and its title are the two halves of the one song of the database
    titled "<artist> - <title>" (normalized): "В Питере" / "пить" is
    Ленинград's "В Питере — пить" (Leina Radio cut the video title at its
    dash, 2026-12-02). `sure` when that title is SONG_REQUEST_JOINED_TITLE_MIN_CHARS
    long and 3 words or more (the review offers it otherwise). None for
    none or several."""
    artist, title = case.latest.artist, case.latest.title
    if not artist or not title or is_generic_channel_artist(artist) or matcher.artist(artist) is not None:
        return None
    joined = f"{artist} - {title}"
    found = _kind_fits(case, titles.songs(joined))
    if len(found) != 1:
        return None
    key = normalize(joined)
    return found[0], len(key) >= SONG_REQUEST_JOINED_TITLE_MIN_CHARS and len(key.split()) >= 3


def possible_song(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, why) a request nothing settled may be, for the review to offer
    first: its known artist's one song titled as the artist itself, the
    request's title being about as alike to that name
    (SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY) - "Defekt Muzgó" / "Defekt
    mózgu" is the band's song stored as "Defekt Muzgó" (2026-12-02) -, else
    the one song of it the title names once its cover credit and a trailing
    "by <the artist>" are cut (_credited_title_song()), else the song the
    request's names read loosely are (_loosely_named_song()), else the song
    of its title an artist of a resembling name has
    (_resembling_artist_song()). None otherwise."""
    from utils.common.text_utils import similarity

    artist, title = case.latest.artist, case.latest.title
    known = _known_exactly(artist, matcher) if artist and title else None
    if known is not None:
        names = {normalize(n) for n in (known.name, getattr(known, "name_latin", None), *artist_synonyms(known))
                 if n}
        if (credited := _credited_title_song(case, known, names)) is not None:
            return credited
        songs = _kind_fits(case, [s for s in getattr(known, "songs", None) or [] if normalize(s.title or "") in names])
        if len(songs) == 1 and any(similarity(normalize(title), n) >= SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY
                                   for n in names):
            return songs[0], f'{known.name}\'s song titled as the artist itself - "{title}" may be its real title'
    return (_loosely_named_song(case, matcher) or _performers_cover_inside(case, matcher)
            or _resembling_artist_song(case, titles) or _song_titled_as_artist(case, matcher, titles)) if title else None


def _song_titled_as_artist(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, why) for a request whose title says only what the upload is
    (describes_song()'s "song", or _CLIP_WORDS): the one song titled as its
    artist part, one the database knows no artist by - "Ki czort" /
    "videoklip" is Ørganek's, "\"Czeczenia\" (Chechnya)" / "Polish song about
    the war in Chechnya" Leszek Czajkowski's (2026-12-22, both offered
    nothing). None for none or several."""
    artist, title = case.latest.artist, case.latest.title
    if not artist or matcher.artist(artist) is not None \
            or (normalize(title) not in _CLIP_WORDS and describes_song(title) != "song"):
        return None
    songs = _kind_fits(case, titles.songs(_described_name(artist)))
    if len(songs) != 1:
        return None
    return songs[0], (f'the only song titled "{songs[0].title}" ({_song_artist_name(songs[0])}) - the request\'s title '
                      f'"{title}" only says what the upload is')


def _performers_cover_inside(case: SongRequestCase, matcher, by_channel: bool = False) -> tuple | None:
    """(song, why) for a request saying it is a cover, by a known artist: that
    artist's one cover whose title stands in the request's title as whole
    words and names a song by itself (is_distinctive_title()) - "GTA 4 Theme
    Song Piano Cover (Liberty City Nocturne)" is GTASeriesVideos' "GTA 4
    Theme Song", "If Pumped Up Kicks was an 80s song... (Synthwave Cover)"
    Philipp's "Pumped Up Kicks" (2026-12-19, both offered nothing). None
    otherwise; never a song that isn't a cover. `by_channel`: the performer
    is the video's channel (asked of yt-dlp for a title saying "cover"), the
    request's artist the one covered - ABBA's "Gimme Gimme Gimme Cover in
    Attic Greek (BRONZECORE)" on "the_miracle_aligner" was offered ABBA's own
    song (2026-12-22)."""
    from utils.common.cover_names import read_cover
    from utils.database.song_kinds import is_cover
    from utils.discoveries.import_engine import _title_core, is_distinctive_title

    report = case.latest
    if not report.artist or not report.title:
        return None
    performer, covered = report.artist, None
    if by_channel:
        if not re.search(r"\bcover\b", report.title, re.IGNORECASE) or (covered := matcher.artist(performer)) is None:
            return None
        performer = (_video_channel(case) or "").replace("_", " ")
    elif read_cover(None, report.title) is None:
        return None
    known = matcher.artist(performer) if performer else None
    if known is None or normalize(known.name) != normalize(performer):
        return None
    asked = f" {_title_core(report.title)} "
    found = [song for song in getattr(known, "songs", None) or []
             if is_cover(song) and not getattr(song, "version_kind", None) and is_distinctive_title(song.title or "")
             and (covered is None or song.covered_artist_id == covered.id)
             and f" {_title_core(song.title)} " in asked]
    if len(found) != 1:
        return None
    return found[0], (f'{_song_artist_name(found[0])}\'s cover "{found[0].title}" - its title stands in the '
                      "request's")


def _resembling_artist_song(case: SongRequestCase, titles: TitleIndex) -> tuple | None:
    """(song, why) for the one song titled as the request (as the import
    reads it) whose artist (main or additional, by its name, Latin form or a
    synonym) is a name the request's artist starts with or that starts it
    (related_artist_names(): "Elijah N" / "Elijah"), one of the request's
    joined artists ("Vanic x K.Flay": Zella Day's "Make Me Fade" with
    K.Flay), or a typo apart (title_spelling_variant(): "Meja" / "Maja");
    when no song has the very title, a title a typo apart too ("All 'Bout
    The Money" / "All About The Money"). Never pre-selected (owner,
    2026-12-17: "Queen" / Queen Latifah's song is the Santana case again):
    case.possible_doubt says why it may be the song. A version, a full album or a
    cover is never offered for a request that isn't one (a request naming a
    version isn't looked up). 2026-12-16: all three were offered only adding
    them again. None for none or several."""
    from utils.common.artist_credits import propose_artist_split
    from utils.common.text_utils import title_spelling_variant
    from utils.database.song_artists import song_all_artists
    from utils.database.song_kinds import is_cover, is_full_album

    asked = (case.latest.artist or "").strip()
    entry = case.metadata()
    title = entry.title or case.latest.title
    if not asked or not title or is_generic_channel_artist(asked) or read_version(title):
        return None
    split = propose_artist_split(asked)
    parts = {normalize(n) for n in (*split.main, *split.feat)} - {normalize(asked)} if split else set()

    def how(song) -> str | None:
        """Why the song's artist may be the one the request names."""
        if is_full_album(song) or getattr(song, "version_kind", None) or is_cover(song) != bool(entry.is_cover):
            return None
        for artist in song_all_artists(song):
            for name in filter(None, (artist.name, getattr(artist, "name_latin", None), *artist_synonyms(artist))):
                if related_artist_names(asked, name):
                    return f'"{artist.name}" may be the request\'s "{asked}"'
                if normalize(name) in parts:
                    return f'it credits {artist.name}, one of the request\'s artists "{asked}"'
                if title_spelling_variant(asked, name):
                    return f'"{artist.name}" may be the request\'s "{asked}" misspelt'
        return None

    found = {song.id: (song, reading) for song in titles.songs(title) if (reading := how(song))}
    if not found:
        found = {song.id: (song, f"{reading}, the title spelt otherwise")
                 for song in titles.resembling(title) if (reading := how(song))}
    if len(found) != 1:
        return None
    [(song, why)] = found.values()
    case.possible_doubt = why
    return song, f'{_song_artist_name(song)}\'s "{song.title}" - {why}'


# The artist with the song's title in quotes in a request's artist field:
# "JENNIFER PAIGE 'CRUSH'" / "Original Version" (2026-12-11)
_ARTIST_QUOTED_TITLE_RE = re.compile(r"^(?P<name>[^'‘’\"“”„«»]+?)\s+['‘’\"“”„«](?P<title>[^'‘’\"“”„«»]+)['‘’\"“”»]\s*$")
# A leading track number with only a space after it ("12 Aria Skoluby"),
# which strip_track_number_prefix() leaves ("1979" stays a title)
_LEADING_NUMBER_RE = re.compile(r"^\d{1,3}\s+(?=\D)")
# How many words a title may run on past a stored title it starts with for
# that to be upload junk, not a longer title ("Love" isn't "Love Me Do")
_JUNK_TAIL_MIN_WORDS = 3


def _artist_with_quoted_title(artist: str | None, matcher) -> tuple | None:
    """(the database's artist name, title) of a request's artist field
    "<known artist> '<title>'" ("JENNIFER PAIGE 'CRUSH'"); None otherwise."""
    match = _ARTIST_QUOTED_TITLE_RE.match((artist or "").strip())
    known = _known_exactly(match["name"].strip(), matcher) if match else None
    return (known.name, match["title"].strip()) if known is not None and match["title"].strip() else None


def _title_variants(title: str, asked_artist: str | None, reading_artist: str) -> list[tuple[str, str]]:
    """(title, how it was read) to look a reading's song up by, as asked
    first: the part before a " - ", without a leading track number, each
    bracket's text ("[Kono Yubi Tomare]": a Latin title), and joined with
    the request's own artist when that is the stored title's other half
    ("L'homme armé" / "The Armed Man - Karl Jenkins": Karl Jenkins' "L'homme
    armé - The Armed Man")."""
    variants = [(title, "")]
    head = _split_outside_brackets(_TITLE_ARTIST_SEPARATOR, title)[0].strip()
    if head and head != title:
        variants.append((head, f'the part before " - " ("{head}")'))
    if (bare := _LEADING_NUMBER_RE.sub("", title)) != title and bare.strip():
        variants.append((bare.strip(), "without the track number"))
    for bracket in _BRACKETED.findall(title):
        inner = bracket.strip("()[] ")
        if inner and inner != title:
            variants.append((inner, f'the bracket "{inner}" as the title'))
    if asked_artist and name_key(asked_artist) != name_key(reading_artist):
        for joined in (f"{asked_artist} - {title}", f"{title} - {asked_artist}"):
            variants.append((joined, f'the request\'s artist and title together ("{joined}")'))
    return variants


def _junk_tail_only(title: str, song: Song) -> bool:
    """Whether `song` isn't just a stored title `title` starts with and runs
    on past by a word or two (LocalSongMatcher._title_prefix()'s loose
    reading: "Love" for "Love Me Do") - such a tail must be
    _JUNK_TAIL_MIN_WORDS words or more, upload junk ("Tubthumping Officiel
    official Soundtrack World Cup 98")."""
    from utils.database.latin_names import song_titles
    from utils.discoveries.import_engine import _title_core

    wanted = _title_core(title)
    for stored in filter(None, map(_title_core, song_titles(song))):
        if wanted == stored or not wanted.startswith(stored + " "):
            return True
        if len(wanted[len(stored):].split()) >= _JUNK_TAIL_MIN_WORDS:
            return True
    return False


def _loosely_named_song(case: SongRequestCase, matcher) -> tuple | None:
    """(song, why) the request may be read loosely, as an import's "similar
    song" question reads it (LocalSongMatcher.match_similar() with its title
    guesses: a similar title, "Cum On Feel The Noize" / "Cum on Feel Noize",
    or one it starts with before upload junk, "Tubthumping Officiel official
    ..."), by its known artist, a reading's (case.suggestions: a known artist
    named inside the title) or the artist field's own quoted title
    (_artist_with_quoted_title()), each title also read as _title_variants()
    gives it. A title naming a live performance (read_version(): "(Live
    session)", "- Eurovision 2009") is looked up without it - the same song,
    maybe another recording, only offered -; one naming any other version
    (an edit, a remix, acoustic) isn't looked up: "Superstition (Todd Terje
    Edit)" is no "Superstition". Last, for a request whose artist the
    database doesn't know (an uploader: "KianLowes"), the one song titled so
    when the title is distinctive (is_distinctive_title()) and nothing
    reads another artist out of the request. 2026-12-11: none
    of these was offered and most were added again. None otherwise."""
    from config.constants import VERSION_LIVE
    from utils.discoveries.import_engine import is_distinctive_title

    report = case.latest
    entries = []
    if report.artist and matcher.artist(report.artist) is not None:
        entries.append(case.metadata())
    entries += [case.metadata(*reading) for reading in case.suggestions if reading[0] and matcher.artist(reading[0])]
    if (quoted := _artist_with_quoted_title(report.artist, matcher)) is not None:
        entries.append(case.metadata(*quoted))
    for entry in entries:
        if not entry.title:
            continue
        version = read_version(entry.title)
        if version is not None and version.kind != VERSION_LIVE:
            continue
        live = f' - the request names a live performance ("{version.label or version.kind}"), maybe another ' \
               f"recording" if version is not None else ""
        title = version.title if version is not None else entry.title
        for variant, how in _title_variants(title, report.artist, entry.artist):
            wanted = entry.copy_with(title=variant)
            song = matcher.match(wanted) or matcher.match_similar(wanted, title_guesses=True)
            if song is None or not _junk_tail_only(variant, song):
                continue
            read = f", read as {how}" if how else ""
            return song, (f'{_song_artist_name(song)}\'s "{song.title}" - the request\'s title read loosely'
                          f'{read}{live}')
    # A reading's artist (a new one: a known one was looked up above) is no uploader
    asked = case.metadata()
    if (case.suggested or not asked.title or not is_distinctive_title(asked.title) or read_version(asked.title)
            or (report.artist and matcher.artist(report.artist) is not None)):
        return None
    song = matcher.match_similar(asked.copy_with(artist=None), title_guesses=True)
    if song is None:
        return None
    return song, f'the only song titled "{song.title}" - the request\'s artist "{report.artist}" {_UPLOADER_READING}'


# The end of the reason _loosely_named_song() gives for another artist's song
# of the title an unknown artist asked for (_possible_doubt() looks for it)
_UPLOADER_READING = "is none the database knows (an uploader?)"


def _performer_named(case: SongRequestCase, fetch: bool) -> str | None:
    """Why the request's artist, one music.db doesn't know, looks like a real
    performer rather than an uploader - its video's channel is its "- Topic"
    or "VEVO" one, the video's title starts "<artist> - ", MusicBrainz knows
    an artist of that name -, else None. `fetch` = False reads only video
    data fetched already. "Rick Astley - Never Gonna Give You Up" was offered The Black Keys'
    cover first as "the only song titled so" (2026-12-18)."""
    from utils.common.musicbrainz_artists import artist_on_musicbrainz

    key = name_key(case.latest.artist or "")
    for info in [video_info(case)] if fetch else [_video_infos.get(v) for v in case.youtube_video_ids]:
        info = info or {}
        channel = info.get("channel") or info.get("uploader") or ""
        base = channel_base_name(channel) or re.sub(r"\s-\s*topic\s*$", "", channel, flags=re.IGNORECASE)
        if base != channel and name_key(base) == key:
            return f'its video is on the channel "{channel}"'
        if name_key((info.get("title") or "").split(" - ", 1)[0]) == key and " - " in (info.get("title") or ""):
            return "its video's title starts with the name"
    if artist_on_musicbrainz(case.latest.artist):
        return "MusicBrainz knows an artist of that name"
    return None


# ==================== a known artist and their song named anywhere ====================

# A soundtrack's, a game's or a radio station's name standing as a request's
# artist ("Fifa 11 Soundtrack", "Mafia Soundtrack", "IF99", "Grand Theft Auto:
# LCS (Music from Head Radio)"): never a performer, the title may be any artist's
_COMPILATION_ARTIST_RE = re.compile(r"(?:^| )(?:soundtrack|soundtracks|ost|o s t|radio|music from|gta|"
                                    r"grand theft auto|fifa|mafia|game|games)(?: |$)")
# Words a single-word "artist" named in a title isn't counted as another
# performer for (they're an upload's words, whatever artist bears the name)
_NAMED_ARTIST_STOP_WORDS = {"official", "video", "audio", "lyrics", "lyric", "live", "remix", "music", "topic",
                            "version", "original", "soundtrack", "radio", "cover", "intro", "outro", "edit",
                            "full", "album", "single", "remastered", "remaster", "hd", "hq", "feat", "with"}
# Connecting two performers credited together ("Bing Crosby and The Andrews Sisters")
_CO_CREDIT_WORDS = {*ARTIST_JOINING_WORDS, "with", "feat", "ft", "featuring", "x", "vs"}
_NAMED_ARTIST_MAX_WORDS = 6
_SEGMENT_BREAK = "\x00"
_QUOTED_RE = re.compile(r"[\"“”„«»]+[^\"“”„«»]*[\"“”„«»]+|''[^']*''")


class ArtistNames:
    """Every artist by its normalize()d names (name, Latin form, synonyms;
    "&" also as "and"; in Latin letters, script_utils.matching_key(): "Н.Р.М."
    is "N.R.M."; a long enough name without its leading "The" -
    "KLEZMATICS" is The Klezmatics -; a joined name's parts in any order
    under _parts_key() - "MARO & NASAYA" is "NASAYA & MARO"), read at the
    first lookup - for one run's requests."""

    def __init__(self, session):
        self.session = session
        self._by_name = None

    def by_name(self) -> dict:
        if self._by_name is None:
            from utils.common.script_utils import matching_key
            from utils.database.datatables import Artist
            self._by_name = {}
            for artist in self.session.query(Artist).all():
                names = (artist.name, getattr(artist, "name_latin", None), *artist_synonyms(artist))
                for name in filter(None, names):
                    keys = {normalize(name), normalize(name.replace("&", " and "))} - {""}
                    keys |= {k[4:] for k in keys if k.startswith("the ") and len(k) - 4 >= _BARE_THE_NAME_MIN_CHARS}
                    keys |= set(filter(None, map(_parts_key, keys)))
                    keys |= {matching_key(k) for k in keys if not k.startswith("\x01")}
                    for key in keys:
                        if len(key) >= 3 and not key.isdigit() and key not in GENERIC_TOPIC_CHANNELS:
                            self._by_name.setdefault(key, []).append(artist)
        return self._by_name

    def spans(self, words: list) -> list[tuple]:
        """(start, end, artist) of every known artist's name among `words`
        (n-grams that never cross a _SEGMENT_BREAK)."""
        by_name, found = self.by_name(), []
        for start in range(len(words)):
            for end in range(start + 1, min(len(words), start + _NAMED_ARTIST_MAX_WORDS) + 1):
                if words[end - 1] == _SEGMENT_BREAK:
                    break
                key = " ".join(words[start:end])
                for artist in {a.id: a for k in (key, _parts_key(key)) if k for a in by_name.get(k, ())}.values():
                    found.append((start, end, artist))
        # Only the longest of one artist's names: "Andrews Sisters" inside "The Andrews Sisters"
        return [(s, e, a) for s, e, a in found
                if not any(o.id == a.id and s2 <= s and e <= e2 and (s2, e2) != (s, e) for s2, e2, o in found)]


# A name left after its leading "The" counts alone only this long: "The
# Klezmatics" is "KLEZMATICS", "The Band" isn't every "band"
_BARE_THE_NAME_MIN_CHARS = 6


def _parts_key(key: str) -> str | None:
    """A normalize()d joined name ("maro and nasaya") as its parts sorted,
    marked apart from plain names; None for a name of one part."""
    parts = key.split(" and ")
    return "\x01" + " and ".join(sorted(parts)) if len(parts) > 1 and all(parts) else None


def _segment_words(texts) -> list[str]:
    words = []
    for text in texts:
        if text:
            words += [*normalize(text.replace("&", " and ")).split(), _SEGMENT_BREAK]
    return words


# Where a title may start or end inside a request's or a video's title: a
# dash, a colon, a bracket (Japanese "「」" too: "嘘とカメレオン「されど奇術師は賽を振る」MV"),
# quotes, "by" / "with" / "feat." ("Paulina by No Doubt", "Renegade Styx with
# lyrics", "Fela Kuti- Zombie")
_TITLE_CHUNK_PATTERN = (r"\s+[-–—~]+\s*|\s*[-–—~]+\s+|[:|/\\()\[\]{}\"“”„«»「」『』]+|''|"
                        r"\s+(?:by|with|feat\.?|ft\.?|featuring)\s+|\s+(?:feat|ft|prod)\.")
_TITLE_CHUNK_RE = re.compile(_TITLE_CHUNK_PATTERN, re.IGNORECASE)
# ... a "/" kept too, being part of a title: Archive's "Collapse/Collide" in
# '"1984" & Archive: "Collapse/Collide"' (2026-12-17)
_TITLE_CHUNK_KEEPING_SLASH_RE = re.compile(_TITLE_CHUNK_PATTERN.replace("/", "", 1), re.IGNORECASE)
# A title quoted after a guest's credit: "DIE ANTWOORD ft. The Black Goat
# ‘ALIEN’ (Official Video)" is Die Antwoord's "Alien" (2026-12-17); single
# quotes count only here, being apostrophes elsewhere
_FEAT_QUOTED_TITLE_RE = re.compile(
    rf"(?:^|\s){FEAT_WORD}\s+[^'‘’\"“”]+?\s+['‘\"“]([^'‘’\"“”]+)['’\"”](?=\s|$|[(\[])", re.IGNORECASE)
_VERSION_CUT_WORDS = {"live", "acoustic", "unplugged", "remix", "edit", "official", "lyrics", "video", "audio"}
_EDGE_JUNK_WORDS = _NAMED_ARTIST_STOP_WORDS | {"lyrics", "official", "song", "hd", "hq", "ost", "soundtrack", "the"}


def _title_chunk_keys(texts: list[str], names: "ArtistNames") -> set[str]:
    """Every way a title may stand in the texts: a piece between separators
    (_TITLE_CHUNK_RE, also keeping a "/") or quoted after a "ft. X"
    (_FEAT_QUOTED_TITLE_RE), also with known artists' names, junk words
    (_EDGE_JUNK_WORDS) and numbers (a track number, a year) cut off either
    end - "Renegade Styx" -> "renegade". A title is one of these whole,
    never a part of a longer one ("Love" isn't "Love Me Do")."""
    by_name, keys = names.by_name(), set()
    for text in filter(None, texts):
        for chunk in (*_TITLE_CHUNK_RE.split(text), *_TITLE_CHUNK_KEEPING_SLASH_RE.split(text),
                      *_FEAT_QUOTED_TITLE_RE.findall(text)):
            todo = [tuple(normalize((chunk or "").replace("&", " and ")).split())]
            while todo:
                words = todo.pop()
                if not words or " ".join(words) in keys:
                    continue
                keys.add(" ".join(words))
                cut = next((i for i, w in enumerate(words) if i and w in _VERSION_CUT_WORDS), None)
                if cut is not None:
                    # "volim te live AV": what stands before a version's word
                    todo.append(words[:cut])
                if words[0].isdigit() or words[0] in _EDGE_JUNK_WORDS:
                    todo.append(words[1:])
                if words[-1].isdigit() or words[-1] in _EDGE_JUNK_WORDS:
                    todo.append(words[:-1])
                for n in range(1, min(len(words), _NAMED_ARTIST_MAX_WORDS) + 1):
                    if " ".join(words[:n]) in by_name:
                        todo.append(words[n:])
                    if " ".join(words[-n:]) in by_name:
                        todo.append(words[:-n])
    return keys


def _find_phrase(words: list, phrase: list, avoid: tuple) -> list[int]:
    """Where `phrase` starts among `words`, never overlapping `avoid` (start, end)."""
    n = len(phrase)
    return [i for i in range(len(words) - n + 1) if words[i:i + n] == phrase
            and (i + n <= avoid[0] or i >= avoid[1])]


def _request_texts(case: SongRequestCase, fetch: bool, names: "ArtistNames | None" = None) -> list[str]:
    """What a request says, each its own segment: its artist, its title, its
    video's title and the channel when it names the artist - an artist's own
    "- Topic" channel ("Dusk" on "Gidge - Topic"), or one named exactly as a
    known artist ("Cuphead - Die House [...]" on "The Musical Ghost") - and
    the artists and track YouTube Music credits the video with (yt-dlp's
    "artists" / "track"): "Группа крови" on the band's own channel "Группа
    КИНО" is credited to "Кино" (2026-12-18, offered nothing)."""
    report = case.latest
    texts = [report.artist, report.title]
    # Only a video an earlier step fetched: a real title needs no video data
    # (yt-dlp is slow), test_a_real_title_needs_no_video_data
    info = next((_video_infos[v] for v in case.youtube_video_ids if _video_infos.get(v)), None) if fetch else None
    if info is not None:
        texts.append(info.get("title"))
        texts += [*(info.get("artists") or [info.get("artist")]), info.get("track")]
        channel = (info.get("channel") or info.get("uploader") or "").replace("_", " ")
        if re.search(r"\s-\s*topic\s*$", channel, re.IGNORECASE) and not is_generic_channel_artist(channel):
            texts.append(re.sub(r"\s*-\s*topic\s*$", "", channel, flags=re.IGNORECASE))
        elif names is not None and channel and names.by_name().get(normalize(channel)):
            texts.append(channel)
    return [t for t in texts if t]


_INNER_CREDIT_RE = re.compile(r"\s*\((?:ft|feat|featuring|prod)\.?\s[^()]*\)", re.IGNORECASE)


def _wanted_version(case: SongRequestCase, texts: list[str]):
    """The version a request's texts name surely (song_kinds.sure_version()), else None."""
    from utils.database.song_kinds import sure_version
    for text in texts[1:]:
        # A credit inside the version's bracket hides it: "Die House
        # [Electro Swing Remix (ft. OR3O)]"
        reading = read_version(text) or read_version(_INNER_CREDIT_RE.sub("", text))
        if reading is not None and sure_version(reading):
            return reading
    return None


def _fits_version(song: Song, wanted) -> bool:
    """A live request may be the studio song (another recording, only
    offered); any other version only that version: "B.T.T.T.T.R.Y. (Bag
    Raiders Remix)" is no "B.T.T.T.T.R.Y."."""
    from config.constants import VERSION_LIVE
    kind = getattr(song, "version_kind", None)
    if wanted is None:
        return kind is None or kind == VERSION_LIVE
    return kind == wanted.kind or (wanted.kind == VERSION_LIVE and kind is None) \
        or normalize(wanted.label or wanted.kind) in normalize(song.title or "")


def named_artist_song(case: SongRequestCase, names: ArtistNames, titles: "TitleIndex",
                      fetch: bool = True) -> tuple | None:
    """(song, why) when the request's texts (_request_texts()) name a known
    artist and, apart from that name, one of the artist's song titles - the
    one such song (the longest title wins a tie of several only when it's
    longer). Wherever they stand: after a game's or a radio's prefix ("Mafia
    2: Held for Questioning - Farrell ''Rusty'' Draper" is Rusty Draper's
    #912), swapped, "Paulina by No Doubt", "Renegade Styx with lyrics", the
    artist in a "- Topic" channel. A request saying it is a cover may also
    be the artist's one cover of another artist it names, by any title.
    The title must be a whole piece of a text (_title_chunk_keys()). The
    version rule of _fits_version(). 2026-12-11: 61
    of a playlist's 100 songs already in the database were offered nothing,
    some with readings like "04" / "Free Yourself"."""
    from utils.database.latin_names import song_titles
    from utils.database.song_kinds import is_full_album, looks_like_full_album

    from utils.common.cover_names import read_cover
    from utils.database.song_kinds import is_cover

    texts = _request_texts(case, fetch, names)
    words = _segment_words(texts)
    wanted = _wanted_version(case, texts)
    whole_album = any(looks_like_full_album(t, case.duration_s) for t in texts[1:])
    covers = [reading for t in texts[1:] if (reading := read_cover(None, t)) is not None]
    cover = bool(covers)
    # A cover credit naming the original's artist: the performer's song of the
    # title is its cover, marked or not ("The Edge of Glory - Walk off the
    # Earth (Lady Gaga Cover) Ft. Roomie", 2026-12-17); "Nadji me (Band
    # Cover)" names none, Oktobar 1864's "Nadji me" being the original
    # ... each of a joined credit's artists: Daft Punk's own "Get Lucky" isn't
    # "Get Lucky (Daft Punk & Pharrell Williams Cover)" (2026-12-19)
    covered = {name_key(n) for r in covers if r.covered for n in (r.covered, *_joined_parts(r.covered))}
    spans = names.spans(words)
    chunks = _title_chunk_keys(texts, names)
    latin_chunks = {}
    found = {}
    first = words.index(_SEGMENT_BREAK) if case.latest.artist and _SEGMENT_BREAK in words else 0
    for start, end, artist in spans:
        rest = [w for i, w in enumerate(words[:first]) if not start <= i < end]
        if end <= first and len(rest) == 1 and rest[0].isalpha() and rest[0] not in _EDGE_JUNK_WORDS:
            continue  # a first name more: "Carlos Santana" isn't Santana (related_artist_names())
        # The artist's name wherever it stands is no title: "Cave Story" in
        # "Cave Story Remastered Soundtrack"
        named = [(a, b) for a, b, other in spans if other.id == artist.id]
        others = {other.id for _, _, other in spans if other.id != artist.id}
        for song in getattr(artist, "songs", None) or []:
            if (is_full_album(song) and not whole_album) or not _fits_version(song, wanted) \
                    or (cover and not is_cover(song) and (not covered or name_key(artist.name) in covered)):
                continue
            if cover and getattr(song, "covered_artist_id", None) in others and song.id not in found:
                # Its cover of another artist named, whatever its title: "Baldur's
                # Gate II + Dark Alliance - Acoustic Guitar Cover (with TABs)" on
                # Guitars & Dragons' channel is its "Acoustic Guitar Medley"
                found[song.id] = (song, (0, False, end - start))
            for title in song_titles(song):
                for phrase, exact in _title_phrases(title, chunks, latin_chunks):
                    for at in _find_phrase(words, phrase, (start, end)):
                        if any(a <= at and at + len(phrase) <= b for a, b in named):
                            continue
                        score = (len(phrase), exact, end - start)
                        if score > found.get(song.id, (None, ()))[1]:
                            found[song.id] = (song, score)
    if not found:
        return _soundtrack_title_song(case, names, titles, wanted)
    ranked = sorted(found.values(), key=lambda pair: pair[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1][:2] == ranked[1][1][:2]:
        tied = [song for song, score in ranked if score[:2] == ranked[0][1][:2]]
        if (song := _requested_performers_cover(case, tied, names)) is None:
            return None
    else:
        song = ranked[0][0]
    return song, (f'{_song_artist_name(song)}\'s "{song.title}" - both are named in the request or its video\'s '
                  "title")


def _joined_parts(name: str) -> list[str]:
    """The artists a joined credit ("Daft Punk & Pharrell Williams") names, [] for one."""
    from utils.common.artist_credits import propose_artist_split
    split = propose_artist_split(name)
    return [*split.main, *split.feat] if split else []


def _requested_performers_cover(case: SongRequestCase, tied: list, names: ArtistNames) -> Song | None:
    """Of songs named in a request equally well, the one by the artist the
    request asks for (its artist field, a known artist) when it is a cover of
    every other one's artist - the original's artist named beside the title
    ("Daft Punk | Something About Us | Pomplamoose" asked as Pomplamoose's
    "Daft Punk" is its cover #1807, not Daft Punk's song, 2026-12-19). None
    otherwise."""
    from utils.database.song_artists import song_all_artists

    asked = {a.id for a in names.by_name().get(normalize(case.latest.artist or ""), ())}
    mine = [s for s in tied if asked & {a.id for a in song_all_artists(s)}]
    if len(mine) != 1 or not getattr(mine[0], "covered_artist_id", None):
        return None
    others = [s for s in tied if s is not mine[0]]
    return mine[0] if all(mine[0].covered_artist_id in {a.id for a in song_all_artists(s)} for s in others) else None


def _title_phrases(title: str, chunks: set, latin_chunks: dict) -> list[tuple[list, bool]]:
    """(words, exact) a stored `title` may stand in a request's texts as -
    one of `chunks` (_title_chunk_keys()): without its brackets, or with
    them when nothing else is left ("? (Fragezeichen)"), each part of a
    "<title> - <other title>" ("Barikadn - Barricades" is "Barikadn"), and
    in the other alphabet (script_utils.matching_key(): "Мінск-Менск" is
    "Minsk-Mensk"). `latin_chunks`: the chunks by their matching key, filled
    at the first call of a request. `exact`: the whole title as stored."""
    from utils.common.script_utils import matching_key

    whole = normalize(title)
    keys = [normalize(remove_brackets(title) or "") or whole]
    parts = _split_outside_brackets(_TITLE_ARTIST_SEPARATOR, title)
    keys += [normalize(remove_brackets(p) or p) for p in parts] if len(parts) > 1 else []
    phrases = []
    for key in dict.fromkeys(keys):
        if len(key) < 3 or key.isdigit():
            continue
        if key not in chunks:
            if not latin_chunks:
                latin_chunks.update({matching_key(c): c for c in chunks})
                latin_chunks.setdefault("", "")
            key = latin_chunks.get(matching_key(key)) or ""
        if key and key in chunks:
            phrases.append((key.split(), key == whole))
    return phrases


# A producer's or a guest's credit in brackets: "(prod.Robin Thicke)"
_CREDIT_BRACKET_RE = re.compile(r"[(\[](?:prod|ft|feat|featuring)\b[^)\]]*[)\]]", re.IGNORECASE)
# A game's / a show's prefix before a colon ("Mafia 2: ", "Mafia 2: (Bonus: Cut): ")
_LEADING_COLON_PREFIX_RE = re.compile(r"^[^:]{1,40}:\s+")


def another_artist_named(case: SongRequestCase, song: Song, names: ArtistNames, fetch: bool = True) -> str | None:
    """The name of a known artist other than `song`'s (main or additional)
    that the request's texts name as a performer - not inside quotes, not in
    a game's "<name>: " prefix, not a word of the song's title, not credited
    together with the song's artist ("Bing Crosby and The Andrews Sisters"),
    not an upload word (_NAMED_ARTIST_STOP_WORDS). The review doesn't
    pre-select `song` then: "Песняры \"Пагоня\" 1993" asked as Максім
    Багдановіч's was offered his "Пагоня" first, Песняры being in the
    database (2026-12-11). None otherwise."""
    from utils.database.latin_names import song_titles
    from utils.database.song_artists import song_all_artists

    texts = []
    every = _request_texts(case, fetch, names)
    # The video's own title when there is one: the request's names are cut
    # from it, sometimes losing its quotes ("GTA 4" / "The Journey"). Never
    # the channel: a band's singer uploads its songs (Lavon Volski / Крамбамбуля)
    for text in (every[2:3] or every[:2]):
        text = _CREDIT_BRACKET_RE.sub(" ", _QUOTED_RE.sub(" ", text))
        while (cut := _LEADING_COLON_PREFIX_RE.sub("", text, count=1)) != text:
            text = cut
        texts.append(text)
    words = _segment_words(texts)
    # A cover's original artist is named as such, no other performer
    own = {a.id for a in song_all_artists(song)} | {song.artist_id, getattr(song, "covered_artist_id", None)}
    spans = names.spans(words)
    own_spans = [(start, end) for start, end, artist in spans if artist.id in own]
    title_words = set()
    for title in song_titles(song):
        phrase = normalize(remove_brackets(title) or title).split()
        for at in _find_phrase(words, phrase, (0, 0)):
            title_words.update(range(at, at + len(phrase)))
    other_titles = _slash_title_pieces(texts, song)
    descriptor = _artist_descriptor(case, song, spans, words)
    for start, end, artist in spans:
        key = " ".join(words[start:end])
        if artist.id in own or len(key) < 4 or (end - start == 1 and key in _NAMED_ARTIST_STOP_WORDS) \
                or _COMPILATION_ARTIST_RE.search(key):
            continue  # a soundtrack's / a radio's name is no performer
        if title_words & set(range(start, end)) or key in other_titles or set(range(start, end)) <= descriptor:
            continue
        if any(start <= o_start and o_end <= end or o_start <= start and end <= o_end for o_start, o_end in own_spans):
            continue  # a longer / shorter name of the song's own artist
        if any(o_end + 1 == start and words[o_end] in _CO_CREDIT_WORDS
               or end + 1 == o_start and words[end] in _CO_CREDIT_WORDS for o_start, o_end in own_spans):
            continue
        return artist.name
    return None


def _slash_title_pieces(texts: list[str], song: Song) -> set[str]:
    """The normalize()d pieces of a " / "-separated text one piece of which
    is `song`'s title: the title in other languages, never a performer -
    "Štefan / Stephen / Штефан" is Hrdza's "Štefan", "Stephen" an artist of
    the database too (2026-12-19)."""
    from utils.database.latin_names import song_titles

    stored = {normalize(remove_brackets(t) or t) for t in song_titles(song)} - {""}
    pieces = set()
    for text in texts:
        parts = [normalize(p.replace("&", " and ")) for p in re.split(r"\s+/\s+", text)]
        if len(parts) > 1 and stored & set(parts):
            pieces.update(p for p in parts if p)
    return pieces


def _artist_descriptor(case: SongRequestCase, song: Song, spans: list, words: list) -> set[int]:
    """Positions in `words` of what the request's artist field adds after
    `song`'s own artist when that is a known artist's name followed by words
    naming nobody - a series, not a performer: "Held Gothic Hip Hop" (a
    hip-hop parody of the game Gothic; "Gothic" is the game's soundtrack in
    the database, 2026-12-19). "Held Gothic" (the name alone) adds a
    performer; empty when nothing qualifies."""
    from utils.database.song_artists import song_all_artists

    asked = normalize((case.latest.artist or "").replace("&", " and ")).split()
    own_names = {normalize(n) for a in song_all_artists(song)
                 for n in (a.name, getattr(a, "name_latin", None), *artist_synonyms(a)) if n}
    head = next((n for n in range(len(asked), 0, -1) if " ".join(asked[:n]) in own_names), 0)
    rest = asked[head:] if head else []
    if len(rest) < 2:
        return set()
    # The descriptor starts with a known artist's name and runs on past it
    # with words of no name: "Gothic" + "Hip Hop"
    starts = [end - start for start, end, _ in spans if words[start:end] == rest[:end - start]]
    if not starts or max(starts) >= len(rest) \
            or any(rest[max(starts):][:end - start] == words[start:end] for start, end, _ in spans):
        return set()
    found = set()
    for at in _find_phrase(words, rest, (0, 0)):
        found.update(range(at, at + len(rest)))
    return found


def offer_named_song(case: SongRequestCase, names: ArtistNames, titles: "TitleIndex") -> bool:
    """For the owner's review, right before an open case with no song it may
    be is shown (as suggest_from_channel_spelling(), never the automatic
    pass): its YouTube video's title and channel asked of yt-dlp (once per
    video per run) and named_artist_song() tried with them - "Dusk" on
    "Gidge - Topic", "Cuphead - Die House [...]" on The Musical Ghost's
    channel -, else described_song(). Whether it found one."""
    if not case.pending or case.possible is not None or not case.youtube_video_ids \
            or case.latest.source == SOURCE_SPOTIFY or video_info(case) is None:
        return False
    found = described_song(case, titles) or named_artist_song(case, names, titles, fetch=True)
    if found is None:
        return False
    case.possible = found
    case.possible_doubt = _possible_doubt(case, found[0], names, fetch=True)
    drop_implausible_readings(case)
    return True


def described_song(case: SongRequestCase, titles: "TitleIndex") -> tuple | None:
    """(song, why) for a request with no artist (" - Topic") or a generic
    Topic channel's (collect_song_request_cases() read its suggestions): the one song
    titled as asked that credits every artist its video's "Provided to
    YouTube" description names on the "<title> · <artist> · <artist>" line,
    by name, synonym or surname (artist_reassignment.credited_as()):
    "Melancholia · Mazolewski · Porter" is Wojtek Mazolewski x John Porter's
    #1177 (2026-12-16: only "correct" was offered). The description is a
    yt-dlp call: only right before the case is shown (offer_named_song()),
    never in the automatic pass. None otherwise."""
    from utils.database.artist_reassignment import credited_as

    credits = _description_credits(case, nameless=True)
    if not credits:
        return None
    songs = [s for s in _kind_fits(case, titles.songs(case.latest.title))
             if all(credited_as(s, name) for name in credits)]
    if len(songs) != 1:
        return None
    return songs[0], (f'{_song_artist_name(songs[0])}\'s "{songs[0].title}" - its video\'s description credits '
                      f'{", ".join(credits)}')


def drop_implausible_readings(case: SongRequestCase) -> None:
    """Never offer a reading whose artist is a number ("04" / "Free
    Yourself [feat. Raff] (L Marie)") nor one titled only with credits
    (_credits_only(): "Walk off the Earth" / "(Lady Gaga Cover) Ft. Roomie",
    2026-12-17); with a song the request may be
    (`possible`, not doubted) also none of that song's artist with another
    title ("Rusty Draper" / "Farrell") nor one whose artist is a single word
    of the request's title ("POLKA" / "Mafia 2: Vict'ry", "Journey" / "GTA
    4") - the song is offered first instead (2026-12-11)."""
    song = case.possible[0] if case.possible is not None and not case.possible_doubt else None
    title_words = set(normalize(case.latest.title or "").split())
    keep = []
    for artist, title in case.suggestions:
        key = normalize(artist or "")
        if not key or key.replace(" ", "").isdigit() or _credits_only(title):
            continue
        if song is not None:
            song_artist = normalize(_song_artist_name(song))
            if key == song_artist and normalize(title or "") != normalize(song.title or ""):
                continue
            if key != song_artist and " " not in key and key in title_words:
                continue
        keep.append((artist, title))
    if keep != case.suggestions:
        case.suggested, case.also_suggested = (keep[0], keep[1:]) if keep else (None, [])
        if not keep:
            case.suggested_from = None


def _soundtrack_title_song(case, names: ArtistNames, titles: "TitleIndex", wanted) -> tuple | None:
    """(song, why) for a request whose artist is a soundtrack's, a game's or a
    radio's name no artist bears ("Fifa 11 Soundtrack" / "W.A.R.R.I.O.R."):
    the one song of the database titled as the request (its track number
    and brackets cut), by anyone."""
    report = case.latest
    if not report.artist or not report.title or not _COMPILATION_ARTIST_RE.search(normalize(report.artist)):
        return None
    title = remove_brackets(_LEADING_NUMBER_RE.sub("", strip_track_number_prefix(report.title))).strip()
    if len(normalize(title).replace(" ", "")) < 4:
        return None
    found = [s for s in _kind_fits(case, titles.songs(title)) if _fits_version(s, wanted)]
    if len({s.id for s in found}) != 1:
        return None
    song = found[0]
    return song, (f'the only song titled "{song.title}" ({_song_artist_name(song)}) - the request\'s artist '
                  f'"{report.artist}" names a soundtrack or a radio, not a performer')


def _song_artist_name(song: Song) -> str:
    return song.artist.name if getattr(song, "artist", None) is not None else "?"


def _credited_title_song(case: SongRequestCase, known, names: set) -> tuple | None:
    """(song, why) when the request's title, read as the import reads it
    (case.metadata()), its cover credit cut (read_cover(), even one naming
    nobody: "(jazz cover)") and then a trailing "by <`known`>" (`names`: its
    normalize()d name, Latin form and synonyms), is exactly (normalized) the
    title of one of `known`'s songs: CeZik's "Ona tańczy dla mnie (jazz cover)
    by CeZik" is its #382 "Ona tańczy dla mnie", a cover of Weekend
    (2026-12-09: the review offered to add it again). None for none or
    several."""
    from utils.common.cover_names import read_cover
    from utils.database.latin_names import song_titles

    title = case.metadata().title or case.latest.title or ""
    if (reading := read_cover(known.name, title)) is not None and reading.title:
        title = reading.title
    key = normalize(title)
    for name in sorted(names, key=len, reverse=True):
        if key.endswith(f" by {name}") and len(key) > len(name) + 4:
            key = key[:-len(name) - 4].strip()
            break
    if not key:
        return None
    songs = _kind_fits(case, [s for s in getattr(known, "songs", None) or []
                              if key in {normalize(t) for t in song_titles(s)}])
    if len(songs) != 1:
        return None
    return songs[0], (f'{known.name}\'s song "{songs[0].title}" - the request\'s title is it '
                      f'with a cover credit or "by {known.name}" added')


def cleaned_reading(case: SongRequestCase) -> tuple | None:
    """(artist, title) as the import would store the request when that
    differs from the names as sent by more than case and spaces - only
    upload junk cut, nothing moved to the credits, a cover or a project:
    "Đurđevdan - (Audio 1994)" -> "Đurđevdan", "Bosanac -" -> "Bosanac"
    (2026-12-02: the review showed the junk, which the import cuts anyway).
    None otherwise, and for a request from Spotify."""
    report = case.latest
    if report.source == SOURCE_SPOTIFY or not report.artist or not report.title:
        return None
    entry = case.metadata()
    if entry.feat_artists or entry.project or entry.is_cover or not entry.artist or not entry.title:
        return None
    def same(a, b):
        return " ".join((a or "").split()).casefold() == " ".join((b or "").split()).casefold()
    if same(entry.artist, report.artist) and same(entry.title, report.title):
        return None
    # Something cut, or only a dangling dash - not a letter fixed alone ("Твiй")
    cut = any(piece.field in ("title", "artist") for piece in entry.removed)
    if not cut and not (same(entry.artist, report.artist)
                        and same(_EDGE_PUNCTUATION_RE.sub("", report.title), entry.title)):
        return None
    return entry.artist, entry.title


# video id -> its yt-dlp metadata (None when it can't be had), for this run
_video_infos: dict = {}


def video_info(case: SongRequestCase) -> dict | None:
    """The yt-dlp metadata of the case's first YouTube video whose data can
    be had (once per video per run); None without one."""
    for video_id in case.youtube_video_ids:
        if video_id not in _video_infos:
            _video_infos[video_id] = fetch_video_info(video_id)
        info = _video_infos[video_id]
        if info and (info.get("channel") or info.get("uploader")):
            return info
    return None


def _video_channel(case: SongRequestCase) -> str | None:
    """The channel of the case's first YouTube video whose data can be had
    (yt-dlp, once per video per run); None without one."""
    info = video_info(case)
    return (info.get("channel") or info.get("uploader")) if info else None


def artist_is_channel(artist: str | None, channel: str | None, matcher) -> bool | None:
    """Whether the request's `artist` is only its video's channel name
    (normalize()d, which folds "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶"'s math letters too):
    "Bat Orkhon" / "Strange Fruit Lyrics Billie Holiday", "wigwambam" / "Nina
    Simone-I Loves You Porgy" were added under those channels' names by the
    owner's rule "Nowy artysta, krótki film" (2026-12-09). False for a
    channel that does name its artist - " - Topic", a channel affix
    ("JanetJacksonVEVO", channel_base_name()), an artist music.db knows, or
    one MusicBrainz knows by exactly that name (an artist's own channel is
    often called just the artist). None when the channel isn't known or
    MusicBrainz couldn't be asked."""
    if not channel or not artist:
        return None
    if not normalize(channel) or normalize(artist) != normalize(channel):
        return False
    if (re.search(r"\s-\s*topic\s*$", channel, re.IGNORECASE) or is_generic_channel_artist(channel)
            or channel_base_name(channel) is not None or _known_exactly(artist, matcher) is not None):
        return False
    from utils.common.musicbrainz_artists import artist_on_musicbrainz
    known = artist_on_musicbrainz(artist)
    return None if known is None else not known


# What a video's title has and a song's title never does, as a word of its own:
# "Strange Fruit Lyrics Billie Holiday" (2026-12-09)
_RAW_TITLE_WORDS_RE = re.compile(
    r"(?<!\w)(?:lyrics?|official\s+(?:music\s+)?video|official\s+audio|music\s+video|video\s*clip)(?!\w)",
    re.IGNORECASE)
# A TV show a video was recorded at: "Sonny and Cher Top of the Pops 1965"
# (Leina Radio cut "I Got You Babe - Sonny and Cher Top of the Pops 1965" at
# its dash, 2026-12-09)
_TV_SHOW_RE = re.compile(
    r"(?<!\w)(?:top of the pops|totp|beat[- ]?club|musikladen|ed sullivan(?: show)?|soul train|american bandstand|"
    r"ready,? steady,? go!?|old grey whistle test|later\.*\s+with jools holland|saturday night live|"
    r"the tonight show|the late show|tiny desk(?: concert)?|ZDF[- ]?Hitparade)(?!\w)",
    re.IGNORECASE)
# A dash run on to both words around it: "Nina Simone-I Loves You Porgy"
_GLUED_DASH_RE = re.compile(r"^(?P<head>[^\-–—]*?\w)[-–—](?P<rest>\w.*)$")


def title_looks_raw(title: str | None, matcher, channel_artist: bool | None = False) -> bool:
    """Whether a request's `title` (as it would be stored) still reads as a
    video's raw title, not a song's: upload words ("Lyrics", "Official
    Video") as words of the title, a TV show ("Top of the Pops"), or
    "<artist>-<title>" with the dash run on to both words, the head an artist
    music.db knows by exactly that name - or any head when the request's
    artist is only the channel's name (`channel_artist`, artist_is_channel()):
    "Nina Simone-I Loves You Porgy", "The Supremes-You Keep Me Hangin' On"
    (2026-12-09). A hyphenated word alone ("Re-Light My Fire") is no such
    head."""
    title = (title or "").strip()
    if not title:
        return False
    if _RAW_TITLE_WORDS_RE.search(title) or _TV_SHOW_RE.search(title):
        return True
    glued = _GLUED_DASH_RE.match(title)
    if glued is None or _TITLE_ARTIST_SEPARATOR.search(title):
        return False
    head = glued["head"].strip()
    return _known_exactly(head, matcher) is not None or bool(channel_artist and " " in head)


# A note after a song's title in quotes or a bracket, saying which upload it
# is: 'American Life "Director's Cut UNCENSORED Version"' (2026-12-09)
_TRAILING_NOTE_RE = re.compile(r"\s*(?:[\"“”„«»]([^\"“”„«»]+)[\"“”„«»]|[(\[]([^()\[\]]+)[)\]])\s*$")
_NOTE_WORDS_RE = re.compile(r"(?<!\w)(?:version|cut|uncensored|censored|explicit|official|video|audio|clip|hd|hq|"
                            r"4k|remastered|remaster|lyrics?|visuali[sz]er|director'?s)(?!\w)", re.IGNORECASE)


def _without_upload_notes(title: str) -> str:
    """`title` without the quoted or bracketed upload notes it ends with
    (_NOTE_WORDS_RE) - a version a note names stays ("(Live)", "(Remix)");
    `title` itself when nothing would be left."""
    from utils.common.sanitize.text import VERSION_MARKER_RE
    while (note := _TRAILING_NOTE_RE.search(title)) and title[:note.start()].strip():
        text = note[1] or note[2]
        if not _NOTE_WORDS_RE.search(text) or VERSION_MARKER_RE.search(text):
            break
        title = title[:note.start()].rstrip()
    return title


# A soundtrack channel's credit after the game's own name for the track:
# 'GTA 2 (GTA II) - KREZ | E=MC Good Times - "Jacking In Hilltown"'
_PIPE_CREDIT_RE = re.compile(r"\|\s*(?P<artist>[^|\"“”]+?)\s+[-–—]\s+[\"“](?P<title>[^|\"“”]+)[\"”]\s*$")


def pipe_title_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """(artist, title) of a request's YouTube title "<known artist> | <rest>"
    (exactly two parts, no " - ": sanitize's split_artist_pipe()), the rest
    without its trailing upload notes: the request "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶" /
    "Madonna" of 'Madonna | American Life "Director's Cut UNCENSORED
    Version"' -> ("Madonna", "American Life") - the review offered "Madonna"
    / "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶", pre-selected (2026-12-09). The request's own
    title when it has a "|", else the video's (yt-dlp), fetched only when the
    request's title is a known artist's name (Leina Radio cut the rest at
    the "|"). The artist as the database spells it; None otherwise. For a
    soundtrack's or a game's name as the artist, the performer and quoted
    title its video credits after the "|" (_PIPE_CREDIT_RE), known or not:
    "GTA 2 (GTA II)" / "KREZ" is E=MC Good Times' "Jacking In Hilltown"
    (2026-12-22)."""
    from utils.common.sanitize.text import split_artist_pipe
    own = case.latest.title or ""
    if _COMPILATION_ARTIST_RE.search(normalize(case.latest.artist or "")):
        info = video_info(case)
        if (credit := _PIPE_CREDIT_RE.search((info or {}).get("title") or "")) is not None:
            return _database_spelling(credit["artist"], matcher), credit["title"].strip()
    parts = split_artist_pipe(own)
    if parts is None:
        if not case.youtube_video_ids or _known_exactly(_BRACKETED.sub("", own).strip(), matcher) is None:
            return None
        info = video_info(case)
        parts = split_artist_pipe(info.get("title") or "") if info else None
    if parts is None or (known := _known_exactly(parts[0], matcher)) is None:
        return None
    title = _without_upload_notes(parts[1])
    return None if _no_title_left(title) or is_version_only(title) else (known.name, title)


def without_channel_titled(readings: list, channel: str | None) -> list:
    """`readings` ((artist, title) each) less those titled with the video's
    channel name (normalize()d, which folds Unicode math letters: "𝒫𝑒𝓇𝒻𝓊𝓂𝑒
    𝑀𝒶𝒹𝑜𝓃𝓃𝒶" is "perfume madonna") - a swap of a channel-named request is
    no song (2026-12-09)."""
    key = normalize(channel or "")
    return [r for r in readings if not key or normalize(_BRACKETED.sub("", r[1] or "")) != key]


def _channel_artist(channel: str, matcher) -> str:
    """A channel's name as the artist it stands for: without " - Topic" or a
    channel affix when the database knows the rest, as the database spells
    it."""
    from utils.common.sanitize.text import strip_topic_channel
    bare = strip_topic_channel(channel).strip()
    base = channel_base_name(bare)
    if base is not None and _known_exactly(base, matcher) is not None:
        bare = base
    return _database_spelling(bare, matcher)


def _sentence_case(text: str) -> str:
    """An all-caps name as a sentence ("SIEKAM CEBULKĘ" -> "Siekam cebulkę");
    any other as it is."""
    return text[:1].upper() + text[1:].lower() if text.isupper() else text


def tagged_channel_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """((channel, "<rest> (<title>)"), SUGGESTED_FROM_TAGGED) for a YouTube
    request whose artist starts with a junk tag (leading_tag()) and whose
    title names a version: "[REMIX] SIEKAM CEBULKĘ" / "GOTHIC REMIX" on
    Kistru's channel -> "Kistru" / "Siekam cebulkę (Gothic Remix)"
    (2026-12-02). None otherwise or without the video's channel."""
    tagged = leading_tag(case.latest.artist)
    title = (case.latest.title or "").strip()
    if tagged is None or not title or not (is_version_only(title) or read_version(f"x ({title})")):
        return None
    channel = _video_channel(case)
    if not channel or is_generic_channel_artist(channel) or is_label_channel(channel, matcher):
        return None
    version = title.title() if title.isupper() else title
    return (_channel_artist(channel, matcher), f"{_sentence_case(tagged[1])} ({version})"), SUGGESTED_FROM_TAGGED


# What a request's "title" says when it only describes the song: a language's
# or a nation's song / version ("Srpska verzija", "(Lithuanian Song)",
# "Bosnian Patriotic Song", "Patriotic Song")
_DESCRIBING_NOUNS = {"song", "songs", "pesma", "pjesma", "piosenka", "piesn", "daina", "dal", "lied", "chanson",
                     "cancion", "anthem", "hymn", "hymne", "himna"}
_VERSION_NOUNS = {"version", "verzija", "verzia", "verze", "wersja", "versija", "versione", "cover"}
_DESCRIBING_WORDS = {"patriotic", "folk", "traditional", "national", "old", "war", "military", "partisan",
                     "children", "childrens", "christmas", "wedding", "drinking", "rebel", "revolutionary",
                     "narodna", "ludowa", "ludowy", "stara", "patriotska", "domoljubna", "english", "original",
                     # The language's own adjective, which language_code() doesn't read ("Srpska verzija")
                     *(f"{stem}{end}" for stem in ("srpsk", "hrvatsk", "bosansk", "crnogorsk", "makedonsk",
                                                   "slovensk", "bugarsk", "polsk", "rusk", "ukrajinsk", "cesk",
                                                   "slovack", "slovensk")
                       for end in ("a", "i", "o"))}


# What a request's "title" is when it's only the word for a video clip
_CLIP_WORDS = {"videoklip", "videoclip", "video klip", "video clip", "teledysk", "music video", "official video", "clip",
               "klip", "клип", "видеоклип", "кліп", "відеокліп", "spot"}


def describes_song(title: str | None) -> str | None:
    """"version" when `title` (a bracket of its own or not) only says which
    language's / nation's version it is ("Srpska verzija", "Polish
    version"), "song" when it only says what kind of song ("(Lithuanian
    Song)", "Bosnian Patriotic Song", "Patriotic Song") - else None ("Love
    Song" is a title: the word before the noun must be a language or nation,
    or a kind like "patriotic", "folk"). What it is about may follow
    ("Polish song about the war in Chechnya")."""
    from utils.common.language_names import language_code

    text = (title or "").strip()
    if text[:1] in "([" and text[-1:] in ")]":
        text = text[1:-1]
    words = normalize(text).split(" about ")[0].split()
    if not 2 <= len(words) <= 4:
        return None
    noun = "version" if words[-1] in _VERSION_NOUNS else "song" if words[-1] in _DESCRIBING_NOUNS else None
    if noun is None:
        return None
    def describing(word):
        # A language's or nation's name - not a 3-letter code ("the", "war")
        return word in _DESCRIBING_WORDS or (len(word) > 3 and language_code(word) is not None)
    if not all(describing(w) for w in words[:-1]):
        return None
    return noun


_QUOTED_TITLE_RE = re.compile(r"[\"“”„«»]([^\"“”„«»]+)[\"“”„«»]")


def _described_name(artist: str) -> str:
    """The song's title in a request's artist part: what is quoted, else all without brackets."""
    quoted = _QUOTED_TITLE_RE.search(artist)
    return quoted[1].strip() if quoted else _BRACKETED.sub("", artist).strip()


def described_channel_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """((channel, title), SUGGESTED_FROM_DESCRIBED) for a YouTube request
    whose title only describes the song (describes_song()), its artist part
    being the song's title: "Oi šermukšnio" / "(Lithuanian Song)" ->
    (channel, "Oi šermukšnio"); "\"Bosanska Artiljerija\" (Bosnian
    Artillery)" / "Bosnian Patriotic Song" -> (channel, "Bosanska
    Artiljerija") - the quotes and a translation in brackets go; "Barbie
    Girl" / "Srpska verzija" -> (channel, "Barbie Girl (Srpska verzija)").
    None otherwise or without the video's channel (2026-12-02)."""
    artist, title = case.latest.artist, case.latest.title
    kind = describes_song(title)
    if not artist or kind is None:
        return None
    name = _described_name(artist)
    if not name:
        return None
    channel = _video_channel(case)
    if not channel or is_generic_channel_artist(channel) or is_label_channel(channel, matcher):
        return None
    if kind == "version":
        name = f"{name} ({_BRACKETED.sub('', title).strip() or title.strip('()[] ')})"
    return (_channel_artist(channel, matcher), name), SUGGESTED_FROM_DESCRIBED


def _letters_key(name: str | None) -> str:
    """normalize()d `name` (no accents, lower case) with letters only: what
    a stylised spelling and the real name are compared by."""
    return "".join(ch for ch in normalize(name or "") if ch.isalpha())


def channel_spelling_reading(artist: str | None, channel: str | None, matcher) -> str | None:
    """The channel's name as the artist, when the request's `artist` - one
    the database doesn't know - is only a stylised spelling of it:
    "Šventinão bankuchenão" on the channel "Šventinis bankuchenas"
    (2026-12-10; "sventinaobankuchenao" / "sventinisbankuchenas", 0.85).
    The channel is read without " - Topic" or a channel affix
    (channel_base_name(): "AdeleVEVO"), as the database spells it. None for
    an equal name (artist_is_channel()'s case, a Topic / VEVO channel of the
    artist), a generic channel, an unrelated one ("Zas" on "Dat Guy") or
    names too short to tell (SONG_REQUEST_CHANNEL_SPELLING_*)."""
    from utils.common.sanitize.text import strip_topic_channel
    from utils.common.text_utils import similarity

    if not artist or not channel or is_generic_channel_artist(channel) or is_generic_channel_artist(artist):
        return None
    if matcher.artist(artist) is not None:
        return None
    name = strip_topic_channel(channel).strip()
    name = channel_base_name(name) or name
    asked, named = _letters_key(artist), _letters_key(name)
    if not asked or not named or asked == named or asked == _letters_key(channel):
        return None
    if min(len(asked), len(named)) < SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS:
        return None
    if similarity(asked, named) < SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY:
        return None
    return _database_spelling(name, matcher)


def suggest_from_channel_spelling(case: SongRequestCase, matcher) -> bool:
    """For the owner's review, right before the case is shown (before
    suggest_from_musicbrainz()): an open YouTube case with nothing suggested
    whose artist is a stylised spelling of its video's channel name
    (channel_spelling_reading()) gets (channel name, title as asked) -
    shown and offered first like any reading, never used to settle it nor by
    the automatic pass. The channel is yt-dlp's (video_info(), once per
    video per run). Whether it got one."""
    report = case.latest
    if (not case.pending or case.suggested or report.source == SOURCE_SPOTIFY or not case.youtube_video_ids
            or not report.artist or not report.title):
        return False
    if matcher.artist(report.artist) is not None or is_generic_channel_artist(report.artist):
        return False  # before asking yt-dlp anything
    name = channel_spelling_reading(report.artist, _video_channel(case), matcher)
    if name is None:
        return False
    case.suggested, case.suggested_from = (name, report.title), SUGGESTED_FROM_CHANNEL_SPELLING
    return True


class MusicBrainzLookups:
    """How many MusicBrainz lookups a case's suggestion may still make
    (SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS, cached answers free), and whether
    MusicBrainz stopped answering - then the review asks it nothing more."""

    def __init__(self, per_case: int = SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS):
        self.per_case = per_case
        self.left = per_case
        self.unreachable = False

    def next_case(self) -> None:
        self.left = self.per_case

    def spelling(self, artist: str, title: str) -> dict | None:
        """check_spelling(artist, title), None when the case's lookups are
        used up or MusicBrainz didn't answer (that one or an earlier one)."""
        from utils.common import spellcheck_cache
        from utils.common.text_utils import check_spelling, spelling_lookup_failed

        if self.unreachable:
            return None
        if spellcheck_cache.get(artist, title) is None:
            if self.left <= 0:
                return None
            self.left -= 1
        answer = check_spelling(artist, title)
        if spelling_lookup_failed(answer):
            self.unreachable = True
            return None
        return answer

    def artist_known(self, name: str) -> bool | None:
        """artist_on_musicbrainz(name), as spelling() counts."""
        from utils.common import musicbrainz_artists

        if self.unreachable:
            return None
        if musicbrainz_artists.cached_answer(name) is None:
            if self.left <= 0:
                return None
            self.left -= 1
        known = musicbrainz_artists.artist_on_musicbrainz(name)
        if known is None:
            self.unreachable = True
        return known


def suggest_from_musicbrainz(case: SongRequestCase, matcher, lookups: MusicBrainzLookups | None = None) -> bool:
    """For the owner's review, right before the case is shown: an open case
    with nothing suggested (not from Spotify) gets musicbrainz_suggestion()'s
    reading - shown, never used to settle it. Whether it got one. A case
    with a reading gets doubt_title_split()'s check of it instead."""
    if not case.pending or case.latest.source == SOURCE_SPOTIFY:
        return False
    lookups = lookups or MusicBrainzLookups()
    lookups.next_case()
    if case.suggested:
        doubt_title_split(case, lookups)
        return False
    reading = musicbrainz_suggestion(case.latest.artist, case.latest.title, matcher, lookups)
    if reading:
        case.suggested, case.suggested_from = reading
    return bool(reading)


def musicbrainz_suggestion(artist: str | None, title: str | None, matcher,
                           lookups: MusicBrainzLookups | None = None) -> tuple | None:
    """((artist, title), SUGGESTED_FROM_MUSICBRAINZ_*) for a request whose
    artist the database doesn't know, when MusicBrainz (check_spelling(),
    artist_on_musicbrainz(), both cached) knows the artist a channel is named
    after ("PomplamooseMusic" -> "Pomplamoose", channel_base_name()), has
    the song with the two swapped ("Moya" / "Godspeed You! Black Emperor" ->
    "Godspeed You! Black Emperor" / "Moya") or by an artist the title starts
    with ("Behnam37" / "Sylvie Vartan L'amour c'est comme une cigarette" ->
    "Sylvie Vartan" / "L'amour c'est comme une cigarette"; "Sandfall
    Interactive and Lorien Testard" / "Clair Obscur: Expedition 33" only if
    MusicBrainz's Clair Obscur had a recording "Expedition 33"), each at
    least SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY alike on both names. The
    title is read without_label_parts(). Names as the request writes them.
    None when MusicBrainz has the request as asked, couldn't be reached, or
    the case's `lookups` (SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS uncached ones)
    ran out. For the owner's review only."""
    lookups = lookups or MusicBrainzLookups()
    if not (artist and title) or is_generic_channel_artist(artist) or matcher.artist(artist) is not None:
        return None
    title = without_label_parts(title)
    base = channel_base_name(artist)
    if base is not None and lookups.artist_known(base):
        return (base, title), SUGGESTED_FROM_MUSICBRAINZ_CHANNEL
    asked = lookups.spelling(artist, title)
    if asked is None or _musicbrainz_agrees(asked):
        return None
    name = _BRACKETED.sub("", title).strip()
    if (len(name.split()) <= SONG_REQUEST_TITLE_ARTIST_MAX_WORDS
            and len(name_key(name)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
            and _musicbrainz_agrees(lookups.spelling(name, artist) or {})):
        versions = [b for b in _BRACKETED.findall(title) if read_version(f"{artist} {b}")]
        return (name, " ".join([artist, *versions])), SUGGESTED_FROM_MUSICBRAINZ_SWAP
    split = _musicbrainz_split(asked, title, lookups)
    return (split, SUGGESTED_FROM_MUSICBRAINZ_TITLE) if split else None


def doubt_title_split(case: SongRequestCase, lookups: MusicBrainzLookups) -> bool:
    """Sets case.reading_doubt - the review then pre-selects the names as
    asked, the reading still offered - when the case's reading cut an artist
    the database knows out of the asked title (SUGGESTED_FROM_TITLE, the
    asked artist nowhere in it) and MusicBrainz has the request as asked:
    "Mountain" / "Mississippi Queen" read as Queen's "Mississippi"
    (2026-12-11), while "sonka1965" / "Zacznij od Bacha Zbigniew Wodecki"
    keeps its reading. One lookup (cached ones free); whether it doubted."""
    report = case.latest
    if case.suggested is None or case.suggested_from != SUGGESTED_FROM_TITLE or case.reading_doubt:
        return False
    artist, title = report.artist, report.title
    if not artist or not title or is_generic_channel_artist(artist):
        return False
    reading_artist = normalize(case.suggested[0] or "")
    if not reading_artist or f" {reading_artist} " not in f" {normalize(title)} " \
            or normalize(artist) in reading_artist:
        return False
    spelling = lookups.spelling(artist, without_label_parts(title))
    if not spelling or not _musicbrainz_agrees(spelling):
        return False
    case.reading_doubt = f'MusicBrainz has "{artist} - {title}" as asked'
    return True


def _musicbrainz_agrees(spelling: dict) -> bool:
    """Whether check_spelling()'s recording is the asked song, artist and title."""
    return bool(spelling.get("found")) and all(
        spelling.get(f"{field}_similarity", 0) >= SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY
        for field in ("artist", "title"))


def _musicbrainz_split(asked: dict, title: str, lookups: MusicBrainzLookups) -> tuple | None:
    """(artist, title) of a title that starts with the artist of the
    recording check_spelling() found for the request (`asked`); an answer
    that doesn't say which recording (cached before 2026-11-26, or nothing
    found for the joined names) asks MusicBrainz about each cut instead. A
    cut's parts lose the punctuation at their ends ("Clair Obscur:"); a
    record label's part is never the title."""
    from utils.common.text_utils import similarity

    words = list(_TITLE_WORD.finditer(title))
    cuts = [(_EDGE_PUNCTUATION_RE.sub("", title[:words[i].start()]), _EDGE_PUNCTUATION_RE.sub("", title[words[i].start():]))
            for i in range(1, min(len(words), SONG_REQUEST_TITLE_ARTIST_MAX_WORDS + 1))]
    cuts = [(head, rest) for head, rest in cuts
            if len(name_key(head)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS and _BRACKETED.sub("", rest).strip()
            and not re.fullmatch(_LABEL, rest, re.IGNORECASE)]
    if asked.get("found") and asked.get("mb_artist"):
        mb_artist, mb_title = normalize(asked["mb_artist"]), normalize(asked.get("mb_title") or "")
        return next(((head, rest) for head, rest in cuts
                     if similarity(normalize(head), mb_artist) >= SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY
                     and similarity(normalize(rest), mb_title) >= SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY), None)
    for head, rest in cuts:
        spelling = lookups.spelling(head, rest)
        if spelling is None:
            return None
        if _musicbrainz_agrees(spelling):
            return head, rest
    return None


class VideoCheck:
    """Whether a request's video plays, yt-dlp's video_playability() once
    per video per run - True plays, False doesn't (gone, or "UNPLAYABLE" as
    PocketMonstersMusic's Pokémon uploads, 2026-12-11), None unknown."""

    def __init__(self, ask=None):
        self.ask = ask
        self.known: dict = {}

    def __call__(self, video_id: str) -> bool | None:
        if video_id not in self.known:
            self.known[video_id] = (self.ask or video_plays)(video_id)
        return self.known[video_id]


def video_plays(video_id: str) -> bool | None:
    """yt-dlp's answer (manage_youtube_playlists.video_playability()); tests
    replace it (conftest: unknown, never the network)."""
    from utils.youtube.manage_youtube_playlists import video_playability
    return video_playability(video_id)


def _playable_links(session, case: SongRequestCase, links: list, video_check) -> list:
    """The planned links whose video `video_check` doesn't find unplayable
    (unplayable_videos()). The request stays settled: the song is in the
    database, only its video is no good."""
    bad = unplayable_videos(session, case, [link.video_id for link in links], video_check)
    return [link for link in links if link.video_id not in bad]


def unplayable_videos(session, case: SongRequestCase, video_ids: list | None = None, video_check=None) -> list:
    """Those of `video_ids` (the case's videos by default) `video_check`
    (VideoCheck(); None asks nothing) finds unplayable: remembered in
    bad_youtube_videos (as the dead-link checks do,
    inbox_requests.check_link_cases()) so neither a later request nor the
    phone uses them, and listed in case.videos_unplayable, which
    metadata() then leaves out - an import never saves one either
    (2026-12-18: bFeBa0ly4EA, "Video unavailable", became a song's link
    through the review). Unknown (YouTube blocked the check) keeps it, as
    before."""
    if video_check is None:
        return []
    from config.constants import BAD_VIDEO_UNPLAYABLE
    from utils.database.inbox_requests import mark_bad_videos
    ids = case.youtube_video_ids if video_ids is None else video_ids
    bad = [v for v in dict.fromkeys(ids) if v not in case.videos_unplayable and video_check(v) is False]
    if bad:
        mark_bad_videos(session, bad, BAD_VIDEO_UNPLAYABLE)
        case.videos_unplayable = [*case.videos_unplayable, *bad]
        flog(f"Inbox song request {case.latest.artist} - {case.latest.title}: not saving "
             f"{', '.join(bad)}{f' on #{case.existing.id}' if case.existing else ''}, it doesn't play")
    return [v for v in ids if v in case.videos_unplayable]


def _settle(session, case: SongRequestCase, known: tuple, matcher, video_check=None) -> bool:
    """Settle the case if it was rejected before, settled before or is in
    the database already (by any of its suggestions too; it then goes to
    settled_song_requests and its videos are saved on that song, flushed -
    the caller commits); whether it was. `known`: _request_rows() of
    rejected_song_requests and settled_song_requests."""
    rejected, settled = known
    keys = [*(k for r in case.reports for k in _request_keys(r.artist, r.title, r.youtube_video_id,
                                                                r.spotify_track_id)),
            *(f"name:{song_key(*s)}" for s in case.suggestions)]
    if any(k in rejected for k in keys):
        case.status = REJECTED_BEFORE
        return True
    case.existing = (next((song for k in keys if k in settled and (song := session.get(Song, settled[k]))), None)
                     or _song_in_database(session, case, matcher))
    if case.existing is not None:
        case.status = ALREADY_IN_DATABASE
        record_settled_request(session, case, case.existing.id)
        if case.spotify_track_ids and not case.existing.spotify_url:
            case.existing.spotify_url = spotify_track_url(case.spotify_track_ids[0])
        plan = plan_video_links(session, [(case.existing.id, v, False) for v in case.youtube_video_ids])
        case.videos_saved = apply_video_links(session, _playable_links(session, case, plan.links, video_check),
                                              ADDITIONAL_VIDEO_IMPORT)
        return True
    return False


def settle_as_song(session, case: SongRequestCase, song: Song, video_check=None) -> None:
    """The owner says the request is `song`, already in the database (the
    review's "It is #id ... already", offered for case.possible): settled as
    _settle() settles one found by itself - settled_song_requests, its
    videos and Spotify track saved on the song - and the answer recorded
    as added as that song (found_in_database), so deleting the song later
    finds the request again (deleted_song_requests()). `video_check`: as
    _settle()'s, a video that doesn't play isn't saved. The caller commits."""
    case.existing = song
    record_settled_request(session, case, song.id)
    if case.spotify_track_ids and not song.spotify_url:
        song.spotify_url = spotify_track_url(case.spotify_track_ids[0])
    plan = plan_video_links(session, [(song.id, v, False) for v in case.youtube_video_ids])
    case.videos_saved = apply_video_links(session, _playable_links(session, case, plan.links, video_check),
                                          ADDITIONAL_VIDEO_IMPORT)
    _decided(case, ADD, session=session, found_in_database=True,
             added_as={"artist": song.artist.name if song.artist else None, "title": song.title, "song_id": song.id})


def record_settled_request(session, case: SongRequestCase, song_id: int) -> None:
    """The case is song `song_id`: in settled_song_requests, one row per
    distinct way the phone named it not there yet. The caller commits."""
    stored = {(r.artist, r.title, r.youtube_video_id, r.spotify_track_id): r
              for r in session.query(SettledSongRequest).filter(
                  SettledSongRequest.title.in_({r.title for r in case.reports}))}
    for report in case.reports:
        row = (report.artist, report.title, report.youtube_video_id, report.spotify_track_id)
        if row in stored:
            stored[row].song_id = song_id
            continue
        stored[row] = SettledSongRequest(artist=report.artist, title=report.title,
                                         youtube_video_id=report.youtube_video_id,
                                         spotify_track_id=report.spotify_track_id, song_id=song_id,
                                         settled_at=now_iso())
        session.add(stored[row])


SETTLED_REQUESTS_MIGRATION = "0024_settled_song_requests.sql"


def backfill_settled_requests(session, requests: list[RequestFile], decisions: dict, matcher=None) -> int:
    """settled_song_requests for requests settled before it existed
    (migration 0024; main.py runs it once, for Inbox/processed/): the cases
    collect_song_request_cases() settles now (YouTube not asked), and those
    added then - as the decision recorded it (its song_id, else the song its
    `added_as` names now). How many cases went in; the caller commits."""
    if matcher is None:
        from utils.discoveries.import_engine import LocalSongMatcher
        matcher = LocalSongMatcher(session, load_artists_once=True)
    cases = collect_song_request_cases(session, requests, matcher, fetch=False)
    settled = 0
    for case in cases:
        if case.status == ALREADY_IN_DATABASE:
            settled += 1
            continue
        added = (decisions.get(case.key) or {}).get("added_as") if case.pending else None
        if not added or not added.get("title"):
            continue
        song = (session.get(Song, added["song_id"]) if added.get("song_id")
                else matcher.match(case.metadata(added.get("artist"), added["title"])))
        if song is not None:
            record_settled_request(session, case, song.id)
            settled += 1
    return settled


def run_settled_requests_backfill() -> None:
    """Startup hook (main.py), run once right after migration 0024 lands."""
    from utils.database.inbox_requests import PROCESSED, _request_paths, inbox_available, load_decisions, read_request_file
    from utils.database.music_db_manager import get_music_session

    if not inbox_available():
        flog("settled_song_requests: the inbox isn't there (data drive), nothing backfilled")
        return
    session = get_music_session()
    try:
        requests = [read_request_file(path) for path in _request_paths(PROCESSED)]
        count = backfill_settled_requests(session, requests, load_decisions())
        session.commit()
        mlog(f"settled_song_requests: {count} song request(s) Leina Radio sent earlier recorded as their songs")
    except Exception as exc:
        session.rollback()
        flog(f"settled_song_requests: backfill failed: {exc!r}")
    finally:
        session.close()


def videos_saved_text(case: SongRequestCase) -> str:
    """What _settle() saved of the request's videos, as shown; "" for nothing."""
    main, added = case.videos_saved
    return ", ".join((["its video saved as the song's link"] if main else [])
                     + ([f"{added} video(s) saved as the song's additional videos"] if added else []))


def _closest_title_of(artist, title: str) -> float:
    """How alike `title` and the most alike title of `artist`'s own songs
    are (0-1, normalized); 0.0 for an artist the database doesn't have.
    closest_song_score compares the whole database, mostly by title: another
    artist's "Wena" scored 1.0 for Kaliber 44's, while Voo Voo's own
    "Czas pomyka II" (0.88) is what made the added "czas pomyka" doubtful
    (2026-11-21)."""
    from utils.common.text_utils import similarity

    if artist is None:
        return 0.0
    wanted = normalize(title)
    scores = [similarity(wanted, normalize(song.title)) for song in artist.songs if song.title]
    return round(max(scores, default=0.0), 3)


def related_artist_names(a: str | None, b: str | None) -> bool:
    """Whether two artist names may be one artist: equal (normalized), or one
    starting the other by whole words - "Bajaga" / "Bajaga i Instruktori"
    (2026-11-26: the automatic pass added "Moji drugovi" for both in one
    run). The shorter at least SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS long."""
    return _related_keys(normalize(a or ""), normalize(b or ""))


def _related_keys(ka: str, kb: str, ending: bool = False) -> bool:
    """related_artist_names() of two normalize()d names; `ending` also takes
    one name ending the other by whole words ("Carlos Santana" / "Santana") -
    only for a requested artist the database doesn't know (2026-12-01: the
    pass added "Carlos Santana - Bella" next to "Santana - Bella" #675; the
    owner's choice: a fallback only, an artist found the normal way is
    trusted)."""
    if not ka or not kb:
        return False
    short, long = sorted((ka, kb), key=len)
    return short == long or (len(name_key(short)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
                             and (long.startswith(short + " ") or (ending and long.endswith(" " + short))))


def twin_of_added_song(session, taken: list, matcher) -> dict[int, str]:
    """The requests of one automatic run not to add with the rest, by index
    of `taken` ((case, artist, title) each, in order), with why: one that
    would add the title (normalized, as the import would store it) another
    one of the run adds first for an artist of a related name
    (related_artist_names(), or the same database artist), or that an
    artist of a related name other than its own has in the database already
    - the same song, most likely, under the band's two names. An artist the
    matcher doesn't find is also related to a name its own ends with by
    whole words ("Carlos Santana" / "Santana"). They wait for the owner's
    review."""
    if not taken:
        return {}
    from utils.database.datatables import Artist

    artists = [(artist, [normalize(n) for n in (artist.name, *artist_synonyms(artist))])
               for artist in session.query(Artist)]
    twins, kept = {}, []
    for i, (case, artist, title) in enumerate(taken):
        key, wanted = normalize(case.metadata(artist, title).title), normalize(artist)
        own = matcher.artist(artist)
        ending = own is None
        earlier = next(((a, t) for a, t, k, o in kept if k == key and (
            _related_keys(wanted, normalize(a), ending) or (own is not None and o is not None and own.id == o.id))),
            None)
        if earlier is not None:
            twins[i] = f'another request of this run adds "{earlier[0]} - {earlier[1]}" - the same song?'
            continue
        other = next((db_artist for db_artist, names in artists
                      if (own is None or db_artist.id != own.id)
                      and any(_related_keys(wanted, n, ending) for n in names)
                      and any(normalize(song.title or "") == key for song in db_artist.songs)), None)
        if other is not None:
            twins[i] = f'the database\'s "{other.name}" (#{other.id}) has "{title}" already - the same song?'
            continue
        kept.append((artist, title, key, own))
    return twins


def title_as_musicbrainz_spells(artist: str, title: str) -> str:
    """`title` written all in lower or upper case ("czas pomyka") as
    MusicBrainz spells the same words ("Czas pomyka"), for a requested song
    the automatic pass adds; any other title as it is. check_spelling() is
    cached, song_request_facts() asked it already."""
    from utils.common.text_utils import check_spelling

    if title not in (title.lower(), title.upper()):
        return title
    spelled = check_spelling(artist, title).get("corrected_title") or title
    return spelled if spelled.casefold() == title.casefold() else title


def artist_as_musicbrainz_spells(artist: str, title: str, matcher) -> str:
    """`artist` as the database spells it (an artist of that very name, any
    case: _known_exactly()), else as MusicBrainz spells the same name when
    they differ only in case ("nina simone" -> "Nina Simone", 2026-11-22: the
    title was taken as MusicBrainz spells it, the artist added in lower
    case); any other spelling as it is ("alt-J" stays, not MusicBrainz's
    "alt‐J" with a Unicode hyphen). For a requested song the automatic pass
    adds; check_spelling() is cached, song_request_facts() asked it already."""
    from utils.common.text_utils import check_spelling

    known = _known_exactly(artist, matcher)
    if known is not None:
        return known.name
    spelled = check_spelling(artist, title).get("corrected_artist") or artist
    return spelled if spelled.casefold() == artist.casefold() else artist


_TRAILING_BRACKET_RE = re.compile(r"\s*[\[(]([^\[\]()]+)[\])]\s*$")


def requested_title_without_album(song: Song, album: str | None) -> str | None:
    """`song`'s title without a last bracket that only names `album` (case and
    accents aside), for a song a Leina Radio request settled
    (settled_song_requests) - its title was a video's: "Mandalay - Another
    [Empathy]" with album "Empathy" found -> "Another" (2026-11-25). None
    for any other song or title."""
    match = _TRAILING_BRACKET_RE.search(song.title or "") if album else None
    if match is None or not getattr(song, "id", None):
        return None
    def key(text):
        return " ".join(fold_diacritics(text).casefold().split())
    rest = song.title[:match.start()].strip()
    state = sa_inspect(song, raiseerr=False)
    if not rest or key(match[1]) != key(album) or state is None or state.session is None:
        return None
    requested = state.session.query(SettledSongRequest.id).filter(SettledSongRequest.song_id == song.id).first()
    return rest if requested is not None else None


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
    _decided(case, REJECT, session=session, **extra)


def mark_song_added(session, case: SongRequestCase, artist: str | None, title: str, song_id: int,
                    by: str | None = None) -> None:
    """The import made song `song_id` of the request (added it, or found it
    there after all), as `artist` - `title`; only then - one it left out
    stays open. Recorded in settled_song_requests; the decision is saved
    when `session` commits (the caller commits). `by` = "auto" for the
    automatic pass."""
    record_settled_request(session, case, song_id)
    _decided(case, ADD, session=session, added_as={"artist": artist, "title": title, "song_id": song_id},
             **({"by": by} if by else {}))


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
        groups.setdefault(song_key(row.artist, row.title), []).append(row)
    for key, group in groups.items():
        earlier = decisions.get(f"song:{key}") or {}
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
    known = _request_rows(session, RejectedSongRequest), _request_rows(session, SettledSongRequest)
    found = []
    for key, entry in added:
        song_id = entry["added_as"]["song_id"]
        current = resolve_song_id(song_id, moved)
        if current is not None and session.get(Song, current) is not None:
            continue
        reports = _reports_of_decision(key, entry)
        keys = [k for r in reports for k in _request_keys(r.artist, r.title, r.youtube_video_id, r.spotify_track_id)]
        if any(k in rows for rows in known for k in keys):
            continue
        found.append(DeletedSongRequest(SongRequestCase(reports), song_id, entry["added_as"]))
    return found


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
        reports += [r for r in request.song_requests if f"song:{song_key(r.artist, r.title)}" == key]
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
    key: str  # the case's "song:<song_key()>", the decision's key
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
    keys_of = {row.id: set(_request_keys(row.artist, row.title, row.youtube_video_id, row.spotify_track_id))
               for row in rows}
    claimed, items = set(), []
    for key, entry in decisions.items():
        if not (key.startswith("song:") and isinstance(entry, dict) and entry.get("decision") == REJECT):
            continue
        reports = _reports_of_decision(key, entry)
        keys = {f"name:{key.removeprefix('song:')}",
                *(k for r in reports for k in _request_keys(r.artist, r.title, r.youtube_video_id,
                                                            r.spotify_track_id))}
        mine = [row for row in rows if row.id not in claimed and keys_of[row.id] & keys]
        claimed |= {row.id for row in mine}
        items.append(RejectedRequest(key, entry, mine, reports))
    unclaimed: dict[str, list] = {}
    for row in rows:
        if row.id not in claimed:
            unclaimed.setdefault(f"song:{song_key(row.artist, row.title)}", []).append(row)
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


_DASHES_RE = re.compile(r"[\u2010-\u2015\u2212]")
_QUOTES_RE = re.compile(r"[“”„«»]")


def _spelled_alike_key(text: str) -> str:
    """`text` with only what tells no title apart evened out: case, accents,
    apostrophe, dash and quote characters, spaces."""
    text = normalize_apostrophes(fold_diacritics(text or "")).casefold()
    return " ".join(_QUOTES_RE.sub('"', _DASHES_RE.sub("-", text)).split())


def _stored_title_similarity(stored: str, musicbrainz: str) -> float:
    """How alike the title as it would be stored and MusicBrainz's are (0-1),
    by more than normalize(), which drops every bracket and symbol: check_spelling()
    rated "(∆) Breezeblocks" 1.0 against "Breezeblocks", so the owner's rule
    ("MusicBrainz agrees", title similarity >= 0.99) added the title MusicBrainz
    doesn't have (2026-11-22). 1.0 when they differ only as
    _spelled_alike_key() evens out."""
    from utils.common.text_utils import similarity

    a, b = _spelled_alike_key(stored), _spelled_alike_key(musicbrainz)
    return 1.0 if a == b else round(similarity(a, b), 3)


def same_title_other_artist(case: SongRequestCase, artist: str, title: str, matcher,
                            titles: TitleIndex) -> list[Song]:
    """The database's songs titled as the requested song would be stored
    (normalized; other titles and Latin forms counted) whose main artist
    isn't the request's own: "Виктор Цой" / "Группа Крови" next to "Кино" /
    "Группа крови" - Цой being Кино's singer, the automatic pass added a
    duplicate (2026-12-02)."""
    own = matcher.artist(artist) if artist else None
    stored = case.metadata(artist, title).title
    found = {s.id: s for t in {title, stored} for s in titles.songs(t)}
    return [s for s in found.values() if own is None or s.artist_id != own.id]


def artist_looks_joined(artist: str, matcher) -> bool | None:
    """Whether the import would make `artist` a new artist its split review
    proposes splitting (artist_splitting.proposed_split_of_new_name()) and
    the name isn't likelier one act's own (looks_like_one_band(): "Hall &
    Oates", "Sonny & Cher" stay whole) - the automatic pass, ticking nothing
    there, would add "Gloria Estefan, Miami Sound Machine" as one artist
    (2026-12-09). None when MusicBrainz couldn't tell."""
    from utils.database.artist_splitting import looks_like_one_band, proposed_split_of_new_name
    candidate = proposed_split_of_new_name(getattr(matcher, "session", None), artist)
    if candidate is None:
        return False
    one_band = looks_like_one_band(candidate)
    return None if one_band is None else not one_band


def song_request_facts(case: SongRequestCase, artist: str, title: str, senders: dict, matcher,
                       sender_may_add: bool, titles: TitleIndex | None = None) -> dict:
    """What the owner's rules for adding a requested song compare
    (constants.AUTOMATION_QUESTIONS["song_request"]), for the song as it
    would be added (`artist` - `title`). Asks MusicBrainz (check_spelling(),
    cached on disk). When MusicBrainz couldn't be reached, its facts are
    unknown (None) - musicbrainz_found too, so no rule holds on them.
    The video's channel comes from yt-dlp (video_info(), once per run) for
    artist_is_channel. `titles`: the songs by title, for
    same_title_other_artist (None without)."""
    from utils.common.text_utils import check_spelling, spelling_lookup_failed

    spelling = check_spelling(artist, title)
    found = None if spelling_lookup_failed(spelling) else bool(spelling.get("found"))
    title_similarity = spelling.get("title_similarity") if found else None
    if title_similarity is not None and spelling.get("corrected_title"):
        title_similarity = min(title_similarity, _stored_title_similarity(
            case.metadata(artist, title_as_musicbrainz_spells(artist, title)).title,
            case.metadata(artist, spelling["corrected_title"]).title))
    guesses = matcher.best_guesses(case.metadata(artist, title), 1, 0.0)
    users = {senders.get(r.file_name) for r in case.reports} - {None}
    known = _known_exactly(artist, matcher)
    info = video_info(case) if case.youtube_video_ids else None
    channel_artist = artist_is_channel(artist, (info.get("channel") or info.get("uploader")) if info else None,
                                       matcher)
    return {
        "musicbrainz_found": found,
        "musicbrainz_title_similarity": title_similarity,
        "musicbrainz_artist_similarity": spelling.get("artist_similarity") if found else None,
        "musicbrainz_score": spelling.get("mb_score") if found else None,
        "artist_known": known is not None,
        "closest_song_score": round(guesses[0][1], 3) if guesses else 0.0,
        "closest_song_of_artist_score": _closest_title_of(known, title),
        "same_title_other_artist": (bool(same_title_other_artist(case, artist, title, matcher, titles))
                                    if titles is not None else None),
        "artist_is_channel": channel_artist,
        "title_looks_raw": title_looks_raw(case.metadata(artist, title).title, matcher, channel_artist),
        "artist_looks_joined": known is None and artist_looks_joined(artist, matcher),
        "has_youtube_video": bool(case.youtube_video_ids),
        "video_minutes": round(case.duration_s / 60, 1) if case.duration_s else None,
        "names_from": case.suggested_from if case.suggested == (artist, title) else "the request",
        "requests": len(case.reports),
        "users": len(users),
        "logged_in": senders.get(case.latest.file_name) is not None,
        "sender_may_add_songs": sender_may_add,
    }


def _decided(case: SongRequestCase, decision: str, session=None, **extra) -> None:
    save_decision(case.key, {
        "decision": decision,
        "artist": case.latest.artist,
        "title": case.latest.title,
        "decided_at": now_iso(),
        "files": sorted({r.file_name for r in case.reports if r.file_name}),
        **extra,
    }, session)
    case.status = DECIDED
    mlog(f"Inbox request: song {case.latest.artist} - {case.latest.title} -> {decision}")

