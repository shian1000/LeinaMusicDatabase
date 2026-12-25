"""An album's whole tracklist against music.db (migration 0029): which of its
tracks music.db has, on the album or not, and which it lacks. Manage database
-> "Fetch albums" (an artist and an album typed, or a whole album Leina Radio
asked for, inbox_album_requests.py) and "Fill incomplete albums" (every
album with fewer songs than its albums.total_tracks, a Run all step) look the
tracklist up (discoveries_manager.discover_album_tracks()), and the review
(utils/ui/album_tracks_review.py) shows this module's plan. Nothing here asks
or commits (ADR-0001).

A track is a song of music.db only on an exactly equal title key
(discoveries_manager.track_key(): feat. credits, junk and remaster brackets
dropped, a remix or live bracket kept), of the album's artist (its primary
credit), one of the song's titles (latin_names.song_titles(); a version's
only with its marker, "Dreams (Live)"). A full album recording is never one of its tracks.
A track credited to someone else entirely (a soundtrack's) is left out.
"""

from dataclasses import dataclass, field


from config.constants import ALBUM_EXTERNAL_ID_COLUMNS, ALBUM_TYPE_COMPILATION, LANGUAGE_UNKNOWN, SINGLES_ALBUM, SPELL_CHECKED_TRACKLIST_MODULE
from utils.common.artist_credits import split_synonyms
from utils.common.sanitize import SOURCE_TRACKLIST, sanitize_metadata
from utils.common.cover_names import title_with_cover
from utils.common.script_utils import main_script
from utils.common.song_entry import SongEntry
from utils.common.version_names import version_marker
from utils.database.albums import album_key, is_singles
from utils.database.datatables import Album, Song
from utils.database.latin_names import artist_match_synonyms, song_titles
from utils.database.song_kinds import is_full_album

# TrackPlan.state
ON_ALBUM = "on the album"  # the song is on it already (its number may still be filled in)
TO_ALBUM = "to the album"  # the artist's song without a real album: put on this one
ELSEWHERE = "on another album"  # the artist's song on another real album: left as it is
TO_ADD = "to add"  # music.db lacks it


@dataclass
class TrackPlan:
    track: object  # AlbumTrack
    state: str
    song: Song | None = None
    # A track to add of an album of covers: the one other artist music.db has
    # a song of its title by (covered_artist_guess())
    covered: str | None = None

    @property
    def number_changes(self) -> bool:
        """The song's stored place differs from the tracklist's (unknown counts as differing)."""
        return self.song is not None and self.track.track_number is not None and (
            self.song.track_number != self.track.track_number
            or self.song.disc_number != self.track.disc_number)


@dataclass(eq=False)
class AlbumPlan:
    artist_name: str
    album_title: str  # the stored album row's title, else the tracklist's
    match: object  # discoveries_manager.TracklistMatch
    album: Album | None = None
    tracks: list[TrackPlan] = field(default_factory=list)
    other_artists: list = field(default_factory=list)  # AlbumTracks credited to someone else

    def of_state(self, state: str) -> list[TrackPlan]:
        return [plan for plan in self.tracks if plan.state == state]

    @property
    def changes(self) -> list[TrackPlan]:
        """What the review offers: songs to put on the album, tracks to add, and
        songs on it whose place the tracklist gives otherwise."""
        return [plan for plan in self.tracks if plan.state in (TO_ALBUM, TO_ADD)
                or (plan.state == ON_ALBUM and plan.number_changes)]


def _song_keys(song: Song) -> set:
    """A version's titles only with its marker ("Dreams (Live)"): never the studio track.
    A cover also by its credit, as tracklists often write it ("Bóg (T.Love cover)")."""
    from utils.discoveries.discoveries_manager import track_key
    marker = version_marker(song)
    titles = [f"{title} {marker}" if marker else title for title in song_titles(song)]
    if song.covered_artist_id is not None or song.covered_title:
        titles.append(title_with_cover(song))
    return {key for key in map(track_key, titles) if key}


def _credits_artist(track, names: list[str]) -> bool:
    from utils.discoveries.discoveries_manager import _matched_artist_resembles
    return not track.artist or any(_matched_artist_resembles(name, track.artist) for name in names)


def find_album_row(session, artist, title: str) -> Album | None:
    """The artist's album row titled `title` (album_key()), if music.db has one."""
    if artist is None:
        return None
    key = album_key(title)
    return next((album for album in session.query(Album).filter(Album.artist_id == artist.id)
                 if album_key(album.title) == key), None)


