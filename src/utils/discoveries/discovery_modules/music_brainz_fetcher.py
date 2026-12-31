import time
from collections import defaultdict
from datetime import date

import musicbrainzngs
from utils.common.debug import flog, slog
from utils.common.text_utils import (MUSICBRAINZ_UNREACHABLE, edition_base_titles, is_blacklisted_album,
                                     looks_like_compilation, names_a_later_edition, similarity,
                                     spelling_lookup_failed, title_resembles, truncate_at_word)
from utils.common.normalizer import compare, name_key, normalize
from utils.common.script_utils import main_script
from utils.database.genres import canonical_genre, genre_key, is_known_genre
from utils.database.latin_names import artist_synonyms, song_titles
from utils.discoveries.discovery_result import (AlbumTrack, DiscoveryResult, GenreDiscoveryResult, LanguageDiscoveryResult,
                                                TracklistDiscoveryResult, YearDiscoveryResult)
import re
from utils.common.text_utils import check_spelling
from collections import Counter
from config.constants import (
    ALBUM_TYPE_ALBUM,
    ALBUM_TYPE_COMPILATION,
    ALBUM_TYPE_EP,
    ALBUM_TYPE_SOUNDTRACK,
    GENRE_LEVEL_ALBUM,
    GENRE_LEVEL_ARTIST,
    GENRE_LEVEL_SONG,
    GENRE_MAX_PER_SONG,
    GENRE_MIN_VOTE_SHARE,
    MUSICBRAINZ_ALBUM_SEARCH_LIMIT,
    MUSICBRAINZ_API_LIMIT,
    MIN_PLAUSIBLE_RELEASE_YEAR,
    MUSICBRAINZ_LEAD_SINGLE_MAX_DAYS,
    MUSICBRAINZ_REISSUE_AFTER_YEARS,
    MUSICBRAINZ_SAME_LENGTH_MAX_DIFF_S,
    MUSICBRAINZ_VARIOUS_ARTISTS_ID,
    MUSICBRAINZ_WS_ROOT,
    SINGLES_ALBUM,
    VERSION_DEMO,
    VERSION_LIVE,
    VERSION_REMIX,
)
from utils.common.language_names import clean_language, language_code
from utils.common.musicbrainz_client import lucene_quote, mb_get
from utils.common.version_names import read_version
from utils.database.song_kinds import sure_version
from utils.database.video_durations import lengths_far_apart

# Set up the user agent (required by MusicBrainz). Contact points at the project
# repo; see MUSICBRAINZ_API_USER_AGENT in config/constants.py.
musicbrainzngs.set_useragent("MusicDatabase", "1.0", "https://github.com/shian1000/LeinaMusicDatabase")


def _read_through_mb_get(_opener, request, _body=None) -> bytes:
    """musicbrainzngs' requests sent by mb_get(): one rate limit, timeout,
    retry policy and MBStats for all of them. Its own reader tried a 503 eight
    times with growing pauses, almost a minute for each song that failed."""
    response = mb_get(request.full_url, {})
    if response is None:
        raise musicbrainzngs.NetworkError("MusicBrainz didn't answer")
    return response.content


musicbrainzngs.musicbrainz._safe_read = _read_through_mb_get
musicbrainzngs.set_rate_limit(False)  # mb_get() spaces the requests

_parse_recording = musicbrainzngs.mbxml.parse_recording


def _parse_recording_with_date(element) -> dict:
    """musicbrainzngs' reading of a recording, with the first-release-date it leaves out."""
    recording = _parse_recording(element)
    if first := element.findtext("{http://musicbrainz.org/ns/mmd-2.0#}first-release-date"):
        recording["first-release-date"] = first
    return recording


musicbrainzngs.mbxml.parse_recording = _parse_recording_with_date

MODULE_NAME = "MusicBrainz fetcher (Curl)"


def _recording_title_artist(recording, artist: str) -> tuple[str, str]:
    """Best-effort extraction of what MusicBrainz recording a release came from.
    The artist is the credit closest to the queried one, not the first
    ("Ewan McGregor + José Feliciano + Jacek Koman" for José Feliciano)."""
    if not recording:
        return "", ""
    return recording.get("title", ""), _credited_name_like(recording, artist)

# Without a studio album, an EP beats a single and an earlier release beats a
# later one: a song's later "(Cinematic)"/"(Acoustic)" single tends to come
# first in search results ("Notion" -> "Notion (Cinematic)" instead of the
# "Futureproof" EP it came out on).
FALLBACK_RELEASE_TYPE_RANK = {"EP": 0, "Single": 1}


def _length_s(recording) -> int | None:
    """A hit's length in seconds, None when MusicBrainz has none."""
    length = _as_int((recording or {}).get("length"))
    return length // 1000 if length else None


def _is_ours(recording, title: str | None, duration_s: int | None) -> bool:
    """Is the hit titled `title` and as long as our recording (`duration_s`),
    give or take MUSICBRAINZ_SAME_LENGTH_MAX_DIFF_S? Not when a length isn't
    known; by the very title: "Moje Bieszczady II" is another song."""
    length = _length_s(recording)
    return (bool(length and duration_s) and abs(length - duration_s) <= MUSICBRAINZ_SAME_LENGTH_MAX_DIFF_S
            and normalize(recording.get("title", "")) == normalize(title or ""))


def _pick_release(recordings, artist: str | None = None, title: str | None = None) -> tuple[str | None, dict | None]:
    """(release title, its recording) for the best release of the search hits.

    The earliest Album wins (its release group's earliest year among the
    hits, result order on a tie), of a recording titled like
    `title` before one titled otherwise, the artist's own before a "Various
    Artists" one (a soundtrack), any before a guest's (_credit_rank()). Otherwise the best-ranked other release of
    the first recording that has any, by type then earliest date (undated
    last). Compilations, live albums, remixes, blacklisted titles, another
    artist's release and another song's single never count; a reissue
    (_is_reissue()) only when nothing else is left, and never a "Various
    Artists" one (a later soundtrack or compilation collecting the song) nor
    one that isn't an album, an EP or a single:
    no album rather than a clearly wrong one.
    """
    release_title, recording, _release = _pick_release_with_entry(recordings, artist, title)
    return release_title, recording


def _pick_release_with_entry(recordings, artist: str | None = None, title: str | None = None,
                             duration_s: int | None = None) -> tuple[str | None, dict | None, dict | None]:
    """_pick_release() plus the picked release entry itself (its id and the
    recording's place on it). Among the albums those of a recording as long as
    ours (`duration_s`) go first; one of a length far from it only when
    nothing else is left: Berlin Manson's 223 s song got the album of its
    51 s "first version" (2026-12-30)."""
    first_appearances = _first_appearances(recordings)
    song_out = first_appearances.get(normalize(title)) if title else None

    def counts(release, recording, reissues: bool) -> bool:
        group = release.get("release-group", {})
        # A "Various Artists" album is a sampler nobody typed Compilation, unless
        # a soundtrack: "Music of the Millennium II" for U2's "Pride", "Trivial
        # Pursuit Music-Edition" for The Champs' "Tequila"
        # (2026-12-25); nor is a soundtrack named with its year: the TV series'
        # "Berlin Tag & Nacht: Party & Feiern 2017" for Mike Perry's "The Ocean"
        if (group.get("primary-type") == "Album" and _is_various_artists_release(release)
                and ("Soundtrack" not in _secondary_types(group) or _is_yearly_sampler(release))):
            return False
        # A remix titled otherwise is first out on the soundtrack it was made for: the 2021
        # "Fast & Furious 9" for The Prodigy's "Breathe" (1996). The song's date counts
        if (song_out and _is_various_artists_release(release) and not _is_queried_song(recording, title)
                and (_release_group_year(recordings, release) or 9999) > song_out):
            return False
        return (_release_counts(release, recording, artist, title)
                and _is_reissue(release, recording, recordings, first_appearances) == reissues)

    # The earliest, not the first listed: Tajči's "Hajde da ludujemo" (1990)
    # was listed after "Bube u glavi" (1991), Josipa Lisac's "O jednoj
    # mladosti" (1973) after a 2018 studio session. A recording titled
    # otherwise ("Lipe cvatu, sve je isto k'o i lani") goes last, since the
    # manager drops its album anyway.
    def album_rank(pair):
        recording, release = pair
        # An album of no secondary type before a soundtrack of the same year
        return (not _is_queried_song(recording, title), not _is_ours(recording, title, duration_s), _release_group_year(recordings, release) or 9999,
                bool(_secondary_types(release.get("release-group"))))

    # The song's own recordings before a version's, even a reissue of its
    # album: Muse's "Sing for Absolution" got "Black Holes and Revelations"
    # (2006), a bonus Glastonbury live track ("live, 2004-06-27: ..."), over
    # the 2020 "Absolution" edition the first 5 hits had (2026-12-01).
    # And a guest's release only when the artist has none, a single included:
    # "My Love" (Route 94 feat. Jess Glynne) got her album (2026-12-25)
    for far, own_song in ((False, True), (False, False), (True, True), (True, False)):
        queried = [r for r in recordings if _is_queried_song(r, title) == own_song
                   and lengths_far_apart(_length_s(r), duration_s) == far]
        for credit in sorted({_credit_rank(release, recording, artist) for recording in queried
                              for release in recording.get("release-list", [])}):
            found = _pick_among(queried, lambda release, recording, reissues: (
                counts(release, recording, reissues)
                and _credit_rank(release, recording, artist) == credit), album_rank)
            if found[0] is not None:
                return found
    return None, None, None


