"""Albums (utils/database/albums.py): songs.album_id following songs.album on
every flush, the post-migration backfill, the multi-artist resolver's
helpers, album/artist merges, and the migration files themselves.
In-memory SQLite, no mocking of SQL."""

import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert, text
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from config.constants import ALBUM_TYPE_COMPILATION, ALBUM_TYPE_SINGLE, ALBUM_TYPE_SOUNDTRACK, SINGLES_ALBUM
from utils.database import albums as al
from utils.database.datatables import Album, AlbumCover, Artist, Base, Song


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    al.register_album_sync(factory)
    return factory


@pytest.fixture
def session(session_factory):
    s = session_factory()
    yield s
    s.close()


@pytest.fixture
def covers(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "covers_dir", lambda: tmp_path)
    return tmp_path


def _artists(session, *names):
    artists = [Artist(name=n) for n in names]
    session.add_all(artists)
    session.flush()
    return artists


def _song(session, title, artist, album=None, year=None):
    song = Song(title=title, artist=artist, album=album, year=year)
    session.add(song)
    session.flush()
    return song


def _album_count(session):
    return session.query(Album).count()


# ---- keeping album_id in step with album ----------------------------------

def test_songs_of_one_artist_share_one_album(session):
    (a,) = _artists(session, "Madonna")
    s1 = _song(session, "Frozen", a, "Ray of Light", 1998)
    s2 = _song(session, "Nothing Really Matters", a, "Ray Of Light")

    assert s1.album_entry is s2.album_entry
    album = s1.album_entry
    assert (album.title, album.artist_id, album.year, album.type) == ("Ray of Light", a.id, 1998, None)


def test_new_song_set_by_artist_id_finds_album(session):
    (a,) = _artists(session, "Hey")
    s1 = _song(session, "Karma", a, "Karma")
    s2 = Song(title="Moja i Twoja Nadzieja", artist_id=a.id, album="Karma")
    session.add(s2)
    session.commit()
    assert s2.album_id == s1.album_id


def test_singles_get_one_album_each_titled_like_the_song(session):
    (a,) = _artists(session, "Fletcher")
    s1 = _song(session, "Serial Heartbreaker", a, SINGLES_ALBUM, 2019)
    s2 = _song(session, "Undrunk", a, SINGLES_ALBUM)

    assert s1.album_id != s2.album_id
    assert (s1.album_entry.title, s1.album_entry.type, s1.album_entry.year) == (
        "Serial Heartbreaker", ALBUM_TYPE_SINGLE, 2019)
    assert s1.album == SINGLES_ALBUM

    s1.title = "Serial Heartbreaker (Live)"
    session.flush()
    assert s1.album_entry.title == "Serial Heartbreaker (Live)"
    assert _album_count(session) == 2


def test_no_album_text_means_no_album(session):
    (a,) = _artists(session, "A")
    song = _song(session, "x", a)
    assert song.album_id is None
    song.album = "Debut"
    session.flush()
    assert song.album_entry.title == "Debut"
    song.album = ""
    session.flush()
    assert song.album_id is None


def test_editing_album_text_moves_song_and_keeps_old_album(session):
    (a,) = _artists(session, "A")
    song = _song(session, "x", a, "First")
    first_id = song.album_id
    song.album = "Second"
    session.flush()
    assert song.album_entry.title == "Second"
    # Kept (id and cover stay) for a later edit back
    assert session.get(Album, first_id) is not None
    song.album = "first"
    session.flush()
    assert song.album_id == first_id


def test_title_shared_by_several_artists_is_left_for_the_user(session):
    a, b = _artists(session, "A", "B")
    s1 = _song(session, "x", a, "Greatest Hits")
    s2 = _song(session, "y", b, "Greatest Hits")
    assert s1.album_id is not None  # first one in, nobody else had the title
    assert s2.album_id is None