def plan_album(session, artist, album_title: str, match, album: Album | None = None) -> AlbumPlan:
    """Each track of `match` (a TracklistMatch) against the songs of `artist`
    (an Artist, or None when music.db has no such artist: every track is to
    add). `album`: its row, found by title when not given."""
    from utils.discoveries.discoveries_manager import track_key
    album = album or find_album_row(session, artist, album_title)
    plan = AlbumPlan(artist.name if artist is not None else album_title, album.title if album else match.album,
                     match, album)
    if artist is None:
        plan.tracks = [TrackPlan(track, TO_ADD) for track in match.tracks]
        return plan
    plan.artist_name = artist.name
    names = [artist.name, *split_synonyms(artist_match_synonyms(artist))]
    songs = [song for song in session.query(Song).filter(Song.artist_id == artist.id) if not is_full_album(song)]
    by_key = {}
    # A song already on this album first, so a namesake elsewhere isn't taken for it
    for song in sorted(songs, key=lambda song: album is None or song.album_id != album.id):
        for key in _song_keys(song):
            by_key.setdefault(key, song)
    taken = set()
    for track in match.tracks:
        if not _credits_artist(track, names):
            plan.other_artists.append(track)
            continue
        song = by_key.get(track_key(track.title))
        if song is None or song.id in taken:
            plan.tracks.append(TrackPlan(track, TO_ADD))
            continue
        taken.add(song.id)
        if (album is not None and song.album_id == album.id) or album_key(song.album) == album_key(plan.album_title):
            state = ON_ALBUM
        elif not song.album or is_singles(song.album):
            state = TO_ALBUM
        else:
            state = ELSEWHERE
        plan.tracks.append(TrackPlan(track, state, song))
    stored = [item.song for item in plan.tracks if item.state == ON_ALBUM]
    if stored and all(song.covered_artist_id is not None or song.covered_title for song in stored):
        for item in plan.of_state(TO_ADD):
            item.covered = covered_artist_guess(session, item.track.title, artist)
    return plan


def covered_artist_guess(session, title: str, artist) -> str | None:
    """The artist whose song titled `title` (track_key(), a trailing "." left
    out) a track to add of an album of covers is likely a cover of - when
    exactly one other artist has such a song that isn't a cover itself:
    Frank Watkinson's "More you tube covers" ("Snuff", a cover of Slipknot)
    had "Fade into you." added as a song of his own (2026-12-19). None
    otherwise."""
    from sqlalchemy import func
    from utils.discoveries.discoveries_manager import track_key

    key = track_key(title)
    plain = (title or "").strip()
    wanted = {plain.lower(), plain.rstrip(". ").lower()} - {""}
    if not key or not wanted:
        return None
    found = {song.artist_id: song.artist.name
             for song in session.query(Song).filter(func.lower(Song.title).in_(wanted))
             if song.artist_id != getattr(artist, "id", None) and song.covered_artist_id is None
             and not song.covered_title and track_key(song.title) in (key, track_key(plain.rstrip(". ")))}
    return next(iter(found.values())) if len(found) == 1 else None


def save_track_genres(session, plan: AlbumPlan, pairs) -> int:
    """MusicBrainz's genres from the tracklist on the songs of `pairs`
    [(AlbumTrack, Song)] with none: the track's recording's, else the album's
    - what Fill missing data -> Genres would look up for them, at no request
    more. How many songs got one; the caller commits."""
    from utils.database.genres import known_genre_spellings, set_song_genre
    known = None
    saved = 0
    for track, song in pairs:
        genres = getattr(track, "genres", None) or getattr(plan.match, "genres", None)
        if song is None or song.genre or not genres:
            continue
        known = known if known is not None else known_genre_spellings(session)
        set_song_genre(session, song, ", ".join(genres), known)
        saved += 1
    return saved


def is_another_release(session, plan: AlbumPlan) -> bool:
    """Whether the tracklist holds none of the songs music.db has on the album:
    then it is another release found by the name - another artist's ("Hey -
    Hey": the Korean singer's), a live one or outtakes (Jeff Buckley's
    "Hallelujah": Glastonbury) - which added songs that aren't on ours (about
    10 of 39 such albums, 2026-12-04/05). The lookup passes it over for the
    next candidate (tracklist_fits()). An album with no song stored has
    nothing to check it by."""
    return (plan.album is not None and song_count(session, plan.album) > 0
            and not plan.of_state(ON_ALBUM))


def tracklist_fits(session, artist, album_title: str, album: Album | None = None):
    """discover_album_tracks()' `fits`: a tracklist is the album's when it
    holds a song music.db has on it (not is_another_release())."""
    return lambda match: not is_another_release(session, plan_album(session, artist, album_title, match, album))


def put_on_album(song: Song, album_title: str, track) -> None:
    """The song on the album at the track's place (the album row follows the
    text, albums.py's listener)."""
    if album_key(song.album) != album_key(album_title):
        song.album = album_title
    if track.track_number is not None:
        song.track_number = track.track_number
        song.disc_number = track.disc_number