def _pick_among(recordings, counts, album_rank) -> tuple:
    """_pick_release_with_entry()'s choice among `recordings`."""
    # A reissue only when nothing else is left: Czesław Niemen's "Dziwny jest
    # ten świat" (1967) is among the hits only as its 1991 edition
    for reissues in (False, True):
        # The artist's own album before a "Various Artists" one: Daan's "Housewife"
        # lists the film soundtrack "Windkracht 10" ahead of "Victory"
        for various_artists in (False, True):
            albums = [(recording, release) for recording in recordings for release in recording.get("release-list", [])
                      if counts(release, recording, reissues)
                      and release.get("release-group", {}).get("primary-type", "") == "Album"
                      and _is_various_artists_release(release) == various_artists
                      # A "Various Artists" album collecting a song already out is
                      # never its album, not even as a last resort: "Julegave hits fra
                      # EMI-Medley" (1999) for Queen's "Under Pressure", a 1987 film
                      # soundtrack for Mountain's "Mississippi Queen" (2026-12-11)
                      and not (reissues and various_artists)
                      # A later best-of nobody typed Compilation: Dolly Parton's
                      # "I Will Always Love You" (1974) got "Pure Country
                      # Classics: The #1 Hits" (2026-12-09)
                      and not (reissues and looks_like_compilation(_release_title(release)))]
            if albums and reissues:
                # Dated only by later editions in the hits, an album may still be
                # the original: its release group's own first date says so (one
                # request each, the first few groups). Michael Jackson's
                # "Thriller" was among the hits only as "Thriller 25" (2008)
                redated = _redated_originals(albums, album_rank, lambda pair: counts(pair[1], pair[0], False))
                if redated:
                    recording, release = min(redated, key=album_rank)
                    return _release_title(release), recording, release
            if albums:
                recording, release = min(albums, key=album_rank)
                return _release_title(release), recording, release

        for recording in recordings:
            candidates = [release for release in recording.get("release-list", [])
                          if counts(release, recording, reissues) and not _is_other_songs_single(release, recording)
                          # Out long after the song, only an EP or a single may be its own: "Bravo
                          # Elvis 85" (2019), of type "Other", for a 1963 song; an album left
                          # over here is a sampler or a best-of the choice above refused
                          and not (reissues and (_is_various_artists_release(release)
                                                 or release.get("release-group", {}).get("primary-type")
                                                 not in FALLBACK_RELEASE_TYPE_RANK))]
            if candidates:
                best = min(candidates, key=lambda release: (
                    FALLBACK_RELEASE_TYPE_RANK.get(release.get("release-group", {}).get("primary-type", ""),
                                                   len(FALLBACK_RELEASE_TYPE_RANK)),
                    release.get("date") or "9999",
                ))
                return _release_title(best), recording, best
    return None, None, None


# How many release groups dated only by later editions are asked for their own first date
_REDATED_GROUPS_MAX = 3


def _redated_originals(albums, album_rank, original) -> list:
    """The (recording, release) pairs of `albums` (later releases, by the
    hits) that `original` counts once their release group's own
    first-release-date is known (_release_group_first_year(), the first
    _REDATED_GROUPS_MAX groups by `album_rank`)."""
    asked = []
    for pair in sorted(albums, key=album_rank):
        group_id = pair[1].get("release-group", {}).get("id")
        if not group_id or group_id in asked:
            continue
        if len(asked) >= _REDATED_GROUPS_MAX:
            break
        asked.append(group_id)
        _release_group_first_year(group_id)
    return [pair for pair in albums if pair[1].get("release-group", {}).get("id") in asked and original(pair)]


def _as_int(value) -> int | None:
    """MusicBrainz's numbers come as text; a vinyl side's "A1" is no number."""
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isascii() and text.isdigit() else None


def _track_position(release) -> tuple[int | None, int | None]:
    """(track number, disc number) of the searched recording on a release of
    the search results, whose medium-list holds just that track. The disc is
    None on a one-disc release (songs.disc_number: NULL = 1)."""
    media = release.get("medium-list") or []
    several_discs = (_as_int(release.get("medium-count")) or len(media)) > 1
    for medium in media:
        for track in medium.get("track-list", []):
            return _as_int(track.get("number")), (_as_int(medium.get("position")) if several_discs else None)
    return None, None


def _usual_edition(recordings, recording, release) -> dict:
    """The release of `release`'s group whose place for the song most of the
    group's releases among the hits have; on a tie one titled as the group,
    then `release`. The first one listed may be a video's: "Livin' on a
    Prayer" is 6th on "Slippery When Wet: The Videos", 3rd on the album."""
    group = release.get("release-group", {})
    editions = [release] + [other for hit in recordings if _is_queried_song(hit, recording.get("title"))
                            for other in hit.get("release-list", [])
                            if other is not release and other.get("status") != "Bootleg"
                            and group.get("id") and other.get("release-group", {}).get("id") == group["id"]]
    editions.sort(key=lambda edition: edition.get("title") != group.get("title"))
    places = [(number, disc or 1) for number, disc in map(_track_position, editions)]
    numbered = Counter(place for place in places if place[0])
    return editions[places.index(numbered.most_common(1)[0][0])] if numbered else release


def _tracks_loader(release):
    """A function fetching the release's whole tracklist (one more request),
    for the manager's album cache - None for a release that isn't an album or
    an EP, since a single's other tracks don't belong to the album we want."""
    release_id = release.get("id")
    if not release_id or release.get("release-group", {}).get("primary-type", "") not in ("Album", "EP"):
        return None

    def load() -> list[AlbumTrack]:
        try:
            response = musicbrainzngs.get_release_by_id(release_id, includes=["recordings", "artist-credits"])
        except musicbrainzngs.WebServiceError as e:
            flog(f"[{MODULE_NAME}] couldn't load the tracklist of release {release_id}: {e}")
            return []
        full = response.get("release", {})
        media = full.get("medium-list", [])
        tracks = []
        for medium in media:
            disc = _as_int(medium.get("position")) if len(media) > 1 else None
            for track in medium.get("track-list", []):
                recording = track.get("recording", {})
                title = track.get("title") or recording.get("title")
                if not title:
                    continue
                tracks.append(AlbumTrack(
                    title=title,
                    track_number=_as_int(track.get("number")) or _as_int(track.get("position")),
                    disc_number=disc,
                    artist=recording.get("artist-credit-phrase") or full.get("artist-credit-phrase"),
                ))
        return tracks

    return load


def _release_group_year(recordings, release) -> int | None:
    """The earliest year of the search hits' releases of `release`'s release
    group - the picked one may be a later edition (a remaster) - or the
    group's own first-release-date when it was asked already
    (_release_group_first_year()) and is earlier. The search answer doesn't
    carry the group's own first-release-date."""
    group_id = release.get("release-group", {}).get("id")
    years = [_extract_year(other.get("date")) for recording in recordings
             for other in recording.get("release-list", [])
             if group_id and other.get("release-group", {}).get("id") == group_id]
    years = [year for year in years if year] + ([_group_first_years[group_id]] if group_id in _group_first_years else [])
    return min(years) if years else _extract_year(release.get("date"))


def _secondary_types(release_group) -> list[str]:
    """A release group's secondary types ("Compilation", "Live", ...):
    musicbrainzngs names the key "secondary-type-list", the JSON of _mb_json()
    "secondary-types" - read as the other one, a compilation passed for a
    studio album (Fill incomplete albums filled "The Best Of Yugopolis",
    2026-12-08)."""
    release_group = release_group or {}
    return release_group.get("secondary-type-list") or release_group.get("secondary-types") or []


def _album_type(release) -> str | None:
    """albums.type of a release, from its release group: an album, an EP, a
    soundtrack or a compilation (the album lookups keep only
    constants.DISCOVERY_ALBUM_TYPES, a tracklist a compilation too)."""
    release_group = release.get("release-group", {})
    types = _secondary_types(release_group)
    if "Soundtrack" in types:
        return ALBUM_TYPE_SOUNDTRACK
    if "Compilation" in types:
        return ALBUM_TYPE_COMPILATION
    return {"Album": ALBUM_TYPE_ALBUM, "EP": ALBUM_TYPE_EP}.get(release_group.get("primary-type", ""))


