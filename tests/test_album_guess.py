"""Fill missing data → Albums on an album only an unsure source knew (the real
"Folk Hit Maraton 4", Google's "first album" of a Payner upload): the Google
fetcher's flag, discover_album() preferring anything surer, and the review at
the end (utils/ui/album_guess_review.py). In-memory SQLite with the album
listener on; modules, prompts and the browser mocked."""

import questionary
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

import menu.main_menu  # noqa: F401,E402  (import order, see AGENTS.md)
from config.constants import SINGLES_ALBUM  # noqa: E402
from utils.database.albums import register_album_sync  # noqa: E402
from utils.database.datatables import Artist, Base, Song  # noqa: E402
from utils.discoveries import discoveries_manager as dm  # noqa: E402
from utils.discoveries.discovery_modules import google_search_fetcher as google  # noqa: E402
from utils.discoveries.discovery_result import DiscoveryResult  # noqa: E402
from utils.ui import album_guess_review as review  # noqa: E402

fill_albums = importlib.import_module(
    "menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data.fill_missing_albums")

ARTIST = "Milko Kalaydzhiev"
GUESS = "Folk Hit Maraton 4"


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    register_album_sync(factory)
    s = factory()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def no_stats(monkeypatch):
    monkeypatch.setattr(dm, "record_invocation", lambda *a: None)
    monkeypatch.setattr(dm, "record_success", lambda *a: None)
    monkeypatch.setattr(dm, "album_from_stored_youtube_link", lambda *a: None)


def _song(session, title, artist_name=ARTIST):
    artist = session.query(Artist).filter_by(name=artist_name).first() or Artist(name=artist_name)
    song = Song(title=title, artist=artist)
    session.add(song)
    session.flush()
    return song


def _module(album, needs_review=False):
    def get_album_name(artist, title):
        return DiscoveryResult(album=album, matched_artist=artist, needs_review=needs_review) if album else None
    return SimpleNamespace(get_album_name=get_album_name)


def _modules(*modules):
    return [(f"m{i}", f"Module {i}", module) for i, module in enumerate(modules)]


def test_google_marks_its_album_as_a_guess(monkeypatch):
    monkeypatch.setattr(google, "_fetch_knowledge_panel_info",
                        lambda artist, song: {"artists": "Milko Kalaidjiev", "album": GUESS})

    result = google.get_album_name(ARTIST, "Kade si, batko")

    assert (result.album, result.needs_review) == (GUESS, True)


def test_a_module_after_the_guess_is_still_asked_and_wins(session):
    match = dm.discover_album(_song(session, "Kade si"), _modules(_module(GUESS, needs_review=True), _module("Real")))

    assert (match.album, match.needs_review) == ("Real", False)


def test_the_guess_is_returned_flagged_when_nothing_else_knows(session):
    match = dm.discover_album(_song(session, "Kade si"), _modules(_module(GUESS, needs_review=True), _module(None)))

    assert (match.album, match.needs_review) == (GUESS, True)


def test_the_first_of_two_guesses_is_kept(session):
    match = dm.discover_album(_song(session, "Kade si"),
                              _modules(_module(GUESS, needs_review=True), _module("Other", needs_review=True)))

    assert match.album == GUESS


def test_a_last_resort_fallback_beats_the_guess(session):
    match = dm.discover_album(_song(session, "Kade si cover"), _modules(_module(GUESS, needs_review=True)))

    assert (match.album, match.needs_review) == (SINGLES_ALBUM, False)


@pytest.fixture
def run_fill(session, monkeypatch):
    """Fill missing data -> Albums where every song gets the guess, with
    `picked` (indexes) ticked in the review."""
    def run(songs, picked):
        monkeypatch.setattr(fill_albums, "close_global_driver", lambda: None)
        monkeypatch.setattr(fill_albums, "load_max_songs_per_fetch", lambda: 100)
        monkeypatch.setattr(fill_albums, "load_discovery_modules", lambda: [])
        monkeypatch.setattr(fill_albums, "recording_hints", lambda *a, **k: {})
        monkeypatch.setattr(fill_albums, "discover_album",
                            lambda *a: dm.AlbumMatch(GUESS, needs_review=True))
        monkeypatch.setattr(fill_albums, "submit_global_database_session", lambda: None)
        monkeypatch.setattr(fill_albums, "get_songs_with_empty_category", lambda category: songs)
        monkeypatch.setattr(fill_albums, "edit_db_entry",
                            lambda song, category, value: setattr(song, category, value))
        questions, listed = [], []

        def ask_yes_no(question, **kwargs):
            questions.append(question)
            return False

        def checkbox(message, choices):
            listed.extend(choices)
            return SimpleNamespace(ask=lambda: picked)

        monkeypatch.setattr(fill_albums, "ask_yes_no", ask_yes_no)
        monkeypatch.setattr(questionary, "checkbox", checkbox)
        fill_albums.fill_missing_albums()
        return SimpleNamespace(questions=questions, listed=listed)
    return run


