"""
Albums as rows (migrations 0005-0008): songs.album stays the free-text
album name - the MusicDatabaseApp phone client reads it, so it's always kept
filled - and songs.album_id points at the matching `albums` row.

The two are kept in step here, in one place, by a `before_flush` listener
(register_album_sync(), installed on music_db_manager's session factory):
whenever a song is added, or its `album` text or primary artist changes,
flushing the session finds or creates its album row. No code path that
writes songs.album has to remember to do it itself.

Rules (also in docs/data-model.md):
- Album rows are matched by normalize(title) and the album artist. Album ids
  are stable - the phone keys its cover cache on them - so rows are never
  renumbered; merging two albums keeps one of the ids (merge_albums()).
- A title only one main artist uses -> that artist's album, created on
  first use.
- SINGLES_ALBUM ("Singles") isn't an album: each such song gets a one-song
  album of its own, type ALBUM_TYPE_SINGLE, titled like the song.
- A title several main artists use is left for the user (album_id NULL)
  unless there's already a compilation (artist NULL) with that title, or the
  song's own artist already has that album. Manage database -> "Resolve
  albums with several artists" (utils/ui/album_resolution_review.py) settles
  them; unresolved = album_id NULL, so it's resumable.
- An album no song points at any more is kept, not deleted (its cover and id
  survive a typo fix and back).
- An album's year follows its songs' (_follow_song_years()): set from the
  first song linked, and when a song's year is corrected and the album's year
  was that song's old year with no other song keeping it, the album takes the
  most common year of its songs (the earlier on a tie - a single out a year
  before the album mustn't pull it back). Not on a compilation, soundtrack or live album
  (by type, name or a live version on it): their songs are older by nature.
Raw-SQL artist merges bypass the listener and must call
reassign_artist_albums() instead.
"""

import os
import weakref
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from sqlalchemy import event, inspect, or_, select

from config.constants import (
    ALBUM_TYPE_ALBUM,
    ALBUM_TYPE_COMPILATION,
    ALBUM_TYPE_EP,
    ALBUM_TYPE_SOUNDTRACK,
    VERSION_LIVE,
    ALBUM_COVERS_DIRNAME,
    ALBUM_COVER_SOURCE_FILE,
    ALBUM_COVER_STATUS_FOUND,
    ALBUM_EXTERNAL_ID_COLUMNS,
    ALBUM_TYPE_SINGLE,
    SINGLES_ALBUM,
)
from settings import Settings
from utils.common.debug import mlog
from utils.common.normalizer import normalize
from utils.common.soundtrack_names import soundtrack_work
from utils.common.text_utils import is_blacklisted_album, looks_like_compilation, title_resembles
from utils.database.datatables import Album, AlbumCover, Artist, NameTransliteration, Song
from utils.database.transliterations import keep_transliterations_on_merge
from utils.common.artist_credits import split_synonyms

# Filename of the migration whose arrival triggers the one-off backfill of
# songs.album_id for the songs already in the database (see main.py)
ALBUM_ID_MIGRATION = "0006_song_album_id.sql"


def covers_dir() -> Path:
    """<database_dir>/covers - cover images, outside music.db and git."""
    return Path(str(Settings.database_dir)) / ALBUM_COVERS_DIRNAME


def cover_filename(album_id: int, source: str) -> str:
    """album_covers.path of a stored image: "<album_id>.jpg" for covers from
    the mp3 files, "<album_id>-<source>.jpg" for any other stored source."""
    return f"{album_id}.jpg" if source == ALBUM_COVER_SOURCE_FILE else f"{album_id}-{source}.jpg"


@lru_cache(maxsize=50_000)
def album_key(title: str | None) -> str:
    """What two album titles must share to be the same album."""
    text = (title or "").strip()
    return normalize(text) or text.lower()


def is_singles(album_text: str | None) -> bool:
    return (album_text or "").strip() == SINGLES_ALBUM


def _artist_key(obj):
    """The artist a Song (or Album) currently points at, including unflushed
    changes: the artist id, the Artist object while it has no id yet, or None
    (an album with no artist = various artists). Setting `artist_id` and
    setting `artist` both happen in this codebase; only the one that changed
    since the last flush is current."""
    state = inspect(obj)
    added = state.attrs.artist.history.added
    if added and added[0] is not None:
        return added[0].id if added[0].id is not None else added[0]
    if added and added[0] is None:
        return None
    if obj.artist_id is not None:
        return obj.artist_id
    if "artist" in state.dict and obj.artist is not None:
        return obj.artist.id if obj.artist.id is not None else obj.artist
    return None


