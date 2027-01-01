# Import pipeline — the MusicBrainz cost path

**In this note:** the MusicBrainz cost path shared by
every importer via `utils/discoveries/import_engine.py`'s `run_import_batch()` (mp3-tag import
and YouTube-playlist import are both just metadata builders feeding the same engine now — see
youtube-search-matching.md for the YouTube-side builder): why MusicBrainz `check_spelling()`
dominates, the layered defenses (DB-first shortcut, disk-backed cache, process-wide rate limiter /
timeout / split retry in `musicbrainz_client`), why the fielded query gets only one timeout, the
`check_spelling()` return shape, the `MBStats` run summary, why ambiguous-artist and similar-song
matches are both queued (`_ImportBatch.artist_conflicts` / `deferred`) and asked about in two
end-of-batch passes — artists then songs — instead of interrupting the import per entry, and the
`Song.youtube_video_id` backfill an import can silently apply to an existing (not newly-added) row.
The "Spell check existing data" menu (`check_spelling_menu()`) batches its own artist/title
correction prompts the same way, with a `song.artist.id`-keyed dict to dedupe the shared-`Artist`-
object rename question.

Scope: `utils/discoveries/import_engine.py` (the shared artist/song resolution +
batch-conflict-review engine) and the `check_spelling()` path it (and the "Spell
check existing data" menu, and `music_brainz_fetcher`) depends on. This note is
about *why resolving artists/songs against MusicBrainz is slow and what's been
done about it*. The mechanics of resolving artists/songs against the local DB are
in `docs/agent-notes/database-search.md`; string normalization and the
fuzzy-match helpers are in `docs/agent-notes/normalization-and-matching.md`.

## Two source-specific builders, one shared engine

`resolve_artist()`, `resolve_song()`, `create_song_entry()`,
`find_similar_artist()`, `find_similar_song()` and the batch-conflict-review
loop all live in `import_engine.py`, behind one entry point:
`run_import_batch(metadata_list, pre_skipped=None, late_entries=None)`. It used to be that
`import_data_from_mp3_tags.py` owned all of this directly; it was split out so
`utils/youtube/import_from_playlist.py` ("Import data from YouTube playlist")
could reuse the exact same matching/dedup/conflict-review machinery instead of
forking it. If you're chasing `resolve_artist`/`resolve_song`/pending-conflict
logic and it's not in `import_data_from_mp3_tags.py` anymore, it's in
`import_engine.py` now.

Each source is now just a **metadata builder**: it turns its own input (mp3
files on disk, or a YouTube playlist's videos - see
`docs/agent-notes/youtube-search-matching.md` for that side) into a list of
metadata dicts (`artist_name`, `title` required; `album`, `year`, `language`,
`origin`, `youtube_video_id`, `_label` optional - `_label` is what shows up
in skip/timing messages instead of the default `"<artist> - <title>"`), then hands
that list to `run_import_batch()`. `run_import_batch()` itself doesn't know or
care which source it came from - a metadata dict missing `artist_name`/`title`
entirely is just skipped with reason `"Missing artist or title"`, which is how
an mp3 with no usable filename fallback and a YouTube title that failed to
split both end up handled by the same generic path rather than two different
skip mechanisms.

**`SongEntry` (`utils/common/song_entry.py`, since 2026-11-01).** The YouTube
import (`build_metadata_from_item()`), the mp3 tags (`read_file_metadata()`,
so also the cover import, `files.db` and folder playlists) and song requests
(`SongRequestCase.metadata()`) build a `SongEntry` instead of a plain dict: a
`dict` subclass with exactly those keys, so it goes everywhere the dict went
(`["key"]`, `.get()`, equal to a dict of the same keys), the keys also as
attributes (`entry.artist` = `"artist_name"`), plus what a dict lost -
`source`, `raw_text` (the whole video title / file name), `originals` (each
field before the cleanup), `parsed_by` (how artist and title were told apart,
before only in the `[Parse]` log line), `channel`, `file`, and `removed`:
what the cleanup cut, one `Removed(step, field, text)` per piece - the
sanitize steps in `sanitize.CUTTING_STEPS` (those that take a part out, not
the ones rewriting characters), found by diffing each step's before and after
(`cut_parts()`), so no step had to change. `entry.hints` (`hints_from()`)
reads them: a year ("(1991)", " - 2002", "Bál ⎮ 2017"), a remaster's year
kept apart ("(2015 Remastered)"), the work it is from ("(from “Chess”)",
"(Baby Driver Soundtrack)"), an official clip ("(Official Video)", "Clip
Officiel" - not a lyric video), a leading track number ("T03: ") and the
featured artists of the title. Shown in the import's trace (`[Parse]` for a
video, `[Read]` for a file at verbosity 2 - `describe_cuts()`), not used yet.
Owner's plan: read the text into one object at the first chance and keep
everything it knew. Measured on the catalog read as video titles (2026-11-01):
a cut year equals the stored year in 6 of 9 titles - the others
("PARACHUTE LIMIT … (1988, HQ)" stored as 2015) look like upload years
stored. The consumers read attributes, not keys: every function of
`import_engine.py` taking `metadata` (`run_import_batch()`, `resolve_artist()`
/ `resolve_song()`, `create_song_entry()`, every `LocalSongMatcher` method)
starts with `metadata = as_entry(metadata)` - the SongEntry itself, or one
made of a plain dict ("Add song", a test, an ad-hoc reading) - and so do the
folder playlists, `files.db`'s tag reading and the YouTube import's reviews;
a copy is `entry.copy_with(title=...)`, keeping the attributes. A missing key
reads as None, no `KeyError`. The YouTube reviews change the entries the
playlist gave (`_resolve_artist_synonyms()` turns its list's items into
entries in place, so the import's `id()` bookkeeping holds).

The entries stay in memory only (owner's choice, 2026-11-01: no table for
them) and are passed on as arguments to whatever needs them right after.
`run_import_batch()` returns an `ImportResult`: still the sorted list of the
songs it added (every caller and test treats it as one), plus `entries`,
song id -> the SongEntry the song came from, for every song the import added
*or found already there* - the exact match in `resolve_song()`, the "use the
existing song" answer, a song added in the review, an entry held back for a
similar artist (`_remember()`, the first entry of a song stays). `_remember()`
also sets the entry's own `song_id`, for every entry (two of one song too); it
stays None for one left out (no artist or title, ...), which is how a caller
recording its entries as done (`mark_song_added()`) tells them apart. Planned on
top (owner's plan; featured artists done - normalization note): Years
takes `songs` and `entries` - `fill_missing_years(songs, entries)` looks
only at those songs (with an album and no year), and a group no module found
a year for whose entries' titles all name one ("Legenda (1991)") goes to the
unsure-years review with the title as its source, ticked, never written
unasked; a module's year still wins, and without entries (the menu) nothing
changes. At the end of the mp3 / YouTube import and of "Resolve new requests"
(also after "Import a request package") a checkbox list asks what to fill in
for the import's songs, added or found - `fill_missing_for_import(result)`
in the `fill_missing_data` menu package: Albums, then Years
(`fill_missing_albums(songs, entries)`, `fill_missing_years(songs,
entries)`), each step asking its own questions; the request review gets it
as `resolve_new_requests(after_import=...)`, so `utils/ui` doesn't import
the menu. The questions belong to those steps, not to the cleanup. Not used for: the official clip (`music_video_youtube_id` - a
video the import reads only names the song, it goes to `youtube_video_id` /
additional videos), genres (later). A file whose tags
lacked artist or title is cleaned twice (tags, then the file name), so its
`removed` can hold pieces of a tag it no longer uses. Two traps while it is still a dict: `{**entry}`
and `.copy()` give a plain dict without the attributes - use `copy_with()` -
and it is never a `Song` - a transient `Song` given an existing artist
joins the session through `back_populates` and an autoflush inserts it.

A version only the file's name tells ("Davie504 - S L A P P (... Remix).mp3", tagged "S L A P P")
joins the tags' title in `read_file_metadata()`, so the import and the library index don't take the
remix for the plain song: only a bracket after that very title, and a sure version. Of the 26 files it
changed on 2027-01-01, 19 stayed with the version they were on. A file matched before isn't matched again.

A CD ripper's placeholder tags ("Nieznany wykonawca" - "Ścieżka 15", album
"Nieznany album (2018-09-10 12:31:53)"; `PLACEHOLDER_TAG_*` in `constants.py`)
count as missing in `mp3_utils.extract_mp3_metadata()`, so the file name is
read. Deliberately not a sanitize step: steps run for every source, and in a
video title or a request "Track 5" may really be the title. Reading the file
name replaces only the artist and title: the file's other tags (year, album,
language, origin) stay, and so does a usable artist or title when the name
has no "Artist - Title" to read.

A builder with its own questions about some entries (the YouTube importer's
missing-artist and artist/title-swap reviews) must not ask them before calling
`run_import_batch()` - the user would then wait through the whole slow loop
after answering. It holds those entries back and passes `late_entries`, a
callable returning `(extra_metadata_list, extra_skipped)`. The engine calls it
right after its main loop and processes the result like the main list, before
its own artist/song conflict reviews, so every prompt of the import comes in
one stretch at the end.

**`Song.youtube_video_id` backfill:** `create_song_entry()` sets
`Song.youtube_video_id` from `metadata.get("youtube_video_id")` whenever it's
present (a no-op for mp3-sourced metadata, which never sets that key). More
importantly, when an import matches an *existing* song instead of creating a
new one, `_backfill_youtube_link()` writes that video id onto the existing
`Song` row if it doesn't already have one - both at the immediate
exact-title-match shortcut in `resolve_song()` and in the end-of-batch
"do you want to use the existing song?" review when the user says yes. This
means a YouTube playlist import can silently mutate rows it doesn't "add" at
all; if you're debugging why an old song suddenly has a `youtube_video_id` it
never had before, this is why.

## The bottleneck

Importing tags is almost entirely bottlenecked on the MusicBrainz web service,
not on any local work. A profile of a live import found the process spending
~100% of wall-clock time either in `time.sleep()` (rate-limit backoff) or blocked
reading the HTTP socket to `musicbrainz.org`; CPU use was effectively zero. Local
metadata extraction (mutagen) and the SQLite lookups are negligible by
comparison.

Each *new* artist and each *new* song triggers a `check_spelling()` call, and
each call can make up to two HTTP requests (a precise fielded query, then a broad
unfielded keyword query if the first returns nothing). MusicBrainz throttles
anonymous clients to roughly 1 request/second and answers 503 above that.

## Layered defenses (outermost first)

1. **DB-first shortcut** — `resolve_artist()` / `find_similar_song()` only call
   `check_spelling()` when the local database has no good match. This is the
   oldest optimization and still the highest-value one: most files in a re-import
   never touch the network. `resolve_artist()`'s local-match half (exact, then fuzzy
   against length-similar candidates) is factored out as `find_matching_artist()` /
   `_match_artist_locally()` - the latter also returns whether *any* local
   candidate existed at all (not just whether one passed the similarity bar),
   which is what `resolve_artist()` uses to decide whether a MusicBrainz
   fallback is even worth attempting. A similar name is taken silently only when it is spelt
   otherwise (`_spelt_alike()`: a typo per word, one letter missing, another cut into words, the same
   numbers); any other one (`artists_to_ask_about()`) is queued as an artist conflict, unattended a new
   artist: "Talk Talk" went to "Small Talk" (0.74), "M.I.A." to "Mia", dotted initials being
   another name than the word (`_initials_or_word()`; "REM" is "R.E.M.") - 2026-12-23. Measured on every
   file tag and request: only "Star Ocean OST" / "Star Ocean 3 OST" and "Farrell ''Rusty'' Draper"
   went from taken to asked. Before either, `same_name_artists()`: a name
   several artists go by (name, Latin form, transliteration, case aside, the name's own
   Latin forms counted - "Rondo" / "Рондо") is queued like a similar-artist conflict
   (`"same_name": True`) and asked after the batch with `prompts.choose()` (which one, or
   "A new artist"; unattended nothing is picked and its entries are left out). SQLite's
   `lower()` is ASCII-only, so it compares in Python, the rows narrowed by `length()`. `find_matching_artist()` is reused outside
   this module too, by the YouTube importer's artist/title swap detection - see
   `docs/agent-notes/youtube-search-matching.md`.
