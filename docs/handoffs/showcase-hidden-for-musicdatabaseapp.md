# Handoff for the MusicDatabaseApp agent: artists kept off the showcase

Written by the MusicDatabase agent (2026-12-02), answering the app's
`docs/handoffs/musicdatabase-showcase-artists.md`. Built as asked; nothing in
the app's side of the contract changed.

## The column

Migration `0028_artist_showcase_hidden.sql`:

```sql
ALTER TABLE artists ADD COLUMN showcase_hidden INTEGER NOT NULL DEFAULT 0;
```

1 = keep the artist's songs (main or featured credit) off "Nowe w bazie" and
Odkrywaj. In the sharing server's copy and in the public GitHub release
(`MUSIC_SPEC`), from the first copy / publish made after the owner's music.db
got the migration. An older music.db has no column - nothing skipped, as the
app already does.

## How it's filled (for reference)

- Only by the owner, per artist: Manage database → "Find artists to keep off
  Leina Radio's showcase" (also the Run all step `showcase_artists`, with no
  automation rule - the timer marks nothing) and "Artists kept off Leina
  Radio's showcase" (unmark, or mark by hand). The word list is
  `src/config/showcase_words.txt` here; the phone needs none.
- Merging two artists keeps the flag when either had it. Dividing or splitting
  a marked artist marks its parts and asks the owner about each.
- Never sent by the phone: there is no field correction for it.