def test_only_the_ticked_album_is_saved(session, run_fill):
    ticked, left = _song(session, "Kade si"), _song(session, "GSM")

    run = run_fill([left, ticked], [1])

    assert ticked.album == GUESS
    assert left.album is None
    assert any("Unable to find 1 album" in question for question in run.questions)


def test_the_list_offers_the_album_with_nothing_ticked(session, run_fill):
    song = _song(session, "Kade si")

    run = run_fill([song], [])

    assert song.album is None
    assert [choice.checked for choice in run.listed] == [False]
    assert GUESS in "".join(text for _, text in run.listed[0].title)


# ==================== live, late and later editions' albums (2026-12-25) ====================

def _found(album, year=None, matched_title=None, first=None, asked=None, **details):
    """A module's answer, and MusicBrainz knowing the song since `first`."""
    def first_appearance_year(artist, title):
        if asked is not None:
            asked.append(title)
        if isinstance(first, Exception):
            raise first
        return first
    return [("other", "Other", SimpleNamespace(get_album_name=lambda artist, title: DiscoveryResult(
                album=album, matched_title=matched_title or title, matched_artist=artist, year=year, **details))),
            ("musicbrainz", "MusicBrainz", SimpleNamespace(get_album_name=lambda artist, title: None,
                                                           first_appearance_year=first_appearance_year))]


@pytest.mark.parametrize("artist, title, album, year, matched, first", [
    ("Metallica", "Enter Sandman", "S&M", 1999, None, 1991),
    ("The Outfield", "Your Love", "Furthermore", 2024, None, 1985),
    ("Roger Waters", "Comfortably Numb", "In the Flesh", 2000, "Comfortably Numb - Live", 1979),
    ("David Bowie", "Let's Dance", "Montreal 1983 (Live)", 1983, None, 1983),
])
def test_a_live_or_much_later_album_is_only_a_guess(session, artist, title, album, year, matched, first):
    match = dm.discover_album(_song(session, title, artist), _found(album, year, matched, first))
    assert match.needs_review and match.doubt


def test_a_title_like_a_compilations_is_only_a_guess_and_gives_no_year(session, monkeypatch):
    from utils.database import albums
    monkeypatch.setattr(albums, "artist_has_album", lambda artist, title: False)
    # "40 Piosenek Danuty Rinn" (Spotify) and its 2015 were saved for a 1970s song (2026-12-26)
    def found(**details):
        return dm.discover_album(_song(session, "Tyle wdzięku", "Danuta Rinn"),
                                 _found("40 Piosenek Danuty Rinn", 2015, **details))
    guess = found()
    assert (guess.needs_review, guess.doubt, guess.year) == (True, "maybe a compilation", None)
    assert not found(album_type="album").needs_review  # MusicBrainz calls it an album


def test_an_unsure_year_waits_for_a_sure_one():
    def modules(*years):
        return [(f"m{i}", f"M{i}", SimpleNamespace(get_release_year=lambda *a, y=y, **k: y)) for i, y in enumerate(years)]
    unsure = dm.YearDiscoveryResult(year=2015, needs_review=True)
    assert dm.discover_release_year_result("Danuta Rinn", "Tyle wdzięku", True, modules(unsure, 1974)).year == 1974
    assert dm.discover_release_year_result("Danuta Rinn", "Tyle wdzięku", True, modules(unsure, None)) == unsure


def test_another_modules_album_wins_over_a_much_later_one(session):
    modules = _found("S&M", 1999, first=1991)
    modules.append(("third", "Third", _module("Metallica")))
    match = dm.discover_album(_song(session, "Enter Sandman", "Metallica"), modules)
    assert (match.album, match.needs_review) == ("Metallica", False)


def test_a_live_version_keeps_a_live_and_later_album_unasked(session):
    song = _song(session, "Enter Sandman", "Metallica")
    song.version_kind = "live"
    match = dm.discover_album(song, _found("S&M", 1999, "Enter Sandman - Live", first=1991))
    assert (match.album, match.needs_review, match.year) == ("S&M", False, 1999)