2. **Disk-backed cache** — `utils/common/spellcheck_cache.py`, persisted to
   `data/spellcheck_cache.json` (gitignored under `/data/`). Keyed by
   `(artist.strip().lower(), title.strip().lower())`, so a hit may come from
   another spelling of the input: `check_spelling()` hands it back rebased on the
   current input (`_cached_for_input()`) - a field that didn't take MusicBrainz's
   spelling (no match, or similarity below the threshold) is the input as asked
   now, never the earlier spelling, or "ABBA" after "Abba" looked like a
   correction. Stores **no-match results
   too** — those are the slowest to produce (they run both queries and eat any
   backoff), so not caching them would leave the worst case uncached. Atomic
   write (tmp + `os.replace`), autosave every 20 new entries, explicit
   `spellcheck_cache.save()` flush at the end of an import. Delete the file to
   force fresh lookups. This supersedes the two older in-memory dicts
   (`_SPELL_CHECK_CACHE` in the import module, `_MENU_SPELLCHECK_CACHE` in the
   spell-check menu) — they still exist and do no harm, but the disk cache is now
   the real one and it survives across runs and across the two call sites.
3. **Shared HTTP client** — `utils/common/musicbrainz_client.mb_get()`. One
   module-level `requests.Session` (so the `User-Agent` and connection pool are
   shared), a **process-wide** rate limiter (`threading.Lock` + last-request
   timestamp, `MUSICBRAINZ_API_MIN_INTERVAL` = 1.1s — just above 1/s to stay off
   the 503 threshold), and a hard `(connect, read)` timeout
   (`MUSICBRAINZ_API_TIMEOUT` = `(5, 12)`) so a stalled response can never hang an
   import forever (the old code passed no `timeout=` at all). All MusicBrainz
   traffic should route through this — a second call site doing its own
   `requests.get` would defeat the global rate limit.

   `music_brainz_fetcher.py` still calls `musicbrainzngs` (it reshapes the XML answers its parsers
   and fixtures expect: `recording-list`, `secondary-type-list`, join strings between credits), but
   only for that: its private `musicbrainz._safe_read` is replaced at import by
   `_read_through_mb_get()`, so its requests share this session, rate limit, timeout, retries and
   `MBStats`, and its own limiter is off (2026-12-23). Its own reader tried a 503 eight times with
   growing pauses, 56 s for each song that failed, unseen in the stats. Updating the
   `musicbrainzngs` pin: check `_safe_read(opener, req, body)` is still what `_mb_request()` calls.
   `get_album_name()` searches as given first (5 hits,
   then 25) and tries `check_spelling()`'s corrected names only when that finds
   nothing; until 2026-10-28 every hit was searched again after a spell check
   (≥3 requests per album found, at ~1 request/s).
