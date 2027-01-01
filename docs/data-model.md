# Data model

Two shared SQLite databases (plus one private `user.db` per user, see the end), each its own SQLAlchemy `Base` / engine / session — see
`src/utils/database/datatables.py` (`music.db`) and `src/utils/database/tag_db_manager.py`
(`tag.db`). Both live under `src/database/` (gitignored — runtime data, not fixtures; see
`AGENTS.md` → Database safety before writing to either directly).

`datatables.py`/`tag_db_manager.py` are authoritative for the *current* shape; schema history is
tracked by the migration runner (`src/utils/database/migrations.py` — see
[`runbooks/database.md`](runbooks/database.md) before adding a column). If this page and the code
disagree, trust the code and fix this page.

## `music.db`

```
Artist                          Song
------                          ----
id            PK                id             PK
name          NOT NULL          title          NOT NULL
origin  "Country - Region - City" title_latin    (migration 0011)
                                 other_titles   (migration 0023) "Hymn of the Cherubim; Cherubic Hymn"
synonyms                        album
name_latin    (migration 0011)  year
showcase_hidden (0028) 0/1      
                                 language       ISO 639-3 codes: "eng / jpn", "und" (unknown), "zxx" (no words)
                                 artist_id      FK -> Artist.id, NOT NULL
                                 youtube_video_id
                                 spotify_url
                                 music_video_youtube_id (migration 0012)
                                 genre          (migration 0013) "indie pop, synth-pop"
                                 kind           (migration 0014) NULL = song, 'full_album'
                                 album_id       FK -> Album.id (NULL = see below)
                                 track_number   NULL = unknown (filled by Fill missing data
                                 disc_number    NULL = 1 / unknown   -> Albums, with the album,
                                                and by Fetch albums / Fill incomplete albums)

Album  (table albums, migration 0005)    AlbumCover  (table album_covers, migration 0008)
-----                                    ----------
id            PK                         album_id    PK, FK -> Album.id
title         NOT NULL                   source      PK, 'file'|'itunes'|'deezer'|'musicbrainz'|'youtube'|'manual'
title_latin   (migration 0011)           (see below)
artist_id     FK -> Artist.id, NULL =    url         remote sources
              various artists            path        'file'/'manual': relative to <database_dir>/covers/
year                                     width, height, bytes
type          NULL | 'album' | 'ep' |    status      NOT NULL, 'found' | 'missing' (checked, none there)
              'single' | 'compilation'   checked_at  NOT NULL, default datetime('now')
              | 'soundtrack'
musicbrainz_release_group_id, itunes_collection_id, deezer_album_id, spotify_album_id
              (the release's ids there; Fill missing data -> Albums fills
              them and an empty type / year from the album's source, deezer none yet)
total_tracks  (migration 0029) tracks in all, every disc counted; NULL = not
              looked up (Fetch albums / Fill incomplete albums)

AdditionalSongArtist  (table additional_song_artists, migration 0003)
--------------------
song_id       PK, FK -> Song.id
artist_id     PK, FK -> Artist.id
role          NOT NULL, 'main' | 'feat'

YoutubeVideoDuration  (table youtube_video_durations, migration 0017)
--------------------
video_id      PK, a YouTube video id (joined on songs.youtube_video_id)
duration_s    NOT NULL, > 0
fetched_at    NOT NULL, default datetime('now')

YoutubeVideoTrim  (table youtube_video_trims, migration 0030)
--------------------
video_id      PK, a YouTube video id
start_ms      where the music starts; NULL = at the very start
end_ms        where it ends; NULL = at the very end (never both NULL: no row then)
set_at        NOT NULL, ISO-8601, when it was set (the latest of Leina Radio's wins)
set_by_owner  1 = set by the owner in MusicDatabase (never replaced from Leina Radio; a cleared
              one stays as a row with neither time), NULL = from Leina Radio; NULLed in the public copy

AdditionalYoutubeVideo  (table additional_youtube_videos, migration 0018)
--------------------
video_id      PK, a YouTube video id - one song's only
song_id       NOT NULL, a current songs.id (trigger on song_id_changes)
source        NOT NULL, constants.ADDITIONAL_VIDEO_SOURCES
added_at      NOT NULL, default datetime('now')

SettledSongRequest  (table settled_song_requests, migration 0024)
--------------------
id            PK
artist        as Leina Radio's request sent it, NULL = it had none
title         NOT NULL, as sent
youtube_video_id, spotify_track_id   as sent
song_id       NOT NULL, a current songs.id (trigger on song_id_changes)
settled_at    NOT NULL, default datetime('now')

RejectedAlbumRequest  (table rejected_album_requests, migration 0029)
--------------------
id            PK
artist, album NOT NULL, as Leina Radio's album request sent them
spotify_album_id   as sent
rejected_at   NOT NULL, default datetime('now')

SoundtrackWork  (table soundtrack_works, migration 0025)
--------------------
id            PK
name          NOT NULL UNIQUE, a film / game / anime / series ("Nana")
aliases       other spellings, comma-separated
```

- `soundtrack_works` — the works a song may be credited to instead of who sings it, with no "OST"
  in the name. The owner's list (Manage database → "Soundtrack works"; the migration seeded
  "Nana"), also filled by the soundtrack reviews the owner confirms, `utils/database/soundtrack_albums.py`. The matchers take an entry credited to one as the
  one song of its title whose album or artists name the work (`LocalSongMatcher.match_work()`);
  handoff [`handoffs/soundtrack-works-for-musicdatabaseapp.md`](handoffs/soundtrack-works-for-musicdatabaseapp.md).
  Public on GitHub.

- `settled_song_requests` — the counterpart of `rejected_song_requests`: a song Leina Radio asked
  for that MusicDatabase found it had or added, one row per way the phone named it, with the song
  it is. Leina Radio recognises a track by the request's names, video or Spotify track as that
  song even when its own matcher can't (a file on the phone with no video, "[1-01] Cave Story
  (Main Theme)"); handoff [`handoffs/settled-song-requests-for-musicdatabaseapp.md`](handoffs/settled-song-requests-for-musicdatabaseapp.md).
  `inbox_song_requests.record_settled_request()`, from `_settle()` and `mark_song_added()`; the
  inbox settles a later request matching a row as that song without matching. A deleted song's
  rows go with it (trigger); deleting one "and rejecting the request(s)" moves them to
  `rejected_song_requests` first (`reject_settled_requests()`). Public on GitHub.

