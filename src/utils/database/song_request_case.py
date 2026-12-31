"""
One song Leina Radio asked for (SongRequestCase: every request with the same
artist and title), and what its YouTube videos say of it (yt-dlp, once per
video per run). See inbox_song_requests.py for the whole flow.
"""

import re
from dataclasses import dataclass, field

from config.constants import GENERIC_TOPIC_CHANNELS, LANGUAGE_UNKNOWN, MIX_MIN_DURATION_S
from utils.common.normalizer import normalize
from utils.common.sanitize import SOURCE_REQUEST, sanitize_metadata
from utils.common.song_entry import SongEntry
from utils.database.datatables import Song
from utils.database.inbox_requests import OPEN, NamedRequestCase

# Settled statuses of their own
ALREADY_IN_DATABASE = "already in the database"
REJECTED_BEFORE = "rejected before"
# Answers
ADD = "added"
REJECT = "rejected"
SOURCE_SPOTIFY = "spotify"
SOURCE_LABELS = {"youtube": "YouTube", SOURCE_SPOTIFY: "Spotify", "phone_file": "a file on the phone"}


def song_key(artist: str | None, title: str | None) -> str:
    # A comparison key of the names as sent, never sanitize()d: it groups the
    # requests, finds rejected / settled_song_requests rows (stored as sent) and, as
    # "song:<key>", is the case id decisions are saved under - a cleanup
    # step turned on later must not change it
    return f"{normalize(artist or '')}|{normalize(title or '')}"


# "Official Soundtrack", "OST", "Official Music Video", normalize()d - not "Score" or
# "Motion Picture Soundtrack", songs of Slyder and Radiohead. Leina Radio has the same
# rule (isGenericTitle() in youtube_playlist.dart): change both
_GENERIC_TITLE_RE = re.compile(
    r"(?:the )?(?:(?:(?:official|original|unofficial|full|complete) )*(?:soundtracks?|ost)"
    r"|(?:official |original )+(?:(?:motion picture|movie|film|game|video game|tv|anime) )?(?:soundtracks?|score)"
    r"|(?:official |music |lyrics? )+(?:video|audio))")


def is_generic_title(title: str | None) -> bool:
    """Whether `title` says only what the upload is, so it names no song."""
    return _GENERIC_TITLE_RE.fullmatch(normalize(title or "")) is not None


def case_key(artist: str | None, title: str | None, video_id: str | None = None) -> str:
    """song_key(), with the video for a title naming no song: three videos
    asked for as "Rick and Morty" / "Official Soundtrack" were one case, one
    answer settling them all (2026-12-25)."""
    key = song_key(artist, title)
    return f"{key}|{video_id}" if video_id and is_generic_title(title) else key


@dataclass
class SongRequestCase(NamedRequestCase):
    """Every request for one song (same case_key())."""
    TITLE_FIELD = "title"
    SOURCE_LABELS = SOURCE_LABELS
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
    left_out: str | None = None  # why the import left the approved song out
    # Whose it is, answered with the names: an artists.id or song_entry.NEW_ARTIST
    artist_id: int | str | None = None

    @property
    def suggestions(self) -> list[tuple]:
        return ([self.suggested] if self.suggested else []) + self.also_suggested

    @property
    def key(self) -> str:
        return f"song:{case_key(self.latest.artist, self.latest.title, self.latest.youtube_video_id)}"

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
        entry.artist_id = self.artist_id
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


def spotify_track_url(track_id: str) -> str:
    """The track's page, in the form "Set Spotify link" stores (Years reads its year off it)."""
    return f"https://open.spotify.com/track/{track_id}"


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


def description_credits(case: SongRequestCase, nameless: bool = False) -> list[str] | None:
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
            description = (_api_infos.get(video_id) or {}).get("description") or fetch_video_description(video_id)
            _credits_by_video[video_id] = topic_description_credits(description) if description else None
        credits = _credits_by_video[video_id]
        if credits and normalize(credits[0]) == normalize(case.latest.title or ""):
            return credits[1]
    return None


def fetch_video_info(video_id: str) -> dict | None:
    """The video's yt-dlp metadata, None when it can't be had."""
    from utils.youtube.import_from_playlist import fetch_video_info as fetch
    return fetch(video_id)


def song_artist_name(song: Song) -> str:
    return song.artist.name if getattr(song, "artist", None) is not None else "?"


# video id -> its metadata (None when it can't be had), for this run
_video_infos: dict = {}
# ... and what the Data API told ask_api_about_videos(), used at the first
# cached_video_info() of the video instead of a yt-dlp run (~3 s each)
_api_infos: dict = {}


def ask_api_about_videos(cases) -> None:
    """Asks YouTube's Data API for the title, channel and description of all
    the cases' videos at once (50 a call). A video it doesn't list, or all of
    them without the API, is left to yt-dlp, one by one when it's needed."""
    from utils.youtube.import_from_playlist import topic_description_credits
    from utils.youtube.manage_youtube_playlists import videos_exist_via_api

    ids = [v for case in cases for v in case.youtube_video_ids if v not in _video_infos and v not in _api_infos]
    if not ids:
        return
    found: dict = {}
    videos_exist_via_api(ids, details=found)
    for video_id, info in found.items():
        # What yt-dlp reads as "track" / "artists" of a YouTube Music upload
        if (info["description"] or "").startswith("Provided to YouTube by"):
            if credits := topic_description_credits(info["description"]):
                info["track"], info["artists"] = credits
        _api_infos[video_id] = info


def cached_video_info(video_id: str) -> dict | None:
    if video_id not in _video_infos:
        _video_infos[video_id] = _api_infos.get(video_id) or fetch_video_info(video_id)
    return _video_infos[video_id]


def fetched_video_infos(case: SongRequestCase) -> list[dict]:
    """The metadata this run had of the case's videos so far; asks nothing."""
    return [info for v in case.youtube_video_ids if (info := _video_infos.get(v))]


def known_video_infos(case: SongRequestCase) -> list[dict]:
    """fetched_video_infos() and what the Data API told ask_api_about_videos(); asks nothing."""
    return [info for v in case.youtube_video_ids if (info := _video_infos.get(v) or _api_infos.get(v))]


def video_info(case: SongRequestCase) -> dict | None:
    """The metadata of the case's first YouTube video whose data can
    be had (once per video per run); None without one."""
    for video_id in case.youtube_video_ids:
        info = cached_video_info(video_id)
        if info and (info.get("channel") or info.get("uploader")):
            return info
    return None


def video_channel(case: SongRequestCase) -> str | None:
    """The channel of the case's first YouTube video whose data can be had
    (yt-dlp, once per video per run); None without one."""
    info = video_info(case)
    return (info.get("channel") or info.get("uploader")) if info else None