# Release group secondary types saying which kind of version the release is
# (DiscoveryResult.release_kind): a live version takes a live album's album and year, a remix a remix release's
_SECONDARY_TYPE_VERSION_KINDS = {"Live": VERSION_LIVE, "Remix": VERSION_REMIX}


def _release_kind(release_group) -> str | None:
    types = _secondary_types(release_group)
    return next((kind for name, kind in _SECONDARY_TYPE_VERSION_KINDS.items() if name in types), None)


# release group id -> the year of its own first-release-date, as asked this run
_group_first_years: dict = {}


def _release_group_first_year(group_id: str | None) -> int | None:
    """The year of the release group's own first-release-date (one request,
    once per group per run), None when it has none. Raises when MusicBrainz
    doesn't answer: a later edition's year would be saved."""
    if not group_id:
        return None
    if group_id in _group_first_years:
        return _group_first_years[group_id]
    year = _extract_year(_mb_json(f"{MUSICBRAINZ_WS_ROOT}release-group/{group_id}", {}).get("first-release-date"))
    if year:
        _group_first_years[group_id] = year
    return year


def _album_year(recordings, recording, release, first_appearances) -> int | None:
    """The picked album's year: its release group's earliest among the hits,
    or - when the hits date it only after the song first appeared, or not at
    all - the group's own first-release-date, if earlier: the hits may hold
    just a later edition of the album (Robbie Williams' "Sing When You're
    Winning", 2000, came dated 2003). Asked only then, one request."""
    year = _release_group_year(recordings, release)
    first = first_appearances.get(normalize(recording.get("title", "")))
    if year is None or (first and year > first):
        own = _release_group_first_year(release.get("release-group", {}).get("id"))
        year = min(y for y in (year, own) if y) if (year or own) else None
    return year


def _album_result(title: str, recording, release, artist: str, recordings) -> DiscoveryResult:
    matched_title, matched_artist = _recording_title_artist(recording, artist)
    edition = _usual_edition(recordings, recording, release)
    track_number, disc_number = _track_position(edition)
    group_id = release.get("release-group", {}).get("id")
    # A reissue's year isn't the song's; Years then asks for the album's own.
    # Unsure is enough here: Czesław Niemen's "Dziwny jest ten świat" (1967)
    # is among the hits only as its 1991 edition, after a lone 1979 best-of
    first_appearances = _first_appearances(recordings, lone_compilations=True)
    reissue = _is_reissue(release, recording, recordings, first_appearances)
    year = None if reissue else _album_year(recordings, recording, release, first_appearances)
    # A later edition filed as a release group of its own is the original
    # album, its year the original's ("Thriller 25 - Super Deluxe Edition" ->
    # "Thriller", 1982; 2026-12-09) - then the track's place may differ
    original = _original_album(release, recording, year or _release_group_year(recordings, release))
    if original is not None:
        title, year, group_id = original
        track_number = disc_number = None
    return DiscoveryResult(album=title, matched_title=matched_title, matched_artist=matched_artist,
                           track_number=track_number, disc_number=disc_number,
                           load_tracks=None if original is not None else _tracks_loader(edition),
                           year=year,
                           album_type=_album_type(release),
                           album_ids={"musicbrainz_release_group_id": group_id} if group_id else {},
                           length_s=_length_s(recording),
                           release_kind=_release_kind(release.get("release-group")))


def _release_title(release) -> str:
    """The release group's title - the album as a whole - over this one
    edition's: one edition of Low Roar's "0" is entered as "O" and was listed
    first. Falls back to the release's own title."""
    return release.get("release-group", {}).get("title") or release.get("title", "")


def _artist_ids(credit) -> set:
    return {c["artist"]["id"] for c in credit or [] if isinstance(c, dict) and c.get("artist", {}).get("id")}


def _is_other_artists_release(release, recording) -> bool:
    """A release credited to someone else entirely: an Australian edition of
    Dido's "No Angel" has four LeAnn Rimes songs appended, and was picked as
    "Can't Fight the Moonlight"'s album. Compared by MusicBrainz artist id, so
    spellings don't matter. "Various Artists" (a soundtrack - "Moulin Rouge"
    for José Feliciano) and a release by any of the recording's own artists
    still count, and so does a release with no artist in the results."""
    release_ids = _artist_ids(release.get("artist-credit"))
    if not release_ids or _is_various_artists_release(release):
        return False
    return not release_ids & _artist_ids(recording.get("artist-credit"))


def _credit_rank(release, recording, artist: str | None) -> tuple[bool, bool]:
    """How far the hit is from `artist`, the one asked about; the lowest is taken.

    First: is the recording another artist's with `artist` only credited
    after them? "Mouki & Loooech feat. The Kid LAROI" have a "Stay" of their
    own, whose "Death Love" beat his "F*CK LOVE 3" (2026-12-27).

    Then: is the release credited only to others of the recording's artists
    than its first one and `artist`? Pitbull's "Global Warming"
    for Jennifer Lopez's "Dance Again". By the credit's order, not its "feat.":
    MusicBrainz has that recording as "Jennifer Lopez & Pitbull". "Hot Space"
    is Queen's and David Bowie's "Under Pressure"'s, whoever is asked."""
    credits = [c for c in recording.get("artist-credit") or [] if isinstance(c, dict)]
    asked = _credited_name_like(recording, artist) if artist else None
    named = [c for c in credits if asked and asked in (c.get("name"), c.get("artist", {}).get("name"))]
    own = _artist_ids(credits[:1] + named)
    release_ids = _artist_ids(release.get("artist-credit"))
    return (bool(named) and named[0] is not credits[0] and name_key(asked) == name_key(artist),
            bool(own and release_ids) and not _is_various_artists_release(release) and not release_ids & own)


def _is_various_artists_release(release) -> bool:
    return MUSICBRAINZ_VARIOUS_ARTISTS_ID in _artist_ids(release.get("artist-credit"))


def _is_yearly_sampler(release) -> bool:
    """Is the release named with the year it came out in, or the next one
    ("... 2017", out in 2016)? Not "Cyberpunk 2077", nor a year alone."""
    named, year = re.search(r"\S\s+((?:19|20)\d\d)$", _release_title(release)), _release_year(release)
    return bool(named and year) and int(named[1]) - year in (0, 1)


def _is_other_songs_single(release, recording) -> bool:
    """A single named after a different song, with this one as its extra track:
    "Death by Rock and Roll" is also on the single "25". Not this song's album.
    An EP has its own name, so only singles are checked."""
    if release.get("release-group", {}).get("primary-type", "") != "Single":
        return False
    return not title_resembles(recording.get("title", ""), _release_title(release))


def _release_year(release) -> int | None:
    return _extract_year(release.get("date") or release.get("release-group", {}).get("first-release-date"))


def _first_appearances(recordings, lone_compilations: bool = False) -> dict:
    """normalize(recording title) -> the earliest year a hit of that title is
    on any release at all (a compilation, someone else's): the song was out
    by then. Without `lone_compilations`, not a lone compilation more than
    MUSICBRAINZ_REISSUE_AFTER_YEARS before every other release, which
    MusicBrainz now and then dates wrong: Dido's box "Life for Rent / No
    Angel" is listed 1999, "White Flag" came out in 2003. A lone earlier EP
    or album always counts (Denis & Denis's 1988 EP)."""
    dated = defaultdict(list)
    for recording in recordings:
        # Its own first date, of a release listed undated or not listed: Kat's "666" (1986)
        # is among the releases only as its 1993 and 2023 editions (2026-12-31)
        own = _extract_year(recording.get("first-release-date"))
        years = [year for release in recording.get("release-list", []) if (year := _release_year(release))]
        if own and MIN_PLAUSIBLE_RELEASE_YEAR <= own < min(years, default=9999):
            dated[normalize(recording.get("title", ""))].append((own, False))
        for release in recording.get("release-list", []):
            year = _release_year(release)
            if year and year >= MIN_PLAUSIBLE_RELEASE_YEAR:
                compilation = "Compilation" in _secondary_types(release.get("release-group"))
                dated[normalize(recording.get("title", ""))].append((year, compilation))
    first = {}
    for key, releases in dated.items():
        releases.sort()
        (year, compilation), later = releases[0], releases[1:]
        if not lone_compilations and compilation and later and later[0][0] > year + MUSICBRAINZ_REISSUE_AFTER_YEARS:
            year = later[0][0]
        first[key] = year
    return first