- `albums.total_tracks` / `rejected_album_requests` (migration 0029) — an album's whole tracklist
  (`utils/database/album_tracks.py`, the `get_album_tracks()` discovery kind "tracklists":
  MusicBrainz's first plain official edition of the release group, a video disc left out, else
  iTunes). Manage database → "Fetch albums" (typed, or a whole album Leina Radio asked for, the
  `album_requests` of a request file, `inbox_album_requests.py`) and "Fill incomplete albums" (a
  Run all step, not the timer's) set the total, put the artist's songs of an equal title key on the
  album at their places (a song on another real album stays there; a version only by its marked
  title) and add the tracks music.db lacks through `run_import_batch()`, all in one checkbox list
  (rule `album_tracks`, off by default). A rejected album request is a row of
  `rejected_album_requests`, read by Leina Radio so it doesn't ask again; handoff
  [`handoffs/album-requests-for-musicdatabaseapp.md`](handoffs/album-requests-for-musicdatabaseapp.md).
  Both public on GitHub.

- `additional_youtube_videos` — a song's YouTube videos other than its own link, only for telling
  which song a video is (Leina Radio looks a played video up here after `songs.youtube_video_id`,
  which wins; handoff [`handoffs/additional-videos-for-musicdatabaseapp.md`](handoffs/additional-videos-for-musicdatabaseapp.md)). Never played or
  searched for. `utils/database/additional_videos.py`. Filled after "Create playlist from folder and
  compare with YT playlist" is saved (one checkbox list: a song without a link gets the paired video
  as its own, a song with one - or marked "N/A" - gets it as additional; certain pairings ticked,
  ones by resembling names not; a video another song has or found bad is left out), by a playlist's
  "Save its YouTube videos on the songs", by `merge_songs()` (the dropped song's link), by
  "Resolve new requests" (several links marked correct, the owner picking the main one), and by
  an import or a Leina Radio song request that finds the song already there (`import`: the video
  becomes its link when it has none, else a row here; checked like the compared playlist's). A
  trigger keeps `song_id` current like `bad_youtube_videos`'; `mark_bad_videos()` for a song drops
  its row. The inbox treats a requested video listed here as the song in the database.

- `youtube_video_durations` — how long a YouTube video is, as the Data API said once (a video's
  length never changes): `utils/database/video_durations.py`, filled by "Find full albums" for the
  videos of songs not marked as any kind. Keyed by video, not song, so a changed link never shows
  the old video's length, and merges / deletions of songs don't touch it (rows of videos no song
  uses any more just stay). A live or upcoming stream (0) and a video YouTube doesn't list aren't
  stored. Leina Radio reads it (playlist lengths); public on GitHub. App side:
  [`handoffs/video-durations-for-musicdatabaseapp.md`](handoffs/video-durations-for-musicdatabaseapp.md).
- `youtube_video_trims` — where a YouTube video's music starts and ends (the intro / outro an
  upload has around the song), set from Leina Radio's `recording_trims` requests (only users with
  the `edit_recording_trims` permission) or by the owner (whose trims Leina Radio's never replace):
  `utils/database/recording_trims.py`. Keyed by video like `youtube_video_durations` (a changed
  link never brings the old video's trim; rows of videos no song uses may stay). Public. A library
  file's trims are files.db's `file_trims`, never here (they'd publish the library's file ids).
  App side: [`handoffs/recording-trims-for-musicdatabaseapp.md`](handoffs/recording-trims-for-musicdatabaseapp.md).
- `youtube_video_tracks` / `youtube_video_tracklists` (migration 0031) — the songs inside a YouTube
  video (a compilation in one recording): `(video_id, start_ms)` PK, `song_id` (NULL = not in
  music.db; a trigger on `song_id_changes` follows merges, a deletion leaves NULL), `title` /
  `artist` as typed, `muted`; and one row per list ever set: `set_at`, `set_by_owner` (1 = never
  replaced from Leina Radio; NULL in the public copy), kept for a cleared list too. Public. A library
  file's are files.db's `file_tracks` / `file_tracklists` (files/0003), followed by
  `song_id_replay.py`. `utils/database/recording_tracklists.py`. App side:
  [`handoffs/recording-tracklists-for-musicdatabaseapp.md`](handoffs/recording-tracklists-for-musicdatabaseapp.md).

- `Artist.name` has **no uniqueness constraint** — the DB will happily hold two rows with the same
  name. Preventing accidental duplicates is an application-layer concern (fuzzy matching before
  insert), not a schema one: see
  [`agent-notes/database-search.md`](agent-notes/database-search.md) and
  [`agent-notes/normalization-and-matching.md`](agent-notes/normalization-and-matching.md).
- `Artist.synonyms` — comma-separated alternate names for the same artist (e.g. a fan channel using
  a translated name; Leina Radio splits it on commas). Consumed by search and every matcher; see
  [`agent-notes/youtube-search-matching.md`](agent-notes/youtube-search-matching.md). Written by
  merges (`merge_artist_synonyms()`) and by the owner - the artist editor's "synonyms" entry
  (Manage database → Manual management → Edit artist, or Artist actions → Edit) and Artist
  actions → "Add synonym" / "Remove synonym" - all through `song_artists.set_artist_synonyms()`:
  trimmed, empties and repeats after `normalize()` dropped, the artist's own name / Latin form
  dropped, joined by ", ", none = NULL. Nothing keeps them out of date (`LocalSongMatcher` is made
  per run, `ArtistPool` read again after any write; the library index rematches because `catalog_fingerprint`
  hashes them); the sharing copy carries the column as part of music.db.
- Transliterations (migration 0027): `name_transliterations(table_name, row_id, column_name,
  method, value, source)`, one Latin form of `artists.name` / `songs.title` / `albums.title` per
  method (`constants.TRANSLITERATION_METHODS`: `uk-national` and `uk-slavic` told apart,
  `ru-english`, `be-lacinka`, `ja-hepburn`, ...), unique per (table, row, column, method); no
  ForeignKey (three tables), triggers drop a deleted row's forms and a renamed one's automatic
  ones. Artists, songs and albums are filled by `transliterations.refresh_transliterations()`
  (source `romanize`, idempotent, refreshed before every sharing copy; the artists' also by
  Manage database → Resolve duplicates → "Resolve duplicated additional names of artists"; a
  Ukrainian name gets both Ukrainian methods, Arabic and unreadable names none; a song's system
  comes from its own language first, an album's from its songs' most common one); the owner's
  rows (source `owner`) are never touched, and merges carry them
  (`keep_transliterations_on_merge()`). `name_latin` / `title_latin` stay the display forms. The
  titles' rows are only for Leina Radio; the artists' count like synonyms in search and matching
  (`artist_match_synonyms()`, `artist_own_names()`, `transliterated_artist_ids()` in SQL). In
  the public copy too (the app loads `Artist.transliterations` with every artist). App handoff:
  [`docs/handoffs/name-transliterations-for-musicdatabaseapp.md`](handoffs/name-transliterations-for-musicdatabaseapp.md).
  Synonyms repeating one of these, the name, the Latin form or an earlier synonym are found by
  `duplicate_synonyms()`: exact repeats removed unasked, ones equal only after `normalize()`
  ticked by the owner ("ROSALÍA" may be the artist's own spelling).
- `artists.showcase_hidden` (migration 0028, `INTEGER NOT NULL DEFAULT 0`; 1 = keep off): Leina
  Radio leaves the songs of such an artist (main or featured) out of the places it fills by itself
  - Home's "Nowe w bazie" and Odkrywaj; everything else keeps them. Always the owner's decision,
  per artist (`utils/database/showcase.py`): Manage database → "Find artists to keep off Leina
  Radio's showcase" (also a Run all step, with no automation rule) offers every artist of a song
  whose `title` / `title_latin` holds a word of `src/config/showcase_words.txt`, none ticked; the
  songs asked about are marked done in checks.db once answered (`utils/database/done_checks.py`),
  so only a new song - or a changed word list - asks again. "Artists kept off Leina Radio's showcase" unmarks them or marks one
  by hand. Merges keep it when either artist had it (`merge_artist_synonyms()`); dividing or
  splitting one gives the parts the flag and asks about each (`inherit_showcase_flag()`). Public.
  The app's hand-off: MusicDatabaseApp `docs/handoffs/musicdatabase-showcase-artists.md`.
- Latin forms (migration 0011): `songs.title_latin`, `artists.name_latin`, `albums.title_latin` —
  the owner's Latin spelling of a name in another alphabet ("Кино" → "Kino"), free text, NULL =
  none. Leina Radio shows them as "Кино (Kino)" (album via `songs.album_id`; `songs.album` has no
  column) and sends them as field corrections. Written by the owner - the song editor, Manage
  database → "Fill in Latin forms of names in other alphabets" (a checkbox list of suggestions
  from `utils/common/romanize.py`, then the rest typed one by one), or a reviewed correction - and
  by the automation's `latin_forms` rule, which takes only a suggestion whose system the alphabet,
  the song's language or letters only one language has - in the name itself or in the artist's
  other names (`artist_letters`) - settle (`romanize.latin_basis()`; owner, 2026-11-22/25). Never taken unasked: a system guessed or read from the artist's origin, and
  Arabic, whose vowels mishkal only guesses (Modern Standard Arabic - dialect titles like
  "تملي معاك" come out wrong). Japanese loanwords keep cutlet's English spelling ("ファンタジー" →
  "Fantasy", owner's choice over strict Hepburn); one it gets wrong ("トラック" → "truck") goes into
  `romanize._JAPANESE_LOANWORDS`.
  Search counts them like a name (`database_getter`, `artist_name_or_synonym_contains()`),
  matching like a synonym (`latin_names.artist_match_synonyms()`) or a second title
  (`find_existing_song()`, the YouTube retry `title_latin`). Merges keep the kept row's form, else
  the other's (`merge_artist_synonyms()`, `merge_albums()`, song dedup); a rename keeps it and the
  review/editor point at it. A one-song "Singles" album copies its song's form. Rules:
  `utils/database/latin_names.py`. The owner's rule (2026-11-12): a name is stored in its own
  alphabet, its Latin form beside it; a Belarusian name in Cyrillic with the Latin form in
  Belarusian Lacinka ("Сьмех у зале" / "Śmiech u zale"), whatever an upload calls it. What a
  band itself writes in Latin, even among Cyrillic posts, stays as released, with the Cyrillic as
  another title: names (AKUTE, PAULINN, Naviband, Litvintroll, Brutto, ONUKA, Vinsent - synonym
  "Вінсэнт") and titles ("ONUKA - GOLOS" / "Голос", "Latexfauna - Kosmos", "Motanka - Verba",
  "Злипні - Svit"); checked on their channels and Wikipedia, 2026-11-12.
- Other titles (migration 0023): `songs.other_titles`, ";"-separated (`OTHER_TITLES_SEPARATOR`;
  a title or a line of lyrics may hold a comma) - what a song is looked for by besides its title
  and Latin form: the title in other languages ("Херувимская песнь" = "Hymn of the Cherubim"), a
  wrong title people know it by, a line of its lyrics ("Lubiła tańczyć" for "Na jednej z dzikich
  plaż"), an older spelling kept so files and requests naming it still find the song. Search
  counts them (`SongSearchFilters.title`), every matcher too (`latin_names.song_titles()`,
  `find_existing_song()`), merges keep both songs' (`merge_songs()`). Edited in the song editor
  ("other titles"). Public (`MUSIC_SPEC`). Rules: `utils/database/other_titles.py`; Leina Radio:
  [handoff](handoffs/other-titles-for-musicdatabaseapp.md).
- `songs.nostalgic` / `melancholic` / `party` (baseline integer mood flags, never filled) were dropped by
  migration 0016 (2026-10-21); moods are `tags.kind = 'mood'` in tag.db.
- `Song.artist_id` is a real SQLAlchemy `ForeignKey`, enforced within `music.db`.
- Multi-artist songs: `Song.artist_id` is always the **primary** artist; each extra one is a row in
  `additional_song_artists` (`role` `'main'` = co-headliner "A x B", `'feat'` = guest "A feat. B").
  Single-artist songs have no rows there. No ordering column on purpose — labels sort extra artists
  by name. Read/query it only through `src/utils/database/song_artists.py` (`song_artist_label()`,
  `song_all_artists()`, `song_has_artist_id()`, ...), and when merging artists call
  `reassign_additional_artist_links()` after reassigning `songs.artist_id`. Older collabs are still
  stored as one joined `Artist` row ("Sw@da x Maxim x Niczos") until split via Manage database →
  "Split joined artist names" (`utils/database/artist_splitting.py`): the first main name becomes
  `songs.artist_id`, an existing artist is reused per part (exact `normalize()`d name or synonym;
  else the one artist whose Latin form is the part, or the one whose name starts with it as whole
  words and that shares a song with another part - "Jala" of "Buba Corelli & Jala" is "Jala Brat",
  never another joined name; such a part ticks the proposal only when it shares a song), missing parts are created with the joined row's origin, and the joined row is deleted.
  Splitting is always a user decision in one batch review — "&"/"," can't tell "Sw@da & Maxim"
  from "Simon & Garfunkel". The " x " separator is lowercase only, because an uppercase X is
  usually part of a name ("Final Fantasy X OST"). An uppercase " X " splits only when every part
  is already an artist in the DB ("Coldplay X BTS"). Joining words ("and", "i", "і", "и", "та", "und", "et", "y",
  `ARTIST_JOINING_WORDS`) split only when at least one part is already an artist ("Ірина Білик і
  Скрябін"), never with a "the/his/her ..." or two-letter part, and are ticked only when every part is
  - or, for a name an import just made, when MusicBrainz knows every part as an artist and not the
  whole name (`find_split_candidates(session, artists)` only, cached `artist_on_musicbrainz()`; never
  for the whole database). A song's "ft. A and B" credit is two guests at once when both are artists
  music.db has, else MusicBrainz knows, and the whole name ("and" or "&") is neither
  (`split_joined_feat_names()` in `create_song_entry()`; "VILLAIN ft. Madison Beer and Kim Petras",
  2026-11-26; "Simon and Garfunkel", "Bajaga i Instruktori" stay whole). "Group (A, B)" is a group plus its lineup
  ("Męskie Granie Orkiestra 2026 (Igor Herbut, Zalia, Vito Bambino)") and is proposed as all
  main, never pre-selected, since members are sometimes co-performers and sometimes guests. A
  split that would cut through a bracket ("X (A" + "B)") is never proposed. Earlier imports
  stored names like "Męskie Granie Orkiestra 2020 (Daria Zawiałow" that way. Why this shape and not extra columns:
  [ADR-0002](decisions/0002-multiple-artists-per-song.md).
- Albums (migrations 0005–0008, `src/utils/database/albums.py`). `Song.album` (free text) is
  kept **and kept filled**: the MusicDatabaseApp phone client reads it, so it can only go once the
  app has moved to `album_id`. `Song.album_id` follows it automatically. A `before_flush` listener
  (`register_album_sync()`, installed on `music_db_manager.SessionLocal`) finds or creates the album
  row whenever a song is added or its `album` text or primary artist changes. No writer of
  `songs.album` needs to do it itself; never set `album_id` by hand. The rules:
  - Albums match on `normalize(title)` plus the album artist, so "Ray of Light" and "Ray Of Light"
    by Madonna are one row.
  - A title only one main artist uses becomes that artist's album automatically, `year` = the
    songs' most frequent year, `type` NULL (unknown).
  - The year then follows its songs (`_follow_song_years()`): when a song's year changes (any
    writer - Years, the editor, mdcli, a correction) and the album's year was that song's old
    one with no other song keeping it, the album takes its songs' most common year, the earlier on a tie (an empty one is
    filled so too). Never on a compilation, soundtrack or various-artists album, one named like a
    compilation or "Live at..." (`is_blacklisted_album()`), or one holding a live version: their
    songs are older by nature. A tracklist lookup's MusicBrainz first-release-date of the row's own
    release group overrides the row's year (`album_tracks.update_album_row()`); other years
    only fill an empty one. (A reissue-dated song once left 54 albums wrong, fixed 2026-12-19.)
  - `SINGLES_ALBUM` ("Singles") is a sentinel, not an album. Each such song gets its own one-song
    album, `type = 'single'`, titled like the song (a single has its own cover) and kept in step
    with the song's title, year and artist. The song's text stays "Singles".
  - A title several main artists use (a compilation or soundtrack, or two unrelated albums that
    share a name) is **not** decided automatically, unless MusicBrainz knows the album just looked up as
    the artist's own (`albums.give_own_album()`: a row of its own); an album row left without songs doesn't count
    as another artist using the title. Those songs keep `album_id` NULL until the user
    settles them in Manage database → "Resolve albums with several artists"
    (`utils/ui/album_resolution_review.py`), which is also offered at the end of an import that
    creates such a case. Its "Clear the album title from these songs" choice (`clear_album_text()`)
    is the one that erases data: it sets `songs.album` to NULL for every song of that title, which
    the phone sees too; any album row it empties is kept. Before those choices it offers to fix
    what often only makes a title *look* shared (`utils/database/artist_identity.py`): one artist
    under two spellings ("björk" / "Вjörk", "P.O.D." / "POD", "Aimyon" / "あいみょん") → merge
    (`merge_artists_in_db()`, the dropped name becomes a synonym), and a song with artist and title
    swapped ("Renegade - Styx" next to Styx) → `fix_swapped_song()`, which moves the song to the
    existing artist rather than renaming the junk artist (that would make a second Styx). Each fix
    can settle several titles at once, so the list is rebuilt after it. Joined names ("sanah i Igor
    Herbut") and a longer act name ("Fisz Emade Tworzywo" vs "Fisz") are deliberately never offered
    for merging: a merge moves every song of the artist. The exceptions: if a compilation (artist NULL) with that title already
    exists, a new song joins it, and a song whose own artist already has that album joins that.
  - Album ids are **stable**, because the phone keys its cover cache on them: rows are never
    renumbered or rebuilt. Merging two albums (`merge_albums()`: the resolver's compilation choice,
    or an artist merge where both artists had the album) keeps one id and moves songs, covers and
    external ids onto it. An album no song points at any more is kept, so a typo fix and back
    finds the same row and cover.
  - Artist merges change `songs.artist_id` with raw SQL, which the listener never sees, so they
    call `reassign_artist_albums()` (both `merge_artists_in_db()` and
    `resolve_duplicates.remove_duplicate_artists()` do). When only a song's artist changes through
    the ORM (an artist split), the album row moves with it if none of its other songs stays with
    the old artist.
  - Existing songs were linked by `link_unassigned_songs()` right after migration 0006 was applied
    (`main.py`). It groups every title before deciding, so no artist gets a shared title ahead of
    the others. Safe to re-run.
- Cover images are **never stored in `music.db`**, because the phone downloads the whole file. They
  live in `<database_dir>/covers/` (`albums.covers_dir()`, gitignored like the DBs): `<album_id>.jpg`
  for source `'file'`, `<album_id>-<source>.jpg` for any other stored source
  (`albums.cover_filename()`). Each image is at most 600 px, JPEG quality 85. Only the mp3 import
  writes covers so far (`utils/discoveries/mp3_covers.py`). The sharing server doesn't serve them
  yet.
- `Song.spotify_url` — a Spotify album or track page set by hand (Song actions → "Set Spotify
  link", stored normalized by `spotify_fetcher.normalize_spotify_url()`), or the track a song
  request from Spotify named (when the song has none, `song_request_case.spotify_track_url()`),
  for a release Spotify's
  own search never surfaces (Cypis' 2016 "Sprawdzian Z Chemii", buried under dozens of newer
  singles). "Fill missing data -> Years" reads the release date straight off it before trying any
  module: `discoveries_manager.release_year_from_stored_link()`. Migration `0004`.
- `Song.music_video_youtube_id` — the song's music video (official clip), apart from
  `youtube_video_id` (the audio Leina Radio plays, often a "Topic" upload). A bare video id or NULL,
  no "N/A". Set by hand (Song actions → "Set music video link") or from a reviewed Leina Radio
  correction; Leina Radio offers it to open from its player. Only a link: never played, put in a
  YouTube playlist, matched or recorded in `bad_youtube_videos`. Migration `0012` (2026-10-15).
- `Song.genre` — the song's genres, comma-separated, the main one first (`"indie pop, synth-pop"`),
  no commas inside a genre name, NULL = none known. Read by Leina Radio's song radio (a shared
  genre counts like a shared mood). One spelling per genre across the database: every write goes
  through `genres.clean_genres()` — MusicBrainz's genre names (`src/config/musicbrainz_genres.txt`,
  lowercase: "hip hop", "synth-pop", "r&b"), `GENRE_SYNONYMS`, and the spelling music.db already
  uses for that genre (`genre_key()`: no case, diacritics, punctuation or spaces, "&" = "and").
  Song-level on purpose (a band's songs differ), though an album's or artist's genre may fill it.
  Filled by Fetch database data → Fill missing data → "Genres" (the `get_genre()` modules,
  Settings → Discovery modules → Genres: MusicBrainz's recordings' genre tags, else the album's
  release group, saved; else the artist's, ticked in one list first; Wikipedia's song infobox,
  iTunes' store genre, Last.fm's tags and Google's panel only in that list, unticked —
  `discoveries_manager.discover_genre()`, `utils/ui/genre_review.py`), the song editor, Song actions
  → "Set genre", or a reviewed Leina Radio correction. Only songs with no genre are looked up;
  the songs each module had nothing for are listed in `data/genre_lookup_misses.json`
  (`{module id: [song ids]}`) and not asked by that module later; an answer the owner unticks counts
  as that module's miss. A song every enabled module had nothing for is then offered the genres at
  least half its artist's other songs with a genre share (`genres.artist_genre_proposal()`, ticked
  from 3 such songs and 80 % on the main one; an unticked one is kept under `artist_songs` in the
  same file and not offered again). Duplicate-song merges keep the kept song's genre, else the other's. Migration `0013`
  (2026-10-16), app handoff `musicdatabase-genres.md`, answer
  [`handoffs/genres-for-musicdatabaseapp.md`](handoffs/genres-for-musicdatabaseapp.md).
- `Song.kind` — what kind of recording the row is: NULL = a song, `'full_album'` = a whole album
  played through (a "full album" video, an mp3 of the whole album). Values in
  `constants.SONG_KINDS`, set only through `utils/database/song_kinds.set_song_kind()`. Still a
  song row on purpose: files.db, playlists, tags, listens and `bad_youtube_videos` point at
  `songs.id`. A full album is filed under the album it plays; marking one whose album is empty or
  "Singles" sets its album text to its own title (the album listener then links the row). Set from
  the song editor ("song or full album"), Song actions → "Song or full album", or a reviewed Leina
  Radio correction (`("songs", "kind")`); found with Fetch songs → "full album" (empty query = all).
  Leina Radio labels such rows and keeps them out of its song radio. Manage database → "Find full
  albums" (`utils/database/full_album_candidates.py`, `utils/ui/full_album_review.py`) offers
  candidates in one ticked list: a title with `FULL_ALBUM_TITLE_MARKERS` ("(Full Album)", "cały
  album", pre-ticked), a library file or a YouTube video (Data API) at least
  `FULL_ALBUM_MIN_DURATION_S` (20 min — also mixes, so not pre-ticked; video lengths are kept in
  `youtube_video_durations`, below, so the API is asked only about new links); it offers taking the marker
  out of the titles, and remembers unticked songs (checks.db, `done_checks.py`). An imported
  entry whose title has a marker becomes a full album at once (`create_song_entry()`). Matching
  keeps tracks and albums apart (`song_kinds.songs_for_entry()`, see
  `agent-notes/normalization-and-matching.md`); spellcheck skips full albums, duplicate removal
  keys on the kind too, and their YouTube search looks for a "full album" video of 20 min or more
  (yt-dlp only — the API's search results carry no length).
  Migration `0014` (2026-10-16), handoff to the app
  [`handoffs/song-kind-for-musicdatabaseapp.md`](handoffs/song-kind-for-musicdatabaseapp.md).
- `Song.covered_artist_id` → `artists` (migration `0020`, `utils/database/covers.py`) — the artist the
  song is a cover of, NULL when it isn't known to be one. `artist_id` stays the performer, the title
  carries no credit, and the song is shown "Artist - Title (Original cover)". Such an artist may have
  no songs of its own: it isn't removed as unused, and merges carry the reference over.
  `Song.covered_title` (migration `0021`) is the original's title when it differs from the cover's, or
  when no artist can be named (a traditional song); only then does the credit show it.
  Leina Radio sends both as field corrections, the covered artist by name (runbook → "Requests from
  the phone").
  Owner's choice: a game whose soundtrack is covered goes in as the covered artist ("Power Blade 2"),
  a traditional song only as `covered_title` ("Bella Ciao"), never as an artist.
  `Song.cover_translated` (migration `0026`): 1 = a translated cover, with words of its own in another
  language than the original's (Mistmorn's Ukrainian "Дарма" of American Football's "Never Meant"),
  NULL = it sings the original's words (or isn't marked yet). Only for a cover
  (`covers.set_cover_translated()`; clearing both covered columns clears it). Its lyrics are never
  looked up nor matched as the original's (`_lyrics_queries()` leaves out the covered artist,
  `_lyrics_match()` its `covered_title`). The opposite, owner's rule 2026-11-20: a cover that isn't
  translated takes the language music.db stores for its original (`covers.original_song()`: the
  covered artist's song of that title, across alphabets, not a cover, a plain song before a version;
  `languages.original_language()` - not when its title is in a script that language isn't written in
  or isn't the original's beyond spelling, which may be a translation not marked yet, and never
  "Instrumental"), and the language rules (Serbian / Croatian / Bosnian, romaji) go by the original's
  year and the covered artist (`languages.words_basis()`; the cover's own year when the original
  isn't in music.db - the original's is no later). Not in the public copy yet (`MUSIC_SPEC`), handoff
  [`handoffs/translated-covers-for-musicdatabaseapp.md`](handoffs/translated-covers-for-musicdatabaseapp.md).
  Matching keeps covers apart like versions (`song_kinds.songs_for_entry()`): an entry that is a
  cover (its credit moved to `SongEntry.covered_artist`, or still in the title, even unnamed: "(Band
  Cover)") is matched only to covers (`covered_artist_id` / `covered_title` set, or a title saying
  "cover"); any other entry tries covers last. A request with the original's artist and a cover's
  title used to be settled as the original, so Leina Radio never saw an answer.
- `Song.version_kind` / `version_label` / `version_of` → `songs` (migration `0022`,
  `utils/database/versions.py`, [ADR-0007](decisions/0007-song-versions.md)) — a version of a song
  (`constants.VERSION_KINDS`: live, remix, acoustic, edit, extended, demo, instrumental, karaoke - sung
  along to, so it gets the original's lyrics -, other; NULL =
  not one), shown with `version_label` or the kind's label: "Boję się (Live)". The title carries no
  marker. `version_of` is the original when music.db has it, always the original itself; the version
  stays a row of its own (own id, video, album, plays). Handoff to the app
  [`handoffs/song-versions-for-musicdatabaseapp.md`](handoffs/song-versions-for-musicdatabaseapp.md).
- `Song.project_id` → `projects` (migration `0019`, `utils/database/projects.py`) — the series or
  compilation a recording was made for. `songs.artist_id` stays the real artist, the title loses the
  project's name, and the song is shown "Project: Artist - Title". `projects.aliases` holds other
  spellings, `projects.channels` the YouTube channels publishing it that aren't its artists ("NPR
  Music"): an artist that is only such a name is replaced by who the title names ("yeule: Tiny Desk
  Concert" → yeule - "Tiny Desk Concert", a whole set: `kind = 'full_album'`, its album not filed
  under the title, since every artist has one). What it changes: an entry matches only songs of its
  own project (`song_kinds.songs_for_entry()`), and an entry with none never matches a project's
  song; duplicates are per project; "Fill missing data → Albums" skips these songs, since the
  fetchers would find the studio song's album; YouTube searches add the project's name; file names
  and tags are "Title (Project)", which reads back into the same two fields. The list of stored
  songs goes only through those without the `project_checked` marker in tag.db (every song it looked
  at gets it, ticked or not); any change of the dictionary clears the marker. A database started
  empty (`first_run.py`) adopts the migration without running it, so its dictionary starts empty.
  Handoff to the app:
  [`handoffs/projects-for-musicdatabaseapp.md`](handoffs/projects-for-musicdatabaseapp.md).
- `Song.youtube_video_id` — persistent cache of the song's resolved video. Set manually (Song
  actions → "Set YouTube link", id parsed by `manage_youtube_playlists.extract_video_id()`) for a song
  whose correct video YouTube's own search excludes from results entirely (e.g. age-restricted
  content — confirmed true even for an authenticated Data API request, not just anonymous
  scraping), or automatically by `create_yt_playlist()` itself the moment a fresh search succeeds,
  so a song only ever needs to be found once. Either way, the YouTube sync flow re-validates it
  (`is_video_id_valid()`, no API quota) before reusing it, falling back to a fresh search if it's
  gone stale (deleted/private) rather than trusting it blindly — and if that fallback search also
  comes up empty, the dead link is cleared from the DB (`save_video_id_to_song(song, None)`) rather
  than left to fail validation again on every future run. Can also be set to the literal string
  `"N/A"` (`config/constants.NO_VIDEO_SENTINEL`) — a record that no video for this
  song exists on YouTube at all (as opposed to existing but excluded from search).
  `create_yt_playlist()` leaves such a song out without searching (never overwriting it), and so
  does Years' `youtube_fetcher.get_release_year()`. Set via the
  songs menu's "Report no YouTube video" or the inbox's NO_VIDEO decision. See
  [`agent-notes/youtube-search-matching.md`](agent-notes/youtube-search-matching.md).
  The MusicDatabaseApp phone client reads this column too: an id = linked, `"N/A"` = confirmed no
  video (the app won't search), NULL or `""` = unknown (the phone may search YouTube itself and
  keep its answer locally). Changing those meanings affects the app —
  [ADR-0003](decisions/0003-phone-client-fills-gaps.md).