def update_album_row(album: Album | None, match) -> None:
    """What the tracklist says about the album, into the row: its total
    (always - the latest lookup's), and the year, type and other sites' ids
    only where still empty - but a compilation always, over an "album" an
    earlier lookup gave it (is_compilation()), and the year of the row's own
    MusicBrainz release group always: its first-release-date, over a year
    the row got from a song (albums._attach() - a reissue's, 54 rows fixed
    by hand 2026-12-19)."""
    if album is None:
        return
    album.total_tracks = match.total_tracks
    if match.album_type and (album.type is None or match.album_type == ALBUM_TYPE_COMPILATION):
        album.type = match.album_type
    for column, value in match.album_ids.items():
        if column in ALBUM_EXTERNAL_ID_COLUMNS and getattr(album, column) is None:
            setattr(album, column, value)
    group = match.album_ids.get("musicbrainz_release_group_id")
    if match.year and (album.year is None or group and group == album.musicbrainz_release_group_id):
        album.year = match.year


def album_ids(album: Album | None, artist=None) -> dict:
    """The row's stored external ids, for discover_album_tracks(), its
    artist's (or `artist`'s) origin as "artist_origin" - MusicBrainz has
    several artists of some names, told apart by their country - and as
    "script" the writing system its songs' titles are in (the album's, else
    the artist's: script_utils.main_script()), for the edition written in it
    (KAZKA's "KARMA" came out in Latin and Cyrillic the same day)."""
    ids = {column: getattr(album, column) for column in ALBUM_EXTERNAL_ID_COLUMNS
           if album is not None and getattr(album, column)}
    artist = album.artist if album is not None and album.artist is not None else artist
    if artist is not None and artist.origin:
        ids["artist_origin"] = artist.origin
    songs = (album.songs if album is not None else []) or (artist.songs if artist is not None else [])
    if script := main_script(song.title for song in songs):
        ids["script"] = script
    return ids


def new_song_entry(plan: AlbumPlan, track, covered: str | None = None) -> SongEntry:
    """An import_engine metadata entry (run_import_batch()) for a track music.db
    lacks: its own credit when it names more than the album's artist (the
    import splits "A feat. B" off the title), the album and its year. Its
    title is cleaned like any other source's: "Bóg (T.Love cover)" is "Bóg", a
    cover of T.Love, which the import then finds stored as such. `covered`:
    the artist it is a cover of otherwise (TrackPlan.covered)."""
    entry = sanitize_metadata(SongEntry({
        "artist_name": plan.artist_name,
        "title": track.title,
        "feat_artists": [],
        "album": plan.album_title,
        "year": plan.match.year or (plan.album.year if plan.album else None),
        "language": LANGUAGE_UNKNOWN,
        "origin": None,
        "_label": f"{plan.artist_name} - {track.title} ({plan.album_title}, track {track.track_number or '?'})",
    }, source=SOURCE_TRACKLIST), SOURCE_TRACKLIST)
    if covered and not entry.covered_artist:
        entry["covered_artist"] = covered
    # Two artists named "Journey": the tracks are the one's whose album it is (2026-12-25)
    entry.artist_id = plan.album.artist_id if plan.album is not None else None
    entry.title_checked = plan.match.source == SPELL_CHECKED_TRACKLIST_MODULE
    return entry


def place_added_song(song: Song, plan: AlbumPlan, track) -> None:
    """An imported track's song (added or found by the import) on the album,
    unless it is on another real album already."""
    if song.album and not is_singles(song.album) and album_key(song.album) != album_key(plan.album_title):
        return
    put_on_album(song, plan.album_title, track)


# ==================== Fill incomplete albums ====================

def is_compilation(album: Album | None) -> bool:
    """A compilation's songs came out on other albums first, and a song has
    one album: filling one in would give its new songs the compilation for
    good ("O nic nie pytaj" got "The Best Of Yugopolis", not "Yugoton")."""
    return album is not None and album.type == ALBUM_TYPE_COMPILATION


def song_count(session, album: Album) -> int:
    return session.query(Song).filter(Song.album_id == album.id, Song.kind.is_(None)).count()


def incomplete_albums(session, skip=frozenset()) -> list[Album]:
    """Albums of one artist (not "Singles", not a single or a compilation)
    with fewer songs than their total, or no total yet - leaving out the ids
    of `skip` (looked up already) - the ones with most songs first: the
    owner's likelier favourites."""
    albums = [album for album in session.query(Album).filter(Album.artist_id.isnot(None))
              if album.id not in skip and album.title != SINGLES_ALBUM and not is_singles(album.title)
              and album.type != "single" and not is_compilation(album)]
    counted = [(album, song_count(session, album)) for album in albums]
    return [album for album, count in sorted(counted, key=lambda pair: (-pair[1], pair[0].id))
            if count and (album.total_tracks is None or count < album.total_tracks)]