def _is_reissue(release, recording, recordings, first_appearances) -> bool:
    """Did `release` come out more than MUSICBRAINZ_REISSUE_AFTER_YEARS after
    the recording first appeared anywhere? Then it's a reissue or a best-of
    nobody typed Compilation ("Program tvog kompjutera", 1995, for Denis &
    Denis - "Soba 23", on an EP of 1988), not where the song came out - or
    an album MusicBrainz lists only by a later edition. An undated one counts
    too once the song is known from dated ones: it may be anything (Maryla
    Rodowicz's undated "Wola 2", a re-recording, for "Sing Sing" of 1976).
    So does a "Various Artists" album (a soundtrack) of any later year: it
    collected a song already out ("Will & Grace: Let the Music Out!", 2004,
    for Dido's "White Flag" of 2003), and one of the same year out more than
    MUSICBRAINZ_LEAD_SINGLE_MAX_DAYS after the artist's own release: "He's All
    That" (August 2021) for ATB's single "Your Love (9PM)" (January)."""
    first = first_appearances.get(normalize(recording.get("title", "")))
    if not first:
        return False
    year = _release_group_year(recordings, release)
    if not _is_various_artists_release(release):
        return not year or year > first + MUSICBRAINZ_REISSUE_AFTER_YEARS
    if not year or year > first:
        return True
    title, group_id = normalize(recording.get("title", "")), release.get("release-group", {}).get("id")
    same_song = [(r, other) for r in recordings if normalize(r.get("title", "")) == title
                 for other in r.get("release-list", [])]
    collected = _first_day([release, *(o for _, o in same_song
                                       if group_id and o.get("release-group", {}).get("id") == group_id)])
    own = _first_day(o for r, o in same_song
                     if not _is_various_artists_release(o) and not _is_other_artists_release(o, r))
    return bool(own and collected) and (collected - own).days > MUSICBRAINZ_LEAD_SINGLE_MAX_DAYS


def _first_day(releases) -> date | None:
    """The earliest full date ("2021-01-15") of `releases`, None without one."""
    return min((date.fromisoformat(r["date"]) for r in releases if len(r.get("date") or "") == 10), default=None)


def _is_queried_song(recording, title: str | None) -> bool:
    """Is the recording `title` itself - not a version of it ("Losing Grip
    (Demo)" is on a 2001 "Let Go: Demo Tracks", a year before "Let Go"), by
    its title or by its disambiguation ("live, 2003-02: Cynthia Woods Mitchell
    Pavilion" - 3 Doors Down's "Here Without You" on a rarities edition dated
    as the 2000 album it extends)?"""
    if title is None:
        return True
    recording_title = recording.get("title", "")
    disambiguation = recording.get("disambiguation") or ""
    if not read_version(title):
        for named in (recording_title, *([f"{recording_title} ({disambiguation})"]
                                         if not _TECHNICAL_MIX_RE.match(disambiguation) else [])):
            if (reading := read_version(named)) and sure_version(reading):
                return False
    return title_resembles(title, recording_title, allow_subtitle=False)


# A recording's disambiguation naming only a mix of the original recording,
# no version of the song: Sam Cooke's "A Change Is Gonna Come" on "Ain't That
# Good News" (1964) is the "original stereo studio mix", Bob Dylan's "The
# Lonesome Death of Hattie Carroll" the "original mono studio mix" - read as
# remixes, they lost to "Shake" (1965) and a 2015 edition's year (2026-12-09)
_TECHNICAL_MIX_RE = re.compile(
    r"^\s*(?:original\s+)?(?:(?:mono|stereo)\s+)?(?:(?:studio|album|lp|single)\s+)?(?:re)?mix\s*$"
    r"|^\s*(?:original\s+)?(?:mono|stereo)(?:\s+(?:version|mix|remaster(?:ed)?))?\s*$", re.IGNORECASE)


def _release_counts(release, recording, artist: str | None, title: str | None = None) -> bool:
    """Can `release` be the album of the song `title` or give its year? Not a
    compilation or a live one, not someone else's."""
    return _release_is_eligible(release, artist, title) and not _is_other_artists_release(release, recording)


# Release kinds that are never a song's own album or release. A demo tape is one only for a
# song that is a demo itself: Rage Against the Machine's of 1991, titled as their first album,
# was taken for its original edition (2026-12-26)
_SKIPPED_SECONDARY_TYPES = ("Compilation", "Live", "Remix", "DJ-mix", "Demo")


def _release_is_eligible(release, artist: str | None = None, title: str | None = None, live: bool = False) -> bool:
    # Nobody's release: a concert recorded by a fan, Dido's "Life for Rent" pressed again
    if release.get("status") == "Bootleg":
        return False
    release_group = release.get("release-group", {})
    # An entry nobody typed says nothing about being an album, and is often an
    # untagged compilation ("Radio Woodstock 100.1 WDST 25th Anniversary - Disc 2"
    # as the album of "Breakfast at Tiffanys")
    if not release_group.get("primary-type"):
        return False
    if any(t in _SKIPPED_SECONDARY_TYPES and not (t == "Demo" and _names_version(title, VERSION_DEMO))
           and not (live and t == "Live")
           for t in _secondary_types(release_group)):
        return False
    return not is_blacklisted_album(_release_title(release), artist)


def _spell_checked(artist: str, song: str) -> tuple[str, str]:
    """(artist, song) as check_spelling() corrects them, unchanged when it
    found nothing. Raises when MusicBrainz didn't answer it."""
    spell_check_result = check_spelling(artist, song)
    slog(spell_check_result)
    if spelling_lookup_failed(spell_check_result):
        raise musicbrainzngs.NetworkError(MUSICBRAINZ_UNREACHABLE)
    if spell_check_result["found"]:
        return spell_check_result["corrected_artist"], spell_check_result["corrected_title"]
    return artist, song


# The recordings on an official album, the live ones left out by their
# disambiguation ("live, 2004-04-25: ..."): a famous song has hundreds of hits
# (U2's "Pride" 590), nearly all concerts and compilations, and its own album
# wasn't among the first 25 - "The Final Countdown" got "War of Kings", "Pride"
# "Rattle and Hum" (2026-12-25). Not "NOT secondarytype:live" - that drops a
# recording any of whose releases is live, the studio one too
_WITHOUT_LIVE_RECORDINGS = " AND NOT comment:live"
_ON_OFFICIAL_ALBUMS = " AND primarytype:album AND status:official" + _WITHOUT_LIVE_RECORDINGS

# A disambiguation naming another recording of the song titled the same: a
# concert, or a re-recording (Journey's "Separate Ways" on "Revelation", 2008)
_OTHER_TAKE_COMMENT_RE = re.compile(r"\blive\b|\bre\W?record", re.IGNORECASE)


def _is_credited(recording, artist: str) -> bool:
    """Is `artist` among the recording's artists, by the manager's own check of
    a match (scripts, joined names) or a MusicBrainz alias? The search takes
    any name holding the words: Ruby Fruit Jungle's "Good Times" (1997) dated
    Jungle's of 2022."""
    from utils.discoveries.discoveries_manager import _matched_artist_resembles

    credits = [c for c in recording.get("artist-credit") or [] if isinstance(c, dict)]
    names = {recording.get("artist-credit-phrase")}
    for credit in credits:
        entity = credit.get("artist", {})
        names |= {credit.get("name"), entity.get("name")}
        if any(name_key(alias.get("alias")) == name_key(artist) != "" for alias in entity.get("alias-list", [])):
            return True
    names = {form for name in names if name for form in (name, truncate_at_word(name))}
    return any(_matched_artist_resembles(artist, name) or _matched_artist_resembles(name, artist) for name in names)


def _artist_filed_otherwise(hits, artist: str) -> str | None:
    """The MusicBrainz id of the one artist the hits credit as `artist` when
    it is filed under another name, else None."""
    entities = [c["artist"] for r in hits for c in r.get("artist-credit") or [] if isinstance(c, dict)
                and c.get("artist") and name_key(c.get("name") or c["artist"].get("name")) == name_key(artist) != ""]
    ids = {entity.get("id") for entity in entities}
    return ids.pop() if len(ids) == 1 and name_key(entities[0].get("name")) != name_key(artist) else None


def _search_recordings(artist: str, title: str, limit: int, only: str = "", with_artists=(),
                       other_takes: bool = False) -> tuple[list, int]:
    """(the hits, how many MusicBrainz sent) of `title` by `artist`, narrowed
    by the query's end `only` - the hits without the live recordings and
    re-recordings, unless `title` is a live version's or `other_takes`: they are
    titled as the studio one, only the disambiguation tells. Those credited to `with_artists`
    too come first.

    The search by name takes only recordings credited with it: "SEATBELTS"
    finds "Tank!" on a 2022 soundtrack, the 1998 one is credited to
    "シートベルツ". An artist filed under another name than the one asked is
    searched again by its id (one more request), its credits then read as
    `artist`."""
    def search(by: str) -> list:
        query = f'recording:{lucene_quote(title)} AND {by}{only}'
        slog(query, priority=1)
        return musicbrainzngs.search_recordings(query=query, limit=limit).get("recording-list", [])

    by = f"artist:{lucene_quote(artist)}"
    if with_artists:
        by = f'({by} OR ({" AND ".join([by, *(f"artist:{lucene_quote(name)}" for name in with_artists)])}))'
    hits = search(by)
    if artist_id := _artist_filed_otherwise(hits, artist):
        hits = search(f"arid:{artist_id}")
        for credit in (c for r in hits for c in r.get("artist-credit") or [] if isinstance(c, dict)):
            if credit.get("artist", {}).get("id") == artist_id:
                credit["name"] = artist
    return [r for r in hits if other_takes or _names_version(title, VERSION_LIVE)
            or not _OTHER_TAKE_COMMENT_RE.search(r.get("disambiguation") or "")], len(hits)