def _set_album_artist(session, album: Album, key) -> None:
    """Always through the relationship: setting artist_id while `artist` is
    loaded would be undone by the flush."""
    if isinstance(key, int):
        # No autoflush: the backfill calls this thousands of times
        with session.no_autoflush:
            key = session.get(Artist, key)
    album.artist = key


def _attach(song: Song, album: Album) -> None:
    song.album_entry = album
    if album.year is None and song.year:
        album.year = song.year


def _most_common(values):
    values = [v for v in values if v]
    return Counter(values).most_common(1)[0][0] if values else None


class _AlbumIndex:
    """Non-single albums and not-yet-linked songs by album_key(), read once
    per flush (two light Core queries, not ORM loads of every album)."""

    def __init__(self, session):
        self.session = session
        self._albums = None
        self._pending = None

    def _load_albums(self):
        self._albums = defaultdict(list)
        rows = self.session.execute(
            select(Album.id, Album.title).where(
                or_(Album.type.is_(None), Album.type != ALBUM_TYPE_SINGLE)
            )
        )
        for album_id, title in rows:
            self._albums[album_key(title)].append(album_id)
        for obj in self.session.new:
            if isinstance(obj, Album) and obj.type != ALBUM_TYPE_SINGLE:
                self._albums[album_key(obj.title)].append(obj)

    def albums_for(self, key: str) -> list[Album]:
        if self._albums is None:
            self._load_albums()
        with self.session.no_autoflush:
            return [
                ref if isinstance(ref, Album) else self.session.get(Album, ref)
                for ref in self._albums.get(key, [])
            ]

    def album_of(self, key: str, artist_key) -> Album | None:
        return next((a for a in self.albums_for(key) if _artist_key(a) == artist_key), None)

    def add(self, key: str, album: Album) -> None:
        if self._albums is None:
            self._load_albums()
        if album not in self._albums[key]:
            self._albums[key].append(album)

    def pending_artists(self, key: str, exclude_ids: set) -> set:
        """Artist ids of songs (in the DB) titled `key` and still without an
        album - a multi-artist title waiting for the user."""
        if self._pending is None:
            self._pending = defaultdict(list)
            rows = self.session.execute(
                select(Song.id, Song.album, Song.artist_id).where(
                    Song.album_id.is_(None),
                    Song.album.isnot(None),
                    Song.album != "",
                    Song.album != SINGLES_ALBUM,
                )
            )
            for song_id, album, artist_id in rows:
                self._pending[album_key(album)].append((song_id, artist_id))
        return {artist_id for song_id, artist_id in self._pending.get(key, []) if song_id not in exclude_ids}


def _link_single(session, song: Song) -> None:
    """A "Singles" song gets its own one-song album, reused (and kept in step
    with the song) once it exists."""
    album = song.album_entry
    if album is None or album.type != ALBUM_TYPE_SINGLE:
        album = Album(type=ALBUM_TYPE_SINGLE)
        session.add(album)
        song.album_entry = album
    album.title = song.title
    album.title_latin = song.title_latin
    album.year = song.year
    if _artist_key(album) != _artist_key(song):
        _set_album_artist(session, album, _artist_key(song))


def _link_songs(session, songs: list[Song], index: _AlbumIndex) -> list[Song]:
    """Find or create the album row of each song from its `album` text.
    Returns the songs left without one: titles several main artists share."""
    left = []
    by_key = defaultdict(list)
    for song in songs:
        text = (song.album or "").strip()
        if not text:
            song.album_entry = None
        elif is_singles(text):
            _link_single(session, song)
        else:
            by_key[album_key(text)].append(song)

    for key, group in by_key.items():
        albums = index.albums_for(key)
        by_artist = {}
        for album in albums:
            by_artist.setdefault(_artist_key(album), album)
        remaining = []
        for song in group:
            # Its artist's own album before a compilation (give_own_album())
            album = by_artist.get(_artist_key(song)) or by_artist.get(None)
            if album is not None:
                _attach(song, album)
            else:
                remaining.append(song)
        if not remaining:
            continue

        group_ids = {s.id for s in group if s.id is not None}
        artists = {_artist_key(s) for s in remaining}
        # An album its songs have all left names nobody: it mustn't make the title look shared
        with session.no_autoflush:
            used_by = {_artist_key(a) for a in albums if a.songs}
        others = used_by | index.pending_artists(key, group_ids)
        if len(artists | others) == 1:
            album = Album(
                title=_most_common((s.album or "").strip() for s in remaining),
                year=_most_common(s.year for s in remaining),
            )
            session.add(album)
            _set_album_artist(session, album, artists.pop())
            index.add(key, album)
            for song in remaining:
                song.album_entry = album
        else:
            for song in remaining:
                song.album_entry = None
            left.extend(remaining)
    return left


