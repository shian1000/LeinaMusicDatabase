"""songs.version_kind / version_label / version_of (migration 0022): a song row
that is a version of another - a live recording, a remix, an acoustic take.
It stays a row of its own (own id, video, plays, album: two recordings are
never one), titled without the marker and shown with it
(version_names.title_with_version()): "Dziwny jest ten świat" (live, of #3994)
is "Dziwny jest ten świat (Live)". version_of points at the original when
music.db has it - always the original itself, never another version.

Reading a marker out of a title: utils/common/version_names.py. A new song
gets it when created (import_engine.create_song_entry(), like a full album's
marker); the songs stored before are offered in a list (find_versions(),
utils/ui/version_review.py). Matching keeps versions and originals apart
(song_kinds.songs_for_entry()). Merges move the versions over
(song_duplicates.merge_songs()), a deleted original leaves them without one
(song_references' flush listener).
"""
from dataclasses import dataclass

import re

from config.constants import VERSION_KINDS, VERSION_REMIX
from utils.common.normalizer import and_word_key, normalize
from utils.common.version_names import read_version, without_version_label
from utils.database.datatables import Song
from utils.database.song_kinds import looks_like_full_album, sure_version

# A mix, a megamix, a mixtape - not "remix"
_MIX_WORD_RE = re.compile(r"(?:^| )(?:mix|megamix|mixtape|minimix)(?: |$)")


@dataclass
class VersionProposal:
    """A stored song whose title says it's a version: `title` without the
    marker, `original` the song it's a version of when the artist has exactly
    one of that title. `certain`: a marker naming a clear kind (not just
    "version", song_kinds.sure_version())."""
    song: Song
    title: str
    kind: str
    label: str | None = None
    original: Song | None = None
    certain: bool = False


def original_of(session, song: Song, title: str) -> Song | None:
    """The one song of `song`'s artist titled `title` (normalized) that isn't a
    version, of the same kind and project, or None when there's none or more.
    "&" and the words for "and" count as one (and_word_key()): Michael
    Kiwanuka's "Love & Hate (Live In Session ...)" is a version of his "Love
    and Hate" (2026-12-17: version_of stayed NULL)."""
    keys = normalize(title), and_word_key(title)
    found = [s for s in session.query(Song).filter(Song.artist_id == song.artist_id, Song.id != song.id,
                                                   Song.version_kind.is_(None))
             if (normalize(s.title) == keys[0] or and_word_key(s.title) == keys[1])
             and s.kind == song.kind and s.project_id == song.project_id]
    return found[0] if len(found) == 1 else None


def find_versions(session, skip_ids=frozenset()) -> list[VersionProposal]:
    """The stored songs, not versions yet and not in `skip_ids` (looked at
    before), whose titles say they are one; by artist. Reads only."""
    proposals = []
    for song in session.query(Song).filter(Song.version_kind.is_(None)).order_by(Song.id):
        if song.id in skip_ids or (reading := read_version(song.title)) is None:
            continue
        proposals.append(VersionProposal(song, reading.title, reading.kind, reading.label,
                                         original_of(session, song, reading.title), sure_version(reading)))
    return sorted(proposals, key=lambda p: ((p.song.artist.name or "").lower(), p.title.lower()))


def find_file_versions(session, file_names: dict, skip_ids=frozenset()) -> list[VersionProposal]:
    """The stored songs, not in `skip_ids`, titled as no version although every
    library file of them (`file_names`: files_index.song_file_names()) surely
    names one kind: "KALEO - Backbone (LIVE at Breiðarmerkurjökull).mp3" was
    filed as the studio "Backbone" (2026-12-22, 23 such songs). Which is
    wrong, the row or the file's name, only the owner tells: never `certain`.
    Full albums and a project's songs aren't looked at. Reads only."""
    proposals = []
    songs = session.query(Song).filter(Song.version_kind.is_(None), Song.kind.is_(None), Song.project_id.is_(None))
    for song in songs.order_by(Song.id):
        names = file_names.get(song.id)
        if not names or song.id in skip_ids or read_version(song.title) is not None:
            continue
        readings = [read_version(name) for name in names]
        if any(r is None or not sure_version(r) for r in readings) or len({r.kind for r in readings}) > 1:
            continue
        # The marker is the title itself ("Linkin Park - Session") or said in the
        # names already ("[SD Remix] DuckTales")
        label, title = normalize(readings[0].label or ""), normalize(song.title)
        if label and (title in label or label in f"{normalize(song.artist.name)} {title}"):
            continue
        proposals.append(VersionProposal(song, song.title, readings[0].kind, readings[0].label,
                                         original_of(session, song, song.title)))
    return sorted(proposals, key=lambda p: ((p.song.artist.name or "").lower(), p.title.lower()))