## `tag.db`

```
Tag                             SongTag
---                              -------
id            PK                id             PK
name          UNIQUE, NOT NULL  song_id        NOT NULL (references Song.id in music.db)
kind          NOT NULL          tag_id         NOT NULL (references Tag.id, this db)
              'marker'/'mood'   UNIQUE(song_id, tag_id)
```

- `Tag.name` **is** unique — unlike `Artist.name`, duplicate tags are rejected at the schema level.
  Unique across kinds too, so a global mood can't share a marker's name.
- `Tag.kind` (migration 0003): `'mood'` = a **global mood** ("Nastrój" on the phone, which reads only
  these), `'marker'` = everything else, e.g. the technical `spellchecked` / `album_checked`
  markers. A mood's songs are its `SongTag` rows. Rules: `src/utils/database/moods.py`,
  [runbooks/database.md](runbooks/database.md) → "Moods on the phone".
- `SongTag.song_id` is a **plain integer**, not a `ForeignKey` — SQLite can't enforce a foreign key
  across two separate database files. Referential integrity between `tag.db` and `music.db` (e.g. a
  `SongTag` row surviving the deletion of its `Song`) is not enforced by either schema; if you write
  code that deletes songs, check `src/utils/database/tags_management.py` for whether it cleans up
  orphaned `SongTag` rows.

