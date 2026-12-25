"""An album's whole tracklist (migration 0029): the get_album_tracks()
modules of MusicBrainz and iTunes (their answers faked), the manager's checks
(discoveries_manager.discover_album_tracks()), the plan against music.db
(utils/database/album_tracks.py), "Fetch albums" / "Fill incomplete albums"
(utils/ui/album_tracks_review.py, the import faked), and Leina Radio's
album_requests in the inbox (utils/database/inbox_album_requests.py).
Temp-file SQLite, no network."""

import json
import sqlite3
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
from utils.database import album_tracks as at  # noqa: E402
from utils.database import albums as al  # noqa: E402
from utils.database import inbox_album_requests as iar  # noqa: E402
from utils.database import inbox_requests as ir  # noqa: E402
from utils.database.datatables import Album, Artist, Base, RejectedAlbumRequest, Song  # noqa: E402
from utils.discoveries import discoveries_manager as dm  # noqa: E402
from utils.discoveries.discovery_modules import itunes_fetcher, music_brainz_fetcher as mb  # noqa: E402
from utils.discoveries.discovery_result import AlbumTrack, TracklistDiscoveryResult  # noqa: E402
from utils.ui import album_tracks_review as review  # noqa: E402

RUMOURS = ["Second Hand News", "Dreams", "Never Going Back Again", "Don't Stop"]


@pytest.fixture(autouse=True)
def no_stats(monkeypatch):
    for name in ("record_invocation", "record_success"):
        monkeypatch.setattr(dm, name, lambda module_id, kind=None: None)