def test_song_joins_compilation_with_that_title(session):
    a, b = _artists(session, "A", "B")
    comp = Album(title="Cyberpunk: Edgerunners OST", type=ALBUM_TYPE_COMPILATION)
    session.add(comp)
    session.flush()
    song = _song(session, "x", b, "Cyberpunk Edgerunners OST")
    assert song.album_entry is comp


def test_song_joins_its_own_artists_album_even_when_others_share_the_title(session):
    a, b = _artists(session, "A", "B")
    album_a = Album(title="Hits", artist=a)
    album_b = Album(title="Hits", artist=b)
    session.add_all([album_a, album_b])
    session.flush()
    song = _song(session, "x", b, "Hits")
    assert song.album_entry is album_b


def test_artist_change_moves_album_row_when_all_its_songs_move(session):
    joined, a = _artists(session, "A feat. B", "A")
    s1 = _song(session, "x", joined, "Debut")
    s2 = _song(session, "y", joined, "Debut")
    album_id = s1.album_id

    s1.artist = a
    s2.artist = a
    session.flush()
    assert s1.album_id == s2.album_id == album_id
    assert session.get(Album, album_id).artist_id == a.id


def test_artist_change_of_one_song_leaves_shared_album(session):
    a, b = _artists(session, "A", "B")
    s1 = _song(session, "x", a, "Debut")
    s2 = _song(session, "y", a, "Debut")
    album_id = s1.album_id
    s2.artist_id = b.id
    session.flush()
    assert s1.album_id == album_id
    assert session.get(Album, album_id).artist_id == a.id
    assert s2.album_id is None  # "Debut" now has two artists


def test_a_soundtracks_song_credited_to_its_performer_stays_on_the_album(session):
    game, band = _artists(session, "GTA 2 OST", "Bula Matari")
    s1 = _song(session, "Credits track", game, "GTA 2 OST")
    s2 = _song(session, "King 130.7", game, "GTA 2 OST")
    s2.artist_id = band.id
    session.flush()
    assert s1.album_id == s2.album_id is not None
    assert s1.album_entry.artist_id is None and s1.album_entry.type == ALBUM_TYPE_SOUNDTRACK


def test_singles_follow_artist_change(session):
    a, b = _artists(session, "A", "B")
    song = _song(session, "x", a, SINGLES_ALBUM)
    album_id = song.album_id
    song.artist_id = b.id
    session.flush()
    assert song.album_id == album_id
    assert session.get(Album, album_id).artist_id == b.id


def test_new_artist_and_song_in_one_flush(session):
    artist = Artist(name="New")
    s1 = Song(title="x", artist=artist, album="Debut")
    s2 = Song(title="y", artist=artist, album="Debut")
    session.add_all([s1, s2])
    session.commit()
    assert s1.album_id == s2.album_id is not None
    assert s1.album_entry.artist_id == artist.id


# ---- the album's year following its songs' ------------------------------------

def _album_of(session, title, years, artist="Deep Purple", album="The Battle Rages On", **kwargs):
    (a,) = _artists(session, artist)
    songs = [_song(session, f"{title} {i}", a, album, year) for i, year in enumerate(years)]
    for song in songs:
        for key, value in kwargs.items():
            setattr(song, key, value)
    session.commit()
    return songs, songs[0].album_entry


def test_a_corrected_song_year_corrects_the_year_the_album_took_from_it(session):
    # The real case: "Anya" 1969 (a reissue's) gave the album 1969, then got 1993
    (anya, *rest), album = _album_of(session, "Song", [1969, 1993, 1993])
    assert album.year == 1969
    session.expire_all()  # set after a commit, as the menus do: no old value in the history

    anya.year = 1993
    session.commit()

    assert album.year == 1993