4. **Split retry policy** in `mb_get()` — 429/503 get up to `MUSICBRAINZ_BUSY_TRIES` (6) tries, each
   after the answer's `Retry-After` (1 s in practice; without one `MUSICBRAINZ_BUSY_BACKOFF` * try):
   MusicBrainz's 503 "currently busy" is its own load, not our rate - 65% of 1,527 requests on
   2026-12-23, also of single ones 3 s apart - so two tries 5 s apart lost ~42% of the lookups.
   A cache of the answers would save little: 44 of 316 were repeats while songs were added and their
   albums and years looked up (1,046 requests for 390 questions, 2026-12-27; genres not measured).
   Plain connection/timeout errors (`RequestException` that isn't an `HTTPError`) get *one* quick
   retry after 2s (`network_tries`): each may cost the whole timeout.

A track added from MusicBrainz's own tracklist (`SongEntry.title_checked`, set by
`album_tracks.new_song_entry()`) has no spelling looked up for its title: that cost 6-7 s a track,
47 min on 2026-12-23. An artist the database lacks is still looked up.

## Why the fielded primary query gets only one timeout

`check_spelling()`'s `perform_search()` runs the precise query
(`recording:<fuzzy title> AND artist:<fuzzy artist>`) with `network_tries=1`, then
falls through to the broad keyword query (`<artist> <title>`). Under load the fielded query is the
first thing MusicBrainz drops - it times out or resets - while the cheap keyword query still
succeeds, and burning two full read-timeouts on it was the single biggest contributor to
multi-second per-file times. A 503 comes back at once, so it is tried again like any other.

