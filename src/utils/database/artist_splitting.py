"""
Splitting a joined artist name ("Sw@da x Maxim", "A feat. B, C") into
separate artists linked through additional_song_artists - see
song_artists.py. Used by Manage database -> "Split joined artist names" and
at the end of every import (run_import_batch()), always behind one batch
review (utils/ui/artist_split_review.py), since a separator character alone
can't tell "Sw@da & Maxim" from "Simon & Garfunkel".
"""

import re
from dataclasses import dataclass

from config.constants import (
    ADDITIONAL_ARTIST_ROLE_FEAT,
    ADDITIONAL_ARTIST_ROLE_MAIN,
)
from utils.common.artist_credits import (
    JOINING_WORD_SEPARATOR,
    UPPERCASE_X_SEPARATOR,
    SplitProposal,
    propose_artist_split,
)
from utils.common.normalizer import normalize
from utils.database.albums import link_songs, reassign_artist_albums
from utils.database.datatables import Artist, Song
from utils.database.latin_names import artist_synonyms
from utils.database.showcase import inherit_showcase_flag
from utils.database.song_artists import add_additional_artist


# ---- finding and applying ---------------------------------------------------

def _artists_by_name(session) -> dict[str, Artist]:
    """normalized name/synonym -> artist; a real name beats a synonym, the
    lowest id wins a tie."""
    by_name, by_synonym = {}, {}
    for artist in session.query(Artist).order_by(Artist.id).all():
        by_name.setdefault(normalize(artist.name), artist)
        for syn in artist_synonyms(artist):
            by_synonym.setdefault(normalize(syn), artist)
    return {**by_synonym, **by_name}


@dataclass
class SplitCandidate:
    artist: Artist
    proposal: SplitProposal
    existing: dict[str, Artist]  # proposal name -> artist already in the DB
    song_count: int
    on_musicbrainz: bool = False  # every part an artist MusicBrainz knows, the whole name not
    # Parts found as an artist of a longer name ("Jala" -> "Jala Brat"), each
    # name -> whether that artist shares a song with another part already
    by_longer_name: dict = None
    # The parts that took the joined artist's place off Leina Radio's showcase
    # (apply_artist_split()), for the owner to be asked about
    showcase_inherited: list = None

    @property
    def preselected(self) -> bool:
        # Every part already being its own artist is as strong as "feat."/" x " -
        # one found by a longer name only when it shares a song with another part
        if self.proposal.confident or self.on_musicbrainz:
            return True
        return len(self.existing) == len(self.proposal.names) and all((self.by_longer_name or {}).values())


def _joined_parts(name: str) -> list[str] | None:
    """The parts of a name joined by "and" / "i" / ... (JOINING_WORD_SEPARATOR),
    None when there's no such word or a part looks like a band's own name
    ("Tom Petty and the Heartbreakers") or is too short, or all are the same
    ("Jack and Jack")."""
    if not JOINING_WORD_SEPARATOR.search(name or ""):
        return None
    parts = [p.strip() for p in JOINING_WORD_SEPARATOR.split(name) if p.strip()]
    if len(set(map(normalize, parts))) < 2 or any(p.lower().startswith(("the ", "his ", "her ")) or len(p) <= 2 for p in parts):
        return None
    return parts


def _whole_name_on_musicbrainz(name: str) -> bool | None:
    """artist_on_musicbrainz() of the name and of it with "&" for its joining
    word ("Simon and Garfunkel" is "Simon & Garfunkel" there): True when
    either is known."""
    from utils.common.musicbrainz_artists import artist_on_musicbrainz

    answers = [artist_on_musicbrainz(name), artist_on_musicbrainz(JOINING_WORD_SEPARATOR.sub(" & ", name))]
    return True if True in answers else None if None in answers else False


def _parts_on_musicbrainz(name: str) -> list[str] | None:
    """The parts of a name joined by "and" (_joined_parts()) when MusicBrainz
    knows each as an artist and not the whole name; None otherwise or when it
    can't be asked."""
    from utils.common.musicbrainz_artists import artist_on_musicbrainz

    parts = _joined_parts(name)
    if parts is None or _whole_name_on_musicbrainz(name) is not False:
        return None
    return parts if all(artist_on_musicbrainz(p) for p in parts) else None