## References to `songs.id` from other files

`tag.db`'s `song_tags`, `files.db`'s `files`, `lyrics.db`'s `lyrics` / `lyrics_misses` and every
`user.db`'s `playlist_tracks` / `song_tags` point at `songs.id` with plain integers, which SQLite can't enforce across files. `src/utils/database/song_references.py`
keeps them valid:

- **`song_id_changes`** (music.db, migration 0009) is an append-only log of ids that stopped
  existing: `old_song_id` → `new_song_id` (the song a merge kept) or NULL (deleted). Deletions
  through the ORM log themselves (a `before_flush` listener). Merges call `record_song_merge()`
  (today only `resolve_duplicates.remove_duplicate_songs()`, which keeps the lowest id), and
  bulk `query().delete()` calls `record_song_deletions()`.
- **Each referencing file replays it** past its own cursor (`applied_song_changes`: tag migration
  0002, user migration 0003, files and lyrics migration 0001) in `apply_song_id_changes()`. Merged:
  tags move to the kept song (one it already has is dropped), playlist tracks and library files
  point at it, lyrics move to it unless it has its own. Deleted: lyrics go too.
  Deleted: tags go, playlist tracks keep their title/artist/video with `song_id` NULL, so the
  playlist still shows them, and library files get `song_id` NULL (`match_source` back to
  `auto`) so the next scan can match them again.
  It runs at startup, at user login, and after any commit that logged something
  (`database_sessions` submit/close). A user.db on an unplugged data drive catches up later. A new user
  starts at the end of the log.
