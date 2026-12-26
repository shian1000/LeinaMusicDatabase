"""Splitting joined artist names ("Sw@da x Maxim", "A feat. B") into
separate artists: the parser, candidate finding, applying a split, the ignore
list and the batch review. In-memory SQLite."""

import questionary
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import artist_splitting as split
from utils.database import done_checks
from utils.database.datatables import AdditionalSongArtist, Artist, Base, Song
from utils.database.song_artists import add_additional_artist, song_artist_label
from utils.ui import artist_split_review as review


# (name, expected main, expected feat, expected confident) - None: not split
PARSE_CASES = [
    ("Sw@da x Maxim x Niczos", ["Sw@da", "Maxim", "Niczos"], [], True),
    ("Futro Ft. Fisz & Novika", ["Futro"], ["Fisz", "Novika"], True),
    ("BT Featuring Mike Doughty", ["BT"], ["Mike Doughty"], True),
    ("Bad Bunny (ft. Bomba Estéreo)", ["Bad Bunny"], ["Bomba Estéreo"], True),
    ("Waglewski, Fisz, Emade", ["Waglewski", "Fisz", "Emade"], [], False),
    ("Simon & Garfunkel", ["Simon", "Garfunkel"], [], False),
    ("Ben Folds/Nick Hornby", ["Ben Folds", "Nick Hornby"], [], False),
    ("KLEKS/IGO/Mrozu", ["KLEKS", "IGO", "Mrozu"], [], False),
    ("Big Brother & the Holding Company", ["Big Brother", "the Holding Company"], [], False),
    ("Pezet - Małolat feat. Małpa", ["Pezet - Małolat"], ["Małpa"], False),
    ("Lisa Gerrard, Hans Zimmer, Lisa Gerrard", ["Lisa Gerrard", "Hans Zimmer"], [], False),
    # "|" lists a video's artists, but can be one name's spellings: never pre-selected
    ("MIUOSH | SMOLIK | NOSPR", ["MIUOSH", "SMOLIK", "NOSPR"], [], False),
    ("NAVIBAND || VOLNY CHOR", ["NAVIBAND", "VOLNY CHOR"], [], False),
    ("Ленинград | Leningrad", ["Ленинград", "Leningrad"], [], False),
    # one duo's name, not two artists "Jack"
    ("Jonas Blue feat. Jack & Jack", ["Jonas Blue"], ["Jack & Jack"], True),
    ("Jonas Blue & Jack & Jack", ["Jonas Blue", "Jack & Jack"], [], False),
    ("Jack & Jack", None, None, None),
    # "Group (lineup)": the group plus its members, never pre-selected
    ("Męskie Granie Orkiestra 2026 (Igor Herbut, Zalia, Vito Bambino)",
     ["Męskie Granie Orkiestra 2026", "Igor Herbut", "Zalia", "Vito Bambino"], [], False),
    ("Inpatient (Ren x Chris Webby)", ["Inpatient", "Ren", "Chris Webby"], [], False),
    # one artist, never split
    ("Artist (PL)", None, None, None),
    ("'City of Stars' (Duet ft. Ryan Gosling, Emma Stone)", None, None, None),
    ("Męskie Granie Orkiestra 2020 (Daria Zawiałow", None, None, None),
    ("Final Fantasy X OST", None, None, None),
    ("Malcolm X", None, None, None),
    ("AC/DC", None, None, None),
    ("C+C Music Factory", None, None, None),
    ("2 tm 2,3", None, None, None),
    ("Lucie,Too", None, None, None),
]


@pytest.mark.parametrize("name, main, feat, confident", PARSE_CASES, ids=[c[0] for c in PARSE_CASES])
def test_propose_artist_split(name, main, feat, confident):
    proposal = split.propose_artist_split(name)
    if main is None:
        assert proposal is None
        return
    assert (proposal.main, proposal.feat, proposal.confident) == (main, feat, confident)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _artist_with_song(session, name, title="Song", origin=None):
    artist = Artist(name=name, origin=origin)
    session.add(Song(title=title, artist=artist))
    session.flush()
    return artist


