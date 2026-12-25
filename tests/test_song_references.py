"""Song references across files (utils/database/song_references.py): the
song_id_changes log (deletions logged by the flush listener, merges by
record_song_merge(), bulk deletes by record_song_deletions()), song ids never
being reused, and replaying the log into tag.db (global tags) and a user's
user.db (playlist tracks, private tags, saved songs following merges) and
lyrics.db - idempotent, cursor-based, with the
first tag.db replay dropping tags of songs that no longer exist. Temp-file
SQLite, no mocking of SQL."""

import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import song_references as sr
from utils.database import users
from utils.database.datatables import Artist, Base, Song, SongIdChange
from utils.database.tag_db_manager import Base as TagBase


@pytest.fixture
def env(tmp_path, monkeypatch):
    music_engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(music_engine)
    music = sessionmaker(bind=music_engine)
    sr.register_song_reference_sync(music)
    monkeypatch.setattr(sr, "_music_engine", lambda: music_engine)

    tag_engine = create_engine(f"sqlite:///{tmp_path / 'tag.db'}")
    TagBase.metadata.create_all(tag_engine)
    with tag_engine.begin() as conn:
        conn.exec_driver_sql((repo_root / "migrations/tag/0002_applied_song_changes.sql").read_text())
    tag = sessionmaker(bind=tag_engine)

    monkeypatch.setattr(users, "USERS_DIR", tmp_path / "Users")
    monkeypatch.setattr(users, "users_available", lambda: True)
    monkeypatch.setattr(sr, "_changes_pending", False)
    # Never the real src/database/files.db
    monkeypatch.setattr(sr, "FILES_DB", tmp_path / "files.db")
    monkeypatch.setattr(sr, "LYRICS_DB", tmp_path / "lyrics.db")
    return music, tag, tmp_path


def _songs(session, *titles):
    artist = Artist(name="A")
    songs = [Song(title=t, artist=artist) for t in titles]
    session.add_all(songs)
    session.commit()
    return songs


def _tag_rows(tag_session):
    return sorted(tuple(r) for r in tag_session.execute(text(
        "SELECT st.song_id, t.name FROM song_tags st JOIN tags t ON t.id = st.tag_id")))


def _add_tags(tag_session, pairs):
    names = {name for _, name in pairs}
    for i, name in enumerate(sorted(names), 1):
        tag_session.execute(text("INSERT INTO tags (id, name) VALUES (:i, :n)"), {"i": i, "n": name})
    ids = {name: i for i, name in enumerate(sorted(names), 1)}
    for song_id, name in pairs:
        tag_session.execute(text("INSERT INTO song_tags (song_id, tag_id) VALUES (:s, :t)"),
                            {"s": song_id, "t": ids[name]})
    tag_session.commit()


def test_deleting_a_song_logs_it_and_its_id_is_never_reused(env):
    music, _, _ = env
    s = music()
    a, b = _songs(s, "a", "b")
    b_id = b.id
    s.delete(b)
    s.commit()
    assert [(c.old_song_id, c.new_song_id) for c in s.query(SongIdChange)] == [(b_id, None)]
    assert sr._changes_pending

    (c,) = _songs(s, "c")
    assert c.id == b_id + 1  # SQLite alone would have handed out b's id again


def test_merge_is_logged_once_not_as_a_deletion(env):
    music, _, _ = env
    s = music()
    keep, dup = _songs(s, "x", "x")
    keep_id, dup_id = keep.id, dup.id
    sr.record_song_merge(s, dup_id, keep_id)
    s.delete(dup)
    s.commit()
    assert [(c.old_song_id, c.new_song_id) for c in s.query(SongIdChange)] == [(dup_id, keep_id)]


