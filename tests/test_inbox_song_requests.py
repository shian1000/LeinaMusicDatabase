"""Songs Leina Radio asked to have added (utils/database/inbox_song_requests.py):
reading the song_requests table, grouping by artist + title, settling what is
in the database already or was rejected before (artist + title, YouTube video
or Spotify track), rejecting into music.db's rejected_song_requests, the
metadata handed to the import, and the automatic pass never adding a song.
Temp-file SQLite; the local song matcher is faked."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import inbox_auto as ia
from utils.database import inbox_field_corrections as fc
from utils.database import inbox_requests as pr
from utils.database import inbox_song_requests as sr
from utils.database import song_request_case as rc
from utils.database import song_request_facts as rf
from utils.database import song_request_musicbrainz as rm
from utils.database import song_request_readings as rd
from utils.database import song_request_rejections as rj
from utils.database import song_request_songs as rs
from utils.database.datatables import Artist, Base, RejectedSongRequest, SettledSongRequest, Song, SongIdChange
from utils.discoveries.import_engine import LocalSongMatcher as RealLocalSongMatcher

REQUEST_SQL = """
CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT, app TEXT NOT NULL);
CREATE TABLE song_requests (
  title TEXT NOT NULL, artist TEXT, album TEXT, year INTEGER, duration_s INTEGER,
  youtube_video_id TEXT, spotify_track_id TEXT, source TEXT NOT NULL, requested_at TEXT NOT NULL);
"""
WHEN = "2026-10-18T09:00:00+02:00"


class FakeMatcher:
    """LocalSongMatcher by exact (artist, title); artists by name or synonym,
    a "A / B" name by its first artist (as the real one's split proposal)."""

    def __init__(self, songs, artists=()):
        self.songs = songs
        self.artists = [*{s.artist.id: s.artist for s in songs}.values(), *artists]

    def artist(self, name):
        name = name.split(" / ")[0]
        return next((a for a in self.artists
                     if name in (a.name, *[n.strip() for n in (a.synonyms or "").split(",")])), None)

    def match(self, metadata):
        artist = self.artist(metadata["artist_name"] or "")
        return next((s for s in self.songs if artist is not None and s.artist.id == artist.id
                     and s.title == metadata["title"]), None)

    def match_similar(self, metadata, title_guesses=True):
        return None


@pytest.fixture
def env(tmp_path, monkeypatch):
    inbox = tmp_path / "Inbox"
    (inbox / "new").mkdir(parents=True)
    monkeypatch.setattr(pr, "INBOX_DIR", inbox)
    monkeypatch.setattr(pr, "inbox_available", lambda: True)
    monkeypatch.setattr(pr, "load_changes", lambda: [])
    monkeypatch.setattr(fc, "load_changes", lambda: [])

    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    artist = Artist(id=10, name="Elise Trouw")
    boombox = Artist(id=20, name="Бумбокс", synonyms="familyboombox, BoomBox")
    other = Artist(id=30, name="Okean Elzy")
    songs = [Song(id=1, title="Chromatic", artist=artist, youtube_video_id="chrom"),
             Song(id=2, title="Вахтёрам", artist=boombox)]
    session.add_all([*songs, other])
    session.commit()
    matcher = FakeMatcher(songs, [other])
    import utils.discoveries.import_engine as ie
    monkeypatch.setattr(ie, "LocalSongMatcher", lambda _session: matcher)
    descriptions = {}
    monkeypatch.setattr(rc, "fetch_video_description", lambda video_id: descriptions.get(video_id))
    monkeypatch.setattr(rc, "_credits_by_video", {})
    videos = {}
    monkeypatch.setattr(rc, "fetch_video_info", lambda video_id: videos.get(video_id))
    monkeypatch.setattr(rc, "_video_infos", {})
    monkeypatch.setattr(rc, "_api_infos", {})
    return {"inbox": inbox, "session": session, "matcher": matcher, "descriptions": descriptions,
            "videos": videos}


def _request(inbox: Path, name: str, rows, folder: str = "new") -> Path:
    """rows: dicts with title and any of artist, album, year, duration_s,
    youtube_video_id, spotify_track_id, source, requested_at."""
    path = inbox / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    with conn:
        conn.executescript(REQUEST_SQL)
        conn.execute("INSERT INTO request VALUES (1, ?, NULL, 'Leina Radio')", (WHEN,))
        for row in rows:
            row = {"source": "youtube", "requested_at": WHEN, **row}
            conn.execute(f"INSERT INTO song_requests ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                         list(row.values()))
    conn.close()
    return path


def _cases(env):
    requests = pr.read_new_requests()
    return requests, sr.collect_song_request_cases(env["session"], requests, lookups=sr.RequestLookups(env["session"], env["matcher"]))


def _names(inbox: Path, folder: str) -> list:
    directory = inbox / folder
    return sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []


def test_reads_the_table_and_groups_one_song_from_several_files(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db",
             [{"title": "Unseen", "artist": "Elise Trouw", "youtube_video_id": "v1"}])
    _request(env["inbox"], "2026-10-18_11-00-00_002.db",
             [{"title": "unseen", "artist": "ELISE TROUW", "spotify_track_id": "sp1", "source": "spotify",
               "album": "Unseen", "year": 2020, "requested_at": "2026-10-18T11:00:00+02:00"}])

    requests, [case] = _cases(env)

    assert all(r.supported and not r.unknown_tables for r in requests)
    assert case.pending
    assert case.youtube_video_ids == ["v1"] and case.spotify_track_ids == ["sp1"]
    assert case.sources == ["YouTube", "Spotify"]
    assert case.latest.title == "unseen"
    metadata = case.metadata()
    assert metadata["artist_name"] == "ELISE TROUW" and metadata["title"] == "unseen"
    assert metadata["album"] == "Unseen" and metadata["year"] == 2020
    assert metadata["youtube_video_id"] == "v1"
    assert case.metadata("Elise Trouw", "Unseen")["artist_name"] == "Elise Trouw"


def test_a_song_in_the_database_already_is_settled(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [
        {"title": "Chromatic", "artist": "Elise Trouw"},
        {"title": "Some upload title", "artist": None, "youtube_video_id": "chrom"},
    ])

    requests, cases = _cases(env)

    assert [c.status for c in cases] == [rc.ALREADY_IN_DATABASE] * 2
    assert all(c.existing.id == 1 for c in cases)
    moved, left = pr.finish_request_files(requests, cases)
    assert len(moved) == 1 and not left


@pytest.mark.parametrize("channel, expected", [
    ("familyboombox", ("Бумбокс", "Твiй на 100%")),   # the artist's synonym
    ("Some Uploads", ("Бумбокс", "Твiй на 100%")),    # a channel the database doesn't know
    (None, ("Бумбокс", "Твiй на 100%")),
    ("Okean Elzy", None),                              # another artist's channel: left as asked
])
def test_a_channel_and_video_title_suggest_the_artist_from_the_title(env, channel, expected):
    _request(env["inbox"], "2026-10-19_17-50-39_001.db", [{"title": "Бумбокс - Твiй на 100%", "artist": channel}])

    _, [case] = _cases(env)

    assert case.pending
    assert case.suggested == expected


def test_a_known_channel_with_a_title_naming_no_known_artist_suggests_nothing(env):
    _request(env["inbox"], "2026-10-19_17-50-39_001.db", [{"title": "Nobody - Song", "artist": "familyboombox"}])

    _, [case] = _cases(env)

    assert case.suggested is None


@pytest.mark.parametrize("channel, expected", [
    ("familyboombox", ("Бумбокс", "Ангела (feat. Крихітка)")),  # the artist's synonym
    ("Бумбокс", None),                                          # already its name
    ("Okean Elzy", None),
    ("Some Uploads", None),                                     # a channel the database doesn't know
    (None, None),
])
def test_a_title_naming_no_artist_suggests_the_artist_a_synonym_stands_for(env, channel, expected):
    _request(env["inbox"], "2026-10-19_18-12-20_035.db", [{"title": "Ангела (feat. Крихітка)", "artist": channel}])

    _, [case] = _cases(env)

    assert case.pending
    assert case.suggested == expected


@pytest.mark.parametrize("channel, title, expected", [
    # A label's channel, "<artist>: <title>", an artist the database doesn't know yet
    ("Fueled By Ramen", "Travie McCoy: Billionaire ft. Bruno Mars", ("Travie McCoy", "Billionaire ft. Bruno Mars")),
    ("Some Uploads", "Nobody - Song", ("Nobody", "Song")),
    (None, "Nobody - Song", ("Nobody", "Song")),
    ("Some Uploads", "BoomBox: Вахтёрам", ("Бумбокс", "Вахтёрам")),        # spelt as the database does
    ("familyboombox", "Бумбокс: Твiй на 100%", ("Бумбокс", "Твiй на 100%")),
    ("Okean Elzy", "Nobody: Song", None),                                 # a known artist's channel
    ("Some Uploads", "Live at the Royal Albert Hall: Song", None),       # too long to be an artist
    ("Some Uploads", "Song 12:30", None),                                 # no space after the colon
    ("Some Uploads", "Song", None),
])
def test_an_unknown_channel_suggests_the_artist_from_the_title_even_a_new_one(env, channel, title, expected):
    _request(env["inbox"], "2026-10-21_19-26-51_001.db", [{"title": title, "artist": channel}])

    _, [case] = _cases(env)

    assert case.suggested == expected


@pytest.mark.parametrize("channel, title, expected", [
    # A fan channel naming the second artist, the database knowing the first
    ("фан Тіна кароль", "Бумбокс і Тіна Кароль Безодня", ("Бумбокс & Тіна Кароль", "Безодня")),
    ("Some Uploads", "Бумбокс і Okean Elzy Безодня", ("Бумбокс & Okean Elzy", "Безодня")),  # both known
    ("Some Uploads", "BoomBox x Okean Elzy Безодня", ("Бумбокс & Okean Elzy", "Безодня")),  # a synonym
    ("Some Uploads", "Бумбокс, Okean Elzy Безодня", ("Бумбокс & Okean Elzy", "Безодня")),
    ("Some Uploads", "Бумбокс Безодня", ("Бумбокс", "Безодня")),
    (None, "Бумбокс Безодня", ("Бумбокс", "Безодня")),
    ("familyboombox", "Бумбокс Безодня", ("Бумбокс", "Безодня")),  # the artist's own channel
    ("Some Uploads", "Бумбокс і Тіна Кароль Безодня", None),  # where "Тіна Кароль" ends is a guess
    ("фан Тіна кароль", "Тіна Кароль Безодня", None),          # only the channel knows it
    ("Okean Elzy", "Бумбокс Безодня", None),                   # another known artist's channel
    ("Some Uploads", "Бумбокс", ("Бумбокс", "Some Uploads")),  # the whole title is the artist: swapped
    ("Some Uploads", "BoomBox", ("Бумбокс", "Some Uploads")),  # a synonym, as the database spells it
    ("Okean Elzy", "Бумбокс", None),                           # both known
    ("Release", "Бумбокс", None),                              # a generic Topic channel
    ("Some Uploads", "Air", None),                             # a short lone name is a likely title
    ("Some Uploads", "Бумбокс і", None),
    ("Some Uploads", "Air Безодня", None),                     # a short lone name starts many titles
    ("Some Uploads", "Бумбоксы Безодня", None),                # not exactly the name
    ("Some Uploads", "Безодня Бумбокс", ("Бумбокс", "Безодня")),  # ending with one: an uploader's channel
    # only a bracket left for the title: the song's title was the channel
    ("I Follow Rivers", "Бумбокс (La Vie d'Adèle)", ("Бумбокс", "I Follow Rivers")),
    ("Some Uploads", "Бумбокс (Original)", ("Бумбокс", "Some Uploads")),  # brackets aside: swapped
    ("Some Uploads", "Бумбокс (Live)", ("Бумбокс", "Some Uploads (Live)")),  # a version goes to the title
    ("Some Uploads", "Бумбокс Безодня (Official Video)", ("Бумбокс", "Безодня (Official Video)")),
])
def test_a_title_without_a_separator_starting_with_known_artists_suggests_them(env, channel, title, expected):
    env["matcher"].artists.append(Artist(id=40, name="Air"))
    _request(env["inbox"], "2026-10-19_18-21-45_037.db", [{"title": title, "artist": channel}])

    _, [case] = _cases(env)

    assert case.suggested == expected


@pytest.mark.parametrize("channel, title, expected", [
    (None, "Безодня Бумбокс", ("Бумбокс", "Безодня")),
    (None, "Безодня BoomBox", ("Бумбокс", "Безодня")),                 # a synonym
    (None, "Безодня (Live) Okean Elzy", ("Okean Elzy", "Безодня (Live)")),
    (None, "Безодня, Бумбокс", ("Бумбокс", "Безодня")),
    # a channel music.db doesn't know is an uploader's ("sonka1965", 2026-12-01)
    ("Some Uploads", "Безодня Бумбокс", ("Бумбокс", "Безодня")),
    ("Okean Elzy", "Безодня Бумбокс", None),    # a known artist's channel is the likelier artist
    (None, "Бумбокс", None),                    # nothing left for the title
    (None, "(Live) Бумбокс", None),
    (None, "Безодня Air", None),                # a short lone name ends many titles
    (None, "Безодня Бумбоксы", None),           # not exactly the name
    # a guest's credit ends it: "Luis Fonsi" / "Despacito ft. Daddy Yankee" was read
    # "Daddy Yankee" / "Despacito ft.", pre-selected (2026-12-22)
    ("Some Uploads", "Безодня ft. Бумбокс", None),
    ("Some Uploads", "Безодня feat Okean Elzy, Бумбокс", None),
])
def test_a_title_with_no_artist_ending_with_a_known_artist_suggests_it(env, channel, title, expected):
    env["matcher"].artists.append(Artist(id=40, name="Air"))
    _request(env["inbox"], "2026-11-02_00-06-09_071.db", [{"title": title, "artist": channel, "source": "file"}])

    _, [case] = _cases(env)

    assert case.suggested == expected


@pytest.mark.parametrize("artist, title, expected", [
    # Spotify lists the title's guest or remixer among the artists too
    ("Petite Meller, Oslo Green", "Watson (feat. Oslo Green)", ("Petite Meller", "Watson (feat. Oslo Green)")),
    ("Petite Meller, Marlon Hoffstadt", "High Forever - Marlon Hoffstadt Remix",
     ("Petite Meller", "High Forever - Marlon Hoffstadt Remix")),
    ("A, B, C", "Song (feat. C)", ("A, B", "Song (feat. C)")),
    ("Petite Meller, Kalman Chodakiewitz, Eli Shiffman", "In Love With Myself", None),  # all main artists
    ("Oslo Green, Petite Meller", "Watson (feat. Oslo Green)", None),  # the first artist always stays
    # Nothing read out of the title: Spotify's artist is a real credit
    ("Some Uploads", "Бумбокс", None),
    ("Some Uploads", "Бумбокс Безодня", None),
    ("Petite Meller", "Бумбокс - Безодня", None),
])
def test_a_spotify_request_suggests_only_its_artists_without_the_titles_guests(env, artist, title, expected):
    _request(env["inbox"], "2026-11-21_13-43-55_158.db",
             [{"title": title, "artist": artist, "spotify_track_id": "sp5", "source": "spotify"}])

    _, [case] = _cases(env)

    assert case.suggested == expected
    assert case.suggested_from == (rd.SUGGESTED_FROM_SPOTIFY if expected else None)


def test_a_spotify_request_puts_its_track_page_on_the_song(env):
    from utils.discoveries.import_engine import create_song_entry
    env["session"].get(Song, 2).spotify_url = "https://open.spotify.com/album/kept"
    _request(env["inbox"], "2026-11-21_14-01-58_163.db", [
        {"title": "Chromatic", "artist": "Elise Trouw", "spotify_track_id": "sp7", "source": "spotify"},
        {"title": "Вахтёрам", "artist": "Бумбокс", "spotify_track_id": "sp8", "source": "spotify"},
        {"title": "Unseen", "artist": "Elise Trouw", "spotify_track_id": "sp9", "source": "spotify"}])

    _, cases = _cases(env)

    # Found in the database: on the song when it has none, never over another
    assert env["session"].get(Song, 1).spotify_url == "https://open.spotify.com/track/sp7"
    assert env["session"].get(Song, 2).spotify_url == "https://open.spotify.com/album/kept"
    # Added: the new song gets it
    [unseen] = [c for c in cases if c.pending]
    song = create_song_entry(unseen.metadata(), env["session"].get(Artist, 10), env["session"])
    assert song.spotify_url == "https://open.spotify.com/track/sp9"
    # Found by the import (a corrected name): filled in the same way
    from utils.discoveries.import_engine import _backfill_youtube_link
    env["session"].get(Song, 1).spotify_url = None
    _backfill_youtube_link(cases[0].metadata(), env["session"].get(Song, 1))
    assert env["session"].get(Song, 1).spotify_url == "https://open.spotify.com/track/sp7"


def test_a_title_ending_with_its_artist_finds_the_song_in_the_database(env):
    _request(env["inbox"], "2026-11-02_00-06-09_071.db",
             [{"title": "Вахтёрам Бумбокс", "artist": None, "source": "file"}])

    _, [case] = _cases(env)

    assert case.status == rc.ALREADY_IN_DATABASE
    assert case.existing.id == 2


def test_a_title_ending_with_a_known_artist_on_an_unknown_channel_is_split(env):
    # 2026-12-01, "Download (2018.10)": the uploader "sonka1965" / "Zacznij od
    # Bacha Zbigniew Wodecki" - music.db has Zbigniew Wodecki's "Zacznij od Bacha" (#645)
    wodecki = Artist(id=60, name="Zbigniew Wodecki")
    song = Song(id=645, title="Zacznij od Bacha", artist=wodecki)
    env["session"].add(song)
    env["session"].commit()
    env["matcher"].songs.append(song)
    env["matcher"].artists.append(wodecki)
    _request(env["inbox"], "2026-12-01_10-00-00_001.db",
             [{"title": "Zacznij od Bacha Zbigniew Wodecki", "artist": "sonka1965", "youtube_video_id": "bach01"}])

    _, [case] = _cases(env)

    assert case.suggested == ("Zbigniew Wodecki", "Zacznij od Bacha")
    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == 645


def test_a_title_ending_with_a_known_artist_on_a_known_artists_channel_isnt_split(env):
    wodecki = Artist(id=60, name="Zbigniew Wodecki")
    env["matcher"].artists.append(wodecki)

    # Elise Trouw's own upload of a song named after another artist stays hers
    assert rd.suggested_artist_title("Elise Trouw", "Zacznij od Bacha Zbigniew Wodecki", env["matcher"]) is None
    assert rd.suggested_artist_title("sonka1965", "Zacznij od Bacha Zbigniew Wodeck", env["matcher"]) is None  # never fuzzy
    assert rd.suggested_artist_title("Release", "Zacznij od Bacha Zbigniew Wodecki", env["matcher"]) is None


@pytest.mark.parametrize("title, found", [
    # Leina Radio cut the artist off at the first dash; the second starts a
    # description ("K. Pronko - Jestes Lekiem Na Cale Zlo - a great Polish song")
    ("Chromatic - a great song", True),
    # ... but a version is a song of its own: not the plain one
    ("Chromatic - Live", False),
    ("Chromatic - Acoustic Version", False),
])
def test_a_title_with_a_description_after_a_dash_finds_the_song(env, title, found):
    _request(env["inbox"], "2026-11-19_09-40-07_141.db", [{"title": title, "artist": "Elise Trouw"}])

    _, [case] = _cases(env)

    assert (case.status, case.existing and case.existing.id) == (
        (rc.ALREADY_IN_DATABASE, 1) if found else (pr.OPEN, None))


@pytest.mark.parametrize("emade_has_it", [False, True])
def test_known_artists_side_by_side_find_the_song_of_one_of_them(env, emade_has_it):
    """"Fisz Emade" (a Leina Radio request, 2026-11-20) is Fisz and Emade:
    Fisz's song of that title - unless both have one."""
    fisz, emade = Artist(id=40, name="Fisz"), Artist(id=50, name="Emade")
    songs = [Song(id=3, title="30 cm ponad chodnikami", artist=fisz),
             *([Song(id=4, title="30 cm ponad chodnikami", artist=emade)] if emade_has_it else [])]
    env["session"].add_all([*songs, emade])
    env["session"].commit()
    env["matcher"].songs += songs
    env["matcher"].artists += [fisz, emade]
    _request(env["inbox"], "2026-11-20_11-13-48_001.db",
             [{"title": "30 cm ponad chodnikami", "artist": "Fisz Emade"}])

    _, [case] = _cases(env)

    assert (case.status, case.existing and case.existing.id) == (
        (pr.OPEN, None) if emade_has_it else (rc.ALREADY_IN_DATABASE, 3))


def test_a_feat_credit_leaves_the_title_for_the_imports_feat_artists(env):
    _request(env["inbox"], "2026-10-21_19-26-51_001.db",
             [{"title": "Travie McCoy: Billionaire ft. Bruno Mars", "artist": "Fueled By Ramen"}])

    _, [case] = _cases(env)

    metadata = case.metadata(*case.suggested)
    assert (metadata["artist_name"], metadata["title"]) == ("Travie McCoy", "Billionaire")
    assert metadata["feat_artists"] == ["Bruno Mars"]
    assert case.metadata("Elise Trouw", "Unseen")["feat_artists"] == []


def test_a_dash_wins_over_a_colon(env):
    _request(env["inbox"], "2026-10-21_19-26-51_001.db",
             [{"title": "Бумбокс - Live: Твiй на 100%", "artist": "Some Uploads"}])

    _, [case] = _cases(env)

    assert case.suggested == ("Бумбокс", "Live: Твiй на 100%")


def test_the_suggested_split_finds_a_song_in_the_database(env):
    _request(env["inbox"], "2026-10-19_17-50-39_001.db", [{"title": "Бумбокс - Вахтёрам", "artist": "familyboombox"}])

    _, [case] = _cases(env)

    assert case.status == rc.ALREADY_IN_DATABASE
    assert case.existing.id == 2


SNIADANIE_DESCRIPTION = """Provided to YouTube by Grand Imperial / Dwa ognie

Śniadanie · Natalia Przybysz · Fisz Emade Tworzywo

25

Auto-generated by YouTube."""


def _fisz_emade_tworzywo(env, songs=("Ballady", "Radar")):
    """Fisz (with `songs`), Emade, Tworzywo Sztuczne ("Tworzywo"), the duo
    Fisz Emade and Natalia Przybysz (one song) in the database."""
    session, matcher = env["session"], env["matcher"]
    fisz, natalia = Artist(id=40, name="Fisz"), Artist(id=44, name="Natalia Przybysz")
    artists = [fisz, Artist(id=41, name="Emade"), Artist(id=42, name="Tworzywo Sztuczne", synonyms="Tworzywo"),
               Artist(id=43, name="Fisz Emade"), natalia]
    new_songs = [Song(id=40 + i, title=title, artist=fisz) for i, title in enumerate(songs)]
    new_songs.append(Song(id=49, title="Kot", artist=natalia))
    session.add_all([*artists, *new_songs])
    session.commit()
    matcher.artists.extend(artists)
    matcher.songs.extend(new_songs)
    env["descriptions"]["sn1"] = SNIADANIE_DESCRIPTION


@pytest.mark.parametrize("channel", ["Release", "Release - Topic", "Various Artists"])
def test_a_generic_topic_channel_suggests_the_artists_its_description_credits(env, channel):
    _fisz_emade_tworzywo(env)
    _request(env["inbox"], "2026-10-26_16-26-30_031.db",
             [{"title": "Śniadanie", "artist": channel, "youtube_video_id": "sn1"}])

    _, [case] = _cases(env)

    assert case.pending
    assert case.suggested_from == rd.SUGGESTED_FROM_DESCRIPTION
    # Fisz has more songs: first, though the description names Natalia Przybysz first
    assert case.suggestions == [
        ("Fisz / Emade / Tworzywo Sztuczne", "Śniadanie (feat. Natalia Przybysz)"),
        ("Natalia Przybysz", "Śniadanie (feat. Fisz / Emade / Tworzywo Sztuczne)"),
    ]
    metadata = case.metadata(*case.suggested)
    assert metadata["title"] == "Śniadanie" and metadata["feat_artists"] == ["Natalia Przybysz"]
    assert metadata["youtube_video_id"] == "sn1"


def test_the_description_suggestion_finds_a_song_in_the_database(env):
    from utils.database.datatables import AdditionalSongArtist
    _fisz_emade_tworzywo(env, songs=("Śniadanie",))
    env["session"].add_all([AdditionalSongArtist(song_id=40, artist_id=i, role="main") for i in (41, 42, 44)])
    env["session"].commit()
    _request(env["inbox"], "2026-10-26_16-26-30_031.db",
             [{"title": "Śniadanie", "artist": "Release", "youtube_video_id": "sn1"}])

    _, [case] = _cases(env)

    assert case.status == rc.ALREADY_IN_DATABASE
    assert case.existing.id == 40


def test_a_rejected_video_needs_no_description(env, monkeypatch):
    _fisz_emade_tworzywo(env)
    env["session"].add(RejectedSongRequest(artist="Release", title="Śniadanie", youtube_video_id="sn1",
                                           rejected_at=WHEN))
    env["session"].commit()
    monkeypatch.setattr(rc, "fetch_video_description", lambda video_id: pytest.fail("fetched"))
    _request(env["inbox"], "2026-10-26_16-26-30_031.db",
             [{"title": "Sniadanie", "artist": "Release - Topic", "youtube_video_id": "sn1"}])

    _, [case] = _cases(env)

    assert case.status == rc.REJECTED_BEFORE


@pytest.mark.parametrize("artist, title", [
    ("Natalia Przybysz", "Śniadanie"),   # not a generic channel: no fetch
    ("Release", "Obiad"),                # the description credits another title
])
def test_the_description_counts_only_for_a_generic_channel_and_the_same_title(env, artist, title):
    _fisz_emade_tworzywo(env)
    _request(env["inbox"], "2026-10-26_16-26-30_031.db",
             [{"title": title, "artist": artist, "youtube_video_id": "sn1"}])

    _, [case] = _cases(env)

    assert case.pending and case.suggestions == []


GLOW = {"title": "Glow - Lyric Video (English / French)", "channel": "Attic Ocean"}


@pytest.mark.parametrize("row", [
    {"artist": "Glow", "title": "Lyric Video (English / French)"},   # Leina Radio's own split
    {"artist": None, "title": "Glow - Lyric Video (English / French)"},
])
def test_a_junk_only_title_suggests_the_videos_channel_and_title(env, row):
    env["videos"]["QrS48ruO-8U"] = GLOW
    _request(env["inbox"], "2026-10-27_21-09-10_042.db", [{**row, "youtube_video_id": "QrS48ruO-8U"}])

    _, [case] = _cases(env)

    assert case.pending
    assert case.suggested_from == rd.SUGGESTED_FROM_CHANNEL
    assert case.suggestions == [("Attic Ocean", "Glow")]
    assert case.metadata(*case.suggested)["youtube_video_id"] == "QrS48ruO-8U"


def test_the_channel_suggestion_finds_a_song_in_the_database(env):
    env["videos"]["chrom2"] = {"title": "Chromatic - Official Video", "channel": "Elise Trouw"}
    _request(env["inbox"], "2026-10-27_21-09-10_042.db",
             [{"artist": "Chromatic", "title": "Official Video", "youtube_video_id": "chrom2"}])

    _, [case] = _cases(env)

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == 1


def test_a_real_title_needs_no_video_data(env, monkeypatch):
    monkeypatch.setattr(rc, "fetch_video_info", lambda video_id: pytest.fail("fetched"))
    _request(env["inbox"], "2026-10-27_21-09-10_042.db",
             [{"artist": "Attic Ocean", "title": "Glow", "youtube_video_id": "QrS48ruO-8U"}])

    _, [case] = _cases(env)

    assert case.pending and case.suggestions == []


def test_video_data_that_cant_be_had_leaves_the_request_as_it_is(env):
    _request(env["inbox"], "2026-10-27_21-09-10_042.db",
             [{"artist": "Glow", "title": "Lyric Video (English / French)", "youtube_video_id": "gone"}])

    _, [case] = _cases(env)

    assert case.pending and case.suggestions == []


def test_a_name_known_whole_is_not_split(env):
    _fisz_emade_tworzywo(env)

    assert rd._database_spelling("Fisz Emade", env["matcher"]) == "Fisz Emade"
    assert rd._database_spelling("Fisz Unknown", env["matcher"]) == "Fisz Unknown"


def test_rejecting_publishes_it_and_settles_later_requests(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db",
             [{"title": "Unseen", "artist": "Elise Trouw", "youtube_video_id": "v1", "spotify_track_id": "sp1"}])
    requests, [case] = _cases(env)

    rj.reject_song_request(env["session"], case)
    env["session"].commit()

    assert case.status == pr.DECIDED
    [row] = env["session"].query(RejectedSongRequest).all()
    assert (row.artist, row.title, row.youtube_video_id, row.spotify_track_id) == \
        ("Elise Trouw", "Unseen", "v1", "sp1")
    assert row.rejected_at
    assert pr.load_decisions()[case.key]["decision"] == rc.REJECT
    pr.finish_request_files(requests, [case])
    assert _names(env["inbox"], "processed") == ["2026-10-18_10-00-00_001.db"]

    # The same song again: by name, by its video, by its Spotify track
    _request(env["inbox"], "2026-10-18_12-00-00_002.db", [
        {"title": "UNSEEN", "artist": "elise trouw"},
        {"title": "Unseen (Official Video)", "artist": "EliseTrouwVEVO", "youtube_video_id": "v1"},
        {"title": "Unseen - Remastered", "artist": "Elise Trouw", "spotify_track_id": "sp1"},
        {"title": "Other", "artist": "Elise Trouw"},
    ])
    _, cases = _cases(env)

    assert [c.status for c in cases] == [rc.REJECTED_BEFORE] * 3 + [pr.OPEN]


def test_marking_added_records_the_answer(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [{"title": "Unseen", "artist": "Elise Trouw"}])
    _, [case] = _cases(env)

    sr.mark_song_added(env["session"], case, "Elise Trouw", "Unseen (Live)", 4601)

    assert case.status == pr.DECIDED
    assert case.key not in pr.load_decisions()  # only once the song is committed
    env["session"].commit()
    decision = pr.load_decisions()[case.key]
    assert decision["decision"] == rc.ADD
    assert decision["added_as"] == {"artist": "Elise Trouw", "title": "Unseen (Live)", "song_id": 4601}
    # Leina Radio recognises the track it asked about as that song
    [row] = env["session"].query(SettledSongRequest).all()
    assert (row.artist, row.title, row.youtube_video_id, row.song_id) == ("Elise Trouw", "Unseen", None, 4601)


def test_a_song_found_in_the_database_is_recorded_and_settles_later_requests(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [
        {"title": "Chromatic", "artist": "Elise Trouw", "youtube_video_id": "v9"},
        {"title": "CHROMATIC", "artist": "elise trouw", "spotify_track_id": "sp9", "source": "spotify"},
    ])
    _, [case] = _cases(env)
    env["session"].commit()

    assert case.status == rc.ALREADY_IN_DATABASE
    rows = env["session"].query(SettledSongRequest).order_by(SettledSongRequest.id).all()
    assert [(r.artist, r.title, r.youtube_video_id, r.spotify_track_id, r.song_id) for r in rows] == [
        ("Elise Trouw", "Chromatic", "v9", None, 1), ("elise trouw", "CHROMATIC", None, "sp9", 1)]

    # The same request again adds no row; names the matcher can't reconcile,
    # with that video or Spotify track, are the song too
    _request(env["inbox"], "2026-10-18_11-00-00_002.db", [
        {"title": "Chromatic", "artist": "Elise Trouw", "youtube_video_id": "v9"},
        {"title": "[1-01] Chromatic (Main Theme)", "artist": None, "youtube_video_id": "v9"},
        {"title": "Chromatic - 2020 Remaster", "artist": "Elise", "spotify_track_id": "sp9", "source": "spotify"},
        {"title": "Other", "artist": "Elise Trouw"},
    ])
    _, cases = _cases(env)
    env["session"].commit()

    assert [(c.status, c.existing.id if c.existing else None) for c in cases] == \
        [(rc.ALREADY_IN_DATABASE, 1)] * 3 + [(pr.OPEN, None)]
    assert env["session"].query(SettledSongRequest).count() == 4


def test_settled_requests_follow_merged_and_deleted_songs(env):
    session = env["session"]
    session.add_all([SettledSongRequest(title="a", song_id=1, settled_at="x"),
                     SettledSongRequest(title="b", song_id=2, settled_at="x")])
    session.flush()
    session.add_all([SongIdChange(old_song_id=1, new_song_id=7),
                     SongIdChange(old_song_id=2, new_song_id=None)])
    session.commit()

    assert [(r.title, r.song_id) for r in session.query(SettledSongRequest)] == [("a", 7)]


def test_the_backfill_records_requests_settled_before_the_table(env):
    session = env["session"]
    added = Song(id=3, title="Cave Story", artist=Artist(id=40, name="Daisuke Amaya"))
    session.add(added)
    session.commit()
    env["matcher"].songs.append(added)
    env["matcher"].artists.append(added.artist)
    path = _request(env["inbox"], "2026-10-18_10-00-00_001.db", [
        {"title": "Chromatic", "artist": "Elise Trouw"},  # in the database by its names
        {"title": "[1-01] Cave Story (Main Theme)", "artist": None, "source": "phone_file"},  # added as corrected
        {"title": "Вахтёрам Live", "artist": "Бумбокс"},  # added, the song id recorded
        {"title": "Unwanted", "artist": "Elise Trouw"},  # rejected
        {"title": "Skipped", "artist": "Elise Trouw"},  # never decided
    ], folder="processed")
    decisions = {
        "song:" + rc.song_key(None, "[1-01] Cave Story (Main Theme)"):
            {"decision": rc.ADD, "added_as": {"artist": "Daisuke Amaya", "title": "Cave Story"}},
        "song:" + rc.song_key("Бумбокс", "Вахтёрам Live"):
            {"decision": rc.ADD, "added_as": {"artist": "Бумбокс", "title": "Вахтёрам (Live)", "song_id": 2}},
        "song:" + rc.song_key("Elise Trouw", "Unwanted"): {"decision": rc.REJECT},
    }

    assert sr.backfill_settled_requests(session, [pr.read_request_file(path)], decisions,
                                        sr.RequestLookups(env["session"], env["matcher"])) == 3
    session.commit()

    assert sorted((r.title, r.song_id) for r in session.query(SettledSongRequest)) == [
        ("Chromatic", 1), ("[1-01] Cave Story (Main Theme)", 3), ("Вахтёрам Live", 2)]


# ---- requested songs that get deleted ---------------------------------------------------------
# The real case (2026-11-24): two songs requests added on 2026-11-22, deleted by the owner
# with "Delete it anyway" - their settled rows went with them, and Leina Radio, which asks
# for a song only once, showed both tracks as outside the database for good.

NIZZA = ("Зе Інтерв'юер", "5'NIZZA. Анонс. Скоро", "D6Jc9-uyQCc")
CURE = ("Kawa i Awangarda", "The Cure", "GMmTW6I8vjI")
REAL_FILE = "shianman_2026-11-22_12-26-15_013.db"


def _logged_session(env):
    """A session whose deletions are logged in song_id_changes (firing the
    triggers), as music.db's."""
    from utils.database.song_references import register_song_reference_sync

    factory = sessionmaker(bind=env["session"].get_bind())
    register_song_reference_sync(factory)
    return factory()


def _added_on_2026_11_22(env, session) -> dict:
    """Songs #6969 / #6970 as the requests added them, their settled rows, the
    request file in processed/ and the answers in decisions.json; the songs."""
    ze, kawa = Artist(id=6001, name="Зе Інтерв'юер"), Artist(id=6002, name="Kawa i Awangarda")
    songs = {6969: Song(id=6969, title="5'NIZZA. Анонс", artist=ze, youtube_video_id=NIZZA[2]),
             6970: Song(id=6970, title="Muzyka na jesień (The Cure, Talk Talk, Foghorn)", artist=kawa,
                        youtube_video_id=CURE[2])}
    session.add_all(songs.values())
    decisions = {}
    for (artist, title, video), song in zip((NIZZA, CURE), songs.values()):
        session.add(SettledSongRequest(artist=artist, title=title, youtube_video_id=video, song_id=song.id,
                                       settled_at="2026-11-22T15:05:37+01:00"))
        decisions[f"song:{rc.song_key(artist, title)}"] = {
            "decision": rc.ADD, "artist": artist, "title": title, "decided_at": "2026-11-22T15:05:37+01:00",
            "files": [REAL_FILE], "added_as": {"artist": artist, "title": song.title, "song_id": song.id}}
    session.commit()
    _request(env["inbox"], REAL_FILE, [
        {"title": NIZZA[1], "artist": NIZZA[0], "youtube_video_id": NIZZA[2], "duration_s": 223,
         "requested_at": "2026-11-22T12:26:24+01:00"},
        {"title": CURE[1], "artist": CURE[0], "youtube_video_id": CURE[2], "duration_s": 523,
         "requested_at": "2026-11-22T12:26:30+01:00"},
        {"title": "Chromatic", "artist": "Elise Trouw"},  # settled as a song still there
    ], folder="processed")
    (env["inbox"] / pr.DECISIONS_FILE).write_text(json.dumps(decisions, ensure_ascii=False))
    return songs


def _rejected(session) -> list:
    return [(r.artist, r.title, r.youtube_video_id)
            for r in session.query(RejectedSongRequest).order_by(RejectedSongRequest.id)]


def test_deleting_a_requested_song_can_reject_its_requests(env):
    session = _logged_session(env)
    songs = _added_on_2026_11_22(env, session)

    for song_id in (6969, 6970):
        assert rj.reject_settled_requests(session, song_id) == 1
        session.delete(songs[song_id])
    session.commit()

    # The rows reject_song_request() writes, as Leina Radio named them; no settled row left
    assert _rejected(session) == [NIZZA, CURE]
    assert session.query(SettledSongRequest).count() == 0
    assert sorted((c.old_song_id, c.new_song_id) for c in session.query(SongIdChange)) == \
        [(6969, None), (6970, None)]
    decisions = pr.load_decisions()
    nizza = decisions[f"song:{rc.song_key(*NIZZA[:2])}"]
    assert (nizza["decision"], nizza["files"], nizza["deleted_song_id"]) == (rc.REJECT, [REAL_FILE], 6969)
    assert nizza["was_added_as"] == {"artist": NIZZA[0], "title": "5'NIZZA. Анонс", "song_id": 6969}
    # Nothing left to list as deleted, and the video asked for again is rejected before
    assert rj.deleted_song_requests(session) == []
    _request(env["inbox"], "2026-11-25_10-00-00_001.db",
             [{"title": "5'NIZZA. Анонс", "artist": "Зе Інтервʼюер", "youtube_video_id": NIZZA[2]}])
    _, [case] = _cases(env)
    assert case.status == rc.REJECTED_BEFORE
    session.close()


def test_requests_of_songs_deleted_earlier_are_found_and_can_be_rejected(env):
    session = _logged_session(env)
    songs = _added_on_2026_11_22(env, session)
    # Deleted plainly ("Delete it anyway"): the trigger dropped the settled rows
    for song in songs.values():
        session.delete(song)
    session.commit()
    assert session.query(SettledSongRequest).count() == 0
    # Not listed: one merged into a song still there, an older answer without the song id,
    # one rejected since
    decisions = pr.load_decisions()
    decisions["song:" + rc.song_key("Elise Trouw", "Chromatic (Live)")] = {
        "decision": rc.ADD, "added_as": {"artist": "Elise Trouw", "title": "Chromatic (Live)", "song_id": 77}}
    decisions["song:" + rc.song_key("Elise Trouw", "Old")] = {
        "decision": rc.ADD, "added_as": {"artist": "Elise Trouw", "title": "Old"}}
    decisions["song:" + rc.song_key("Elise Trouw", "Unwanted")] = {
        "decision": rc.ADD, "artist": "Elise Trouw", "title": "Unwanted", "added_as": {"song_id": 78}}
    session.add_all([SongIdChange(old_song_id=77, new_song_id=1), SongIdChange(old_song_id=78, new_song_id=None),
                     RejectedSongRequest(artist="Elise Trouw", title="Unwanted", rejected_at="x")])
    session.commit()

    items = rj.deleted_song_requests(session, decisions)

    assert [(i.song_id, i.case.latest.artist, i.case.latest.title, i.case.youtube_video_ids) for i in items] == [
        (6969, NIZZA[0], NIZZA[1], [NIZZA[2]]), (6970, CURE[0], CURE[1], [CURE[2]])]
    assert items[0].added_as["title"] == "5'NIZZA. Анонс"
    assert {r.file_name for i in items for r in i.case.reports} == {REAL_FILE}

    for item in items:
        rj.reject_deleted_song_request(session, item)
    session.commit()

    assert _rejected(session)[1:] == [NIZZA, CURE]
    assert pr.load_decisions()[items[1].case.key]["decision"] == rc.REJECT
    assert pr.load_decisions()[items[1].case.key]["files"] == [REAL_FILE]
    assert rj.deleted_song_requests(session) == []
    session.close()


def test_a_deleted_songs_request_without_its_file_is_listed_by_its_names(env):
    decisions = {"song:" + rc.song_key(*CURE[:2]): {
        "decision": rc.ADD, "artist": CURE[0], "title": CURE[1], "decided_at": "2026-11-22T15:05:37+01:00",
        "files": ["gone_2026-11-22_12-26-15_013.db"], "added_as": {"song_id": 6970}}}

    [item] = rj.deleted_song_requests(env["session"], decisions)

    assert (item.case.latest.artist, item.case.latest.title, item.case.youtube_video_ids) == (CURE[0], CURE[1], [])


def test_a_file_missing_a_required_column_is_rejected(env):
    path = env["inbox"] / "new" / "2026-10-18_10-00-00_001.db"
    conn = sqlite3.connect(str(path))
    with conn:
        conn.execute("CREATE TABLE request (format INTEGER, created_at TEXT, user_name TEXT, app TEXT)")
        conn.execute("INSERT INTO request VALUES (1, ?, NULL, 'Leina Radio')", (WHEN,))
        conn.execute("CREATE TABLE song_requests (title TEXT, artist TEXT)")
    conn.close()

    [request] = pr.read_new_requests()

    assert request.error == "song_requests lacks source, requested_at"


def test_the_automatic_pass_adds_no_song_without_a_rule_of_the_owners(env):
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [{"title": "Unseen", "artist": "Elise Trouw"}])
    _request(env["inbox"], "2026-10-18_10-00-01_002.db", [{"title": "Chromatic", "artist": "Elise Trouw"}])

    songs_before = env["session"].query(Song).count()
    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    assert not result.changes
    assert result.to_review == 1
    assert _names(env["inbox"], "review") == ["2026-10-18_10-00-00_001.db"]
    assert _names(env["inbox"], "processed") == ["2026-10-18_10-00-01_002.db"]
    assert env["session"].query(Song).count() == songs_before
    [request] = pr.read_review_requests()
    [case] = sr.collect_song_request_cases(env["session"], [request], lookups=sr.RequestLookups(env["session"], env["matcher"]))
    pr.load_case_checks([case], 24)
    assert case.auto_note.startswith("adding a song waits for your approval")


@pytest.mark.parametrize("threshold, imports, added", [(0.9, True, True), (0.99, True, False),
                                                       (0.9, False, False)])
def test_a_rule_of_the_owners_adds_a_requested_song_unattended(env, monkeypatch, threshold, imports, added):
    from utils.common import automation_settings
    from utils.discoveries import import_engine
    from utils.ui import prompts

    automation_settings.save_user_rules([{
        "name": "MusicBrainz agrees", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_title_similarity", "op": ">=", "value": threshold},
                       {"fact": "artist_known", "op": "is", "value": True}]}])
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": True, "title_similarity": 0.95, "artist_similarity": 1.0, "mb_score": 100})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    imported = []

    def fake_import(entries):
        assert prompts.unattended_now()  # nobody is asked during the automatic pass
        imported.extend((e.artist, e.title) for e in entries)
        for entry in entries:
            entry.song_id = 4700 if imports else None  # imports=False: the import left it out
    monkeypatch.setattr(import_engine, "run_import_batch", fake_import)
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [{"title": "Unseen", "artist": "Elise Trouw"}])

    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    assert imported == ([("Elise Trouw", "Unseen")] if threshold == 0.9 else [])
    assert result.to_review == (0 if added else 1)
    if added:
        assert 'your rule "MusicBrainz agrees"' in result.changes[0]["text"]
        assert result.changes[0]["song_id"] == 4700
        assert pr.load_decisions()["song:" + rc.song_key("Elise Trouw", "Unseen")]["by"] == "auto"
    else:
        [request] = pr.read_review_requests()
        [case] = sr.collect_song_request_cases(env["session"], [request], lookups=sr.RequestLookups(env["session"], env["matcher"]))
        pr.load_case_checks([case], 24)
        assert ("no rule of yours" if imports else "the import left it out") in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_closest_song_of_artist_score_compares_only_the_artists_own_songs(env, monkeypatch):
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {"found": False})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [{"title": "Chromatic II", "artist": "Elise Trouw"},
                                                         {"title": "Chromatic", "artist": "Okean Elzy"},
                                                         {"title": "Chromatic", "artist": "Nobody Known"}])
    _, cases = _cases(env)
    scores = {(c.latest.artist, c.latest.title): rf.song_request_facts(
        c, c.latest.artist, c.latest.title, {}, env["matcher"], False)["closest_song_of_artist_score"]
        for c in cases}

    # Voo Voo's own "Czas pomyka II" against a requested "czas pomyka" (2026-11-21)
    assert scores[("Elise Trouw", "Chromatic II")] > 0.85
    # Another artist's song of the same title doesn't count, nor an unknown artist
    assert scores[("Okean Elzy", "Chromatic")] == 0.0
    assert scores[("Nobody Known", "Chromatic")] == 0.0


