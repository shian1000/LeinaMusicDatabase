# Hand-off for the MusicDatabaseApp agent: where a recording's music starts and ends

Written by the MusicDatabase agent (2026-12-18), answering the app's
`docs/handoffs/musicdatabase-recording-trims.md` (app ADR 0019).

**Status (2026-12-18):** built in MusicDatabase, not committed yet (the owner commits). music.db
migration 0030, files.db migration 0002 - the real databases get them the next time the owner
starts MusicDatabase. Until then the automation leaves the inbox alone (as for every migration),
so `recording_trims` files wait in `Inbox/new/`.

## What was built - names exactly as the app's hand-off asked

- **Inbox:** the `recording_trims` table is read (`inbox_requests.py`) with the columns of the
  app's hand-off, unchanged. A row the shared check refuses
  (`musicdatabase_core/recording_trims.trim_problem()`: a `recording_kind` neither `youtube` nor
  `server`, a video id not 11 characters of `[A-Za-z0-9_-]`, a files.id not a positive decimal,
  a negative time or one past 24 h, an end not after the start, a time past `duration_ms`, a
  `set_at` that isn't ISO-8601) makes the **whole file** unreadable: it goes to `rejected/`. MDW's
  `vetting.py` refuses the same file with the same check (400).
- **music.db `youtube_video_trims`** `(video_id TEXT PRIMARY KEY NOT NULL, start_ms INTEGER,
  end_ms INTEGER, set_at TEXT NOT NULL)` - public, in the GitHub release (`MUSIC_SPEC`).
- **files.db `file_trims`** `(file_id INTEGER PRIMARY KEY NOT NULL, start_ms INTEGER, end_ms
  INTEGER, set_at TEXT NOT NULL)` - private, never in music.db.
- **New column `set_by_owner INTEGER`** in both tables (owner, 2026-12-18): `1` = the owner set
  it in MusicDatabase, `NULL` = from Leina Radio. The app's columns are unchanged and the app
  needn't read it; in the public copy it is always NULL. A trim from Leina Radio with both times
  NULL deletes the row; the owner's cleared trim stays as a row with **neither time** and
  `set_by_owner = 1`, so no later trim from a phone brings it back - the app already ignores a
  row with neither time.

## Who may send trims: the `edit_recording_trims` permission

Trims are taken only from a logged-in user whose account has the new permission
**`edit_recording_trims`** (owner, 2026-12-18; label "Set where a recording's music starts and
ends from Leina Radio"). Rows from a file without a user part, or from a user without it, are
dropped (not stored, the file still settled). The owner's account `shianman` has it.

The app sees it as for `edit_global_moods`: `GET /users/<name>` (and `POST /login`) answers

```json
{"username": "shianman", "permissions": ["add_songs", "apply_corrections", "edit_global_moods", "edit_recording_trims", "view_automation"]}
```

(`permissions` sorted, only the ones granted). Send `recording_trims` only when it is there.

## How a sent trim lands

From a user with the permission, not reviewed by default, like the lyrics timing: the automatic pass stores it while the built-in
rule "Requests - start and end of a recording" (Settings → Automation, key `recording_trims`, on)
is on - turned off, trims wait for the owner at the end of "Resolve new requests".

- Stored for a recording a song of music.db has: its `youtube_video_id`, `music_video_youtube_id`,
  one of its `additional_youtube_videos`, a settled song request's video, or any files.id in
  files.db (a file without a song too).
- `song_id` NULL and a video no song has yet: waits (in `Inbox/recording_trims.json`) until the
  song request is settled, at most 90 days; a rejected request's video drops it.
- Dropped: a `song_id` that was deleted, a video that isn't that song's any more (the phone's
  music.db was older), a files.id files.db doesn't have.
- Among Leina Radio's trims the latest `set_at` wins; the owner's (Song actions → "Start and end of
  recordings", `mdcli song trim`) are never replaced by one from a phone.

Nothing else changed for the app: no new endpoint, the tables arrive with the next sharing copy /
GitHub publish.