def test_replay_moves_and_drops_global_tags_and_cleans_old_leftovers(env):
    music, tag, _ = env
    s = music()
    keep, dup, gone = _songs(s, "x", "x", "y")
    keep_id, dup_id, gone_id = keep.id, dup.id, gone.id
    t = tag()
    _add_tags(t, [(keep_id, "fav"), (dup_id, "fav"), (dup_id, "party"), (gone_id, "fav"), (999, "spellchecked")])

    sr.record_song_merge(s, dup_id, keep_id)
    s.delete(dup)
    s.delete(gone)
    s.commit()

    # dup's "party" moved (its "fav" was already on keep), gone's tag and the leftover 999 dropped
    assert sr.apply_song_id_changes(tag_session=t) == {"tag.db": 3}
    assert _tag_rows(t) == [(keep_id, "fav"), (keep_id, "party")]
    # Nothing new: no work; forced: replaying again changes nothing
    assert sr.apply_song_id_changes(tag_session=t) == {}
    assert sr.apply_song_id_changes(tag_session=t, force=True) == {"tag.db": 0}
    assert _tag_rows(t) == [(keep_id, "fav"), (keep_id, "party")]


def test_replay_reaches_users_playlists_and_private_tags(env):
    music, tag, tmp_path = env
    s = music()
    keep, dup, gone = _songs(s, "x", "x", "y")
    keep_id = keep.id
    folder = users.create_user("ania", "secret1")  # cursor starts at the current log end
    db = sqlite3.connect(folder / "user.db")
    db.execute("INSERT INTO playlists (id, name, created_at, updated_at) VALUES (1, 'Mix', 0, 0)")
    for position, song in enumerate([dup, gone, keep]):
        db.execute("INSERT INTO playlist_tracks (playlist_id, position, song_id, title) VALUES (1, ?, ?, ?)",
                   (position, song.id, song.title))
    db.execute("INSERT INTO tags (id, name) VALUES (1, 'mine')")
    db.execute("INSERT INTO song_tags (song_id, tag_id) VALUES (?, 1), (?, 1)", (dup.id, gone.id))
    db.commit()

    sr.record_song_merge(s, dup.id, keep.id)
    s.delete(dup)
    s.delete(gone)
    s.commit()
    results = sr.apply_song_id_changes(tag_session=tag())
    assert results["user ania"] == 4

    assert db.execute("SELECT position, song_id, title FROM playlist_tracks ORDER BY position").fetchall() == [
        (0, keep_id, "x"), (1, None, "y"), (2, keep_id, "x")]
    assert db.execute("SELECT song_id FROM song_tags").fetchall() == [(keep_id,)]


def _synced_playlist(folder, uid, song_ids, checked_to=None):
    """A playlist stored through playlist_sync (as the menu or the server
    would); `checked_to` = song_ids_checked_to of a server write."""
    from contextlib import closing
    from utils.database import playlist_sync as ps
    with closing(ps.connect(folder / "user.db")) as conn:
        body = ps.parse_playlist({"name": uid, "updated_at": 1,
                                  "tracks": [{"song_id": s, "title": f"t{s}"} for s in song_ids]})
        return ps.store_playlist(conn, folder.name, uid, body, 0, song_ids_checked_to=checked_to)[1]


def _revisions(db):
    return dict(db.execute("SELECT uid, revision FROM playlists").fetchall())


def test_replay_gives_changed_playlists_a_new_revision(env):
    music, tag, _ = env
    s = music()
    keep, dup, other = _songs(s, "x", "x", "y")
    keep_id, dup_id = keep.id, dup.id
    folder = users.create_user("ania", "secret1")
    _synced_playlist(folder, "with-dup", [dup_id, other.id])   # revision 1
    _synced_playlist(folder, "untouched", [other.id])          # revision 2

    sr.record_song_merge(s, dup_id, keep_id)
    s.delete(dup)
    s.commit()
    sr.apply_song_id_changes(tag_session=tag())

    db = sqlite3.connect(folder / "user.db")
    assert _revisions(db) == {"with-dup": 3, "untouched": 2}
    assert db.execute("SELECT last_revision FROM playlist_revision").fetchone() == (3,)
    # Nothing new: no new revision either
    sr.apply_song_id_changes(tag_session=tag(), force=True)
    assert _revisions(db) == {"with-dup": 3, "untouched": 2}