def _musicbrainz_knows(monkeypatch, answers: dict) -> list:
    """check_spelling() answering `answers` ((artist, title) -> result,
    found True added), "found": False for any other pair; the pairs asked."""
    asked = []

    def check_spelling(artist, title):
        asked.append((artist, title))
        answer = answers.get((artist, title))
        return {"found": True, "mb_score": 100, **answer} if answer else {
            "found": False, "corrected_artist": artist, "corrected_title": title}
    monkeypatch.setattr("utils.common.text_utils.check_spelling", check_spelling)
    return asked


def _review_cases(env, rows, channel_first=False):
    """The cases as the review shows them: each given MusicBrainz's suggestion
    right before it's shown (suggest_from_musicbrainz()) - with
    `channel_first`, the channel spelling reading before it, as the review
    does (suggest_from_channel_spelling())."""
    _request(env["inbox"], "2026-11-25_10-00-00_001.db", rows)
    cases = sr.collect_song_request_cases(env["session"], pr.read_new_requests(), lookups=sr.RequestLookups(env["session"], env["matcher"]),
                                          fetch=False)
    lookups = rm.MusicBrainzLookups()
    for case in cases:
        (channel_first and rd.suggest_from_channel_spelling(case, env["matcher"])) or \
            rm.suggest_from_musicbrainz(case, env["matcher"], lookups)
    return cases


def test_musicbrainz_suggests_a_swap_of_artists_the_database_doesnt_know(env, monkeypatch):
    # 2026-11-25: "Moya - Godspeed You! Black Emperor" on cosmicguitars came swapped
    _musicbrainz_knows(monkeypatch, {("Godspeed You! Black Emperor", "Moya"): {
        "artist_similarity": 1.0, "title_similarity": 1.0,
        "mb_artist": "Godspeed You! Black Emperor", "mb_title": "Moya"}})

    [case] = _review_cases(env, [{"title": "Godspeed You! Black Emperor", "artist": "Moya",
                                  "youtube_video_id": "gybeMoya001"}])

    assert case.suggested == ("Godspeed You! Black Emperor", "Moya")
    assert case.suggested_from == rm.SUGGESTED_FROM_MUSICBRAINZ_SWAP
    assert case.pending  # a suggestion only, nothing settled by it


@pytest.mark.parametrize("cached_recording", [True, False])
def test_musicbrainz_suggests_the_artist_a_title_starts_with(env, monkeypatch, cached_recording):
    # 2026-11-25: "Behnam37" (a channel) / "Sylvie Vartan L'amour c'est comme
    # une cigarette"; check_spelling() found the title, nothing used its artist.
    # cached_recording False: an answer cached before it kept mb_artist
    title = "Sylvie Vartan L'amour c'est comme une cigarette"
    joined = {"artist_similarity": 0.2, "title_similarity": 0.82,
              "corrected_artist": "Behnam37", "corrected_title": "L’amour c’est comme une cigarette"}
    if cached_recording:
        joined |= {"mb_artist": "Sylvie Vartan", "mb_title": "L’amour c’est comme une cigarette"}
    asked = _musicbrainz_knows(monkeypatch, {
        ("Behnam37", title): joined,
        ("Sylvie Vartan", "L'amour c'est comme une cigarette"): {"artist_similarity": 1.0, "title_similarity": 1.0}})

    [case] = _review_cases(env, [{"title": title, "artist": "Behnam37"}])

    assert case.suggested == ("Sylvie Vartan", "L'amour c'est comme une cigarette")
    assert case.suggested_from == rm.SUGGESTED_FROM_MUSICBRAINZ_TITLE
    if cached_recording:  # no lookup but the request's own (and the swap's)
        assert ("Sylvie Vartan", "L'amour c'est comme une cigarette") not in asked


def _channel_review_cases(env, monkeypatch, rows, channels):
    """The cases as the review shows them (fetch=False before, as the
    collection would have found nothing for them): each given the channel
    spelling reading right before it's shown, then MusicBrainz's.
    `channels`: video id -> its channel."""
    _musicbrainz_knows(monkeypatch, {})
    for video_id, channel in channels.items():
        env["videos"][video_id] = {"title": "whatever", "channel": channel}
    return _review_cases(env, rows, channel_first=True)


def test_a_stylised_spelling_of_the_channel_name_is_offered_as_the_artist(env, monkeypatch):
    # 2026-12-10 (shianman_2026-12-10_10-24-22_038.db): the band's real name
    # is the channel's, the ã / ão endings a joke; the review offered only
    # add / correct / reject / skip
    from agent_cli import request_review as rr
    from utils.ui import inbox_request_review as review

    [case] = _channel_review_cases(env, monkeypatch, [
        {"title": "Vãsaraš atostogaš", "artist": "Šventinão bankuchenão", "youtube_video_id": "OVN0qDpWof0"}],
        {"OVN0qDpWof0": "Šventinis bankuchenas"})

    assert case.suggested == ("Šventinis bankuchenas", "Vãsaraš atostogaš")
    assert case.suggested_from == rd.SUGGESTED_FROM_CHANNEL_SPELLING
    assert case.pending  # a suggestion only, nothing settled by it
    assert rr.song_case_json(env["session"], case)["looks_like"] == [{"artist": "Šventinis bankuchenas",
                                                      "title": "Vãsaraš atostogaš"}]
    assert review._song_request_choices(case)[0].value == (
        review._ADD_SUGGESTED, ("Šventinis bankuchenas", "Vãsaraš atostogaš"))


@pytest.mark.parametrize("artist, channel", [
    ("Zas", "Dat Guy"),  # an uploader's channel
    ("Isjunk Sviesa", "BETABU ir KO"),
    ("Kina", "Kino"),  # too short to tell two names from a spelling
    ("Brodka", "Brodka - Topic"),  # the artist's own channels, the same name
    ("Myslovitz", "MyslovitzVEVO"),
    ("Okean Elzy", "Okean Elzi"),  # an artist the database knows is no spelling
    ("Sylwia Grzeszczak i Liber", "Sylwia Grzeszczak"),  # one artist of a joint credit
])
def test_the_channel_name_isnt_offered_for_an_unrelated_or_the_same_name(env, monkeypatch, artist, channel):
    [case] = _channel_review_cases(env, monkeypatch, [
        {"title": "Some Song", "artist": artist, "youtube_video_id": "vidChannel1"}], {"vidChannel1": channel})

    assert case.suggested_from != rd.SUGGESTED_FROM_CHANNEL_SPELLING
    assert not rd.channel_spelling_reading(artist, channel, env["matcher"])


def test_the_channel_spelling_reading_without_a_topic_suffix(env):
    assert rd.channel_spelling_reading("Šventinão bankuchenão", "Šventinis bankuchenas - Topic",
                                       env["matcher"]) == "Šventinis bankuchenas"


def test_musicbrainz_suggests_nothing_when_it_has_the_request_as_asked_or_only_unlike(env, monkeypatch):
    asked = _musicbrainz_knows(monkeypatch, {
        ("Still Corners", "The Trip"): {"artist_similarity": 1.0, "title_similarity": 1.0,
                                        "mb_artist": "Still Corners", "mb_title": "The Trip"},
        # Swapped, but only a similar name: no suggestion
        ("Some Long Title", "Nobody"): {"artist_similarity": 0.7, "title_similarity": 1.0}})

    cases = _review_cases(env, [{"title": "The Trip", "artist": "Still Corners"},
                                {"title": "Some Long Title", "artist": "Nobody"}])

    assert [c.suggested for c in cases] == [None, None]
    assert ("The Trip", "Still Corners") not in asked  # as asked: no swap asked about


def test_only_the_review_asks_musicbrainz_for_a_suggestion(env, monkeypatch):
    asked = _musicbrainz_knows(monkeypatch, {})
    _request(env["inbox"], "2026-11-25_10-00-00_001.db", [{"title": "Godspeed You! Black Emperor", "artist": "Moya"}])

    [case] = sr.collect_song_request_cases(env["session"], pr.read_new_requests(), lookups=sr.RequestLookups(env["session"], env["matcher"]), fetch=False)

    assert case.suggested is None and asked == []


def test_a_known_artist_gets_no_musicbrainz_suggestion(env, monkeypatch):
    asked = _musicbrainz_knows(monkeypatch, {})

    [case] = _review_cases(env, [{"title": "Okean Elzy Something", "artist": "Elise Trouw"}])

    assert case.suggested is None and asked == []


def test_musicbrainz_not_answering_leaves_its_facts_unknown(env, monkeypatch):
    # 2026-11-25: AURORA's "Forgotten Love" got musicbrainz_found False from
    # a 503, so "MusicBrainz agrees" couldn't hold; unknown says so instead
    from utils.common import automation_settings
    from utils.discoveries import import_engine
    from utils.common.text_utils import MUSICBRAINZ_UNREACHABLE

    automation_settings.save_user_rules([{
        "name": "Not on MusicBrainz", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_found", "op": "is", "value": False}]}])
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": None, "error": MUSICBRAINZ_UNREACHABLE, "corrected_artist": artist,
        "corrected_title": title, "corrected": False})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    monkeypatch.setattr(import_engine, "run_import_batch", lambda entries: pytest.fail("imported"))
    _request(env["inbox"], "2026-11-25_10-00-00_001.db", [
        {"title": "Forgotten Love", "artist": "AURORA", "youtube_video_id": "TPUFd7cv9q8"}])

    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    assert result.to_review == 1
    [case] = sr.collect_song_request_cases(env["session"], pr.read_review_requests(), lookups=sr.RequestLookups(env["session"], env["matcher"]))
    facts = rf.song_request_facts(case, "AURORA", "Forgotten Love", {}, env["matcher"], False)
    assert [facts[f] for f in ("musicbrainz_found", "musicbrainz_title_similarity",
                               "musicbrainz_artist_similarity", "musicbrainz_score")] == [None] * 4
    pr.load_case_checks([case], 24)
    assert "MusicBrainz couldn't be reached" in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_a_title_all_in_lower_case_is_added_as_musicbrainz_spells_it(env, monkeypatch):
    from utils.common import automation_settings
    from utils.discoveries import import_engine

    automation_settings.save_user_rules([{
        "name": "MusicBrainz agrees", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_title_similarity", "op": ">=", "value": 0.9},
                       {"fact": "closest_song_of_artist_score", "op": "<=", "value": 0.84}]}])
    # "Ócean Eyes": an accent apart, MusicBrainz still agrees on the title as
    # stored; "Ocean Eyes (Remix)" would not (see the "(∆) Breezeblocks" test)
    spellings = {"unseen": "Unseen", "ocean eyes": "Ócean Eyes"}
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": True, "title_similarity": 1.0, "artist_similarity": 1.0, "mb_score": 100,
        "corrected_title": spellings.get(title, title)})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    imported = []

    def fake_import(entries):
        imported.extend((e.artist, e.title) for e in entries)
        for entry in entries:
            entry.song_id = 4700
    monkeypatch.setattr(import_engine, "run_import_batch", fake_import)
    _request(env["inbox"], "2026-10-18_10-00-00_001.db", [{"title": "unseen", "artist": "Elise Trouw"},
                                                         {"title": "ocean eyes", "artist": "Elise Trouw"},
                                                         {"title": "Chromatic II", "artist": "Elise Trouw"}])

    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    # Only the case differs: MusicBrainz's spelling; more than that (an accent): as asked.
    # "Chromatic II" is too like the artist's own "Chromatic": left for review.
    assert sorted(imported) == [("Elise Trouw", "Unseen"), ("Elise Trouw", "ocean eyes")]
    assert result.to_review == 1
    automation_settings.CONFIG_PATH.unlink()


