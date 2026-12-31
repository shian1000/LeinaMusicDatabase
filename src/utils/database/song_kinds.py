"""songs.kind (migration 0014): what kind of recording a song row is.

NULL is an ordinary song. SONG_KIND_FULL_ALBUM marks a row that is really a
whole album played through - its YouTube link is the full-album video, its
mp3 the whole album. It stays a song row because files.db, playlists, tags
and bad_youtube_videos all point at songs.id; only the label differs.

A full album is filed under the album it plays: marking one whose album is
unknown (or the "Singles" sentinel) sets its album to its own title (without
"(Full Album)"), and utils.database.albums links the album row from that text.

Matching a file / an imported entry to a song (import_engine) keeps the two
apart: an entry that doesn't look like a whole album (no marker in its title,
shorter than FULL_ALBUM_MIN_DURATION_S or of unknown length) never matches a
full album - a track "Migration" must not be taken for the album "Migration".
One that does look like it tries full albums first, then songs (a long file
may be a mix the owner keeps as a song).

Covers (songs.covered_artist_id / covered_title, or a title still saying
"cover") are kept apart the same way: an entry that is one matches only covers.
"""
import re

from config.constants import (
    FULL_ALBUM_MIN_DURATION_S,
    FULL_ALBUM_TITLE_MARKERS,
    SONG_KIND_FULL_ALBUM,
    SONG_KIND_LABELS,
    SONG_KINDS,
    VERSION_OTHER,
)
from utils.common.cover_names import read_cover
from utils.common.normalizer import normalize
from utils.common.version_names import ARRANGEMENT_WORDS, EFFECT_WORDS, OUTTAKE_WORDS, PLAIN_VERSION_WORDS, read_version, title_with_version
from utils.common.project_names import is_project_of
from utils.common.title_patterns import YEAR
from utils.database.albums import is_singles
from utils.database.datatables import Song
from utils.database.genres import is_known_genre


_PLAIN_VERSION_WORD_RE = re.compile(rf"(?:^| )(?:{PLAIN_VERSION_WORDS})(?: |$)")
_OWN_RECORDING_RE = re.compile(rf"(?:^| )(?:{ARRANGEMENT_WORDS}|{OUTTAKE_WORDS}|{EFFECT_WORDS})(?: |$)")
_NORMALIZED_MARKERS = sorted({normalize(m) for m in FULL_ALBUM_TITLE_MARKERS}, key=len, reverse=True)
# Raw-title forms, for cutting a marker out: longest first, so "full album
# stream" goes whole rather than leaving "stream"
_RAW_MARKERS = "|".join(re.escape(m) for m in sorted(FULL_ALBUM_TITLE_MARKERS, key=len, reverse=True))
_OPEN, _CLOSE = r"\(\[\{【（「", r"\)\]\}】）」"
_BRACKETED_MARKER = re.compile(
    rf"\s*[{_OPEN}][^{_CLOSE}]*?(?:{_RAW_MARKERS})[^{_CLOSE}]*[{_CLOSE}]", re.IGNORECASE)
_TRAILING_MARKER = re.compile(rf"\s*[-–—|:.,]*\s*(?:{_RAW_MARKERS})\b.*$", re.IGNORECASE)
_LEFTOVER_SEPARATORS = " -–—|:.,"


def is_full_album(song: Song) -> bool:
    return song.kind == SONG_KIND_FULL_ALBUM


def kind_label(song: Song) -> str:
    return SONG_KIND_LABELS.get(song.kind, song.kind)


def title_has_full_album_marker(title: str | None) -> bool:
    """Does the title say it's a whole album ("Migration (Full Album)",
    "Legenda - cały album")? Diacritics and case ignored; a marker glued to
    the next word still counts ("(Full AlbumEp)")."""
    key = normalize(title or "")
    return any(re.search(rf"(?:^| ){re.escape(m)}", key) for m in _NORMALIZED_MARKERS)


def strip_full_album_marker(title: str) -> str:
    """The title without its full-album words: "Migration (Full Album)." ->
    "Migration", "Legenda (1991) - cały album" -> "Legenda (1991)". The
    title itself when that would leave nothing."""
    stripped = _BRACKETED_MARKER.sub("", title)
    stripped = _TRAILING_MARKER.sub("", stripped)
    if stripped != title:
        stripped = stripped.strip().rstrip(_LEFTOVER_SEPARATORS).strip()
    return stripped or title


def looks_like_full_album(title: str | None, duration_s: int | None = None) -> bool:
    """An entry (a file, a video) that may be a whole album: a marker in its
    title, or at least FULL_ALBUM_MIN_DURATION_S long."""
    return title_has_full_album_marker(title) or (duration_s or 0) >= FULL_ALBUM_MIN_DURATION_S