def test_replay_catches_up_playlists_resolved_against_an_older_shared_copy(env):
    music, tag, _ = env
    s = music()
    a, b, kept = _songs(s, "a", "b", "kept")
    a_id, b_id, kept_id = a.id, b.id, kept.id
    folder = users.create_user("ania", "secret1")
    # Merged and replayed into user.db before the server stored anything...
    sr.record_song_merge(s, a_id, kept_id)
    s.delete(a)
    s.commit()
    sr.apply_song_id_changes(tag_session=tag())
    # ...but the shared copy the server read was older (log entry 0), so the
    # phone's stale id went in as it was; and one more merge comes later
    _synced_playlist(folder, "from-phone", [a_id, b_id], checked_to=0)
    _synced_playlist(folder, "from-menu", [a_id])  # (can't happen; shows only server writes are caught up)
    sr.record_song_merge(s, b_id, kept_id)
    s.delete(b)
    s.commit()
    sr.apply_song_id_changes(tag_session=tag())

    db = sqlite3.connect(folder / "user.db")
    tracks = db.execute("SELECT p.uid, t.song_id FROM playlist_tracks t JOIN playlists p ON p.id = t.playlist_id "
                        "ORDER BY p.uid, t.position").fetchall()
    assert tracks == [("from-menu", a_id), ("from-phone", kept_id), ("from-phone", kept_id)]
    assert db.execute("SELECT song_ids_checked_to FROM playlists WHERE uid = 'from-phone'").fetchone() == (None,)
    assert _revisions(db)["from-phone"] == 3


def test_replay_points_saved_songs_at_the_merged_song(env):
    from contextlib import closing
    from utils.database import saved_sync as ss
    music, tag, _ = env
    s = music()
    keep, dup, gone = _songs(s, "x", "x", "y")
    keep_id, dup_id, gone_id = keep.id, dup.id, gone.id
    folder = users.create_user("ania", "secret1")
    with closing(ss.connect(folder / "user.db")) as conn:
        for uid, song_id in (("liked-dup", dup_id), ("liked-gone", gone_id)):
            body = {"list": "liked", "added_at": 1, "updated_at": 1, "song": {"song_id": song_id, "title": "x"}}
            ss.store_item(conn, ss.SAVED_SONGS, uid, ss.parse_item(ss.SAVED_SONGS, body), 0)

    sr.record_song_merge(s, dup_id, keep_id)
    s.delete(dup)
    s.delete(gone)
    s.commit()
    sr.apply_song_id_changes(tag_session=tag())

    with closing(ss.connect(folder / "user.db")) as conn:
        songs = {i["uid"]: i for i in ss.changes_since(conn, ss.SAVED_SONGS, 0)["songs"]}
    # Merged -> the kept song under a new revision; a deleted song's id stays
    assert songs["liked-dup"]["song"]["song_id"] == keep_id and songs["liked-dup"]["revision"] == 3
    assert songs["liked-gone"]["song"]["song_id"] == gone_id and songs["liked-gone"]["revision"] == 2


def test_new_user_skips_changes_made_before_it_existed(env):
    music, tag, _ = env
    s = music()
    (a,) = _songs(s, "a")
    s.delete(a)
    s.commit()
    folder = users.create_user("ania", "secret1")
    db = sqlite3.connect(folder / "user.db")
    assert db.execute("SELECT last_change_id FROM applied_song_changes").fetchone() == (1,)


def test_bulk_deletes_are_logged_explicitly(env):
    music, _, _ = env
    s = music()
    ids = [song.id for song in _songs(s, "a", "b")]
    sr.record_song_deletions(s, ids)
    s.query(Song).delete(synchronize_session=False)
    s.commit()
    assert sorted(c.old_song_id for c in s.query(SongIdChange)) == ids