@pytest.mark.parametrize("migration, table, insert, stamp", [
    ("0015_rejected_song_requests.sql", "rejected_song_requests", "(title) VALUES ('t')", "rejected_at"),
    ("0024_settled_song_requests.sql", "settled_song_requests", "(title, song_id) VALUES ('t', 1)", "settled_at"),
])
def test_migration_matches_the_model(tmp_path, migration, table, insert, stamp):
    """migrations/music/0015 and 0024 give the same columns as create_all()."""
    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    if table == "settled_song_requests":  # its trigger is on song_id_changes (0009)
        conn.executescript((repo_root / "migrations" / "music" / "0009_song_id_changes.sql").read_text())
    conn.executescript((repo_root / "migrations" / "music" / migration).read_text())
    migrated = {row[1]: (row[2], bool(row[3])) for row in conn.execute(f"PRAGMA table_info({table})")}
    conn.execute(f"INSERT INTO {table} {insert}")
    assert conn.execute(f"SELECT {stamp} FROM {table}").fetchone()[0]
    conn.close()

    engine = create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    Base.metadata.create_all(engine)
    modelled = {c["name"]: (str(c["type"]), not c["nullable"])
                for c in inspect(engine).get_columns(table)}
    assert {name: nullable for name, (_, nullable) in migrated.items() if name != "id"} == \
        {name: nullable for name, (_, nullable) in modelled.items() if name != "id"}


# ==================== "Preuzeti (2018.05)", 2026-11-22 ====================

@pytest.mark.parametrize("artist, title, song_id", [
    ("The Paper Kites", "Bloom lyrics", 3758),
    ("Pokahontaz ft. Bob One", "Czarne lustra prod. White House", 3742),
    ("dylan.pl", "dylan.pl: Adam dał imiona zwierzętom (Bob Dylan's 'Man Gave Names to All the Animals')", 6971),
    ("Pezet", "Pezet: Szósty zmysł", 3800),
])
def test_a_title_with_request_junk_is_found_in_the_database(env, artist, title, song_id):
    session = env["session"]
    kites, pokahontaz, dylan, pezet = (Artist(name=n) for n in ("The Paper Kites", "Pokahontaz", "dylan.pl", "Pezet"))
    session.add_all([Song(id=3758, title="Bloom", artist=kites), Song(id=3742, title="Czarne lustra", artist=pokahontaz),
                     Song(id=6971, title="Adam dał imiona zwierzętom", artist=dylan),
                     Song(id=3800, title="Szósty zmysł", artist=pezet)])
    _credit(session, 3742, "Bob One")
    session.commit()
    _request(env["inbox"], "2026-11-22_12-26-15_013.db", [{"title": title, "artist": artist}])

    [case] = sr.collect_song_request_cases(session, pr.read_new_requests(),
                                           lookups=sr.RequestLookups(session, RealLocalSongMatcher(session)), fetch=False)

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song_id


@pytest.mark.parametrize("title, expected", [
    ("Bloom lyrics", "Bloom"),
    ("Czarne lustra prod. White House", "Czarne lustra"),
    ("Sam (prod. Gibbs)", "Sam"),
    ("Adam dał imiona zwierzętom (Bob Dylan's 'Man Gave Names to All the Animals')", "Adam dał imiona zwierzętom"),
    # Left alone: a version, a word that only starts like "prod", nothing left
    ("Song (Live)", "Song (Live)"),
    ("Prodigy Rising", "Prodigy Rising"),
    ("Lyrics", "Lyrics"),
])
def test_title_without_request_junk(title, expected):
    assert rd.title_without_request_junk(title, "Someone") == expected


def _song_rule(env, monkeypatch, spellings):
    """The owner's "MusicBrainz agrees" rule, check_spelling() answering
    `spellings` ((artist, title) -> its result), and a fake import; the
    (artist, title) pairs imported."""
    from utils.common import automation_settings
    from utils.discoveries import import_engine

    automation_settings.save_user_rules([{
        "name": "MusicBrainz agrees", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_title_similarity", "op": ">=", "value": 0.99},
                       {"fact": "musicbrainz_artist_similarity", "op": ">=", "value": 0.99},
                       {"fact": "closest_song_of_artist_score", "op": "<=", "value": 0.84}]}])
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": True, "mb_score": 100, **spellings[(artist, title)]})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    imported = []

    def fake_import(entries):
        imported.extend((e.artist, e.title) for e in entries)
        for entry in entries:
            entry.song_id = 4700
    monkeypatch.setattr(import_engine, "run_import_batch", fake_import)
    return imported


def test_the_artist_is_added_as_musicbrainz_spells_it_with_the_title(env, monkeypatch):
    # "nina simone" was added as a new artist in lower case, the title as MusicBrainz spells it
    from utils.common import automation_settings
    imported = _song_rule(env, monkeypatch, {
        ("nina simone", "my baby just cares for me"): {
            "title_similarity": 1.0, "artist_similarity": 1.0,
            "corrected_artist": "Nina Simone", "corrected_title": "My Baby Just Cares for Me"},
        ("elise trouw", "unseen"): {"title_similarity": 1.0, "artist_similarity": 1.0,
                                    "corrected_artist": "Elise Trouw", "corrected_title": "Unseen"},
        ("alt-J", "Breezeblocks"): {"title_similarity": 1.0, "artist_similarity": 1.0,
                                    "corrected_artist": "alt‐J", "corrected_title": "Breezeblocks"}})
    _request(env["inbox"], "2026-11-22_12-26-15_013.db", [
        {"title": "my baby just cares for me", "artist": "nina simone", "youtube_video_id": "eYSbUOoq4Vg"},
        {"title": "unseen", "artist": "elise trouw"},
        {"title": "Breezeblocks", "artist": "alt-J"}])

    ia.auto_resolve(env["session"], pr.read_new_requests())

    assert sorted(imported) == [("Elise Trouw", "Unseen"),  # as the database spells it
                                ("Nina Simone", "My Baby Just Cares for Me"),
                                ("alt-J", "Breezeblocks")]  # not MusicBrainz's Unicode hyphen
    automation_settings.CONFIG_PATH.unlink()


def test_a_title_musicbrainz_has_without_its_symbols_waits_for_the_owner(env, monkeypatch):
    # "(∆) Breezeblocks" rated 1.0 against MusicBrainz's "Breezeblocks"
    # (normalized forms) and was added with the "(∆)"
    from utils.common import automation_settings
    imported = _song_rule(env, monkeypatch, {
        ("alt-J", "(∆) Breezeblocks"): {"title_similarity": 1.0, "artist_similarity": 1.0,
                                        "corrected_artist": "alt‐J", "corrected_title": "Breezeblocks"}})
    _request(env["inbox"], "2026-11-22_12-26-15_013.db", [
        {"title": "(∆) Breezeblocks", "artist": "alt-J", "youtube_video_id": "rVeMiVU77wo"}])

    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    assert imported == [] and result.to_review == 1
    [case] = sr.collect_song_request_cases(env["session"], pr.read_review_requests(), lookups=sr.RequestLookups(env["session"], env["matcher"]))
    facts = rf.song_request_facts(case, "alt-J", "(∆) Breezeblocks", {}, env["matcher"], False)
    assert facts["musicbrainz_title_similarity"] < 0.9
    automation_settings.CONFIG_PATH.unlink()


def test_the_automatic_pass_keeps_a_file_whose_other_songs_it_added_for_the_one_left(env, monkeypatch):
    # The pass added 4 of shianman_2026-11-25_13-00-00_014.db's songs; the
    # file went on to review/ for the rest, as it must
    from utils.common import automation_settings
    from utils.discoveries import import_engine

    automation_settings.save_user_rules([{
        "name": "MusicBrainz agrees", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_title_similarity", "op": ">=", "value": 0.99}]}])
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": True, "title_similarity": 0.5 if title == "Opposites" else 1.0, "artist_similarity": 1.0,
        "mb_score": 100})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)

    def fake_import(entries):
        for i, entry in enumerate(entries):
            entry.song_id = 4700 + i
    monkeypatch.setattr(import_engine, "run_import_batch", fake_import)
    _request(env["inbox"], "shianman_2026-11-25_13-00-00_014.db",
             [{"title": "Plesem sama", "artist": "Detour"}, {"title": "Opposites", "artist": "Mandalay"},
              {"title": "Ništa", "artist": "Sassja"}])

    result = ia.auto_resolve(env["session"], pr.read_new_requests())

    assert len([c for c in result.changes if c["kind"] == "song_request"]) == 2
    assert result.to_review == 1
    assert _names(env["inbox"], "review") == ["shianman_2026-11-25_13-00-00_014.db"]
    assert _names(env["inbox"], "processed") == []
    automation_settings.CONFIG_PATH.unlink()


# ==================== 2026-11-26 review round ====================

def _reject(env, name, rows, when="2026-11-25T18:41:04+01:00"):
    requests = [pr.read_request_file(_request(env["inbox"], name, rows, folder="valid"))]
    cases = sr.collect_song_request_cases(env["session"], requests, lookups=sr.RequestLookups(env["session"], env["matcher"]), fetch=False)
    for case in cases:
        rj.reject_song_request(env["session"], case)
    env["session"].commit()
    pr.finish_request_files(requests, cases)
    decisions = json.loads((env["inbox"] / pr.DECISIONS_FILE).read_text())
    for case in cases:
        decisions[case.key]["decided_at"] = when
    (env["inbox"] / pr.DECISIONS_FILE).write_text(json.dumps(decisions))
    return cases


def test_a_rejection_reopened_is_asked_about_again(env):
    # The owner's ids 10-12 and the Mik4000 mix, rejected on 2026-11-25/26 by
    # mistake (mixes are added since): undone from the menu
    _reject(env, "shianman_2026-11-23_17-16-56_213.db",
            [{"title": "Masayoshi Takanaka mix", "artist": "babotokki", "youtube_video_id": "ldzbvjLbz3Y"}])
    _reject(env, "shianman_2026-11-23_18-19-37_214.db",
            [{"title": "Cigarettes & Materia", "artist": "RRR", "youtube_video_id": "rIm8UvzdDHk"}],
            when="2026-11-25T18:41:10+01:00")
    session = env["session"]
    # A row no decision names (written by hand, say) is listed on its own
    session.add(RejectedSongRequest(artist="Nobody", title="Lone Row", youtube_video_id="lone0000001",
                                    rejected_at="2026-11-01T10:00:00+01:00"))
    session.commit()

    items = rj.rejected_requests(session)

    assert [(i.artist, i.title, i.youtube_video_ids) for i in items] == [
        ("RRR", "Cigarettes & Materia", ["rIm8UvzdDHk"]),
        ("babotokki", "Masayoshi Takanaka mix", ["ldzbvjLbz3Y"]),
        ("Nobody", "Lone Row", ["lone0000001"])]
    assert items[0].rejected_at.startswith("2026-11-25T18:41:10")

    moved = rj.reopen_rejected_requests(session, [items[1], items[2]], today="2026-11-26")

    assert moved == ["shianman_2026-11-23_17-16-56_213.db"]
    assert [(r.artist, r.title) for r in session.query(RejectedSongRequest)] == [("RRR", "Cigarettes & Materia")]
    decisions = pr.load_decisions()
    assert "song:babotokki|masayoshi takanaka mix" not in decisions
    assert decisions["song:rrr|cigarettes materia"]["decision"] == rc.REJECT
    reopened = json.loads((env["inbox"] / "decisions_reopened_2026-11-26.json").read_text())
    assert reopened["song:babotokki|masayoshi takanaka mix"]["decision"] == rc.REJECT
    assert reopened["song:babotokki|masayoshi takanaka mix"]["reopened_at"]
    assert _names(env["inbox"], "review") == ["shianman_2026-11-23_17-16-56_213.db"]
    assert _names(env["inbox"], "processed") == ["shianman_2026-11-23_18-19-37_214.db"]

    # The next review asks about it; nothing settles it as rejected before -
    # nor a later request of its video the automatic pass reads
    [case] = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    assert case.pending
    _request(env["inbox"], "2026-11-26_12-00-00_300.db",
             [{"title": "takanaka mix", "artist": "babotokki", "youtube_video_id": "ldzbvjLbz3Y"}])
    result = ia.auto_resolve(session, pr.read_new_requests())
    assert result.to_review == 1 and _names(env["inbox"], "review") == [
        "2026-11-26_12-00-00_300.db", "shianman_2026-11-23_17-16-56_213.db"]


def test_full_album_offer_for_a_request_as_long_as_a_mix(env):
    _request(env["inbox"], "2026-11-26_10-00-00_001.db", [
        {"title": "WINDOWS XP", "artist": "Mik4000", "duration_s": 3600},
        {"title": "Masayoshi Takanaka mix", "artist": "babotokki"},  # no length: offered, not first
        {"title": "Lofi Remix", "artist": "babotokki"},
        {"title": "Short Mix", "artist": "babotokki", "duration_s": 240},
        {"title": "Unseen", "artist": "Elise Trouw"},
    ])
    _, cases = _cases(env)

    assert [rc.full_album_offer(c) for c in cases] == [True, None, False, False, False]
    metadata = cases[1].metadata(full_album=True)
    assert metadata["full_album"] is True and metadata.title == "Masayoshi Takanaka mix"
    assert "full_album" not in cases[1].metadata()


def _mb_artists(monkeypatch, known: set) -> list:
    from utils.common import musicbrainz_artists
    asked = []
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: asked.append(name) or name in known)
    monkeypatch.setattr(musicbrainz_artists, "cached_answer", lambda name: None)
    return asked


def test_a_work_title_with_a_colon_under_real_artists_is_not_split(env, monkeypatch):
    # 2026-11-26: "Sandfall Interactive and Lorien Testard" / "Clair Obscur:
    # Expedition 33" was suggested as "Clair Obscur - Expedition 33" ("the
    # title starts with the artist"); MusicBrainz's Clair Obscur is another band
    asked = _musicbrainz_knows(monkeypatch, {("Clair Obscur", "Expedition 33"): {
        "artist_similarity": 1.0, "title_similarity": 0.3, "mb_artist": "Clair Obscur", "mb_title": "Lumière"}})
    _mb_artists(monkeypatch, set())

    [case] = _review_cases(env, [{"title": "Clair Obscur: Expedition 33",
                                  "artist": "Sandfall Interactive and Lorien Testard"}])

    assert case.suggested is None
    assert ("Sandfall Interactive and Lorien Testard", "Clair Obscur: Expedition 33") in asked
    # A label's or a channel's name still has the colon read: "Travie McCoy: Billionaire"
    assert rd.suggested_artist_title("Fueled By Ramen", "Travie McCoy: Billionaire", env["matcher"]) == (
        "Travie McCoy", "Billionaire")


def test_a_colon_split_under_real_artists_needs_musicbrainz_to_have_the_recording(env, monkeypatch):
    _musicbrainz_knows(monkeypatch, {("Lorien Testardo", "Lumière"): {
        "artist_similarity": 1.0, "title_similarity": 1.0}})
    _mb_artists(monkeypatch, set())

    [case] = _review_cases(env, [{"title": "Lorien Testardo: Lumière", "artist": "Sandfall Interactive and Friends"}])

    assert case.suggested == ("Lorien Testardo", "Lumière")
    assert case.suggested_from == rm.SUGGESTED_FROM_MUSICBRAINZ_TITLE


def test_a_dash_prefix_and_a_label_suffix_dont_make_a_suggestion(env, monkeypatch):
    # 2026-11-26: "Ella Baila Sola" / "- Eslabon Armado y Peso Pluma - DEL
    # Records 2023" was suggested as artist "- Eslabon Armado y Peso Pluma",
    # title "DEL Records 2023"; it is the two artists' "Ella Baila Sola"
    session = env["session"]
    request = {"title": "- Eslabon Armado y Peso Pluma - DEL Records 2023", "artist": "Ella Baila Sola"}
    assert rd.without_label_parts(request["title"]) == "Eslabon Armado y Peso Pluma"
    assert rd.without_label_parts("APT.") == "APT."

    # music.db knowing neither: MusicBrainz has the swap
    _musicbrainz_knows(monkeypatch, {("Eslabon Armado y Peso Pluma", "Ella Baila Sola"): {
        "artist_similarity": 0.93, "title_similarity": 1.0}})
    _mb_artists(monkeypatch, set())
    [case] = _review_cases(env, [request])
    assert case.suggested == ("Eslabon Armado y Peso Pluma", "Ella Baila Sola")
    assert case.suggested_from == rm.SUGGESTED_FROM_MUSICBRAINZ_SWAP

    # Knowing both artists, the swap comes from music.db, joined by "&"
    for artist_id, name in ((5080, "Eslabon Armado"), (5081, "Peso Pluma")):
        artist = Artist(id=artist_id, name=name)
        session.add(artist)
        env["matcher"].artists.append(artist)
    session.commit()
    assert rd.suggested_artist_title(request["artist"], request["title"], env["matcher"]) == (
        "Eslabon Armado & Peso Pluma", "Ella Baila Sola")


@pytest.mark.parametrize("channel, base", [
    ("PomplamooseMusic", "Pomplamoose"), ("OfficialClutch", "Clutch"), ("Clutch Official", "Clutch"),
    ("Official Clutch", "Clutch"), ("AdeleVEVO", "Adele"), ("Pomplamoose Music", "Pomplamoose"),
    ("Clutch", None), ("Musician", None), ("Officially", None), ("Music", None), ("TV", None)])
def test_channel_base_name(channel, base):
    assert rd.channel_base_name(channel) == base


def test_a_known_artists_channel_with_an_affix_suggests_the_artist(env, monkeypatch):
    # 2026-11-26: "PomplamooseMusic" and "OfficialClutch" weren't recognised
    session = env["session"]
    for artist_id, name in ((2963, "Pomplamoose"), (5075, "Clutch")):
        artist = Artist(id=artist_id, name=name)
        session.add(artist)
        env["matcher"].artists.append(artist)
    session.commit()

    assert rd.suggested_artist_title("PomplamooseMusic", "Mister Sandman", env["matcher"]) == (
        "Pomplamoose", "Mister Sandman")
    assert rd.suggested_artist_title("OfficialClutch", "Electric Worry", env["matcher"]) == ("Clutch", "Electric Worry")
    # A channel of no known artist: only MusicBrainz (the review) may tell
    asked = _mb_artists(monkeypatch, {"Vulfpeck"})
    _musicbrainz_knows(monkeypatch, {})
    [case] = _review_cases(env, [{"title": "Dean Town", "artist": "VulfpeckMusic"}])
    assert case.suggested == ("Vulfpeck", "Dean Town")
    assert case.suggested_from == rm.SUGGESTED_FROM_MUSICBRAINZ_CHANNEL
    assert asked == ["Vulfpeck"]


def test_musicbrainz_lookups_are_capped_per_case_and_stop_when_it_doesnt_answer(env, monkeypatch):
    from utils.common.text_utils import MUSICBRAINZ_UNREACHABLE
    asked = []
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: asked.append(
        (artist, title)) or {"found": False, "corrected_artist": artist, "corrected_title": title})
    _mb_artists(monkeypatch, set())
    title = "One Two Three Four Five Six Seven Eight"

    cases = _review_cases(env, [{"title": title, "artist": "SomeChannel1"}])

    assert cases[0].suggested is None and len(asked) == rm.SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS

    asked.clear()
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: asked.append(
        (artist, title)) or {"found": None, "error": MUSICBRAINZ_UNREACHABLE})
    lookups = rm.MusicBrainzLookups()
    for case in cases * 3:
        case.suggested = None
        rm.suggest_from_musicbrainz(case, env["matcher"], lookups)
    assert len(asked) == 1 and lookups.unreachable


def _rule_adds_everything(monkeypatch, env):
    from utils.common import automation_settings
    automation_settings.save_user_rules([{
        "name": "Everything", "question": "song_request", "on": True,
        "conditions": [{"fact": "requests", "op": ">=", "value": 1}]}])
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": True, "artist_similarity": 1.0, "title_similarity": 1.0, "mb_score": 100,
        "corrected_artist": artist, "corrected_title": title})
    monkeypatch.setattr(type(env["matcher"]), "best_guesses", lambda self, entry, limit, min_score: [],
                        raising=False)
    imported = []
    from utils.discoveries import import_engine

    def run_import_batch(entries):
        for entry in entries:
            entry.song_id = 7018 + len(imported)
            imported.append(entry)
    monkeypatch.setattr(import_engine, "run_import_batch", run_import_batch)
    return imported


def test_one_pass_doesnt_add_a_song_twice_under_a_bands_two_names(env, monkeypatch):
    # 2026-11-26 10:19: #7018 "Bajaga i Instruktori - Moji drugovi" and #7019
    # "Bajaga - Moji drugovi", both added by "MusicBrainz agrees" in one run
    from utils.common import automation_settings
    session = env["session"]
    for artist_id, name in ((4201, "Bajaga i Instruktori"), (4872, "Bajaga")):
        artist = Artist(id=artist_id, name=name)
        session.add(artist)
        env["matcher"].artists.append(artist)
    session.commit()
    imported = _rule_adds_everything(monkeypatch, env)
    _request(env["inbox"], "shianman_2026-11-25_23-02-17_249.db", [
        {"title": "Moji drugovi -", "artist": "Bajaga i Instruktori", "youtube_video_id": "lQTd3-YvBaY"}])
    _request(env["inbox"], "shianman_2026-11-25_23-02-17_250.db", [
        {"title": "Moji drugovi", "artist": "Bajaga", "youtube_video_id": "B9y7UX3wUow"}])

    result = ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Bajaga i Instruktori", "Moji drugovi")]
    assert result.to_review == 1 and _names(env["inbox"], "review") == ["shianman_2026-11-25_23-02-17_250.db"]
    [case] = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    pr.load_case_checks([case], 24)
    assert "another request of this run" in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_the_pass_doesnt_add_a_title_an_artist_of_a_related_name_has(env, monkeypatch):
    from utils.common import automation_settings
    session = env["session"]
    band = Artist(id=4201, name="Bajaga i Instruktori")
    session.add_all([band, Song(id=7018, title="Moji drugovi", artist=band)])
    session.commit()
    env["matcher"].artists.append(band)
    imported = _rule_adds_everything(monkeypatch, env)
    _request(env["inbox"], "2026-11-26_11-00-00_001.db", [
        {"title": "Moji drugovi", "artist": "Bajaga", "youtube_video_id": "B9y7UX3wUow"},
        {"title": "Ruski voz", "artist": "Bajaga"}])

    result = ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Bajaga", "Ruski voz")]
    assert result.to_review == 1
    automation_settings.CONFIG_PATH.unlink()