def test_the_album_takes_its_songs_most_common_year_the_earlier_on_a_tie(session):
    (first, *rest), album = _album_of(session, "Song", [1969, 1992, 1993, 1993])

    first.year = 1995  # a single out the year before doesn't pull it back
    session.commit()
    assert album.year == 1993

    (first, *rest), album = _album_of(session, "Other", [1969, 1994, 1993], album="Purpendicular")
    first.year = 1995
    session.commit()
    assert album.year == 1993


def test_a_year_another_song_keeps_or_one_no_song_had_stays(session):
    (s1, s2, s3), album = _album_of(session, "Song", [1969, 1969, 1993])
    s1.year = 1993
    session.commit()
    assert album.year == 1969  # s2 still has it: one fix at a time, the last one moves it

    album.year = 1990  # a tracklist's year, none of the songs'
    session.commit()
    s2.year = 1993
    s3.year = 1994
    session.commit()
    assert album.year == 1990


def test_every_song_corrected_in_one_flush_moves_the_album(session):
    songs, album = _album_of(session, "Song", [1969, 1969])
    for song in songs:
        song.year = 1993
    session.commit()

    assert album.year == 1993


@pytest.mark.parametrize("album_title, album_type, version_kind", [
    ("The Battle Rages On", ALBUM_TYPE_COMPILATION, None),
    ("The Battle Rages On", "soundtrack", None),
    ("Greatest Hits", None, None),
    ("Live in Japan", None, None),
    ("Made in Japan", None, "live"),
])
def test_songs_older_than_the_album_never_pull_its_year_back(session, album_title, album_type, version_kind):
    (s1, s2), album = _album_of(session, "Song", [1972, 1968], album=album_title, version_kind=version_kind)
    album.type = album_type
    session.commit()
    assert album.year == 1972

    s1.year = 1970
    session.commit()

    assert album.year == 1972


def test_a_song_year_never_touches_another_album_or_a_single(session):
    (a,) = _artists(session, "Hey")
    single = _song(session, "Teksański", a, SINGLES_ALBUM, 1994)
    song = _song(session, "Moja i Twoja Nadzieja", a, None, 1995)
    session.commit()

    song.year = 1996
    single.year = 1993
    session.commit()

    assert single.album_entry.year == 1993
    assert song.album_entry is None


# ---- backfill ---------------------------------------------------------------

def _raw_song(session, title, artist, album, year=None):
    """A song as it was before migration 0006: album text, no album_id."""
    song_id = session.execute(
        insert(Song.__table__).values(title=title, artist_id=artist.id, album=album, year=year)
    ).inserted_primary_key[0]
    return session.get(Song, song_id)


def test_backfill_groups_titles_before_deciding(session):
    a, b = _artists(session, "A", "B")
    songs = [
        _raw_song(session, "1", a, "Solo", 2001),
        _raw_song(session, "2", a, "solo", 2001),
        _raw_song(session, "3", a, "Solo", 2002),
        _raw_song(session, "4", a, "Shared"),
        _raw_song(session, "5", b, "Shared"),
        _raw_song(session, "6", b, SINGLES_ALBUM),
    ]
    assert all(s.album_id is None for s in songs)

    left = al.link_unassigned_songs(session)
    session.commit()

    assert sorted(s.title for s in left) == ["4", "5"]
    assert songs[0].album_id == songs[1].album_id == songs[2].album_id
    assert songs[0].album_entry.year == 2001
    assert songs[3].album_id is None and songs[4].album_id is None
    assert songs[5].album_entry.type == ALBUM_TYPE_SINGLE
    # Re-running changes nothing
    assert len(al.link_unassigned_songs(session)) == 2
    assert _album_count(session) == 2


def test_find_unresolved_album_groups_lists_pending_and_linked_songs(session):
    a, b = _artists(session, "A", "B")
    linked = _song(session, "x", a, "Hits")
    pending = _song(session, "y", b, "Hits")
    _song(session, "z", a, "Other")

    groups = al.find_unresolved_album_groups(session)
    assert [g.title for g in groups] == ["Hits"]
    assert groups[0].pending == [pending]
    assert groups[0].songs == [linked, pending]
    assert [g.key for g in al.find_unresolved_album_groups(session, [linked])] == ["hits"]
    assert al.find_unresolved_album_groups(session, []) == []


