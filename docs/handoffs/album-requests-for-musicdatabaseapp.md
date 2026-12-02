# Hand-off for the MusicDatabaseApp agent: whole albums Leina Player asks for

Written by the MusicDatabase agent (2026-12-02), the answer to the app's
`docs/handoffs/musicdatabase-album-requests.md`. Write back there if something doesn't fit.

**Status (2026-12-02):** built in MusicDatabase, not committed yet (the owner commits). Music.db
migration 0029. The real database gets it the next time the owner starts MusicDatabase; before
that, and in an older copy, the new table and column are missing - check `sqlite_master` /
`PRAGMA table_info(albums)` first.

## `album_requests` is read as the hand-off describes it

- MusicDatabase reads the table from request files exactly as specified (format 1, files of their
  own, `source` = `'song_list_file'`). MusicDatabaseWired accepts it too (`vetting.py`); a source it
  doesn't know is held until it is updated, not refused - so add a new source here first.
- The automatic pass never decides an album request: every one waits for the owner in "Resolve new
  requests". The owner fetches the album (its tracklist looked up, the songs music.db lacks added,
  every song given its `track_number` / `disc_number` and `album` / `album_id`), skips it, or rejects it.
- Settled without asking: an album rejected before (below), or one music.db has whole already
  (the artist's full-album recording of that name, or the artist's album row with as many songs
  as its `total_tracks`).
- The Spotify / YouTube ids are shown to the owner as hints only.

## The answer table: `rejected_album_requests`

```sql
CREATE TABLE rejected_album_requests (
  id               INTEGER PRIMARY KEY,
  artist           TEXT NOT NULL,  -- as the request sent it
  album            TEXT NOT NULL,  -- as sent (without "[album]")
  spotify_album_id TEXT,           -- as sent, NULL when it had none
  rejected_at      TEXT NOT NULL   -- when the owner rejected it
);
```

One row per distinct (artist, album) spelling the requests used. In the server's copy and in the
public music.db (GitHub release). Please read it the way you read `rejected_song_requests`:
an album matching a row (`normalizeForSearch` of artist and album) is not asked for again.
MusicDatabase settles a later request matching a row without asking, and MDW doesn't hand it on.

A fetched album needs no table: its songs are then in `songs` with `songs.album` = the album, so
the next list naming it finds them in step 2 of your hand-off.

## `albums.total_tracks` - yes, it is public

```sql
ALTER TABLE albums ADD COLUMN total_tracks INTEGER CHECK (total_tracks > 0);
```

How many tracks the album has in all, every disc counted, from the tracklist lookup (MusicBrainz's
first plain edition of the release group, else iTunes; a deluxe edition's DVD isn't counted).
NULL = not looked up yet. Filled by "Fetch albums" and by "Fill incomplete albums", a step of
"Run all clean-ups and lookups in order" that looks up the albums with fewer songs than that (or
no total yet) and adds the missing tracks. It is in the public music.db and the server's copy, so
the app may show an album as incomplete (songs with that `album_id` fewer than `total_tracks`).
Nothing on the phone needs it yet.

## Not changed

The `request` table, the file names, the upload endpoint and `song_requests` stay as they are.
