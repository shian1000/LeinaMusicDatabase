"""Where a recording's music starts and ends (utils/database/recording_trims.py,
musicdatabase_core/recording_trims.py): reading and refusing the requests'
recording_trims table, the automatic pass storing a trim in music.db's
youtube_video_trims / files.db's file_trims (the latest set_at winning, a
cleared trim deleting the row), waiting for a requested song and giving up,
the rule turned off holding trims for the owner, the owner's own trims and
the public copy keeping the table. Temp-file SQLite and inbox."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from config.constants import RECORDING_TRIM_WAIT_DAYS
from utils.database import files_index, inbox_requests, recording_trims as trims
from utils.database.datatables import (
    AdditionalYoutubeVideo,
    Artist,
    Base,
    RejectedSongRequest,
    SettledSongRequest,
    Song,
    YoutubeVideoTrim,
)
from utils.database.files_index import FileTrim, LibraryFile
from utils.database.inbox_requests import RecordingTrimReport, RequestFile
from utils.database.public_export import MUSIC_SPEC

VIDEO = "abcdefghijk"
OTHER = "zyxwvutsrqp"
FILE = "ala_2026-12-18_10-00-00_001.db"


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    folder = tmp_path / "Inbox"
    folder.mkdir()
    monkeypatch.setattr(inbox_requests, "INBOX_DIR", folder)
    return folder


@pytest.fixture
def files_db(tmp_path, monkeypatch):
    path = files_index.ensure_files_db(tmp_path / "files.db")
    monkeypatch.setattr(files_index, "FILES_DB_PATH", path)
    with files_index.files_db_session(path) as session:
        session.add(LibraryFile(id=812, path="Lao Che/Kometa.mp3", size=1, mtime=1, song_id=1, indexed_at="now"))
        session.add(LibraryFile(id=813, path="Nikt/Nic.mp3", size=1, mtime=1, song_id=None, indexed_at="now"))
        session.commit()
    return path


@pytest.fixture
def music(tmp_path, monkeypatch, inbox, files_db):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(Song(id=1, title="Kometa", artist=Artist(name="Lao Che"), youtube_video_id=VIDEO))
    session.commit()
    monkeypatch.setattr(trims, "merged_song_ids", lambda: {})
    yield session
    session.close()
    engine.dispose()


def _report(song_id=1, start=5000, end=225_500, kind="youtube", recording=VIDEO, duration=241_000,
            set_at="2026-12-18T10:00:00+01:00", title="Kometa", artist="Lao Che"):
    return RecordingTrimReport(FILE, song_id, title, artist, kind, recording, start, end, duration, set_at)


def _allowed(sender, permission):
    return sender == "ala" and permission == "edit_recording_trims"


def _settle(music, *reports, now=None, file=FILE):
    request = RequestFile(path=inbox_requests.Path(file), format=1)
    request.recording_trims = list(reports)
    trims.take_trims([request], _allowed)
    return trims.settle_waiting_trims(music, now=now)


def _video_trims(music):
    return {r.video_id: (r.start_ms, r.end_ms) for r in music.query(YoutubeVideoTrim)}


def _file_trims():
    with files_index.files_db_session() as session:
        return {r.file_id: (r.start_ms, r.end_ms) for r in session.query(FileTrim)}


# ---- reading the request ----

def _request_file(tmp_path, rows):
    path = tmp_path / FILE
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT,
        app TEXT NOT NULL); INSERT INTO request VALUES (1, 'now', NULL, 'Leina Player');
        CREATE TABLE recording_trims (song_id INTEGER, title TEXT NOT NULL, artist TEXT,
        recording_kind TEXT NOT NULL, recording_id TEXT NOT NULL, start_ms INTEGER, end_ms INTEGER,
        duration_ms INTEGER, set_at TEXT NOT NULL, PRIMARY KEY (recording_kind, recording_id));""")
    conn.executemany("INSERT INTO recording_trims VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return inbox_requests.read_request_file(path)


def test_a_request_file_s_trims_are_read(tmp_path):
    request = _request_file(tmp_path, [(1, "Kometa", "Lao Che", "youtube", VIDEO, 5000, None, 241000, "2026-12-18"),
                                       (None, "Kometa", None, "server", "812", None, None, None, "2026-12-18")])
    assert request.error is None and request.unknown_tables == []
    assert [(r.song_id, r.recording_kind, r.recording_id, r.start_ms, r.end_ms) for r in request.recording_trims] == [
        (1, "youtube", VIDEO, 5000, None), (None, "server", "812", None, None)]


@pytest.mark.parametrize("row", [
    (1, "Kometa", None, "spotify", "x1", 5000, None, None, "2026-12-18"),  # a kind neither value
    (1, "Kometa", None, "youtube", VIDEO, -1, None, None, "2026-12-18"),  # a negative time
    (1, "Kometa", None, "youtube", VIDEO, 5000, 5000, None, "2026-12-18"),  # an end not after the start
    (1, "Kometa", None, "youtube", VIDEO, None, 250_000, 241_000, "2026-12-18"),  # past the length
    (1, "Kometa", None, "youtube", "not a video", 5000, None, None, "2026-12-18"),
    (1, "Kometa", None, "server", "../x", 5000, None, None, "2026-12-18"),
    (1, "Kometa", None, "youtube", VIDEO, "5 s", None, None, "2026-12-18"),
    (1, "Kometa", None, "youtube", VIDEO, 5000, None, None, "whenever"),
])
def test_a_bad_trim_makes_the_file_unreadable(tmp_path, row):
    assert _request_file(tmp_path, [row]).error.startswith("recording_trims")


# ---- the automatic pass ----

def test_a_trim_of_the_song_s_video_is_stored_and_cleared(music):
    changes = _settle(music, _report())
    assert _video_trims(music) == {VIDEO: (5000, 225_500)}
    assert "Lao Che - Kometa" in changes[0]["text"] and changes[0]["kind"] == "recording_trim"
    assert trims.held_trims() == []
    _settle(music, _report(start=None, end=None, set_at="2026-12-18T11:00:00+01:00"))
    assert _video_trims(music) == {}


def test_the_latest_set_at_wins(music):
    _settle(music, _report(start=1000, set_at="2026-12-18T12:00:00+01:00"),
            _report(start=2000, set_at="2026-12-18T11:00:00+01:00"))
    assert _video_trims(music) == {VIDEO: (1000, 225_500)}
    _settle(music, _report(start=3000, set_at="2026-12-17T10:00:00+01:00"))
    assert _video_trims(music) == {VIDEO: (1000, 225_500)}


def test_an_additional_video_or_music_video_counts_as_the_song_s(music):
    music.add(AdditionalYoutubeVideo(video_id=OTHER, song_id=1, source="manual"))
    music.get(Song, 1).music_video_youtube_id = "mmmmmmmmmmm"
    music.commit()
    _settle(music, _report(recording=OTHER), _report(recording="mmmmmmmmmmm", duration=None))
    assert set(_video_trims(music)) == {OTHER, "mmmmmmmmmmm"}


def test_a_video_that_isn_t_the_song_s_any_more_or_a_deleted_song_is_dropped(music):
    assert _settle(music, _report(recording=OTHER), _report(song_id=99, recording="mmmmmmmmmmm")) == []
    assert _video_trims(music) == {} and trims.held_trims() == []
    assert inbox_requests._load_json("recording_trims.json", {}) == {}


def test_a_requested_song_s_video_waits_for_the_request(music):
    report = _report(song_id=None, recording=OTHER, title="Nowa", artist="Ktoś")
    assert _settle(music, report) == []
    assert list(inbox_requests._load_json("recording_trims.json", {})) == [f"youtube:{OTHER}"]
    music.add(Song(id=2, title="Nowa", artist=Artist(name="Ktoś")))
    music.add(SettledSongRequest(artist="Ktoś", title="Nowa", youtube_video_id=OTHER, song_id=2))
    music.commit()
    assert len(_settle(music)) == 1
    assert _video_trims(music) == {OTHER: (5000, 225_500)}


def test_a_rejected_request_s_trim_is_dropped_and_one_waits_only_so_long(music):
    _settle(music, _report(song_id=None, recording=OTHER), _report(song_id=None, recording="mmmmmmmmmmm"))
    music.add(RejectedSongRequest(artist="Ktoś", title="Nowa", youtube_video_id=OTHER))
    music.commit()
    _settle(music)
    assert list(inbox_requests._load_json("recording_trims.json", {})) == ["youtube:mmmmmmmmmmm"]
    _settle(music, now=datetime.now(timezone.utc) + timedelta(days=RECORDING_TRIM_WAIT_DAYS + 1))
    assert inbox_requests._load_json("recording_trims.json", {}) == {} and _video_trims(music) == {}


def test_a_library_file_s_trim_goes_to_files_db_never_music_db(music):
    _settle(music, _report(kind="server", recording="812"), _report(song_id=None, kind="server", recording="813"),
            _report(kind="server", recording="999"))
    assert _file_trims() == {812: (5000, 225_500), 813: (5000, 225_500)}
    assert _video_trims(music) == {}


def test_with_the_rule_off_trims_wait_for_the_owner(music, monkeypatch):
    monkeypatch.setattr(trims, "rule_on", lambda key: False)
    assert _settle(music, _report(), _report(kind="server", recording="812")) == []
    held = trims.held_trims()
    assert len(held) == 2 and _video_trims(music) == {}
    done = trims.answer_held_trims(music, taken=[h for h in held if h["kind"] == "youtube"],
                                   dropped=[h for h in held if h["kind"] == "server"])
    assert len(done) == 2 and _video_trims(music) == {VIDEO: (5000, 225_500)} and _file_trims() == {}
    assert trims.held_trims() == []


def test_only_a_user_with_the_permission_may_send_trims(music):
    assert _settle(music, _report(), file="2026-12-18_10-00-00_001.db") == []  # not logged in
    assert _settle(music, _report(), file="ola_2026-12-18_10-00-00_001.db") == []  # no permission
    assert _video_trims(music) == {} and inbox_requests._load_json("recording_trims.json", {}) == {}
    assert len(_settle(music, _report())) == 1


def test_the_owner_s_trim_is_never_replaced_by_leina_radio_s(music):
    trims.store_trim(music, "youtube", VIDEO, 1000, None, set_at="2026-12-17T10:00:00+01:00")
    music.commit()
    assert _settle(music, _report(set_at="2026-12-18T10:00:00+01:00")) == []
    assert _video_trims(music) == {VIDEO: (1000, None)}
    trims.store_trim(music, "youtube", VIDEO, None, None)  # cleared by the owner: kept, still the owner's
    music.commit()
    _settle(music, _report(set_at="2026-12-19T10:00:00+01:00"))
    assert _video_trims(music) == {VIDEO: (None, None)}
    assert trims.recording_trim(music, "youtube", VIDEO)["by_owner"]


# ---- the owner's side ----

def test_the_owner_sets_and_clears_a_song_s_recordings(music):
    song = music.get(Song, 1)
    assert [(r["kind"], r["id"]) for r in trims.song_recordings(music, song)] == [("youtube", VIDEO),
                                                                                  ("server", "812")]
    trims.store_trim(music, "server", "812", None, 200_000)
    trims.store_trim(music, "youtube", VIDEO, 3000, None)
    music.commit()
    assert [(r["start_ms"], r["end_ms"]) for r in trims.song_recordings(music, song)] == [(3000, None),
                                                                                          (None, 200_000)]
    with pytest.raises(ValueError):
        trims.store_trim(music, "youtube", VIDEO, 3000, 2000)
    trims.store_trim(music, "server", "812", None, None)
    assert _file_trims() == {812: (None, None)}  # the owner's "no trim", kept


def test_times_as_text():
    assert trims.parse_ms("3:45.5") == 225_500 and trims.parse_ms("1:02:03") == 3_723_000
    assert trims.parse_ms("5,5") == 5500 and trims.format_ms(225_500) == "3:45.5"
    assert trims.format_ms(5000) == "0:05" and trims.trim_label(None, None) == "whole recording"
    with pytest.raises(ValueError):
        trims.parse_ms("soon")


def test_the_public_copy_keeps_the_video_trims():
    assert MUSIC_SPEC.tables["youtube_video_trims"].columns == ("video_id", "start_ms", "end_ms", "set_at")


def test_the_permission_is_known_to_the_server_and_the_menu():
    from config.constants import PERMISSION_LABELS
    from musicdatabase_core.account_auth import PERMISSIONS
    assert "edit_recording_trims" in PERMISSIONS and "edit_recording_trims" in PERMISSION_LABELS
