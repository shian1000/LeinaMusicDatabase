# Artists and albums in the catalog

Scope: `src/utils/database/` modules for artist credits, album rows, tracklists and soundtracks.
The short index of every module is `AGENTS.md` → Module map.

## `soundtrack_albums.py`

`soundtrack_albums.py` — a soundtrack's album is "<work> OST" (`utils/common/soundtrack_names.py`
reads the work from a name): guesses for artist names like "Chrono Cross Music" (reviewed at the end
of Albums, `utils/ui/soundtrack_review.py`) and Manage database → "Resolve soundtrack album names"
(`albums.unify_album_titles()`, one row kept, the rest merged). The form with "OST" is the owner's
choice (2026-11-09), not the bare title: `get_known_album_year()` shares a year across artists by
that word in the album name, so don't drop it without moving that to `albums.type`.
Its works list (`soundtrack_works`, migration 0025, Manage database → "Soundtrack works",
`utils/ui/soundtrack_works_menu.py`): films, games, anime a song gets credited to with no "OST"
in the name ("Nana - Kuroi Namida" is Anna Tsuchiya's). A listed name is a work whole, however
short; one only read from "<work> OST" albums needs two words ("Rio OST" / "Rio Reiser").
`LocalSongMatcher.match_exact()` ends with `match_work()`: a work's entry (listed, of a two-word+
"<work> OST" album - `matching_works()` -, or ending in "OST") is the one song of its title, any
artist, whose album or artists name the work as whole words, outside a longer listed work's name
(`longer_works()`: "Persona 5 Strikers" isn't "Persona 5"; a "<work>: <subtitle>" or "<work>
Remastered" is; Leina Radio has the same rule) - so requests, folder playlists and
the library index find it; Albums' soundtrack guesses offer "<work> OST". A soundtrack the owner
confirms goes on the list (`list_album_work()`: ticked in "Resolve soundtrack album names", or
saved from Albums' soundtrack guesses; its other spellings as aliases). Seeded 2026-11-18 from
the catalog's OST albums by hand - real bands left out ("Beck", "AIR").

## `showcase.py`

`showcase.py` — `artists.showcase_hidden` (migration 0028, 1 = Leina Radio keeps the artist's
songs off Home's "Nowe w bazie" and Odkrywaj; public): only ever the owner's decision, per artist.
Manage database → "Find artists to keep off Leina Radio's showcase" (`utils/ui/showcase_review.py`,
the Run all step `showcase_artists`, a clean-up with **no** automation rule: unattended it marks
nothing and remembers no "no") lists the artists of songs whose title / Latin form holds a word
of the owner's `src/config/showcase_words.txt` (stems / word starts / whole words, masked
"f*ck" too), none ticked; the songs asked about are marked done in checks.db once answered (a
changed word list forgets them). Merges keep the flag (`merge_artist_synonyms()`); `divide_artist()`
and `apply_artist_split()` hand it to the parts (`inherit_showcase_flag()`), which the menus ask
about (`confirm_inherited_flags()`). [Handoff](../handoffs/showcase-hidden-for-musicdatabaseapp.md), the app's: MusicDatabaseApp
`docs/handoffs/musicdatabase-showcase-artists.md`.

## `artist_reassignment.py`

`artist_reassignment.py` — crediting a song to another artist row (`set_primary_artist()`)
instead of renaming the shared row, removing an artist left without songs (album rows go to its
heir, so album ids stay stable), and the swapped "Title - Artist" fixes; see `AGENTS.md` → Coding conventions.
Swapped songs across the whole catalog: Manage database → "Find songs with artist and title
swapped" (`artist_identity.find_swapped_in_catalog()`, `utils/ui/swapped_song_review.py`, also a
Run all step): a title that is another artist's name by an artist with no other song; exact name
keys only (fuzzy against every artist is too slow), unticked ones remembered on a yes
(checks.db). Most hits on the real catalog are one-song artists with a
title that happens to be a band's name - it only asks, never fixes unticked.
Artist rows nothing uses (no credit, no cover of them, no song on their albums - left by song
deletions, `set_primary_artist()` / Leina Radio's corrections that keep the old row, a "Keep" in
Change artist): Manage database → "Remove artists without songs"
(`artist_identity.find_songless_artists()` / `remove_songless_artist()`,
`utils/ui/songless_artist_review.py`, a Run all step after covers), deleted with their empty
albums (`albums.delete_empty_album()`), or merged into an artist with songs they look like
(`artists_look_same()`, unticked; "Pan" → "Span" is one such false look-alike) - or, a second
unticked row for each, deleted as a misspelling with its name not kept ("egenda"), kept ones
remembered in checks.db. `artists_look_same()` costs ~2 ms a pair, so a
scan against every artist gates it (`_may_reach()`, shared words) first.

## `song_artists.py`

`song_artists.py` — the only way to read/query a song's artists (primary `songs.artist_id` +
`additional_song_artists`, role `main`/`feat`): labels, search filters, YouTube credits, and
`reassign_additional_artist_links()` plus `merge_artist_synonyms()`, which every artist merge must
call (the latter keeps the deleted row's synonyms and name, otherwise lost with it, and its `showcase_hidden`). Any other
write of `artists.synonyms` goes through `set_artist_synonyms(artist, names)` (trims, drops
empties, repeats after `normalize()` and the artist's own name / Latin form; none = NULL) - the
artist editor's "synonyms" entry and Artist actions → "Add synonym" / "Remove synonym" use it.

## `album_tracks.py` - tracklists, incomplete albums

`album_tracks.py` — an album's whole tracklist (migration 0029, `albums.total_tracks`, public):
the `get_album_tracks()` discovery kind `TRACKLISTS` (MusicBrainz's first plain official
edition of the release group - of that first day's, the one in the script the songs are stored
in, `album_ids()`'s "script": KAZKA's "KARMA" came out in Latin and Cyrillic -, video discs left out; iTunes; MusicBrainz's answer carries each
recording's genres too, saved on the album's songs without one, `save_track_genres()`; MusicBrainz's
"[data track]" / "[silence]" / "[untitled]" / "[unknown]" are no tracks, `TRACKLIST_SPECIAL_TITLES`), checked by
`discoveries_manager.discover_album_tracks()`; `plan_album()` puts each track against the
artist's songs by `track_key()` (on the album / without a real album → put on it / on another
real album → left / missing → added through `run_import_batch()`; a stored cover also by its
"Title (Artist cover)", and a track to add is cleaned as sanitize's `tracklist` source, so its
cover / feat. credit leaves the title; songs added from MusicBrainz's tracklist
(`SPELL_CHECKED_TRACKLIST_MODULE`) are marked done for spell check; on an album whose stored songs are
all covers a track to add is offered as a cover of the one other artist with a song of its title,
`covered_artist_guess()` → `TrackPlan.covered`, shown in the list - Frank Watkinson's "More you tube
covers", 2026-12-19). Manage database → "Fetch
albums" and "Fill incomplete albums" (`utils/ui/album_tracks_review.py`; a Run all step after
"Resolve albums with several artists", in `LOOKUP_STEPS` but off for the timer by default
(`AUTOMATION_STEPS_OFF_BY_DEFAULT`) - it adds songs - and its one checkbox list's rule
`album_tracks` is off by default; the owner turned both on) - albums looked up are marked done in
checks.db; a tracklist holding none of the album's stored songs is another release and is never offered:
`discover_album_tracks(..., fits=album_tracks.tracklist_fits())` passes it over for the next candidate -
MusicBrainz's next release groups of that name, every artist's (the stored origin's first,
`_one_artists_groups()`), then the next module - else the album has no tracklist (owner, 2026-12-11:
every change of a fitting one is taken, rule `album_tracks` and the timer's step on; ~10 of 39 albums
filled with no stored song matching got wrong songs, 2026-12-04/05, Hey's from the Korean singer -
discovery-modules note); a compilation is never filled (`is_compilation()`: MusicBrainz's "Compilation"
secondary type sets `albums.type` over an earlier "album" - read through the fetcher's
`_secondary_types()`, since its JSON says "secondary-types" and musicbrainzngs
"secondary-type-list"; a song has one album, so its new songs would get the compilation for
good, 2026-12-08) - and one only its title gives away ("The Reader's Digest Favourites From The Classics",
typed Album, added 21 songs), with one song of it here at most, starts unticked and waits for the owner: fact
`may_be_compilation` (`text_utils.looks_like_compilation()`), which `prompts.tick_items(hold=)` keeps from every
rule not naming it; a title alone never refuses an album ("Mellow Gold"; 2026-12-25) -, "Fetch albums" only warns (one whose changes nobody ticked waits in the pending questions, asked again by the step
once answered "again" there). `mdcli album fill <id>` does the same for one album (`fill_albums()`). Tracks added
to an album that has a row are its artist's (`SongEntry.artist_id`), without "Which artist is ...?". `inbox_album_requests.py` reads
Leina Radio's `album_requests` (a "[album]" line of a song list file): never decided by the
automatic pass, the review asks them before the songs to add (fetch / correct / reject / skip),
a rejection goes to music.db's public `rejected_album_requests`
([handoff](../handoffs/album-requests-for-musicdatabaseapp.md)); MDW's `vetting.py` knows the
table and its source (`ALBUM_REQUEST_SOURCES`).

## `albums.py`

`albums.py` owns `albums` / `album_covers` and keeps `songs.album_id` in step with the
`songs.album` text through a `before_flush` listener on the music session factory. Change the
text and the row follows; never set `album_id` by hand. The same listener moves an album's year
when the song it came from gets another year (not on compilations / soundtracks / live albums),
and a MusicBrainz tracklist's first-release-date overrides it - `docs/data-model.md`. Raw-SQL artist merges bypass the listener,
so every artist merge must also call `reassign_artist_albums()`. `merge_albums()` renames /
deletes cover files only once its session commits (`after_commit`), so a rollback leaves them. The listener only relinks the
songs being flushed: when a song leaves a title it shared with another artist, the songs left
behind keep `album_id` NULL until someone calls `link_songs()` on them (`artist_reassignment`'s
`_link_album_title()` does). Titles several main artists
share stay NULL for Manage database → "Resolve albums with several artists"
(`utils/ui/album_resolution_review.py`), which first offers to merge one artist spelt twice and
to fix swapped artist/title songs (`artist_identity.py`), the usual reason a title looks shared. The exception: a soundtrack's song newly credited to its
performer stays on the album, which becomes a various artists' one (`_keeps_current_album()`,
"GTA 2 OST", 2026-12-22). A song just looked up gets a row of its artist's own when MusicBrainz has the album as
that artist's and the title put it on an artist-less row or on none (`give_own_album()`: R.E.M.'s "Green",
2026-12-25) - also when only Spotify knows it as an album or EP (its album id; Coldplay's "Ghost Stories" beside Gary
Numan's) or MusicBrainz has it as a single titled as the song (INNA's "UP", 2026-12-27), but then never off a row it is on, nor by a compilation's or soundtrack's title - not from the row of that very release group, nor from songs sharing an artist with it; the artist's
own row wins over an artist-less one for later songs too. Rules, the "Singles" one-song albums, stable ids:
`docs/data-model.md`.

## `artist_splitting.py`

`artist_splitting.py` —
splitting a joined name ("A feat. B", "A x B") into separate artists, always behind the
`review_artist_splits()` batch review (Manage database → "Split joined artist names", and at the
end of every `run_import_batch()` for the artists it created); rejected names are marked done
in checks.db (by artist id). A part is an existing artist by exactly its name, synonym or Latin form; by a longer
name ("Jala" = "Jala Brat") only when that artist shares a song with another part - "Wings" became "Wings of
Desire" (2026-12-25). "X & the Y" / "X, The Y" is proposed only when both are artists already ("John
Legend & The Roots", not "The Mamas & the Papas"), and "Jack & Jack" is one name wherever a credit is
read (`_split_names()`). A new joined credit that is one part's synonym: `artist_of_joined_synonym()`, [import-pipeline.md](import-pipeline.md). Schema and split rules: `docs/data-model.md`.