def test_the_pass_doesnt_add_a_title_an_artist_ending_the_requested_name_has(env, monkeypatch):
    # 2026-12-01, "Download (2018.10)": "Carlos Santana - Bella" was added as a
    # new artist next to "Santana - Bella" (#675)
    from utils.common import automation_settings
    session = env["session"]
    santana = Artist(id=675, name="Santana")
    session.add_all([santana, Song(id=675, title="Bella", artist=santana)])
    session.commit()
    env["matcher"].artists.append(santana)
    imported = _rule_adds_everything(monkeypatch, env)
    _request(env["inbox"], "2026-12-01_10-00-00_001.db", [
        {"title": "Bella", "artist": "Carlos Santana", "youtube_video_id": "bella01"},
        {"title": "Oye Como Va", "artist": "Carlos Santana"}])

    result = ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Carlos Santana", "Oye Como Va")]
    assert result.to_review == 1
    cases = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    [case] = [c for c in cases if c.latest.title == "Bella"]
    pr.load_case_checks([case], 24)
    assert '"Santana" (#675) has "Bella" already' in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_an_artist_found_normally_isnt_related_by_the_end_of_its_name(env, monkeypatch):
    from utils.common import automation_settings
    session = env["session"]
    santana, carlos = Artist(id=675, name="Santana"), Artist(id=676, name="Carlos Santana")
    session.add_all([santana, carlos, Song(id=675, title="Bella", artist=santana)])
    session.commit()
    env["matcher"].artists.extend([santana, carlos])
    imported = _rule_adds_everything(monkeypatch, env)
    _request(env["inbox"], "2026-12-01_10-00-00_001.db", [
        {"title": "Bella", "artist": "Carlos Santana", "youtube_video_id": "bella01"}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Carlos Santana", "Bella")]
    automation_settings.CONFIG_PATH.unlink()


def test_the_pass_leaves_a_request_by_a_name_several_artists_go_by(env, monkeypatch):
    # 2026-12-01: "Rondo" (Lithuanian) was credited to "Рондо" (Russian, Latin form "Rondo")
    from utils.common import automation_settings
    session = env["session"]
    russian = Artist(id=307, name="Рондо", name_latin="Rondo")
    lithuanian = Artist(id=5113, name="Rondo")
    session.add_all([russian, lithuanian])
    session.commit()
    env["matcher"].artists.extend([russian, lithuanian])
    imported = _rule_adds_everything(monkeypatch, env)
    _request(env["inbox"], "2026-12-01_10-00-00_001.db", [
        {"title": "Margarita", "artist": "Rondo", "youtube_video_id": "rondo01"},
        {"title": "Moji drugovi", "artist": "Bajaga"}])

    result = ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Bajaga", "Moji drugovi")]
    assert result.to_review == 1
    cases = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    [case] = [c for c in cases if c.latest.title == "Margarita"]
    pr.load_case_checks([case], 24)
    assert case.auto_note == 'several artists go by "Rondo": Рондо (#307), Rondo (#5113)'
    automation_settings.CONFIG_PATH.unlink()


def test_related_artist_names():
    assert rs.related_artist_names("Bajaga", "Bajaga i Instruktori")
    assert rs.related_artist_names("BAJAGA I INSTRUKTORI", "bajaga")
    assert not rs.related_artist_names("Bajaga", "Bajagan")
    assert not rs.related_artist_names("Air", "Air Supply")  # too short to tell
    assert not rs.related_artist_names("Bajaga", "Ruski voz")
    assert not rs.related_artist_names("Carlos Santana", "Santana")  # only for an unknown artist
    assert rs.related_keys("carlos santana", "santana", ending=True)
    assert not rs.related_keys("the air", "air", ending=True)  # too short to tell


def test_a_label_part_needs_its_year():
    assert rd.without_label_parts("Jimmy Eat World - Broken Records") == "Jimmy Eat World - Broken Records"
    assert rd.without_label_parts("Song - Fueled By Ramen Records (2008)") == "Song"


# ==================== Leina Radio's 59 songs, 2026-12-02 ====================

def _real_cases(env, rows, fetch=False, name="shianman_2026-12-02_10-00-00_001.db"):
    _request(env["inbox"], name, rows)
    session = env["session"]
    return sr.collect_song_request_cases(session, pr.read_new_requests(), lookups=sr.RequestLookups(session, RealLocalSongMatcher(session)),
                                         fetch=fetch)


def _credit(session, song_id, name, role="feat"):
    from utils.database.datatables import AdditionalSongArtist
    session.add(AdditionalSongArtist(song_id=song_id, artist=Artist(name=name), role=role))


def _add(session, artist, *titles, **kw):
    row = Artist(name=artist, **kw)
    songs = [Song(title=t, artist=row) for t in titles]
    session.add_all([row, *songs])
    session.commit()
    return songs[0] if songs else row


@pytest.mark.parametrize("artist, title, settled", [
    # Only the spaces differ ("rokenrol" / "rok en rol")
    ("Električni orgazam", "Igra rokenrol cela Jugoslavija", True),
    # A word censored with stars
    ("Pidżama Porno", "Bułgarskie centrum hu***y", True),
    # Not across artists, nor for a short title
    ("Riblja Čorba", "Igra rokenrol cela Jugoslavija", False),
    ("Električni orgazam", "Rokenrol", False),
    ("Pidżama Porno", "Hu***y", False),
])
def test_a_title_differing_in_spaces_or_censored_is_the_artists_song(env, artist, title, settled):
    session = env["session"]
    orgazam = _add(session, "Električni orgazam", "Igra rok en rol cela Jugoslavija", "Rok en rol")
    porno = _add(session, "Pidżama Porno", "Bułgarskie Centrum Hujozy", "Hujozy")
    _add(session, "Riblja Čorba", "Lutka sa naslovne strane")

    [case] = _real_cases(env, [{"title": title, "artist": artist}])

    assert (case.status == rc.ALREADY_IN_DATABASE) == settled
    if settled:
        assert case.existing.id in (orgazam.id, porno.id)
        assert case.existing.artist.name == artist


def test_a_channel_starting_with_a_known_artists_latin_form_settles_the_request(env):
    session = env["session"]
    song = _add(session, "松原みき", "真夜中のドア/Stay With Me", name_latin="Miki Matsubara")

    [case] = _real_cases(env, [{"title": "真夜中のドア〜stay with me", "artist": 'Miki Matsubara Official "stay with me"',
                                "youtube_video_id": "mayonaka01"}])

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id
    assert case.suggested == ("松原みき", "真夜中のドア〜stay with me")
    assert case.suggested_from == rd.SUGGESTED_FROM_CHANNEL_START


def test_known_at_channel_start_needs_an_affix_or_a_quoted_title(env):
    session = env["session"]
    _add(session, "松原みき", "真夜中のドア/Stay With Me", name_latin="Miki Matsubara")
    matcher = RealLocalSongMatcher(session)
    assert rd.known_at_channel_start('Miki Matsubara Official "stay with me"', matcher).name == "松原みき"
    assert rd.known_at_channel_start("Miki Matsubara (cover)", matcher).name == "松原みき"
    assert rd.known_at_channel_start("Miki Matsubara Fans", matcher) is None
    assert rd.known_at_channel_start("Miki Matsubara", matcher) is None


def test_videos_with_a_title_naming_no_song_are_requests_of_their_own(env):
    # Three Rick and Morty videos read as "Official Soundtrack" were one case (2026-12-25)
    session = env["session"]
    known = _add(session, "Rick and Morty", "Official Soundtrack")
    row = {"artist": "Rick and Morty", "title": "Official Soundtrack"}
    rejected, waiting = _real_cases(env, [{**row, "youtube_video_id": f"rickmorty0{i}"} for i in (1, 2)])
    assert rejected.key == "song:rick and morty|official soundtrack|rickmorty01" and rejected.pending
    rj.reject_song_request(session, rejected)
    session.commit()

    first, second = _real_cases(env, [], name="again.db")
    assert (first.status, second.pending) == (rc.REJECTED_BEFORE, True)
    [item] = rj.rejected_requests(session)
    assert (item.key, len(item.rows)) == (rejected.key, 1)
    # Without a video the names are all there is
    [named] = [c for c in _real_cases(env, [row], name="named.db") if not c.youtube_video_ids]
    assert named.existing.id == known.id


def test_a_generic_titles_decision_saved_under_its_names_still_counts(env):
    session = env["session"]
    session.add(RejectedSongRequest(artist="Rick and Morty", title="Official Soundtrack",
                                    youtube_video_id="rickmorty01", rejected_at="2026-12-25"))
    session.commit()
    [item] = rj.rejected_requests(session, {"song:rick and morty|official soundtrack": {
        "decision": rc.REJECT, "artist": "Rick and Morty", "title": "Official Soundtrack"}})
    assert item.entry is not None and len(item.rows) == 1


@pytest.mark.parametrize("title, generic", [
    ("Official Soundtrack", True), ("OST", True), ("Original Motion Picture Soundtrack", True),
    ("Official Music Video", True), ("The Soundtrack", True),
    ("Score", False), ("Motion Picture Soundtrack", False), ("Official", False), ("Video", False),
    ("Audio", False), ("Video Killed the Radio Star", False), (None, False),
])
def test_is_generic_title(title, generic):
    assert rc.is_generic_title(title) is generic


def test_a_stored_version_the_request_doesnt_name_isnt_preselected(env):
    session = env["session"]
    song = _add(session, "Alphaville", "Big in Japan")
    song.version_kind, song.version_label = "extended", "Extended 12'' Version"
    session.commit()

    plain, extended = _real_cases(env, [
        {"artist": "Alphaville", "title": title, "youtube_video_id": f"biginjapan{i}"}
        for i, title in enumerate(["BIG IN JAPAN", "Big in Japan (Extended Version)"])])

    assert plain.possible[0].id == song.id and "Extended 12" in plain.possible_doubt
    assert not rs.possible_doubt(extended, song, rs.ArtistNames(session), fetch=False)


def test_a_part_numbered_otherwise_is_offered(env):
    session = env["session"]
    _add(session, "Jean‐Michel Jarre", "Oxygène (Part 4)", "Oxygène, Part IV", "Oxygène, Part V")
    cases = _real_cases(env, [{"artist": "Jean‐Michel Jarre", "title": f"Oxygene, Pt. {n}",
                               "youtube_video_id": f"oxygene000{n}"} for n in (4, 5, 6)])
    assert [case.possible and case.possible[0].title for case in cases] == [
        "Oxygène (Part 4)", "Oxygène, Part V", None]
    assert all(case.pending for case in cases)


def test_a_channels_glued_name_is_no_spelling_of_the_artist(env):
    matcher = RealLocalSongMatcher(env["session"])
    assert rd.channel_spelling_reading("David A. Stewart", "DaveStewartVEVO", matcher) is None
    assert rd.channel_spelling_reading("David A. Stewart", "Dave Stewart", matcher) == "Dave Stewart"


def test_a_works_name_before_a_known_artist_is_no_title(env):
    session = env["session"]
    _add(session, "ISLAND", "Octopus")
    matcher = RealLocalSongMatcher(session)
    assert rd.suggested_artist_title("Crash Twinsanity Soundtrack", "Twinsanity Island", matcher) is None
    assert rd.suggested_artist_title("sonka1965", "Octopus Island", matcher) == ("ISLAND", "Octopus")


def test_an_album_before_the_requests_title_isnt_the_song(env):
    session = env["session"]
    album_song = _add(session, "Michael Jackson", "Thriller")
    row = {"title": "Thriller - Wanna Be Startin' Somethin'", "artist": "Michael Jackson",
           "youtube_video_id": "wannabe0001"}
    [case] = _real_cases(env, [row])
    assert case.status != rc.ALREADY_IN_DATABASE

    song = Song(title="Wanna Be Startin' Somethin'", artist=album_song.artist)
    session.add(song)
    session.commit()
    [case] = _real_cases(env, [row])
    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id


def test_an_artist_and_title_halves_of_one_title_settle_as_that_song(env):
    session = env["session"]
    song = _add(session, "Ленинград", "В Питере — пить")

    [case] = _real_cases(env, [{"title": "пить", "artist": "В Питере", "youtube_video_id": "qUnF9oPMFSU"}])

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id
    assert case.suggested_from == rd.SUGGESTED_FROM_JOINED


@pytest.mark.parametrize("artist, title, titles", [
    ("Love", "Me", ["Love - Me"]),                         # too short: only offered
    ("Hold", "On tight", ["Hold - On tight", "Hold On Tight"]),  # two songs have it
])
def test_halves_of_a_short_or_shared_title_arent_settled(env, artist, title, titles):
    session = env["session"]
    for i, joined in enumerate(titles):
        _add(session, f"Band {i}", joined)

    [case] = _real_cases(env, [{"title": title, "artist": artist}])

    assert case.pending
    assert (case.possible is not None) == (len(titles) == 1)


def test_a_title_resembling_its_artist_offers_the_self_titled_song_first(env):
    session = env["session"]
    song = _add(session, "Defekt Muzgó", "Defekt Muzgó", "Inny")

    [case] = _real_cases(env, [{"title": "Defekt mózgu", "artist": "Defekt Muzgó", "youtube_video_id": "KoMQIcKIR7U"}])

    assert case.pending and case.possible[0].id == song.id
    from utils.ui import inbox_request_review as review
    first = review._song_request_choices(case)[0]
    assert first.value == (review._SAME_SONG, song)

    sr.settle_as_song(session, case, song)
    session.commit()
    assert song.youtube_video_id == "KoMQIcKIR7U"
    assert session.query(SettledSongRequest).filter_by(song_id=song.id).count() == 1
    assert pr.load_decisions()[case.key]["added_as"]["song_id"] == song.id


def _library(monkeypatch, *files):
    """files: (duration_s, song, path) or with (tag artist, tag title) after them."""
    from utils.database import files_index
    by_length = {}
    for duration, song, path, *tags in files:
        by_length.setdefault(duration, []).append((song.id, path, *(tags or (None, None))))
    monkeypatch.setattr(files_index, "song_files_by_length", lambda db_path=None: by_length)


@pytest.mark.parametrize("artist, title, length, offered, doubted", [
    # The mp3 is the asked video's rip: named alike, as long to a second (2026-12-22)
    ("Dante2Sparda", "X/1999 eX dream (opening theme song)", 295, "eX dream", False),
    ("Dante2Sparda", "X/1999 eX dream (opening theme song)", 296, "eX dream", False),
    ("Dante2Sparda", "X/1999 eX dream (opening theme song)", 300, None, False),   # another recording
    ("Dante2Sparda", "X/1999 eX dream (opening theme song)", None, None, False),
    ("Dante2Sparda", "X/1999 other theme", 295, None, False),
    ("CalgryFlame", "Adiemus", 325, "Adiemus", False),            # an uploader, the same title
    ("Okean Elzy", "Adiemus", 325, None, False),                  # a known artist's own song
    ("CalgryFlame", "Adiemus II", 325, None, False),
])
def test_a_library_file_named_alike_and_as_long_offers_its_song(env, monkeypatch, artist, title, length, offered,
                                                                doubted):
    session = env["session"]
    dream, adiemus = _add(session, "Myuji", "eX dream"), _add(session, "Karl Jenkins", "Adiemus")
    _library(monkeypatch, (295, dream, "12. List/X - eX dream (opening theme song).mp3", "X", "eX dream"),
             (325, adiemus, "12. List/Karl Jenkins - Adiemus.mp3"))
    monkeypatch.setattr("utils.common.musicbrainz_artists.artist_on_musicbrainz", lambda name: False)

    [case] = _real_cases(env, [{"title": title, "artist": artist, "duration_s": length, "youtube_video_id": "v1"}])

    assert case.pending  # only offered, never settled
    assert (case.possible and case.possible[0].title) == offered
    assert bool(case.possible_doubt) == doubted


# 2027-01-01: each was in the database, offered nothing and added again
@pytest.mark.parametrize("stored, artist, title, length, offered, doubted", [
    (("Paramore", "Rose\u2010Colored Boy"), "ROSÉ", "Colored Boy", None, True, True),     # a known artist's name
    (("Paramore", "Rose\u2010Colored"), "ROSÉ", "Colored", None, False, False),            # too short a title
    (("Kool & the Gang", "Summer Madness"), "KoolandthegangShow", "Summer Madness", None, True, False),
    (("Kool & the Gang", "Summer Madness"), "SomebodyShow", "Summer Madness", None, False, False),
    (("David Wise", "Stickerbrush Symphony [Donkey Kong Country 2]"), "Jigashi",
     "[Donkey Kong 2 OST] Stickerbrush Symphony", None, True, False),
    (("Sonny Rollins", "Lust for Life"), "Jigashi", "Lust For Life [HD]", None, False, False),  # no brackets there
    (("Motörhead", "God Was Never on Your Side"), "Kuchen1298", "Motrhead God was never on your Side", 262, True, True),
    (("Motörhead", "God Was Never on Your Side"), "Kuchen1298", "Motrhead God was never on your Side", 290, False, False),
    (("Motörhead", "God Was Never on Your Side"), "Kuchen1298", "Motrhead God was never on your Side", None, False, False),
    (("Freeland", "Borderline"), "Jigashi", "Borderline song", 260, False, False),         # one word says little
    (("Force of Nature", "Just Forget"), "ROSÉ", "Just Forget (OST) . Track 01", 260, True, True),
    (("Force of Nature", "Just Forget"), "ROSÉ", "Just Forget (Alan Walker Remix)", 260, False, False),
])
def test_a_song_found_by_a_part_of_its_names_is_offered(env, monkeypatch, stored, artist, title, length, offered, doubted):
    from utils.database.datatables import YoutubeVideoDuration
    session = env["session"]
    _add(session, "ROSÉ", "APT.")
    song = _add(session, *stored)
    song.youtube_video_id = "stored"
    session.add(YoutubeVideoDuration(video_id="stored", duration_s=260))
    session.commit()
    _library(monkeypatch)
    monkeypatch.setattr("utils.common.musicbrainz_artists.artist_on_musicbrainz", lambda name: False)

    [case] = _real_cases(env, [{"title": title, "artist": artist, "duration_s": length, "youtube_video_id": "v1"}])

    assert case.pending  # only offered, never settled
    assert (case.possible is not None and case.possible[0].id == song.id) == offered
    assert bool(case.possible_doubt) == doubted


def test_two_songs_of_the_title_as_long_offer_none(env, monkeypatch):
    session = env["session"]
    first, second = _add(session, "Force of Nature", "Just Forget"), _add(session, "Somebody", "Just Forget")
    _library(monkeypatch, (260, first, "a.mp3"), (261, second, "b.mp3"))

    [case] = _real_cases(env, [{"title": "Just Forget Full", "artist": "Jigashi", "duration_s": 260}])

    assert case.pending and case.possible is None


def test_two_songs_files_named_alike_and_as_long_offer_none(env, monkeypatch):
    session = env["session"]
    one, two = _add(session, "Myuji", "eX dream"), _add(session, "Someone Else", "eX dream")
    _library(monkeypatch, (295, one, "X - eX dream.mp3"), (295, two, "other/X - eX dream.mp3"))
    [case] = _real_cases(env, [{"title": "X/1999 eX dream", "artist": "Dante2Sparda", "duration_s": 295}])
    assert case.possible is None


@pytest.mark.parametrize("artist, title, length, offered", [
    # A video title "<song> - <what it is from>": the request's artist is the song (2026-12-23)
    ("World Of Sloth", "SMT if... (PSX OST)", 135, "World Of Sloth"),
    ("World Of Sloth", "SMT if... (PSX OST)", 140, None),
    ("World Of Sloth", "SMT if... (PSX OST)", None, None),
    ("Okean Elzy", "SMT if... (PSX OST)", 135, None),   # a known artist, not the song's title
    ("Sloth", "SMT if... (PSX OST)", 135, None),
])
def test_a_request_whose_artist_is_the_title_of_a_file_as_long_offers_its_song(env, monkeypatch, artist, title,
                                                                                length, offered):
    session = env["session"]
    _add(session, "Okean Elzy", "Obijmy")
    song = _add(session, "Shin Megami Tensei if OST", "World Of Sloth")
    _library(monkeypatch, (134, song, "13. List/Shin Megami Tensei if OST - World Of Sloth.mp3"))
    [case] = _real_cases(env, [{"title": title, "artist": artist, "duration_s": length}])
    assert case.pending
    assert (case.possible and case.possible[0].title) == offered
    assert not case.possible_doubt


@pytest.mark.parametrize("path, stored", [
    ("13. List/Janusz-Laskowski-Lato-72go.mp3", "Lato-72go"),
    ("13. List/Janusz Laskowski - Lato 72-go.mp3", "Lato 72-go"),
])
def test_a_number_written_with_its_ending_or_apart_names_the_file(env, monkeypatch, path, stored):
    # 2026-12-23: "LATO 72" / "go - 2005 r. Autor" was all the review offered
    song = _add(env["session"], "Janusz Laskowski", stored)
    env["videos"]["v1"] = {"title": "185 - LATO 72 - go - 2005 r. [ OFFICIAL Audio - 2013 r.] Autor - Janusz Laskowski",
                           "channel": "Janusz Laskowski"}
    _library(monkeypatch, (185, song, path))
    [case] = _reviewed_cases(env, [{"title": "LATO 72 - go - 2005 r. Autor", "artist": "185", "duration_s": 185,
                                    "youtube_video_id": "v1"}])
    assert _first_choice_is(case, song)
    assert case.suggestions == []


@pytest.mark.parametrize("length, kind", [
    (441, "extended"),
    (300, None),     # no file as long: the song itself
    (None, None),
])
def test_the_version_whose_file_is_as_long_is_offered_instead_of_the_song(env, monkeypatch, length, kind):
    # 2026-12-23: the studio "Lost Again" was offered for its 12" mix
    session = env["session"]
    plain = _add(session, "Yello", "Lost Again", "Lost Again")
    [extended] = [song for song in plain.artist.songs if song is not plain]
    extended.version_kind, extended.version_label, extended.version_of = "extended", "extended version", plain.id
    session.commit()
    _library(monkeypatch, (440, extended, "13. List/Yello - Lost Again (extended version).mp3"))
    [case] = _real_cases(env, [{"title": "Extended 12", "artist": "Yello ~ Lost Again", "duration_s": length}])
    assert case.pending and case.possible[0].version_kind == kind


@pytest.mark.parametrize("title, stored_as, offered", [
    ("The Bay", None, None),                       # names no version: not the remix as long as it
    ("The Bay (Erol Alkan Remix)", "plain", "remix"),  # the remix's file stored as the plain song
])
def test_a_file_as_long_never_changes_which_version_is_asked_for(env, monkeypatch, title, stored_as, offered):
    session = env["session"]
    plain = _add(session, "Metronomy", "The Bay", "The Bay")
    [remix] = [song for song in plain.artist.songs if song is not plain]
    remix.version_kind, remix.version_label, remix.version_of = "remix", "Erol Alkan Remix", plain.id
    session.commit()
    _library(monkeypatch, (232, plain if stored_as else remix, "Metronomy - The Bay.mp3"))
    song = remix if offered else plain
    [case] = _real_cases(env, [{"title": title, "artist": "Metronomy", "duration_s": 232}])
    assert rs.recording_as_long(case, (song, "why"), rs.LibraryFiles(session)) == (song, "why")


def test_a_song_whose_own_file_is_as_long_is_kept_beside_its_version(env, monkeypatch):
    session = env["session"]
    plain = _add(session, "Yello", "Lost Again", "Lost Again")
    [live] = [song for song in plain.artist.songs if song is not plain]
    live.version_kind = "live"
    session.commit()
    _library(monkeypatch, (300, plain, "Yello - Lost Again.mp3"), (301, live, "Yello - Lost Again (live).mp3"))
    [case] = _real_cases(env, [{"title": "Extended live", "artist": "Yello ~ Lost Again", "duration_s": 300}])
    assert rs.recording_as_long(case, (plain, "why"), rs.LibraryFiles(session)) == (plain, "why")


@pytest.mark.parametrize("title, offered", [
    ("Chillin' (Original Extended Mix)", True),   # 2026-12-23: only 3 s shorter than the stored one
    ("Chillin' (Extended Version)", True),
    ("Chillin' (Todd Terje Extended Mix)", False),
    ("Chillin' (Club Mix)", False),
])
def test_the_songs_own_longer_mix_is_offered_not_pre_selected(env, title, offered):
    song = _add(env["session"], "Modjo", "Chillin’")
    [case] = _real_cases(env, [{"title": title, "artist": "Modjo", "duration_s": 291}])
    assert case.pending
    assert (case.possible is not None and case.possible[0].id == song.id) == offered
    if offered:
        assert case.possible_doubt and not _first_choice_is(case, song)


def test_an_unreadable_library_index_offers_none(env, monkeypatch):
    from utils.database import files_index

    def broken(db_path=None):
        raise sqlite3.OperationalError("no such table: files")
    monkeypatch.setattr(files_index, "song_files_by_length", broken)
    [case] = _real_cases(env, [{"title": "X/1999 eX dream", "artist": "Dante2Sparda", "duration_s": 295}])
    assert case.pending and case.possible is None


@pytest.mark.parametrize("title", ["Zupełnie inna piosenka", "Defekt"])
def test_a_title_unlike_its_artist_offers_no_song(env, title):
    _add(env["session"], "Defekt Muzgó", "Defekt Muzgó")
    [case] = _real_cases(env, [{"title": title, "artist": "Defekt Muzgó"}])
    assert case.pending and case.possible is None


def test_a_title_with_a_cover_credit_and_by_its_artist_offers_the_artists_song_first(env):
    # 2026-12-09: CeZik's "Ona tańczy dla mnie (jazz cover) by CeZik" was
    # offered to be added next to its #382 "Ona tańczy dla mnie"
    session = env["session"]
    weekend = _add(session, "Weekend")
    song = _add(session, "CeZik", "Ona tańczy dla mnie", "Inna piosenka")
    song.covered_artist_id = weekend.id
    session.commit()

    [case] = _real_cases(env, [{"title": "Ona tańczy dla mnie (jazz cover) by CeZik", "artist": "CeZik",
                                "youtube_video_id": "YdXr6epIwF0", "duration_s": 184}])

    assert case.pending and case.possible[0].id == song.id
    from utils.ui import inbox_request_review as review
    assert review._song_request_choices(case)[0].value == (review._SAME_SONG, song)


@pytest.mark.parametrize("title", [
    "Zupełnie inna piosenka (jazz cover) by CeZik",  # another title
    "Ona tańczy dla mnie (jazz cover) by Weekend",   # "by" someone else
])
def test_a_cover_credited_title_naming_no_song_of_the_artist_offers_none(env, title):
    _add(env["session"], "CeZik", "Ona tańczy dla mnie")
    [case] = _real_cases(env, [{"title": title, "artist": "CeZik"}])
    assert case.pending and case.possible is None


def test_a_cover_credited_title_of_two_songs_offers_none(env):
    _add(env["session"], "CeZik", "Ona tańczy dla mnie", "Ona tańczy dla mnie!")
    [case] = _real_cases(env, [{"title": "Ona tańczy dla mnie (jazz cover) by CeZik", "artist": "CeZik"}])
    assert case.pending and case.possible is None


def test_the_automatic_pass_leaves_a_request_that_may_be_a_song(env, monkeypatch):
    from utils.common import automation_settings
    session = env["session"]
    song = _add(session, "Defekt Muzgó", "Defekt Muzgó")
    import utils.discoveries.import_engine as ie
    monkeypatch.setattr(ie, "LocalSongMatcher", RealLocalSongMatcher)
    imported = _rule_adds_everything(monkeypatch, env)
    monkeypatch.setattr(RealLocalSongMatcher, "best_guesses", lambda self, entry, limit, min_score: [])
    _request(env["inbox"], "2026-12-02_10-00-00_001.db", [{"title": "Defekt mózgu", "artist": "Defekt Muzgó"}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert imported == []
    [case] = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, RealLocalSongMatcher(session)),
                                           fetch=False)
    pr.load_case_checks([case], 24)
    assert f"#{song.id}" in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_a_title_of_junk_only_neither_crashes_nor_is_added(env, monkeypatch):
    # 2026-12-18: "Defekt Muzgó" / "(HQ)" cleans to no title - matching it
    # raised a TypeError that stopped the automatic pass for every file
    from utils.common import automation_settings
    from utils.ui import inbox_request_review as rr
    session = env["session"]
    _add(session, "Defekt Muzgó", "Dzieci")
    import utils.discoveries.import_engine as ie
    monkeypatch.setattr(ie, "LocalSongMatcher", RealLocalSongMatcher)
    imported = _rule_adds_everything(monkeypatch, env)
    monkeypatch.setattr(RealLocalSongMatcher, "best_guesses", lambda self, entry, limit, min_score: [])
    _request(env["inbox"], "2026-12-18_10-00-00_001.db", [{"title": "(HQ)", "artist": "Defekt Muzgó",
                                                          "youtube_video_id": "2bWEk5_uBak", "duration_s": 155}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert imported == []
    [case] = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, RealLocalSongMatcher(session)),
                                           fetch=False)
    pr.load_case_checks([case], 24)
    assert case.pending and case.auto_note == "it has no artist or no title to be added as"
    rs.offer_named_song(case, rs.ArtistNames(session), rs.TitleIndex(session))
    values = [choice.value for choice in rr._song_request_choices(case)]
    assert rr._ADD not in values and rr._ADD_FULL_ALBUM not in values  # nothing to add it as
    automation_settings.CONFIG_PATH.unlink()


def test_a_request_naming_a_live_version_isnt_the_studio_song_pre_selected(env, monkeypatch):
    # 2026-12-18: "Nullizmatyka - Chyba ją znałem [Live Session]" was offered
    # the studio song #1479 first; the owner added the live version
    from utils.common import automation_settings
    from utils.ui import inbox_request_review as rr
    session = env["session"]
    _add(session, "Nullizmatyka", "Chyba ją znałem", "Inna")
    import utils.discoveries.import_engine as ie
    monkeypatch.setattr(ie, "LocalSongMatcher", RealLocalSongMatcher)
    imported = _rule_adds_everything(monkeypatch, env)
    monkeypatch.setattr(RealLocalSongMatcher, "best_guesses", lambda self, entry, limit, min_score: [])
    _request(env["inbox"], "2026-12-18_10-00-00_001.db", [{"title": "Chyba ją znałem [Live Session]",
                                                          "artist": "Nullizmatyka", "youtube_video_id": "live1"}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert imported == []  # nor settled as the studio song
    studio = session.query(Song).filter_by(title="Chyba ją znałem").one()
    assert studio.youtube_video_id is None
    [case] = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, RealLocalSongMatcher(session)),
                                           fetch=False)
    assert case.pending and case.possible[0] is studio
    assert case.possible_doubt == 'the request names a live version, "Live Session"; this is the studio song'
    values = [choice.value for choice in rr._song_request_choices(case)]
    assert values[0] == rr._ADD and (rr._SAME_SONG, studio) in values  # offered, not first
    automation_settings.CONFIG_PATH.unlink()


@pytest.mark.parametrize("video, on_musicbrainz", [
    ({"title": "Rick Astley - Never Gonna Give You Up (Official Video) (4K Remaster)", "channel": "Rick Astley"},
     None),
    ({"title": "Never Gonna Give You Up", "channel": "Rick Astley - Topic"}, None),
    ({"title": "Never Gonna Give You Up", "channel": "RickAstleyVEVO"}, None),
    (None, True),
])
def test_an_unknown_real_performers_request_isnt_another_artists_song_pre_selected(env, monkeypatch, video,
                                                                                   on_musicbrainz):
    # 2026-12-18: Rick Astley's own video was offered The Black Keys' "Never
    # Gonna Give You Up" first, as "the only song titled so" by an uploader
    from utils.common import musicbrainz_artists
    from utils.ui import inbox_request_review as rr
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: on_musicbrainz)
    if video:
        env["videos"]["dQw4w9WgXcQ"] = video
    _add(env["session"], "The Black Keys", "Never Gonna Give You Up", "Lonely Boy")
    [case] = _real_cases(env, [{"title": "Never Gonna Give You Up", "artist": "Rick Astley",
                                "youtube_video_id": "dQw4w9WgXcQ"}], fetch=bool(video))

    assert case.pending and case.possible[0].title == "Never Gonna Give You Up"
    assert case.possible_doubt.startswith('"Rick Astley" may be a real performer - ')
    assert rr._song_request_choices(case)[0].value == rr._ADD


def _musicbrainz_agrees_rule(extra=()):
    from utils.common import automation_settings
    automation_settings.save_user_rules([{
        "name": "MusicBrainz agrees", "question": "song_request", "on": True,
        "conditions": [{"fact": "musicbrainz_title_similarity", "op": ">=", "value": 0.99},
                       {"fact": "musicbrainz_artist_similarity", "op": ">=", "value": 0.99},
                       {"fact": "closest_song_of_artist_score", "op": "<=", "value": 0.84}, *extra]}])


@pytest.mark.parametrize("extra, added", [
    # The owner's rule as it is: Кино's "Группа крови" holds the first, the other is added
    ((), [("Виктор Цой", "Звезда по имени Солнце")]),
    # A rule naming the fact decides it itself
    (({"fact": "same_title_other_artist", "op": "is", "value": True},), [("Виктор Цой", "Группа Крови")]),
])
def test_the_same_title_under_another_artist_isnt_added_unasked(env, monkeypatch, extra, added):
    from utils.common import automation_settings
    session = env["session"]
    kino = _add(session, "Кино", "Группа крови")
    imported = _rule_adds_everything(monkeypatch, env)
    _musicbrainz_agrees_rule(extra)
    _request(env["inbox"], "2026-12-02_10-00-00_001.db", [
        {"title": "Группа Крови", "artist": "Виктор Цой", "youtube_video_id": "krovi01"},
        {"title": "Звезда по имени Солнце", "artist": "Виктор Цой"}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == added
    if not extra:
        cases = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]),
                                              fetch=False)
        # (the fake import's song ids aren't songs, so the added one isn't settled here)
        [case] = [c for c in cases if c.latest.title == "Группа Крови"]
        pr.load_case_checks([case], 24)
        assert f'"Кино - Группа крови" (#{kino.id})' in case.auto_note
    automation_settings.CONFIG_PATH.unlink()


