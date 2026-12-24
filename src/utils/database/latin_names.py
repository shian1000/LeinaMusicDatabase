"""
Latin forms of names written in another alphabet (migration 0011):
songs.title_latin, artists.name_latin, albums.title_latin - "Кино" ->
"Kino". The owner writes them (song editor, Manage database -> "Fill in
Latin forms", or a reviewed field correction from Leina Radio, which shows
them as "Кино (Kino)"). Free text, no scheme imposed; nothing is stored
without the owner accepting it. App handoff:
docs/handoffs/latin-names-for-musicdatabaseapp.md.

Search and matching count a Latin form as one more name: an artist's
name_latin as a synonym, and so are the transliterations of its name
(transliterations.py; artist_match_synonyms() for code that takes the
synonyms text), a song's title_latin as another title. A one-song "Singles"
album copies its song's form (albums._link_single()), so it's never asked
for separately.
"""

from collections import Counter
from dataclasses import dataclass

from config.constants import ALBUM_TYPE_SINGLE, LANGUAGE_UNKNOWN
from utils.common.normalizer import normalize
from utils.common.romanize import latin_basis, suggest_latin
from utils.common.script_utils import has_non_latin
from utils.common.version_names import title_with_version
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from utils.database.datatables import Album, Artist, NameTransliteration, Song
from utils.common.artist_credits import split_synonyms
from utils.database.other_titles import other_titles

# model -> (name column, Latin form column)
LATIN_COLUMNS = {
    Song: ("title", "title_latin"),
    Artist: ("name", "name_latin"),
    Album: ("title", "title_latin"),
}

ARTIST, ALBUM, SONG = "artist", "album", "song"


def clean_latin(value) -> str | None:
    """As stored: trimmed, empty = NULL."""
    if value is None:
        return None
    return str(value).strip() or None


def name_of(obj) -> str | None:
    return getattr(obj, LATIN_COLUMNS[type(obj)][0])


def latin_of(obj) -> str | None:
    return getattr(obj, LATIN_COLUMNS[type(obj)][1], None)


def set_latin_form(obj, value) -> str | None:
    """Store `value` (cleaned) as the Latin form of a Song / Artist / Album;
    returns what was there. Caller commits."""
    old = latin_of(obj)
    setattr(obj, LATIN_COLUMNS[type(obj)][1], clean_latin(value))
    return old


def needs_latin_form(name: str | None) -> bool:
    """The name has a letter outside the Latin script - the phone shows a
    Latin form only for those."""
    return has_non_latin(name)


def with_latin_synonym(synonyms: str | None, name_latin: str | None) -> str | None:
    """An artists.synonyms text with `name_latin` as its first entry (unless
    already there), for matching code that takes the synonyms text."""
    name_latin = clean_latin(name_latin)
    if not name_latin:
        return synonyms
    existing = split_synonyms(synonyms)
    if normalize(name_latin) in {normalize(s) for s in existing}:
        return synonyms
    return ", ".join([name_latin, *existing])


def artist_match_synonyms(artist) -> str | None:
    """The artist's synonyms plus its Latin form and the transliterations of
    its name (transliterations.py) - what matching (YouTube, fetchers,
    imports) should treat as its other names."""
    synonyms = with_latin_synonym(getattr(artist, "synonyms", None), getattr(artist, "name_latin", None))
    names, extra = split_synonyms(synonyms), []
    seen = {normalize(name) for name in names}
    for row in getattr(artist, "transliterations", None) or ():
        if row.value and normalize(row.value) not in seen:
            seen.add(normalize(row.value))
            extra.append(row.value)
    return ", ".join([*names, *extra]) if extra else synonyms


def artist_own_names(artist) -> list[str]:
    """The names `artist` is called by - its name, Latin form and the
    transliterations of its name - not its synonyms."""
    return [n for n in (artist.name, getattr(artist, "name_latin", None),
                        *(t.value for t in getattr(artist, "transliterations", None) or ())) if n]


def transliterated_artist_ids(value_filter):
    """SQL: the ids of artists a transliteration of whose name passes
    `value_filter(lowered value)` - `lambda v: v == "okean elzy"`."""
    return (select(NameTransliteration.row_id)
            .where(NameTransliteration.table_name == "artists", NameTransliteration.column_name == "name",
                   value_filter(func.lower(NameTransliteration.value))))


def artist_synonyms(artist) -> list[str]:
    """artist_match_synonyms() as a list of names."""
    return split_synonyms(artist_match_synonyms(artist))


def song_titles(song) -> list[str]:
    """The song's title, its Latin form if set, a version's title with its
    marker ("Boję się (Live)", version_names.title_with_version()) and its
    other titles (other_titles.py)."""
    marked = title_with_version(song) if getattr(song, "version_kind", None) else None
    return [t for t in (song.title, getattr(song, "title_latin", None), marked, *other_titles(song)) if t]