# ---- resolver ---------------------------------------------------------------

def test_compilation_reuses_the_existing_album_row(session):
    a, b = _artists(session, "A", "B")
    s1 = _song(session, "x", a, "OST")
    s2 = _song(session, "y", b, "OST")
    album_id = s1.album_id

    album = al.assign_songs_to_album(session, [s1, s2], "OST", None, ALBUM_TYPE_COMPILATION)
    session.commit()
    assert album.id == album_id
    assert (album.artist_id, album.type) == (None, ALBUM_TYPE_COMPILATION)
    assert s2.album_id == album_id
    assert al.find_unresolved_album_groups(session) == []
    # Later songs of that title join the compilation
    (c,) = _artists(session, "C")
    assert _song(session, "z", c, "OST").album_id == album_id


def test_separate_albums_per_artist(session):
    a, b = _artists(session, "A", "B")
    s1 = _song(session, "x", a, "Hits")
    s2 = _song(session, "y", b, "Hits")
    first = al.assign_songs_to_album(session, [s1], "Hits", a)
    second = al.assign_songs_to_album(session, [s2], "Hits", b)
    session.commit()
    assert first.id == s1.album_id and second.id == s2.album_id and first.id != second.id
    assert second.artist_id == b.id


def test_merging_albums_keeps_one_id_and_moves_cover(session, covers):
    a, b = _artists(session, "A", "B")
    s1 = _song(session, "x", a, "OST")
    keep = al.assign_songs_to_album(session, [s1], "OST", a)
    s2 = _song(session, "y", b, "OST")
    drop = al.assign_songs_to_album(session, [s2], "OST", b)
    drop.covers.append(AlbumCover(source="file", path=f"{drop.id}.jpg", status="found"))
    session.commit()
    (covers / f"{drop.id}.jpg").write_bytes(b"jpeg")
    drop_id, keep_id = drop.id, keep.id

    al.merge_albums(session, keep, drop)
    session.commit()
    assert session.get(Album, drop_id) is None
    assert s2.album_id == keep_id
    assert [(c.source, c.path) for c in keep.covers] == [("file", f"{keep_id}.jpg")]
    assert (covers / f"{keep_id}.jpg").read_bytes() == b"jpeg"
    assert not (covers / f"{drop_id}.jpg").exists()


def test_rolled_back_album_merge_leaves_the_cover_files(session, covers):
    # DB-10: the cover file was renamed / deleted before the caller's commit;
    # after a rollback the rows still named files that were gone
    a, b = _artists(session, "A", "B")
    keep = al.assign_songs_to_album(session, [_song(session, "x", a, "OST")], "OST", a)
    drop = al.assign_songs_to_album(session, [_song(session, "y", b, "OST")], "OST", b)
    keep.covers.append(AlbumCover(source="file", path=f"{keep.id}.jpg", status="found"))
    drop.covers.append(AlbumCover(source="file", path=f"{drop.id}.jpg", status="found"))
    drop.covers.append(AlbumCover(source="itunes", path=f"{drop.id}_itunes.jpg", status="found"))
    session.commit()
    files = {name: covers / name for name in (f"{keep.id}.jpg", f"{drop.id}.jpg", f"{drop.id}_itunes.jpg")}
    for path in files.values():
        path.write_bytes(b"jpeg")
    drop_id = drop.id

    al.merge_albums(session, keep, drop)
    assert all(path.exists() for path in files.values())  # nothing touched before the commit
    session.rollback()
    assert all(path.exists() for path in files.values())
    assert {c.path for c in session.get(Album, drop_id).covers} == {f"{drop_id}.jpg", f"{drop_id}_itunes.jpg"}

    # Merged again and committed: now the files follow
    al.merge_albums(session, keep, session.get(Album, drop_id))
    session.commit()
    assert not files[f"{drop_id}.jpg"].exists()  # keep had a "file" cover: drop's is deleted
    assert {c.path for c in keep.covers} == {f"{keep.id}.jpg", al.cover_filename(keep.id, "itunes")}
    assert (covers / al.cover_filename(keep.id, "itunes")).exists()


