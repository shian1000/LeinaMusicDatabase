"""Replaying music.db's song_id_changes log into a file that points at songs.id
(tag.db, files.db, lyrics.db, a user.db), on a plain sqlite3 connection. The caller commits.
The rules and why: MDHS's utils/database/song_references.py."""

from . import mood_sync, playlist_sync, saved_sync


def cursor(conn):
    row = conn.execute("SELECT last_change_id FROM applied_song_changes WHERE id = 1").fetchone()
    return row[0] if row else None


def set_cursor(conn, change_id: int) -> None:
    conn.execute(
        "INSERT INTO applied_song_changes (id, last_change_id) VALUES (1, :c) "
        "ON CONFLICT (id) DO UPDATE SET last_change_id = :c",
        {"c": change_id},
    )


def replay(conn, changes: list, has_playlists: bool = False, has_tags: bool = True,
           has_files: bool = False, has_lyrics: bool = False, changed_playlists: set | None = None,
           changed_tags: set | None = None, auto_match_source: str | None = None) -> int:
    """Apply the log entries past this file's cursor. Returns how many rows
    changed; adds the playlists whose tracks changed to `changed_playlists`
    and the tags whose songs changed to `changed_tags`. Caller commits.
    auto_match_source is what a file's match_source becomes when its song is gone."""
    last = cursor(conn) or 0
    touched = 0
    for change_id, old_id, new_id in changes:
        if change_id <= last:
            continue
        params = {"old": old_id, "new": new_id, "auto": auto_match_source}
        if has_files:
            # Songs inside a file: merged -> the kept song, deleted -> NULL (the names stay)
            touched += conn.execute("UPDATE file_tracks SET song_id = :new WHERE song_id = :old", params).rowcount
        if has_playlists:
            # Merged -> the kept song, deleted -> NULL (title/artist/video stay)
            if changed_playlists is not None:
                changed_playlists.update(r[0] for r in conn.execute(
                    "SELECT DISTINCT playlist_id FROM playlist_tracks WHERE song_id = :old", params))
            touched += conn.execute(
                "UPDATE playlist_tracks SET song_id = :new WHERE song_id = :old", params).rowcount
        if has_tags and changed_tags is not None:
            changed_tags.update(r[0] for r in conn.execute(
                "SELECT DISTINCT tag_id FROM song_tags WHERE song_id = :old", params))
        if new_id is not None:
            if has_tags:
                touched += conn.execute(
                    "UPDATE OR IGNORE song_tags SET song_id = :new WHERE song_id = :old", params).rowcount
                conn.execute("DELETE FROM song_tags WHERE song_id = :old", params)
            if has_files:
                touched += conn.execute(
                    "UPDATE files SET song_id = :new WHERE song_id = :old", params).rowcount
            if has_lyrics:
                # The kept song's own lyrics and module answers win
                touched += conn.execute(
                    "UPDATE OR IGNORE lyrics SET song_id = :new WHERE song_id = :old", params).rowcount
                conn.execute("UPDATE OR IGNORE lyrics_module_misses SET song_id = :new WHERE song_id = :old",
                             params)
                # Timing per recording likewise; one set against the dropped song's lines
                # is only served if the kept song has those lines (lyrics_timing.served_offsets())
                conn.execute("UPDATE OR IGNORE lyrics_offsets SET song_id = :new WHERE song_id = :old", params)
                conn.execute("UPDATE waiting_lyrics_offsets SET song_id = :new WHERE song_id = :old", params)
        else:
            if has_tags:
                touched += conn.execute("DELETE FROM song_tags WHERE song_id = :old", params).rowcount
            if has_files:
                # Even a hand-set match: its song is gone, so let a scan find another
                touched += conn.execute(
                    "UPDATE files SET song_id = NULL, match_source = :auto WHERE song_id = :old",
                    params).rowcount
        if has_lyrics:
            # Whatever wasn't moved above: a deleted song's, or one the kept song didn't need
            touched += conn.execute("DELETE FROM lyrics WHERE song_id = :old", params).rowcount
            conn.execute("DELETE FROM lyrics_module_misses WHERE song_id = :old", params)
            # Worked out again for the kept song by lyrics_store.refresh_lyrics_latin()
            conn.execute("DELETE FROM lyrics_latin WHERE song_id = :old", params)
            conn.execute("DELETE FROM lyrics_offsets WHERE song_id = :old", params)
            conn.execute("DELETE FROM waiting_lyrics_offsets WHERE song_id = :old", params)
        last = change_id
    set_cursor(conn, last)
    return touched


def _catch_up_server_rows(conn, changes: list, changed: set, table: str, apply) -> int:
    """Playlists or moods (`table`) the sharing server stored, resolved
    against the shared copy of music.db up to song_ids_checked_to: replay
    what came after that, up to this file's cursor, for their songs only
    (what's past the cursor follows in replay() for every row).
    `apply(row id, old song id, new song id)` returns the rows it changed."""
    last = cursor(conn) or 0
    touched = 0
    pending = conn.execute(f"SELECT id, song_ids_checked_to FROM {table} WHERE song_ids_checked_to IS NOT NULL")
    for row_id, checked_to in pending.fetchall():
        for change_id, old_id, new_id in changes:
            if checked_to < change_id <= last and (rows := apply(row_id, old_id, new_id)):
                touched += rows
                changed.add(row_id)
        # Only if the server hasn't stored it again meanwhile
        conn.execute(f"UPDATE {table} SET song_ids_checked_to = NULL WHERE id = ? AND song_ids_checked_to = ?",
                     (row_id, checked_to))
    return touched


def _replace_track_song(conn, playlist_id: int, old_id: int, new_id: int | None) -> int:
    return conn.execute("UPDATE playlist_tracks SET song_id = ? WHERE playlist_id = ? AND song_id = ?",
                        (new_id, playlist_id, old_id)).rowcount


def _replace_mood_song(conn, tag_id: int, old_id: int, new_id: int | None) -> int:
    params = {"new": new_id, "old": old_id, "t": tag_id}
    rows = 0
    if new_id is not None:
        rows += conn.execute("UPDATE OR IGNORE song_tags SET song_id = :new WHERE tag_id = :t AND song_id = :old",
                             params).rowcount
    return rows + conn.execute("DELETE FROM song_tags WHERE tag_id = :t AND song_id = :old", params).rowcount


def replay_user_db(conn, changes: list) -> int:
    if not playlist_sync.is_migrated(conn):
        # Before the sync columns (migration not applied yet): tracks only
        return replay(conn, changes, has_playlists=True)
    has_moods = playlist_sync.is_migrated(conn, mood_sync.REQUIRED_MIGRATION)
    changed_playlists, changed_tags = set(), set()
    touched = _catch_up_server_rows(conn, changes, changed_playlists, "playlists",
                                    lambda *change: _replace_track_song(conn, *change))
    if has_moods:
        touched += _catch_up_server_rows(conn, changes, changed_tags, "tags",
                                         lambda *change: _replace_mood_song(conn, *change))
    touched += replay(conn, changes, has_playlists=True, changed_playlists=changed_playlists,
                      changed_tags=changed_tags if has_moods else None)
    # A new revision, so the phones fetch the new song ids
    playlist_sync.mark_changed(conn, changed_playlists)
    if has_moods:
        mood_sync.mark_changed(conn, changed_tags)
    # The whole log, not past the cursor: see follow_song_merges()
    touched += saved_sync.follow_song_merges(conn, changes)
    return touched
