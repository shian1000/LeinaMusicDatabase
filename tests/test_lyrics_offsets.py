"""Leina Radio's lyrics timing per recording (utils/database/lyrics_offsets.py,
musicdatabase_core/lyrics_timing.py): the synced lines' hash, reading the
requests' lyrics_offsets table, the three cases (lines from the server, from
LRCLIB for a song music.db has, for a song not in it yet), the latest offset
winning, waiting and giving up, merges / deletions, and the sharing server
serving them with the lyrics. Temp-file SQLite; LRCLIB is faked."""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from config.constants import LYRICS_MISS_REJECTED, LYRICS_OFFSET_WAIT_DAYS
from musicdatabase_core import song_id_replay
from musicdatabase_core.lyrics_timing import synced_hash
from utils.database import inbox_requests, lyrics_offsets, lyrics_store as store, sharing_server
from utils.database.datatables import Artist, Base, RejectedSongRequest, SettledSongRequest, Song
from utils.database.inbox_requests import LyricsOffsetReport, RequestFile
from utils.discoveries.discovery_modules import lrclib_fetcher
from utils.discoveries.discovery_result import LyricsDiscoveryResult

LINES = "[00:01.00] Raz\n[00:02.50] Dwa\n"
VIDEO = "abcdefghijk"


@pytest.fixture
def lyrics_db(tmp_path, monkeypatch):
    path = store.ensure_lyrics_db(tmp_path / "lyrics.db")
    monkeypatch.setattr(store, "LYRICS_DB_PATH", path)
    return path