def test_the_year_is_held_against_the_song_once(session, monkeypatch):
    asked = []
    song = _song(session, "By the Way", "Red Hot Chili Peppers")
    modules = _found("By the Way", 2002, first=2002, asked=asked)
    match = dm.discover_album(song, modules)
    song.album = match.album
    monkeypatch.setattr(fill_albums, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(fill_albums, "enabled_module_ids", lambda kind: {"other"})
    monkeypatch.setattr(fill_albums, "edit_db_entry", lambda song, field, value: setattr(song, field, int(value)))

    fill_albums._save_album_details([(song, match)], modules)

    assert (song.year, asked) == (2002, ["By the Way"])


@pytest.mark.parametrize("given, album", [
    ("90125 (Deluxe Version)", "90125"),
    ("Outlandos D'Amour (Remastered 2003)", "Outlandos D'Amour"),
    ("By the Way (Deluxe Edition)", "By the Way"),
    ("I Love Rock 'N' Roll (Expanded Edition)", "I Love Rock 'N' Roll"),
    ("Falco 3 25th Anniversary Edition", "Falco 3"),
    ("Deluxe EP", "Deluxe EP"),
    ("Remastered", "Remastered"),
    ("The Fame Monster (Side A)", "The Fame Monster (Side A)"),
])
def test_an_editions_title_is_the_albums(session, given, album):
    match = dm.discover_album(_song(session, "Song", "Artist"),
                              _found(given, track_number=14, album_ids={"spotify_album_id": "x"}))
    assert match.album == album
    # The edition's id isn't the album's
    assert (match.track_number, match.album_ids) == (14, {"spotify_album_id": "x"} if given == album else {})


def test_an_album_is_a_guess_while_musicbrainz_doesnt_answer(session):
    # "Beastie Boys Music" (2020) was saved for the 1986 song (2026-12-25)
    match = dm.discover_album(_song(session, "Girls", "Beastie Boys"),
                              _found("Beastie Boys Music", 2020, first=ConnectionError("503")))
    assert match.needs_review and match.unchecked and not match.year_held
    # an album without a year, or a song MusicBrainz answered it doesn't know, is no such case
    for year, first in ((None, ConnectionError("503")), (2020, None)):
        match = dm.discover_album(_song(session, "Girls", "Beastie Boys"), _found("Beastie Boys Music", year, first=first))
        assert not match.needs_review


def test_a_year_is_unchecked_while_musicbrainz_doesnt_answer():
    modules = _found("x", first=ConnectionError("503"))
    modules[0][2].get_release_year = lambda artist, query, is_single: 2020
    modules[1][2].get_release_year = lambda artist, query, is_single: None
    result = dm.discover_release_year_result("Beastie Boys", "Girls", True, modules)
    assert (result.year, result.unchecked) == (2020, True)


@pytest.mark.parametrize("title", ["Stayin' Alive", "Stayin' Alive (cover)"])  # the last-resort "Singles" too
def test_no_album_is_saved_while_musicbrainz_doesnt_answer_its_own_lookup(session, run_fill, monkeypatch, title):
    # Spotify's "Staying Alive (OST)" was saved, without a year to hold against the song (2026-12-25)
    def busy(artist, title):
        raise ConnectionError("503")
    musicbrainz = SimpleNamespace(get_album_name=busy, first_appearance_year=lambda artist, title: None)
    spotify = SimpleNamespace(get_album_name=lambda artist, title: DiscoveryResult(
        album="Staying Alive (OST)", matched_title=title, matched_artist=artist, album_type="soundtrack"))
    modules = [("musicbrainz", "MusicBrainz", musicbrainz), ("spotify", "Spotify", spotify)]
    song, discover_album = _song(session, title, "Bee Gees"), dm.discover_album
    run_fill([], [])
    done, asked = [], []
    monkeypatch.setattr(fill_albums, "discover_album", lambda *a: asked.append(a[0].title) or discover_album(*a))
    monkeypatch.setattr(fill_albums, "load_discovery_modules", lambda: modules)
    monkeypatch.setattr(fill_albums, "review_album_guesses", lambda guesses: pytest.fail("asked") if guesses else [])
    monkeypatch.setattr(fill_albums, "mark_done", lambda step, ids: done.extend(ids))

    fill_albums.fill_missing_albums([song])

    assert (asked, song.album, song.year, done) == ([title] * 2, None, None, [])

    musicbrainz.get_album_name = lambda artist, title: DiscoveryResult(album="Saturday Night Fever")
    fill_albums.fill_missing_albums([song])
    assert (song.album, done) == ("Saturday Night Fever", [song.id])


def test_a_year_is_left_for_later_when_only_musicbrainzs_own_lookup_failed():
    def busy(artist, query, is_single):
        raise ConnectionError("503")
    modules = _found("x", first=1986)
    modules[1][2].get_release_year = busy
    modules[0][2].get_release_year = lambda artist, query, is_single: None
    result = dm.discover_release_year_result("Beastie Boys", "Girls", True, modules)
    assert (result.year, result.unchecked) == (None, True)
    modules[0][2].get_release_year = lambda artist, query, is_single: 1986  # held against the song: it was asked
    result = dm.discover_release_year_result("Beastie Boys", "Girls", True, modules)
    assert (result.year, result.unchecked) == (1986, False)


def test_a_song_musicbrainz_didnt_answer_about_is_looked_up_again_at_the_end(session, run_fill, monkeypatch):
    later, never = _song(session, "Later"), _song(session, "Never")
    asked = []

    def discover(song, *a):
        asked.append(song.title)
        unchecked = song is never or asked.count(song.title) == 1
        return dm.AlbumMatch(GUESS, needs_review=unchecked, unchecked=unchecked)
    run_fill([], [])
    monkeypatch.setattr(fill_albums, "recording_hints", lambda *a, **k: {})
    monkeypatch.setattr(fill_albums, "discover_album", discover)

    fill_albums.fill_missing_albums([later, never])

    assert asked == ["Later", "Never", "Later", "Never"]
    assert (later.album, never.album) == (GUESS, None)


def test_an_edition_the_artist_has_is_kept(session, monkeypatch):
    from utils.database import albums
    monkeypatch.setattr(albums, "artist_has_album", lambda artist, title: title == "90125 (Deluxe Version)")
    assert dm.discover_album(_song(session, "Song", "Yes"), _found("90125 (Deluxe Version)")).album == (
        "90125 (Deluxe Version)")


def test_a_promo_samplers_album_is_refused(session):
    match = dm.discover_album(_song(session, "What Is Love", "Haddaway"),
                              _found("Promo Only: Mainstream Club, July 1993"))
    assert match is None


# ==================== the recording's length and its video's album (2026-12-31) ====================

def _described(title, artist, album):
    return {"description": f"Provided to YouTube by Label\n\n{title} · {artist}\n\n{album}\n\n℗ 1981 Label"}


def test_the_hints_are_the_songs_length_and_the_album_its_video_names(session):
    songs = [_song(session, title, "Rush") for title in ("A Passage to Bangkok", "Limelight", "YYZ")]
    for song, video in zip(songs, ("aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")):
        song.youtube_video_id = video
    session.flush()
    hints = dm.recording_hints(songs, {
        "aaaaaaaaaaa": _described("A Passage to Bangkok", "Rush", "Exit Stage Left (Remastered 2015)"),
        "bbbbbbbbbbb": {"description": "Official video of Limelight"}})

    assert [hints[song.id].video_album for song in songs] == ["Exit Stage Left", "", None]
    # Another song's description names no album of this one
    assert dm.recording_hints(songs[:1], {"aaaaaaaaaaa": _described("Tom Sawyer", "Rush", "Moving Pictures")})[
        songs[0].id].video_album == ""


@pytest.mark.parametrize("length, hint, doubt", [
    (51, dm.RecordingHints(223), "another recording"),
    (211, dm.RecordingHints(194, "Nuda"), "video names, Nuda"),
    (200, dm.RecordingHints(194, "Nuda"), None),
    (211, dm.RecordingHints(194), None),
    (211, dm.RecordingHints(194, "The Best Of Tilt"), None),
])
def test_an_album_of_another_recording_is_only_a_guess(session, length, hint, doubt):
    song = _song(session, "Song")
    match = dm.discover_album(song, _found("Przemoc", 1995, length_s=length), None, {song.id: hint})
    assert match.needs_review is bool(doubt) and (doubt or "") in (match.doubt or "")


def test_the_live_album_the_video_names_is_asked_about_before_another_modules_studio_one(session):
    song = _song(session, "Bratec Kosi", "Cinkuši")
    live = SimpleNamespace(get_album_name=lambda artist, title, video_album=None: DiscoveryResult(
        album=video_album, matched_title=title, matched_artist=artist, release_kind="live"))
    modules = [("musicbrainz", "MusicBrainz", live), *_modules(("spotify", _module("Špiritus sanctus")))]
    match = dm.discover_album(song, modules, None, {song.id: dm.RecordingHints(None, "Uživancija!")})
    assert (match.album, match.needs_review) == ("Uživancija!", True)