The fallback query itself is toggleable via
`MUSICBRAINZ_SPELLCHECK_USE_FALLBACK` (default `True`). It roughly doubles the
request count for every miss; turn it off to trade recall for speed on large
imports.

## `check_spelling()` return shape

`check_spelling(artist, title)` always returns a dict with `corrected_artist` /
`corrected_title` **present**: on a MusicBrainz hit they hold the corrected
values (plus `_norm` variants, scores, `"found": True`); on no match they echo
the unchanged inputs with `"found": False`. `"found": None` = MusicBrainz didn't answer, nothing
is cached: also when the precise query failed and the keyword one found only another song
("Neverne bebe - Da Bog da lažem" had Oliver Mandić's "Neverne Bebe" cached for good, 2026-12-26).

MusicBrainz's artist is taken only when its title resembles ours too
(`_takes_mb_artist()`): a near-identical name on another title is another artist
("Gnarls Barkley - Crazy" found "Charles Barkley Is Crazy" by Gnarls Oakley, score
100, artist similarity 0.89). `_cached_for_input()` applies the rule again, because
`spellcheck_cache.json` still holds older entries with such an artist: read
corrections through `check_spelling()`, never `corrected_artist` from the file.

Of several hits the one titled exactly as typed (case aside) wins over the first ("Amarena" was made
"Amareną", a live recording's typo; 2026-12-30). Cached answers carry `exact_title_first`; an older one that
changes the title counts as a miss once (`_changed_unasked()`: 2,551 of 41,497 entries, each asked again only
when it's next looked up), so nothing has to be deleted from the file.

Callers still branch on `spell_check_result.get("found")` for **semantics** — an
unchanged echo is not a real correction. `find_similar_artist()` returns `[]` on
the not-found path; `find_similar_song()` returns `None` (same guard,
caller-appropriate sentinel per return type).

Historically the no-match path returned a different stub shape *without* the
`corrected_*` keys, which repeatedly caused `KeyError` crashes (the
artist-matching lookup on `corrected_artist`, the song-matching lookup on
`corrected_title`, the spell-check menu on both). The shape was unified when the
disk-backed cache landed — but keep new call sites shape-agnostic anyway
(`.get()` with a guard on `found`), since the disk cache stores the no-match
answers too and a cache hit reproduces whatever shape was stored.

## Ambiguous artist/song matches are asked about after the batch, not inline

Neither `find_similar_artist()` (formerly `check_artist_spelling()`, now
returns a `list[Artist]` instead of asking per-candidate) nor `find_similar_song()`
(formerly `does_similar_song_exists()`) prompts the user — both are pure lookups.
All the "do you want to use the one already in the database?" questions are
asked in two batches at the very end of `run_import_batch()` (see above -
shared by every import source), after every entry in `metadata_list` has been
processed, instead of interrupting the import per entry. This runs before the
function returns — i.e. before the caller's own "Do you want to do something
with these songs?" prompt in
`enter_database/manage_database/fetch_database_data/__init__.py`.

**Artist conflicts (asked first):** an entry that knows its artist's row
(`SongEntry.artist_id`: an album's tracks, an answer naming the artist; `NEW_ARTIST` = another artist of
that name) gets it without a question. Case alone is no question: of 1,240 requested names 39 differ from the
stored one in case only and 38 are the same artist (the other: "SCANDAL"), so `requests list` shows the artists instead. Else `resolve_artist()` takes a
`pending_conflicts` list. When its local-candidate search and its
`find_similar_artist()` fallback both miss but the corrected spelling turns up
one or more DB matches, it appends
`{"metadata", "normalized_name", "candidate_artists"}` to that list, stores the
sentinel `_PENDING_ARTIST` in `artist_cache[normalized_name]`, and returns
`(None, is_pending=True)`. `_ImportBatch.process()`, the main loop, records the
entry in `deferred` and goes on — no song resolution happens for it
yet. Because the pending state is cached, a second entry with the *same* artist
name hits the cache-hit branch in `resolve_artist()` and also returns pending
immediately, without re-querying MusicBrainz or queueing a duplicate conflict —
one artist name produces exactly one question, however many of its songs are in
the batch.

After the main loop, `_ImportBatch.review_artists()` walks `artist_conflicts`
once, asking about each `candidate_artists` entry in order (first confirmed
wins; none confirmed creates a new artist) and writes the resolved `Artist`
back into `artist_cache[normalized_name]`. `add_deferred()` then replays `deferred`
through `resolve_artist()` (now an instant cache hit) and `resolve_song()` —
which may itself queue a similar-song conflict, same as any other entry.

**Song conflicts (asked second, so they include ones surfaced by the artist
replay above):** `resolve_song()` takes its own `pending_conflicts` list; on a
`find_similar_song()` hit it appends `{"metadata", "artist_obj",
"existing_song"}` and returns `(None, is_pending=True)` instead of asking `Do
you wish to use the song already in the database?` right there. Resolved the
same way — one final pass over the queue, `review_songs()`.

A song found by its names is asked about too when it may be another recording (`another_recording()`,
fact `maybe_another_recording`): its nearest known length is far from the entry's (`lengths_far_apart()`), or the names
were typed for a song to add (`SongEntry.typed`) and it has another video. Nobody to ask: kept apart, a rule taking similar
songs included (`hold=`), unless the rule names the fact.

The point throughout is purely UX: a batch with several ambiguous artists or
near-duplicate songs used to stop the import for input over and over; now it
runs to completion unattended and both kinds of review happen as two batches at
the end, artists before songs (since a song's dedup check needs its artist
resolved first).

## New joined artists are offered for splitting at the end of the batch

`run_import_batch()` snapshots `max(Artist.id)` up front and, after the artist and song reviews,
hands every artist the batch *created* to `review_artist_splits()` (see `docs/data-model.md` and
`utils/database/artist_splitting.py`) — so "A feat. B" arriving from mp3 tags or a playlist title
becomes A + guest B in the same sitting. Only new artists: an artist that already existed was
matched as a whole name, which is the "it's already one artist in the DB" signal. Splitting isn't
done inline because the review has to be one batch, and the resolve/dedup machinery above works on
whole names. One exception: a joined credit that is only a *synonym* of one of its parts, every part an artist here
by that very name ("Fisz & Emade & Tworzywo Sztuczne", Fisz's synonym), is made a new artist and so offered
(`artist_splitting.artist_of_joined_synonym()`); a song Fisz already has is still found. "Nick Cave & The Bad Seeds"
and a duo that is an artist's other name stay the artist's. The id snapshot is the hook — no flag is threaded through `resolve_artist()`.

## The "Spell check existing data" menu batches the same way

`check_spelling_menu()` (`manage_database/__init__.py`) runs the same
`check_spelling()` calls over every song already in the DB (not just an
import), auto-applies a correction when `should_auto_confirm()` matches one of
`AUTO_CONFIRM_RULES`, and otherwise used to ask `Do you wish to correct this
artist name?` / `...song title?` inline, per song. It now queues those instead
of asking, and reviews them in one batch after every song has been checked -
same reasoning and same shape as the import path above.

Only a change worth asking is queued (`text_utils.spelling_change_worth_asking()`, 2026-12-02: one
run proposed ~40 changes, none right): never case only, never one losing a letter with diacritics
or of another alphabet ("Đurđevdan" -> "Durdevdan", "Кино" -> "Kino") or a punctuation mark ("Hyc o
podłogę!"), never one adding a bracket ("... (Nancy Sinatra)") or dropping / adding a word ("I
Found U" -> "Found U", "VILLAIN" -> "Villain Da"), and a different word only from
`SPELL_CHECK_PROPOSAL_MIN_SIMILARITY` of the normalized names ("Voras" -> "Horas" isn't). Accents or
punctuation added to the same normalized name stay proposals ("Eslabon Armado" -> "Eslabón Armado",
"Alex C" -> "Alex C.", "Bavarija" -> "B'avarija"; also "Kastytis" -> "Kąstytis", for the owner to
turn down). Never one that only takes away the space after an initial ("Johnny B. Goode" -> "Johnny B.Goode",
back after every correction by hand; 2026-12-25). An artist rename onto another artist's name is always asked (a merge), case only too.
2026-12-03 also never: case changed with punctuation added ("WALCZ" -> "Walcz!"), the same words in
another order ("... coś się dzieje" -> "... coś dzieje się"), a word of `SPELL_CHECK_WORD_LISTS`
(the system's `/usr/share/dict/words`; missing = this check is off) changed into a non-word
("Starvation" -> "Starvartion"; two non-words "Feilds" -> "Fields" or two words still pass). A title
correction that fixes a word's letters is proposed without the punctuation / case it changes in the
other words (`spelling_correction_to_propose()`: "... nudno ale ... szcześliwi" -> "... nudno ale ...
szczęśliwi", not MusicBrainz's "nudno, ale"); artist names are taken as MusicBrainz has them.

Two queues, not one, because of a data-model difference from the import path:
`pending_title_corrections` is a plain list (`{"song", "old_title",
"new_title"}`, one entry per song - titles are never shared), but
`pending_artist_corrections` is a **dict keyed by `song.artist.id`**. `song.artist`
is a shared SQLAlchemy object: in the original per-song-inline code, confirming
one song's artist rename mutated `song.artist.name` immediately, so the *next*
song by that artist would already see `new_artist == song.artist.name` and
silently skip re-asking. Deferring the mutation to the end loses that
side-effect-driven dedup for free, so the dict does it explicitly - only the
first song to hit a given `artist.id` queues the question; every later song by
the same artist finds it already queued and does nothing. If two songs by the
same artist somehow produce two different corrected spellings, the first one
queued wins and the second is silently dropped rather than asked (matches how
`resolve_artist()`'s `pending_conflicts` in the import path takes "first
candidate confirmed" and ignores the rest).

Tagging a song `spellchecked` and `submit_global_database_session()` still
happen immediately per song, independent of whether its correction is later
confirmed - that tag means "already asked MusicBrainz about this song", not
"correction applied", so it must not wait on the deferred review or the next
menu run would burn another API call re-checking it.

## Observability

`MBStats` (in `musicbrainz_client.py`) is a plain class of counters:
`requests_made`, `cache_hits`, `cache_misses`, `http_429`, `http_503`,
`other_errors`, `total_wait_seconds`, `total_request_seconds`.
`run_import_batch()` calls `MBStats.reset()` at the start and prints
`MBStats.format_summary()` in the run summary. If an import is slow, that summary
tells you immediately whether it's cache misses (genuinely new data), 503s (rate
limit — is another client running?), or `other_errors` + high
`total_request_seconds` (MusicBrainz dropping connections).

The summary only gives totals. For *which* entry or step asked what, set
Settings → "Debug log" to 2 (only into the file) and read `debug.log`:
`utils/common/trace.py` logs each `[Phase]` of the YouTube playlist import with
its time and call counts (SQL, yt-dlp, YouTube API, MusicBrainz, spell-check
cache), every external call with its time (`[yt-dlp]`, `[YouTube API]`,
`[MusicBrainz]`), one `[Parse]` line per video and one `[Entry n/N]` line per
entry, and at 2 also the reasons (`[Artist]`, `[Song]`, `[Spell check]`, slow
`[SQL]`). Phases that ask the user include the waiting time. A new external call
in this path must be counted too: yt-dlp only via `run_ytdlp()`, a Data API
request via `trace.api_call()`.

## User-Agent

MusicBrainz wants a real application/version/contact. `constants.py` sets
`MUSICBRAINZ_API_USER_AGENT = "MusicDatabase/1.0 ( https://github.com/shian1000/LeinaMusicDatabase )"`
and `music_brainz_fetcher.py` mirrors it (both its `HEADERS` and its
`musicbrainzngs.set_useragent(...)` call). The contact is the project repo URL,
not a personal email — keep it that way if you touch it.