def set_version(songs: list[Song], kind: str | None, label: str | None = None, original: Song | None = None) -> None:
    """Mark the songs as versions of `kind` (None: not a version - label and
    original go too), shown with `label` (None: the kind's own), of `original`
    (an original's version points at the original itself); a title still
    saying `label` loses it, or it would be shown twice. ValueError, with
    nothing changed, for an unknown kind or a song as its own original. The
    caller commits."""
    if kind is not None and kind not in VERSION_KINDS:
        raise ValueError(f"Unknown version kind '{kind}'")
    if original is not None and original.version_of is not None:
        original = original.original or original
    if original is not None and any(song.id == original.id for song in songs):
        raise ValueError(f"'{original.title}' can't be a version of itself")
    for song in songs:
        song.version_kind = kind
        song.version_label = (label or None) if kind else None
        if kind:
            song.title = without_version_label(song.title, label)
        song.version_of = original.id if kind and original is not None else None


def correct_version_kind(session, song: Song, kind: str | None) -> None:
    """The owner of a Leina Radio correction says which version the song is
    (None: not one). A version keeps its label and original; a new one's are
    read from its title, which loses the marker, and looked up among the
    artist's songs. The caller commits."""
    if kind is None or song.version_kind is not None:
        set_version([song], kind, song.version_label, song.original)
        return
    reading = read_version(song.title)
    title = reading.title if reading else song.title
    label = reading.label if reading and reading.kind == kind else None
    set_version([song], kind, label, original_of(session, song, title))
    song.title = title


def apply_version_proposal(session, proposal: VersionProposal) -> None:
    """Mark the song and cut the marker out of its title. The caller commits."""
    set_version([proposal.song], proposal.kind, proposal.label, proposal.original)
    proposal.song.title = proposal.title
    session.flush()


def names_a_mix(reading, duration_s: int | None) -> bool:
    """Is the "... Mix" marker `reading` read the name of a mix rather than a
    remix - the recording being as long as a full album or a mix
    (looks_like_full_album())? "Summer Paradise (Future Funk - Vaporwave -
    Electronic Mix)", 45 minutes, was stored "Summer Paradise", a remix
    (2026-11-22)."""
    return (reading.kind == VERSION_REMIX and looks_like_full_album(None, duration_s)
            and bool(_MIX_WORD_RE.search(normalize(reading.label or ""))))


def mark_new_song_version(session, song: Song, duration_s: int | None = None) -> None:
    """A song just created whose title says it's a version: marked, the marker
    cut, its original found among the artist's songs. Not a mix's name on a
    recording `duration_s` long (names_a_mix()): the title stays whole. The
    caller commits."""
    # A plain "version" is left to "Find versions": it may be the title itself
    if (reading := read_version(song.title)) is None or not sure_version(reading):
        return
    if names_a_mix(reading, duration_s):
        return
    set_version([song], reading.kind, reading.label, original_of(session, song, reading.title))
    song.title = reading.title


def link_new_versions(session, songs: list[Song]) -> None:
    """An import's end: its new versions (`songs`: all it added) without an
    original get theirs, when exactly one fits (original_of()). None was there
    when a remix was created before its original, or under a joined artist
    ("Major Lazer feat. Nyla & Fuse ODG") split only at the end (2026-12-25).
    The caller commits."""
    for song in songs:
        if song.version_kind and song.version_of is None:
            set_version([song], song.version_kind, song.version_label, original_of(session, song, song.title))


def versions_of(session, song: Song) -> list[Song]:
    """The original's versions (`song` being the original or one of them),
    the original first, `song` itself left out."""
    root = song.original or song if song.version_of else song
    rows = session.query(Song).filter(Song.version_of == root.id).order_by(Song.id).all()
    return [s for s in [root, *rows] if s.id != song.id]


def move_versions(session, from_song_id: int, to_song_id: int) -> None:
    """A merge: the versions of the dropped song become the kept one's (and the
    kept song, if it was one of them, stops being a version of itself). The
    caller commits."""
    for song in session.query(Song).filter(Song.version_of == from_song_id):
        song.version_of = None if song.id == to_song_id else to_song_id
    # The kept song took the dropped one's original, which was itself
    if (kept := session.get(Song, to_song_id)) is not None and kept.version_of == to_song_id:
        kept.version_of = None
