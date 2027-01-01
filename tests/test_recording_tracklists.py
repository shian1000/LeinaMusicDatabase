"""The songs inside a recording (utils/database/recording_tracklists.py,
musicdatabase_core/recording_tracklists.py, music.db migration 0031, files.db
0003): the requests' recording_tracklists table read and refused, a list
replacing the whole one in music.db / files.db (the latest set_at, the owner's
kept, a cleared one remembered), its songs matched, followed through merges and
deletions and looked for again after an import, a pasted list read, the public
copy. Temp-file SQLite and inbox."""

import json
import sqlite3
from types import SimpleNamespace

import pytest
import questionary
from sqlalchemy.orm import sessionmaker

from musicdatabase_core import song_id_replay
from musicdatabase_core.recording_tracklists import parse_tracks
from test_recording_trims import FILE, OTHER, VIDEO, _allowed, files_db, inbox, music  # noqa: F401
from utils.database import files_index, inbox_requests, recording_tracklists as lists, recording_trims as trims
from utils.database.datatables import Artist, Song, SongIdChange
from utils.database.inbox_requests import RecordingTracklistReport, RequestFile
from utils.database.public_export import MUSIC_SPEC
from utils.ui import trim_review

BLOOM = {"start_ms": 20_000, "title": "In Bloom", "artist": "Nirvana", "song_id": None, "muted": False}
MUTED = {"start_ms": 278_000, "title": "Kometa", "artist": "Lao Che", "song_id": 1, "muted": True}


@pytest.fixture(autouse=True)
def no_log(monkeypatch):
    monkeypatch.setattr(lists, "merged_song_ids", lambda: {})


def _report(tracks=(MUTED, BLOOM), song_id=1, kind="youtube", recording=VIDEO, set_at="2027-01-01T10:00:00+01:00"):
    return RecordingTracklistReport(FILE, song_id, "Radio X", None, kind, recording, json.dumps(list(tracks)),
                                    9_957_000, set_at)


def _settle(music, *reports, file=FILE):
    request = RequestFile(path=inbox_requests.Path(file), format=1)
    request.recording_tracklists = list(reports)
    trims.take_trims([request], _allowed)
    return trims.settle_waiting_trims(music)


def _stored(music, kind="youtube", recording=VIDEO):
    return [(t["start_ms"], t["title"], t["song_id"], t["muted"])
            for t in lists.recording_tracklist(music, kind, recording)["tracks"]]