def test_artist_merge_reassigns_and_merges_albums(session):
    a, dup = _artists(session, "Akute", "akuteofficial")
    s1 = _song(session, "x", a, "Debut")
    s2 = _song(session, "y", dup, "debut")
    s3 = _song(session, "z", dup, "Second")
    s2_old_album = s2.album_id
    assert s2_old_album is None  # two artists shared "Debut"
    session.commit()

    session.execute(text("UPDATE songs SET artist_id = :a WHERE artist_id = :d"), {"a": a.id, "d": dup.id})
    al.reassign_artist_albums(session, dup.id, a.id)
    session.commit()

    assert s3.album_entry.artist_id == a.id
    assert session.query(Album).filter(Album.artist_id == dup.id).count() == 0
    # Its "Debut" was never linked; the backfill can link it now
    session.expire_all()
    assert al.link_unassigned_songs(session) == []
    session.commit()
    assert session.get(Song, s2.id).album_id == session.get(Song, s1.id).album_id


# ---- migrations ---------------------------------------------------------------

def test_new_migrations_apply_to_a_pre_album_schema():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE artists (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, origin VARCHAR, synonyms VARCHAR);"
        "CREATE TABLE songs (id INTEGER PRIMARY KEY, title VARCHAR NOT NULL, album VARCHAR, year INTEGER,"
        " language VARCHAR, artist_id INTEGER NOT NULL, nostalgic INTEGER, melancholic INTEGER, party INTEGER,"
        " youtube_video_id VARCHAR, spotify_url VARCHAR);"
    )
    for name in ("0005_albums.sql", "0006_song_album_id.sql", "0007_song_track_position.sql", "0008_album_covers.sql"):
        conn.executescript((repo_root / "migrations" / "music" / name).read_text())
    song_columns = {row[1] for row in conn.execute("PRAGMA table_info(songs)")}
    assert {"album", "album_id", "track_number", "disc_number"} <= song_columns
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"albums", "album_covers"} <= tables


# ---- the resolver menu (utils/ui/album_resolution_review.py) ----------------

class _Answer:
    def __init__(self, value):
        self.value = value

    def ask(self):
        return self.value


def test_review_settles_titles_and_is_resumable(session, monkeypatch):
    from utils.ui import album_resolution_review as review

    a, b = _artists(session, "A", "B")
    ost = [_song(session, "x", a, "OST"), _song(session, "y", b, "OST")]
    hits = [_song(session, "p", a, "Hits"), _song(session, "q", b, "Hits")]
    later = [_song(session, "m", a, "Zzz"), _song(session, "n", b, "Zzz")]
    session.commit()

    answers = iter([review._PER_ARTIST, review._SOUNDTRACK, review._STOP])
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(review.questionary, "select", lambda *args, **kwargs: _Answer(next(answers)))

    assert review.review_multi_artist_albums() == 2
    assert hits[0].album_id != hits[1].album_id and hits[1].album_entry.artist_id == b.id
    assert ost[0].album_id == ost[1].album_id and ost[0].album_entry.type == "soundtrack"
    # Stopped before "Zzz": still waiting for next time
    assert [g.title for g in al.find_unresolved_album_groups(session)] == ["Zzz"]
    assert later[1].album_id is None


