"""
Latin forms of names per transliteration method (music.db's
name_transliterations, migration 0027): "Океан Ельзи" -> uk-national "Okean
Elzy", uk-slavic "Okean Eľzy". Keyed by (table_name, row_id, column_name,
method): artists.name, albums.title and songs.title. App handoff:
docs/handoffs/name-transliterations-for-musicdatabaseapp.md.

The automatic rows (source "romanize") are worked out again by
refresh_transliterations() before every copy for Leina Radio
(sharing.share_databases()), the artists' also from Manage database ->
Resolve duplicates -> "Resolve duplicated additional names of artists":
romanize.py's system for the name, picked as for the Latin form suggestions
(latin_names._latin_args(): a song's own language, an artist's or album's
songs' most common one, then letters and origin), and for a Ukrainian name
also the owner's Slavic alphabet. A name romanize can't read whole (kanji the
dictionary lacks) or reads only by guessed vowels (Arabic) gets none. The
owner's rows (source "owner") are never touched. A rename drops the automatic
rows at once and a deletion all of them (the migration's triggers); a merge
first carries the owner's over (keep_transliterations_on_merge()).

name_latin / title_latin stay the owner's display forms. An artist's rows count
as more names: search and matching take them like synonyms
(latin_names.artist_match_synonyms()). Songs' and albums' are for Leina Radio
only: nothing here searches or matches by them.

Duplicate additional names: duplicate_synonyms() finds the artists.synonyms
entries that repeat the name, name_latin, a transliteration or an earlier
synonym - exactly (dropped without asking) or only after normalize() (the
owner ticks which go: it may be the only record of an official spelling).
"""

import unicodedata
from dataclasses import dataclass

from sqlalchemy.orm import selectinload

from config.constants import (
    TRANSLITERATION_METHODS,
    TRANSLITERATION_SOURCE_OWNER,
    TRANSLITERATION_SOURCE_ROMANIZE,
    TRANSLITERATION_UK_SLAVIC,
)
from utils.common.artist_credits import split_synonyms
from utils.common.debug import mlog
from utils.common.normalizer import composed, normalize
from utils.common.romanize import _only_latin_letters, latin_system, suggest_latin, ukrainian_slavic
from utils.database.datatables import Album, Artist, NameTransliteration, Song
from utils.database.latin_names import LATIN_COLUMNS, _latin_args, needs_latin_form

# How many artists / albums / songs refresh_transliterations() loads at once
_REFRESH_BATCH = 500


def worked_out_forms(name: str | None, language: str | None = None, origin: str | None = None,
                     context: str | None = None) -> dict:
    """{method: Latin form} romanize gives `name` - its system's, plus the
    Slavic alphabet for Ukrainian; {} for a Latin name or one it can't read
    (Arabic's vowels are a guess: none)."""
    system = latin_system(name, language, origin, context)
    if not system or system[0] not in TRANSLITERATION_METHODS:
        return {}
    forms = {TRANSLITERATION_METHODS[system[0]]: suggest_latin(name, language, origin, context)}
    if system[0] == "uk":
        slavic = " ".join(ukrainian_slavic(unicodedata.normalize("NFKC", name)).split())
        if slavic and _only_latin_letters(slavic):
            forms[TRANSLITERATION_UK_SLAVIC] = slavic
    return {method: composed(value) for method, value in forms.items()}