def test_one_broken_user_db_doesnt_stop_the_others_and_is_tried_again(env, capsys):
    """Before: the first failing user.db ended the loop (later users never
    updated) and the pending flag was already cleared, so nothing retried
    until the next start's forced pass."""
    music, tag, tmp_path = env
    s = music()
    keep, dup = _songs(s, "x", "x")
    keep_id, dup_id = keep.id, dup.id
    broken = users.create_user("aaron", "secret1")
    folder = users.create_user("ania", "secret1")
    for path in (broken, folder):
        db = sqlite3.connect(path / "user.db")
        db.execute("INSERT INTO playlists (id, name, created_at, updated_at) VALUES (1, 'Mix', 0, 0)")
        db.execute("INSERT INTO playlist_tracks (playlist_id, position, song_id, title) VALUES (1, 0, ?, 'x')",
                   (dup_id,))
        db.commit()
        db.close()
    db = sqlite3.connect(broken / "user.db")
    db.execute("DROP TABLE song_tags")
    db.commit()
    db.close()

    sr.record_song_merge(s, dup_id, keep_id)
    s.delete(dup)
    s.commit()
    results = sr.apply_song_id_changes(tag_session=tag())

    assert "user aaron" not in results and results["user ania"] == 1
    db = sqlite3.connect(folder / "user.db")
    assert db.execute("SELECT song_id FROM playlist_tracks").fetchall() == [(keep_id,)]
    db.close()
    assert "user aaron couldn't follow the merged/deleted songs" in capsys.readouterr().out
    db = sqlite3.connect(broken / "user.db")
    assert db.execute("SELECT song_id FROM playlist_tracks").fetchall() == [(dup_id,)]  # rolled back

    # Repaired: the next call catches up without being forced
    db.execute("CREATE TABLE song_tags (song_id INTEGER, tag_id INTEGER, PRIMARY KEY (song_id, tag_id))")
    db.commit()
    db.close()
    assert sr.apply_song_id_changes(tag_session=tag())["user aaron"] == 1
    assert sr.apply_song_id_changes(tag_session=tag()) == {}


def test_song_uses_count_playlists_moods_and_files(tmp_path):
    import sqlite3

    user = tmp_path / "user.db"
    db = sqlite3.connect(user)
    db.executescript("""
        CREATE TABLE playlists (id INTEGER PRIMARY KEY, deleted_at INTEGER);
        CREATE TABLE playlist_tracks (playlist_id INTEGER, position INTEGER, song_id INTEGER, youtube_video_id TEXT);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, kind TEXT, deleted_at INTEGER);
        CREATE TABLE song_tags (song_id INTEGER, tag_id INTEGER);
        INSERT INTO playlists VALUES (1, NULL), (2, NULL), (3, 5);
        INSERT INTO playlist_tracks VALUES (1, 0, 7, NULL), (1, 1, 7, NULL), (2, 0, 7, NULL), (3, 0, 7, NULL),
            (2, 1, 8, NULL);
        INSERT INTO tags VALUES (1, 'mood', NULL), (2, 'marker', NULL), (3, 'mood', 9);
        INSERT INTO song_tags VALUES (7, 1), (7, 2), (7, 3);
    """)
    db.commit()
    db.close()
    tag = tmp_path / "tag.db"
    db = sqlite3.connect(tag)
    db.executescript("""
        CREATE TABLE tags (id INTEGER PRIMARY KEY, kind TEXT);
        CREATE TABLE song_tags (song_id INTEGER, tag_id INTEGER);
        INSERT INTO tags VALUES (1, 'mood'), (2, 'marker');
        INSERT INTO song_tags VALUES (7, 1), (7, 2);
    """)
    db.commit()
    db.close()
    files = tmp_path / "files.db"
    db = sqlite3.connect(files)
    db.executescript("CREATE TABLE files (id INTEGER PRIMARY KEY, song_id INTEGER); INSERT INTO files VALUES (1, 7);")
    db.commit()
    db.close()

    music = tmp_path / "music.db"
    db = sqlite3.connect(music)
    db.executescript("CREATE TABLE settled_song_requests (id INTEGER PRIMARY KEY, song_id INTEGER);"
                     "INSERT INTO settled_song_requests VALUES (1, 7), (2, 7), (3, 8);")
    db.commit()
    db.close()

    uses = sr.song_uses(7, user_dbs=[user, tmp_path / "missing.db"], tag_db=tag, files_db=files, music_db=music)
    # Two live playlists (a track twice counts once, a deleted playlist not), a user and a global mood,
    # two Leina Radio requests settled as it
    assert (uses.playlists, uses.moods, uses.files, uses.requests) == (2, 2, 1, 2) and uses
    assert not sr.song_uses(99, user_dbs=[user], tag_db=tag, files_db=files, music_db=music)
    # Only a settled request: still offered a merge before deleting
    assert sr.song_uses(8, user_dbs=[], tag_db=tag, files_db=files, music_db=music)


