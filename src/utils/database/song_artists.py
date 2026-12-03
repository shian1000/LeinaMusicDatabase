"""
Multi-artist songs: the primary artist lives in songs.artist_id, any extra
ones in additional_song_artists (role 'main' for "A x B", 'feat' for
"A feat. B"). Single-artist songs have no rows there at all.

Everything that needs "all artists of a song" or "songs by this artist,
collabs included" should go through here instead of reading
Song.additional_artist_links or the table directly.
"""

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import aliased, object_session

from config.constants import (
    ADDITIONAL_ARTIST_ROLE_FEAT,
    ADDITIONAL_ARTIST_ROLE_MAIN,
    ADDITIONAL_ARTIST_ROLES,
    DONE_CHECK_ARTIST,
    MULTI_ARTIST_FEAT_SEPARATOR,
    MULTI_ARTIST_MAIN_SEPARATOR,
)
from utils.database.datatables import AdditionalSongArtist, Artist, Song
from utils.database.latin_names import artist_match_synonyms, transliterated_artist_ids
from utils.database.transliterations import keep_transliterations_on_merge
from utils.common.artist_credits import split_synonyms
from utils.common.normalizer import normalize


def additional_artists(song: Song, role: str | None = None) -> list[Artist]:
    """The song's extra artists (optionally only one role), sorted by name -
    the table keeps no order, so this is what makes labels stable."""
    # getattr: song-like stand-ins (tests, plain namespaces) have no links
    links = getattr(song, "additional_artist_links", None) or []
    artists = [link.artist for link in links if role is None or link.role == role]
    return sorted(artists, key=lambda a: (a.name or "").lower())


def song_main_artists(song: Song) -> list[Artist]:
    """Primary artist first, then co-headliners."""
    return [song.artist, *additional_artists(song, ADDITIONAL_ARTIST_ROLE_MAIN)]


def song_feat_artists(song: Song) -> list[Artist]:
    return additional_artists(song, ADDITIONAL_ARTIST_ROLE_FEAT)


def song_all_artists(song: Song) -> list[Artist]:
    return [*song_main_artists(song), *song_feat_artists(song)]


def song_artist_label(song: Song) -> str:
    """Display/search string for a song's artists, e.g. "A x B feat. C".
    For a single-artist song this is exactly song.artist.name."""
    label = MULTI_ARTIST_MAIN_SEPARATOR.join(a.name for a in song_main_artists(song))
    feats = song_feat_artists(song)
    if feats:
        label += MULTI_ARTIST_FEAT_SEPARATOR + ", ".join(a.name for a in feats)
    return label


def song_artist_credits(song: Song) -> dict | None:
    """JSON-friendly credits for YouTube matching (score_result()'s
    main_artists/feat_artists, stored as-is in the playlist cache):
    {"main": [[name, synonyms], ...], "feat": [[name, synonyms], ...]}, or
    None for a single-artist song so it keeps the old matching path."""
    if not additional_artists(song):
        return None
    return {
        "main": [[a.name, artist_match_synonyms(a)] for a in song_main_artists(song)],
        "feat": [[a.name, artist_match_synonyms(a)] for a in song_feat_artists(song)],
    }


def song_main_artist_label(song: Song) -> str:
    """"A x B" - main artists only, no feat. What YouTube is queried with."""
    return MULTI_ARTIST_MAIN_SEPARATOR.join(a.name for a in song_main_artists(song))


def artist_name_or_synonym_contains(artist, word: str):
    """SQL filter: `artist`'s (an Artist or an aliased one) name, Latin form,
    synonyms or a transliteration of its name contain `word`. Searching "Okean
    Elzy" has to find "Океан Ельзи", whose transliterations (and synonyms)
    hold the Latin spelling, and "Kino" "Кино", whose name_latin is "Kino"."""
    return or_(
        func.lower(artist.name).contains(word.lower()),
        func.lower(func.coalesce(artist.name_latin, "")).contains(word.lower()),
        func.lower(func.coalesce(artist.synonyms, "")).contains(word.lower()),
        artist.id.in_(transliterated_artist_ids(lambda value: value.contains(word.lower()))),
    )