def test_same_title_other_artist_leaves_the_requests_own_artist_out(env):
    session = env["session"]
    _add(session, "Кино", "Группа крови")
    _request(env["inbox"], "2026-12-02_10-00-00_001.db", [{"title": "Группа крови", "artist": "Кино (fan)"}])
    [case] = sr.collect_song_request_cases(session, pr.read_new_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    titles = rs.TitleIndex(session)
    env["matcher"].artists.append(session.query(Artist).filter_by(name="Кино").one())
    assert rf.same_title_other_artist(case, "Кино", "Группа крови", env["matcher"], titles) == []
    assert [s.title for s in rf.same_title_other_artist(case, "Виктор Цой", "Группа Крови", env["matcher"], titles)] \
        == ["Группа крови"]


def test_a_reading_whose_title_is_a_version_word_isnt_offered(env):
    session = env["session"]
    _add(session, "Gothic", "Main Theme")
    row = {"title": "GOTHIC REMIX", "artist": "[REMIX] SIEKAM CEBULKĘ", "youtube_video_id": "cebulka01"}

    [case] = _real_cases(env, [row])
    assert case.suggested is None

    env["videos"]["cebulka01"] = {"title": "[REMIX] SIEKAM CEBULKĘ - GOTHIC REMIX", "channel": "Kistru"}
    [case] = _real_cases(env, [row], fetch=True, name="shianman_2026-12-02_10-00-00_002.db")
    assert case.suggested == ("Kistru", "Siekam cebulkę (Gothic Remix)")
    assert case.suggested_from == rd.SUGGESTED_FROM_TAGGED


@pytest.mark.parametrize("title, only", [
    ("REMIX", True), ("GOTHIC REMIX", True), ("Live", True), ("Club Mix", True), ("Edit", True),
    ("Remix (Official Video)", True),
    ("Siekam cebulkę", False), ("Live Forever", False), ("Mix Tape Blues Forever", False), ("Cover Me Up", False),
])
def test_is_version_only(title, only):
    assert rd.is_version_only(title) == only


@pytest.mark.parametrize("artist, tag", [
    ("[REMIX] SIEKAM CEBULKĘ", ("REMIX", "SIEKAM CEBULKĘ")),
    ("(Official Video) Kult", ("Official Video", "Kult")),
    ("[Kult] Arahja", None),       # a bracket naming something else
    ("Kult", None),
])
def test_leading_tag(artist, tag):
    assert rd.leading_tag(artist) == tag


@pytest.mark.parametrize("artist, title, expected", [
    ("Oi šermukšnio", "(Lithuanian Song)", ("Folk Uploads", "Oi šermukšnio")),
    ('"Bosanska Artiljerija" (Bosnian Artillery)', "Bosnian Patriotic Song", ("Folk Uploads", "Bosanska Artiljerija")),
    ("Barbie Girl", "Srpska verzija", ("Folk Uploads", "Barbie Girl (Srpska verzija)")),
    # A title, not a description
    ("Sara Bareilles", "Love Song", None),
    ("Somebody", "The Song", None),
])
def test_a_title_only_describing_the_song_suggests_it_swapped_under_the_channel(env, artist, title, expected):
    env["videos"]["folk01"] = {"title": f"{artist} - {title}", "channel": "Folk Uploads"}
    [case] = _real_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "folk01"}], fetch=True)
    assert case.suggested == expected
    if expected:
        assert case.suggested_from == rd.SUGGESTED_FROM_DESCRIBED


@pytest.mark.parametrize("title, kind", [
    ("Srpska verzija", "version"), ("(Lithuanian Song)", "song"), ("Bosnian Patriotic Song", "song"),
    ("Patriotic Song", "song"), ("Polish version", "version"),
    ("Polish song about the war in Chechnya", "song"), ("Thinking about you", None),
    ("Love Song", None), ("The Song", None), ("Song", None), ("Barbie Girl", None),
])
def test_describes_song(title, kind):
    assert rd.describes_song(title) == kind


@pytest.mark.parametrize("artist, title, expected", [
    ("Goran Bregović", "Đurđevdan - (Audio 1994)", ("Goran Bregović", "Đurđevdan")),
    ("Ceca", "Kalashnjikov - (audio) - 1995", ("Ceca", "Kalashnjikov")),
    ("Dino Merlin", "Bosanac -", ("Dino Merlin", "Bosanac")),
    ("Bijelo Dugme", "Verujem ne verujem -", ("Bijelo Dugme", "Verujem ne verujem")),
    # Nothing to clean: no reading
    ("Bijelo Dugme", "Lipe cvatu", None),
])
def test_junk_in_a_requests_title_is_offered_cleaned(env, artist, title, expected):
    [case] = _real_cases(env, [{"title": title, "artist": artist}])
    assert case.suggested == expected
    if expected:
        assert case.suggested_from == rd.SUGGESTED_FROM_CLEANED


def test_a_title_heading_another_known_artist_by_surname_is_read_as_a_duet(env):
    session = env["session"]
    _add(session, "Kayah", "Testosteron")
    _add(session, "Goran Bregović", "Đurđevdan")

    [case] = _real_cases(env, [{"title": "Bregovic -Byłam Różą", "artist": "Kayah"}])

    assert case.suggested == ("Kayah & Goran Bregović", "Byłam Różą")
    assert case.suggested_from == rd.SUGGESTED_FROM_CO_ARTIST


def test_a_surname_several_artists_end_with_is_no_duet(env):
    session = env["session"]
    _add(session, "Kayah", "Testosteron")
    _add(session, "Goran Bregović", "Đurđevdan")
    _add(session, "Ivan Bregović", "Nešto")
    [case] = _real_cases(env, [{"title": "Bregovic -Byłam Różą", "artist": "Kayah"}])
    assert case.suggested is None


@pytest.mark.parametrize("title, duration_s, offer", [
    ("█▬█ █ ▀█▀ MIX DO ROBIENIA WSTYDU NA WSI", 861, True),
    ("Składanka disco polo 2024", 900, True),
    ("Megamix", 700, True),
    ("MIX DO ROBIENIA WSTYDU NA WSI", 300, False),    # too short for a mix
    ("Imagine - Paul Miller Remix", 900, False),       # a remix, no mix
    ("Blue Monday (Club Mix)", 720, False),            # a version's mix
    ("Blue Monday (Club Mix)", 360, False),
    ("Megamix", None, None),                           # no length: offered, not first
])
def test_a_long_mix_is_offered_as_a_full_album(env, title, duration_s, offer):
    row = {"title": title, "artist": "JACU97_Skibidi", **({"duration_s": duration_s} if duration_s else {})}
    [case] = _real_cases(env, [row])
    assert rc.full_album_offer(case) is offer


def test_block_letters_are_cut_from_a_requests_title(env):
    [case] = _real_cases(env, [{"title": "█▬█ █ ▀█▀ MIX DO ROBIENIA WSTYDU NA WSI", "artist": "JACU97_Skibidi",
                                "duration_s": 861}])
    assert case.metadata(full_album=True).title == "MIX DO ROBIENIA WSTYDU NA WSI"


# ==================== Leina Radio's requests, 2026-12-03 ====================

def test_a_plain_version_isnt_settled_as_the_original(env):
    session = env["session"]
    original = _add(session, "The Beatles", "While My Guitar Gently Weeps", "Help!")

    love, plain = _real_cases(env, [
        {"title": "- While My Guitar Gently Weeps [Love Version]", "artist": "The Beatles",
         "youtube_video_id": "VJDJs9dumZI"},
        {"title": "While My Guitar Gently Weeps", "artist": "The Beatles"}])

    assert love.pending and love.existing is None
    assert original.youtube_video_id is None
    # The original itself is still settled
    assert plain.status == rc.ALREADY_IN_DATABASE and plain.existing.id == original.id


def test_a_swapped_request_with_a_dropped_g_is_the_song_already_there(env):
    session = env["session"]
    song = _add(session, "Led Zeppelin", "Since I've Been Loving You", "Kashmir")

    [case] = _real_cases(env, [{"title": "Led Zeppelin", "artist": "Since I've Been Lovin' You"}])

    assert case.suggested == ("Led Zeppelin", "Since I've Been Lovin' You")
    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id


def test_a_slashed_subtitle_with_lyrics_junk_is_the_bracketed_song(env):
    session = env["session"]
    song = _add(session, "Dream Theater", "Losing Time (Grand Finale)", "Pull Me Under")

    [case] = _real_cases(env, [{"title": "Losing Time / Grande Finale + Lyrics", "artist": "Dream Theater"}])

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id


def test_a_starred_quality_tag_leaves_no_title_and_the_request_reads_swapped(env):
    session = env["session"]
    _add(session, "Archive", "Again")

    [case] = _real_cases(env, [{"title": "Archive (Controlling Crowds) *CD Quality*", "artist": "Bullets",
                                "youtube_video_id": "bullets01"}])

    assert case.pending
    assert case.suggested == ("Archive", "Bullets")
    from utils.ui import inbox_request_review as review
    assert review._song_request_choices(case)[0].value == (review._ADD_SUGGESTED, ("Archive", "Bullets"))


@pytest.mark.parametrize("title, none_left", [
    ("(Controlling Crowds) *CD Quality*", True), ("(Live) HD", True), ("*HQ*", True),
    ("Bullets", False), ("Audio", False),
])
def test_no_title_left_counts_upload_junk_as_none(title, none_left):
    assert rd._no_title_left(title) == none_left


# ==================== Leina Radio's requests, 2026-12-09 ====================

def test_a_dash_inside_a_bracket_never_splits_the_title(env):
    # A YouTube uploader's channel; the dash is inside the bracket
    title = "Need for speed Underground 2 (Snoop dogg feat. the doors - Riders on the Storm)"

    assert rd._split_title(title) is None
    assert rd.suggested_artist_title("Portgas D Ace", title, env["matcher"]) is None
    [case] = _real_cases(env, [{"title": title, "artist": "Portgas D Ace", "youtube_video_id": "nfsu2"}],
                         name="shianman_2026-12-09_10-00-00_001.db")
    assert not any("(Snoop dogg" in (s[0] or "") or s[1].endswith("Storm)") for s in case.suggestions)
    assert case.suggested is None or rd._brackets_balanced(case.suggested[0])


@pytest.mark.parametrize("title, split", [
    # A dash outside the brackets still splits, one inside them doesn't
    ("Snoop Dogg - Riders on the Storm (feat. The Doors - Remix)",
     ("Snoop Dogg", "Riders on the Storm (feat. The Doors - Remix)")),
    ("Summer Paradise (Future Funk - Vaporwave - Electronic Mix)", None),
    ("[Snoop - Dogg] Riders on the Storm", None),
    ("Snoop Dogg (2004) - Riders on the Storm", ("Snoop Dogg (2004)", "Riders on the Storm")),
    # ... and never into a side with unbalanced brackets
    ("Snoop Dogg) - Riders on the Storm", None),
])
def test_split_title_skips_dashes_inside_brackets(title, split):
    assert rd._split_title(title) == split


def test_a_title_of_subtitle_and_lyrics_words_is_no_reading(env):
    artist, title = "[ Fatal Frame 2 ] Chou", "Amano Tsukiko - English Sub & Singable Lyrics"

    assert rd.suggested_artist_title(artist, title, env["matcher"]) is None
    [case] = _real_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "chou01"}],
                         name="shianman_2026-12-09_10-00-00_002.db")
    assert ("Amano Tsukiko", "English Sub & Singable Lyrics") not in case.suggestions
    assert case.suggested != ("Amano Tsukiko", "English Sub & Singable Lyrics")


@pytest.mark.parametrize("title, none_left", [
    ("English Sub & Singable Lyrics", True), ("Eng Subs", True), ("with English subtitles", True),
    ("Lyrics + English Translation", True), ("Subbed", True),
    # Real titles with such words stay (no subtitle word, or other words too)
    ("English Lyrics", False), ("Love Song Lyrics", False), ("Englishman in New York", False),
    ("Yellow Submarine", False), ("Sub Rosa", False),
])
def test_no_title_left_counts_subtitled_lyrics_uploads_as_none(title, none_left):
    assert rd._no_title_left(title) == none_left


def test_a_real_title_with_lyrics_words_still_splits(env):
    assert rd.suggested_artist_title("SomeUploader", "Amano Tsukiko - Lyrics of Love", env["matcher"]) == (
        "Amano Tsukiko", "Lyrics of Love")


# ==================== The videos' lengths for the owner's rules (video_minutes) ====================

def _lengths_api(monkeypatch, found=None, error=None):
    """Fakes video_durations_via_api(); returns the list of id lists asked."""
    from utils.database import video_durations as vd
    asked = []

    def api(ids, on_found=None):
        asked.append(list(ids))
        if error:
            raise error
        if found is None:
            return None
        if on_found:
            on_found(found)
        return found
    monkeypatch.setattr(vd, "video_durations_via_api", api)
    return asked


def test_a_requests_missing_length_comes_from_music_db_then_one_api_call(env, monkeypatch):
    from utils.database import video_durations as vd
    from utils.database.datatables import YoutubeVideoDuration
    session = env["session"]
    vd.store_video_durations(session, {"storedvid01": 250})
    asked = _lengths_api(monkeypatch, {"xLtIlfvTEfg": 263, "livestream1": 0})
    _request(env["inbox"], "a.db", [
        {"title": "Legends", "artist": "Komak The Maid", "youtube_video_id": "xLtIlfvTEfg"},
        {"title": "Stored", "artist": "Somebody New", "youtube_video_id": "storedvid01"},
        {"title": "Live", "artist": "Streamer", "youtube_video_id": "livestream1"},
        {"title": "Gone", "artist": "Nobody", "youtube_video_id": "gonevideo01"},
        {"title": "Sent", "artist": "Phone Sent", "youtube_video_id": "sentvideo01", "duration_s": 199},
    ])
    _, cases = _cases(env)
    by_title = {c.latest.title: c for c in cases}

    # One batched call for every video music.db didn't know, none for a sent length
    assert asked == [["xLtIlfvTEfg", "livestream1", "gonevideo01"]]
    assert by_title["Legends"].duration_s == 263
    assert by_title["Legends"].metadata()["duration_s"] == 263
    assert by_title["Stored"].duration_s == 250
    assert by_title["Live"].duration_s is None  # a live stream's 0 is no length
    assert by_title["Gone"].duration_s is None
    assert by_title["Sent"].duration_s == 199
    # Stored in the caller's session, which commits (or rolls back)
    session.rollback()
    assert dict(session.query(YoutubeVideoDuration.video_id, YoutubeVideoDuration.duration_s)) == {
        "storedvid01": 250}


@pytest.mark.parametrize("found, error", [(None, None), ({}, RuntimeError("quota"))])
def test_without_the_api_a_length_stays_unknown_and_stored_ones_count(env, monkeypatch, found, error):
    from utils.database import video_durations as vd
    vd.store_video_durations(env["session"], {"storedvid01": 250})
    asked = _lengths_api(monkeypatch, found, error)
    _request(env["inbox"], "a.db", [
        {"title": "Legends", "artist": "Komak The Maid", "youtube_video_id": "xLtIlfvTEfg"},
        {"title": "Stored", "artist": "Somebody New", "youtube_video_id": "storedvid01"},
    ])
    _, cases = _cases(env)
    by_title = {c.latest.title: c for c in cases}

    assert asked == [["xLtIlfvTEfg"]]
    assert by_title["Legends"].duration_s is None
    assert by_title["Stored"].duration_s == 250


def test_no_youtube_lookups_read_only_music_db(env, monkeypatch):
    from utils.database import video_durations as vd
    vd.store_video_durations(env["session"], {"storedvid01": 250})
    monkeypatch.setattr(vd, "video_durations_via_api", lambda *a, **k: pytest.fail("API asked"))
    _request(env["inbox"], "a.db", [
        {"title": "Legends", "artist": "Komak The Maid", "youtube_video_id": "xLtIlfvTEfg"},
        {"title": "Stored", "artist": "Somebody New", "youtube_video_id": "storedvid01"},
    ])
    cases = sr.collect_song_request_cases(env["session"], pr.read_new_requests(), lookups=sr.RequestLookups(env["session"], env["matcher"]), fetch=False)
    assert {c.latest.title: c.duration_s for c in cases} == {"Legends": None, "Stored": 250}


# ---- 2026-12-09: requests the owner's rule "Nowy artysta, krótki film" took ----

def _nowy_artysta_rule(monkeypatch, env, on_musicbrainz=()):
    """The owner's rule as it was on 2026-12-09, a fake import (the entries it
    was handed) and MusicBrainz knowing exactly the artists `on_musicbrainz`."""
    from utils.common import automation_settings, musicbrainz_artists
    imported = _rule_adds_everything(monkeypatch, env)
    automation_settings.save_user_rules([{
        "name": "Nowy artysta, krótki film", "question": "song_request", "on": True,
        "conditions": [{"fact": "names_from", "op": "is", "value": "the request"},
                       {"fact": "has_youtube_video", "op": "is", "value": True},
                       {"fact": "video_minutes", "op": "<=", "value": 10},
                       {"fact": "closest_song_score", "op": "<=", "value": 0.79},
                       {"fact": "artist_known", "op": "is", "value": False},
                       {"fact": "logged_in", "op": "is", "value": True}]}])
    known = {normalize_name(n) for n in on_musicbrainz}
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: normalize_name(name) in known)
    return imported


def normalize_name(name):
    from utils.common.normalizer import normalize
    return normalize(name or "")


# (artist, title, video id, video title, channel) as Leina Radio sent them on 2026-12-09
RAW_REQUESTS_2026_12_09 = [
    ("Bat Orkhon", "Strange Fruit Lyrics Billie Holiday", "c52ElU5tQNo", "Strange Fruit Lyrics   Billie Holiday",
     "Bat Orkhon"),
    ("wigwambam", "Nina Simone-I Loves You Porgy", "ETIPuORrPyo", "Nina Simone-I Loves You Porgy + Lyrics",
     "wigwambam"),
    ("iluvflorenceballard", "The Supremes-You Keep Me Hangin' On", "t3bjMtqpGBw",
     "The Supremes-You Keep Me Hangin' On", "iluvflorenceballard"),
    ("I Got You Babe", "Sonny and Cher Top of the Pops 1965", "BERd61bDY7k",
     "I Got You Babe - Sonny and Cher Top of the Pops 1965", "James Spisak"),
]


def _send(env, rows, name="shianman_2026-12-09_10-00-00_001.db"):
    for artist, title, video_id, video_title, channel in rows:
        env["videos"][video_id] = {"title": video_title, "channel": channel}
    _request(env["inbox"], name, [{"artist": a, "title": t, "youtube_video_id": v, "duration_s": 200}
                                  for a, t, v, *_ in rows])


def test_a_channel_named_artist_or_a_raw_title_is_held_not_added(env, monkeypatch):
    session = env["session"]
    nina = Artist(name="Nina Simone")
    session.add(nina)
    session.commit()
    env["matcher"].artists.append(nina)
    imported = _nowy_artysta_rule(monkeypatch, env, on_musicbrainz=("Janet Jackson", "Billie Holiday"))
    clean = ("Janet Jackson", "Rhythm Nation", "OK1o8lmaz2A", "Janet Jackson - Rhythm Nation (Official Music Video)",
             "JanetJacksonVEVO")
    _send(env, [*RAW_REQUESTS_2026_12_09, clean])

    ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Janet Jackson", "Rhythm Nation")]
    cases = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    pr.load_case_checks(cases, 24)
    # (the fake import's song ids aren't songs, so the added one isn't settled here)
    notes = {c.latest.artist: c.auto_note for c in cases}
    for artist in ("Bat Orkhon", "wigwambam", "iluvflorenceballard"):
        assert "only the name of the video's channel" in notes[artist]
    assert "still reads as a video's" in notes["I Got You Babe"]
    from utils.common import automation_settings
    automation_settings.CONFIG_PATH.unlink()


def test_the_raw_request_facts(env, monkeypatch):
    session = env["session"]
    nina = Artist(name="Nina Simone")
    session.add(nina)
    session.commit()
    env["matcher"].artists.append(nina)
    _nowy_artysta_rule(monkeypatch, env)
    _send(env, RAW_REQUESTS_2026_12_09)
    cases = sr.collect_song_request_cases(session, pr.read_new_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)

    facts = {c.latest.artist: rf.song_request_facts(c, c.latest.artist, c.latest.title, {}, env["matcher"], False)
             for c in cases}

    assert {a: (f["artist_is_channel"], f["title_looks_raw"]) for a, f in facts.items()} == {
        "Bat Orkhon": (True, True), "wigwambam": (True, True), "iluvflorenceballard": (True, True),
        "I Got You Babe": (False, True)}


@pytest.mark.parametrize("title, raw", [
    ("Strange Fruit Lyrics Billie Holiday", True),
    ("Sonny and Cher Top of the Pops 1965", True),
    ("Nina Simone-I Loves You Porgy", True),  # Nina Simone known
    ("The Supremes-You Keep Me Hangin' On", False),  # unknown, the artist no channel
    ("Re-Light My Fire", False),
    ("Rhythm Nation", False),
    ("Lyrical Ballad", False),
])
def test_a_title_reading_as_a_videos(env, title, raw):
    nina = Artist(name="Nina Simone")
    env["matcher"].artists.append(nina)
    assert rf.title_looks_raw(title, env["matcher"]) is raw


def test_a_joined_artist_name_isnt_added_as_one_artist(env, monkeypatch):
    # 2026-12-09: "Gloria Estefan, Miami Sound Machine" / "Conga" became one
    # artist; duos MusicBrainz knows whole are still added
    session = env["session"]
    imported = _nowy_artysta_rule(monkeypatch, env, on_musicbrainz=(
        "Gloria Estefan", "Miami Sound Machine", "Gloria Estefan & Miami Sound Machine", "Sonny & Cher",
        "Hall & Oates"))
    _send(env, [("Gloria Estefan, Miami Sound Machine", "Conga", "conga001", "Gloria Estefan - Conga",
                 "GloriaEstefanVEVO"),
                ("Sonny & Cher", "I Got You Babe", "babe0001", "Sonny & Cher - I Got You Babe", "SonnyCherVEVO"),
                ("Hall & Oates", "Maneater", "maneat01", "Daryl Hall & John Oates - Maneater", "HallandOatesVEVO")])

    ia.auto_resolve(session, pr.read_new_requests())

    assert sorted((e.artist, e.title) for e in imported) == [("Hall & Oates", "Maneater"),
                                                             ("Sonny & Cher", "I Got You Babe")]
    cases = sr.collect_song_request_cases(session, pr.read_review_requests(), lookups=sr.RequestLookups(session, env["matcher"]), fetch=False)
    [case] = [c for c in cases if c.latest.title == "Conga"]
    pr.load_case_checks([case], 24)
    assert "looks like several artists (Gloria Estefan + Miami Sound Machine)" in case.auto_note
    from utils.common import automation_settings
    automation_settings.CONFIG_PATH.unlink()


def test_a_joined_artist_name_is_added_when_a_split_rule_takes_the_split(env, monkeypatch):
    from utils.common import automation_settings
    session = env["session"]
    imported = _nowy_artysta_rule(monkeypatch, env)
    automation_settings.save_user_rules([*automation_settings.user_rules(), {
        "name": "Two parts", "question": "split_artists", "on": True,
        "conditions": [{"fact": "parts", "op": "=", "value": 2}]}])
    _send(env, [("Gloria Estefan, Miami Sound Machine", "Conga", "conga001", "Gloria Estefan - Conga",
                 "GloriaEstefanVEVO")])

    ia.auto_resolve(session, pr.read_new_requests())

    assert [(e.artist, e.title) for e in imported] == [("Gloria Estefan, Miami Sound Machine", "Conga")]
    automation_settings.CONFIG_PATH.unlink()


MADONNA_CHANNEL = "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶"


@pytest.mark.parametrize("video_title, reading", [
    # 2026-12-09: the review offered "Madonna" / the channel's name, pre-selected
    ('Madonna | American Life "Director\'s Cut UNCENSORED Version"', ("Madonna", "American Life")),
    ("Madonna | American Life (Official Video)", ("Madonna", "American Life")),
    # No such title: the swap titled with the channel's name goes, nothing instead
    ("Madonna live in some city", None),
])
def test_a_known_artist_and_a_pipe_in_the_video_title(env, video_title, reading):
    session = env["session"]
    _add(session, "Madonna", "Frozen")
    env["videos"]["1CWXjk40yWE"] = {"title": video_title, "channel": MADONNA_CHANNEL}

    [case] = _real_cases(env, [{"title": "Madonna", "artist": MADONNA_CHANNEL, "youtube_video_id": "1CWXjk40yWE"}],
                         fetch=True)

    assert case.pending
    assert case.suggested == reading
    assert all(normalize_name(t) != normalize_name(MADONNA_CHANNEL) for _, t in case.suggestions)
    if reading:
        from utils.ui import inbox_request_review as review
        assert review._song_request_choices(case)[0].value == (review._ADD_SUGGESTED, reading)


def test_the_pipe_reading_settles_a_song_the_database_has(env):
    session = env["session"]
    song = _add(session, "Madonna", "American Life")
    env["videos"]["1CWXjk40yWE"] = {"title": 'Madonna | American Life "Director\'s Cut UNCENSORED Version"',
                                    "channel": MADONNA_CHANNEL}

    [case] = _real_cases(env, [{"title": "Madonna", "artist": MADONNA_CHANNEL, "youtube_video_id": "1CWXjk40yWE"}],
                         fetch=True)

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id


def test_split_artist_pipe():
    from utils.common.sanitize.text import split_artist_pipe
    assert split_artist_pipe("Madonna | American Life") == ("Madonna", "American Life")
    assert split_artist_pipe("MIUOSH | SMOLIK | NOSPR - Wizje") is None
    assert split_artist_pipe("A | B | C") is None
    assert split_artist_pipe("Artist - Title | Channel") is None