def _request(tmp_path, tracks, kind="youtube", recording=VIDEO):
    path = tmp_path / FILE
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT,
        app TEXT NOT NULL); INSERT INTO request VALUES (1, 'now', NULL, 'Leina Player');
        CREATE TABLE recording_tracklists (song_id INTEGER, title TEXT NOT NULL, artist TEXT,
        recording_kind TEXT NOT NULL, recording_id TEXT NOT NULL, tracks TEXT NOT NULL, duration_ms INTEGER,
        set_at TEXT NOT NULL, PRIMARY KEY (recording_kind, recording_id));""")
    conn.execute("INSERT INTO recording_tracklists VALUES (1, 'Radio X', NULL, ?, ?, ?, 9957000, '2027-01-01')",
                 (kind, recording, tracks))
    conn.commit()
    conn.close()
    return inbox_requests.read_request_file(path)


def test_a_request_s_list_is_read(tmp_path):
    request = _request(tmp_path, json.dumps([BLOOM]))
    assert request.error is None and request.unknown_tables == []
    assert parse_tracks(request.recording_tracklists[0].tracks) == [BLOOM]
    (tmp_path / FILE).unlink()
    assert _request(tmp_path, "[]").error is None


@pytest.mark.parametrize("tracks", [
    "", "{}", "[1]", "[" * 100_000, json.dumps([BLOOM, BLOOM]), json.dumps([{**BLOOM, "start_ms": -1}]),
    json.dumps([{**BLOOM, "start_ms": 1.5}]), json.dumps([{**BLOOM, "title": " "}]),
    json.dumps([{**BLOOM, "artist": 3}]), json.dumps([{**BLOOM, "song_id": "7"}]),
    json.dumps([{**BLOOM, "muted": "yes"}])])
def test_a_bad_list_makes_the_file_unreadable(tmp_path, tracks):
    assert _request(tmp_path, tracks).error.startswith("recording_tracklists: ")


def test_a_list_replaces_the_whole_one_and_the_latest_wins(music):
    changes = _settle(music, _report())
    assert _stored(music) == [(20_000, "In Bloom", None, False), (278_000, "Kometa", 1, True)]
    assert changes[0]["kind"] == "recording_tracklist" and "2 song(s) inside" in changes[0]["text"]
    assert _settle(music, _report([BLOOM], set_at="2026-12-31T10:00:00+01:00")) == []
    assert len(_stored(music)) == 2
    _settle(music, _report([BLOOM], set_at="2027-01-02T10:00:00+01:00"))
    assert _stored(music) == [(20_000, "In Bloom", None, False)]
    _settle(music, _report([], set_at="2027-01-03T10:00:00+01:00"))
    assert _stored(music) == []
    _settle(music, _report([BLOOM], set_at="2027-01-02T12:00:00+01:00"))  # older than the clearing
    assert _stored(music) == []


def test_a_trim_and_a_list_of_one_recording_both_land(music):
    request = RequestFile(path=inbox_requests.Path(FILE), format=1)
    request.recording_tracklists = [_report([BLOOM])]
    request.recording_trims = [inbox_requests.RecordingTrimReport(
        FILE, 1, "Radio X", None, "youtube", VIDEO, 5000, None, None, "2027-01-01T10:00:00+01:00")]
    trims.take_trims([request], _allowed)
    assert len(trims.settle_waiting_trims(music)) == 2
    assert _stored(music) and trims.recording_trim(music, "youtube", VIDEO)["start_ms"] == 5000


def test_the_owner_s_list_is_never_replaced_a_cleared_one_too(music):
    for tracks in ([BLOOM], []):
        lists.store_tracklist(music, "youtube", VIDEO, tracks, set_at="2026-01-01T10:00:00+01:00")
        music.commit()
        assert _settle(music, _report()) == [] and len(_stored(music)) == len(tracks)
    lists.store_tracklist(music, "youtube", VIDEO, [BLOOM], set_at="2026-01-01T10:00:00+01:00", replaceable=True)
    music.commit()
    assert len(_settle(music, _report())) == 1 and len(_stored(music)) == 2


def test_no_permission_or_a_foreign_video_is_dropped_and_the_rule_off_holds(music, monkeypatch):
    assert _settle(music, _report(), file="ola_2027-01-01_10-00-00_001.db") == []
    assert _settle(music, _report(recording=OTHER)) == [] and trims.held_trims() == []
    monkeypatch.setattr(trims, "rule_on", lambda key: False)
    assert _settle(music, _report()) == [] and _stored(music) == []
    done = trims.answer_held_trims(music, taken=trims.held_trims(), dropped=[])
    assert len(done) == 1 and len(_stored(music)) == 2


def test_a_library_file_s_list_goes_to_files_db_and_follows_songs(music):
    _settle(music, _report(kind="server", recording="812"))
    assert _stored(music) == [] and len(_stored(music, "server", "812")) == 2
    conn = sqlite3.connect(files_index.FILES_DB_PATH)
    song_id_replay.replay(conn, [(1, 1, 5)], has_tags=False, has_files=True, auto_match_source="auto")
    assert conn.execute("SELECT song_id FROM file_tracks WHERE muted = 1").fetchone() == (5,)
    song_id_replay.replay(conn, [(1, 1, 5), (2, 5, None)], has_tags=False, has_files=True, auto_match_source="auto")
    conn.commit()
    conn.close()
    assert _stored(music, "server", "812")[1] == (278_000, "Kometa", None, True)


def test_songs_are_matched_when_added_and_followed_through_merges(music):
    _settle(music, _report([BLOOM, {**MUTED, "song_id": 99}]))  # 99 is gone: matched by name
    assert [t[2] for t in _stored(music)] == [None, 1]
    music.add(Song(id=7, title="In Bloom", artist=Artist(name="Nirvana")))
    music.commit()
    assert lists.link_missing_tracks(music) == 1
    music.commit()
    assert [t[2] for t in _stored(music)] == [7, 1]
    music.add_all([SongIdChange(old_song_id=7, new_song_id=8), SongIdChange(old_song_id=1, new_song_id=None)])
    music.commit()
    music.expire_all()
    assert [t[2] for t in _stored(music)] == [8, None]


def test_a_pasted_list_is_read_and_written_back():
    text = ("Tracklist!\n* = muted\n0:20 Nirvana - In Bloom\n* 1:04:09.25 White Zombie - Thunder Kiss ‘65\n"
            "3. Primus – John The Fisherman (1:42:06)\n[1:50:00] - 1:52:00 Helmet - Unsung\n2:00:00 Intro\n")
    tracks = lists.parse_tracklist(text)
    assert [(t["start_ms"], t["artist"], t["title"], t["muted"]) for t in tracks] == [
        (20_000, "Nirvana", "In Bloom", False), (3_849_250, "White Zombie", "Thunder Kiss ‘65", True),
        (6_126_000, "Primus", "John The Fisherman", False), (6_600_000, "Helmet", "Unsung", False),
        (7_200_000, None, "Intro", False)]
    assert lists.parse_tracklist(lists.tracklist_text(tracks)) == tracks
    assert not lists.parse_tracklist("* 0:20 A - B")[0]["muted"]  # a bullet


def test_the_owner_edits_a_list_in_the_menu(music, monkeypatch):
    song = music.get(Song, 1)
    lists.store_tracklist(music, "youtube", VIDEO, [{**BLOOM, "song_id": 1}])  # picked by hand, another name
    answers, typed = iter([0, None]), []

    def choose(question, labels, about=None):
        pick = next(answers)
        return None if pick is None else labels[pick]

    def text(question, default, multiline):
        typed.append(default)
        return SimpleNamespace(ask=lambda: default + "\n4:38 Lao Che - Kometa")
    monkeypatch.setattr(trim_review, "choose", choose)
    monkeypatch.setattr(trim_review, "submit_global_database_session", music.commit)
    monkeypatch.setattr(questionary, "text", text)
    trim_review.tracklists_of_songs([song])
    assert typed == ["0:20 Nirvana - In Bloom"]
    assert [t[2] for t in _stored(music)] == [1, 1]


def test_the_public_copy_has_the_lists_but_not_whose_they_are():
    assert MUSIC_SPEC.tables["youtube_video_tracks"].columns == ("video_id", "start_ms", "song_id", "title",
                                                                 "artist", "muted")
    assert "set_by_owner" not in MUSIC_SPEC.tables["youtube_video_tracklists"].columns