- **`bad_youtube_videos`** (music.db, migration 0010) is not replayed: an `AFTER INSERT` trigger
  on `song_id_changes` moves its per-song rows to the kept song (one the kept song already has
  wins) and deletes a deleted song's rows, so the phone, which reads the table, sees current ids.
  `create_all()` adds the same trigger (`datatables.py`), and the rows are unique per
  `(video_id, IFNULL(song_id, 0))`. Meaning of the rows: `docs/runbooks/database.md` → "Videos
  found bad".
- **Ids are never reused.** `songs.id` has no AUTOINCREMENT, so SQLite would give the next new
  song the id of the newest one just deleted, and its old tags and playlist entries would land on
  that new song. The same listener numbers new songs above every id `songs` or the log has ever
  held. That also makes replaying the log twice harmless.
- tag.db before this: deleting a song left its tags behind and merging duplicates dropped the
  deleted copy's tags (143 such rows on 2026-10-12, all `spellchecked`/`album_checked`
  markers). The first replay into tag.db deletes rows whose song no longer exists.

## `files.db` (the music library index)

`<database_dir>/files.db`, built by `src/utils/database/files_index.py` (Settings → Server →
"Index music library", and once a day at startup). Schema only from `migrations/files/` (created
by `migrations.initialize_db()`, no bootstrap); `LibraryFile` mirrors it. The phone downloads it
with `music.db` / `tag.db`.