def test_candidates_reuse_existing_parts_and_preselect_when_all_exist(session):
    _artist_with_song(session, "Daria Zawiałow", "Solo")
    _artist_with_song(session, "Artur Rojek", "Solo 2")
    joined = _artist_with_song(session, "Daria Zawiałow, Artur Rojek", "Duet")
    unknown = _artist_with_song(session, "Alex & Sierra", "Little Do You Know")
    session.add(Artist(name="Nobody & Nothing"))  # no songs, nothing to move
    session.flush()

    candidates = {c.artist.name: c for c in split.find_split_candidates(session)}
    assert set(candidates) == {joined.name, unknown.name}
    assert set(candidates[joined.name].existing) == {"Daria Zawiałow", "Artur Rojek"}
    assert candidates[joined.name].preselected
    assert not candidates[unknown.name].preselected


def test_joining_words_split_only_when_a_part_already_exists(session):
    _artist_with_song(session, "Скрябін", "Старі фотографії")
    _artist_with_song(session, "Louis Jordan", "Solo")
    _artist_with_song(session, "Me", "Solo 2")
    _artist_with_song(session, "Łona", "Solo 3")
    _artist_with_song(session, "Webber", "Solo 4")
    one_known = _artist_with_song(session, "Ірина Білик і Скрябін", "Мовчати")
    all_known = _artist_with_song(session, "Łona i Webber", "Duet")
    _artist_with_song(session, "Tymon i Trupy")  # no part known - a band
    _artist_with_song(session, "Louis Jordan and His Tympany Five")
    _artist_with_song(session, "Between the Buried and Me")

    candidates = {c.artist.name: c for c in split.find_split_candidates(session)}
    assert set(candidates) == {one_known.name, all_known.name}
    assert candidates[one_known.name].proposal.main == ["Ірина Білик", "Скрябін"]
    assert set(candidates[one_known.name].existing) == {"Скрябін"}
    assert not candidates[one_known.name].preselected
    assert candidates[all_known.name].preselected


def test_x_and_the_y_is_split_only_when_both_are_artists(session):
    bands = [_artist_with_song(session, name) for name in ("The Mamas & the Papas", "Tyler, The Creator")]
    joint = _artist_with_song(session, "John Legend & The Roots", "Wake Up Everybody")
    _artist_with_song(session, "John Legend", "Ordinary People")
    assert split.find_split_candidates(session) == []

    _artist_with_song(session, "The Roots", "The Seed")
    assert [c.artist for c in split.find_split_candidates(session)] == [joint]
    assert all(split.proposed_split_of_new_name(session, band.name + " ") is None for band in bands)


def test_a_new_name_joined_by_and_of_musicbrainz_artists_is_proposed_preselected(session, monkeypatch):
    # "Madison Beer and Kim Petras", made by an import (2026-11-26): neither
    # part is in music.db, MusicBrainz knows both and not the whole name
    from utils.common import musicbrainz_artists
    asked = []
    known = {"Madison Beer", "Kim Petras", "Simon & Garfunkel", "Simon", "Garfunkel"}
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: asked.append(name) or name in known)
    joined = _artist_with_song(session, "Madison Beer and Kim Petras", "VILLAIN")
    band = _artist_with_song(session, "Simon and Garfunkel", "The Boxer")
    unknown = _artist_with_song(session, "Tymon i Trupy", "Song")

    candidates = {c.artist.name: c for c in split.find_split_candidates(session, [joined, band, unknown])}

    assert set(candidates) == {joined.name}
    assert candidates[joined.name].proposal.main == ["Madison Beer", "Kim Petras"]
    assert candidates[joined.name].preselected
    # The whole database's names are never asked about
    asked.clear()
    assert joined.name not in {c.artist.name for c in split.find_split_candidates(session)}
    assert asked == []