def refresh_transliterations(session, models=(Artist, Album, Song)) -> tuple[int, int, int]:
    """Bring the automatic rows of every artist's name and every album's and
    song's title up to date (`models`: only these): added, changed, removed
    (counts). Idempotent; the owner's rows stay, and a method the owner wrote
    gets no automatic row. Caller commits."""
    from utils.database.languages import artist_languages  # it imports latin_names, as this module does
    artist_counts = artist_languages(session) if Song in models else None
    wanted = {}  # all worked out before the first write, so the file isn't locked meanwhile
    for model in models:
        table, column = model.__tablename__, LATIN_COLUMNS[model][0]
        # The names alone first: most are Latin, their rows needn't be loaded
        ids = [row_id for row_id, name in session.query(model.id, getattr(model, column)).order_by(model.id)
               if needs_latin_form(name)]
        # What _latin_args() reads, in a few queries instead of some per name
        songs = [] if model is Song else [selectinload(model.songs)]
        by_artist = [] if model is Artist else [selectinload(model.artist).selectinload(Artist.songs)]
        for start in range(0, len(ids), _REFRESH_BATCH):
            batch = session.query(model).options(*songs, *by_artist).filter(model.id.in_(ids[start:start + _REFRESH_BATCH]))
            for obj in batch.all():
                for method, value in worked_out_forms(*_latin_args(obj, artist_counts)).items():
                    wanted[(table, obj.id, column, method)] = value

    columns = [(model.__tablename__, LATIN_COLUMNS[model][0]) for model in models]
    rows = {key: row for row in session.query(NameTransliteration)
            if (key := (row.table_name, row.row_id, row.column_name, row.method))[::2] in columns}
    added = changed = removed = 0
    for key, row in rows.items():
        if row.source == TRANSLITERATION_SOURCE_ROMANIZE and key not in wanted:
            session.delete(row)
            removed += 1
    for key, value in wanted.items():
        row = rows.get(key)
        if row is None:
            table, row_id, column, method = key
            session.add(NameTransliteration(table_name=table, row_id=row_id, column_name=column,
                                            method=method, value=value, source=TRANSLITERATION_SOURCE_ROMANIZE))
            added += 1
        elif row.source == TRANSLITERATION_SOURCE_ROMANIZE and row.value != value:
            row.value = value
            changed += 1
    session.flush()
    for obj in list(session.identity_map.values()):  # Artist.transliterations is view-only: loaded again
        if isinstance(obj, Artist):
            session.expire(obj, ["transliterations"])
    if added or changed or removed:
        mlog(f"Transliterations of names and titles: {added} added, {changed} changed, {removed} removed")
    return added, changed, removed


def keep_transliterations_on_merge(session, keep, drop, column: str = "name") -> None:
    """Merging two rows of one table: `drop`'s owner-written forms go to
    `keep` for the methods `keep` has no owner-written one of (its automatic
    one of that method goes); the rest go with `drop` (the delete trigger).
    Caller commits."""
    if session is None or keep.id is None or drop.id is None:
        return
    table = type(keep).__tablename__
    query = session.query(NameTransliteration).filter(NameTransliteration.table_name == table,
                                                      NameTransliteration.column_name == column)
    kept = {t.method: t for t in query.filter(NameTransliteration.row_id == keep.id)}
    for row in query.filter(NameTransliteration.row_id == drop.id,
                            NameTransliteration.source == TRANSLITERATION_SOURCE_OWNER).all():
        if row.method in kept and kept[row.method].source == TRANSLITERATION_SOURCE_OWNER:
            continue
        if row.method in kept:
            session.delete(kept[row.method])
            session.flush()
        row.row_id = keep.id
    session.flush()


# ==================== duplicate additional names ====================

@dataclass
class SynonymDuplicate:
    """One artists.synonyms entry that repeats another name of the artist."""
    artist: Artist
    synonym: str
    of: str  # what it repeats, as the list says it: "its name", "uk-slavic", ...
    exact: bool  # the same text (else equal only after normalize())
    other: str  # the name it repeats


def duplicate_synonyms(session) -> list[SynonymDuplicate]:
    """Every synonym of every artist that repeats its name, its name_latin,
    one of its transliterations or an earlier synonym of it - by artist name.
    Read-only."""
    found = []
    for artist in session.query(Artist).filter(Artist.synonyms.isnot(None)).order_by(Artist.name):
        names = [("its name", artist.name), ("its Latin form", artist.name_latin),
                 *((t.method, t.value) for t in artist.transliterations)]
        names = [(of, name) for of, name in names if name]
        for synonym in split_synonyms(artist.synonyms):
            same = next(((of, name) for of, name in names if name.strip() == synonym), None)
            alike = same or next(((of, name) for of, name in names
                                  if normalize(name) and normalize(name) == normalize(synonym)), None)
            if alike:
                found.append(SynonymDuplicate(artist, synonym, alike[0], same is not None, alike[1]))
            else:
                names.append(("another additional name", synonym))
    return found


def remove_synonyms(duplicates) -> int:
    """Drop these entries from their artists' synonyms (written as they are,
    not through set_artist_synonyms(), which would drop every near repeat
    the owner kept too). Returns how many went. Caller commits."""
    by_artist = {}
    for duplicate in duplicates:
        by_artist.setdefault(duplicate.artist.id, (duplicate.artist, []))[1].append(duplicate.synonym)
    removed = 0
    for artist, synonyms in by_artist.values():
        kept = split_synonyms(artist.synonyms)
        for synonym in synonyms:
            if synonym in kept:
                kept.remove(synonym)
                removed += 1
        artist.synonyms = ", ".join(kept) or None
    return removed