def additional_artist_name_contains(word: str):
    """SQL filter: song has an additional artist whose name or synonyms
    contain `word`. Uses an aliased Artist because song searches already join
    the primary Artist - an unaliased subquery would correlate to that outer
    row instead."""
    extra = aliased(Artist)
    return Song.id.in_(
        select(AdditionalSongArtist.song_id)
        .join(extra, extra.id == AdditionalSongArtist.artist_id)
        .where(artist_name_or_synonym_contains(extra, word))
    )


def song_has_artist_id(artist_id: int):
    """SQL filter: artist is the song's primary or one of its additional artists."""
    return or_(
        Song.artist_id == artist_id,
        Song.id.in_(
            select(AdditionalSongArtist.song_id).where(AdditionalSongArtist.artist_id == artist_id)
        ),
    )


def count_artist_songs(session, artist_id: int) -> int:
    """Songs credited to the artist in any way (primary or additional)."""
    return session.query(Song).filter(song_has_artist_id(artist_id)).count()


def merge_artist_synonyms(merge_to: Artist, merge_from: Artist) -> None:
    """Carry `merge_from`'s synonyms - and its own name, if it differs - over
    to `merge_to` when merging two artists, so a Latin spelling or a channel
    name isn't lost with the deleted row (Бумбокс lost "familyboombox,
    Bumboks" this way). Duplicates are dropped after normalize(). The Latin
    form (name_latin) is `merge_to`'s, else `merge_from`'s; a different one
    of `merge_from`'s becomes a synonym. So do the owner's transliterations
    (transliterations.keep_transliterations_on_merge()). Kept off Leina
    Radio's showcase when either was (showcase.py). Their songs and the kept
    artist are looked at again by every step (checks.db): merged songs may be
    duplicates now. Caller commits."""
    session = object_session(merge_to)
    keep_transliterations_on_merge(session, merge_to, merge_from)
    _forget_done_checks(session, merge_to, merge_from)
    if getattr(merge_from, "showcase_hidden", 0):
        merge_to.showcase_hidden = 1
    def split(value):
        return [s.strip() for s in (value or "").split(",") if s.strip()]

    from_latin = getattr(merge_from, "name_latin", None)
    if from_latin and not getattr(merge_to, "name_latin", None):
        merge_to.name_latin = from_latin
        from_latin = None
    target_key = normalize(merge_to.name)
    merged, seen = [], {target_key, normalize(getattr(merge_to, "name_latin", None) or "")}
    for name in split(merge_to.synonyms) + split(merge_from.synonyms) + [merge_from.name or "", from_latin or ""]:
        key = normalize(name)
        if key and key not in seen:
            seen.add(key)
            merged.append(name.strip())
    merge_to.synonyms = ", ".join(merged) or None


def _forget_done_checks(session, *artists) -> None:
    from utils.database.done_checks import forget
    ids = [getattr(artist, "id", None) for artist in artists]
    if session is None or None in ids:
        return
    forget(ids, DONE_CHECK_ARTIST, session=session)
    forget([song_id for (song_id,) in session.query(Song.id).filter(Song.artist_id.in_(ids))], session=session)


def set_artist_synonyms(artist: Artist, names) -> str | None:
    """Replace the artist's synonyms (artists.synonyms, the other names it
    goes by) with `names`, cleaned: each trimmed (a name holding a comma
    would read as two, so it's split - split_synonyms()), empty ones and
    repeats after normalize() dropped (the first spelling stays), and so is
    one equal to the artist's own name or its Latin form. Stored joined by
    ", ", none = NULL. Returns the old text. Caller commits.
    Every edit of the list goes through here - the editor, Artist actions'
    "Add synonym" / "Remove synonym"; merges use merge_artist_synonyms()."""
    old = artist.synonyms
    seen = {normalize(artist.name or ""), normalize(getattr(artist, "name_latin", None) or "")}
    kept = []
    for name in (part for value in names for part in split_synonyms(value)):
        key = normalize(name)
        if key and key not in seen:
            seen.add(key)
            kept.append(name)
    artist.synonyms = ", ".join(kept) or None
    return old