def split_joined_feat_names(session, names: list[str]) -> list[str]:
    """A "ft." list's names (sanitize's feat_to_credits, which splits only
    at "&" and ",") with each name of two artists joined by "and" / "i" / ...
    as those artists: "VILLAIN ft. Madison Beer and Kim Petras" credits
    Madison Beer and Kim Petras (2026-11-26, it credited one artist "Madison
    Beer and Kim Petras"). Only when every part is an artist music.db has (by
    name or synonym) or, else, MusicBrainz knows (cached), and the whole name
    is neither - "Simon and Garfunkel", "Bajaga i Instruktori" stay whole. The
    rest as they are; the split review still sees the names kept whole."""
    by_name = None
    result = []
    for name in names:
        parts = _joined_parts(name)
        if parts is not None:
            by_name = _artists_by_name(session) if by_name is None else by_name
            if normalize(name) in by_name or normalize(JOINING_WORD_SEPARATOR.sub(" & ", name)) in by_name:
                parts = None
            elif all(normalize(p) in by_name for p in parts):
                parts = None if _whole_name_on_musicbrainz(name) else parts
            else:
                parts = _parts_on_musicbrainz(name)
        result += [p for p in parts or [name] if p not in result]
    return result


def _propose_split_on_existing_parts(
    artist: Artist, by_name: dict[str, Artist], separator: re.Pattern, require_all: bool
) -> SplitProposal | None:
    """A name joined by `separator`, as a split proposal only when its parts
    are already different artists in the DB - every part (`require_all`) or at
    least one. See UPPERCASE_X_SEPARATOR / JOINING_WORD_SEPARATOR."""
    if not separator.search(artist.name):
        return None
    proposal = propose_artist_split(separator.sub(" x ", artist.name))
    if proposal is None:
        return None
    # "Tom Petty and the Heartbreakers", "Louis Jordan and His Tympany Five" -
    # a band name; "Between the Buried and Me" - "Me" isn't the artist "Me"
    if any(n.lower().startswith(("the ", "his ", "her ")) or len(n) <= 2 for n in proposal.names):
        return None
    found = [by_name.get(normalize(n)) for n in proposal.names]
    if any(match is not None and match.id == artist.id for match in found):
        return None
    if not any(found) or (require_all and not all(found)):
        return None
    proposal.original = artist.name
    proposal.confident = False  # " x " was ours; the existing parts decide
    return proposal


def _propose_split(artist: Artist, by_name: dict[str, Artist]) -> SplitProposal | None:
    """The split of a joined name by its text and the artists in the DB.
    "X & the Y" / "X, The Y" is a band's name ("The Mamas & the Papas",
    "Tyler, The Creator") unless both are artists already ("John Legend &
    The Roots")."""
    proposal = propose_artist_split(artist.name)
    if (proposal and not proposal.feat and len(proposal.main) == 2 and proposal.main[1].lower().startswith("the ")
            and not all(normalize(n) in by_name for n in proposal.main)):
        return None
    return (proposal
            or _propose_split_on_existing_parts(artist, by_name, UPPERCASE_X_SEPARATOR, require_all=True)
            or _propose_split_on_existing_parts(artist, by_name, JOINING_WORD_SEPARATOR, require_all=False))


def find_split_candidates(session, artists: list[Artist] | None = None, skip=frozenset(),
                          not_joined: list | None = None) -> list[SplitCandidate]:
    """Joined-looking artists (all of them, or just `artists`), minus the ids
    of `skip` (looked at already) and anything without songs to move; the
    artists no split is proposed for go to `not_joined`. For `artists` (an
    import's new ones) a name joined by "and" whose parts aren't in music.db
    is asked of MusicBrainz too (cached): every part an artist there, the
    whole name not, is proposed pre-ticked - never for the whole database,
    one lookup per name."""
    by_name = _artists_by_name(session)
    pool = artists if artists is not None else session.query(Artist).order_by(Artist.name).all()

    candidates = []
    for artist in pool:
        if artist.id in skip:
            continue
        proposal = _propose_split(artist, by_name)
        on_musicbrainz = False
        if proposal is None and artists is not None and (parts := _parts_on_musicbrainz(artist.name)):
            proposal, on_musicbrainz = SplitProposal(artist.name, parts, [], False), True
        if proposal is None:
            if not_joined is not None:
                not_joined.append(artist)
            continue
        song_count = len(artist.songs) + len(artist.additional_song_links)
        if not song_count:
            continue
        existing = {
            n: by_name[normalize(n)]
            for n in proposal.names
            if normalize(n) in by_name and by_name[normalize(n)].id != artist.id
        }
        longer = {}
        for name in proposal.names:
            if name not in existing:
                found = _artist_by_longer_name(name, by_name, artist, [a for a in existing.values()])
                if found is not None:
                    existing[name], longer[name] = found
        candidates.append(SplitCandidate(artist, proposal, existing, song_count, on_musicbrainz, longer))
    return candidates


