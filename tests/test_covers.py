"""Covers (songs.covered_artist_id, migration 0020; utils/common/cover_names.py,
utils/database/covers.py, sanitize's "cover_credit" step)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import menu.main_menu  # noqa: F401 - import order, see AGENTS.md
from utils.common.cover_names import read_cover, title_with_cover
from utils.common import sanitize as s
from utils.database import covers
from utils.database.artist_reassignment import is_unused
from utils.database.datatables import Artist, Base, Song
from utils.database.song_artists import reassign_additional_artist_links


@pytest.mark.parametrize("artist, title, expected", [
    ("Ørganek", "Creep (Radiohead cover)", ("Creep", "Radiohead", None)),
    ("Jennel Garcia", "Toxic (Britney Spears acoustic cover)", ("Toxic", "Britney Spears", None)),
    ("Radio Tapok", "Feel it still (cover Portugal the man)", ("Feel it still", "Portugal the man", None)),
    ("Robyn", "Chop Suey (System of a Down) Jazz Cover", ("Chop Suey", "System of a Down", None)),
    ("Chris Brown", "Look At Me Now (Cover by Karmin)", ("Look At Me Now", "Chris Brown", "Karmin")),
    ("annapantsu", "Gravity (Sara Bareilles) 【covered by Anna】", ("Gravity", "Sara Bareilles", None)),
    ("AURORA", "Rasputin (Boney M cover - acoustic / live)", ("Rasputin", "Boney M", None)),
    ("HSCC", "Just the Two of Us (Cover)", ("Just the Two of Us", None, None)),
    ("Alina Gingertail", "Dirge (Gingertail Cover)", ("Dirge", None, None)),
    ("Oktobar 1864", "Nadji me (Band Cover)", ("Nadji me", None, None)),  # "Band" names no one
    # 2026-12-29: the original artist "Medieval Style"
    ("Stantough", "Whenever, Wherever [Bardcore / Medieval Style Cover]", ("Whenever, Wherever", None, None)),
    ("Stantough", "Whenever, Wherever (Shakira Medieval Style Cover)", ("Whenever, Wherever", "Shakira", None)),
    ("Stantough", "Oppa (Gangnam Style Cover)", ("Oppa", "Gangnam Style", None)),  # "style" alone may be a name's
])
def test_read_cover(artist, title, expected):
    reading = read_cover(artist, title)
    assert (reading.title, reading.covered, reading.performer) == expected


@pytest.mark.parametrize("title", ["Recover", "Twinz (Deep Cover ’98)", "Discovery", "Take Cover", "Cover My Face",
                                   None])
def test_not_a_cover(title):
    assert read_cover("A", title) is None


@pytest.mark.parametrize("title, covered", [
    # 2026-11-18: these made an artist "David Bowie's"
    ("Heroes (David Bowie's cover)", "David Bowie"),
    ("Heroes (cover of David Bowie's song)", "David Bowie"),
    ("Heroes (David Bowie’s cover)", "David Bowie"),
    ("Heroes (David Bowie's acoustic cover)", "David Bowie"),
    # A name that ends so itself: a digit before the apostrophe, or the name known
    ("Love Shack (The B-52's cover)", "The B-52's"),
    ("Sunny (Sanny's cover)", "Sanny's"),
    # No possessive
    ("Paradise City (Guns N' Roses cover)", "Guns N' Roses"),
])
def test_a_possessive_isnt_part_of_the_covered_name(title, covered):
    known = {"sanny's": "Sanny's"}.get
    reading = read_cover("Depeche Mode", title, lambda n: known(n.lower()))
    assert (reading.title, reading.covered) == (title.split(" (")[0], covered)
    if covered != "Sanny's":  # without the lookup too
        assert read_cover("Depeche Mode", title).covered == covered


def test_a_song_named_style_keeps_its_name():
    assert read_cover("A", "Gangnam Style Cover", lambda n: None).title == "Gangnam Style"
    assert read_cover("A", "Hurt Medieval Style Cover", lambda n: None).title == "Hurt"


def test_a_credit_without_brackets_needs_a_known_artist():
    known = {"beyonce": "Beyoncé"}.get
    reading = read_cover("Hannah Rue", "Crazy in Love (Remix 2014) Beyonce Cover", lambda n: known(n.lower()))
    assert (reading.title, reading.covered) == ("Crazy in Love (Remix 2014)", "Beyoncé")
    assert read_cover("A", "Rolling Keys Cover").covered is None


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        yield db


def _song(session, artist, title):
    row = session.query(Artist).filter_by(name=artist).first() or Artist(name=artist)
    song = Song(title=title, artist=row)
    session.add(song)
    session.flush()
    return song


def test_proposal_marks_the_song_and_shows_the_credit(session):
    _song(session, "Radiohead", "Karma Police")
    song = _song(session, "Ørganek", "Creep (Radiohead cover)")
    proposals, unnamed = covers.find_covers(session)
    assert [p.certain for p in proposals] == [True] and not unnamed
    covers.apply_cover_proposal(session, proposals[0])
    assert (song.title, song.covered_artist.name) == ("Creep", "Radiohead")
    assert title_with_cover(song) == "Creep (Radiohead cover)"
    assert read_cover("Ørganek", title_with_cover(song)).covered == "Radiohead"


def test_cover_by_moves_the_song_to_the_performer(session):
    song = _song(session, "Chris Brown", "Look At Me Now (Cover by Karmin)")
    proposals, _ = covers.find_covers(session)
    covers.apply_cover_proposal(session, proposals[0])
    assert (song.artist.name, song.covered_artist.name, song.title) == ("Karmin", "Chris Brown", "Look At Me Now")


def test_a_covered_artist_is_kept_and_follows_a_merge(session):
    original = Artist(name="Rihanna")
    twin = Artist(name="Rhianna")
    session.add_all([original, twin])
    song = _song(session, "Walk off the Earth", "Man Down")
    covers.set_covered_artist([song], twin)
    session.flush()
    assert not is_unused(session, twin)
    reassign_additional_artist_links(session, twin.id, original.id)
    assert song.covered_artist is original


def test_a_song_cannot_cover_its_own_artist(session):
    song = _song(session, "A", "B")
    with pytest.raises(ValueError):
        covers.set_covered_artist([song], song.artist)


def test_a_cover_is_never_matched_to_the_original(session):
    """A song request "Oktobar 1864 - Nadji me (Band Cover)" was settled as the
    original (2026-11-14); one naming the performer in the bracket reads it as
    the covered artist, so the credit leaves the title - still no original."""
    from utils.discoveries.import_engine import LocalSongMatcher
    original = _song(session, "Oktobar 1864", "Nadji me")
    matcher = LocalSongMatcher(session)
    for title in ("Nadji me (Band Cover)", "Nadji me (Aleksandar Ilić Cover)"):
        entry = s.sanitize_metadata({"artist_name": "Oktobar 1864", "title": title}, s.SOURCE_REQUEST)
        assert matcher.match(entry) is None
    assert matcher.match({"artist_name": "Oktobar 1864", "title": "Nadji me"}) is original

    cover = _song(session, "Aleksandar Ilić", "Nadji me")
    covers.set_covered_artist([cover], original.artist)
    entry = s.sanitize_metadata({"artist_name": "Aleksandar Ilić", "title": "Nadji me (Oktobar 1864 Cover)"},
                                s.SOURCE_REQUEST)
    assert LocalSongMatcher(session).match(entry) is cover


def test_import_reads_the_credit():
    metadata = s.sanitize_metadata({"artist_name": "Ørganek", "title": "Creep (Radiohead cover)"}, s.SOURCE_YOUTUBE)
    assert (metadata["title"], metadata["covered_artist"]) == ("Creep", "Radiohead")


def test_a_traditional_song_is_shown_by_its_original_title(session):
    song = _song(session, "Христина Соловій", "Українська лють")
    covers.set_covered_title([song], "Bella Ciao")
    assert title_with_cover(song) == "Українська лють (Bella Ciao cover)"
    assert not covers.find_covers(session)[0]


def test_a_known_original_title_creates_no_artist(session):
    covers.set_covered_title([_song(session, "A", "One")], "Bella Ciao")
    song = _song(session, "B", "Two")
    covers.mark_cover_of(session, song, "bella ciao")
    assert song.covered_artist is None and song.covered_title == "bella ciao"
    assert session.query(Artist).filter_by(name="bella ciao").count() == 0


def test_the_original_title_stays_behind_the_artist(session):
    song = _song(session, "Mistmorn", "Дарма")
    covers.set_covered_artist([song], Artist(name="American Football"))
    covers.set_covered_title([song], "Never Meant")
    assert title_with_cover(song) == "Дарма (American Football cover)"


def test_an_unnamed_cover_is_named_and_loses_the_credit(session):
    song = _song(session, "Alina Gingertail", "Stalker OST - Dirge for the Planet (Gingertail Cover)")
    assert covers.find_covers(session)[1] == [song]
    covers.name_cover(session, song, "MoozE")
    assert (song.title, song.covered_artist.name) == ("Stalker OST - Dirge for the Planet", "MoozE")
    assert not any(covers.find_covers(session))


def test_naming_an_unnamed_cover_after_its_own_artist_changes_nothing(session):
    song = _song(session, "Alina Gingertail", "Steel for Humans (Gingertail Cover)")
    with pytest.raises(ValueError):
        covers.name_cover(session, song, "Alina Gingertail")
    assert (song.title, song.covered_artist) == ("Steel for Humans (Gingertail Cover)", None)


# ==================== Translated covers (songs.cover_translated, migration 0026) ====================

def test_only_a_cover_is_marked_translated_and_unmarking_the_cover_drops_it(session):
    song = _song(session, "Mistmorn", "Дарма")
    with pytest.raises(ValueError):
        covers.set_cover_translated([song], True)
    covers.set_covered_artist([song], Artist(name="American Football"))
    covers.set_cover_translated([song], True)
    assert covers.is_translated(song)
    covers.set_covered_artist([song], None)
    assert not covers.is_translated(song)


def test_the_original_is_the_covered_artists_song_of_that_title(session):
    original = _song(session, "Toto", "Africa")
    _song(session, "Toto", "Rosanna")
    live = _song(session, "Toto", "Africa")
    live.version_kind = "live"
    cover = _song(session, "UkrTrashDub", "Африка")
    covers.set_covered_artist([cover], original.artist)
    session.flush()
    assert covers.original_song(cover) is None  # "Африка" isn't "Africa" spelt otherwise
    covers.set_covered_title([cover], "Africa")
    assert covers.original_song(cover) is original  # the plain song before a version
    belarusian = _song(session, "AKUTE", "Кроў бы вада")
    manizha = _song(session, "Manizha", "Kroŭ by vada")
    covers.set_covered_artist([manizha], belarusian.artist)
    session.flush()
    assert covers.original_song(manizha) is belarusian  # across alphabets


def test_ticking_translated_covers_marks_them_and_offers_their_own_lyrics(session, monkeypatch, tmp_path):
    import questionary
    from utils.database import lyrics_store as store
    from utils.ui import cover_review

    lyrics_db = store.ensure_lyrics_db(tmp_path / "lyrics.db")
    africa, creep, plain = _song(session, "UkrTrashDub", "Африка"), _song(session, "Ørganek", "Creep"), _song(session, "A", "B")
    covers.set_covered_title([africa], "Africa")
    covers.set_covered_artist([creep], Artist(name="Radiohead"))
    creep.cover_translated = 1
    with store.lyrics_db_session(lyrics_db) as lyrics:
        store.record_miss(lyrics, africa, "lrclib_fetcher", store.LYRICS_MISS_REJECTED)
        lyrics.commit()
    monkeypatch.setattr(cover_review, "lyrics_db_session", lambda: store.lyrics_db_session(lyrics_db))
    monkeypatch.setattr(cover_review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(cover_review, "ask_yes_no", lambda question: True)
    shown = {}

    def checkbox(_question, choices):
        shown.update({choice.value: choice.checked for choice in choices})
        return type("Prompt", (), {"ask": lambda self: [0]})()  # Африка only
    monkeypatch.setattr(questionary, "checkbox", checkbox)

    cover_review.tick_translated([africa, creep, plain])

    assert shown == {0: False, 1: True}  # the song that isn't a cover isn't listed
    assert covers.is_translated(africa) and not covers.is_translated(creep)
    with store.lyrics_db_session(lyrics_db) as lyrics:
        assert not store.answered_modules(lyrics)  # its rejections forgotten