# 2026-12-11 playlist check: the review offered none of these songs, all in
# music.db, so each was added again or answered by hand. (stored artist,
# stored title, extra Song fields, request artist, request title)
_MISSED_SONGS = [
    # A live performance named by the upload: offered, not pre-selected (2026-12-18), the owner decides
    ("Nelly Ciobanu", "Hora Din Moldova", {}, "Nelly Ciobanu",
     "Hora Din Moldova - Moldova - Official Music Video - Eurovision 2009"),
    ("Älskar", "Płaszcz", {}, "Älskar", "Płaszcz (Live session)"),
    # Upload junk the cleanup lists don't know after the title
    ("Chumbawamba", "Tubthumping", {}, "Chumbawamba",
     "Tubthumping Officiel official Soundtrack World Cup 98 Coupe du monde 98"),
    # ... or words that may be the title's: offered, not pre-selected (2026-12-26)
    ("Mínus", "The Long Face", {}, "Mínus", "-The Long Face -Icelandic Rock & Roll legends"),
    ("Кино", "Звезда", {"title_latin": "Zvezda"}, "Кино", "A Star Called the Sun / Кино - Звезда по имени Солнце"),
    # The artist and the title in quotes in the artist field
    ("Jennifer Paige", "Crush", {}, "JENNIFER PAIGE 'CRUSH'", "Original Version"),
    # An unknown uploader, a distinctive title only one song has
    ("Silverchair", "Do You Feel the Same", {}, "KianLowes", "Do You Feel The Same"),
    ("Men Women & Children", "Dance in My Blood", {}, "BlasphemousFilms", "Dance In My Blood"),
    # A known artist named inside the title, then the title's core / Latin title
    ("Stanisław Moniuszko", "Aria Skoluby (Straszny dwór, III akt)", {}, "tufutufu ałaała",
     "12 Aria Skoluby (Straszny dwór, III akt) Stanisław Moniuszko"),
    ("Junna", "コノユビトマレ", {"title_latin": "Kono yubi tomare"}, "Roy Blackstone",
     "Kakegurui S2 OP FULL [Kono Yubi Tomare] JUNNA"),
    # "<title> - <known artist>", the request's artist the stored title's other half
    ("Karl Jenkins", "L'homme armé - The Armed Man", {}, "L'homme armé", "The Armed Man - Karl Jenkins"),
    # A word less in the stored title (the import saw it, the review didn't)
    ("Quiet Riot", "Cum on Feel Noize", {}, "Quiet Riot", "Cum On Feel The Noize"),
]


@pytest.mark.parametrize("artist, title, fields, asked_artist, asked_title", _MISSED_SONGS,
                         ids=[case[0] for case in _MISSED_SONGS])
def test_the_review_offers_the_song_the_database_has(env, artist, title, fields, asked_artist, asked_title):
    session = env["session"]
    song = _add(session, artist, title)
    for name, value in fields.items():
        setattr(song, name, value)
    _add(session, artist, "Another Song Of Theirs")
    _add(session, "Someone Else", "Yet Another Song")
    session.commit()

    [case] = _real_cases(env, [{"title": asked_title, "artist": asked_artist, "youtube_video_id": "v1"}])

    assert case.pending
    assert case.possible is not None and case.possible[0].id == song.id
    assert case.possible[1]
    from utils.ui import inbox_request_review as review
    values = [choice.value for choice in review._song_request_choices(case)]
    doubted = rs.read_version(asked_title) is not None or title in ("The Long Face", "Звезда")
    assert (values[0] == (review._SAME_SONG, song)) != doubted and (review._SAME_SONG, song) in values
    assert bool(case.possible_doubt) == doubted


@pytest.mark.parametrize("stored, asked", [
    # Another recording: an edit, a remix, an acoustic take is a song of its own
    ("Superstition", "Superstition (Todd Terje Edit)"),
    ("Superstition", "Superstition (Some DJ Remix)"),
    ("Superstition", "Superstition (Acoustic)"),
    # A title only starting with a short stored one
    ("Love", "Love Me Do"),
])
def test_the_review_offers_no_original_for_another_version(env, stored, asked):
    _add(env["session"], "Stevie Wonder", stored, "Isn't She Lovely")
    [case] = _real_cases(env, [{"title": asked, "artist": "Stevie Wonder"}])
    assert case.pending and case.possible is None


@pytest.mark.parametrize("asked_artist, asked_title", [
    # A short title, which many songs may be called
    ("KianLowes", "Crush"),
    # The title of two songs
    ("KianLowes", "Do You Feel The Same"),
])
def test_an_unknown_uploader_is_offered_no_song_for_a_common_title(env, asked_artist, asked_title):
    session = env["session"]
    _add(session, "Jennifer Paige", "Crush")
    _add(session, "Silverchair", "Do You Feel the Same")
    _add(session, "Another Band", "Do You Feel the Same")
    [case] = _real_cases(env, [{"title": asked_title, "artist": asked_artist}])
    assert case.pending and case.possible is None


def _real_review_cases(env, rows, fetch=False):
    """_real_cases() as the review shows them: suggest_from_musicbrainz() right before each."""
    cases = _real_cases(env, rows, fetch=fetch)
    lookups = rm.MusicBrainzLookups()
    matcher = RealLocalSongMatcher(env["session"])
    for case in cases:
        rm.suggest_from_musicbrainz(case, matcher, lookups)
    return cases


def test_a_known_artist_split_out_of_a_title_musicbrainz_has_as_asked_isnt_preselected(env, monkeypatch):
    # 2026-12-11: "Mountain" / "Mississippi Queen" was offered as Queen's
    # "Mississippi", pre-selected; MusicBrainz has Mountain's song as asked
    from agent_cli import request_review as rr
    from utils.ui import inbox_request_review as review
    _add(env["session"], "Queen", "Bohemian Rhapsody")
    _musicbrainz_knows(monkeypatch, {("Mountain", "Mississippi Queen"): {
        "artist_similarity": 1.0, "title_similarity": 1.0, "mb_artist": "Mountain", "mb_title": "Mississippi Queen"}})

    [case] = _real_review_cases(env, [{"title": "Mississippi Queen", "artist": "Mountain"}])

    assert case.pending
    assert ("Queen", "Mississippi") in case.suggestions  # kept, only not pre-selected
    assert case.reading_doubt
    assert review._song_request_choices(case)[0].value == review._ADD
    options = rr.song_request_options(case)
    assert options[0]["key"] == "add"
    assert rr.song_case_json(env["session"], case)["looks_like_doubt"] == case.reading_doubt


def test_a_known_artist_ending_an_uploaders_title_stays_preselected(env, monkeypatch):
    # MusicBrainz has no "sonka1965 - Zacznij od Bacha Zbigniew Wodecki": the reading stays first
    from utils.ui import inbox_request_review as review
    _add(env["session"], "Zbigniew Wodecki", "Chałupy Welcome To")
    _musicbrainz_knows(monkeypatch, {})

    [case] = _real_review_cases(env, [{"title": "Zacznij od Bacha Zbigniew Wodecki", "artist": "sonka1965"}])

    assert case.suggested == ("Zbigniew Wodecki", "Zacznij od Bacha") and not case.reading_doubt
    assert review._song_request_choices(case)[0].value == (review._ADD_SUGGESTED, case.suggested)


def test_a_title_ending_with_a_known_artist_after_a_dash_reads_that_artist(env):
    # 2026-12-11: "L'homme armé" / "The Armed Man - Karl Jenkins" was offered
    # as the artist "The Armed Man" / "Karl Jenkins"
    _add(env["session"], "Karl Jenkins", "Benedictus")

    [case] = _real_cases(env, [{"title": "The Armed Man - Karl Jenkins", "artist": "L'homme armé"}])

    assert case.suggested == ("Karl Jenkins", "The Armed Man")


@pytest.mark.parametrize("channel", ["earMUSIC", "Nuclear Blast Records", "SM ENTERTAINMENT"])
def test_a_record_labels_channel_isnt_read_as_the_artist(env, channel):
    # 2026-12-11: "JENNIFER PAIGE 'CRUSH'" / "Original Version" on earMUSIC's
    # channel was offered as the artist "earMUSIC", pre-selected
    _add(env["session"], "Jennifer Paige", "Sweet Ride")
    env["videos"]["crush01"] = {"title": "JENNIFER PAIGE 'CRUSH' - Original Version", "channel": channel}

    [case] = _real_cases(env, [{"title": "Original Version", "artist": "JENNIFER PAIGE 'CRUSH'",
                                "youtube_video_id": "crush01"}], fetch=True)

    assert case.pending
    assert all(artist != channel for artist, _ in case.suggestions)


def test_a_channel_of_a_known_artist_named_like_a_label_is_still_its_artist(env):
    _add(env["session"], "Boney M. Records", "Sunny")
    env["videos"]["bos01"] = {"title": "Barbie Girl - Srpska verzija", "channel": "Boney M. Records"}
    [case] = _real_cases(env, [{"title": "Srpska verzija", "artist": "Barbie Girl", "youtube_video_id": "bos01"}],
                         fetch=True)
    assert case.suggested == ("Boney M. Records", "Barbie Girl (Srpska verzija)")


# ==================== Leina Radio's playlist of 2026-12-11 ====================
# 61 of its 100 songs already in the database were offered nothing (may_be),
# some with readings like "04" / "Free Yourself" pre-selected


def _reviewed_cases(env, rows):
    """The cases as the review shows them: collected, then each one's video
    asked right before it's shown (offer_named_song())."""
    cases = _real_cases(env, rows, fetch=True)
    names, titles, files = (index(env["session"]) for index in (rs.ArtistNames, rs.TitleIndex, rs.LibraryFiles))
    for case in cases:
        rs.offer_named_song(case, names, titles, RealLocalSongMatcher(env["session"]), files)
    return cases

@pytest.mark.parametrize("artist, title, video_title, channel, stored", [
    # A game's prefix, the title before the artist, a nickname in quotes
    ("Mafia 2: Held for Questioning", "Farrell ''Rusty'' Draper",
     "Mafia 2: Held for Questioning - Farrell ''Rusty'' Draper", "P2T2", ("Rusty Draper", "Held for Questioning")),
    # A known artist, the title behind the game's prefixes
    ("Perry Como", "Mafia 2: (Bonus: Cut): Catch a Falling Star",
     "Mafia 2: (Bonus: Cut): Catch a Falling Star - Perry Como", "P2T2", ("Perry Como", "Catch a Falling Star")),
    # A game's radio as the artist, a track number, the artist in brackets
    ("Grand Theft Auto: LCS (Music from Head Radio)", "04 - Free Yourself [feat. Raff] (L Marie)",
     "Grand Theft Auto: LCS (Music from Head Radio) - 04 - Free Yourself [feat. Raff] (L Marie)",
     "Pavel Paškevič", ("L Marie", "Free Yourself")),
    # "<title> by <artist>", "<title> <artist> with lyrics" on an uploader's channel
    ("Alionka", "Paulina by No Doubt", "Paulina by No Doubt", "Alionka", ("No Doubt", "Paulina")),
    ("goggleplex23", "Renegade Styx with lyrics", "Renegade  Styx with lyrics", "goggleplex23", ("Styx", "Renegade")),
    # A radio's name and the artist run into the title
    ("IF99", "International Funk Fela Kuti- Zombie", "IF99 - International Funk Fela Kuti- Zombie", "MrGTARADIO",
     ("Fela Kuti", "Zombie")),
    # "- Topic" channel names the artist
    ("바카라 짱구 024", "Dusk", "Dusk", "Gidge - Topic", ("Gidge", "Dusk")),
    # A soundtrack as the artist: the one song of that title, by anyone
    ("Fifa 11 Soundtrack", "W.A.R.R.I.O.R.", "Fifa 11 Soundtrack -  W.A.R.R.I.O.R.", "MidOrDarkSide",
     ("Ebony Bones", "W.A.R.R.I.O.R.")),
])
def test_a_known_artist_and_song_named_anywhere_are_offered(env, artist, title, video_title, channel, stored):
    song = _add(env["session"], *stored)
    if stored[0] == "Rusty Draper":
        song.artist.synonyms = "Farrell Draper"
    _add(env["session"], "Somebody Else", "Another Song")
    env["videos"]["v1"] = {"title": video_title, "channel": channel}

    [case] = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt
    # No nonsense reading next to it: a number, the song's artist with another title
    assert all(not a.replace(" ", "").isdigit() for a, _ in case.suggestions)
    assert all(not (a == stored[0] and t != stored[1]) for a, t in case.suggestions)
    from utils.ui import inbox_request_review as review
    assert review._song_request_choices(case)[0].value == (review._SAME_SONG, song)


def test_a_one_word_known_artist_in_the_title_is_no_reading_beside_the_named_song(env):
    # "Mafia 2: Vict’ry Polka - Bing Crosby and The Andrews Sisters": "POLKA"
    # (an artist of the database) / "Mafia 2: Vict’ry" was a reading
    song = _add(env["session"], "Bing Crosby", "Vict'ry Polka")
    _add(env["session"], "POLKA", "Something")
    _add(env["session"], "The Andrews Sisters", "Bei Mir Bist Du Schön")
    env["videos"]["v1"] = {"title": "Mafia 2: Vict’ry Polka - Bing Crosby and The Andrews Sisters", "channel": "P2T2"}

    [case] = _reviewed_cases(env, [{"title": "Mafia 2: Vict’ry Polka", "artist": "Bing Crosby and The Andrews Sisters",
                                "youtube_video_id": "v1"}])

    assert case.possible[0].id == song.id and not case.possible_doubt  # credited together: no other performer
    assert all(a != "POLKA" for a, _ in case.suggestions)


def test_a_remix_request_isnt_offered_the_plain_song_named_in_it(env):
    _add(env["session"], "K.I.M.", "B.T.T.T.T.R.Y.")
    env["videos"]["v1"] = {"title": "[Electro Choc] K.I.M. - B.T.T.T.T.R.Y. (Bag Raiders Remix) (HQ)",
                           "channel": "GTAVRadio"}
    [case] = _reviewed_cases(env, [{"title": "B.T.T.T.T.R.Y. (Bag Raiders Remix)", "artist": "K.I.M.",
                                "youtube_video_id": "v1"}])
    assert case.possible is None


def test_the_named_remix_is_offered_with_a_credit_inside_its_bracket(env):
    session = env["session"]
    plain = _add(session, "The Musical Ghost", "Die House")
    remix = Song(title="Die House", artist=plain.artist, version_kind="remix", version_label="Electro Swing Remix")
    session.add(remix)
    session.commit()
    env["videos"]["v1"] = {"title": "Cuphead - Die House [Electro Swing Remix (ft. OR3O)]",
                           "channel": "The Musical Ghost"}
    [case] = _reviewed_cases(env, [{"title": "Die House [Electro Swing Remix (ft. OR3O)]", "artist": "Cuphead",
                                "youtube_video_id": "v1"}])
    assert case.possible[0].id == remix.id


def test_a_song_of_another_performer_named_in_the_video_isnt_pre_selected(env):
    # M3, 2026-12-11: "Песняры "Пагоня" ("Pahonia") 1993" asked as Максім
    # Багдановіч's: his "Пагоня" (#5923) was pre-selected, Песняры (#4064) known
    song = _add(env["session"], "Максім Багдановіч", "Пагоня")
    _add(env["session"], "Песняры", "Белая Русь ты мая")
    env["videos"]["v1"] = {"title": 'Песняры "Пагоня" ("Pahonia") 1993', "channel": "zvit"}

    [case] = _reviewed_cases(env, [{"title": "Песняры Пагоня (Pahonia) 1993", "artist": "Максім Багдановіч",
                                "youtube_video_id": "v1"}])

    assert case.possible is not None and case.possible[0].id == song.id
    assert "Песняры" in case.possible_doubt
    from utils.ui import inbox_request_review as review
    values = [c.value for c in review._song_request_choices(case)]
    assert values[0] != (review._SAME_SONG, song) and (review._SAME_SONG, song) in values


@pytest.mark.parametrize("title, duration_s, offer", [
    ("EP", 1053, True),     # "Feng Suave - Feng Suave EP (2017 - Full EP Stream)", 2026-12-11
    ("EP", 240, False),
    ("Love Album", None, False),
])
def test_a_long_record_titled_ep_is_offered_as_a_full_album(env, title, duration_s, offer):
    row = {"title": title, "artist": "Feng Suave", **({"duration_s": duration_s} if duration_s else {})}
    [case] = _real_cases(env, [row])
    assert rc.full_album_offer(case) is offer


def test_collecting_asks_no_video_for_a_named_song(env, monkeypatch):
    # The video only right before the case is shown (offer_named_song()), as a
    # real title needs no video data; the request's own names are read first
    monkeypatch.setattr(rc, "fetch_video_info", lambda video_id: pytest.fail("fetched"))
    song = _add(env["session"], "Little Richard", "Lucille")
    [case] = _real_cases(env, [{"title": "Mafia 2: Lucille", "artist": "Little Richard", "youtube_video_id": "v1"}],
                         fetch=True)
    assert case.possible[0].id == song.id


def test_a_title_is_never_part_of_a_longer_one(env):
    _add(env["session"], "Stevie Wonder", "Love")
    [case] = _reviewed_cases(env, [{"title": "Love Me Do", "artist": "Stevie Wonder", "youtube_video_id": "v1"}])
    assert case.possible is None


@pytest.mark.parametrize("plays, saved", [(False, False), (None, True), (True, True)])
def test_the_automatic_pass_never_saves_a_video_that_doesnt_play(env, monkeypatch, plays, saved):
    # M4, 2026-12-11: PocketMonstersMusic's Pokémon uploads (pWsgMQJzbYc, ...),
    # "UNPLAYABLE" on their watch page, became #5853's ... links
    from utils.database.datatables import BadYoutubeVideo
    session = env["session"]
    song = Song(id=5853, title="Goldenrod City", artist=Artist(name="GameBoy Sounds"))
    session.add(song)
    session.commit()
    env["matcher"].songs.append(song)
    env["matcher"].artists.append(song.artist)
    asked = []
    monkeypatch.setattr(sr, "video_plays", lambda video_id: asked.append(video_id) or plays)
    _request(env["inbox"], "2026-12-11_16-45-43_040.db",
             [{"title": "Goldenrod City", "artist": "GameBoy Sounds", "youtube_video_id": "pWsgMQJzbYc"}])

    ia.auto_resolve(session, pr.read_new_requests())

    assert asked == ["pWsgMQJzbYc"]
    assert (song.youtube_video_id == "pWsgMQJzbYc") is saved
    bad = session.query(BadYoutubeVideo).filter_by(video_id="pWsgMQJzbYc").one_or_none()
    assert (bad is not None) is (not saved)
    # The request is settled all the same: the song is in the database
    assert _names(env["inbox"], "processed") == ["2026-12-11_16-45-43_040.db"]
    assert session.query(SettledSongRequest).filter_by(title="Goldenrod City").one().song_id == 5853


def test_mdcli_keeps_an_explicit_full_album_answer_the_review_doesnt_offer(env):
    # 2026-12-11: "Feng Suave" / "EP" answered correct ... "full_album": true
    # was added as a plain song (#26989): the answer was dropped unsaid
    from agent_cli import request_review as rr
    [case] = _real_cases(env, [{"title": "EP", "artist": "Feng Suave", "duration_s": 300}])
    assert rc.full_album_offer(case) is False
    answer = {"option": "correct", "artist": "Feng Suave", "title": "Feng Suave EP", "full_album": True}
    assert rr._song_answer(case, answer) == ("Feng Suave", "Feng Suave EP", True)
    assert rr._song_answer(case, {**answer, "full_album": False})[2] is False


# ==================== 2026-12-16's playlist: songs stored under a slightly other artist ====================

def _first_choice_is_the_song(case, song) -> bool:
    from utils.ui import inbox_request_review as review
    return review._song_request_choices(case)[0].value == (review._SAME_SONG, song)


def test_a_song_of_an_artist_the_requested_name_starts_with_is_offered_not_pre_selected(env):
    # "Elijah N" / "I Will Find a Way" (2026-12-16): #1135 was stored under
    # "Elijah" (that one song), "Elijah N" being an artist too - add* was
    # offered. Without the video's data too (yt-dlp blocked, the automatic pass)
    song = _add(env["session"], "Elijah", "I Will Find a Way")
    _add(env["session"], "Elijah N", "Another Song")

    [case] = _reviewed_cases(env, [{"title": "I Will Find a Way", "artist": "Elijah N", "youtube_video_id": "v1"}])

    # Offered, never pre-selected (owner, 2026-12-17): "Queen" / Queen
    # Latifah's song would be the same reading
    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert case.possible_doubt
    assert not _first_choice_is_the_song(case, song)