def _names_version(title: str | None, kind: str) -> bool:
    reading = read_version(title)
    return reading is not None and reading.kind == kind


def _album_of_video(recordings, artist: str, song: str, album: str | None,
                    duration_s: int | None) -> DiscoveryResult | None:
    """The song on `album`, the one its own YouTube upload names, when the
    hits have it there. A live album too - the video is that recording then,
    not the studio one (Rush's "A Passage to Bangkok" of "Exit…Stage Left" got
    "2112", 2026-12-30); the manager asks about it. Never a compilation or a
    single, which a store's upload often names, nor a later reissue; one
    dated only by later editions is asked for its own first date."""
    found = [(recording, release) for recording in recordings if title_resembles(
                 song, recording.get("title", ""), allow_subtitle=False)
             for release in recording.get("release-list", [])
             if release.get("release-group", {}).get("primary-type") == "Album"
             and any(compare(album, title) or title_resembles(album, title or "", allow_subtitle=False)
                     for title in (release.get("title"), _release_title(release)))
             and _release_is_eligible(release, artist, song, live=True) and not _is_other_artists_release(release, recording)
             and not _is_various_artists_release(release) and not looks_like_compilation(_release_title(release))
             ] if album else []
    if not found:
        return None
    recording, release = min(found, key=lambda pair: (
        not compare(album, _release_title(pair[1])),  # "Purple" before its "Super Deluxe Edition"
        not _is_ours(pair[0], song, duration_s), bool(_secondary_types(pair[1].get("release-group"))),
        _release_group_year(recordings, pair[1]) or 9999))
    # Held against its own recording: an older one of the song is on another album
    first = _first_appearances([recording])
    if _is_reissue(release, recording, recordings, first):
        dated = _release_group_first_year(release.get("release-group", {}).get("id"))
        if dated and _is_reissue(release, recording, recordings, first):
            return None
    return _album_result(_release_title(release), recording, release, artist, [recording])


def _search_album(artist: str, song: str, with_artists=(), duration_s: int | None = None,
                  video_album: str | None = None) -> DiscoveryResult | None:
    """The album of the recordings on official albums (_ON_OFFICIAL_ALBUMS,
    up to MUSICBRAINZ_ALBUM_SEARCH_LIMIT in one request). Only when they don't
    give the artist's own studio album that isn't a reissue, the first 25 of
    all recordings - a song on an EP, a single or a soundtrack only -, and
    when all 25 were hits, 25 that aren't live. A later search's pick counts
    only when better (Bob Dylan's "The Times They Are A-Changin'" had only a
    2015 stereo remix's edition without live recordings, 2026-12-09).
    `with_artists`: the song's other main artists, whose joint recordings are
    chosen from first, dated by themselves: "Santa Claus Is Coming to Town" by
    Frank Sinatra & Seal (2017) got Sinatra's own album of 1957 (2026-12-27).
    With `video_album` (_album_of_video()) first the recordings on a release
    of that name, which settles most such songs in one request."""
    found, found_rank, found_hit = None, None, ()
    if video_album:
        hits, _ = _search_recordings(artist, song, 25, f" AND release:{lucene_quote(video_album)}", other_takes=True)
        if named := _album_of_video(hits, artist, song, video_album, duration_s):
            return named
    searches = [("", 25), (_WITHOUT_LIVE_RECORDINGS, 25)]
    if not _names_version(song, VERSION_LIVE):
        searches.insert(0, (_ON_OFFICIAL_ALBUMS, MUSICBRAINZ_ALBUM_SEARCH_LIMIT))
    for only, limit in searches:
        recordings, sent = _search_recordings(artist, song, limit, only, with_artists)
        if named := _album_of_video(recordings, artist, song, video_album, duration_s):
            return named
        joint = [r for r in recordings if not with_artists or _is_queried_song(r, song)
                 and all(_is_credited(r, name) for name in with_artists)]
        result, result_recording, result_release = _pick_release_with_entry(joint, artist, song, duration_s)
        if result:
            recordings = joint
        elif len(joint) < len(recordings):
            joint = None
            result, result_recording, result_release = _pick_release_with_entry(recordings, artist, song, duration_s)
        slog(result)
        if result:
            rank = (joint is not None, not lengths_far_apart(_length_s(result_recording), duration_s),
                    *(not worse for worse in _credit_rank(result_release, result_recording, artist)),
                    result_release.get("release-group", {}).get("primary-type") == "Album",
                    not _is_various_artists_release(result_release),
                    not _is_reissue(result_release, result_recording, recordings, _first_appearances(recordings)),
                    _is_queried_song(result_recording, song))
            # The soundtrack found among the albums, once the hits hold the song's earlier single
            collected = (bool(found_hit) and all(rank[:4]) and rank[-1]
                         and _is_various_artists_release(found_hit[0])
                         and _is_reissue(*found_hit, recordings, _first_appearances(recordings)))
            if found_rank is None or collected or rank > found_rank:
                found = _album_result(result, result_recording, result_release, artist, recordings)
                found_rank, found_hit = rank, (result_release, result_recording)
                # A version's place is a bonus track's: the remix 11th on "The Fat of the Land", not "Breathe"
                version = None if rank[-1] else read_version(result_recording.get("title", ""))
                if version and sure_version(version):
                    found.track_number = found.disc_number = None
            if all(rank):
                return found
        if not only and sent < limit:  # that was every hit
            break
    return found


def first_appearance_year(artist: str, title: str) -> int | None:
    """The earliest year a recording of `title` by `artist` is on any release
    MusicBrainz knows (a compilation, someone else's), None when it knows
    none dated. The manager holds other modules' years against it
    (discoveries_manager.year_after_the_song()), Fill missing data ->
    "Years" the stored ones. One request, and one by the spelling
    check_spelling() corrects when that finds nothing, as get_album_name()
    does ("Da Bog da lažem" is "Dabogda lažem" there: a 2026 single's year was
    saved for a song of 2001); a failed one raises, so the song isn't taken
    as unknown."""
    # 25 of a famous song's hits were often all concerts
    only = "" if _names_version(title, VERSION_LIVE) else _WITHOUT_LIVE_RECORDINGS
    hits, sent = _search_recordings(artist, title, MUSICBRAINZ_ALBUM_SEARCH_LIMIT, only)
    if not sent and (corrected := _spell_checked(artist, title)) != (artist, title):
        hits, _ = _search_recordings(*corrected, MUSICBRAINZ_ALBUM_SEARCH_LIMIT, only)
    recordings = [r for r in hits if _is_queried_song(r, title) and _is_credited(r, artist)]
    return min(_first_appearances(recordings).values(), default=None)


def get_album_name(artist: str, song: str, delay: float = 1.0, spell_check = False,
                   with_artists=(), duration_s: int | None = None, video_album: str | None = None) -> DiscoveryResult | None:
    """Album of (artist, song) from a MusicBrainz recordings search, or None
    when nothing is found. Raises when MusicBrainz doesn't answer: that is no
    "not found", the manager then leaves the song for later.

    Searches as given first. Only when that finds nothing, searches again with
    the spelling check_spelling() corrects (if it corrects anything).
    spell_check=True corrects the spelling before the first search instead.
    `with_artists`: the song's other main artists, whose joint recording is preferred.
    `duration_s`, `video_album`: our recording's length and the album its own
    YouTube upload names, when known (discoveries_manager.recording_hints()).
    """
    slog(f"{artist} - {song}", priority=1)
    if spell_check:
        artist, song = _spell_checked(artist, song)
    if compare(video_album, song):
        video_album = None  # a single's upload
    result = _search_album(artist, song, with_artists, duration_s, video_album)
    if result is None and not spell_check:
        corrected = _spell_checked(artist, song)
        if corrected != (artist, song):
            artist, song = corrected
            slog(f"{artist} - {song}", priority=1)
            result = _search_album(artist, song, with_artists, duration_s, video_album)
    time.sleep(delay)
    return result


def _extract_year(date_str: str | None) -> int | None:
    """MusicBrainz dates come as 'YYYY', 'YYYY-MM', or 'YYYY-MM-DD' -- pull
    out just the leading year."""
    if not date_str:
        return None
    match = re.match(r"(\d{4})", date_str)
    return int(match.group(1)) if match else None