def _keeps_current_album(song: Song, index: _AlbumIndex) -> bool:
    """True when the song's current album row still fits it. When only its
    artist changed (an artist split, a hand edit) and none of the album's
    other songs stays with the old artist, the album row moves to the new
    artist with it - same id, same cover. A soundtrack others stay on becomes
    a various artists one: crediting "GTA 2 OST" / "King 130.7" to Bula Matari
    took it off the "GTA 2 OST" album (2026-12-22)."""
    current = song.album_entry
    text = (song.album or "").strip()
    if current is None or not text or is_singles(text) or current.type == ALBUM_TYPE_SINGLE:
        return False
    if album_key(current.title) != album_key(text):
        return False
    old_artist, new_artist = _artist_key(current), _artist_key(song)
    if old_artist is None or old_artist == new_artist:
        return True
    if index.album_of(album_key(text), new_artist) is not None:
        return False
    if any(s is not song and _artist_key(s) == old_artist for s in current.songs):
        if current.type != ALBUM_TYPE_SOUNDTRACK and soundtrack_work(current.title) is None:
            return False
        current.type, new_artist = ALBUM_TYPE_SOUNDTRACK, None
    _set_album_artist(inspect(song).session, current, new_artist)
    return True


_ALBUM_ATTRS = ("album", "artist_id", "artist")
_SINGLE_ATTRS = ("title", "title_latin", "year")


def _changed(song: Song, attrs) -> bool:
    state = inspect(song)
    return any(state.attrs[a].history.has_changes() for a in attrs)


def _songs_may_be_older(album: Album) -> bool:
    """A compilation, soundtrack or live album (by its type, a compilation
    word or "live at..." in its name, a live version on it): its songs came
    out before it, so its year never follows theirs."""
    return (album.type in (ALBUM_TYPE_COMPILATION, ALBUM_TYPE_SOUNDTRACK) or _artist_key(album) is None
            or is_blacklisted_album(album.title)
            or any(s.version_kind == VERSION_LIVE for s in album.songs))


def _old_year(session, song: Song):
    """The year the song had before this flush. A song set after a commit
    expired it keeps no old value in its history: the database still has it."""
    old = inspect(song).attrs.year.history.deleted
    if old:
        return old[0]
    if song.id is None:
        return None
    return session.execute(select(Song.year).where(Song.id == song.id)).scalar()


def _follow_song_years(session, songs: list[Song]) -> None:
    """An album whose year was a song's - set from the first song linked
    (_attach(), fill_missing_albums) - follows that song's corrected year: a
    reissue's year fixed to the original's left the album with the wrong one
    (Deep Purple's "The Battle Rages On" stayed 1969 after "Anya" got 1993,
    54 rows fixed by hand 2026-12-19). Only when the album's year was the
    song's old one and no other song of it keeps that year - one that does,
    or a year none of its songs had (a tracklist's), isn't the song's. Then
    the most common year of its songs, the earlier on a tie (as a new album
    gets it - the earliest would let a single out a year before pull the
    album back, owner's choice); an empty one is filled the same way."""
    for song in songs:
        album = song.album_entry
        if album is None or album.type == ALBUM_TYPE_SINGLE:
            continue  # a single's row follows its song in _link_single()
        with session.no_autoflush:
            if album.year is not None and _old_year(session, song) != album.year:
                continue
            years = [s.year for s in album.songs if s.year]
            if album.year in years or not years or _songs_may_be_older(album):
                continue
            counts = Counter(years)
            album.year = min(counts, key=lambda y: (-counts[y], y))