def test_artists_looked_at_already_are_left_out(session):
    simon = _artist_with_song(session, "Simon & Garfunkel")
    plain = _artist_with_song(session, "Adele")
    not_joined = []
    assert [c.artist for c in split.find_split_candidates(session, not_joined=not_joined)] == [simon]
    assert not_joined == [plain]
    assert split.find_split_candidates(session, skip={simon.id}) == []


def test_apply_moves_songs_creates_missing_parts_and_deletes_joined_row(session):
    fisz = _artist_with_song(session, "Fisz", "Solo")
    joined = _artist_with_song(session, "Futro Ft. Fisz & Novika", "Track", origin="PL")
    joined_id = joined.id
    (candidate,) = split.find_split_candidates(session, [joined])

    split.apply_artist_split(session, candidate)
    session.commit()

    song = session.query(Song).filter_by(title="Track").one()
    assert song.artist.name == "Futro"
    assert song.artist.origin == "PL"  # new parts inherit the joined row's origin
    assert song_artist_label(song) == "Futro feat. Fisz, Novika"
    assert any(link.artist is fisz for link in song.additional_artist_links)  # reused, not duplicated
    assert session.get(Artist, joined_id) is None
    assert session.query(Artist).filter_by(name="Fisz").count() == 1


def test_batch_shares_newly_created_parts_between_joined_names(session):
    a = _artist_with_song(session, "Bass Astral x Igo", "One")
    b = _artist_with_song(session, "Bass Astral x Mrozu", "Two")
    created = {}
    for candidate in split.find_split_candidates(session, [a, b]):
        split.apply_artist_split(session, candidate, created)
    session.commit()
    assert session.query(Artist).filter_by(name="Bass Astral").count() == 1


def test_apply_replaces_joined_artist_used_as_an_additional_artist(session):
    host = _artist_with_song(session, "Host", "Host Song")
    joined = _artist_with_song(session, "A x B", "Own")
    host_song = host.songs[0]
    add_additional_artist(host_song, joined, "feat")
    session.flush()
    (candidate,) = split.find_split_candidates(session, [joined])

    split.apply_artist_split(session, candidate)
    session.commit()

    assert song_artist_label(host_song) == "Host feat. A, B"
    assert session.query(AdditionalSongArtist).filter_by(artist_id=joined.id).count() == 0


def test_review_applies_ticked_names_and_remembers_the_rest(session, monkeypatch):
    _artist_with_song(session, "Sw@da x Maxim", "Bahato")
    _artist_with_song(session, "Simon & Garfunkel", "The Boxer")

    class Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    seen = {}

    def fake_checkbox(message, choices):
        seen["checked"] = {c.title.split("  ->")[0]: c.checked for c in choices}
        return Answer([c.value for c in choices if c.checked])

    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(questionary, "checkbox", fake_checkbox)
    monkeypatch.setattr(questionary, "confirm", lambda message, default=False: Answer(True))

    assert review.review_artist_splits() == 1
    assert seen["checked"] == {"Simon & Garfunkel": False, "Sw@da x Maxim": True}
    assert session.query(Song).filter_by(title="Bahato").one().artist.name == "Sw@da"
    assert session.query(Artist).filter_by(name="Simon & Garfunkel").count() == 1
    simon = session.query(Artist).filter_by(name="Simon & Garfunkel").one()
    assert simon.id in done_checks.done_ids("split_artists", "artist")


def test_apply_keeps_every_song_of_a_shared_album_linked():
    # "Albo Inaczej, Justyna Święs, Fisz": two songs on "Albo inaczej 2". The songs move one by one,
    # and while they do the album has two artists - the first moved song was left with no album row
    from utils.database import albums
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    albums.register_album_sync(factory)
    session = factory()

    joined = Artist(name="Albo Inaczej, Justyna Święs, Fisz")
    songs = [Song(title=t, artist=joined, album="Albo inaczej 2") for t in ("Czerwona sukienka", "STOP")]
    session.add_all(songs)
    session.commit()
    album_id = songs[0].album_id
    assert album_id is not None and songs[1].album_id == album_id

    (candidate,) = split.find_split_candidates(session, [joined])
    split.apply_artist_split(session, candidate)
    session.commit()

    assert [s.album_id for s in songs] == [album_id, album_id]
    assert session.get(albums.Album, album_id).artist.name == "Albo Inaczej"
    session.close()