def test_a_song_whose_artist_and_title_are_each_a_typo_apart_is_offered_not_pre_selected(env):
    # "Meja" / "All 'Bout The Money" (2026-12-16) was #1189 "Maja - All About The Money"
    song = _add(env["session"], "Maja", "All About The Money")
    _add(env["session"], "Somebody Else", "Another Song")
    env["videos"]["v1"] = {"title": "Meja - All 'Bout The Money", "channel": "MejaVEVO"}

    [case] = _reviewed_cases(env, [{"title": "All 'Bout The Money", "artist": "Meja", "youtube_video_id": "v1"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert case.possible_doubt
    assert not _first_choice_is_the_song(case, song)


def test_a_song_crediting_one_of_the_joined_artists_with_the_title_is_offered_not_pre_selected(env):
    # "Vanic x K.Flay" / "Make Me Fade" (2026-12-16) was #1187, Zella Day's with K.Flay
    from utils.database.datatables import AdditionalSongArtist
    session = env["session"]
    song = _add(session, "Zella Day", "Make Me Fade")
    kflay = _add(session, "K.Flay", "Blood in the Cut")
    session.add(AdditionalSongArtist(song_id=song.id, artist_id=kflay.artist.id, role="main"))
    session.commit()
    env["videos"]["v1"] = {"title": "Vanic x K.Flay - Make Me Fade", "channel": "Trap City"}

    [case] = _reviewed_cases(env, [{"title": "Make Me Fade", "artist": "Vanic x K.Flay", "youtube_video_id": "v1"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert case.possible_doubt
    assert not _first_choice_is_the_song(case, song)


def test_a_cover_of_the_requested_artist_by_the_channels_artist_is_offered(env):
    # "Baldur's Gate II + Dark Alliance" / "Acoustic Guitar Cover (with TABs)"
    # on "Guitars & Dragons" (2026-12-16) was #1137, that channel's cover of it
    session = env["session"]
    song = _add(session, "Guitars & Dragons", "Acoustic Guitar Medley")
    covered = _add(session, "Baldur's Gate II + Dark Alliance")
    song.covered_artist_id = covered.id
    _add(session, "Guitars & Dragons", "Skyrim Theme")
    session.commit()
    env["videos"]["v1"] = {"title": "Baldur's Gate II + Dark Alliance - Acoustic Guitar Cover (with TABs)",
                           "channel": "Guitars & Dragons"}

    [case] = _reviewed_cases(env, [{"title": "Acoustic Guitar Cover (with TABs)",
                                    "artist": "Baldur's Gate II + Dark Alliance", "youtube_video_id": "v1"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is_the_song(case, song)


@pytest.mark.parametrize("artist", ["", None, " - Topic"])
def test_a_request_without_an_artist_is_the_song_its_topic_description_credits(env, artist):
    # "" / "Melancholia" on " - Topic" (2026-12-16): "Melancholia · Mazolewski
    # · Porter" was #1177 Wojtek Mazolewski x John Porter's - only "correct" offered
    from utils.database.datatables import AdditionalSongArtist
    session = env["session"]
    song = _add(session, "Wojtek Mazolewski", "Melancholia")
    porter = _add(session, "John Porter", "Bad Times")
    session.add(AdditionalSongArtist(song_id=song.id, artist_id=porter.artist.id, role="main"))
    _add(session, "Someone Else", "Melancholia Blues")
    session.commit()
    env["videos"]["v1"] = {"title": "Melancholia", "channel": " - Topic"}
    env["descriptions"]["v1"] = ("Provided to YouTube by Agora Digital Music\n\nMelancholia · Mazolewski · Porter"
                                 "\n\nPhilosophia\n\n℗ 2021 Agora\n\nAuto-generated by YouTube.")
    row = {"title": "Melancholia", "youtube_video_id": "v1", **({"artist": artist} if artist is not None else {})}

    [case] = _reviewed_cases(env, [row])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert _first_choice_is_the_song(case, song)


def test_collecting_reads_no_description_for_a_request_without_an_artist(env, monkeypatch):
    # The automatic pass asks yt-dlp nothing for it: only the review, right before the case
    monkeypatch.setattr(rc, "fetch_video_description", lambda video_id: pytest.fail("fetched"))
    _add(env["session"], "Wojtek Mazolewski", "Melancholia")
    [case] = _real_cases(env, [{"title": "Melancholia", "artist": "", "youtube_video_id": "v1"}], fetch=True)
    assert case.pending and case.possible is None


# ==================== 2026-12-17's playlist ====================

@pytest.mark.parametrize("duration_s, offered", [(206, False), (3600, True)])  # as long as an album: may be it
def test_a_soundtrack_requests_track_is_never_offered_a_full_album_of_its_title(env, duration_s, offered):
    # "Original Soundtrack" / "The Last of Us Part II", 206 s: #39444 Gustavo
    # Santaolalla's full album of that title was pre-selected as the song
    album = _add(env["session"], "Gustavo Santaolalla", "The Last of Us Part II")
    album.kind = "full_album"
    env["session"].commit()
    env["videos"]["iAkWMD-5sm0"] = {"title": "The Last of Us Part II", "channel": "Original Soundtrack"}

    [case] = _reviewed_cases(env, [{"title": "The Last of Us Part II", "artist": "Original Soundtrack",
                                    "youtube_video_id": "iAkWMD-5sm0", "duration_s": duration_s}])

    assert (case.possible is not None and case.possible[0].id == album.id) is offered


@pytest.mark.parametrize("artist, title, stored", [
    ("嘘とカメレオン", "嘘とカメレオン「されど奇術師は賽を振る」MV", "されど奇術師は賽を振る"),
    # A halfwidth katakana middle dot, stored with the fullwidth one
    ("ポルカドットスティングレイ", "ポルカドットスティングレイ「テレキャスター･ストライプ」MV", "テレキャスター・ストライプ"),
    ("ポルカドットスティングレイ", "ポルカドットスティングレイ「テレキャスター･ストライプ」MUSIC VIDEO",
     "テレキャスター・ストライプ"),
    ("SHISHAMO", "SHISHAMO「中庭の少女たち」(Official Video)", "中庭の少女たち"),
    ("SHISHAMO", "SHISHAMO「中庭の少女たち」", "中庭の少女たち"),
])
def test_a_japanese_artist_title_upload_with_a_junk_word_after_it_is_offered(env, artist, title, stored):
    # 2026-12-17: "嘘とカメレオン「されど奇術師は賽を振る」MV" (#1396) and
    # "ポルカドットスティングレイ「テレキャスター･ストライプ」MV" (#1390) were offered nothing
    song = _add(env["session"], artist, stored)
    _add(env["session"], artist, "Another Song")
    env["videos"]["v1"] = {"title": title, "channel": f"{artist}official"}

    [case] = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert _first_choice_is_the_song(case, song)


def test_a_title_quoted_after_a_guest_credit_is_the_artists_song(env):
    # 2026-12-17: "Die Antwoord" / "ft. The Black Goat ‘ALIEN’" was offered
    # nothing, #1234 "Alien" stored; "The Black Goat" is no artist of the database
    song = _add(env["session"], "Die Antwoord", "Alien")
    _add(env["session"], "Die Antwoord", "Baby's on Fire")
    env["videos"]["yF2y5y7BxgM"] = {"title": "DIE ANTWOORD ft. The Black Goat ‘ALIEN’ (Official Video)",
                                    "channel": "Die Antwoord"}

    [case] = _reviewed_cases(env, [{"title": "ft. The Black Goat ‘ALIEN’", "artist": "Die Antwoord",
                                    "youtube_video_id": "yF2y5y7BxgM"}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert _first_choice_is_the_song(case, song)


@pytest.mark.parametrize("marked_cover", [True, False])
def test_a_title_artist_swap_with_a_cover_and_guest_credit_is_the_channels_song(env, marked_cover):
    # 2026-12-17: "The Edge of Glory" / "Walk off the Earth (Lady Gaga Cover)
    # Ft. Roomie" on Walk off the Earth's channel was offered only the reading
    # "Walk off the Earth" / "(Lady Gaga Cover) Ft. Roomie", pre-selected
    session = env["session"]
    gaga = _add(session, "Lady Gaga", "Poker Face")
    song = _add(session, "Walk off the Earth", "The Edge of Glory")
    _credit(session, song.id, "Roomie")
    _add(session, "Walk off the Earth", "Somebody That I Used to Know")
    if marked_cover:
        song.covered_artist_id = gaga.artist.id
    session.commit()
    title = "Walk off the Earth (Lady Gaga Cover) Ft. Roomie"
    env["videos"]["9iGWdpEoiE0"] = {"title": f"The Edge of Glory - {title}", "channel": "Walk off the Earth"}

    [case] = _reviewed_cases(env, [{"title": title, "artist": "The Edge of Glory",
                                    "youtube_video_id": "9iGWdpEoiE0"}])

    # Marked a cover: the swapped reading is the song, settled; else offered
    assert (case.existing if marked_cover else case.possible[0]).id == song.id
    assert case.pending is not marked_cover
    assert ("Walk off the Earth", "(Lady Gaga Cover) Ft. Roomie") not in case.suggestions


@pytest.mark.parametrize("artist, title, swapped", [
    # 2026-12-26: the title is the song's own, not the artist Perfect's or Passenger's name
    ("Lucas & Steve", "Perfect (feat. Haris) [LUM!X Remix]", None),
    ("Lucas & Steve", "Perfect (feat. Haris)", None),
    ("LUM!X x MOKABY & D.T.E x Gabry Ponte", "The Passenger (LaLaLa)", None),
    # Any other bracket says nothing against the swap
    ("I Follow Rivers", "Passenger (La Vie d'Adèle)", ("Passenger", "I Follow Rivers")),
    ("Live It Up", "Passenger feat. Will Smith", ("Passenger", "Live It Up ft. Will Smith")),
])
def test_a_title_that_only_sounds_like_an_artist_isnt_swapped(env, artist, title, swapped):
    for name in ("Perfect", "Passenger"):
        _add(env["session"], name, "Another Song")
    [case] = _real_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])
    assert case.pending and case.suggested == swapped


def test_a_reading_titled_only_with_credits_is_never_offered(env):
    [case] = _real_cases(env, [{"title": "Unrelated", "artist": "Nobody Known"}])
    case.suggested, case.also_suggested = ("Walk off the Earth", "(Lady Gaga Cover) Ft. Roomie"), [("A", "Song")]
    rs.drop_implausible_readings(case)
    assert case.suggestions == [("A", "Song")]


def test_a_joined_readings_known_artist_with_a_song_of_that_title_is_offered(env):
    # 2026-12-17: "ZuNamkiagna" / "\"1984\" & Archive: \"Collapse/Collide\""
    # was offered only "1984 & Archive" / "Collapse/Collide", pre-selected;
    # Archive's #2964 "Collapse/Collide" stored
    song = _add(env["session"], "Archive", "Collapse/Collide")
    _add(env["session"], "Archive", "Bullets")
    env["videos"]["hHd5OjCheV8"] = {"title": "\"1984\" & Archive: \"Collapse/Collide\"", "channel": "ZuNamkiagna"}

    [case] = _reviewed_cases(env, [{"title": "\"1984\" & Archive: \"Collapse/Collide\"", "artist": "ZuNamkiagna",
                                    "youtube_video_id": "hHd5OjCheV8", "duration_s": 542}])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert _first_choice_is_the_song(case, song)  # not the joined reading


def test_a_studio_version_request_is_the_original(env):
    # 2026-12-18: "Money - Pink Floyd HD (Studio Version)" found #1581 Pink
    # Floyd - Money but doubted it as "a version (other)": "Studio Version"
    # names the original recording, like "Album Version" (dropped from the title since 2026-12-26)
    song = _add(env["session"], "Pink Floyd", "Money", "Time")

    [case] = _reviewed_cases(env, [{"title": "Pink Floyd HD (Studio Version)", "artist": "Money",
                                    "youtube_video_id": "money1"}])

    assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id


def test_a_title_after_a_wave_dash_is_the_songs_title(env):
    # 2026-12-18: 杏里 / "I Can't Stop The Loneliness" was offered nothing;
    # #1560 is "悲しみがとまらない 〜I CAN'T STOP THE LONELINESS"
    song = _add(env["session"], "杏里", "悲しみがとまらない 〜I CAN'T STOP THE LONELINESS", "Cat's Eye",
                name_latin="Anri")

    [case] = _reviewed_cases(env, [{"title": "I Can't Stop The Loneliness", "artist": "杏里",
                                    "youtube_video_id": "anri1"}])

    assert case.possible is not None and case.possible[0].id == song.id


def test_a_trailing_mv_is_upload_junk(env):
    # 2026-12-18: "John Park(존박)" / "Falling MV" (1theK's upload) was
    # offered nothing; #1524 John Park(존박) - Falling. Found, as "M/V" was
    song = _add(env["session"], "John Park(존박)", "Falling", "Baby")
    env["videos"]["jp1"] = {"title": "John Park(존박) _ Falling MV", "channel": "1theK (원더케이)"}

    [case] = _reviewed_cases(env, [{"title": "Falling MV", "artist": "John Park(존박)", "youtube_video_id": "jp1"}])

    assert case.existing is song


@pytest.mark.parametrize("title, cut", [("Falling MV", "Falling"), ("Falling - MV", "Falling"),
                                        ("Falling mv", "Falling mv"), ("MV", "MV"), ("HMV", "HMV")])
def test_only_a_standalone_upper_case_mv_is_cut(title, cut):
    from utils.common.sanitize.text import strip_trailing_junk_suffix
    assert strip_trailing_junk_suffix(title) == cut


# ==================== Leina Radio's playlist of 2026-12-18 ====================
# Every request was a song music.db had already (from mp3 files, no link)


def _first_choice_is(case, song) -> bool:
    from utils.ui import inbox_request_review as review
    return review._song_request_choices(case)[0].value == (review._SAME_SONG, song)


@pytest.mark.parametrize("artist, title, video, stored", [
    # The band's own channel, yt-dlp's YouTube Music credit naming "Кино"
    # (#7133; the request's "Группа КИНО" is "Кино" with a first word more)
    ("Группа КИНО", "Группа крови",
     {"title": "Группа крови", "channel": "Группа КИНО", "artists": ["Кино"], "track": "Группа крови"},
     ("Кино", "Группа крови", {"name_latin": "Kino", "synonyms": "Виктор Цой"})),
    # The same on its Topic channel, by the Latin form
    ("Группа КИНО", "Группа крови", {"title": "Группа крови", "channel": "Kino - Topic"},
     ("Кино", "Группа крови", {"name_latin": "Kino", "synonyms": "Виктор Цой"})),
    # An uploader's channel, the title in another case
    ("lyapisvideo", "Ружовыя Акуляры",
     {"title": "Ружовыя Акуляры", "channel": "lyapisvideo", "artists": ["Ляпис Трубецкой"],
      "track": "Ружовыя Акуляры"},
     ("Ляпис Трубецкой", "Ружовыя акуляры", {"name_latin": "Lapis Trubieckoj"})),
    # A title of "?" and a bracket, a year and "Musikvideo" in the request
    ("Nena", "? Fragezeichen [1984] [Musikvideo]",
     {"title": "NENA | ? Fragezeichen [1984] [Musikvideo]", "channel": "NENA"}, ("Nena", "? (Fragezeichen)", {})),
    # The bracket's text without its bracket, in quotes
    ("Stray Kids", "(스트레이키즈) '특 S-Class'",
     {"title": "Stray Kids (스트레이키즈) '특 S-Class' Official Audio", "channel": "Uploader"},
     ("Stray Kids", "특 (S-Class)", {})),
    # "The" left out, the stored title "<title> - <its translation>"
    ("KLEZMATICS", "Barikadn",
     {"title": 'KLEZMATICS "Barikadn" (Barricades) - Live @ Town Hall NYC', "channel": "The Klezmatics"},
     ("The Klezmatics", "Barikadn - Barricades", {})),
    ("KLEZMATICS", "Barikadn", None, ("The Klezmatics", "Barikadn - Barricades", {})),
    # A joined name's parts in another order
    ("MARO & NASAYA", "I SEE IT COMING", None, ("NASAYA & MARO", "I SEE IT COMING", {})),
    # Both names in the other alphabet, junk before the artist
    ("new video by N.R.M.", "Minsk-Mensk",
     {"title": '"Minsk-Mensk" - new video by N.R.M.', "channel": "Thomas Nordanstad"},
     ("Н.Р.М.", "Мінск-Менск", {})),
])
def test_a_song_the_database_has_is_offered_first(env, artist, title, video, stored):
    name, stored_title, kw = stored
    song = _add(env["session"], name, stored_title, "Another Song", **kw)
    _add(env["session"], "Somebody Else", "Another Song")
    row = {"title": title, "artist": artist}
    if video is not None:
        env["videos"]["v1"] = video
        row["youtube_video_id"] = "v1"

    [case] = _reviewed_cases(env, [row])

    assert case.pending and case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


@pytest.mark.parametrize("remix_stored", [True, False])
def test_a_remix_named_after_a_year_is_offered_never_the_plain_song_first(env, remix_stored):
    # 2026-12-18: "You'll Never Find Another Love Like Mine 1976 Extended Meow
    # Mix" was offered the plain #19447 pre-selected, the remix #1658 stored
    session = env["session"]
    plain = _add(session, "Lou Rawls", "You'll Never Find Another Love Like Mine")
    if remix_stored:
        remix = Song(title="You'll Never Find Another Love Like Mine", artist=plain.artist, version_kind="remix",
                     version_label="Extended Meow Mix")
        session.add(remix)
        session.commit()

    [case] = _reviewed_cases(env, [{"title": "You'll Never Find Another Love Like Mine 1976 Extended Meow Mix",
                                    "artist": "Lou Rawls"}])

    assert case.pending
    if remix_stored:
        assert case.possible[0].id == remix.id and _first_choice_is(case, remix)
    else:
        assert case.possible is None or (case.possible[0].id == plain.id and case.possible_doubt)
        assert not _first_choice_is(case, plain)


def test_the_review_never_saves_a_video_that_doesnt_play(env, monkeypatch):
    # 2026-12-18: the request's bFeBa0ly4EA ("Video unavailable") became the
    # song's link through "correct" in the review; the automatic pass checks it
    from types import SimpleNamespace
    from utils.database.datatables import BadYoutubeVideo
    from utils.discoveries import import_engine
    from utils.ui import inbox_request_review as review

    session = env["session"]
    song = _add(session, "Kino Fan", "Song")
    monkeypatch.setattr(sr, "video_plays", lambda video_id: video_id != "bFeBa0ly4EA")
    cases = _real_cases(env, [{"title": "Added", "artist": "Kino Fan", "youtube_video_id": "bFeBa0ly4EA"},
                              {"title": "Same", "artist": "Kino Fan", "youtube_video_id": "bFeBa0ly4EA"},
                              {"title": "Plays", "artist": "Kino Fan", "youtube_video_id": "fine1234567"}])
    added, same, plays = cases

    # "It is #id already"
    sr.settle_as_song(session, same, song, sr.VideoCheck())
    session.commit()
    assert song.youtube_video_id is None and same.videos_unplayable == ["bFeBa0ly4EA"]
    assert session.query(BadYoutubeVideo).filter_by(video_id="bFeBa0ly4EA").count() == 1

    # Added (or corrected) through the import: its entry carries no such link
    imported = []
    monkeypatch.setattr(import_engine, "run_import_batch", lambda entries: imported.extend(entries) or [])
    monkeypatch.setattr(review, "submit_global_database_session", lambda: None)
    review._add_requested_songs(session, [(added, "Kino Fan", "Added", False), (plays, "Kino Fan", "Plays", False)])
    assert [e["youtube_video_id"] for e in imported] == [None, "fine1234567"]

    # Unknown (YouTube blocked the check): saved, as before
    monkeypatch.setattr(sr, "video_plays", lambda video_id: None)
    fresh = SimpleNamespace(**{"youtube_video_ids": ["x1"], "videos_unplayable": [], "existing": None})
    assert sr.unplayable_videos(session, fresh, video_check=sr.VideoCheck()) == []


def test_videos_are_checked_together_until_youtube_stops_answering():
    asked, told = [], []
    check = sr.VideoCheck(lambda video_id: asked.append(video_id) or video_id != "gone")
    check.ask_all(["a", "gone", "a", "b", None, "c", "d"], lambda done, total: told.append((done, total)))
    assert check.known == {"a": True, "gone": False, "b": True, "c": True, "d": True}
    assert sorted(asked) == ["a", "b", "c", "d", "gone"] and told[-1] == (5, 5)

    blocked = sr.VideoCheck(lambda video_id: None)
    blocked.ask_all([f"v{i}" for i in range(20)])
    assert len(blocked.known) < 8  # the rest is left to be asked one by one


# ==================== the "Pidvallia" playlist, 2026-12-19 ====================

def _cover(session, song, original_artist):
    covered = session.query(Artist).filter_by(name=original_artist).one_or_none() or Artist(name=original_artist)
    session.add(covered)
    session.flush()
    song.covered_artist_id = covered.id
    session.commit()
    return song


def test_a_squeaky_clean_version_is_the_song_pre_selected(env):
    # "Last Resort (Squeaky Clean Version)" was offered #1902 behind "add",
    # as "a version (other)": a clean / censored edit names a release
    song = _add(env["session"], "Papa Roach", "Last Resort")
    env["videos"]["v1"] = {"title": "Papa Roach - Last Resort (Squeaky Clean Version) (Official Music Video)",
                           "channel": "PapaRoachVEVO"}
    [case] = _reviewed_cases(env, [{"title": "Last Resort (Squeaky Clean Version)", "artist": "Papa Roach",
                                    "youtube_video_id": "v1"}])
    # Settled as the song, as "(Radio Edit)" is
    assert not case.pending and case.existing.id == song.id
    from utils.common.version_names import read_version
    for marker in ("Squeaky Clean Version", "Clean", "Censored Version", "Explicit Version", "Uncensored"):
        assert read_version(f"Last Resort ({marker})") is None


def test_a_known_artists_name_as_a_slash_piece_of_the_title_is_no_performer(env):
    # "Štefan / Stephen / Штефан" by Hrdza: "Stephen" (an artist of the
    # database) is the title in English
    song = _add(env["session"], "Hrdza", "Štefan")
    _add(env["session"], "Stephen", "Crossfire")
    env["videos"]["v1"] = {"title": "Štefan / Stephen / Штефан", "channel": "Hrdza"}
    [case] = _reviewed_cases(env, [{"title": "Štefan / Stephen / Штефан", "artist": "Hrdza",
                                    "youtube_video_id": "v1"}])
    assert case.pending and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


def test_a_slash_piece_naming_another_artist_beside_no_title_still_doubts(env):
    # Only a piece beside the song's own title is a translation of it
    song = _add(env["session"], "Hrdza", "Štefan")
    _add(env["session"], "Stephen", "Crossfire")
    env["videos"]["v1"] = {"title": "Hrdza - Štefan (Stephen cover)", "channel": "someone"}
    [case] = _reviewed_cases(env, [{"title": "Štefan (Stephen cover)", "artist": "Hrdza", "youtube_video_id": "v1"}])
    assert case.possible is None or case.possible_doubt


@pytest.mark.parametrize("stored", ["Nur weißt du nichts davon", "Nur weisst du nichts davon"])
def test_a_series_name_after_the_artist_is_no_performer(env, stored):
    # "Held Gothic Hip Hop" / "NUR weißt DU nichts DAVON": "Gothic Hip Hop" is
    # the series (a hip-hop parody of the game Gothic), "Gothic" its soundtrack
    song = _add(env["session"], "Held", stored)
    _add(env["session"], "Gothic", "Main Theme")
    env["videos"]["v1"] = {"title": '"NUR weißt DU nichts DAVON" - Held 🎵 Gothic Hip Hop 🎶', "channel": "Jorgenson"}
    [case] = _reviewed_cases(env, [{"title": "NUR weißt DU nichts DAVON", "artist": "Held Gothic Hip Hop",
                                    "youtube_video_id": "v1"}])
    assert case.pending and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


def test_a_known_artist_named_with_the_performer_in_the_artist_field_still_doubts(env):
    # "Held Gothic" names Gothic whole after the performer: no descriptor words left
    song = _add(env["session"], "Held", "Nur weißt du nichts davon")
    _add(env["session"], "Gothic", "Main Theme")
    env["videos"]["v1"] = {"title": "Held & Gothic - Nur weißt du nichts davon", "channel": "Jorgenson"}
    [case] = _reviewed_cases(env, [{"title": "Nur weißt du nichts davon", "artist": "Held Gothic",
                                    "youtube_video_id": "v1"}])
    assert case.possible is None or case.possible_doubt


def test_a_subtitled_upload_with_a_cut_bracket_is_the_song(env):
    # "The Hammer Has Fallen PL (polskie" (Leina Radio cut the bracket),
    # "Sabaton - The Hammer Has Fallen PL (polskie napisy)": nothing offered
    song = _add(env["session"], "Sabaton", "The Hammer Has Fallen")
    env["videos"]["v1"] = {"title": "Sabaton - The Hammer Has Fallen PL (polskie napisy)", "channel": "GhostDog780430"}
    [case] = _reviewed_cases(env, [{"title": "The Hammer Has Fallen PL (polskie", "artist": "Sabaton",
                                    "youtube_video_id": "v1"}])
    assert not case.pending and case.existing.id == song.id
    for title, cut in [("Song (napisy PL)", "Song"), ("Song PL napisy", "Song"), ("Song (English", "Song"),
                       ("Fall In", "Fall In"), ("English", "English"), ("Hold Me With", "Hold Me With")]:
        assert rd.title_without_request_junk(title, "Sabaton") == cut


def test_a_cover_named_after_its_original_artist_is_the_performers_song(env):
    # "Daft Punk | Something About Us | Pomplamoose", asked as Pomplamoose /
    # "Daft Punk": #1807, a cover of Daft Punk
    session = env["session"]
    _add(session, "Daft Punk", "Something About Us", "Get Lucky")
    song = _cover(session, _add(session, "Pomplamoose", "Something About Us", "Another Song"), "Daft Punk")
    env["videos"]["v1"] = {"title": "Daft Punk | Something About Us | Pomplamoose", "channel": "PomplamooseMusic"}
    [case] = _reviewed_cases(env, [{"title": "Daft Punk", "artist": "Pomplamoose", "youtube_video_id": "v1"}])
    assert case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


@pytest.mark.parametrize("artist, title, video, stored, original", [
    ("GTASeriesVideos", "GTA 4 Theme Song Piano Cover (Liberty City Nocturne)",
     "GTA 4 Theme Song Piano Cover (Liberty City Nocturne)", ("GTASeriesVideos", "GTA 4 Theme Song"),
     "Michael Hunter"),
    ("Philipp", "If Pumped Up Kicks was an 80s song... (Synthwave Cover)",
     "If Pumped Up Kicks was an 80s song... (Synthwave Cover)", ("Philipp", "Pumped Up Kicks"), "Foster the People"),
])
def test_the_performers_one_cover_named_inside_a_cover_request_is_offered(env, artist, title, video, stored,
                                                                           original):
    session = env["session"]
    song = _cover(session, _add(session, stored[0], stored[1], "Something Else"), original)
    env["videos"]["v1"] = {"title": video, "channel": artist}
    [case] = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])
    assert case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


@pytest.mark.parametrize("stored, cover", [
    ("Pumped Up Kicks", False),   # not a cover: the performer's own song
    ("Pumped Up", True),          # too short to name a song by itself
])
def test_a_cover_request_isnt_offered_a_plain_song_or_a_short_title_inside_it(env, stored, cover):
    session = env["session"]
    song = _add(session, "Philipp", stored, "Something Else")
    if cover:
        _cover(session, song, "Foster the People")
    [case] = _reviewed_cases(env, [{"title": "If Pumped Up Kicks was an 80s song... (Synthwave Cover)",
                                    "artist": "Philipp"}])
    assert case.possible is None


def test_a_live_cover_with_its_series_in_the_artist_field_is_the_song(env):
    # "Martin Miller & Kirk Fletcher - Live in Studio" / "Get Lucky (Daft Punk
    # & Pharrell Williams Cover)": #1846, live "Live in Studio", a cover
    session = env["session"]
    _add(session, "Daft Punk", "Get Lucky", "Something About Us")
    _add(session, "Pharrell Williams", "Happy")
    miller = _add(session, "Martin Miller", "Other Song").artist
    fletcher = _add(session, "Kirk Fletcher", "His Song").artist
    song = Song(title="Get Lucky", artist=miller, version_kind="live", version_label="Live in Studio")
    session.add(song)
    session.commit()
    from utils.database.datatables import AdditionalSongArtist
    session.add(AdditionalSongArtist(song_id=song.id, artist_id=fletcher.id, role="main"))
    session.commit()
    _cover(session, song, "Daft Punk")
    env["videos"]["v1"] = {"title": "Get Lucky (Daft Punk & Pharrell Williams Cover) - Martin Miller & Kirk Fletcher "
                                    "- Live in Studio", "channel": "Martin Miller"}
    [case] = _reviewed_cases(env, [{"title": "Get Lucky (Daft Punk & Pharrell Williams Cover)",
                                    "artist": "Martin Miller & Kirk Fletcher - Live in Studio",
                                    "youtube_video_id": "v1"}])
    assert case.possible is not None and case.possible[0].id == song.id
    assert not case.possible_doubt and _first_choice_is(case, song)


# ---- the playlist "Czornobajiwka" (2026-12-22): 11 of its 12 songs were in the database ----

@pytest.mark.parametrize("artist, title, performer, stored", [
    ("Ki czort", "videoklip", "Ørganek", "Ki czort"),
    ('"Czeczenia" (Chechnya)', "Polish song about the war in Chechnya", "Leszek Czajkowski", "Czeczenia"),
])
def test_a_title_saying_what_the_upload_is_offers_the_song_its_artist_part_names(env, artist, title, performer, stored):
    session = env["session"]
    song = _add(session, performer, stored, "Another")
    env["videos"]["v1"] = {"title": f"{artist} - {title}", "channel": "ada19z"}
    [case] = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])
    assert case.pending and case.possible[0].id == song.id  # offered, never settled
    _add(session, "Somebody Else", stored)
    env["videos"]["v2"] = env["videos"]["v1"]
    case = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v2"}])[-1]
    assert case.possible is None  # two songs of the title


@pytest.mark.parametrize("channel, covers, offered", [
    ("the_miracle_aligner", "ABBA", True), ("the_miracle_aligner", "Somebody Else", False), ("a_fan", "ABBA", False),
])
def test_a_cover_on_its_performers_channel_isnt_the_original(env, channel, covers, offered):
    session = env["session"]
    _add(session, "ABBA", "Gimme! Gimme! Gimme!")
    song = _add(session, "The miracle aligner", "Gimme Gimme Gimme", "House Of The Rising Sun")
    if covers == "ABBA":
        song.covered_artist_id = session.query(Artist).filter_by(name="ABBA").one().id
        session.commit()
    else:
        _cover(session, song, covers)
    env["videos"]["v1"] = {"title": "Abba - Gimme Gimme Gimme Cover in Attic Greek (BRONZECORE)", "channel": channel}
    [case] = _reviewed_cases(env, [{"title": "Gimme Gimme Gimme Cover in Attic Greek (BRONZECORE)", "artist": "ABBA",
                                    "youtube_video_id": "v1"}])
    assert (case.possible is not None and case.possible[0].id == song.id) == offered


def test_a_soundtrack_videos_credit_after_the_pipe_is_the_reading(env):
    env["videos"]["v1"] = {"title": 'GTA 2 (GTA II) - KREZ | E=MC Good Times - "Jacking In Hilltown"',
                           "channel": "GTA Soundtracks"}
    row = {"title": "KREZ", "artist": "GTA 2 (GTA II)", "youtube_video_id": "v1"}
    [case] = _reviewed_cases(env, [row])
    assert case.pending and case.suggested == ("E=MC Good Times", "Jacking In Hilltown")


def test_a_generic_channels_censored_title_is_the_credited_artists_song(env):
    song = _add(env["session"], "ISKRY", "F__K PUTIN!")
    env["videos"]["v1"] = {"title": "F**K PUTIN!", "channel": "Release - Topic"}
    env["descriptions"]["v1"] = "Provided to YouTube by eMuzyka\n\nF**K PUTIN! · ISKRY\n\nF**K PUTIN!"
    [case] = _reviewed_cases(env, [{"title": "F**K PUTIN!", "artist": "Release", "youtube_video_id": "v1"}])
    assert not case.pending and case.existing.id == song.id


# ==================== The history playlists (2026-12-23) ====================

@pytest.mark.parametrize("artist, title, video_title", [
    ("Gladys Knight & The Pips", "Midnight Train to Georgia",
     "Gladys Knight & The Pips - Midnight Train to Georgia (Official Audio)"),
    ("Papaya / Papaja", "Urszula Dudziak", "Papaya / Papaja - Urszula Dudziak (orygniał z 1976)"),
    ("Basia Trzetrzelewska", "Piosenka zakochanie - Opole 76",
     'Basia Trzetrzelewska - "Piosenka zakochanie" - Opole 76'),
    ("Marino-Marini", "Nie Płacz Kiedy Odjadę - 1961 - H264 - Bibloteka - BICEPS",
     "Marino-Marini - Nie Płacz Kiedy Odjadę - 1961 - H264 - Bibloteka - BICEPS"),
    ("Tom Grennan", "Don't Break the Heart", "Tom Grennan - Don't Break the Heart (Official Video)"),  # 2026-12-27
    ("Serj Tankian", "Goodbye - Gate 21 (Rock Remix)",  # 2026-12-29
     'Serj Tankian "Goodbye - Gate 21 (Rock Remix)" - Official Video Featuring The FCC And Tom Morello'),
])
def test_no_artist_is_guessed_when_the_video_starts_with_the_asked_one(env, artist, title, video_title):
    env["matcher"].artists += [Artist(id=501, name="The Midnight"), Artist(id=502, name="Urszula"),
                               Artist(id=503, name="Heart")]
    row = {"artist": artist, "title": title, "youtube_video_id": "hist"}
    env["videos"]["hist"] = {"title": video_title, "channel": "Fan"}
    _request(env["inbox"], "2026-12-23_09-23-31_060.db", [row])

    _, [case] = _cases(env)

    assert all(reading[0] not in ("The Midnight", "Urszula", "Heart", "Piosenka zakochanie", title.split(" - ")[0])
               for reading in case.suggestions)


def test_the_guess_stays_when_the_video_doesnt_start_with_the_asked_artist(env):
    env["matcher"].artists.append(Artist(id=501, name="The Midnight"))
    env["videos"]["fan"] = {"title": "Midnight Train to Georgia", "channel": "Some Uploader"}
    _request(env["inbox"], "2026-12-23_09-23-31_060.db",
             [{"artist": "Some Uploader", "title": "Midnight Train to Georgia", "youtube_video_id": "fan"}])

    _, [case] = _cases(env)

    assert case.suggested == rd.suggested_artist_title("Some Uploader", "Midnight Train to Georgia", env["matcher"])


@pytest.mark.parametrize("artist, title, read", [
    ("He-man", "HEYYEYAAEYAAAEYAEYAA (Ukrainian Cover) [UkrTrashDub]", "UkrTrashDub"),
    ("Weeknd & Кино", "Закрой за мной дверь (Blinding Lights) Mashup by Creador", "Creador"),
])
def test_a_credit_at_the_titles_end_stays_whatever_the_video_starts_with(env, artist, title, read):
    # Both right among the settled requests, their videos titled "<asked artist> - ..."
    # (the bracket: the real matcher compares without punctuation)
    env["matcher"].artists.append(Artist(id=501, name=read, synonyms=f"[{read}]"))
    env["videos"]["v"] = {"title": f"{artist} - {title}", "channel": "Fan"}
    _request(env["inbox"], "2026-12-27_10-00-00_001.db", [{"artist": artist, "title": title, "youtube_video_id": "v"}])

    _, [case] = _cases(env)

    assert case.suggested[0] == read


@pytest.mark.parametrize("artist, title, read", [
    ("03 I Never Woke Up In Handcuffs Before", "Hans Zimmer - Sherlock Holmes Score",
     ("Hans Zimmer", "I Never Woke Up In Handcuffs Before")),
    ('"Refugee"', "Tom Petty & The Heartbreakers - DAMN THE TORPEDOES", ("Tom Petty and the Heartbreakers", "Refugee")),
    # The artist field names no song: read as before
    ("Fifa 2000 Soundtrack", "Hans Zimmer - Joy!", ("Hans Zimmer", "Joy!")),
    ("KARAOKE", "Hans Zimmer - The Score", ("Hans Zimmer", "The Score")),
    ("Some Uploader", "Nobody Known - Sherlock Holmes Score", ("Nobody Known", "Sherlock Holmes Score")),
])
def test_a_title_before_a_known_artist_and_the_album(env, artist, title, read):
    env["matcher"].artists += [Artist(id=501, name="Hans Zimmer"), Artist(
        id=502, name="Tom Petty and the Heartbreakers", synonyms="Tom Petty & The Heartbreakers")]
    assert rd.suggested_artist_title(artist, title, env["matcher"]) == read


@pytest.mark.parametrize("title, split", [
    ("Narwhals : animated music video : MrWeebl", None),
    ("Narwhals: Official Video", None),
    ("Paramore: crushcrushcrush official video", ("Paramore", "crushcrushcrush official video")),
    ("Madonna: Music", ("Madonna", "Music")),
    ("Disgaea : Hell's Whisper", ("Disgaea", "Hell's Whisper")),
])
def test_a_colon_before_upload_words_splits_nothing(title, split):
    assert rd._split_title(title) == split


def test_the_videos_are_asked_of_the_data_api_at_once(env, monkeypatch):
    from utils.youtube import manage_youtube_playlists as m
    calls = []

    def api(ids, streams=None, details=None):
        calls.append(list(ids))
        details["v1"] = {"title": "Группа крови", "channel": "Группа КИНО",
                         "description": "Provided to YouTube by X\n\nГруппа крови · Кино\n\nГруппа крови"}
        return {}
    monkeypatch.setattr(m, "videos_exist_via_api", api)
    asked = []
    monkeypatch.setattr(rc, "fetch_video_info", lambda v: asked.append(v) or {"title": "t", "channel": "c"})
    _request(env["inbox"], "2026-12-23_09-23-31_060.db",
             [{"artist": "A", "title": "One", "youtube_video_id": "v1"},
              {"artist": "B", "title": "Two", "youtube_video_id": "v2"}])
    _cases(env)
    asked.clear()

    info = rc.cached_video_info("v1")
    assert len(calls) == 1 and sorted(calls[0]) == ["v1", "v2"]
    assert (info["channel"], info["track"], info["artists"]) == ("Группа КИНО", "Группа крови", ["Кино"])
    rc._video_infos.pop("v2", None)
    assert rc.cached_video_info("v2")["channel"] == "c" and asked == ["v2"]  # not listed: yt-dlp


# ---- 2026-12-23: songs the database has, behind "add" in the review ----

@pytest.mark.parametrize("title, expected", [
    ("Czôrné pòdniebienié WIDEO", "Czôrné pòdniebienié"),
    ("Czarne i białe NOWOŚĆ", "Czarne i białe"),
    ("Song - WIDEO", "Song"),
    # A title that is the word, ends in it or is all capitals
    ("WIDEO", "WIDEO"), ("Wideo", "Wideo"), ("Moje wideo", "Moje wideo"), ("MOJE WIDEO", "MOJE WIDEO"),
    ("Nowość", "Nowość"), ("Stara nowość", "Stara nowość"), ("MEGAWIDEO", "MEGAWIDEO"), ("99 WIDEO", "99 WIDEO"),
])
def test_a_polish_upload_word_in_capitals_is_cut_to_find_the_song(title, expected):
    assert rd.title_without_request_junk(title, "Someone") == expected


def test_a_title_with_wideo_after_it_is_the_song_the_stored_titles_kept(env):
    session = env["session"]
    song = _add(session, "Dawid Zły", "Wszëtce Lëdze", "Moje")
    [settled, other] = _real_cases(env, [{"title": "Wszëtce Lëdze WIDEO", "artist": "Dawid Zły"},
                                         {"title": "Moje Wideo", "artist": "Dawid Zły"}])
    assert settled.status == rc.ALREADY_IN_DATABASE and settled.existing.id == song.id
    assert other.pending
    # Only for matching: neither an added song's nor a merged one's title loses it
    assert other.metadata("Dawid Zły", "Inne WIDEO").title == "Inne WIDEO"
    from utils.database.song_duplicates import clean_title
    assert clean_title("Inne (Wideo)") == "Inne (Wideo)"


@pytest.mark.parametrize("artist, title, stored, others, sure", [
    # The first word of the artist's name, "Anya" another artist
    ("Ania", "Nigdy więcej nie tańcz ze mną", ("Ania Dąbrowska", "Nigdy więcej nie tańcz ze mną"),
     [("Anya", "Something")], True),
    # ... somebody else has the title, it is a short one, or an artist is called just that
    ("Ania", "Nigdy więcej nie tańcz ze mną", ("Ania Dąbrowska", "Nigdy więcej nie tańcz ze mną"),
     [("Edyta", "Nigdy więcej nie tańcz ze mną")], False),
    ("Ania", "Tęsknię", ("Ania Dąbrowska", "Tęsknię"), [], False),
    ("Queen", "Long Song With Many Words", ("Queen Latifah", "Long Song With Many Words"),
     [("Queen", "Bohemian Rhapsody")], False),
    # ... or it isn't the very title
    ("Ania", "Nigdy więcej nie tańcz ze mno", ("Ania Dąbrowska", "Nigdy więcej nie tańcz ze mną"), [], False),
    # The artist's channel
    ("Céu (Oficial)", "Malemolencia", ("Céu", "Malemolência"), [], True),
    ("Céu (Lisboa)", "Malemolencia", ("Céu", "Malemolência"), [], False),
])
def test_the_artist_surely_meant_is_pre_selected(env, monkeypatch, artist, title, stored, others, sure):
    monkeypatch.setattr("utils.common.musicbrainz_artists.artist_on_musicbrainz", lambda name: True)
    song = _add(env["session"], *stored)
    for other in others:
        _add(env["session"], *other)
    [case] = _reviewed_cases(env, [{"title": title, "artist": artist}])
    assert case.pending  # never settled by itself
    if sure:
        assert case.possible[0].id == song.id
        assert not case.possible_doubt and _first_choice_is(case, song)
    else:
        assert not _first_choice_is(case, song)


def test_another_ania_in_the_videos_title_still_doubts(env):
    song = _add(env["session"], "Ania Dąbrowska", "Nigdy więcej nie tańcz ze mną")
    _add(env["session"], "Ania Wyszkoni", "Something")
    env["videos"]["v1"] = {"title": "Ania Wyszkoni - Nigdy więcej nie tańcz ze mną", "channel": "someone"}
    rc.cached_video_info("v1")
    [case] = _reviewed_cases(env, [{"title": "Nigdy więcej nie tańcz ze mną", "artist": "Ania",
                                    "youtube_video_id": "v1"}])
    assert case.possible[0].id == song.id
    assert "Ania Wyszkoni" in case.possible_doubt and not _first_choice_is(case, song)


@pytest.mark.parametrize("artist, video, sure", [
    ("Упершыню па-беларуску! Маргарыта Ляўчук feat. Nizkiz", None, True),
    ("Хтосьці feat. Nizkiz", None, False),   # the song's own artist isn't named
    # The video names a version Leina Radio cut off ("Dawid Podsiadło i Kaśka Sochacka" / "samoloty")
    ("Упершыню па-беларуску! Маргарыта Ляўчук feat. Nizkiz",
     "Маргарыта Ляўчук feat. Nizkiz - Царыца Ночы (Live @ Odra)", False),
])
def test_a_request_naming_all_the_songs_artists_is_it(env, artist, video, sure):
    from utils.database.datatables import AdditionalSongArtist
    session = env["session"]
    song = _add(session, "Маргарыта Ляўчук", "Царыца Ночы (В.А.Моцарт)")
    guest = _add(session, "Nizkiz", "Небяспечна")
    session.add(AdditionalSongArtist(song_id=song.id, artist_id=guest.artist.id, role="feat"))
    session.commit()
    env["videos"]["v1"] = video and {"title": video, "channel": "someone"}
    [case] = _reviewed_cases(env, [{"title": "Царыца Ночы (В.А.Моцарт)", "artist": artist, "youtube_video_id": "v1"}])
    assert case.pending and case.possible[0].id == song.id
    assert bool(case.possible_doubt) != sure and _first_choice_is(case, song) == sure


@pytest.mark.parametrize("originals_title, video, sure", [
    ("Goodbye Horses", None, True),
    ("Goodbye Horses", "The Airborne Toxic Event - Goodbye Horses (Q Lazzarus Cover)", True),
    ("Another Song", None, False),  # the credited artist has no such song: may be the performer
    # ... somebody else is named besides the original's artist
    ("Goodbye Horses", "Okean Elzy: The Airborne Toxic Event - Goodbye Horses (Q Lazzarus Cover) Muse", False),
])
def test_the_original_artist_of_a_cover_credit_is_no_other_performer(env, originals_title, video, sure):
    session = env["session"]
    song = _add(session, "The Airborne Toxic Event", "Goodbye Horses")
    _add(session, "Q Lazzarus", originals_title)
    _add(session, "Muse", "Uprising")
    row = {"title": "Goodbye Horses (Q Lazzarus Cover)", "artist": "The Airborne Toxic Event"}
    if video:
        env["videos"]["v1"] = {"title": video, "channel": "someone"}
        row["youtube_video_id"] = "v1"
    [case] = _reviewed_cases(env, [row])
    assert case.pending and case.possible[0].id == song.id
    assert bool(case.possible_doubt) != sure and _first_choice_is(case, song) == sure


# ==================== Old YouTube playlists, batch 2, 2026-12-24 ====================

@pytest.mark.parametrize("artist, title, length, stored, length_known, doubt", [
    # Only the song's title says which recording it is
    ("The Ball & Chain", "When we split up", 259, "When We Split Up (Vilnius Temperature (-9 °C)", 209, "Vilnius"),
    ("The Ball & Chain", "I Got You", 168, "I Got You (I Feel Good)", 168, "I Feel Good"),
    # ... or only what every recording may: junk, a guest, a year, the release; or the request says it too
    ("The Ball & Chain", "I Got You", None, "I Got You (Official Video)", None, None),
    ("The Ball & Chain", "I Got You", None, "I Got You (feat. Muse)", None, None),
    ("The Ball & Chain", "I Got You", None, "I Got You (2011 Remaster)", None, None),
    ("The Ball & Chain", "I Got You (Radio Edit)", None, "I Got You", None, None),
    ("The Ball & Chain", "I Got You (I Feel Good) Lyrics", None, "I Got You (I Feel Good)", None, None),
    # Artists the song doesn't credit
    ("The Ball & Chain, Smolik", "I Got You", None, "I Got You", None, "Smolik"),
    ("The Ball & Chain", "I Got You feat. Piotr Rogucki", None, "I Got You", None, "Rogucki"),
    # The length counts only for names that aren't quite the song's
    ("The Ball & Chain", "I Got You", 400, "I Got You", 200, None),
    ("The Ball & Chain", "I Got You (whatever)", 400, "I Got You", 200, "400 s"),
    ("The Ball & Chain", "I Got You (whatever)", 230, "I Got You", 200, None),
])
def test_a_request_its_names_reach_loosely_is_only_offered(env, monkeypatch, artist, title, length, stored,
                                                           length_known, doubt):
    song = _add(env["session"], "The Ball & Chain", stored)
    _library(monkeypatch, *([(length_known, song, "x.mp3")] if length_known else []))
    [case] = _real_cases(env, [{"title": title, "artist": artist, "duration_s": length}])
    if doubt is None:
        assert case.status == rc.ALREADY_IN_DATABASE and case.existing.id == song.id
        return
    assert case.pending and case.possible[0].id == song.id
    assert doubt in case.possible_doubt and not _first_choice_is(case, song)
    assert env["session"].query(SettledSongRequest).count() == 0


def test_a_joined_request_is_the_song_crediting_everyone_and_a_known_video_always_is(env):
    session = env["session"]
    wizje = _add(session, "Miuosh", "Wizje")
    _credit(session, wizje.id, "Smolik", "main")
    _credit(session, wizje.id, "Piotr Rogucki")
    session.commit()
    joined, by_video = _real_cases(env, [
        {"title": "Wizje feat. Rogucki", "artist": "MIUOSH, SMOLIK"},  # a surname is the guest too
        {"title": "Wizje feat. Nobody", "artist": "MIUOSH, NOSPR", "youtube_video_id": "chrom"}])
    assert joined.existing.id == wizje.id and by_video.existing.id == 1


# ==================== batch of 2026-12-25: five songs offered nothing ====================

def _one(env, artist, title, video=None):
    _request(env["inbox"], "2026-12-25_16-37-34_081.db",
             [{"title": title, "artist": artist, "youtube_video_id": "v1" if video else None}])
    if video:
        env["videos"]["v1"] = video
    _, [case] = _cases(env)
    return case


def test_a_polish_official_video_tail_is_cut(env):
    assert _one(env, "Happysad", "Zanim pójdę - oficjalne video").suggested == ("Happysad", "Zanim pójdę")


@pytest.mark.parametrize("artist, video_title, expected", [
    ("Whitesnake TV", "Whitesnake - Here I Go Again (Official Music Video)", ("Whitesnake", "Here I Go Again")),
    ("familyboombox TV", "BoomBox - Here I Go Again", None),                     # the title names another name
    ("BoomBox TV", "BoomBox - Here I Go Again", ("Бумбокс", "Here I Go Again")),  # as the database spells it
    ("Rhymesayers TV", "Atmosphere - Here I Go Again", None),                    # a label's channel
    ("Whitesnake TV", "Here I Go Again", None),
])
def test_a_tv_channel_is_the_artist_its_videos_title_names(env, artist, video_title, expected):
    case = _one(env, artist, "Here I Go Again", {"title": video_title, "channel": artist})
    assert case.suggested == expected
    assert (case.suggested_from == rd.SUGGESTED_FROM_TV_CHANNEL) is (expected is not None)


@pytest.mark.parametrize("artist, title, expected", [
    ("Behind Blue Eyes - Okean Elzy", "Tradução PT-BR e Clip.", ("Okean Elzy", "Behind Blue Eyes")),
    ("Okean Elzy - Behind Blue Eyes", "Tradução PT-BR e Clip.", ("Okean Elzy", "Behind Blue Eyes")),
    ("Behind Blue Eyes - Nobody", "Tradução PT-BR e Clip.", None),       # no side known
    ("Elise Trouw - Okean Elzy", "Tradução PT-BR e Clip.", None),        # both are
])
def test_a_title_and_its_artist_in_the_artist_field_are_split(env, artist, title, expected):
    case = _one(env, artist, title)
    assert case.suggested == expected
    assert (case.suggested_from == rd.SUGGESTED_FROM_ARTIST_FIELD) is (expected is not None)


def test_a_real_title_leaves_the_artist_field_alone(env):
    assert rd.artist_field_reading("Behind Blue Eyes - Okean Elzy", "Obiymy", env["matcher"]) is None


def test_a_live_marker_said_twice_finds_the_song(env):
    case = _one(env, "Elise Trouw", "Chromatic na Żywo (Live)")
    assert case.pending and case.possible[0].id == 1 and case.possible_doubt  # offered, not pre-selected


def test_the_videos_whole_title_is_a_songs(env):
    session = env["session"]
    session.add(Song(id=3, title="KOF XIV Main Theme Follow Me", artist=Artist(id=40, name="KOF XIV OST")))
    session.commit()
    case = _one(env, "SNK", "KOF XIV", {"title": "KOF XIV｜Main Theme｜FOLLOW ME (Full)", "channel": "SNK OFFICIAL"})
    assert case.possible is None  # nobody asked for the video's data
    rc._api_infos["v1"] = env["videos"]["v1"]
    assert rs.video_titled_song(case, rs.TitleIndex(session))[0].id == 3
    session.add(Song(id=4, title="KOF XIV - Main Theme: Follow Me", artist=session.get(Artist, 30)))
    session.flush()
    assert rs.video_titled_song(case, rs.TitleIndex(session)) is None  # two songs titled so


@pytest.mark.parametrize("title, file_name, offered", [
    # 2026-12-25: the original's file is as long as its remix's video
    ("Stressed Out (Tomsize Remix)", "twenty one pilots - Stressed Out.mp3", False),
    ("Stressed Out (Tomsize Remix)", "twenty one pilots - Stressed Out (Tomsize Remix).mp3", True),
    ("Stressed Out (Official Clip) x", "twenty one pilots - Stressed Out.mp3", True),
])
def test_a_library_file_of_the_original_isnt_offered_for_a_remix(env, monkeypatch, title, file_name, offered):
    song = _add(env["session"], "twenty one pilots", "Stressed Out")
    _library(monkeypatch, (204, song, f"13. List/{file_name}", "twenty one pilots", "Stressed Out"))
    [case] = _real_cases(env, [{"title": title, "artist": "twenty one pilots", "duration_s": 204}])
    assert case.pending
    assert (case.possible is not None) == offered


@pytest.mark.parametrize("title, offered", [
    ("Sing Me to Sleep", False),                     # 2026-12-25: was offered the remix #4816
    ("Sing Me to Sleep (Marshmello Remix) by Alan Walker", True),
])
def test_a_remix_isnt_offered_for_the_plain_title(env, title, offered):
    remix = _add(env["session"], "Alan Walker", "Sing Me to Sleep")
    remix.version_kind, remix.version_label = "remix", "Marshmello Remix"
    env["session"].commit()
    [case] = _real_cases(env, [{"title": title, "artist": "Alan Walker"}])
    assert case.pending
    assert (case.possible is not None and case.possible[0].id == remix.id) == offered


# ==================== Old YouTube playlists, batch 8, 2026-12-26 ====================

@pytest.mark.parametrize("project, length, doubt", [
    (None, 320, None),
    (None, 312, "312 s"),            # the only known length is 332 s
    ("Męskie Granie", 332, "Męskie Granie"),  # 2026-12-26: its recording was pre-selected for the studio one
])
def test_a_song_that_may_be_another_recording_is_offered_with_a_doubt(env, monkeypatch, project, length, doubt):
    from utils.database.datatables import Project
    song = _add(env["session"], "Krzysztof Zalewski", "Jak dobrze")
    song.project = Project(name=project) if project else None
    env["session"].commit()
    _library(monkeypatch, (332, song, "x.mp3"))
    [case] = _reviewed_cases(env, [{"title": "Jak dobrze by Krzysztof Zalewski", "artist": "Whoever",
                                    "duration_s": length}])
    assert case.pending and case.possible[0].id == song.id
    assert (case.possible_doubt is None) if doubt is None else doubt in case.possible_doubt
    assert _first_choice_is(case, song) == (doubt is None)


def test_a_song_whose_guests_only_are_named_is_offered(env):
    # Kojey Radical's "Water" was offered nothing: only its guests are named in full
    session = env["session"]
    water = _add(session, "Kojey Radical", "Water")
    _add(session, "Someone", "Kojey")
    for guest in ("Mahalia", "Swindle"):
        _credit(session, water.id, guest, "main")
    session.commit()
    env["videos"]["v1"] = {"title": "Kojey- Water with Mahalia & Swindle (FIFA 19 Official Soundtrack)", "channel": "fan"}
    [case] = _reviewed_cases(env, [{"title": "Kojey", "artist": "Water with Mahalia & Swindle",
                                    "youtube_video_id": "v1"}])
    assert case.possible is not None and case.possible[0].id == water.id


def test_a_videos_whole_title_is_a_song_stored_without_its_article(env, monkeypatch):
    song = _add(env["session"], "Robert Burns", "Man's a Man for A' That Rabbie Burns")
    title = "A Man's a Man for A' That Rabbie Burns."
    monkeypatch.setitem(rc._video_infos, "v1", {"title": title, "channel": "HAZRIC"})
    [case] = _real_review_cases(env, [{"title": title, "artist": "HAZRIC", "youtube_video_id": "v1"}])
    assert case.possible is not None and case.possible[0].id == song.id


def test_an_artist_only_the_videos_description_credits_is_no_doubt(env):
    # "Release" / "Resist and Disorder": the description lists co-writers beside Rezodrone
    song = _add(env["session"], "Rezodrone", "Resist and Disorder")
    env["descriptions"]["v1"] = ("Provided to YouTube by X\n\nResist and Disorder · Rezodrone · The Cartesian Duelists"
                                 "\n\nResist and Disorder")
    [case] = _reviewed_cases(env, [{"title": "Resist and Disorder", "artist": "Release", "youtube_video_id": "v1"}])
    assert case.pending and case.possible[0].id == song.id
    assert case.possible_doubt is None and _first_choice_is(case, song)


# ==================== Leina Radio's requests, 2026-12-29 ====================

@pytest.mark.parametrize("artist, title", [
    ("Shakira", "Whenever, Wherever [Bardcore / Medieval Style Cover]"),
    ("Stantough", "Shakira - Whenever, Wherever [Bardcore / Medieval Style Cover]"),
    ("Shakira", "Whenever, Wherever (Cover)"),
    ("Shakira", "Whenever, Wherever (Cover) by Shakira"),
])
def test_a_cover_of_a_song_isnt_offered_the_original(env, artist, title):
    # Stantough's medieval cover had Shakira's own song pre-selected
    _add(env["session"], "Shakira", "Whenever, Wherever")
    env["videos"]["v1"] = {"title": f"{artist} - {title}", "channel": "Stantough"}

    [case] = _reviewed_cases(env, [{"title": title, "artist": artist, "youtube_video_id": "v1"}])

    assert case.pending and case.possible is None
    assert case.metadata().covered_artist is None


def test_a_rapper_named_like_a_soundtrack_is_read_as_himself(env):
    # "O.S.T.R." is "o s t r" normalized: his "Miami" was offered Will Smith's
    session = env["session"]
    _add(session, "O.S.T.R.", "Ja, Ty, My, Wy, Oni")
    miami = _add(session, "Will Smith", "Miami")
    # An artist of the database is no soundtrack, whatever the name says
    _add(session, "Radio Killer", "Voila")

    cases = _real_cases(env, [{"title": "Miami", "artist": name}
                              for name in ("O.S.T.R.", "Radio Killer", "Fifa O.S.T.", "Mafia OST")])

    assert {c.latest.artist: c.possible and c.possible[0].id for c in cases} == {
        "O.S.T.R.": None, "Radio Killer": None, "Fifa O.S.T.": miami.id, "Mafia OST": miami.id}


@pytest.mark.parametrize("title, reading", [
    ("Nordisch by Nature", None),
    ("The Blarney Pilgrim", None),
    ("Jig: Blarney Pilgrim", None),
    # Its "The" written, or credited with "by"
    ("Jig The Pilgrim", ("The Pilgrim", "Jig")),
    ("Merry Jig by Pilgrim", ("The Pilgrim", "Merry Jig by")),
    ("Green Fields by Nature", ("Nature", "Green Fields by")),
    ("Paulina by No Doubt", ("No Doubt", "Paulina by")),
    # "<word> by <word>" that is the artist's song
    ("Bella by Nature", ("Nature", "Bella by")),
    # A word no title ends in before the name
    ("Kickstart my heart", None),
])
def test_a_title_ending_like_an_artist_isnt_always_by_them(env, title, reading):
    session = env["session"]
    for artist, song in (("Nature", "Bella"), ("The Pilgrim", "Road"), ("No Doubt", "Hella Good"),
                         ("Heart", "Alone")):
        _add(session, artist, song)
    assert rd._artist_at_end(title, RealLocalSongMatcher(session), "Some Uploader") == reading


@pytest.mark.parametrize("title, settled", [
    ("Beneath the Mask (rain)", False),
    ("Beneath the Mask (Official Audio)", True),
    ("Beneath the Mask", True),
])
def test_a_works_song_with_a_bracket_more_is_only_offered(env, title, settled):
    session = env["session"]
    song = _add(session, "Lyn", "Beneath the Mask")
    song.album = "Persona 5 OST"
    session.commit()

    [case] = _real_cases(env, [{"title": title, "artist": "Persona 5 OST"}])

    assert (case.existing or case.possible[0]).id == song.id
    assert case.pending is not settled and bool(case.possible_doubt) is not settled


# ==================== readings of 2026-12-31 (YouTube playlist import, batches 13-15) ====================

def test_a_topic_channels_artist_is_no_uploader_and_no_word_of_the_title(env):
    _add(env["session"], "Carly Rae Jepsen", "Hurt So Good")
    _add(env["session"], "Genie", "Lamp")
    env["videos"]["topicVid001"] = {"title": "Hurt So Good (feat. Eiren)", "channel": "Eric Brown - Topic"}
    env["videos"]["topicVid002"] = {"title": "Dream Genie", "channel": "Lightning Bolt - Topic"}

    rc._api_infos.update(env["videos"])
    jepsen, dream = _real_review_cases(env, [
        {"title": "Hurt So Good (feat. Eiren)", "artist": "Eric Brown", "youtube_video_id": "topicVid001"},
        {"title": "Dream Genie", "artist": "Lightning Bolt", "youtube_video_id": "topicVid002"}], fetch=True)

    assert jepsen.possible[0].artist.name == "Carly Rae Jepsen" and "Eric Brown - Topic" in jepsen.possible_doubt
    assert dream.suggestions == []


def test_a_channel_with_a_word_more_is_no_spelling_of_the_artist(env, monkeypatch):
    [case] = _channel_review_cases(env, monkeypatch, [
        {"title": "Io sono il viaggio", "artist": "CAPAREZZA", "youtube_video_id": "capaVideo01"}],
        {"capaVideo01": "telecaparezza"})
    assert case.suggested is None


@pytest.mark.parametrize("stored, asked, sure", [
    (("Vidana", "Groza", {}), ("Vidana", "Groza, Live Session"), False),
    (("Eddie Japan", "Albert", {}), ("Eddie Japan", "Albert Promo"), True),
    (("Jaques Le Noir", "Turn Off the Light", {"version_kind": "remix", "version_label": "Sandro Marini Remix"}),
     ("Nostromo House Music", "Turn Off The Light (Marini Remix)"), True),
    (("Łona", "Ą, ę", {}), ("Łona", "ĄĘ"), True),
])
def test_a_song_the_database_has_is_offered(env, stored, asked, sure):
    artist, title, fields = stored
    song = _add(env["session"], artist, title)
    for name, value in fields.items():
        setattr(song, name, value)
    env["session"].commit()
    [case] = _real_review_cases(env, [{"artist": asked[0], "title": asked[1]}])
    assert case.possible is not None and case.possible[0].id == song.id
    assert (case.possible_doubt is None) is sure


def test_another_remixers_version_isnt_offered(env):
    song = _add(env["session"], "Jaques Le Noir", "Turn Off the Light")
    song.version_kind, song.version_label = "remix", "Marini Remix"
    env["session"].commit()
    [case] = _real_review_cases(env, [{"artist": "Some House Channel", "title": "Turn Off The Light (Oakenfold Remix)"}])
    assert case.possible is None
