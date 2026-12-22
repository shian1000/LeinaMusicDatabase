"""
MusicBrainz's part in the review of requested songs: a suggestion for a request
the database knows nothing of, and names as MusicBrainz spells them. Asked for
one case at a time, right before it's shown (inbox_song_requests.RequestLookups).
"""

import re
from dataclasses import field

from config.constants import (
    SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS,
    SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS,
    SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY,
    SONG_REQUEST_TITLE_ARTIST_MAX_WORDS,
)
from utils.common.normalizer import name_key, normalize
from utils.common.version_names import read_version
from utils.database.song_request_case import SOURCE_SPOTIFY, SongRequestCase, is_generic_channel_artist
from utils.database.song_request_readings import (
    BRACKETED,
    EDGE_PUNCTUATION_RE,
    LABEL,
    SUGGESTED_FROM_TITLE,
    TITLE_WORD,
    channel_base_name,
    known_exactly,
    without_label_parts,
)

SUGGESTED_FROM_MUSICBRAINZ_SWAP = "MusicBrainz has it with the artist and title swapped"
SUGGESTED_FROM_MUSICBRAINZ_TITLE = "MusicBrainz: the title starts with the artist"
SUGGESTED_FROM_MUSICBRAINZ_CHANNEL = "MusicBrainz knows the artist the channel is named after"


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
    name = BRACKETED.sub("", title).strip()
    if (len(name.split()) <= SONG_REQUEST_TITLE_ARTIST_MAX_WORDS
            and len(name_key(name)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
            and _musicbrainz_agrees(lookups.spelling(name, artist) or {})):
        versions = [b for b in BRACKETED.findall(title) if read_version(f"{artist} {b}")]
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

    words = list(TITLE_WORD.finditer(title))
    cuts = [(EDGE_PUNCTUATION_RE.sub("", title[:words[i].start()]), EDGE_PUNCTUATION_RE.sub("", title[words[i].start():]))
            for i in range(1, min(len(words), SONG_REQUEST_TITLE_ARTIST_MAX_WORDS + 1))]
    cuts = [(head, rest) for head, rest in cuts
            if len(name_key(head)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS and BRACKETED.sub("", rest).strip()
            and not re.fullmatch(LABEL, rest, re.IGNORECASE)]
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
    case: known_exactly()), else as MusicBrainz spells the same name when
    they differ only in case ("nina simone" -> "Nina Simone", 2026-11-22: the
    title was taken as MusicBrainz spells it, the artist added in lower
    case); any other spelling as it is ("alt-J" stays, not MusicBrainz's
    "alt‐J" with a Unicode hyphen). For a requested song the automatic pass
    adds; check_spelling() is cached, song_request_facts() asked it already."""
    from utils.common.text_utils import check_spelling

    known = known_exactly(artist, matcher)
    if known is not None:
        return known.name
    spelled = check_spelling(artist, title).get("corrected_artist") or artist
    return spelled if spelled.casefold() == artist.casefold() else artist