def test_apply_gives_the_joined_artists_album_rows_to_the_first_part():
    # DB-11: an album row the joined artist still owns without songs (one with only a cover,
    # or one whose title the first part already had) used to lose its artist - a compilation
    from utils.database import albums
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    albums.register_album_sync(factory)
    session = factory()

    joined = Artist(name="Futro x Fisz")
    session.add(Song(title="Track", artist=joined, album="Debiut"))
    session.add(Artist(name="Fisz"))
    session.commit()
    empty = albums.Album(title="Okładka", artist=joined)
    session.add(empty)
    session.commit()
    empty_id = empty.id

    (candidate,) = split.find_split_candidates(session, [joined])
    split.apply_artist_split(session, candidate)
    session.commit()

    album = session.get(albums.Album, empty_id)
    assert album is not None and album.artist is not None
    assert album.artist.name == "Futro"
    session.close()


# ==================== 2026-12-02: "Buba Corelli & Jala" ====================

def _duo_song(session, title, main, other):
    song = Song(title=title, artist=main)
    session.add(song)
    session.flush()
    add_additional_artist(song, other, "main")
    session.flush()


def test_a_part_named_as_the_start_of_an_existing_artist_is_that_artist(session):
    buba = _artist_with_song(session, "Buba Corelli", "Solo")
    jala = _artist_with_song(session, "Jala Brat", "Solo 2")
    _duo_song(session, "Jutro", buba, jala)
    joined = _artist_with_song(session, "Buba Corelli & Jala", "Mrzim te")

    [candidate] = split.find_split_candidates(session, [joined])

    assert candidate.existing == {"Buba Corelli": buba, "Jala": jala}
    assert candidate.preselected  # Jala Brat shares a song with Buba Corelli
    assert "Jala [existing: Jala Brat]" in review._describe(candidate)
    parts = split.apply_artist_split(session, candidate)
    assert [a.id for a in parts] == [buba.id, jala.id]
    assert session.query(Artist).filter_by(name="Jala").count() == 0


def test_a_longer_name_without_a_shared_song_is_another_artist(session):
    # "Paul McCartney & Wings": "Wings" became "Wings of Desire" (2026-12-25)
    paul = _artist_with_song(session, "Paul McCartney", "Solo")
    _artist_with_song(session, "Wings of Desire", "Angels")
    joined = _artist_with_song(session, "Paul McCartney & Wings", "Letting Go")
    [candidate] = split.find_split_candidates(session, [joined])
    assert candidate.existing == {"Paul McCartney": paul} and not candidate.preselected
    assert [a.name for a in split.apply_artist_split(session, candidate)] == ["Paul McCartney", "Wings"]


def test_several_longer_names_need_the_shared_song_and_a_word_boundary(session):
    buba = _artist_with_song(session, "Buba Corelli", "Solo")
    _artist_with_song(session, "Jala Brat", "Solo 2")
    _artist_with_song(session, "Jala Band", "Solo 3")
    _artist_with_song(session, "Jalapeño", "Solo 4")  # not a whole word
    joined = _artist_with_song(session, "Buba Corelli & Jala", "Mrzim te")
    [candidate] = split.find_split_candidates(session, [joined])
    assert set(candidate.existing) == {"Buba Corelli"} and not candidate.preselected


def test_a_part_that_is_an_artists_latin_form_is_that_artist(session):
    kino = Artist(name="Кино", name_latin="Kino")
    session.add_all([kino, Song(title="Группа крови", artist=kino)])
    _artist_with_song(session, "Bi-2", "Solo")
    joined = _artist_with_song(session, "Bi-2 & Kino", "Duet")
    [candidate] = split.find_split_candidates(session, [joined])
    assert candidate.existing["Kino"] is kino