@pytest.fixture
def session(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    al.register_album_sync(factory)
    s = factory()
    monkeypatch.setattr(review, "require_global_database_sessions", lambda: (s, None))
    monkeypatch.setattr(review, "submit_global_database_session", s.commit)
    yield s
    s.close()


def _match(titles=RUMOURS, album="Rumours", artist="Fleetwood Mac", total=None):
    tracks = [AlbumTrack(title, i, None, artist) for i, title in enumerate(titles, 1)]
    return dm.TracklistMatch(album, tracks[:total] if total else tracks, 1977, "album",
                             {"musicbrainz_release_group_id": "rg-1"}, "music_brainz_fetcher")


def _fleetwood(session, **songs):
    """songs: title -> album text (None = none)."""
    artist = Artist(name="Fleetwood Mac")
    session.add(artist)
    rows = {title: Song(title=title, artist=artist, album=album) for title, album in songs.items()}
    session.add_all(rows.values())
    session.commit()
    return artist, rows


# ==================== the modules ====================

def test_musicbrainz_takes_the_groups_first_plain_edition_without_its_dvd(monkeypatch):
    answers = {
        "release-group": {"release-groups": [
            {"id": "deluxe", "title": "Rumours (Deluxe)", "primary-type": "Album", "score": 100},
            {"id": "rg", "title": "Rumours", "primary-type": "Album", "score": 90,
             "artist-credit": [{"name": "Fleetwood Mac"}], "first-release-date": "1977-02-04"}]},
        "release": {"releases": [
            {"id": "late", "title": "Rumours", "status": "Official", "date": "2004"},
            {"id": "deluxe-ed", "title": "Rumours (Deluxe Edition)", "status": "Official", "date": "1977-01"},
            {"id": "first", "title": "Rumours", "status": "Official", "date": "1977-02-04"}]},
        "release/first": {"title": "Rumours", "artist-credit": [{"name": "Fleetwood Mac"}], "media": [
            {"position": 1, "format": "CD", "tracks": [{"number": "1", "title": "Second Hand News"},
                                                       {"number": "2", "title": "Dreams"}]},
            {"position": 2, "format": "DVD-Video", "tracks": [{"number": "1", "title": "Dreams (video)"}]}]},
    }
    asked = []

    def fake(url, params):
        asked.append(url.rsplit("/ws/2/", 1)[-1])
        return answers[asked[-1]]
    monkeypatch.setattr(mb, "_mb_json", fake)

    result = mb.get_album_tracks("Fleetwood Mac", "Rumours")

    assert [(t.title, t.track_number, t.disc_number) for t in result.tracks] == [
        ("Second Hand News", 1, None), ("Dreams", 2, None)]  # the DVD isn't a disc of the album
    assert (result.matched_album, result.matched_artist, result.year) == ("Rumours", "Fleetwood Mac", 1977)
    assert result.album_ids == {"musicbrainz_release_group_id": "rg"}


def test_musicbrainz_uses_a_stored_release_group_without_searching(monkeypatch):
    asked = []

    def fake(url, params):
        asked.append(url.rsplit("/ws/2/", 1)[-1])
        return {"release-group/rg": {"title": "Rumours", "artist-credit": [{"name": "Fleetwood Mac"}]},
                "release": {"releases": [{"id": "r", "title": "Rumours", "status": "Official"}]},
                "release/r": {"media": [{"tracks": [{"number": "1", "title": "Dreams"}]}]}}[asked[-1]]
    monkeypatch.setattr(mb, "_mb_json", fake)

    assert mb.get_album_tracks("Fleetwood Mac", "Rumours", ids={"musicbrainz_release_group_id": "rg"}).tracks
    assert "release-group" not in asked


def test_musicbrainz_says_a_stored_release_group_is_a_compilation(monkeypatch):
    # _mb_json()'s JSON names them "secondary-types" (musicbrainzngs: "secondary-type-list"):
    # read as the other key, "The Best Of Yugopolis" passed for a studio album (2026-12-08)
    answers = {"release-group/rg": {"title": "The Best Of Yugopolis", "primary-type": "Album",
                                    "secondary-types": ["Compilation"], "artist-credit": [{"name": "Yugopolis"}]},
               "release": {"releases": [{"id": "r", "title": "The Best Of Yugopolis", "status": "Official"}]},
               "release/r": {"media": [{"tracks": [{"number": "11", "title": "O nic nie pytaj"}]}]}}
    monkeypatch.setattr(mb, "_mb_json", lambda url, params: answers[url.rsplit("/ws/2/", 1)[-1]])

    result = mb.get_album_tracks("Yugopolis", "The Best Of Yugopolis", ids={"musicbrainz_release_group_id": "rg"})

    assert result.album_type == "compilation"
    assert dm._tracklist_match(result, "Yugopolis", "The Best Of Yugopolis", "mb", "MB").album_type == "compilation"


@pytest.mark.parametrize("origin, taken", [("Poland - Pomerania - Szczecin", "pl"), ("South Korea", "kr"),
                                           (None, None), ("Japan", None)])
def test_musicbrainz_tells_apart_artists_of_one_name_by_their_country(monkeypatch, origin, taken):
    # Both "Hey"s' self-titled albums score 100 and the Korean singer's came first:
    # Fill incomplete albums added her songs to the Polish band (2026-12-04)
    def group(rg, artist_id):
        return {"id": rg, "title": "Hey", "primary-type": "Album", "score": 100,
                "artist-credit": [{"name": "Hey", "artist": {"id": artist_id, "name": "Hey"}}]}
    answers = {"release-group": {"release-groups": [group("kr", "a-kr"), group("pl", "a-pl")]},
               "artist/a-kr": {"country": "KR", "area": {"name": "South Korea"}},
               "artist/a-pl": {"country": "PL", "area": {"name": "Poland"}},
               "release": {"releases": [{"id": "r", "title": "Hey", "status": "Official"}]},
               "release/r": {"media": [{"tracks": [{"number": "1", "title": "Najważniejsze"}]}]}}
    monkeypatch.setattr(mb, "_mb_json", lambda url, params: answers[url.rsplit("/ws/2/", 1)[-1]])

    result = mb.get_album_tracks("Hey", "Hey", ids={"artist_origin": origin} if origin else {})

    assert (result.album_ids["musicbrainz_release_group_id"] if result else None) == taken


def test_the_artists_origin_goes_with_the_albums_ids(session):
    artist = Artist(name="Hey", origin="Poland - Pomerania - Szczecin")
    album = Album(title="Hey", artist=artist, musicbrainz_release_group_id="rg")
    assert at.album_ids(album) == {"musicbrainz_release_group_id": "rg",
                                             "artist_origin": "Poland - Pomerania - Szczecin"}
    assert at.album_ids(None, artist) == {"artist_origin": "Poland - Pomerania - Szczecin"}


def test_the_songs_script_goes_with_the_albums_ids(session):
    artist = Artist(name="KAZKA")
    album = Album(title="KARMA", artist=artist)
    Song(title="Плакала", artist=artist, album_entry=album)
    Song(title="ТАНЦІ", artist=artist, album_entry=album)
    Song(title="KARMA", artist=artist, album_entry=album)
    assert at.album_ids(album) == {"script": "CYRILLIC"}
    assert at.album_ids(None, Artist(name="Hey")) == {}


@pytest.mark.parametrize("script, edition", [("CYRILLIC", "cyrl"), ("LATIN", "latn"), (None, "latn")])
def test_musicbrainz_takes_the_first_days_edition_whose_tracks_are_in_the_songs_script(script, edition, monkeypatch):
    def release(id, date, stated, titles):
        return {"id": id, "title": "KARMA", "status": "Official", "date": date,
                "text-representation": {"script": stated},
                "media": [{"tracks": [{"title": title} for title in titles]}]}
    releases = [release("later-cyrl", "2019-05-14", "Cyrl", ["Карма", "Свята"]),
                release("latn", "2018-04-27", "Latn", ["KARMA", "SAINT"]),
                release("says-cyrl", "2018-04-27", "Cyrl", ["KARMA", "SAINT"]),  # MusicBrainz's slip
                release("cyrl", "2018-04-27", "Cyrl", ["КАРМА", "СВЯТА"])]
    monkeypatch.setattr(mb, "_mb_json", lambda url, params: {"releases": releases})
    assert mb._first_edition("rg", "KARMA", script)["id"] == edition
    # A later edition in the script is a reissue: the first day's wins
    assert mb._first_edition("rg", "KARMA", "GREEK")["id"] == "latn"


def test_itunes_reads_the_collections_songs_with_discs(monkeypatch):
    def fake(url, params):
        if "search" in url:
            return [{"collectionId": 5, "collectionName": "Tusk - Single", "artistName": "Fleetwood Mac"},
                    {"collectionId": 7, "collectionName": "Tusk (Deluxe Edition)", "artistName": "Fleetwood Mac"}]
        return [{"wrapperType": "collection", "collectionName": "Tusk (Deluxe Edition)", "artistName": "Fleetwood Mac"},
                {"wrapperType": "track", "kind": "song", "trackName": "Sara", "trackNumber": 1, "discNumber": 2,
                 "discCount": 2, "artistName": "Fleetwood Mac"},
                {"wrapperType": "track", "kind": "song", "trackName": "Over & Over", "trackNumber": 1,
                 "discNumber": 1, "discCount": 2, "artistName": "Fleetwood Mac"}]
    monkeypatch.setattr(itunes_fetcher, "_get", fake)

    result = itunes_fetcher.get_album_tracks("Fleetwood Mac", "Tusk")

    assert [(t.title, t.disc_number) for t in result.tracks] == [("Over & Over", 1), ("Sara", 2)]
    assert result.album_ids == {"itunes_collection_id": 7}


# ==================== the manager's checks ====================

class _Module:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    def get_album_tracks(self, artist, album, ids=None):
        if self.error:
            raise self.error
        return self.result


def _answer(album="Rumours", artist="Fleetwood Mac", tracks=(AlbumTrack("Dreams", 2),)):
    return TracklistDiscoveryResult(list(tracks), album, artist, 1977, "album", {"itunes_collection_id": 3})


def test_a_tracklist_of_another_album_or_artist_is_discarded_and_the_next_module_asked():
    modules = [("a", "A", _Module(_answer(album="Tusk"))), ("b", "B", _Module(_answer(artist="Stevie Nicks"))),
               ("c", "C", _Module(error=ConnectionError("no network"))), ("d", "D", _Module(_answer()))]

    search = dm.discover_album_tracks("Fleetwood Mac", "Rumours", modules)

    assert search.match.source == "d" and search.failed == ["c"]
    assert [(t.title, t.track_number) for t in search.match.tracks] == [("Dreams", 2)]
    assert search.match.total_tracks == 1 and search.match.album_ids == {"itunes_collection_id": 3}


def test_musicbrainz_special_track_titles_are_no_tracks():
    # 2026-12-18: "[data track]", track 1 of Closterkeller's "Cyan", was added as a song
    tracks = (AlbumTrack("[data track]", 1), AlbumTrack("Agnieszka", 2), AlbumTrack("[Silence]", 3))
    search = dm.discover_album_tracks("Closterkeller", "Cyan",
                                      [("a", "A", _Module(_answer("Cyan", "Closterkeller", tracks)))])
    assert [(t.title, t.track_number) for t in search.match.tracks] == [("Agnieszka", 2)]


def test_a_module_that_couldnt_be_asked_is_reported_as_failed():
    search = dm.discover_album_tracks("A", "B", [("a", "A", _Module(error=OSError("x")))])
    assert search.match is None and search.failed == ["a"]


# ==================== the plan ====================

def test_each_track_is_on_the_album_to_put_on_it_on_another_album_or_to_add(session):
    artist, songs = _fleetwood(session, **{"Second Hand News": "Rumours", "Dreams (2004 Remaster)": "Singles",
                                           "Never Going Back Again": "Live Hits"})
    match = _match(titles=[*RUMOURS, "Gold Dust Woman"])
    match.tracks.append(AlbumTrack("Somebody Else's Song", 6, None, "Bob Welch"))

    plan = at.plan_album(session, artist, "Rumours", match)

    assert [(p.track.title, p.state) for p in plan.tracks] == [
        ("Second Hand News", at.ON_ALBUM), ("Dreams", at.TO_ALBUM), ("Never Going Back Again", at.ELSEWHERE),
        ("Don't Stop", at.TO_ADD), ("Gold Dust Woman", at.TO_ADD)]
    assert [t.title for t in plan.other_artists] == ["Somebody Else's Song"]
    # The song on the album has no number yet: offered too; the one elsewhere isn't
    assert [p.track.title for p in plan.changes] == ["Second Hand News", "Dreams", "Don't Stop", "Gold Dust Woman"]


def test_a_tracklist_without_any_of_the_albums_songs_is_another_release(session):
    # "Hey - Hey" got the Korean singer's tracklist, "Hallelujah" Jeff Buckley's Glastonbury
    # set: none of the album's stored songs on it, and 443 songs were added (2026-12-04/05)
    artist, _ = _fleetwood(session, **{"Tusk": "Rumours"})
    assert at.is_another_release(session, at.plan_album(session, artist, "Rumours", _match()))
    session.add(Song(title="Dreams", artist=artist, album="Rumours"))
    session.commit()
    assert not at.is_another_release(session, at.plan_album(session, artist, "Rumours", _match()))


def test_an_album_without_songs_has_nothing_to_check_the_tracklist_by(session):
    artist, _ = _fleetwood(session)
    assert not at.is_another_release(session, at.plan_album(session, artist, "Rumours", _match()))


def test_a_tracklist_without_the_albums_songs_is_passed_over_for_the_next_module():
    # The owner, 2026-12-11: never offer another release - look further, else nothing
    modules = [("a", "A", _Module(_answer(tracks=(AlbumTrack("Tusk", 1),)))), ("b", "B", _Module(_answer()))]
    fits = lambda match: any(t.title == "Dreams" for t in match.tracks)

    assert dm.discover_album_tracks("Fleetwood Mac", "Rumours", modules, fits=fits).match.source == "b"
    assert dm.discover_album_tracks("Fleetwood Mac", "Rumours", modules[:1], fits=fits).match is None


def test_musicbrainz_tries_the_other_artists_album_when_the_first_doesnt_fit(monkeypatch):
    # Two "Hey"s and no stored origin: the check by the album's songs picks the Polish band's
    def group(rg, artist_id):
        return {"id": rg, "title": "Hey", "primary-type": "Album", "score": 100,
                "artist-credit": [{"name": "Hey", "artist": {"id": artist_id, "name": "Hey"}}]}
    answers = {"release-group": {"release-groups": [group("kr", "a-kr"), group("pl", "a-pl")]},
               "artist/a-kr": {"country": "KR"}, "artist/a-pl": {"country": "PL"},
               "release": {"releases": [{"id": "r", "title": "Hey", "status": "Official"}]},
               "release/r": {"media": [{"tracks": [{"number": "1", "title": "Najważniejsze"}]}]}}
    groups_asked = []

    def mb_json(url, params):
        key = url.rsplit("/ws/2/", 1)[-1]
        if key == "release":
            groups_asked.append(params["release-group"])
        return answers[key]
    monkeypatch.setattr(mb, "_mb_json", mb_json)

    result = mb.get_album_tracks("Hey", "Hey", fits=lambda result: groups_asked[-1] == "pl")

    assert result.album_ids["musicbrainz_release_group_id"] == "pl" and groups_asked == ["kr", "pl"]
    assert mb.get_album_tracks("Hey", "Hey", fits=lambda result: False) is None


def test_fill_incomplete_albums_checks_each_tracklist_by_the_albums_songs(session, importing, monkeypatch):
    from utils.database import done_checks
    _fleetwood(session, **{"Tusk": "Rumours"})
    album = session.query(Album).one()
    monkeypatch.setattr(review, "_modules", lambda: ["module"])
    monkeypatch.setattr(review, "incomplete_albums", lambda s, skip: [album])
    seen = {}

    def discover(artist, album_title, modules, ids=None, fits=None):
        seen["fits"] = fits(_match())  # Rumours' tracklist lacks the stored "Tusk"
        return dm.TracklistSearch()
    monkeypatch.setattr(dm, "discover_album_tracks", discover)

    review.fill_incomplete_albums()

    assert seen["fits"] is False and importing == [] and album.total_tracks is None
    session.commit()
    assert not done_checks.pending_questions("incomplete_albums")


def test_a_live_version_isnt_taken_for_the_studio_track(session):
    artist, songs = _fleetwood(session, Dreams=None)
    songs["Dreams"].version_kind = "live"
    session.commit()

    plan = at.plan_album(session, artist, "Rumours", _match(titles=["Dreams"]))

    assert plan.tracks[0].state == at.TO_ADD


def test_the_album_row_gets_the_total_and_what_it_lacked(session):
    artist, songs = _fleetwood(session, Dreams="Rumours")
    album = songs["Dreams"].album_entry
    album.type = "ep"

    at.update_album_row(album, _match())

    assert (album.total_tracks, album.year, album.type, album.musicbrainz_release_group_id) == (
        4, 1977, "ep", "rg-1")


def test_the_release_groups_first_year_wins_over_a_year_from_a_song(session):
    # Deep Purple's "The Battle Rages On" kept 1969 from a reissue-dated song
    artist, songs = _fleetwood(session, Dreams="Rumours")
    album = songs["Dreams"].album_entry
    album.year = 2004

    at.update_album_row(album, _match())

    assert album.year == 1977


def test_another_groups_or_a_groupless_year_only_fills_an_empty_one(session):
    artist, songs = _fleetwood(session, Dreams="Rumours")
    album = songs["Dreams"].album_entry
    album.year, album.musicbrainz_release_group_id = 2004, "rg-0"

    at.update_album_row(album, _match())
    at.update_album_row(album, dm.TracklistMatch("Rumours", _match().tracks, 1977, "album", {}, "other"))

    assert (album.year, album.musicbrainz_release_group_id) == (2004, "rg-0")


def test_incomplete_albums_most_filled_first_leaving_out_checked_and_complete(session):
    artist = Artist(name="A")
    session.add(artist)
    for title, album in (("1", "Big"), ("2", "Big"), ("3", "Small"), ("4", "Done"), ("5", "Checked"),
                         ("6", "Singles")):
        session.add(Song(title=title, artist=artist, album=album))
    session.commit()
    rows = {album.title: album for album in session.query(Album)}
    rows["Done"].total_tracks = 1
    rows["Small"].total_tracks = 5
    session.commit()

    assert [album.title for album in at.incomplete_albums(session, {rows["Checked"].id})] == ["Big", "Small"]


def test_a_compilation_overrides_the_album_type_and_is_never_incomplete(session):
    artist, songs = _fleetwood(session, Dreams="Greatest Hits")
    album = songs["Dreams"].album_entry
    album.type = "album"  # what an earlier lookup said

    at.update_album_row(album, dm.TracklistMatch("Greatest Hits", _match().tracks, 1988, "compilation"))
    session.commit()

    assert album.type == "compilation"
    assert at.incomplete_albums(session) == []


# ==================== Fetch albums / Fill incomplete albums ====================

@pytest.fixture
def importing(session, monkeypatch):
    """run_import_batch() adding each entry as a song of its artist (no lookups)."""
    imported = []

    def fake_import(entries):
        added = []
        for entry in entries:
            artist = session.query(Artist).filter_by(name=entry["artist_name"]).first() or Artist(
                name=entry["artist_name"])
            song = Song(title=entry["title"], artist=artist, album=entry.get("album"), year=entry.get("year"))
            session.add(song)
            session.flush()
            entry.song_id = song.id
            imported.append(entry)
            added.append(song)
        session.commit()
        return added
    import utils.discoveries.import_engine as ie
    monkeypatch.setattr(ie, "run_import_batch", fake_import)
    monkeypatch.setattr(review, "_modules", lambda: ["module"])
    monkeypatch.setattr(dm, "discover_album_tracks",
                        lambda artist, album, modules, ids=None, fits=None: dm.TracklistSearch(_match()))
    return imported


def _tick_all(monkeypatch, asked=None):
    import questionary

    def checkbox(question, choices):
        if asked is not None:
            asked.extend(choice.title for choice in choices)
        return SimpleNamespace(ask=lambda: [choice.value for choice in choices])
    monkeypatch.setattr(questionary, "checkbox", checkbox)


def test_fetch_album_adds_the_missing_tracks_and_numbers_every_song(session, importing, monkeypatch):
    artist, songs = _fleetwood(session, Dreams=None, **{"Second Hand News": "Rumours"})
    asked = []
    _tick_all(monkeypatch, asked)

    song_ids = review.fetch_album("Fleetwood Mac", "Rumours")

    album = session.query(Album).filter_by(title="Rumours").one()
    placed = {song.title: (song.track_number, song.album_id) for song in album.songs}
    assert placed == {"Second Hand News": (1, album.id), "Dreams": (2, album.id),
                      "Never Going Back Again": (3, album.id), "Don't Stop": (4, album.id)}
    assert sorted(song_ids) == sorted(song.id for song in album.songs)
    assert album.total_tracks == 4 and album.year == 1977
    assert [entry["title"] for entry in importing] == ["Never Going Back Again", "Don't Stop"]
    assert any("add \"Don't Stop\"" in title for title in asked)


def test_an_albums_new_tracks_name_the_albums_artist_row(session, importing, monkeypatch):
    # 'Which artist is "Journey"?' was asked though the album is #5340's (2026-12-25)
    _fleetwood(session, Dreams="Rumours")
    second = Artist(name="Fleetwood Mac")
    session.add_all([second, Song(title="Don't Stop", artist=second)])
    session.commit()
    album = session.query(Album).filter_by(title="Rumours").one()
    plan = at.plan_album(session, album.artist, "Rumours", _match(), album)

    assert {at.new_song_entry(plan, item.track).artist_id for item in plan.of_state(at.TO_ADD)} == {album.artist_id}
    # An album music.db lacks names no row: the import finds or asks
    plan = at.plan_album(session, album.artist, "Tusk", _match(album="Tusk"))
    assert at.new_song_entry(plan, plan.tracks[0].track).artist_id is None


def test_songs_added_from_musicbrainz_are_spell_checked_already(session, importing, monkeypatch):
    from utils.database import done_checks
    _fleetwood(session, Dreams="Rumours")
    _tick_all(monkeypatch)

    review.fetch_album("Fleetwood Mac", "Rumours")
    session.commit()

    added = {entry.song_id for entry in importing}
    assert len(added) == 3 and done_checks.done_ids("spell_check") == added


def test_songs_added_from_another_tracklist_are_spell_checked_later(session, importing, monkeypatch):
    from utils.database import done_checks
    match = _match()
    match.source = "itunes_fetcher"
    monkeypatch.setattr(dm, "discover_album_tracks", lambda artist, album, modules, ids=None, fits=None: dm.TracklistSearch(match))
    _tick_all(monkeypatch)

    review.fetch_album("Fleetwood Mac", "Rumours")
    session.commit()

    assert len(importing) == 4 and done_checks.done_ids("spell_check") == set()


def test_a_cover_is_its_tracklist_title_with_the_credit(session):
    artist = Artist(name="Dawid Podsiadło")
    t_love = Artist(name="T.Love")
    song = Song(title="Bóg", artist=artist, covered_artist=t_love)
    session.add_all([artist, t_love, song])
    session.commit()

    plan = at.plan_album(session, artist, "Lata dwudzieste",
                         _match(titles=["Bóg (T.Love cover)", "Nie ma fal"], album="Lata dwudzieste",
                                artist="Dawid Podsiadło"))

    assert [(p.track.title, p.state) for p in plan.tracks] == [
        ("Bóg (T.Love cover)", at.TO_ALBUM), ("Nie ma fal", at.TO_ADD)]
    assert plan.tracks[0].song is song


def test_a_tracklist_titles_cover_credit_goes_onto_the_entry():
    plan = SimpleNamespace(artist_name="Dawid Podsiadło", album_title="Lata dwudzieste",
                           match=SimpleNamespace(year=2023, source="music_brainz_fetcher"), album=None)

    entry = at.new_song_entry(plan, AlbumTrack("Bóg (T.Love cover)", 3, None, "Dawid Podsiadło"))

    assert (entry["title"], entry["covered_artist"], entry.is_cover) == ("Bóg", "T.Love", True)


def test_tracks_added_to_an_album_of_covers_are_offered_as_covers_of_the_one_artist_with_the_title(session):
    # 2026-12-19: Frank Watkinson's "More you tube covers" ("Snuff", a cover of
    # Slipknot) got "Fade into you." and "On melancholy hill." as his own songs
    frank, slipknot = Artist(name="Frank Watkinson"), Artist(name="Slipknot")
    mazzy, gorillaz, other = Artist(name="Mazzy Star"), Artist(name="Gorillaz"), Artist(name="Other Band")
    session.add_all([frank, slipknot, mazzy, gorillaz, other])
    session.flush()
    session.add_all([
        Song(title="Snuff", artist=frank, album="More you tube covers", covered_artist_id=slipknot.id),
        Song(title="Fade Into You", artist=mazzy),
        Song(title="On Melancholy Hill", artist=gorillaz),
        Song(title="On Melancholy Hill", artist=other),  # two artists: no guess
        Song(title="Snuff", artist=slipknot)])
    session.commit()
    match = _match(titles=["Snuff", "Fade into you.", "On melancholy hill.", "Unknown Song."],
                   album="More you tube covers", artist="Frank Watkinson")

    plan = at.plan_album(session, frank, "More you tube covers", match)

    assert [(p.track.title, p.state, p.covered) for p in plan.tracks] == [
        ("Snuff", at.ON_ALBUM, None), ("Fade into you.", at.TO_ADD, "Mazzy Star"),
        ("On melancholy hill.", at.TO_ADD, None), ("Unknown Song.", at.TO_ADD, None)]
    entry = at.new_song_entry(plan, plan.tracks[1].track, plan.tracks[1].covered)
    assert entry.is_cover and entry["covered_artist"] == "Mazzy Star"
    assert "as a cover of Mazzy Star" in review._change_label((plan, plan.tracks[1]))

    # An album whose stored songs aren't all covers guesses nothing
    session.add(Song(title="Own Song", artist=frank, album="More you tube covers"))
    session.commit()
    match = _match(titles=["Snuff", "Own Song", "Fade into you."], album="More you tube covers",
                   artist="Frank Watkinson")
    assert all(p.covered is None for p in at.plan_album(session, frank, "More you tube covers", match).tracks)


def test_an_album_of_an_unknown_artist_is_added_whole_and_gets_its_total(session, importing, monkeypatch):
    _tick_all(monkeypatch)

    song_ids = review.fetch_album("Fleetwood Mac", "Rumours")

    album = session.query(Album).filter_by(title="Rumours").one()
    assert len(song_ids) == 4 and album.total_tracks == 4


def test_unattended_nothing_is_added_while_the_rule_is_off(session, importing, tmp_path, monkeypatch):
    from utils.database import done_checks
    from utils.ui.prompts import unattended
    _fleetwood(session, Dreams="Rumours")
    with unattended():
        review.fill_incomplete_albums()
    assert importing == []
    album = session.query(Album).filter_by(title="Rumours").one()
    assert album.total_tracks == 4  # the lookup itself is kept
    # Its changes wait for the owner in the pending questions (the step skips it meanwhile)
    session.commit()
    question, = done_checks.pending_questions("incomplete_albums")
    assert (question.kind, question.ids, question.saves) == ("album", [album.id], None)
    assert album.id in done_checks.done_ids("incomplete_albums", "album")


def test_fill_incomplete_albums_fills_an_album_with_fewer_songs_than_tracks(session, importing, monkeypatch):
    _fleetwood(session, Dreams="Rumours")
    _tick_all(monkeypatch)

    review.fill_incomplete_albums()

    album = session.query(Album).filter_by(title="Rumours").one()
    assert sorted(song.track_number for song in album.songs) == [1, 2, 3, 4]
    assert at.incomplete_albums(session) == []  # whole now


def test_fill_incomplete_albums_adds_nothing_from_a_compilation(session, importing, monkeypatch):
    _fleetwood(session, Dreams="Rumours")
    compilation = _match()
    compilation.album_type = "compilation"
    monkeypatch.setattr(dm, "discover_album_tracks",
                        lambda artist, album, modules, ids=None, fits=None: dm.TracklistSearch(compilation))
    _tick_all(monkeypatch)

    review.fill_incomplete_albums()

    album = session.query(Album).filter_by(title="Rumours").one()
    assert (album.type, [song.title for song in album.songs], importing) == ("compilation", ["Dreams"], [])


DIGEST = "Johannes Brahms – The Reader's Digest Favourites From The Classics - Brahms"


def _digest(session, monkeypatch, *stored):
    """Fill incomplete albums unattended, the built-in rule on, for a Reader's
    Digest album MusicBrainz types a plain album."""
    from utils.common import automation_settings
    from utils.database import done_checks
    from utils.ui.prompts import unattended
    artist = Artist(name="Johannes Brahms")
    session.add_all([Song(title=title, artist=artist, album=DIGEST) for title in stored])
    session.commit()
    match = _match(["Hungarian Dance No. 5", "Lullaby", "Tragic Overture"], DIGEST, "Johannes Brahms")
    monkeypatch.setattr(dm, "discover_album_tracks",
                        lambda artist, album, modules, ids=None, fits=None: dm.TracklistSearch(match))
    automation_settings.save_rules_on(["album_tracks"])
    try:
        with unattended() as taken:
            review.fill_incomplete_albums()
    finally:
        automation_settings.CONFIG_PATH.unlink(missing_ok=True)
    session.commit()
    return taken, done_checks.pending_questions("incomplete_albums")


def test_an_album_titled_like_a_compilation_with_one_song_waits_for_the_owner(session, importing, monkeypatch):
    # 21 songs were added for the one stored (2026-12-25)
    taken, questions = _digest(session, monkeypatch, "Hungarian Dance No. 5")
    assert (taken, importing) == ([], [])
    question, = questions
    assert question.facts["may_be_compilation"] is True and "compilation" in question.question


def test_with_more_of_its_songs_stored_the_rule_fills_it(session, importing, monkeypatch):
    taken, questions = _digest(session, monkeypatch, "Hungarian Dance No. 5", "Lullaby")
    assert [entry["title"] for entry in importing] == ["Tragic Overture"] and questions == []


@pytest.mark.parametrize("block, taken", [("new_song", False), ("may_be_compilation", True)])
def test_only_an_owners_rule_naming_the_fact_takes_a_held_album(session, importing, monkeypatch, block, taken):
    from utils.common import automation_settings
    monkeypatch.setattr(automation_settings, "user_rules", lambda: [
        {"name": "Mine", "question": "album_tracks", "conditions": [{"fact": block, "op": "is", "value": True}]}])
    _digest(session, monkeypatch, "Hungarian Dance No. 5")
    assert bool(importing) is taken


def test_a_held_album_starts_unticked_in_the_menu(session, importing, monkeypatch):
    import questionary
    _fleetwood(session, Dreams="Rumours")
    artist = Artist(name="Johannes Brahms")
    session.add(Song(title="Lullaby", artist=artist, album=DIGEST))
    session.commit()
    monkeypatch.setattr(dm, "discover_album_tracks", lambda artist, album, modules, ids=None, fits=None:
                        dm.TracklistSearch(_match() if album == "Rumours" else _match(["Lullaby", "Tragic Overture"],
                                                                                      DIGEST, artist)))
    shown = {}
    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: SimpleNamespace(
        ask=lambda: shown.update({c.title: c.checked for c in choices})))
    review.fill_incomplete_albums()
    assert {checked for title, checked in shown.items() if title.startswith("Fleetwood")} == {True}
    assert {checked for title, checked in shown.items() if title.startswith("Johannes")} == {False}