def test_review_delete_clears_album_text_of_every_artist(session, monkeypatch):
    from utils.ui import album_resolution_review as review

    a, b = _artists(session, "A", "B")
    linked = _song(session, "x", a, "OST")
    session.commit()
    album_id = linked.album_id
    pending = _song(session, "y", b, "OST")
    session.commit()
    assert album_id is not None and pending.album_id is None

    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(review.questionary, "select", lambda *args, **kwargs: _Answer(review._DELETE))

    assert review.review_multi_artist_albums() == 1
    for song in (linked, pending):
        assert song.album is None and song.album_id is None
    assert al.find_unresolved_album_groups(session) == []
    # The emptied album row is kept, like any album no song points at
    assert session.get(al.Album, album_id) is not None


# Captured at import, before the autouse stub in conftest.py replaces it
_REAL_ARTIST_HAS_ALBUM = al.artist_has_album


def test_artist_has_album_matches_by_name_or_synonym_and_normalized_title(session_factory, monkeypatch):
    from utils.database import music_db_manager
    session = session_factory()
    abradab, other = _artists(session, "Abradab", "Someone Else")
    abradab.synonyms = "Marcin Marten"
    _song(session, "Poprawny wokal", abradab, album="Czerwony album")
    _song(session, "Other", other, album="Steal This Album")
    session.commit()
    monkeypatch.setattr(music_db_manager, "get_music_session", session_factory)

    assert _REAL_ARTIST_HAS_ALBUM("Abradab", "Czerwony Album")
    assert _REAL_ARTIST_HAS_ALBUM("Marcin Marten", "czerwony album")
    # Only the same artist: another artist's album doesn't count
    assert not _REAL_ARTIST_HAS_ALBUM("Abradab", "Steal This Album")
    assert not _REAL_ARTIST_HAS_ALBUM("Nobody", "Czerwony album")


def test_blacklisted_title_passes_only_for_an_artist_that_has_it(monkeypatch):
    from utils.common.text_utils import is_blacklisted_album
    monkeypatch.setattr(al, "artist_has_album",
                        lambda artist_name, title: (artist_name, title) == ("Abradab", "Best of Abradab"))

    assert is_blacklisted_album("Best of Abradab")  # "best of" is in blacklist.txt
    assert not is_blacklisted_album("Best of Abradab", "Abradab")
    assert is_blacklisted_album("Best of Abradab", "Someone Else")
    assert is_blacklisted_album("Greatest Hits", "Abradab")


@pytest.mark.parametrize("album, stored", [
    ("FIFA 19 Soundtrack", None),
    ("Abbey Road", "Abbey Road"),
    ("Singles", "Singles"),
    (None, None),
])
def test_an_import_leaves_a_blacklisted_album_empty(album, stored):
    from utils.discoveries.import_engine import importable_album
    assert importable_album(album, "Someone") == stored


@pytest.mark.parametrize("album, year", [
    # A compilation's tag date isn't the song's (Električni orgazam's 1988 song tagged 2009)
    ("The ultimate collection CD1 (Croatia records) CD 5861485", None),
    ("Letim sanjam dišem", 2009),
    (None, 2009),
])
def test_an_import_keeps_the_tag_year_only_with_an_accepted_album(session, album, year):
    from utils.discoveries.import_engine import create_song_entry
    artist, = _artists(session, "Električni orgazam")
    song = create_song_entry({"title": "Igra rok en rol cela Jugoslavija", "album": album, "year": "2009"},
                             artist, session)
    assert song.year == year


def test_an_import_keeps_a_blacklisted_looking_album_the_artist_has(monkeypatch):
    from utils.database import albums
    from utils.discoveries.import_engine import importable_album
    monkeypatch.setattr(albums, "artist_has_album", lambda artist_name, title: artist_name == "Abradab")
    assert importable_album("Best of Abradab", "Abradab") == "Best of Abradab"


