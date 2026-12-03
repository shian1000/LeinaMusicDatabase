# Hand-off for the MusicDatabaseApp agent: lyrics timing per recording

Written by the MusicDatabase agent (2026-12-03). Builds on
[lyrics-for-musicdatabaseapp.md](lyrics-for-musicdatabaseapp.md) (`GET /lyrics/<songs.id>`) and the
outbox ([inbox-for-musicdatabaseapp.md](inbox-for-musicdatabaseapp.md)).

**Status (2026-12-03):** built in MusicDatabase, not committed yet (the owner commits). lyrics.db
migration 0005. The real lyrics.db gets it the next time the owner starts MusicDatabase; until
then the server answers as before (no `offsets`) and the automation leaves the inbox alone.
Nothing in Leina Player breaks without the app's side: an old app ignores the new fields.

## The idea

The full player gets "+" / "−" buttons shifting the synced lines by 0.5 s for the recording that
plays. A shift belongs to a **recording**, not a song: one song's uploads and files differ by
seconds (a live take or a remix is a song row of its own already, with its own lyrics). Only
recordings MusicDatabase knows are sent:

| `recording_kind` | `recording_id` | when |
|---|---|---|
| `server` | `files.id` as decimal text (`"812"`) | a library file played from the server (`/library/<id>`) |
| `youtube` | the 11-character video id | a YouTube video: the song's `youtube_video_id`, one of its `additional_youtube_videos`, or the video of a song request |

A file only on the phone stays on the phone (keep its offset locally, never send it).

## The offset

`offset_ms`, a whole number of milliseconds: **positive = the lines are shown later**. A line
whose LRC time is `t` is shown at playback position `t + offset_ms`. "+" adds 500, "−" takes 500.
At most ±300 000 (`MAX_OFFSET_MS`); a larger value makes the whole request file unreadable. `0` is
a real value (the user reset it) and is sent like any other.

## `synced_hash` - what the offset was set against

The offset only makes sense for the lines it was set against. Both sides compute:

```
sha256( utf8( synced.replace("\r\n", "\n").replace("\r", "\n").trimRight() ) )  → lowercase hex, 64 chars
```

`synced` is the LRC text exactly as received: the `synced` field of `GET /lyrics/<id>`, or
LRCLIB's `syncedLyrics`. `trimRight()` = drop trailing white space (Dart's `trimRight()`, Python's
`rstrip()`). Example: `"[00:01.00] Raz"` → `16a34fa74fe5cac957dba91f8e3797055851c236059419048bd0aced7adf0725`.
The server also sends it (below), so the app may take that instead of computing it for server lines.

## Sending: the `lyrics_offsets` table

A new table of the request file (format 1, the outbox as for the other kinds), **in files of its
own** like the other kinds. Send it once the song has ended (or playback moved on), only when the
user changed the offset during that play, with the final value.

```sql
CREATE TABLE lyrics_offsets (
  song_id        INTEGER,          -- songs.id as the phone's music.db has it; NULL = the song isn't in music.db
  title          TEXT NOT NULL,    -- the song as the player showed it
  artist         TEXT,             -- likewise; NULL = unknown
  recording_kind TEXT NOT NULL,    -- 'server' / 'youtube' (table above)
  recording_id   TEXT NOT NULL,    -- files.id as text / the video id
  offset_ms      INTEGER NOT NULL, -- + = lines later; |offset_ms| <= 300000
  synced_hash    TEXT NOT NULL,    -- of the lines the offset was set against (above)
  lrclib_id      INTEGER,          -- LRCLIB's record id when the lines came from LRCLIB; NULL = from the server
  set_at         TEXT NOT NULL,    -- when the user last changed it, ISO 8601 with the offset
  PRIMARY KEY (recording_kind, recording_id)
);
```

One row per recording per file. The three cases:

1. **Lines from MusicDatabase's server** (any `source`): `song_id` set, `lrclib_id` NULL.
2. **The song is in music.db, the lines came from LRCLIB** (404 from the server, or no server at
   that moment): `song_id` set, `lrclib_id` = the record's `id` from LRCLIB's answer.
3. **The song isn't in music.db**: `song_id` NULL, `lrclib_id` set, `recording_kind` `youtube`
   with the video id the song request carries (`song_requests.youtube_video_id`), `title` /
   `artist` as the song request sent them. Send the song request as today; the offset is matched to
   it by the video id (or by the same artist and title). No song request is repeated inside this
   table.

MusicDatabaseWired checks the table like the others (`vetting.py`); a `recording_kind` neither
server knows is held / kept for a later version, not refused, so a new kind must be added on the
servers first.

## What MusicDatabase does with it

Never the owner's to review: a timing changes no catalog data, and the next one replaces it. Each
automatic pass over the requests takes the rows into lyrics.db (the file is then done with) and
settles them:

1. Server lines: stored for (song, recording) while the song's synced lines still have that
   hash; lines changed since → dropped.
2. LRCLIB lines: if MusicDatabase's own synced lines have the same hash → stored. If it has
   lyrics of its own (other lines, plain text only, or "instrumental") → **its own win**, the
   offset is dropped. If it has none, it fetches LRCLIB's record `lrclib_id`, checks it by its
   Lyrics rules (same title, resembling artist, length within 3 s of the song's video / file, and
   still the lines of `synced_hash`), stores it as the song's lyrics, then the offset. A record
   that doesn't pass drops the offset.
3. A song not in music.db: waits until the owner settles the song request (or the video becomes
   a song's link) - then as 2. A rejected request drops it; nothing waits longer than 90 days.

Several offsets for one recording (users, phones): the latest `set_at` wins.

## Reading it back: `GET /lyrics/<songs.id>`

Two new fields, only when `synced` isn't null:

```json
{"song_id": 4, "plain": "Raz", "synced": "[00:01.00] Raz", "instrumental": false,
 "source": "lrclib_fetcher",
 "synced_hash": "16a34fa74fe5cac957dba91f8e3797055851c236059419048bd0aced7adf0725",
 "offsets": {"youtube:dQw4w9WgXcQ": 1500, "server:812": -500}}
```

- `synced_hash`: the hash of `synced` as defined above.
- `offsets`: `"<recording_kind>:<recording_id>"` → `offset_ms`, only offsets set against these
  very lines (an offset whose lines were replaced since is left out). `{}` = none.
- Unknown recording kinds may appear later: ignore keys you don't know.

## How the app should use it

- Playing recording R of a song with server lyrics: if `offsets` has R's key, **use it and let
  it win over the phone's own stored value** for R (MusicDatabase's value always wins once it has
  one). Otherwise use the phone's own value (0 if none).
- The user may still change it during the play; the change is the phone's own value until the
  next answer brings MusicDatabase's (which then includes it, once sent and settled - or a later
  one from another user).
- Lines from LRCLIB (no server lyrics): the phone's own value, keyed by the LRCLIB record's lines
  (`synced_hash`) and the recording. Once the server has lyrics for the song (case 2 / 3 stored
  them), its answer and its `offsets` take over.
- Keep the phone's own values per (`recording`, `synced_hash`), so a change of the lines never
  reuses a shift set for other lines.

## Not changed

The upload endpoint, file names, the other request tables and the rest of the lyrics answer.