def test_lyrics_follow_merges_and_deletions(env):
    from utils.database import lyrics_store

    music, tag, tmp_path = env
    lyrics_db = lyrics_store.ensure_lyrics_db(tmp_path / "lyrics.db")
    with music() as session:
        kept, dropped, deleted = _songs(session, "Kept", "Dropped", "Deleted")
        ids = kept.id, dropped.id, deleted.id
        with lyrics_store.lyrics_db_session(lyrics_db) as lyrics:
            lyrics_store.save_lyrics(lyrics, dropped.id, lyrics_store.Lyrics(plain="words", source="m"))
            lyrics_store.save_lyrics(lyrics, deleted.id, lyrics_store.Lyrics(plain="gone", source="m"))
            lyrics.commit()
        sr.record_song_merge(session, dropped.id, kept.id)
        session.delete(dropped)
        session.delete(deleted)
        session.commit()
    with tag() as tag_session:
        assert "lyrics.db" in sr.apply_song_id_changes(tag_session, force=True)
    with lyrics_store.lyrics_db_session(lyrics_db) as lyrics:
        assert [r.song_id for r in lyrics.query(lyrics_store.SongLyrics)] == [ids[0]]


def test_song_uses_counts_a_track_saved_before_its_song_was_here(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine
    from utils.database.datatables import AdditionalYoutubeVideo, Artist, Base, Song
    from sqlalchemy.orm import Session

    music, user = tmp_path / "music.db", tmp_path / "user.db"
    engine = create_engine(f"sqlite:///{music}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        song = Song(title="Karma", artist=Artist(name="Hey"), youtube_video_id="own")
        session.add_all([song, Song(title="Other", artist=song.artist, youtube_video_id="else")])
        session.flush()
        session.add(AdditionalYoutubeVideo(video_id="extra", song_id=song.id, source="playlist"))
        song_id = song.id
        session.commit()
    db = sqlite3.connect(user)
    db.executescript("""
        CREATE TABLE playlists (id INTEGER PRIMARY KEY, deleted_at INTEGER);
        CREATE TABLE playlist_tracks (playlist_id INTEGER, position INTEGER, song_id INTEGER, youtube_video_id TEXT);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, kind TEXT, deleted_at INTEGER);
        CREATE TABLE song_tags (song_id INTEGER, tag_id INTEGER);
        INSERT INTO playlists VALUES (1, NULL), (2, NULL), (3, 5), (4, NULL);
        INSERT INTO playlist_tracks VALUES (1, 0, NULL, 'own'), (2, 0, NULL, 'extra'), (3, 0, NULL, 'own'),
            (4, 0, NULL, 'else'), (4, 1, NULL, NULL);
    """)
    db.commit()
    db.close()

    missing = tmp_path / "missing.db"
    assert sr.song_uses(song_id, user_dbs=[user], tag_db=missing, files_db=missing, music_db=music).playlists == 2