# Real albums whose titles hold a common word, a place or a name: blacklist.txt's
# [substring] list used to reject them (COM-09)
@pytest.mark.parametrize("title", [
    "Rock or Bust", "Morrison Hotel", "Paris", "Gold Dust Woman", "Mellow Gold", "Live Through This",
    "Selling England by the Pound", "Sgt. Pepper's Lonely Hearts Club Band", "Face the Music",
    "Dance of the Knights", "Radio K.A.O.S.", "Tokyo", "The Next Episode", "Version 2.0",
    "Selected Ambient Works Volume II", "The Best Damn Thing", "Czerwony album", "Rock Action",
    "Music for the People", "I Want to Die in New Orleans",
    # Ex-Yugoslav originals next to the compilations below
    "Dnevnik jedne ljubavi", "Hajde Da Ludujemo", "Bube u glavi", "Letim sanjam dišem", "Čuvaj se!",
    "1986-08-05 - Great Woods, Mansfield, MA", "1999", "2001",
])
def test_a_real_album_with_a_common_word_is_not_blacklisted(title):
    from utils.common.text_utils import is_blacklisted_album
    assert not is_blacklisted_album(title)


@pytest.mark.parametrize("title", [
    "Greatest Hits", "The Very Best of ABBA", "Now That's What I Call Music! 47", "Gold", "Rock",
    "Album", "Live at Montreux 15.07.2016", "Live in Toruń", "FIFA 14 Soundtrack", "Back to Black (MBNN Remix)",
    "Hity lata 2016", "The Essential Leonard Cohen", "Kuschelrock 25", "Party Hard 2000",
    "Megahits 2010 Die Erste", "MTV History 2000", "50 Oldies Party", "Absolut Grillparty", "Now Yearbook 79",
    "Billboard Top 100 of 1994", "WOW Gospel 2015", "Poolside Lounge 2023", "Sun of Jamaica - Super Sommerhits",
    # What Albums gave old ex-Yugoslav songs (2026-11-19), and the like in other languages
    "Kompilacija Bijelo Dugme", "Najbolje Od Tajči", "Zvuk osamdesetih 1980-1989, Pop i Rock",
    "Najbolje pesme 1980-1988", "50 Originalnih Pjesama", "Dnevnik Jedne Ljubavi (Reizdanje)",
    "Riječki Novi Val: Antologija", "Pelmel 1993–2007", "Sve Hrvatske Eurovizije 1963 - 1993",
    "Największe przeboje Maryli Rodowicz", "Лучшее", "Золотая коллекция", "Grandes Éxitos",
    "Die größten Hits", "Le meilleur de Dalida", "The Smash! Hits Chart Karaoke Album!",
    "SingStar Party",
])
def test_compilations_and_placeholders_are_still_blacklisted(title):
    from utils.common.text_utils import is_blacklisted_album
    assert is_blacklisted_album(title)