def _before_flush(session, flush_context, instances) -> None:
    new_songs = [o for o in session.new if isinstance(o, Song)]
    dirty_songs = [o for o in session.dirty if isinstance(o, Song) and o not in session.deleted]
    changed = new_songs + [s for s in dirty_songs if _changed(s, _ALBUM_ATTRS)]
    for song in dirty_songs:
        if song not in changed and is_singles(song.album) and _changed(song, _SINGLE_ATTRS):
            changed.append(song)
    if changed:
        index = _AlbumIndex(session)
        to_link = [s for s in changed if not _keeps_current_album(s, index)]
        if to_link:
            _link_songs(session, to_link, index)

    _follow_song_years(session, [s for s in dirty_songs if _changed(s, ("year",))])


# Not event.contains(): see song_references._registered_factories
_registered_factories = weakref.WeakSet()


def register_album_sync(session_factory) -> None:
    """Keep songs.album_id in step with songs.album on every flush of
    sessions made by `session_factory` (a sessionmaker)."""
    if session_factory not in _registered_factories:
        event.listen(session_factory, "before_flush", _before_flush)
        _registered_factories.add(session_factory)


# --------------------
# Bulk linking (backfill) and the multi-artist titles left for the user
# --------------------

def link_unassigned_songs(session, report_linked: bool = False) -> list[Song] | int:
    """Link every song that has album text but no album row yet - the
    backfill after migration 0006, and safe to re-run (the multi-artist
    review runs it first: a title stays NULL after the other artists' songs
    leave it). Titles several main artists share are grouped before
    deciding, so no artist gets that album ahead of the others. Returns the
    songs left for the user, or with `report_linked` how many got an album.
    Caller commits."""
    songs = (
        session.query(Song)
        .filter(Song.album_id.is_(None), Song.album.isnot(None), Song.album != "")
        .all()
    )
    left = _link_songs(session, songs, _AlbumIndex(session))
    return len(songs) - len(left) if report_linked else left


def link_songs(session, songs: list[Song]) -> list[Song]:
    """link_unassigned_songs() for just these songs: the ones with album text
    and no album row get one, if their title has a single artist now. For a
    change that moves several songs of one album one at a time (an artist
    split): the album has two artists until the last one moves, which leaves
    the songs moved first without a row. Returns the songs still left.
    Caller commits."""
    session.flush()
    pending = [s for s in songs if s.album_id is None and (s.album or "").strip()]
    return _link_songs(session, pending, _AlbumIndex(session)) if pending else []


def give_own_album(session, song: Song, album_type: str | None, album_ids: dict) -> None:
    """An album row of its artist for a song just looked up, when MusicBrainz
    has its album as that artist's own (a studio album's or EP's release
    group: never a "Various Artists" sampler) but the title put it on a row
    with no artist, or on none as another artist has the title: R.E.M.'s
    "Green" shared a row with Robohands' and Hiroshi Yoshimura's and took the
    year 2018, Scorpions' "Crazy World" had none beside J Majik's
    (2026-12-25). Not from the row of that very release group, nor when a
    song on it shares an artist with this one (an album made together). No
    row is renumbered or emptied of its other songs. Caller commits.

    A Spotify album id (its fetchers pass over various artists' albums) is
    enough for a song on no row, when every row of the title is another
    artist's and none that very album: Coldplay's "Ghost Stories" beside Gary
    Numan's (2026-12-25). Not for a title like a compilation's or a
    soundtrack's, nor to take a song off a shared row. So is MusicBrainz's
    release group of a single, titled as the song: INNA's "UP" beside
    another artist's album "Up" (2026-12-27)."""
    from utils.database.song_artists import song_all_artists

    group, spotify = album_ids.get("musicbrainz_release_group_id"), album_ids.get("spotify_album_id")
    current, artist = song.album_entry, _artist_key(song)
    if artist is None or not (song.album or "").strip() or is_singles(song.album):
        return
    index = _AlbumIndex(session)
    if not (group and album_type in (ALBUM_TYPE_ALBUM, ALBUM_TYPE_EP)):
        single = group and title_resembles(song.title, song.album)
        ids = {group, spotify} - {None}
        if (not (spotify or single) or current is not None or album_type not in (ALBUM_TYPE_ALBUM, ALBUM_TYPE_EP, None)
                or looks_like_compilation(song.album) or soundtrack_work(song.album)
                or any(_artist_key(row) is None or ids & {row.musicbrainz_release_group_id, row.spotify_album_id}
                       for row in index.albums_for(album_key(song.album)))):
            return
    if current is not None:
        own = {a.id for a in song_all_artists(song)}
        if (_artist_key(current) is not None or current.musicbrainz_release_group_id == group
                or any(own & {a.id for a in song_all_artists(s)} for s in current.songs if s is not song)):
            return
    album = index.album_of(album_key(song.album), artist)
    if album is None:
        album = Album(title=song.album.strip())
        session.add(album)
        _set_album_artist(session, album, artist)
    song.album_entry = album