def _original_album(release, recording, year: int | None) -> tuple | None:
    """(title, year, release group id) of the earliest album of the same
    title by the same artist (MusicBrainz artist id) - primary type as the
    release's, no secondary type - when earlier than `year` (or `year` is
    unknown), for a release that says it is a later edition ("Remastered",
    "Super Deluxe Edition"); the title without the edition's part counts:
    "Thriller 25 - Super Deluxe Edition" is "Thriller" (1982; the album
    lookup saved the edition, no year, 2026-12-09). MusicBrainz files some
    reissues as a release group of their own, which the searches by name may
    be all that find: Hiroshi Yoshimura's "Green" (1986, credited "吉村弘")
    was found only as its 2020 "Hiroshi Yoshimura = 吉村弘" edition
    (2026-12-01). One more request, only for such a release; None otherwise."""
    title = _release_title(release)
    if not title or not names_a_later_edition(f'{release.get("disambiguation") or ""} {release.get("title") or ""} '
                                              f'{title}'):
        return None
    ids = sorted(_artist_ids(release.get("artist-credit")) or _artist_ids((recording or {}).get("artist-credit")))
    if not ids:
        return None
    titles = edition_base_titles(title)
    names = " OR ".join(f"releasegroup:{lucene_quote(t)}" for t in titles)
    query = f'{names if len(titles) == 1 else f"({names})"} AND ({" OR ".join(f"arid:{i}" for i in ids)})'
    groups = musicbrainzngs.search_release_groups(query=query, limit=10).get("release-group-list", [])
    primary = release.get("release-group", {}).get("primary-type")
    found = [(_extract_year(group.get("first-release-date")), group.get("title", ""), group.get("id"))
             for group in groups
             if any(title_resembles(t, group.get("title", ""), allow_subtitle=False) for t in titles)
             and group.get("primary-type") == primary
             and not any(t in _SKIPPED_SECONDARY_TYPES for t in _secondary_types(group))]
    found = [f for f in found if f[0] and MIN_PLAUSIBLE_RELEASE_YEAR <= f[0] and (not year or f[0] < year)]
    if not found:
        return None
    first_year, group_title, group_id = min(found, key=lambda f: f[0])
    return group_title, first_year, group_id


def _original_album_year(release, recording, year: int | None) -> int | None:
    """_original_album()'s year when there is one, else `year`."""
    if not year:
        return year
    original = _original_album(release, recording, year)
    return original[1] if original else year


def _release_year_from_artist_recordings(artist: str, album: str, delay: float) -> YearDiscoveryResult | None:
    """Album-mode fallback: a release this artist has a recording on.

    A various-artists compilation ("TFF Rudolstadt 2011", a festival CD) is
    credited to "Various Artists", so the release-group search above, keyed on
    the artist, never sees it. Searching the artist's recordings on a release
    of that name does, and also proves the artist really is on it - unlike
    accepting any same-named "Various Artists" release."""
    query_str = f'release:{lucene_quote(album)} AND artist:{lucene_quote(artist)}'
    response = musicbrainzngs.search_recordings(query=query_str, limit=10)

    pairs = [
        (recording, release)
        for recording in response.get("recording-list", [])
        for release in recording.get("release-list", [])
    ]
    # Plain title first, then one that only adds a subtitle - the studio album
    # before its "(live at Cavatina Hall)" edition a year later
    for allow_subtitle in (False, True):
        for recording, release in pairs:
            title = release.get("title", "")
            if not title_resembles(album, title, allow_subtitle=allow_subtitle):
                continue
            year = _original_album_year(release, recording, _release_year(release))
            if year:
                time.sleep(delay)
                return YearDiscoveryResult(year=year, matched_title=title,
                                           matched_artist=_credited_name_like(recording, artist),
                                           release_kind=_release_kind(release.get("release-group")))
    return None


def _credited_name_like(recording, artist: str) -> str:
    """The recording's credited name closest to `artist`. The search already
    proved the artist is on it, but maybe only as a guest ("Miuosh x Zespół
    Śląsk feat. Ralph Kamiński") - reporting the first credit (Miuosh) would
    fail the manager's artist check."""
    names = [c["name"] if c.get("name") else c.get("artist", {}).get("name", "")
             for c in recording.get("artist-credit", []) if isinstance(c, dict)]
    names = [n for n in names if n]
    if not names:
        return ""
    return max(names, key=lambda n: similarity(normalize(artist), normalize(n)))


def get_release_year(artist: str, query: str, is_single: bool, delay: float = 1.0,
                     duration_s: int | None = None) -> YearDiscoveryResult | None:
    """Look up a release year.

    is_single=False: query is an album title - searched as a release group,
    since release groups (not recordings) are what carries an album's
    first-release-date.
    is_single=True: query is a song title - searched as a recording (same
    shape as get_album_name()), reading the date off the chosen release.
    Raises when MusicBrainz doesn't answer, as get_album_name() does.
    """
    if is_single:
        hits, _ = _search_recordings(artist, query, 10)
        recordings = [r for r in hits if _is_credited(r, artist)]
        first_appearances = _first_appearances(recordings)

        # The same releases as for the album (get_album_name()), never a
        # reissue's year, the earliest of a recording titled like the song
        # first - not the first listed: Josipa Lisac's "O jednoj mladosti"
        # (1973) got a 2018 studio session's year. A release's year is its
        # release group's first among the hits, not that edition's
        dated = [(not _is_queried_song(recording, query), not _is_ours(recording, query, duration_s), year, recording, release)
                 for recording in recordings for release in recording.get("release-list", [])
                 if _release_counts(release, recording, artist, query)
                 and not _is_reissue(release, recording, recordings, first_appearances)
                 and (year := _release_group_year(recordings, release) or _release_year(release))]
        if not dated:
            return None
        *_, year, recording, release = min(dated, key=lambda entry: entry[:3])
        # A collection's year is no song's: Nipplepeople's "Sutra", on a 2010
        # sampler, got the 2015 of their "Singles"
        if _release_title(release) == SINGLES_ALBUM or looks_like_compilation(_release_title(release)):
            year = min(year, _first_appearances(recordings, lone_compilations=True).get(
                normalize(recording.get("title", "")), year))
        year = _original_album_year(release, recording, year)
        time.sleep(delay)
        matched_title, matched_artist = _recording_title_artist(recording, artist)
        return YearDiscoveryResult(year=year, matched_title=matched_title, matched_artist=matched_artist)

    query_str = f'releasegroup:{lucene_quote(query)} AND artist:{lucene_quote(artist)}'
    response = musicbrainzngs.search_release_groups(query=query_str, limit=10)
    release_groups = response.get("release-group-list", [])

    # Skip anything that isn't the album we already have stored - a
    # compilation ranked first would otherwise be returned, rejected by the
    # manager's title check, and hide the real album further down. No album
    # blacklist here: the name is already in the DB, so a word like "pop" in
    # it ("SODA POP FANCLUB 4") says nothing. The plain title first, then
    # one that only adds a bracketed subtitle ("Berjozkele (Kołysanki ...)")
    # - so "AM" isn't dated by an "AM (Live)" ranked above it.
    # In each, an album of the artist's own (no live / compilation / remix
    # group) before such a group, then MusicBrainz's order: Bob Dylan's
    # "The Times They Are A‐Changin’" (1964) got 1988 (2026-12-09)
    def own_first(groups):
        return sorted(groups, key=lambda g: any(t in _SKIPPED_SECONDARY_TYPES for t in _secondary_types(g)))
    ordered = (
        own_first([g for g in release_groups if title_resembles(query, g.get("title", ""), allow_subtitle=False)])
        + own_first([g for g in release_groups if not title_resembles(query, g.get("title", ""),
                                                                     allow_subtitle=False)
                     and title_resembles(query, g.get("title", ""))])
    )
    for release_group in ordered:
        title = release_group.get("title", "")
        year = _extract_year(release_group.get("first-release-date"))
        if not year:
            continue
        time.sleep(delay)
        # The main artist's credited-as name ("Freeland"), not the artist
        # entity's own name ("Adam Freeland") - it's what the DB holds - and
        # not the whole credit phrase, whose guests ("Latto feat. LU KALA")
        # would fail the artist check
        try:
            credit = release_group["artist-credit"][0]
            matched_artist = credit.get("name") or credit["artist"]["name"]
        except (KeyError, IndexError, TypeError, AttributeError):
            matched_artist = ""
        return YearDiscoveryResult(year=year, matched_title=title, matched_artist=matched_artist,
                                   release_kind=_release_kind(release_group))

    return _release_year_from_artist_recordings(artist, query, delay)


# ==================== languages ====================
# A recording's work (inc=work-rels) holds the language of its words ("zxx" =
# none). Not every recording is linked to its work, so up to this many of the
# ones titled like the song are looked up - through mb_get(), not
# musicbrainzngs (rate limit, timeout).
_LANGUAGE_RECORDINGS = 3