# ==================== Leina Radio's album requests ====================

REQUEST_SQL = """
CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT, app TEXT NOT NULL);
INSERT INTO request VALUES (1, '2026-12-02T10:00:00+01:00', NULL, 'Leina Player');
CREATE TABLE album_requests (artist TEXT NOT NULL, album TEXT NOT NULL, year INTEGER, spotify_album_id TEXT,
  youtube_playlist_id TEXT, source TEXT NOT NULL, requested_at TEXT NOT NULL);
"""


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    folder = tmp_path / "Inbox"
    (folder / "new").mkdir(parents=True)
    monkeypatch.setattr(ir, "INBOX_DIR", folder)
    monkeypatch.setattr(ir, "inbox_available", lambda: True)
    return folder


def _album_request(inbox, name, *albums):
    conn = sqlite3.connect(inbox / "new" / name)
    conn.executescript(REQUEST_SQL)
    for artist, album in albums:
        conn.execute("INSERT INTO album_requests VALUES (?, ?, 1977, NULL, NULL, 'song_list_file', ?)",
                     (artist, album, "2026-12-02T10:00:00+01:00"))
    conn.commit()
    conn.close()


def test_album_requests_are_read_grouped_and_settled_when_rejected_or_whole_already(session, inbox):
    artist, songs = _fleetwood(session, Dreams="Rumours")
    songs["Dreams"].album_entry.total_tracks = 1
    session.add(RejectedAlbumRequest(artist="Abba", album="Arrival"))
    session.commit()
    _album_request(inbox, "2026-12-02_10-00-00_001.db", ("Fleetwood Mac", "Rumours"), ("Abba", "Arrival"),
                   ("Fleetwood Mac", "Tusk"))
    _album_request(inbox, "2026-12-02_10-00-01_002.db", ("fleetwood mac", "TUSK"))

    requests = ir.read_new_requests()
    cases = {case.latest.album.casefold(): case for case in iar.collect_album_request_cases(session, requests)}

    assert cases["rumours"].note == iar.ALREADY_IN_DATABASE and not cases["rumours"].pending
    assert cases["arrival"].note == iar.REJECTED_BEFORE
    assert cases["tusk"].pending and len(cases["tusk"].reports) == 2