def run_album_backfill() -> None:
    """Startup hook (main.py), run once right after migration 0006 lands."""
    from utils.database.music_db_manager import get_music_session

    session = get_music_session()
    try:
        left = link_unassigned_songs(session)
        session.commit()
        albums = session.query(Album).count()
        titles = len({album_key(s.album) for s in left})
        mlog(f"music.db: {albums} album(s) linked to their songs")
        if left:
            print(
                f"{len(left)} song(s) on {titles} album title(s) shared by several artists were left "
                f"without an album - Manage database -> \"Resolve albums with several artists\"."
            )
    finally:
        session.close()


@dataclass
class AlbumTitleGroup:
    """Every song under one album title that several main artists share."""
    key: str
    title: str
    songs: list = field(default_factory=list)    # pending + already linked, by artist then title
    pending: list = field(default_factory=list)  # album_id NULL

    @property
    def artist_ids(self) -> set:
        return {s.artist_id for s in self.songs}


def find_unresolved_album_groups(session, songs: list[Song] | None = None) -> list[AlbumTitleGroup]:
    """Album titles with songs left without an album row, with every other
    song on a (non-single) album of the same title, sorted by title. `songs`
    narrows it to those songs' titles (an import passes the songs it added)."""
    pending = (
        session.query(Song)
        .filter(
            Song.album_id.is_(None),
            Song.album.isnot(None),
            Song.album != "",
            Song.album != SINGLES_ALBUM,
        )
        .all()
    )
    wanted = None if songs is None else {album_key(s.album) for s in songs if s.album}
    groups = {}
    for song in pending:
        key = album_key(song.album)
        if wanted is not None and key not in wanted:
            continue
        groups.setdefault(key, AlbumTitleGroup(key=key, title=song.album.strip())).pending.append(song)

    index = _AlbumIndex(session)
    for key, group in groups.items():
        linked = [s for album in index.albums_for(key) for s in album.songs]
        group.songs = sorted(group.pending + linked, key=lambda s: (s.artist.name.lower(), s.title.lower()))
        group.title = _most_common((s.album or "").strip() for s in group.songs) or group.title
    return sorted(groups.values(), key=lambda g: g.title.lower())


def assign_songs_to_album(session, songs: list[Song], title: str, artist: Artist | None,
                          album_type: str | None = None) -> Album:
    """Put `songs` on one album (artist None = various artists). Reuses an
    album row of that title and artist, else one of the rows these songs are
    on now that they fill completely (keeps its id and cover), else creates
    one. Albums the move empties are merged into it. Caller commits."""
    key = album_key(title)
    index = _AlbumIndex(session)
    target_artist = artist.id if artist is not None else None
    song_set = set(songs)
    current = {s.album_entry for s in songs if s.album_entry is not None
               and s.album_entry.type != ALBUM_TYPE_SINGLE and album_key(s.album_entry.title) == key}

    album = index.album_of(key, target_artist)
    if album is None:
        absorbed = [a for a in current if set(a.songs) <= song_set]
        absorbed.sort(key=lambda a: (not a.covers, a.id or 0))
        album = absorbed[0] if absorbed else None
    if album is None:
        album = Album(title=_most_common((s.album or "").strip() for s in songs) or title,
                      year=_most_common(s.year for s in songs))
        session.add(album)
    _set_album_artist(session, album, target_artist)
    if album_type is not None:
        album.type = album_type

    for song in songs:
        _attach(song, album)
    session.flush()
    for old in current:
        if old is not album and not session.query(Song.id).filter(Song.album_id == old.id).first():
            merge_albums(session, album, old)
    return album


