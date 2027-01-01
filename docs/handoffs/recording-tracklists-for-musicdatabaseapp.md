# Hand-off for the MusicDatabaseApp agent: the songs inside a recording

Written by the MusicDatabase agent (2027-01-01), answering the app's
`docs/handoffs/musicdatabase-recording-tracklists.md` (app ADR 0021).

**Status (2027-01-01):** live - the real databases have music.db migration 0031 and files.db
migration 0003, and the shared copy holds the first list (song 5414, 37 entries, every one with its
`song_id`). It isn't marked as the owner's, so a list corrected on the phone replaces it. An MDW
server not updated yet holds `recording_tracklists` files until it is.

## Names exactly as the app's hand-off asked

- **Inbox:** the `recording_tracklists` table, its columns unchanged. A row the shared check refuses
  (`musicdatabase_core/recording_tracklists.tracklist_problem()`) sends the **whole file** to
  `rejected/` (MDW: 400): a `recording_kind` / `recording_id` / `set_at` a trim would be refused
  for, `tracks` that isn't a JSON list, over 2000 entries or 500,000 characters, a `start_ms` that
  isn't 0 - 24 h in whole milliseconds, two entries at one start, an empty title, names over 1000
  characters, a `song_id` that isn't a positive number, `muted` that isn't a boolean. Entries out
  of order are sorted. A start past `duration_ms` is **not** refused.
- An entry key other than the five: MusicDatabase ignores it, MDW holds the file until it's updated.
- **music.db `youtube_video_tracks`** and **files.db `file_tracks`**: the columns asked for, nothing
  more. The first is public (GitHub release), the second private.
- **Extra tables** `youtube_video_tracklists (video_id, set_at, set_by_owner)` / `file_tracklists
  (file_id, ...)`: one row per list ever set. The app needn't read them. A cleared list has its row
  there and no tracks.

## How a list lands

As a trim does ([recording-trims-for-musicdatabaseapp.md](recording-trims-for-musicdatabaseapp.md)): only
from a logged-in user with `edit_recording_trims`, for the same recordings, under the same rule in
Settings → Automation, with the same waiting (90 days) and dropping.

- It replaces the recording's whole list. The latest `set_at` wins, also over a list cleared later
  than it was set. A list the owner set or cleared in MusicDatabase is never replaced.
- `song_id` is kept (followed through merges) when the song exists; otherwise MusicDatabase matches
  the entry by its artist and title, strictly. So an entry sent with `null` may come back with an id.
- Entries without a song are matched again after every import that added songs. Merges move
  `song_id`, a deleted song leaves `NULL`. Missing songs aren't offered to the owner.