def artist_of_joined_synonym(session, name: str | None, by_name: dict | None = None) -> Artist | None:
    """The artist `name` is only a synonym of, though it reads as a credit of
    that artist and others, each an artist of the database by that very name:
    "Fisz & Emade & Tworzywo Sztuczne" is Fisz's synonym, but a new song so
    credited is all three's (2026-12-26: stored as Fisz's alone). None for a
    duo's synonym that is an artist's other name (the artist is no part of it)
    and for a singer's band ("Nick Cave & The Bad Seeds")."""
    proposal = propose_artist_split(name) if name else None
    if proposal is None or proposal.feat or any(n.lower().startswith("the ") for n in proposal.main):
        return None
    by_name = _artists_by_name(session) if by_name is None else by_name
    parts = [by_name.get(normalize(n)) for n in proposal.main]
    if any(a is None or normalize(a.name) != normalize(n) for a, n in zip(parts, proposal.main)):
        return None
    return next((a for a in parts if normalize(name) in map(normalize, artist_synonyms(a))), None)


def proposed_split_of_new_name(session, name: str) -> SplitCandidate | None:
    """The split find_split_candidates() would propose for an import's new
    artist called `name`, before the artist is made (a song request the
    automatic pass would add: "Gloria Estefan, Miami Sound Machine" became one
    artist, the unattended split review ticking nothing, 2026-12-09); None
    when it wouldn't propose one. Asks MusicBrainz as it does (cached).
    The candidate has no artist row and counts the one song to be added."""
    by_name = _artists_by_name(session) if session is not None else {}
    known = by_name.get(normalize(name))
    if known is not None and known is not artist_of_joined_synonym(session, name, by_name):
        return None  # an artist already: the import adds no new one
    joined = Artist(name=name)  # never added to the session
    proposal = _propose_split(joined, by_name)
    on_musicbrainz = False
    if proposal is None and (parts := _parts_on_musicbrainz(name)):
        proposal, on_musicbrainz = SplitProposal(name, parts, [], False), True
    if proposal is None:
        return None
    existing = {n: by_name[normalize(n)] for n in proposal.names if normalize(n) in by_name}
    return SplitCandidate(joined, proposal, existing, 1, on_musicbrainz, {})


def looks_like_one_band(candidate: SplitCandidate) -> bool | None:
    """Whether a proposed split's name is likelier one act's own name than
    several artists: not "feat." / " x ", a part a single word or a "the
    ..." ("Hall & Oates", "Sonny & Cher", "Kool & the Gang", "Earth, Wind &
    Fire"), and MusicBrainz knowing an artist called exactly the whole name.
    Parts of several words each ("Gloria Estefan, Miami Sound Machine") are
    several artists whatever MusicBrainz says - its "Gloria Estefan & Miami
    Sound Machine" normalizes the same. None when MusicBrainz couldn't be
    asked."""
    from utils.common.musicbrainz_artists import artist_on_musicbrainz

    proposal = candidate.proposal
    if proposal.confident or not any(" " not in n.strip() or n.lower().startswith("the ") for n in proposal.names):
        return False
    return artist_on_musicbrainz(proposal.original)


def _shares_a_song(a: Artist, b: Artist) -> bool:
    """Whether some song credits both artists (main or additional)."""
    from utils.database.song_artists import song_all_artists
    songs = [*a.songs, *(link.song for link in a.additional_song_links)]
    return any(any(other.id == b.id for other in song_all_artists(song)) for song in songs)