@pytest.fixture
def music(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(Song(id=1, title="Kometa", artist=Artist(name="Lao Che")))
    session.commit()
    monkeypatch.setattr(lyrics_offsets, "merged_song_ids", lambda: {})
    yield session
    session.close()
    engine.dispose()


def _report(song_id=1, offset_ms=1500, lines=LINES, lrclib_id=None, kind="youtube", recording=VIDEO,
            set_at="2026-12-03T10:00:00+01:00", file_name="ala_2026-12-03_10-00-00_001.db",
            title="Kometa", artist="Lao Che"):
    return LyricsOffsetReport(file_name, song_id, title, artist, kind, recording, offset_ms, synced_hash(lines),
                              lrclib_id, set_at)


def _request(*reports):
    request = RequestFile(path=inbox_requests.Path(reports[0].file_name), format=1)
    request.lyrics_offsets = list(reports)
    return request


def _settle(music, *reports, now=None):
    with store.lyrics_db_session() as session:
        lyrics_offsets.take_offsets(session, [_request(*reports)] if reports else [])
        session.commit()
        return lyrics_offsets.settle_waiting_offsets(music, session, now=now)


def _offsets(song_id=1):
    with store.lyrics_db_session() as session:
        return {(o.recording_kind, o.recording_id): o.offset_ms
                for o in session.query(store.LyricsOffset).filter(store.LyricsOffset.song_id == song_id)}


def _waiting():
    with store.lyrics_db_session() as session:
        return session.query(store.WaitingLyricsOffset).count()


def _save(song_id=1, synced=LINES, plain="Raz\nDwa", source="lrclib_fetcher"):
    with store.lyrics_db_session() as session:
        store.save_lyrics(session, song_id, store.Lyrics(plain=plain, synced=synced, source=source))
        session.commit()


# ---- the hash ----

def test_the_hash_is_sha256_of_the_lines_with_plain_line_ends_and_no_trailing_space():
    expected = hashlib.sha256("[00:01.00] Raz\n[00:02.50] Dwa".encode()).hexdigest()
    assert synced_hash("[00:01.00] Raz\r\n[00:02.50] Dwa\r\n") == expected
    assert synced_hash("[00:01.00] Raz\r[00:02.50] Dwa  \n\n") == expected
    assert synced_hash(None) is None and synced_hash(" \n") is None


# ---- reading the request ----

def _request_file(tmp_path, rows):
    path = tmp_path / "ala_2026-12-03_10-00-00_001.db"
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT,
        app TEXT NOT NULL); INSERT INTO request VALUES (1, 'now', NULL, 'Leina Player');
        CREATE TABLE lyrics_offsets (song_id INTEGER, title TEXT NOT NULL, artist TEXT, recording_kind TEXT NOT NULL,
        recording_id TEXT NOT NULL, offset_ms INTEGER NOT NULL, synced_hash TEXT NOT NULL, lrclib_id INTEGER,
        set_at TEXT NOT NULL, PRIMARY KEY (recording_kind, recording_id));""")
    conn.executemany("INSERT INTO lyrics_offsets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return inbox_requests.read_request_file(path)


def test_a_request_file_s_offsets_are_read(tmp_path):
    request = _request_file(tmp_path, [(None, "Kometa", None, "server", "812", -500, synced_hash(LINES), 4567, "now"),
                                       ("1", "Kometa", "Lao Che", "youtube", VIDEO, 1500, synced_hash(LINES), None,
                                        "now")])
    assert request.error is None and request.unknown_tables == []
    assert [(r.song_id, r.artist, r.recording_kind, r.recording_id, r.offset_ms, r.lrclib_id)
            for r in request.lyrics_offsets] == [(None, None, "server", "812", -500, 4567),
                                                 (1, "Lao Che", "youtube", VIDEO, 1500, None)]


@pytest.mark.parametrize("row", [
    (1, "Kometa", None, "youtube", VIDEO, 1500, "not a hash", None, "now"),
    (1, "Kometa", None, "youtube", VIDEO, 10_000_000, synced_hash(LINES), None, "now"),
    (1, "Kometa", None, "youtube", VIDEO, "1.5 s", synced_hash(LINES), None, "now"),
    (1, "", None, "youtube", VIDEO, 1500, synced_hash(LINES), None, "now"),
])
def test_an_unreadable_offset_makes_the_file_unreadable(tmp_path, row):
    assert _request_file(tmp_path, [row]).error is not None


def test_an_unknown_kind_of_recording_keeps_the_file_for_a_later_version(tmp_path, lyrics_db, music):
    request = _request_file(tmp_path, [(1, "Kometa", None, "spotify", "x1", 500, synced_hash(LINES), None, "now")])
    assert request.error is None and request.unknown_tables == ["lyrics_offsets (spotify)"]
    with store.lyrics_db_session() as session:
        assert lyrics_offsets.take_offsets(session, [request]) == 0


# ---- 1. lines from the server ----

def test_an_offset_against_the_server_s_lines_is_stored_and_served(tmp_path, lyrics_db, music):
    _save()
    changes = _settle(music, _report(), _report(kind="server", recording="812", offset_ms=-500))
    assert _offsets() == {("youtube", VIDEO): 1500, ("server", "812"): -500}
    assert _waiting() == 0
    assert [c["song_id"] for c in changes] == [1, 1]
    assert "lyrics timing +1.5 s for YouTube video" in changes[0]["text"]
    answer = sharing_server.song_lyrics(str(lyrics_db), str(tmp_path / "none.db"), 1)
    assert answer["synced_hash"] == synced_hash(LINES)
    assert answer["offsets"] == {"server:812": -500, f"youtube:{VIDEO}": 1500}


def test_an_offset_against_lines_changed_since_is_dropped_and_a_stale_one_not_served(tmp_path, lyrics_db, music):
    _save(synced="[00:03.00] Raz\n")
    assert _settle(music, _report()) == []
    assert _offsets() == {} and _waiting() == 0
    _save()
    _settle(music, _report())
    _save(synced="[00:03.00] Raz\n")  # the owner's lyrics changed after
    assert sharing_server.song_lyrics(str(lyrics_db), str(tmp_path / "none.db"), 1)["offsets"] == {}


def test_the_latest_offset_for_a_recording_wins(lyrics_db, music):
    _save()
    _settle(music, _report(offset_ms=1000, set_at="2026-12-03T12:00:00+01:00", file_name="b.db"))
    _settle(music, _report(offset_ms=500, set_at="2026-12-03T11:00:00+01:00", file_name="a.db"))
    assert _offsets() == {("youtube", VIDEO): 1000}
    _settle(music, _report(offset_ms=0, set_at="2026-12-03T13:00:00+01:00", file_name="c.db"))
    assert _offsets() == {("youtube", VIDEO): 0}


# ---- 2. lines Leina Radio took from LRCLIB ----

def _lrclib(monkeypatch, record=None, error=None):
    asked = []

    def get_record(lrclib_id):
        asked.append(lrclib_id)
        if error:
            raise LookupError(error)
        return record
    monkeypatch.setattr(lrclib_fetcher, "get_record", get_record)
    return asked


def test_lrclib_s_record_is_fetched_checked_and_stored_with_the_offset(lyrics_db, music, monkeypatch):
    asked = _lrclib(monkeypatch, LyricsDiscoveryResult(plain="Raz\nDwa", synced=LINES, matched_title="Kometa",
                                                       matched_artist="Lao Che", source_ref="4567"))
    changes = _settle(music, _report(lrclib_id=4567))
    assert asked == [4567]
    with store.lyrics_db_session() as session:
        assert store.stored_lyrics(session, 1) == store.Lyrics("Raz\nDwa", LINES, False, "lrclib_fetcher", "4567")
    assert _offsets() == {("youtube", VIDEO): 1500}
    assert "saved from LRCLIB (record 4567)" in changes[0]["text"]


@pytest.mark.parametrize("record", [
    None,  # LRCLIB has no such record
    LyricsDiscoveryResult(synced="[00:09.00] Inne\n", matched_title="Kometa", matched_artist="Lao Che"),
    LyricsDiscoveryResult(synced=LINES, matched_title="Inna piosenka", matched_artist="Lao Che"),
    LyricsDiscoveryResult(synced=LINES, matched_title="Kometa", matched_artist="Lao Che", duration_s=400),
])
def test_an_lrclib_record_that_doesn_t_pass_drops_the_offset(lyrics_db, music, monkeypatch, record):
    monkeypatch.setattr(store, "song_durations", lambda session, songs: {1: 200})
    monkeypatch.setattr(lyrics_offsets, "song_durations", lambda session, songs: {1: 200})
    _lrclib(monkeypatch, record)
    assert _settle(music, _report(lrclib_id=4567)) == []
    assert _offsets() == {} and _waiting() == 0
    with store.lyrics_db_session() as session:
        assert store.stored_lyrics(session, 1) is None


def test_musicdatabase_s_own_lyrics_win_over_lrclib_s_unless_the_lines_are_the_same(lyrics_db, music, monkeypatch):
    asked = _lrclib(monkeypatch)
    _save(synced="[00:03.00] Raz\n", source="genius_lyrics_fetcher")
    _settle(music, _report(lrclib_id=4567))
    assert _offsets() == {}
    _save()
    _settle(music, _report(lrclib_id=4567))
    assert _offsets() == {("youtube", VIDEO): 1500}
    assert asked == []


def test_lrclib_s_text_turned_down_by_the_owner_isn_t_fetched(lyrics_db, music, monkeypatch):
    asked = _lrclib(monkeypatch)
    with store.lyrics_db_session() as session:
        store.record_miss(session, music.get(Song, 1), "lrclib_fetcher", LYRICS_MISS_REJECTED)
        session.commit()
    _settle(music, _report(lrclib_id=4567))
    assert asked == [] and _offsets() == {} and _waiting() == 0


def test_an_offset_waits_while_lrclib_can_t_be_asked(lyrics_db, music, monkeypatch):
    _lrclib(monkeypatch, error="no network")
    assert _settle(music, _report(lrclib_id=4567)) == []
    assert _waiting() == 1


# ---- 3. a song not in music.db yet ----

def test_an_offset_for_a_requested_song_waits_until_the_request_is_settled(lyrics_db, music, monkeypatch):
    _lrclib(monkeypatch, LyricsDiscoveryResult(plain="Raz", synced=LINES, matched_title="Nowa",
                                               matched_artist="Ktoś"))
    report = _report(song_id=None, lrclib_id=4567, title="Nowa", artist="Ktoś")
    assert _settle(music, report) == []
    assert _waiting() == 1
    music.add(Song(id=2, title="Nowa", artist=Artist(name="Ktoś")))
    music.add(SettledSongRequest(artist="Ktoś", title="Nowa", youtube_video_id=VIDEO, song_id=2))
    music.commit()
    changes = _settle(music)
    assert _offsets(2) == {("youtube", VIDEO): 1500} and _waiting() == 0
    assert changes[0]["song_id"] == 2 and changes[0]["text"].startswith("Ktoś - Nowa: ")


def test_a_requested_song_found_by_its_video_or_names(lyrics_db, music):
    music.add(Song(id=2, title="Nowa", artist=Artist(name="Ktoś"), youtube_video_id=VIDEO))
    music.add(Song(id=3, title="Inna", artist=Artist(name="Ktoś Inny")))
    music.add(SettledSongRequest(artist="ktoś inny", title="INNA", song_id=3))
    music.commit()
    _save(2)
    _save(3)
    _settle(music, _report(song_id=None, title="Nowa", artist="Ktoś"),
            _report(song_id=None, title="Inna", artist="Ktoś Inny", recording="zzzzzzzzzzz"))
    assert _offsets(2) == {("youtube", VIDEO): 1500}
    assert _offsets(3) == {("youtube", "zzzzzzzzzzz"): 1500}


def test_a_rejected_request_drops_its_offset_and_none_waits_for_ever(lyrics_db, music):
    music.add(RejectedSongRequest(artist="Ktoś", title="Nie", youtube_video_id=VIDEO))
    music.commit()
    _settle(music, _report(song_id=None, title="Nie", artist="Ktoś"),
            _report(song_id=None, title="Kiedyś", recording="zzzzzzzzzzz"))
    assert _waiting() == 1
    later = datetime.now(timezone.utc) + timedelta(days=LYRICS_OFFSET_WAIT_DAYS + 1)
    _settle(music, now=later)
    assert _waiting() == 0 and _offsets() == {}


def test_an_offset_for_a_deleted_song_is_dropped(lyrics_db, music, monkeypatch):
    monkeypatch.setattr(lyrics_offsets, "merged_song_ids", lambda: {1: None})
    _save()
    _settle(music, _report())
    assert _offsets() == {} and _waiting() == 0


# ---- the automatic pass's step ----

def test_without_offsets_or_lyrics_db_the_step_opens_nothing(tmp_path, music, monkeypatch):
    monkeypatch.setattr(store, "LYRICS_DB_PATH", tmp_path / "missing" / "lyrics.db")
    request = RequestFile(path=tmp_path / "a.db", format=1)
    assert lyrics_offsets.settle_lyrics_offsets(music, [request]) == []
    assert not (tmp_path / "missing").exists()


def test_the_step_takes_and_settles_the_requests_offsets(lyrics_db, music):
    _save()
    changes = lyrics_offsets.settle_lyrics_offsets(music, [_request(_report())])
    assert len(changes) == 1 and changes[0]["kind"] == "lyrics_offset"
    assert _offsets() == {("youtube", VIDEO): 1500}


# ---- merges and deletions ----

def test_merges_move_offsets_unless_the_kept_song_has_its_own_and_deletions_drop_them(lyrics_db, music):
    _save()
    _settle(music, _report(), _report(kind="server", recording="812"))
    with store.lyrics_db_session() as session:
        session.add(store.LyricsOffset(song_id=4, recording_kind="server", recording_id="812", offset_ms=9,
                                       synced_hash="h", set_at="now"))
        session.add(store.WaitingLyricsOffset(request_file="w.db", recording_kind="youtube", recording_id="x",
                                              song_id=1, offset_ms=1, synced_hash="h", set_at="now",
                                              received_at="2026-12-03 10:00:00"))
        session.add(store.WaitingLyricsOffset(request_file="w.db", recording_kind="youtube", recording_id="y",
                                              song_id=5, offset_ms=1, synced_hash="h", set_at="now",
                                              received_at="2026-12-03 10:00:00"))
        session.commit()
    conn = sqlite3.connect(lyrics_db)
    song_id_replay.replay(conn, [(1, 1, 4), (2, 5, None)], has_tags=False, has_lyrics=True)
    conn.commit()
    assert sorted(conn.execute("SELECT song_id, recording_kind, offset_ms FROM lyrics_offsets")) == [
        (4, "server", 9), (4, "youtube", 1500)]
    assert list(conn.execute("SELECT song_id, recording_id FROM waiting_lyrics_offsets")) == [(4, "x")]
    conn.close()