def unify_album_titles(session, songs: list[Song], title: str, album_type: str | None = None) -> Album:
    """Put `songs`, on differently titled albums (one album under several
    spellings), on one album called `title` - of their artist, or various
    artists when they have several. The row with a cover, else the oldest, is
    kept and the others merged into it. Caller commits."""
    albums = {s.album_entry for s in songs if s.album_entry is not None and s.album_entry.type != ALBUM_TYPE_SINGLE}
    artists = {s.artist_id for s in songs}
    if albums:
        keep, *others = sorted(albums, key=lambda a: (not a.covers, a.id or 0))
    else:
        keep, others = Album(title=title, year=_most_common(s.year for s in songs)), []
        session.add(keep)
    for drop in others:
        merge_albums(session, keep, drop)
    keep.title = title
    _set_album_artist(session, keep, artists.pop() if len(artists) == 1 else None)
    if album_type is not None:
        keep.type = album_type
    # Row before text, so that the flush listener finds the song's album fits
    for song in songs:
        _attach(song, keep)
        song.album = title
    session.flush()
    return keep


def album_twin(session, album: Album, title: str) -> Album | None:
    """Another (non-single) album of the same artist already titled like
    `title` - renaming `album` to it makes them one album."""
    if album.type == ALBUM_TYPE_SINGLE:
        return None
    return next((a for a in _AlbumIndex(session).albums_for(album_key(title))
                 if a is not album and _artist_key(a) == _artist_key(album)), None)


def rename_album(session, album: Album, title: str) -> Album:
    """Give an album a new title, and its songs the same `album` text (the
    phone still reads songs.album). An album that becomes another album's
    twin (album_twin()) is merged with it - the one with a cover, else the
    older id, is kept. A one-song "Singles" album only changes its row: the
    listener retitles it after its song on the song's next edit. Returns the
    album kept. Caller commits."""
    title = title.strip()
    if album.type == ALBUM_TYPE_SINGLE:
        album.title = title
        return album
    twin = album_twin(session, album, title)
    if twin is not None:
        keep, drop = sorted((album, twin), key=lambda a: (not a.covers, a.id or 0))
        merge_albums(session, keep, drop)
        album = keep
    album.title = title
    for song in album.songs:
        song.album = title
    session.flush()
    return album


def clear_album_text(songs: list[Song]) -> None:
    """Drop the album name from `songs` (album text NULL); the flush listener
    then takes them off their album rows. Rows left empty are kept, like any
    album no song points at. Caller commits."""
    for song in songs:
        song.album = None


def clear_song_albums(songs: list[Song]) -> list[tuple]:
    """Take the songs off their album altogether - a wrongly stored album (a
    remix given its original's): the album text (clear_album_text(), the row
    follows at the flush) and the track / disc number, which only meant
    something on it. Returns (song, old album, old track, old disc) of each
    song that had any. merge_songs() fills an empty album from the dropped
    song, so a merge never clears one. Caller commits."""
    cleared = [(song, song.album, song.track_number, song.disc_number) for song in songs
               if song.album or song.track_number is not None or song.disc_number is not None]
    clear_album_text(songs)
    for song in songs:
        song.track_number = None
        song.disc_number = None
    return cleared


# --------------------
# Merging albums, artist merges
# --------------------

_PENDING_COVER_FILES = "album_cover_files_after_commit"


def _after_commit(session, src: Path, dst: Path | None) -> None:
    """Move `src` to `dst` (None: delete it) once `session` commits;
    forgotten on a rollback. Done before the commit, a failed or rolled-back
    merge left the rows pointing at files that were already gone."""
    if _PENDING_COVER_FILES not in session.info:
        session.info[_PENDING_COVER_FILES] = []
        event.listen(session, "after_commit", _apply_cover_files)
        event.listen(session, "after_rollback", _drop_cover_files)
    session.info[_PENDING_COVER_FILES].append((src, dst))


def _apply_cover_files(session) -> None:
    pending = session.info.get(_PENDING_COVER_FILES)
    if not pending:
        return
    todo = list(pending)
    pending.clear()
    for src, dst in todo:
        try:
            if not src.exists():
                continue
            if dst is None:
                src.unlink()
            else:
                os.replace(src, dst)
        except OSError as exc:
            # The rows are committed: raising would look like the commit failed
            print(f"Warning: album cover file {src} couldn't be {'deleted' if dst is None else 'renamed'}: {exc}")


def _drop_cover_files(session) -> None:
    session.info.get(_PENDING_COVER_FILES, []).clear()