def _artist_by_longer_name(name: str, by_name: dict, joined: Artist, others: list) -> tuple | None:
    """(artist, shares a song with another part) for a split part no artist
    is named exactly: the one artist whose Latin form is it, or the one whose
    name starts with it as whole words and that shares a song with another
    part (`others`): "Jala" -> "Jala Brat" of "Buba Corelli & Jala"
    (2026-12-02: a new "Jala" was made). Without the shared song a longer
    name is another artist: Paul McCartney's "Wings" became "Wings of Desire"
    (2026-12-25). None otherwise or for a short part."""
    key = normalize(name)
    if len(key) < 3:
        return None
    artists = {a.id: a for a in by_name.values() if a.id != joined.id}.values()
    found = [a for a in artists if normalize(getattr(a, "name_latin", None) or "") == key]
    latin = bool(found)
    if not found:
        # Not another joined name: "Bass Astral" isn't "Bass Astral x Mrozu"
        found = [a for a in artists if normalize(a.name).startswith(key + " ") and propose_artist_split(a.name) is None]
    sharing = [a for a in found if any(_shares_a_song(a, other) for other in others)]
    if len(found) == 1 and latin:
        return found[0], bool(sharing)
    return (sharing[0], True) if len(sharing) == 1 else None


def _add_quietly(song: Song, artist: Artist, role: str) -> None:
    try:
        add_additional_artist(song, artist, role)
    except ValueError:
        pass  # already the primary or already linked - nothing to add


def apply_artist_split(session, candidate: SplitCandidate, created: dict[str, Artist] | None = None) -> list[Artist]:
    """Move every song of the joined artist onto its parts: first main name
    becomes songs.artist_id, the rest additional_song_artists rows. Parts
    reuse an existing artist when there is one (see find_split_candidates),
    otherwise get created with the joined artist's origin. The joined artist
    row is deleted once nothing references it. Returns the artists the songs
    now point to; those not kept off Leina Radio's showcase take the joined
    artist's flag (`candidate.showcase_inherited`). Caller commits.

    Pass the same `created` dict (normalized name -> Artist) to every call
    of one batch: two joined names sharing a new part ("Bass Astral x A",
    "Bass Astral x B") must end up with one "Bass Astral", not two."""
    if created is None:
        created = {}
    joined, proposal = candidate.artist, candidate.proposal

    def resolve(name: str) -> Artist:
        if name in candidate.existing:
            return candidate.existing[name]
        key = normalize(name)
        if key not in created:
            created[key] = Artist(name=name, origin=joined.origin)
            session.add(created[key])
        return created[key]

    primary, *co_mains = [resolve(n) for n in proposal.main]
    feats = [resolve(n) for n in proposal.feat]
    session.flush()

    moved = list(joined.songs)
    for song in moved:
        song.artist = primary
        for a in co_mains:
            _add_quietly(song, a, ADDITIONAL_ARTIST_ROLE_MAIN)
        for a in feats:
            _add_quietly(song, a, ADDITIONAL_ARTIST_ROLE_FEAT)

    # The joined artist credited as an extra on someone else's song: replace
    # it with its parts, guests staying guests
    for link in list(joined.additional_song_links):
        song, role = link.song, link.role
        song.additional_artist_links.remove(link)
        for a in [primary, *co_mains]:
            _add_quietly(song, a, role)
        for a in feats:
            _add_quietly(song, a, ADDITIONAL_ARTIST_ROLE_FEAT)

    candidate.showcase_inherited = inherit_showcase_flag(joined, [primary, *co_mains, *feats])
    session.flush()
    if not joined.songs and not joined.additional_song_links:
        # Album rows it still owns go to the first part, like every artist
        # removal (artist_reassignment.remove_unused_artist()): deleted with
        # them, their artist_id would be NULL - a compilation
        reassign_artist_albums(session, joined.id, primary.id)
        session.delete(joined)
    session.flush()
    # Songs sharing an album move one by one; the first ones lost their album
    # row while it still had the joined artist's songs too
    link_songs(session, moved)
    return [primary, *co_mains, *feats]