- `files`: one row per audio file under `Settings.local_library_dir`. `id` is AUTOINCREMENT, never
  reused (a moved or renamed file is a new row). `path` is relative to the library folder with
  `/` separators — never an absolute server path. `size` + `mtime` decide whether a scan re-reads
  the file. `song_id` = `songs.id` or NULL; `artist` / `title` from the ID3 tags (else the
  filename) as a fallback; `duration_s`; `indexed_at` (UTC). Several files may share a song.
- `match_source`: `auto` rows without a song are matched again (`LocalSongMatcher`, local only);
  `manual` rows are never touched by a scan. Nothing sets `manual` yet.
- `index_state` (key/value): `catalog_fingerprint`, a hash of artist names/Latin forms/synonyms
  and song titles (with their Latin forms). Old unmatched files are rematched only when it changes (~45 s for ~700 files, because
  the shared artist search reloads every artist per lookup); new or changed files always are.
- `applied_song_changes`: the replay cursor, as in tag.db.

## `lyrics.db` (songs' lyrics)

`<database_dir>/lyrics.db`, written by `src/utils/database/lyrics_store.py` (Fetch database data →
Fill missing data → "Lyrics", `utils/ui/lyrics_review.py`). Schema only from `migrations/lyrics/`
(no bootstrap, created on the first lookup); `SongLyrics` / `LyricsMiss` mirror it. A file of its
own, not a music.db table: ~25 MB of text for the catalog against music.db's ~2 MB, and Leina Radio
downloads music.db whole. The sharing copy is made with the others, but the server answers only one
song at a time (`GET /lyrics/<songs.id>`, runbook) and never serves the file; it never goes into the
public copy either (the lyrics' licence; `public_export` refuses its tables); Leina Radio: [handoff](handoffs/lyrics-for-musicdatabaseapp.md)).

- `lyrics`: one row per song. `plain` (lines by `\n`), `synced` (LRC, `[01:23.45] line`, NULL when
  only the plain text is known), `instrumental` (1 = no words), `source` (the discovery module's id,
  `original` = a version's original's plain text, or `manual` = pasted by the owner), `source_ref` (the source's id), `fetched_at`.
  `synced` only when the found recording's length is within 3 s of ours (or either is unknown).
- `lyrics_module_misses` (migration 0002, replacing 0001's per-song `lyrics_misses`, whose rows were
  dropped: many were LRCLIB's 429s): per song and module, `not_found` (that module asked again
  after `LYRICS_RETRY_DAYS`) or `rejected` (the owner turned its text down; never asked again).
  A song is asked only of the enabled modules that haven't answered for it. `asked_as` (migration
  0003) is the name it was asked by (`lyrics_key()`, artist|title normalized): a song renamed since
  is asked again; NULL (rows from before) counts for any name. Song actions → "Lyrics" → look it
  up again drops the song's text and every answer (`forget_lookups()`).
- `lyrics_latin` (migration 0004): the lyrics in Latin letters, per song and `method` -
  `default` (romanize.py's usual rules, settled once for the whole text, line by line,
  `utils/common/lyrics_latin.py`; `plain` / `synced` NULL when the text is Latin already or any
  line can't be read) and `uk-slavic` (Ukrainian lyrics only, `romanize.ukrainian_slavic()`).
  Worked out by `refresh_lyrics_latin()` right before each copy for the phone (~45 s the first
  time for ~5,600 songs, then only songs whose `made_from` - a hash of `LYRICS_LATIN_RULES_VERSION`,
  the text, `songs.language` and the artist's origin - no longer matches; raise the version when
  the rules change). Leina Radio gets them with the song's lyrics
  ([handoff](handoffs/lyrics-latin-for-musicdatabaseapp.md)). A merged song's rows go.
- `lyrics_offsets` (migration 0005): Leina Radio's lyrics timing per recording - (song,
  `recording_kind` `server` = a library file by `files.id` / `youtube` = a video id, `recording_id`)
  → `offset_ms` (+ = lines later), set against the synced lines of `synced_hash`
  (`musicdatabase_core/lyrics_timing.synced_hash()`: sha256 of the LRC text, line ends "\n", no
  trailing space) and served with `GET /lyrics/<id>` only while `lyrics.synced` still has that
  hash; the latest `set_at` wins. `waiting_lyrics_offsets`: the requests' rows until their song
  and lines are settled (a song request not settled yet, LRCLIB's lines still to fetch), at most
  `LYRICS_OFFSET_WAIT_DAYS`. Rules: `utils/database/lyrics_offsets.py`;
  [handoff](handoffs/lyrics-offsets-for-musicdatabaseapp.md). Both follow merges (the kept song's
  own offset wins) and go with a deleted song.
- Songs without words are `songs.language` = "zxx" (`LANGUAGE_INSTRUMENTAL`) or an
  instrumental version: never looked up. A source's `instrumental` answer is stored as a row with
  `instrumental` = 1 only when the owner confirms it (the end of "Lyrics").
- `applied_song_changes`: the replay cursor, as in files.db.

## `user.db` (one per user)

`Settings.users_dir/<username>/user.db`: a user's private data. The schema comes only from
`migrations/user/` (the SQLAlchemy models in `user_datatables.py` mirror it), and the password hash is kept outside it in
`account.json`. Why one file per user: [ADR-0004](decisions/0004-per-user-data.md).

```
playlists                         playlist_tracks
---------                         ---------------
id          PK (local to the file) playlist_id     PK, -> playlists.id
uid         UNIQUE (the sync id)  position         PK (0-based order; a song may repeat)
name        NOT NULL              song_id          music.db songs.id, NULL = not in MusicDatabase
owner       (the username)        title            NOT NULL
source, source_id, source_owner   artist, youtube_video_id, spotify_track_id, duration_s
created_at, updated_at  (Unix ms) youtube_removed  0/1 (video gone, the phone finds another)
                                  added            0/1 (added by hand to an imported playlist, migration 0011)
revision, deleted_at, song_ids_checked_to
excluded_source_tracks  JSON list of source ids the user removed (migration 0007), NULL = none

playlist_revision: one row, last_revision = the user's revision counter

tags (private)                    song_tags (private)
----                              ---------
id          PK                    id PK, song_id NOT NULL (music.db), tag_id -> tags.id
name        NOT NULL, unique      UNIQUE(song_id, tag_id)
            among live rows
kind        'marker' / 'mood'
uid, revision, created_at, updated_at, deleted_at, song_ids_checked_to   (moods' sync)
promoted_to, promoted_to_name, merged_into                              (deletion markers)
cover_sha256                      (also on playlists; the phone-picked cover, NULL = none)

mood_revision: one row, last_revision = the user's mood counter (separate from playlists')

global_mood_covers                global_mood_cover_revision: one row, its own counter
------------------
mood_id       PK (tag.db tags.id, may not exist there)
cover_sha256  NULL = removed (row kept for the phones)
revision, updated_at

folders                           folder_revision: one row, its own counter
-------
id PK, uid unique (1-64 [A-Za-z0-9-]), name, items (JSON refs, stored as the phone sent them)
revision, created_at, updated_at, deleted_at   (a deleted folder: no name/items, nothing archived)

listens  (plays, migration 0009)  listen_revision: one row, its own counter
-------
id PK, uid unique (1-64 [A-Za-z0-9-]), started_at (ms), listened_ms, duration_ms, title NOT NULL,
artist, album, song_id (music.db, as sent, never checked or remapped), youtube_video_id,
spotify_track_id, source, playlist_uid, playlist_name, mood_uid, global_mood_id, mood_name,
extra (JSON of unknown keys), revision    indexes: revision, started_at

saved_songs  (migration 0010)     saved_song_revision: one row, its own counter
-----------
id PK, uid unique (1-64 [A-Za-z0-9-]), list ('liked' / 'later' / newer), song_id (data's
song.song_id; follows merges, a deleted song's id stays), data (JSON, the item as sent),
revision, updated_at, deleted_at   (a deleted item: no data/list/song_id, nothing archived)

later_links  (migration 0010)     later_link_revision: one row, its own counter
-----------
id PK, uid unique, data (JSON, the link as sent), revision, updated_at, deleted_at
```

- Same shapes as the phone's own playlist tables and as `tag.db`'s tags. Living in `user.db`
  is what makes them private; `tag.db`'s tags are the global ones.
- Private tags with kind `'mood'` are the user's own moods (migration 0005, which rebuilt the
  table so names are unique only among live rows: `ux_tags_live_name ... WHERE deleted_at IS
  NULL`). They sync with the user's phones like playlists (`mood_sync.py`): `uid` / `revision` /
  `updated_at` / `deleted_at` / `song_ids_checked_to` mean the same, a deleted mood keeps its row
  without songs, `promoted_to` (tag.db id) + `promoted_to_name` mark one the owner moved into a
  global mood, `merged_into` (a uid) one renamed onto another mood's name.
- `song_id` is a plain integer across files, like `SongTag.song_id`. A track also keeps its
  title / artist / video id, so it survives its song being deleted. Merges and deletions reach it
  through the log above. Models: `src/utils/database/user_datatables.py`.
- `playlists.source` is `'folder'` (Users → "Create playlist from folder", `source_id` = the
  folder) or the phone's `'youtube'`, `'spotify'`, `'spotifyAlbum'` (`source_id` = the playlist /
  album id, `source_owner` = its author on YouTube/Spotify).
