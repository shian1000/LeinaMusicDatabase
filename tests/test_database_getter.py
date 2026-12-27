"""The search layer (src/utils/database/database_getter.py) on an
in-memory music.db: searching artists by id, songs by artist id and year,
an unknown category, and artists by name in memory (ArtistPool): what SQL's
LIKE finds, never out of date."""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import database_getter as g
from utils.database.datatables import Artist, Base, NameTransliteration, Song
from utils.database.song_artists import artist_name_or_synonym_contains


@pytest.fixture
def session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(g, "require_global_database_sessions", lambda: (s, None))
    yield s
    s.close()


def _artists(session, count):
    session.add_all(Artist(id=i, name=f"Artist {i}") for i in range(1, count + 1))
    session.commit()


def test_artist_search_by_id_finds_exactly_that_artist(session):
    _artists(session, 15)

    assert [a.name for a in g.get_artists_from_db_session("artist id", "5")] == ["Artist 5"]
    assert [a.name for a in g.get_artists_from_db_session("artist id", " 15 ")] == ["Artist 15"]
    assert g.get_artists_from_db_session("artist id", "99") == []


@pytest.mark.parametrize("query", ["five", "5a", "²", "-1"])
def test_artist_search_by_id_refuses_what_isnt_a_number(session, query, capsys):
    _artists(session, 5)

    assert g.get_artists_from_db_session("artist id", query) == []
    assert "isn't an artist id" in capsys.readouterr().out


def test_song_search_by_artist_id_never_finds_other_ids_containing_it(session):
    # DB-04: artist 5 has no songs - the substring fallback used to return the songs of 15 and 50
    _artists(session, 5)
    session.add_all([Artist(id=15, name="Artist 15"), Artist(id=50, name="Artist 50")])
    session.add_all([Song(title="Fifteen", artist_id=15), Song(title="Fifty", artist_id=50)])
    session.commit()

    assert g.get_songs_from_db_session("artist id", "5") == []
    assert [s.title for s in g.get_songs_from_db_session("artist id", 15)] == ["Fifteen"]


def test_song_search_by_year_is_exact_and_refuses_what_isnt_a_number(session, capsys):
    # DB-03: "199x" ended in a ValueError
    _artists(session, 1)
    session.add_all([Song(title="Old", artist_id=1, year=1999), Song(title="New", artist_id=1, year=2019)])
    session.commit()

    assert [s.title for s in g.get_songs_from_db_session("year", "1999")] == ["Old"]
    assert g.get_songs_from_db_session("year", "99") == []
    for query in ("199x", "lata 80", "²"):
        assert g.get_songs_from_db_session("year", query) == []
        assert "isn't a year" in capsys.readouterr().out


def test_an_unknown_category_finds_nothing_instead_of_a_keyerror(session, capsys):
    # DB-22: _validate_category() printed the valid options and returned None,
    # which every caller used as a dict key
    _artists(session, 1)
    session.add(Song(title="Old", artist_id=1))
    session.commit()

    assert g.get_songs_from_db_session("colour", "red") == []
    assert g.get_artists_from_db_session("colour", "red") == []
    assert g.get_songs_with_empty_category("colour") == []
    assert capsys.readouterr().out.count("Invalid category 'colour'") == 3



@pytest.mark.parametrize("query", [
    "kino", "KINO", "KIN%", "k_no", "%", "_", "a_b", "50%", "the kino", "ørg", "Ελλά", "okean", "Bo",
])
def test_artists_are_found_by_name_as_sql_like_finds_them(session, query):
    session.add_all([
        Artist(name="Кино", name_latin="Kino"), Artist(name="The Kinoteka"), Artist(name="KNO\nKINO"),
        Artist(name="a_b", synonyms="50% Off, Axb"), Artist(name="Ørganek"), Artist(name="ΕΛΛΆΣ"),
        Artist(name="BECK", synonyms="Bo"), Artist(name="Beck", synonyms="Bo"), Artist(id=99, name="Океан Ельзи"),
        NameTransliteration(table_name="artists", row_id=99, column_name="name", method="m", value="Okean Elzy",
                            source="owner"),
        NameTransliteration(table_name="songs", row_id=1, column_name="title", method="m", value="Okean", source="owner"),
    ])
    session.commit()

    by_sql = session.query(Artist).filter(
        *(artist_name_or_synonym_contains(Artist, word) for word in query.split())).order_by(Artist.name).all()

    assert by_sql and g.ArtistPool.of(session).search(query.split()) == by_sql


def test_an_artist_changed_mid_run_is_found_by_its_new_names_only(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session, other = Session(), Session()
    artist = Artist(name="Kino")
    session.add(artist)
    pool = g.ArtistPool.of(session)
    assert g.ArtistPool.of(session) is pool and pool.named("kino") is artist
    session.commit()

    artist.name = "Kombi"  # not flushed yet
    assert pool.named("kino") is None and pool.named("kombi") is artist
    session.rollback()
    assert pool.named("kombi") is None and pool.search(["kin"]) == [artist]

    artist.synonyms = "Gruppa"
    assert pool.search(["gruppa"]) == [artist]
    session.add(NameTransliteration(table_name="artists", row_id=artist.id, column_name="name", method="m",
                                    value="Kyno", source="owner"))
    assert pool.named("kyno") is artist
    session.commit()

    other.query(Artist).one().name = "Akwarium"
    other.commit()
    assert pool.named("kino") is None and pool.named("akwarium") is artist
    session.delete(artist)
    assert pool.named("akwarium") is None
    session.close()
    other.close()