def _mb_json(url: str, params: dict) -> dict:
    """Raises when MusicBrainz can't be asked, so the song is asked again next time."""
    response = mb_get(url, {**params, "fmt": "json"})
    if response is None:
        raise ConnectionError(f"MusicBrainz didn't answer {url}")
    return response.json()


def _credit(recording: dict) -> str:
    return "".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in recording.get("artist-credit") or [])


def get_language(artist: str, title: str, songs=None) -> LanguageDiscoveryResult | None:
    query = f'recording:{lucene_quote(title)} AND artist:{lucene_quote(artist)} AND video:false'
    recordings = _mb_json(f"{MUSICBRAINZ_WS_ROOT}recording/", {"query": query, "limit": 10}).get("recordings") or []
    titled = [r for r in recordings if title_resembles(title, r.get("title") or "")][:_LANGUAGE_RECORDINGS]
    for recording in titled:
        data = _mb_json(f"{MUSICBRAINZ_WS_ROOT}recording/{recording['id']}", {"inc": "work-rels"})
        codes = [code for relation in data.get("relations") or []
                 for code in (relation.get("work") or {}).get("languages") or []]
        names = [found for found in (language_code(code) for code in dict.fromkeys(codes)) if found]
        if names:  # the work's language, also on an instrumental cover of it: never sure (18 of 22 right, 2026-11-21)
            return LanguageDiscoveryResult(clean_language(" / ".join(names)), matched_title=recording.get("title"),
                                           matched_artist=_credit(recording), source_ref=recording["id"],
                                           never_sure=True)
    flog(f"[{MODULE_NAME}] no work with a language for '{artist} - {title}'")
    return None


# ==================== genres ====================
# MusicBrainz has genres on recordings, release groups and artists. Most
# recordings have none, so the most specific level that has any wins
# (GenreDiscoveryResult.level):
# 1. song - the genre tags of the recordings with the song's title by its
#    artist, taken straight from the search results (a search result carries
#    all its tags; only those MusicBrainz lists as genres count). Live
#    recordings and videos only when there's nothing else.
# 2. album - the release group of the song's album (else its single, else its
#    first album), one lookup, cached.
# 3. artist - the artist's genres, one lookup, cached (also found by an
#    artist search when no recording matches).
# Each level's votes are summed per genre; the most voted come first, at most
# GENRE_MAX_PER_SONG, only those with GENRE_MIN_VOTE_SHARE of the top's votes.
# The song's own titles, album and synonyms are what's matched, so it's asked
# once a song (GENRE_BY_SONG), whatever query the manager has.
GENRE_BY_SONG = True


class GenreLookup:
    """Caches release groups' and artists' genres, so the songs of one album
    or artist cost one request between them (one for the process: _GENRES)."""

    def __init__(self):
        self._release_groups: dict = {}
        self._artists: dict = {}
        self._artist_searches: dict = {}

    # ---------- the levels ----------

    def lookup(self, song) -> GenreDiscoveryResult | None:
        names = _genre_artist_names(song)
        # A well-known song's results are mostly live recordings and
        # compilations, so its album (when known) is searched for first
        album = song.album if song.album and song.album != SINGLES_ALBUM else None
        recordings = []
        for title in song_titles(song):
            for release in ([album, None] if album else [None]):
                recordings = [r for r in self._search_recordings(title, song.artist.name, release)
                              if _genre_title_matches(r, song) and _genre_credited_artist(r, names)]
                if recordings:
                    break
            if recordings:
                break
        studio = [r for r in recordings if not _genre_is_live(r)] or recordings

        votes = Counter()
        for recording in studio:
            for tag in recording.get("tags") or []:
                if is_known_genre(tag.get("name") or ""):
                    votes[tag["name"]] += max(int(tag.get("count") or 0), 1)
        genres = self.pick(votes)
        if genres:
            return GenreDiscoveryResult(genres, GENRE_LEVEL_SONG, checked=True,
                                        source_ref=f"https://musicbrainz.org/recording/{studio[0]['id']}")

        release_group = _genre_release_group(studio, song)
        if release_group:
            genres = self.pick(self._entity_genres("release-group", release_group, self._release_groups))
            if genres:
                return GenreDiscoveryResult(genres, GENRE_LEVEL_ALBUM, checked=True,
                                            source_ref=f"https://musicbrainz.org/release-group/{release_group}")

        artist_id = next((a for a in (_genre_credited_artist(r, names) for r in studio) if a), None) \
            or self._search_artist(song.artist.name, names)
        if artist_id:
            genres = self.pick(self._entity_genres("artist", artist_id, self._artists))
            if genres:
                return GenreDiscoveryResult(genres, GENRE_LEVEL_ARTIST, checked=True,
                                            source_ref=f"https://musicbrainz.org/artist/{artist_id}")

        flog(f"[{MODULE_NAME}] no genre for '{song.artist.name} - {song.title}' "
             f"({len(recordings)} matching recording(s))")
        return None

    @staticmethod
    def pick(votes: Counter) -> list[str]:
        """The most voted genres (one spelling each), the most voted first."""
        summed = Counter()
        spelling = {}
        for name, count in votes.items():
            genre = canonical_genre(name)
            summed[genre_key(genre)] += count
            spelling.setdefault(genre_key(genre), genre)
        if not summed:
            return []
        ranked = summed.most_common()
        floor = ranked[0][1] * GENRE_MIN_VOTE_SHARE
        return [spelling[key] for key, count in ranked if count >= floor][:GENRE_MAX_PER_SONG]

    # ---------- requests ----------

    def _search_recordings(self, title: str, artist: str, release: str | None = None) -> list:
        query = f'recording:{lucene_quote(title)} AND artist:{lucene_quote(artist)} AND video:false'
        if release:
            query += f' AND release:{lucene_quote(release)}'
        data = _mb_json(f"{MUSICBRAINZ_WS_ROOT}recording/", {"query": query, "limit": MUSICBRAINZ_API_LIMIT})
        return data.get("recordings") or []

    def _search_artist(self, name: str, names: set) -> str | None:
        key = name_key(name)
        if key not in self._artist_searches:
            data = _mb_json(f"{MUSICBRAINZ_WS_ROOT}artist/", {"query": f'artist:{lucene_quote(name)}', "limit": 5})
            found = [a for a in data.get("artists") or []
                     if name_key(a.get("name")) in names
                     or any(name_key(alias.get("name")) in names for alias in a.get("aliases") or [])]
            # Two artists of that name: can't tell which one it is
            self._artist_searches[key] = found[0]["id"] if len(found) == 1 else None
        return self._artist_searches[key]

    def _entity_genres(self, entity: str, mbid: str, cache: dict) -> Counter:
        if mbid not in cache:
            data = _mb_json(f"{MUSICBRAINZ_WS_ROOT}{entity}/{mbid}", {"inc": "genres"})
            cache[mbid] = Counter({g["name"]: max(int(g.get("count") or 0), 1)
                                   for g in data.get("genres") or [] if g.get("name")})
        return cache[mbid]


def _genre_artist_names(song) -> set:
    names = {name_key(song.artist.name)}
    names.update(name_key(s) for s in artist_synonyms(song.artist))
    return names - {""}


def _genre_title_matches(recording: dict, song) -> bool:
    return normalize(recording.get("title")) in {normalize(t) for t in song_titles(song)}


def _genre_credited_artist(recording: dict, names: set) -> str | None:
    """The MusicBrainz id of the song's artist among the recording's credits."""
    for credit in recording.get("artist-credit") or []:
        artist = credit.get("artist") or {}
        if name_key(artist.get("name")) in names or name_key(credit.get("name")) in names:
            return artist.get("id")
    return None


def _genre_is_live(recording: dict) -> bool:
    return bool(recording.get("video")) or "live" in (recording.get("disambiguation") or "").lower()


def _genre_release_group(recordings: list, song) -> str | None:
    """The song's album among the recordings' release groups, else its
    single, else the first studio album."""
    groups = []
    for recording in recordings:
        for release in recording.get("releases") or []:
            group = release.get("release-group") or {}
            if group.get("id") and not _secondary_types(group):
                groups.append((group, release.get("title")))
    album = normalize(song.album) if song.album and song.album != SINGLES_ALBUM else None
    titles = {normalize(t) for t in song_titles(song)}
    for wanted in (
        lambda g, t: album is not None and album in (normalize(g.get("title")), normalize(t)),
        lambda g, t: g.get("primary-type") == "Single" and normalize(g.get("title") or t) in titles,
        lambda g, t: g.get("primary-type") == "Album",
    ):
        for group, release_title in groups:
            if wanted(group, release_title):
                return group["id"]
    return None


_GENRES = GenreLookup()


def get_genre(artist: str, title: str, songs=None) -> GenreDiscoveryResult | None:
    return _GENRES.lookup(songs[0]) if songs else None