- Playlists sync with the user's phones (user migration 0004, `playlist_sync.py`): `uid` is the
  id every device uses, `revision` the user's counter at the playlist's last change from any
  writer, `updated_at` the changing device's clock (it decides conflicts), `deleted_at` set on a
  deleted playlist, which keeps its row without tracks. `song_ids_checked_to`: the shared
  music.db's last `song_id_changes` entry a server write was resolved against, cleared by the next
  replay. Rules: [runbooks/database.md](runbooks/database.md) → "Playlists on the phone".
- `cover_sha256` (user migration 0006) names a picture file in `Users/<name>/covers/`, never
  stored in the database; a deleted playlist or mood has none. `global_mood_covers` holds the
  user's private covers of global moods. Rules: [runbooks/database.md](runbooks/database.md) →
  "Covers on the phone".
- `excluded_source_tracks` (user migration 0007): the ids in an imported playlist's source
  (YouTube video ids, Spotify track ids) of tracks the user removed on a phone, so a re-import
  leaves them out. Written only by `playlist_sync.py`, whole list; NULL on a deleted playlist.
  Rules: [runbooks/database.md](runbooks/database.md) → "Playlists on the phone".

## Categories: the search vocabulary, not schema columns

The menu's search/filter UI is built on a category system (`song_categories`,
`search_only_categories`, `artist_categories` in `datatables.py`) that's a query-time concept
layered on top of these columns, not a schema feature. The category split has real gotchas (which
categories are valid for which entity, non-obvious result ordering) — see
[`agent-notes/database-search.md`](agent-notes/database-search.md) before adding a new searchable
field or category.

## Identifier & normalization policy

There's no canonicalized "identifier" beyond the SQLite `id` primary keys — songs and artists are
resolved by fuzzy string matching against `name`/`title`, not a stable external ID (no MusicBrainz
MBID stored, for instance). All comparison goes through the single centralized normalizer before
matching. See [`agent-notes/normalization-and-matching.md`](agent-notes/normalization-and-matching.md)
for how strings are canonicalized and compared, and why short strings need a stricter threshold.

Stored names are always Unicode NFC (`normalizer.composed()`): `@validates` on the models compose
every ORM write of the columns in `datatables.COMPOSED_FIELDS` (artists' name / origin / synonyms /
Latin form, songs' title / Latin form / album / genre, albums' title / Latin form). YouTube video
titles and macOS file names bring decomposed letters ("a" + U+0301 for "á") that look the same but
match nothing in MusicBrainz's search ("Abrásame" by Бумбокс had no album). Rows stored before the
validators are composed by Manage database → Clean names (`database_management.decomposed_names()`,
an artist name composed onto another artist's is held like any rename). Raw-SQL writes bypass the
validators. `files.db` paths are never composed: they must match the files on disk.