def merge_albums(session, keep: Album, drop: Album) -> None:
    """Move everything of `drop` onto `keep` and delete `drop`: its songs,
    any cover source `keep` lacks (the image file is renamed to keep's id),
    and the Latin form, external ids and year `keep` doesn't have. Caller
    commits; the cover files are renamed / deleted only once that commit
    succeeds (a rollback leaves them as they were, matching the rows)."""
    for song in list(drop.songs):
        song.album_entry = keep
    for attr in ("title_latin", "year", *ALBUM_EXTERNAL_ID_COLUMNS):
        if getattr(keep, attr) is None and getattr(drop, attr) is not None:
            setattr(keep, attr, getattr(drop, attr))
    keep_transliterations_on_merge(session, keep, drop, "title")

    kept_sources = {c.source for c in keep.covers if c.status == ALBUM_COVER_STATUS_FOUND}
    session.flush()
    for cover in list(drop.covers):
        if cover.source not in kept_sources and cover.status == ALBUM_COVER_STATUS_FOUND:
            for stale in [c for c in keep.covers if c.source == cover.source]:
                keep.covers.remove(stale)
            path = cover.path
            if path:
                new_path = cover_filename(keep.id, cover.source)
                _after_commit(session, covers_dir() / path, covers_dir() / new_path)
                path = new_path
            keep.covers.append(AlbumCover(
                source=cover.source, url=cover.url, path=path, width=cover.width,
                height=cover.height, bytes=cover.bytes, status=cover.status,
                checked_at=cover.checked_at,
            ))
            kept_sources.add(cover.source)
        elif cover.path:
            _after_commit(session, covers_dir() / cover.path, None)
        drop.covers.remove(cover)
    session.flush()
    session.delete(drop)
    session.flush()


def delete_empty_album(session, album: Album) -> None:
    """Delete an album no song is on (ValueError otherwise), its cover files
    once the session commits. Caller commits."""
    if album.songs:
        raise ValueError(f"'{album.title}' still has songs")
    for cover in list(album.covers):
        if cover.path:
            _after_commit(session, covers_dir() / cover.path, None)
        album.covers.remove(cover)
    session.delete(album)
    session.flush()


def reassign_artist_albums(session, from_id: int, to_id: int) -> None:
    """Point `from_id`'s albums at `to_id` when merging two artists. Run it
    *after* songs.artist_id has been reassigned (raw SQL, which the flush
    listener never sees). An album `to_id` already has under the same title
    absorbs the other one (merge_albums())."""
    session.flush()
    theirs = session.query(Album).filter(Album.artist_id == to_id).all()
    by_key = {album_key(a.title): a for a in theirs if a.type != ALBUM_TYPE_SINGLE}
    for album in session.query(Album).filter(Album.artist_id == from_id).all():
        target = by_key.get(album_key(album.title)) if album.type != ALBUM_TYPE_SINGLE else None
        if target is not None:
            merge_albums(session, target, album)
        else:
            _set_album_artist(session, album, to_id)
            if album.type != ALBUM_TYPE_SINGLE:
                by_key[album_key(album.title)] = album
    session.flush()


def artist_has_album(artist_name: str, title: str) -> bool:
    """Does any song of the artist (by name, synonym or transliteration) already have `title`
    as its album text? Lets a blacklisted-looking title through for that
    artist only (text_utils.is_blacklisted_album()). Reads songs.album, not
    the albums table: a title several artists share has no row yet."""
    # Imported here: music_db_manager imports this module
    from utils.database.music_db_manager import get_music_session

    artist_norm, key = normalize(artist_name or ""), album_key(title)
    if not artist_norm or not key:
        return False
    with get_music_session() as session:
        artist_ids = [
            artist_id for artist_id, name, name_latin, synonyms
            in session.execute(select(Artist.id, Artist.name, Artist.name_latin, Artist.synonyms))
            if artist_norm in {normalize(n) for n in [name, name_latin, *split_synonyms(synonyms)] if n}
        ] + [
            artist_id for artist_id, value
            in session.execute(select(NameTransliteration.row_id, NameTransliteration.value)
                               .where(NameTransliteration.table_name == "artists"))
            if normalize(value) == artist_norm
        ]
        if not artist_ids:
            return False
        albums = session.scalars(select(Song.album).where(Song.artist_id.in_(artist_ids), Song.album.isnot(None)))
        return any(album_key(album) == key for album in albums)