def _review_with(monkeypatch, session, selects, checkboxes=()):
    from utils.database import database_management
    from utils.ui import album_resolution_review as review
    selects, checkboxes = iter(selects), iter(checkboxes)
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(database_management, "get_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review.questionary, "select", lambda *args, **kwargs: _Answer(next(selects)))
    monkeypatch.setattr(review.questionary, "checkbox", lambda *args, **kwargs: _Answer(next(checkboxes)))
    return review


def test_review_merging_one_artist_spelt_twice_settles_every_title_it_shared(session, monkeypatch):
    from utils.ui import album_resolution_review as review
    bjork, typo = _artists(session, "björk", "Вjörk")
    post = [_song(session, "Army of Me", bjork, "Post"), _song(session, "Hyperballad", typo, "Post")]
    debut = [_song(session, "Human Behavior", bjork, "Debut"), _song(session, "Venus as a Boy", typo, "Debut")]
    session.commit()

    # Shown "Debut" first (alphabetical): merge, keep "björk"; "Post" is then settled too
    _review_with(monkeypatch, session, [review._MERGE, f'Keep "björk" (#{bjork.id})'])

    assert review.review_multi_artist_albums() == 0
    assert al.find_unresolved_album_groups(session) == []
    session.expire_all()
    for pair in (post, debut):
        assert pair[0].album_id == pair[1].album_id is not None
        assert {s.artist.name for s in pair} == {"björk"}
    # A look-alike letter's spelling is the same name (normalize()), not kept as a synonym
    assert session.get(Artist, bjork.id).synonyms is None


def test_review_fixes_a_swapped_song_then_settles_what_is_left(session, monkeypatch):
    from utils.ui import album_resolution_review as review
    metronomy, junk, other = _artists(session, "Metronomy", "Everything Goes My Way", "Someone Else")
    _song(session, "The Look", metronomy, "The English Riviera")
    _song(session, "The Bay", metronomy, "The English Riviera")
    swapped = _song(session, "Metronomy", junk, "The English Riviera")
    _song(session, "Unrelated", other, "The English Riviera")
    session.commit()

    label = "Everything Goes My Way - Metronomy  ->  Metronomy - Everything Goes My Way"
    _review_with(monkeypatch, session, [review._SWAP, review._PER_ARTIST], checkboxes=[[label]])

    assert review.review_multi_artist_albums() == 1
    assert (swapped.artist.name, swapped.title) == ("Metronomy", "Everything Goes My Way")
    assert session.get(Artist, junk.id) is None
    assert al.find_unresolved_album_groups(session) == []


def test_review_merges_three_spellings_of_one_artist(session, monkeypatch):
    from utils.ui import album_resolution_review as review
    a, b, c = _artists(session, "Molchat Doma", "Molchat Doma / Молчат Дома", "Молчат Дома (Molchat Doma)")
    for i, artist in enumerate((a, b, c)):
        _song(session, f"song {i}", artist, "Этажи")
    session.commit()

    # Pairs (a, b), (a, c), (b, c): keep a twice; the third pair is skipped, b is already gone
    _review_with(monkeypatch, session, [review._MERGE, f'Keep "Molchat Doma" (#{a.id})', f'Keep "Molchat Doma" (#{a.id})'])

    review.review_multi_artist_albums()
    assert session.query(Artist).count() == 1
    assert al.find_unresolved_album_groups(session) == []


def test_scripted_review_names_each_album_and_skips_the_unanswered_ones(session, monkeypatch):
    # 2026-12-02: "What is this album?" had no about, and the first
    # unanswered album stopped the list - the other 7 were never asked
    from utils.ui import album_resolution_review as review
    from utils.ui import prompts

    a, b = _artists(session, "A", "B")
    for title in ("Hits", "OST", "Zzz"):
        _song(session, f"{title} one", a, title)
        _song(session, f"{title} two", b, title)
    session.commit()
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)

    with prompts.scripted([{"question": 'album "OST"', "answer": "soundtrack"}]) as script:
        assert review.review_multi_artist_albums() == 1

    asked = [(e["about"].split(":")[0], e["answer"], e["source"]) for e in script.log]
    assert asked == [('album "Hits"', review._STOP, "default"), ('album "OST"', review._SOUNDTRACK, "answers"),
                     ('album "Zzz"', review._STOP, "default")]
    assert "A - Hits one" in script.log[0]["about"] and script.log[0]["menu_default"] == review._SKIP
    assert sorted(g.title for g in al.find_unresolved_album_groups(session)) == ["Hits", "Zzz"]


def test_the_menu_still_stops_on_esc(session, monkeypatch):
    from utils.ui import album_resolution_review as review
    a, b = _artists(session, "A", "B")
    for title in ("Hits", "OST"):
        _song(session, f"{title} one", a, title)
        _song(session, f"{title} two", b, title)
    session.commit()
    asked = []
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(review.questionary, "select", lambda *args, **kwargs: asked.append(1) or _Answer(None))
    assert review.review_multi_artist_albums() == 0
    assert asked == [1]