def songs_for_entry(songs: list, title: str | None, duration_s: int | None = None,
                    project: str | None = None, cover: bool = False, full_album: bool = False) -> list:
    """The songs an entry may be matched to, in the order to try them: only
    those of its `project` (songs.project_id; None: of no project) - a Tiny
    Desk recording isn't the studio song of that title - and, for an entry that
    looks like a whole album, full albums (and rows whose own title says they
    are one) first, then the rest; otherwise every song but the full albums.
    Within a project a whole set is matched by its title alone. Versions
    (songs.version_kind) only for an entry whose title marks one - of that
    kind, the same marker first - and never for an entry that doesn't: "Boję
    się (Live)" isn't the studio "Boję się". A title stored with its marker
    still (not looked at by "Find versions" yet) counts as that version. A
    title with the marker run on, no bracket or dash ("Dancing Shoes KAMP!
    REMIX"), can't be cut by read_version(); it names the version whose title
    and marker together read so (a year between them left out), never the
    plain song it starts with - only one titled so whole comes first. A
    cover - `cover` (its credit moved out of the title: SongEntry.covered_artist)
    or a title still saying so - only among covers: "Oktobar 1864 - Nadji me
    (Band Cover)" isn't Oktobar 1864's "Nadji me" (a song request was settled
    as it, 2026-11-14); for any other entry covers come last. `full_album`:
    the entry is one whatever its title and length say (a song request the
    owner answered as a full album: "Feng Suave EP", 17 min, 2026-12-11), so
    only full albums: King Diamond's album "Voodoo", 62 min, was taken for
    its title track (2026-12-30)."""
    songs = [s for s in songs if is_project_of(s, project)]
    songs = _songs_of_version(songs, title)
    if cover or read_cover(None, title) is not None:
        songs = [s for s in songs if is_cover(s)]
    else:
        songs = [s for s in songs if not is_cover(s)] + [s for s in songs if is_cover(s)]
    if project:
        return songs
    if not full_album and not looks_like_full_album(title, duration_s):
        return [s for s in songs if not is_full_album(s)]
    albums = [s for s in songs if is_full_album(s) or title_has_full_album_marker(s.title)]
    return albums if full_album else albums + [s for s in songs if s not in albums]


def is_cover(song) -> bool:
    """Is the song marked a cover, or does its title still say it is one?"""
    return bool(getattr(song, "covered_artist_id", None) or getattr(song, "covered_title", None)
                or read_cover(None, song.title) is not None)


def _songs_of_version(songs: list, title: str | None) -> list:
    wanted = read_version(title)
    if wanted is None:
        key = normalize(title or "")
        plain = [s for s in songs if not getattr(s, "version_kind", None)]
        named = [s for s in songs if getattr(s, "version_kind", None) and key
                 and normalize(title_with_version(s)) in (key, _without_years(key))]
        # A title naming a version with its marker run on is that version,
        # never the plain song it starts with - a year between them too: "You'll
        # Never Find Another Love Like Mine 1976 Extended Meow Mix" (2026-12-18)
        return [s for s in plain if normalize(s.title or "") == key] + named if named else plain

    def version_of(song) -> tuple:
        if getattr(song, "version_kind", None):
            return song.version_kind, normalize(song.version_label or "")
        stored = read_version(song.title)
        return (stored.kind, normalize(stored.label or "")) if stored else (None, "")

    label = normalize(wanted.label or "")
    same_kind = [(song, version_of(song)) for song in songs]
    same_kind = [(song, version[1]) for song, version in same_kind if version[0] == wanted.kind]
    same_marker = [song for song, own in same_kind if own == label]
    if not sure_version(wanted):
        # A plain "version" may be anything ("Best Version Ever"): such a version
        # first, then every song that isn't one
        return same_marker + [s for s in songs if not getattr(s, "version_kind", None) and s not in same_marker]
    return same_marker + [song for song, own in same_kind if own != label]


_YEAR_WORD_RE = re.compile(rf"\b{YEAR}\b")


def _without_years(key: str) -> str:
    """A normalize()d request title without its years, which may stand
    between a title and its run-on version marker."""
    return " ".join(_YEAR_WORD_RE.sub(" ", key).split())


def sure_version(reading) -> bool:
    """Whether a version_names.VersionReading surely names another recording:
    every kind but a plain "version", which may be the title itself ("Best
    Version Ever") - unless it names a genre ("Disco Version", "wersja rock")
    or an arrangement ("Harp Arrangement", "T. Stirnos aranžuotė"), an
    outtake ("Outtake", "Rough Mix") or an effect ("8D Audio")."""
    if reading.kind != VERSION_OTHER or _OWN_RECORDING_RE.search(normalize(reading.label or "")):
        return True
    style = _PLAIN_VERSION_WORD_RE.sub(" ", normalize(reading.label or "")).strip()
    return bool(style) and is_known_genre(style)


def set_song_kind(songs: list[Song], kind: str | None, file_under_album: bool = True) -> list[Song]:
    """Set `kind` on the songs (None = an ordinary song). Returns the songs
    whose album text was filled in from their title - not with `file_under_album`
    False: a project's whole set ("Tiny Desk Concert") plays no album of that
    name, and every artist has one. The caller commits."""
    if kind is not None and kind not in SONG_KINDS:
        raise ValueError(f"Unknown song kind '{kind}'")
    filed = []
    for song in songs:
        song.kind = kind
        if file_under_album and kind == SONG_KIND_FULL_ALBUM and (not song.album or is_singles(song.album)):
            song.album = strip_full_album_marker(song.title)
            filed.append(song)
    return filed


def full_album_filter():
    """SQLAlchemy filter for full-album rows."""
    return Song.kind == SONG_KIND_FULL_ALBUM