def test_a_rejected_album_is_published_and_its_files_finish(session, inbox):
    _album_request(inbox, "2026-12-02_10-00-00_001.db", ("Fleetwood Mac", "Tusk"))
    requests = ir.read_new_requests()
    [case] = iar.collect_album_request_cases(session, requests)

    iar.reject_album_request(session, case)
    session.commit()
    moved, left = ir.finish_request_files(requests, [case])

    assert [(r.artist, r.album) for r in session.query(RejectedAlbumRequest)] == [("Fleetwood Mac", "Tusk")]
    assert ir.load_decisions()[case.key]["decision"] == iar.REJECT
    assert [r.name for r in moved] == ["2026-12-02_10-00-00_001.db"] and not left
    [again] = iar.collect_album_request_cases(session, ir.read_new_requests() + requests)
    assert not again.pending


def test_an_open_album_request_keeps_its_file_for_the_review(session, inbox):
    _album_request(inbox, "2026-12-02_10-00-00_001.db", ("Fleetwood Mac", "Tusk"))
    requests = ir.read_new_requests()
    cases = iar.collect_album_request_cases(session, requests)

    moved, left = ir.finish_request_files(requests, cases, left_to=ir.REVIEW)

    assert not moved and (inbox / "review" / "2026-12-02_10-00-00_001.db").exists()