def keep_latin_on_merge(keep, drop) -> None:
    """Merging two rows of one kind: the kept row's Latin form, else the
    dropped one's. Caller commits."""
    if not latin_of(keep) and latin_of(drop):
        set_latin_form(keep, latin_of(drop))


# ==================== what's still missing ====================

@dataclass
class LatinCandidate:
    """One row whose name has non-Latin letters and no Latin form yet."""
    kind: str  # ARTIST / ALBUM / SONG
    row: object
    context: str  # who it's by, for the list
    suggestion: str | None  # suggest_latin()'s offer; None = the owner types it
    # romanize.latin_basis(): (system, what settled it) - or "artist_songs": the
    # language nearly all the artist's other songs have, the song having none
    basis: tuple[str, str] | None = None

    @property
    def name(self) -> str:
        return name_of(self.row)


def _common_language(songs) -> str | None:
    languages = Counter(s.language for s in songs if s.language and s.language != LANGUAGE_UNKNOWN)
    return languages.most_common(1)[0][0] if languages else None


# How many of the artist's names _artist_names() reads for their letters
_ARTIST_NAMES_READ = 200


def _artist_names(artist, skip=None) -> str | None:
    """The artist's name and its songs' titles, as one text: the letters of
    the artist's other names pick the Cyrillic system for a name whose own
    letters don't (romanize's `context`)."""
    if artist is None:
        return None
    titles = [song.title for song in artist.songs[:_ARTIST_NAMES_READ] if song is not skip and song.title]
    return " ".join([artist.name or "", *titles])


def _latin_args(obj, artist_counts: dict | None = None) -> tuple:
    """(name, language, origin, context) for suggest_latin() / latin_basis():
    a song's own language - with none, given `artist_counts` (languages.
    artist_languages()), the one nearly all its artist's other songs have
    (artist_main_language(), as Languages proposes it) -, an artist's or
    album's most common one, the artist's origin to pick the Cyrillic
    system, and its other names (_artist_names()), whose letters come before
    the origin."""
    if isinstance(obj, Song):
        language = obj.language
        if artist_counts is not None and language in (None, "", LANGUAGE_UNKNOWN):
            from utils.database.languages import artist_main_language  # it imports this module
            main = artist_main_language(artist_counts.get(obj.artist_id))
            language = main[0] if main else language
        return (obj.title, language, obj.artist.origin if obj.artist else None,
                _artist_names(obj.artist, skip=obj))
    if isinstance(obj, Artist):
        return obj.name, _common_language(obj.songs), obj.origin, _artist_names(obj)
    return (obj.title, _common_language(obj.songs), obj.artist.origin if obj.artist else None,
            _artist_names(obj.artist))


def suggest_latin_for(obj) -> str | None:
    """suggest_latin() for a Song / Artist / Album's name."""
    return suggest_latin(*_latin_args(obj))


def _candidate(kind: str, row, context: str, artist_counts: dict | None = None) -> LatinCandidate:
    args = _latin_args(row, artist_counts)
    basis = latin_basis(*args)
    # The language its artist's other songs have, not its own: settled by them
    # ("Монеточка - Заново", added without a language, 2026-12-03)
    if basis and basis[1] == "language" and args[1] != getattr(row, "language", args[1]):
        basis = (basis[0], "artist_songs")
    return LatinCandidate(kind, row, context, suggest_latin(*args), basis)


def missing_latin_forms(session, kinds=(ARTIST, ALBUM, SONG)) -> list[LatinCandidate]:
    """Rows with a non-Latin name and no Latin form, artists first, then
    albums, then songs, each by artist and name. Single albums are left out:
    they copy their song's form. Read-only."""
    found = []
    if ARTIST in kinds:
        for artist in session.query(Artist).filter(Artist.name_latin.is_(None)).order_by(Artist.name):
            if needs_latin_form(artist.name):
                found.append(_candidate(ARTIST, artist, f"{len(artist.songs)} song(s)"))
    if ALBUM in kinds:
        albums = (session.query(Album).options(joinedload(Album.artist))
                  .filter(Album.title_latin.is_(None))
                  .filter((Album.type.is_(None)) | (Album.type != ALBUM_TYPE_SINGLE))
                  .all())
        for album in sorted(albums, key=lambda a: ((a.artist.name if a.artist else "").lower(), a.title.lower())):
            if needs_latin_form(album.title) and album.songs:
                by = album.artist.name if album.artist else "various artists"
                found.append(_candidate(ALBUM, album, by))
    if SONG in kinds:
        from utils.database.languages import artist_languages  # it imports this module
        counts = artist_languages(session)
        songs = session.query(Song).join(Artist).filter(Song.title_latin.is_(None)).order_by(Artist.name, Song.title)
        for song in songs:
            if needs_latin_form(song.title):
                found.append(_candidate(SONG, song, song.artist.name, counts))
    return found