# ==================== an album's whole tracklist ====================

# Media that aren't the album's audio: a deluxe edition's DVD holds videos
_VIDEO_MEDIA_FORMATS = ("dvd", "blu-ray", "vhs")


def _main_artist_id(group: dict) -> str | None:
    """The MusicBrainz id of the release group's first credited artist."""
    credits = [c for c in group.get("artist-credit") or [] if isinstance(c, dict)]
    return (credits[0].get("artist") or {}).get("id") if credits else None


def _mb_artist_country(artist_id: str) -> str | None:
    """The artist's country as artists.origin stores it (country_name()), or None."""
    from utils.common.origin_names import country_name
    data = _mb_json(f"{MUSICBRAINZ_WS_ROOT}artist/{artist_id}", {})
    names = [(data.get("area") or {}).get("name"), (data.get("begin-area") or {}).get("name")]
    if data.get("country"):
        import pycountry
        found = pycountry.countries.get(alpha_2=data["country"])
        names += [getattr(found, "common_name", None), getattr(found, "name", None)] if found else []
    return next((country for country in (country_name(n) for n in names if n) if country), None)


def _one_artists_groups(groups: list[dict], artist: str, origin: str | None) -> list[dict]:
    """`groups` when they all belong to one MusicBrainz artist named `artist`.
    Several artists of that name ("Genesis": the English band, the Colombian
    one; "Hey": the Polish band, the Korean singer) score alike, and the
    search's order picked the wrong one twice (2026-12-04/05): then only the
    one whose country is the artist's stored origin, else none at all."""
    from utils.common.origin_names import country_name
    named = {_main_artist_id(g) for g in groups
             if normalize(_credit(g)) == normalize(artist) and _main_artist_id(g)}
    if len(named) < 2:
        return groups
    country = country_name((origin or "").split(" - ")[0]) if origin else None
    fitting = {artist_id for artist_id in named if country and _mb_artist_country(artist_id) == country}
    if len(fitting) != 1:
        flog(f"[{MODULE_NAME}] {len(named)} artists called '{artist}' have an album like that"
             f" - {'none' if not fitting else 'several'} from '{origin or 'an unknown origin'}'; nothing taken")
        return []
    return [g for g in groups if _main_artist_id(g) in fitting]


def _album_groups(artist: str, album: str, origin: str | None = None, every_artist: bool = False) -> list[dict]:
    """The artist's albums / EPs titled `album`, the likeliest first: an equal
    title before a resembling one, an album before an EP, a studio album
    before a live one or a compilation. `origin`: the artist's stored origin,
    which tells apart artists of one name (_one_artists_groups()) - unless
    `every_artist`: then every one's, for the caller to check."""
    query = f"releasegroup:{lucene_quote(album)} AND artist:{lucene_quote(artist)}"
    groups = _mb_json(f"{MUSICBRAINZ_WS_ROOT}release-group", {"query": query, "limit": 10}).get("release-groups", [])
    wanted = normalize(album)
    fitting = [group for group in groups
               if group.get("primary-type") in ("Album", "EP") and group.get("id")
               and (normalize(group.get("title", "")) == wanted or title_resembles(album, group.get("title", "")))]
    if not every_artist:
        fitting = _one_artists_groups(fitting, artist, origin)
    return sorted(fitting, key=lambda group: (normalize(group.get("title", "")) != wanted,
                                              group.get("primary-type") != "Album",
                                              bool(_secondary_types(group)),
                                              -int(group.get("score") or 0)))


def _first_edition(group_id: str, group_title: str, script: str | None = None) -> dict | None:
    """The release group's earliest official edition, one titled as the group
    first (not the "Deluxe Edition" with bonus tracks), else its earliest; of
    those on its first day, one whose tracks are written in `script`
    (script_utils' name: the stored songs') first - KAZKA's "KARMA" came out in Latin and Cyrillic the same day, and
    the owner stores names in their own alphabet."""
    releases = _mb_json(f"{MUSICBRAINZ_WS_ROOT}release",
                        {"release-group": group_id, "inc": "media", "limit": 100}).get("releases", [])
    official = [release for release in releases if release.get("status") in ("Official", None)] or releases
    if not official:
        return None
    plain = [release for release in official if normalize(release.get("title", "")) == normalize(group_title)]
    candidates = plain or official
    first = min(release.get("date") or "9999" for release in candidates)
    earliest = [release for release in candidates if (release.get("date") or "9999") == first]
    if script is None or len(earliest) < 2:
        return earliest[0]
    # By the tracks' titles, not the release's stated script: KARMA's
    # "Cyrillic" Polish edition is titled in Latin. Only among the first
    # day's: a later edition may be a reissue with bonus tracks.
    with_tracks = {release["id"]: release for release in _mb_json(
        f"{MUSICBRAINZ_WS_ROOT}release", {"release-group": group_id, "inc": "recordings", "limit": 100}
    ).get("releases", [])}
    return next((release for release in earliest
                 if main_script(track.get("title") for medium in with_tracks.get(release["id"], {}).get("media", [])
                                for track in medium.get("tracks", [])) == script), earliest[0])


def _picked_genres(entity: dict) -> list[str]:
    """An entity's genres in a lookup with inc=genres, as GenreLookup.pick() ranks them."""
    return GenreLookup.pick(Counter({g["name"]: max(int(g.get("count") or 0), 1)
                                     for g in entity.get("genres") or [] if g.get("name")}))


# How many release groups get_album_tracks() tries with `fits`
TRACKLIST_GROUPS_TRIED = 5


def get_album_tracks(artist: str, album: str, ids: dict | None = None,
                     fits=None) -> TracklistDiscoveryResult | None:
    """The album's tracklist from its first official edition. `ids`: the
    album's stored external ids - a stored release group is taken as it is,
    no search -, the artist's stored origin ("artist_origin") and the script
    its songs are written in ("script", for the edition). `fits(result)`:
    whether a tracklist is ours (holds a song we have on the album) - then
    the release groups are tried in turn, every artist of the name's (the
    origin's first), and the first that fits is taken, else None. Raises when
    MusicBrainz can't be asked (asked again next time)."""
    group_id = (ids or {}).get("musicbrainz_release_group_id")
    origin = (ids or {}).get("artist_origin")
    if group_id:
        groups = [_mb_json(f"{MUSICBRAINZ_WS_ROOT}release-group/{group_id}", {"inc": "artist-credits genres"})]
    elif fits is None:
        groups = _album_groups(artist, album, origin)[:1]
    else:
        groups = _album_groups(artist, album, origin, every_artist=True)
        preferred = {g["id"] for g in _one_artists_groups(groups, artist, origin)}
        groups = sorted(groups, key=lambda g: g["id"] not in preferred)[:TRACKLIST_GROUPS_TRIED]
    if not groups:
        flog(f"[{MODULE_NAME}] no album '{album}' by '{artist}'")
        return None
    for group in groups:
        result = _group_tracklist(group, group_id or group["id"], album, artist, ids)
        if result is not None and (fits is None or fits(result)):
            return result
    if fits is not None:
        flog(f"[{MODULE_NAME}] none of {len(groups)} album(s) '{album}' by '{artist}' has the album's songs")
    return None


def _group_tracklist(group: dict, group_id: str, album: str, artist: str,
                     ids: dict | None) -> TracklistDiscoveryResult | None:
    """The tracklist of a release group's first official edition."""
    edition = _first_edition(group_id, group.get("title", album), (ids or {}).get("script"))
    if edition is None:
        flog(f"[{MODULE_NAME}] the album '{album}' by '{artist}' has no release")
        return None
    # Each recording's genres come in the same answer: what Genres would look up for them
    full = _mb_json(f"{MUSICBRAINZ_WS_ROOT}release/{edition['id']}", {"inc": "recordings artist-credits genres"})
    media = [medium for medium in full.get("media", [])
             if not any(word in (medium.get("format") or "").casefold() for word in _VIDEO_MEDIA_FORMATS)]
    tracks = []
    for medium in media:
        disc = _as_int(medium.get("position")) if len(media) > 1 else None
        for track in medium.get("tracks", []):
            title = track.get("title") or track.get("recording", {}).get("title")
            if title:
                tracks.append(AlbumTrack(title=title,
                                         track_number=_as_int(track.get("number")) or _as_int(track.get("position")),
                                         disc_number=disc,
                                         artist=_credit(track) or _credit(full) or None,
                                         genres=_picked_genres(track.get("recording", {}))))
    if not tracks:
        return None
    return TracklistDiscoveryResult(
        tracks=tracks, matched_album=group.get("title") or full.get("title"),
        matched_artist=_credit(group) or _credit(full) or None,
        year=_extract_year(group.get("first-release-date") or full.get("date")),
        album_type=_album_type({"release-group": group}),
        album_ids={"musicbrainz_release_group_id": group_id},
        genres=_picked_genres(group) or _picked_genres(full))