def reassign_additional_artist_links(session, from_id: int, to_id: int) -> None:
    """Point every additional_song_artists row of `from_id` at `to_id` when
    merging two artists. Run it *after* songs.artist_id has been reassigned:
    links that would collide with an existing (song, to_id) row, or that
    would list the song's own primary artist as an extra one, are dropped."""
    # Flush first so expiring the link collections below can't discard
    # pending ORM changes to them
    session.flush()
    params = {"from_id": from_id, "to_id": to_id}
    session.execute(
        text(
            "DELETE FROM additional_song_artists WHERE artist_id = :from_id AND ("
            " song_id IN (SELECT song_id FROM additional_song_artists WHERE artist_id = :to_id)"
            " OR song_id IN (SELECT id FROM songs WHERE artist_id = :to_id))"
        ),
        params,
    )
    session.execute(
        text("UPDATE additional_song_artists SET artist_id = :to_id WHERE artist_id = :from_id"),
        params,
    )
    # A song whose primary artist just became to_id may already list to_id as extra
    session.execute(
        text(
            "DELETE FROM additional_song_artists WHERE artist_id = :to_id"
            " AND song_id IN (SELECT id FROM songs WHERE artist_id = :to_id)"
        ),
        params,
    )
    # The covers of from_id are covers of to_id now; to_id's own songs can't be
    session.execute(text("UPDATE songs SET covered_artist_id = :to_id WHERE covered_artist_id = :from_id"), params)
    session.execute(text("UPDATE songs SET covered_artist_id = NULL WHERE covered_artist_id = :to_id AND artist_id = :to_id"),
                    {"to_id": to_id})
    # Raw SQL bypasses the ORM - drop cached link collections only. Not
    # expire_all(): callers loop over Artist objects they then delete by raw
    # SQL, and an expired deleted row raises on its next attribute access.
    for obj in list(session.identity_map.values()):
        if isinstance(obj, Song):
            session.expire(obj, ["additional_artist_links", "covered_artist_id", "covered_artist"])
        elif isinstance(obj, Artist):
            session.expire(obj, ["additional_song_links", "covered_songs"])


def _find_link(song: Song, artist: Artist) -> AdditionalSongArtist | None:
    for link in song.additional_artist_links:
        if link.artist is artist or (artist.id is not None and link.artist_id == artist.id):
            return link
    return None


def _check_role(role: str) -> None:
    if role not in ADDITIONAL_ARTIST_ROLES:
        raise ValueError(f"Unknown role '{role}', expected one of {ADDITIONAL_ARTIST_ROLES}")


def add_additional_artist(song: Song, artist: Artist, role: str) -> None:
    """Credit `artist` as an extra artist of `song`. Raises ValueError if it's
    already the primary artist, already linked, or the role is unknown.
    Caller commits."""
    _check_role(role)
    if song.artist is artist or (artist.id is not None and song.artist_id == artist.id):
        raise ValueError(f"'{artist.name}' is already the primary artist of this song")
    if _find_link(song, artist):
        raise ValueError(f"'{artist.name}' is already an additional artist of this song")
    song.additional_artist_links.append(AdditionalSongArtist(artist=artist, role=role))


def remove_additional_artist(song: Song, artist: Artist) -> None:
    """Drop `artist` from the song's extra artists (the Artist row itself
    stays). Raises ValueError if it isn't one. Caller commits."""
    link = _find_link(song, artist)
    if link is None:
        raise ValueError(f"'{artist.name}' is not an additional artist of this song")
    song.additional_artist_links.remove(link)


def set_additional_artist_role(song: Song, artist: Artist, role: str) -> None:
    """Switch an extra artist between 'main' and 'feat'. Caller commits."""
    _check_role(role)
    link = _find_link(song, artist)
    if link is None:
        raise ValueError(f"'{artist.name}' is not an additional artist of this song")
    link.role = role


def additional_artist_role(song: Song, artist: Artist) -> str | None:
    link = _find_link(song, artist)
    return link.role if link else None
