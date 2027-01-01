# AGENTS.md

Single source of truth for AI agents working in this repo. Persistent knowledge lives in exactly
two places: **this file** (curated, always-read, edited in place — never a dated changelog) and
**`docs/agent-notes/<topic>.md`** (deeper per-subsystem rationale). The `finalize-change` skill
maintains both. Every session loads this file whole, so detail goes into the notes: keep it under
55 KB and the Module map at four lines per entry.

Durable content that used to sprawl across root-level session reports (`OPTIMIZATION_*.md`,
`PERFORMANCE_*.md`, `LOCAL_DB_OPTIMIZATION.md`, `REFACTORING_NOTES.md`, `METADATA_FALLBACK*.md`,
`NORMALIZATION_GUIDE.md`) has been folded into these two places. Those reports were deleted in
2026-08 — see `git log` / `git show` if you ever need the originals. Don't recreate that pattern.

## Project

- Purpose: manage and enrich a local music database from local files and external metadata sources.
- Primary implementation: Python, SQLite via SQLAlchemy, an interactive terminal menu UI. Not a
  server — `main.py` is a desktop app the user runs and clicks through.
- A mobile client exists: MusicDatabaseApp (separate Flutter repo, `../MusicDatabaseApp`). It
  downloads `music.db` / `tag.db` / `files.db` from the sharing server and reads them directly, may work out
  missing data (so far: YouTube links) with its own simplified logic kept only on the phone, and
  will later submit phone-found data here for review (not designed yet) —
  [ADR-0003](docs/decisions/0003-phone-client-fills-gaps.md). MusicDatabase's values always win.
  Keep SQL and matching/domain logic in `src/utils/*`, not in the `src/menu/` handlers, so a
  future review intake can reuse it.

## Read order

1. This file.
2. `.agents/local.md` if it exists — gitignored, machine-specific facts and per-developer
   workflow permissions (template: `.agents/local.example.md`).
3. For unfamiliar territory: [`docs/index.md`](docs/index.md) → [`docs/systems/index.md`](docs/systems/index.md)
   to find which subsystem owns the area, then [`docs/architecture.md`](docs/architecture.md) /
   [`docs/data-model.md`](docs/data-model.md) if you need layout or schema.
4. The `docs/agent-notes/` topic note(s) for that subsystem — index at the bottom of this file.
5. Verify behaviour in the source before editing. The codebase is ~38k lines (`src/`); read the actual
   function rather than trusting a summary.

## Sources of truth

1. Source code. There is no migration tool yet — the SQLAlchemy models are authoritative for
   schema: `src/utils/database/datatables.py` for `music.db`, `src/utils/database/tag_db_manager.py`
   for `tag.db`.
2. Tests and `requirements.txt` (pinned).
3. This file.
4. `docs/agent-notes/`.
5. Plans and conversation notes.

When this file disagrees with the code, trust the code and fix this file.

## Standard commands

- Bootstrap: `python3 -m venv venv` (Python ≥ 3.13; README.md → Requirements for older systems) →
  `source venv/bin/activate` → `pip install -r requirements.txt`. The first `python main.py`
  without databases asks to download the public catalog or start empty
  (`utils/database/first_run.py`; runbook → "First start without databases").
- Run the app: `python main.py`
- The automation by hand (the phone's requests, Run all's clean-ups and lookups, the copy for
  the phone, the GitHub publish - each only when Settings → "Automation" makes it due):
  `venv/bin/python auto_resolve_requests.py`
  (normally the `musicdatabase-inbox` timer runs it; it does nothing while the app is open)
- Test tools (pytest): `pip install -r requirements-dev.txt` — kept out of `requirements.txt`,
  which lists only what the app itself needs (every package pinned, the transitive ones too; a
  package nothing imports any more goes, with the pins only it needed - check in a throwaway venv)
- Focused tests: `venv/bin/python -m pytest tests/test_<area>.py`
- Full suite: `venv/bin/python -m pytest` — ~5,000 tests, about 6 minutes, mocked apart from `tests/contract/` (see Testing & verification)
- Manual diagnostic/timing scripts: `python tests/manual/<script>.py` (excluded from pytest
  collection; they work on temporary copies of the databases - `tests/manual/_sandbox.py`)
- Before any out-of-band DB write: `python tools/db_inspect.py` — its first line says whether the
  app is using the databases, from the app lock (see Database safety)
- Agent / script commands instead of the menus: `./mdcli.sh <group> <action>` (below)

Use the venv and the pinned versions. Don't install globally or bump dependencies unless the task
requires it. The project is GPLv3 (`LICENSE`, user's choice 2026-10-21, same as the phone app): a new
dependency must be GPL-compatible (MIT, BSD, Apache 2.0, LGPL, GPLv2-or-later, GPLv3 — not
GPLv2-only or proprietary).

## Agent command line (mdcli)

`mdcli.py` / `mdcli.sh` at the root, code in `src/agent_cli/` (a sibling of `src/menu/`, ADR-0001):
`run-all [--steps a,b] [--answers file]` (Manage database → "Run all clean-ups and lookups in order",
each step's questions logged),
Resolve new requests (`requests status|auto|list|answer <answers.json>|repoint <id> <song id>`), Pending questions
(`pending list|answer <answers.json>`), the song / artist
editor (`song show|find|set|artist|kind|cover|add-video|remove-video|trim|tracks|feat|add|merge|delete`, `artist
show|find|rename|set|delete|split`), one album's tracklist (`album fill`), a library file's song (`file show|set`), `share submit` and `share publish` (GitHub), answering in JSON
on stdout (messages on stderr; an answer's `case_id` is compared in NFC - a listed id may hold
decomposed Hangul). Use it rather than driving `main.py` in a pty. Reference, option keys and the answers
file: [`docs/runbooks/agent-cli.md`](docs/runbooks/agent-cli.md).
- Every command calls what the menu calls: the review's own choice lists
  (`inbox_request_review._choices()` / `_found_choices()` / `_correction_choices()` /
  `_song_request_choices()`) mapped to stable keys, then the same apply functions in the same
  order. A new menu answer needs its key in `agent_cli/request_review.py`, or `list` fails on it.
- Writing commands hold the app lock (`app_lock.wait_for_exclusive_lock()`): refused, exit 3, while the
  app is open; the automatic pass makes way between two steps, another mdcli / script is waited for
  5 min - `app_lock.busy_reason()` says who it is, as the timer's "Skipped" line does.
- Questions the menus ask on the way run inside `prompts.scripted(answers)`: unattended mode with
  the answers file's `followups` looked up first (by rule / `"<module>.<function>"` / a piece of
  the text, or of the `about` a yes/no question names its entry and song / artist by); `questionary` /
  `input()` called directly are answered from it or cancelled
  (`agent_cli/context.answered_prompts()`). Every question reached is in the output. A new prompt
  helper in `prompts.py` must consult `_given()` too, and a per-item question names its item
  (`about=` of `ask_yes_no()` / `choose()`: "What is this album?" with the album and its songs);
  unanswered in a loop of items, it skips that item and asks the next rather than stopping the list
  (`review_multi_artist_albums()`). `requests answer` and `song add` answer the
  import's artist-split list as the menu ticks it (`scripted(menu_defaults=("split_artists",))`),
  not with the automatic pass's nothing.
- An album is cleared with `song set <id> album --clear` or `-` in the song editor
  (`edit_db_entry(song, field, None)`; an album: text, row link, track / disc number); `merge_songs()` fills empty
  fields from the dropped song, so a merge never clears one.
- Never run it against the real databases from a test or a check: tests use temp copies
  (`tests/test_agent_cli.py`).

## Module map

What each module owns and the rules that are expensive to break. This is an index: at most four
lines per entry, no history, dates or examples. Everything else lives in the linked
`docs/agent-notes/` note - **read the module's section there before changing it** (`grep -n '^## '`
the note, then read that section, not the whole file).

**Shared modules** - [common-modules.md](docs/agent-notes/common-modules.md)

- `src/settings.py` - runtime paths and env-based config; the database folder override needs a restart.
- `src/config/constants.py` - every magic number, threshold and menu label, `SINGLES_ALBUM` (never
  write "Singles") and `PROJECT_ROOT` (base of every state file, never a bare relative path).
- `src/utils/database/` - sessions, models, `database_getter` search
  ([database-search.md](docs/agent-notes/database-search.md)), `backup.py`, `migrations.py`,
  `database_location.py` ([runbook](docs/runbooks/database.md)), `fetch_data_settings.py`.
- `src/utils/common/sanitize/` - the one place for cleaning names before they're stored
  ([ADR-0005](docs/decisions/0005-one-name-cleanup.md)). A new cleanup is a step here with a switch,
  safe for every name (measure on the catalog first). Keep an entry's `feat_artists` with its title.
- `normalizer.py` - the one `normalize()` / `compare()`, cached, so no side effects; `composed()` (NFC)
  and `fold_diacritics()`. Never write a second one.
- `text_utils.py` - similarity helpers, `check_spelling()`, clipboard. `script_utils.py` -
  `matching_key()` across alphabets. `romanize.py` - Latin forms to offer, never stored unasked.
- `title_patterns.py` - shared regex pieces (feat., brackets, pipes, year). `artist_credits.py` - who a
  name or title credits, text only.
- `song_entry.py` - `SongEntry`, one song as an import or request reads it: copy with `copy_with()`,
  never `{**entry}`; check `song_id` before recording an entry as added.
- `musicbrainz_client.py` - `mb_get()`, the only way to call MusicBrainz. `musicbrainz_artists.py`,
  `spellcheck_cache.py` - cached answers; an unanswered lookup is never cached.
- `selenium_sessions.py` - the one shared headless Chrome; close it in `finally`.
- `debug.py` / `trace.py` - diagnostics only: `flog()` for every new failure path, never a bare
  `except Exception: pass`. `decision_log.py` - the owner's answers, append-only.
- `src/utils/youtube/` - video matching, playlists, downloads
  ([youtube-search-matching.md](docs/agent-notes/youtube-search-matching.md)). Start yt-dlp only through
  `run_ytdlp()`; `video_playability()` None = check blocked, never treat it as dead.
- `src/utils/ui/menu_utils.py` - `search_and_pick_db_object()` for "search, then pick one row".
- `src/menu/` - the terminal menus. A renamed or new entry updates `help.py`, a new dependency its
  "Libraries" and the README. Import `menu.main_menu` before `menu.song_actions`; some submodules are
  shadowed by a function of the same name (use `importlib` in tests).
- `tests/` - catalogued in [`tests/README.md`](tests/README.md); `tests/manual/` scripts call
  `enter_sandbox()` first.

**Songs** - [catalog-songs.md](docs/agent-notes/catalog-songs.md) (`src/utils/database/`)

- `song_kinds.py` - `songs.kind` (full albums), written only by `set_song_kind()`. Every song matcher
  goes through `songs_for_entry()`: it keeps full albums, projects, covers and versions apart.
- `covers.py` / `versions.py` / `projects.py` - `covered_artist_id`, `version_kind`, `project_id`: rows
  of their own, titled without the credit or marker. A lookup writing a version's or cover's album /
  year goes through `lookup_fits_version()`. Versions: [ADR-0007](docs/decisions/0007-song-versions.md).
- `song_duplicates.py` - `merge_songs()`, the only way to fold a duplicate. A new song-deleting path
  offers `merge_instead_of_deleting()` and runs `reject_requests_before_deleting()`.
- `song_references.py` - keeps `songs.id` valid in the other files: merges call `record_song_merge()`,
  bulk deletes `record_song_deletions()`.
- `recording_tracklists.py` - the songs inside one recording (a compilation); its requests go through
  `recording_trims.py`'s steps. `link_missing_tracks()` runs at the end of every import.
- `additional_videos.py`, `video_durations.py`, `recording_trims.py` - a song's other videos (only for
  recognising it), video lengths (0 never stored), where a recording's music starts and ends.
- `files_index.py` - `files.db`, the music library's files matched to songs.

**Artists and albums** - [catalog-artists-albums.md](docs/agent-notes/catalog-artists-albums.md)

- `song_artists.py` - the only way to read or query a song's artists. Every artist merge calls
  `reassign_additional_artist_links()`, `merge_artist_synonyms()` and `reassign_artist_albums()`;
  synonyms are written with `set_artist_synonyms()`.
- `artist_reassignment.py` / `artist_identity.py` - `set_primary_artist()` credits one song elsewhere
  instead of renaming the shared row; swapped names; artists without songs.
- `artist_splitting.py` - joined names split into artists, always behind a review.
- `showcase.py` - `artists.showcase_hidden`, only ever the owner's decision.
- `albums.py` - `album_id` follows the `songs.album` text through a flush listener: never set it by
  hand. Album ids stay stable (merge, never renumber); link songs left behind with `link_songs()`.
- `album_tracks.py` - whole tracklists, "Fetch albums" / "Fill incomplete albums"; compilations are
  never filled, a tracklist with none of the album's songs is another release.
- `soundtrack_albums.py` - "<work> OST" album names and the list of soundtrack works.

**Names, languages, lyrics** - [catalog-names-languages.md](docs/agent-notes/catalog-names-languages.md)

- `latin_names.py`, `other_titles.py`, `transliterations.py` - more names of a song or artist, which
  search and matching count: use `artist_match_synonyms()` and `song_titles()`, not raw columns.
- `genres.py` - one spelling per genre: write only through `clean_genres()` / `set_song_genre()`.
- `languages.py` - ISO 639-3 codes ([ADR-0008](docs/decisions/0008-language-codes.md)) and
  `artists.origin`, both cleaned by the models' validators.
- `lyrics_store.py` - `lyrics.db`, **never public** (licence). A lyrics module that fails must raise:
  `[]` is remembered as "doesn't know the song".

**Requests from Leina Radio** - [phone-requests.md](docs/agent-notes/phone-requests.md)

- `inbox_requests.py` (dead links), `inbox_field_corrections.py`, `inbox_found_links.py`,
  `inbox_song_requests.py`, `inbox_album_requests.py` - each kind's reading, facts and decisions;
  `inbox_request_review.request_cases()` lists them all. An answer is saved only when the music session commits.
- `song_request_*.py` - what a song request means: `_readings` (artist and title), `_songs` (the song music.db
  may have), `_musicbrainz`, `_facts`, `_rejections`. The indexes they need come from one `RequestLookups`.
- `src/agent_cli/phone_review.py` - applies the owner's answers from MDB Portable (queue:
  `musicdatabase_core/request_review.py`), run by the timer; never call `process()` holding the lock.
- `inbox_auto.py` - the automatic pass, run by the `musicdatabase-inbox` timer, never while the app is
  open (`app_lock.py`). A phone's value lands only by review or a rule the owner made or left on.

**Serving the phones** - [sharing-and-sync.md](docs/agent-notes/sharing-and-sync.md)

- `sharing.py` / `sharing_server.py` - copy the databases and serve them over HTTPS. The port, file
  names, endpoints, JSON and permission names are the app's contract. Never bind to `0.0.0.0`; a new
  host name goes into `host_allowed()`. The service lives outside the repo: `~/system-docs/README.md`.
- `users.py`, `user_datatables.py`, `user_playlists.py`, `moods.py` - users' private `user.db` on the
  data drive (originals, never created on the system disk).
- `src/musicdatabase_core/` - login, sync, limits, shared with MusicDatabaseWired
  ([ADR-0006](docs/decisions/0006-lite-sharing-server.md)): standard library only, nothing from this
  program. What a request about a user's data does is in `user_data.py`, for both servers. Synced tables are written
  through `*_sync` or bump the revision (`mark_changed()`); a synced column bumps `NEWEST_SYNC_MIGRATION`.
- `wired/` - MusicDatabaseWired, a separate program and venv: imports only the core and packages the
  owner approved. A new request table, column or format needs a model in its `vetting.py`.
- `public_export.py`, `public_database.py`, `github_release.py` - the public copy, an allow-list: new
  data stays private until listed in `MUSIC_SPEC` / `TAG_SPEC` on purpose. `request_packages.py`,
  `leina_server.py`, `first_run.py` - hand-sent and fetched requests (never act as an account), the first start.

**Clean-ups, lookups, automation** - [clean-up-steps.md](docs/agent-notes/clean-up-steps.md)

- `done_checks.py` - `checks.db`: which step is done with which item, and the pending questions. A
  whole-catalog step reads `done_ids()`, calls `mark_done()` / `mark_nothing_to_ask()` and leaves questions with `later=`.
- "Run all" (`run_all_steps()`) - a new step goes into `RUN_ALL_STEPS`, `RUN_ALL_STEP_LABELS` and Help.
  The timer runs the working tree, uncommitted code included: an unfinished unattended step belongs in
  `AUTOMATION_STEPS_OFF_BY_DEFAULT`. Steps ask only through `prompts`, with `rule=` and `facts=`.
- `name_cleanup.py` / `clean_names.py` - sanitize steps run on the stored catalog; a new rule is a
  step, not another loop.

**Lookups and imports** - `src/utils/discoveries/`

- Fetchers, `discoveries_manager.py`, `discovery_settings.KINDS` -
  [discovery-modules.md](docs/agent-notes/discovery-modules.md). A new kind of lookup is a row in `KINDS`.
- `import_engine.py` - `run_import_batch()`, shared by all imports
  ([import-pipeline.md](docs/agent-notes/import-pipeline.md)). Its strict `find_existing_song()` and the
  looser, read-only `LocalSongMatcher` are not interchangeable.
- `folder_playlist.py`, `folder_youtube_playlist.py`, `file_fixes.py`, `mp3_covers.py` - files matched to
  songs: [folder-playlists.md](docs/agent-notes/folder-playlists.md).

## Architecture boundaries

- `src/menu/` drives workflow and presentation. Keep SQL and matching logic in `src/utils/*`, not
  in menu handlers — a future API (e.g. the intake for phone-submitted data) would call the same
  `src/utils/*` layer rather than repurposing `src/menu/`. Why this is a recorded decision, not
  just a convention: [ADR-0001](docs/decisions/0001-ui-independent-business-logic.md).
- The MusicDatabaseApp phone client reads the shared SQLite files directly, so `music.db`'s schema
  and stored values are an interface too: migrations touching `songs` / `artists` /
  `additional_song_artists`, or a change to what `youtube_video_id` may hold (especially
  `NO_VIDEO_SENTINEL`), need coordinating with the app. The same goes for `albums`: the app keys
  its cover cache on album ids, so they must stay stable (merge, never renumber). It also still
  reads `songs.album`, so that text column stays filled until the user says the app has moved to
  `album_id`. It also reads `bad_youtube_videos` (`song_id` NULL = bad for every song, else
  wrong for that song; `reason` codes from `constants.BAD_VIDEO_REASONS`, only shown there), and
  the Latin forms `songs.title_latin` / `artists.name_latin` / `albums.title_latin`, and
  `songs.music_video_youtube_id` (migration 0012: the official clip, a video id or NULL, only a
  link to open — never played, matched, put in playlists or in `bad_youtube_videos`), and
  `songs.genre` (migration 0013, its radio; keep one spelling per genre, see `genres.py`), and
  `songs.kind` (migration 0014: NULL = a song, `'full_album'` = a whole album in one recording,
  kept as a song row; only `song_kinds.set_song_kind()` writes it, and the app leaves full albums
  out of its radio), and `songs.project_id` / `projects` (migration 0019, shown "Project: Artist -
  Title"; [handoff](docs/handoffs/projects-for-musicdatabaseapp.md)), and `songs.covered_artist_id` / `covered_title` (migrations 0020-0021, shown "Artist - Title (Original cover)"; an artist may now have only covers; [handoff](docs/handoffs/cover-songs-for-musicdatabaseapp.md)), and `songs.cover_translated` (migration 0026, 1 = a translated cover; not in the public copy yet; [handoff](docs/handoffs/translated-covers-for-musicdatabaseapp.md)), and `songs.version_kind` / `version_label` / `version_of` (migration 0022: a live / remix / acoustic... version, a row of its own titled without the marker and shown "Title (Marker)"; [ADR-0007](docs/decisions/0007-song-versions.md), [handoff](docs/handoffs/song-versions-for-musicdatabaseapp.md)), and `songs.other_titles` (migration 0023: more titles to search a song by, ";"-separated; [handoff](docs/handoffs/other-titles-for-musicdatabaseapp.md)), and `rejected_song_requests` (migration 0015: songs the owner didn't want
  added, by the artist / title / YouTube video / Spotify track the request named), and
  `settled_song_requests` (migration 0024: the same as sent, plus the `songs.id` a request was
  found to be or was added as; [handoff](docs/handoffs/settled-song-requests-for-musicdatabaseapp.md)), and
  `youtube_video_durations` (migration 0017: a YouTube video's length by video id, joined on
  `songs.youtube_video_id`, for playlist lengths; `utils/database/video_durations.py`, which asks
  the Data API only about videos not stored yet), and `additional_youtube_videos` (migration 0018:
  more videos of a song, only for recognising a played video; `songs.youtube_video_id` wins), and
  `youtube_video_trims` (migration 0030: where a video's music starts and ends, by video; a library
  file's are files.db's `file_trims`; [handoff](docs/handoffs/recording-trims-for-musicdatabaseapp.md)), and
  `youtube_video_tracks` (migration 0031: which song starts when inside a video; a library file's are files.db's
  `file_tracks`; [handoff](docs/handoffs/recording-tracklists-for-musicdatabaseapp.md)). Matching keeps a track apart from the full album of the same name
  (`song_kinds.songs_for_entry()`, entries carry `duration_s`); candidates are reviewed in Manage
  database → "Find full albums".
  [ADR-0003](docs/decisions/0003-phone-client-fills-gaps.md).
- One implementation per cross-cutting concern: normalize/compare → `normalizer.py`; MusicBrainz
  HTTP → `musicbrainz_client.mb_get()`; headless browser → `selenium_sessions`; diagnostics →
  `debug.py`; messages for the user → `output.py`. Don't add a parallel local version of any of these.
- Constants and config load from `constants.py` / `settings.py`; don't scatter literals.
- SQL goes through SQLAlchemy and stays parameterized — never build a query by string-concatenating
  user input. SQLite's `lower()` is Python's on every connection (`datatables._unicode_lower`, an
  `Engine` connect listener): the built-in one changes only A-Z, so `func.lower(Artist.name) ==
  name.lower()` missed "Ørganek" and the import made a second one (2026-12-03). No index may use `lower()`.
- Sessions and commits: a function in `src/utils/` works in the session it's given (a `session=`
  parameter, defaulting to the global one) and never commits — it may `flush()` for an id. The
  entry point commits: a menu action calls `submit_global_database_session()` once the operation is
  done (never `session.commit()` on the global session — it skips the rollback and
  `apply_song_id_changes()`), `run_import_batch()` commits after each entry and answer, the server
  and timers in their own sessions. A lookup whose result gets attached to a row uses that row's
  session (`find_matching_artist(name, session)`): an object from another session can't be added.
  Documented exceptions that commit themselves: a step that writes a file outside the DB right
  after (`moods.promote_user_mood()`, `apply_global_mood_changes()`, `apply_song_id_changes()`),
  its own `files.db` / `user.db` session, and a long batch saving as it goes (cover import,
  inbox checks). Pick a tag session with `database_sessions.tag_session_for()`.

## Database safety

- Two SQLite DBs under `src/database/` (gitignored): `music.db` (catalog: `artists`, `songs`) and
  `tag.db` (`tags`, `song_tags` — a many-to-many onto songs). `music.db` also has
  `additional_song_artists` (extra artists of multi-artist songs; `songs.artist_id` stays the
  primary one) — see `song_artists.py` in the Module map — and `albums` / `album_covers`
  (migrations 0005–0008). Cover *images* are never stored in a DB file: they're in
  `<database_dir>/covers/`, which isn't backed up (the cover import regenerates them). Each
  user's private `user.db` is a third kind, on the data drive (`Settings.users_dir`), with its own migration
  track `migrations/user/` — see the `users.py` Module map entry. `files.db` (the music library
  index, `migrations/files/`, next to music.db) is a fourth, `lyrics.db` (songs' lyrics,
  `migrations/lyrics/`, never published) a fifth, `checks.db` (which step is done with which
  song, `migrations/checks/`, never shared; its song ids are never reused, so it isn't replayed)
  a sixth. Those files and tag.db point at
  `songs.id` with plain integers, so deleting or merging a song must go through the ORM (or log
  itself via `song_references.py`), and `songs.id` must never be set or reused by hand. `datatables.py` /
  `tag_db_manager.py` are the schema's source of truth for the *current* shape; schema history is
  tracked by the migration runner in `src/utils/database/migrations.py`. Full procedure (backups,
  restore, adding a migration): [`docs/runbooks/database.md`](docs/runbooks/database.md).
- Backups mostly happen automatically: `main.py` takes one at startup (once per calendar day) and
  another, unconditionally, immediately before applying any pending migration. Don't skip either
  when changing this code path — a schema change without a fresh backup right before it is exactly
  the failure mode this mechanism exists to remove. The daily one is the owner's to switch off
  (Settings → Start-up tasks, `STARTUP_BACKUP=off`); then every start warns once the newest backup
  is over 7 days old. The pre-migration one never is.
- Start-up (`utils/ui/startup_tasks.py`, called by `main.py`): switchable, one `.env` key each
  (`utils/common/startup_settings.py`, empty = on, `off` = skipped, read from the file at start):
  the daily backup, applying phones' global mood changes, the daily library index, the daily copy
  for phones, the daily yt-dlp offer, the start-up messages; the GitHub publish (once Settings →
  "Automation"'s interval is up) keeps its own
  switch in `public_database.py`'s state, shown on the same screen. With the backup off, "the day's
  first start" comes from `data/startup_state.json`. Never switchable: the app lock wait, the
  fresh-install database choice, migrations, the album and settled song request backfills after their migrations, applying song
  id changes, resuming the sharing setup — a new start-up step says which kind it is. Settings → Server → "Back up database now" also lets the
  user trigger `backup_databases()` on demand, for a snapshot right before something risky.
- `main.py` may be writing to `music.db` right now. Before any direct/out-of-band SQL write, check
  `python tools/db_inspect.py` (the app lock; "UNKNOWN" counts as running); prefer the app's own edit flow, or ask the user to pause it. A direct
  write has already been caught racing a live session mid-edit (title cleanup) and clobbering
  in-progress work. The automation timer can also start mid-write: a script that must write holds
  `app_lock.try_exclusive_lock()` for its whole run (None = the app or a pass is on - write
  nothing) and writes through the app's session (`open_and_set_global_database_sessions()` /
  `submit_global_database_session()`), so validators and listeners run.
- Add a schema change via a new file in `migrations/<db_name>/`, never by hand-editing a DB file or
  relying on `Base.metadata.create_all()` (which only creates missing tables — it never alters an
  existing one). See the runbook before adding one.

## Data and paths that are not fixtures

- `import/` — the user's real personal MP3 collection, used as the import staging folder. Don't
  move, rename, bulk-delete, or commit its contents.
- `data/` and `src/database/` — runtime/user data, not fixtures (both gitignored).

## Secrets

- `SMB_USERNAME` / `SMB_PASSWORD` load from `.env` (gitignored) into `src/settings.py`, passed to
  UPath as options for an `smb://` library (`file_management.library_index_path()`), never put into
  a URI, which ends up in messages and `debug.log`. Never hardcode, print, or log these.
- `YOUTUBE_API_KEY` (optional, `.env`) — a read-only YouTube Data API key for
  `videos_exist_via_api()`. Same rules. A googleapiclient `HttpError`'s text holds the
  request URL with `key=`; `debug._log()` passes everything through `redact_secrets()`, so
  `flog(f"... {exc}")` and crashes are safe in `debug.log` - not a `print()` of the error. The OAuth token in `.secrets/token.json` (playlists) is a
  separate credential and expires; without the key and a valid token the API check is skipped.
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`, `GENIUS_ACCESS_TOKEN`, `LASTFM_API_KEY` (optional,
  `.env`) — the API versions of those lookups and the Last.fm genre lookup, off by default (`DISCOVERY_MODULES_NEEDING_API_KEY`). Same rules.
- `GITHUB_DB_TOKEN` (`.env`) — fine-grained GitHub token, Contents: read and write on
  `GITHUB_DB_REPO` only, for the public database release. Same rules; GitHub errors are
  reported without it.
- `.secrets/leina-server/` - the rented server's address, our ssh key for it, its accepted key.
- `.secrets/client_secret.json` (Desktop-app OAuth client, Google Cloud project `<gcp-project>`
  since 2026-10-13) + `.secrets/token.json`, both `chmod 600`. `get_youtube_service()` discards a
  token issued to another client and logs in again in the browser; a refresh that fails for lack
  of network, or a login needed over ssh without a display (it would hang), raises
  `YouTubeLoginError` instead, which its callers report. An OAuth app left in "Testing"
  gets its refresh token revoked after 7 days (`invalid_grant`); deleting the project behind the
  client gives "Project … has been deleted" (403).

## Machine settings

- This machine's folders and network interface load from `.env` (gitignored) into
  `src/settings.py`, every key documented in `.env.example`: `MUSIC_LIBRARY_DIR` (the mp3
  collection), `SHARING_DIR` (the shared folder, which also holds `Users/`, `Inbox/` and
  `MoodChanges/`) + `SHARING_DRIVE_MOUNT` (the external drive it's on; empty = the system disk,
  where the folder only has to exist — `settings.sharing_dir_available()` is the one rule),
  `SHARING_LAN_INTERFACE`, `SHARING_VPN` (`tailscale`, empty = `off`, or a VPN interface of any
  provider) + `SHARING_ADDRESSES` (what else the server listens on), and the
  `REMOTE_*` keys read by `MusicDatabase-Remote.sh`. A missing key never falls back to someone's
  real path: the feature is skipped with a message naming the key, as for an unplugged drive
  (`settings.drive_unavailable_message()`; the drive-path `Settings` fields are then `None`).
- Settings → Server → "Folders and network" sets the folder and LAN keys in `.env`
  (`utils/common/env_file.py`: `MACHINE_KEYS`, `save_env_value()` keeps every other line), warning
  about a folder that isn't there, a mount point that isn't mounted or a sharing folder off the
  drive. `Settings` reads `.env` once at startup, so a change needs a restart.
- The sharing server's own paths are in its systemd unit (written by "Setup this PC for database
  sharing" from these settings), so changing `.env` reaches the server only after that setup is
  re-run. Gotcha: the unit is written from the `Settings` read at startup, while `listening_plan()`
  and the setup's checks read `.env` — they disagree until a restart. So every path that installs
  the unit checks `sharing_setup.restart_needed()` first, and `install_sharing_service()` itself
  refuses (`NoListenAddressError`) when the unit would have no address; the unit's
  `RestartPreventExitStatus=2` keeps a server that still exits with "No address to serve on" from
  restarting every 10 s.
- "Setup this PC for database sharing" first offers the step-by-step setup for a newcomer
  (`utils/ui/sharing_wizard.py`; validation, suggestions and the read-only checks in
  `utils/common/sharing_setup.py`, which "Folders and network" shares — `value_warning()`,
  `lan_interfaces()`): each key explained with REQUIRED / OPTIONAL, stopping at any step safe.
  Nothing happens without a yes (owner's rule): saving a value, creating the folder, the restart,
  the first copy, a user, the service, lingering — a "no" is listed under "Not done" in the
  summary; only reading and checking go unasked. It never recommends Tailscale (or any way of
  reaching the PC): it lists the addresses the server will listen on (`listening_plan()`). After a
  change it offers to restart the app in place (`os.execv`, `main.py --continue-sharing-setup` →
  straight into the checks). A new machine
  setting the server needs goes into its `SETTING_STEPS` too.

## Coding conventions

- Prefer small, focused changes in existing modules. Preserve the current CLI flow unless a
  redesign is explicitly requested.
- Reuse the shared helpers listed in the Module map rather than reintroducing local equivalents.
- Comments for non-obvious constraints, not line-by-line narration.
- `questionary` prompts (`confirm()`, `select()`, etc.) don't interpret raw ANSI color codes
  embedded in their `message`/`instruction` strings — it builds its own `(style_class, text)`
  tokens and renders them through prompt_toolkit's formatted-text machinery, so a literal
  `\033[93m...\033[0m` shows up as garbage instead of color. To highlight something in a prompt,
  `print()` a plain colored line above the `questionary` call instead (see `seek_nonsense_names()`
  in `clean_names.py` for the pattern). A `questionary.Choice` title can be coloured,
  though, given as prompt_toolkit `(style, text)` tokens: `utils/ui/song_colors.py` builds artist
  (cyan) / title (yellow) labels that way, the featured artists a title credits in the artist
  colour (`title_tokens()`, names from `artist_credits.feat_credits()`, "(feat. " / ")" plain),
  and turns them into ANSI (`as_ansi()`) or rich markup (`as_rich_markup()`) only for `print()` -
  don't hand-write the colours in markup. A `Choice(..., value=None)` returns its *title*, not
  None (questionary falls back to the title): a "Back" entry needs a sentinel value of its own.
- Output: a message for the user goes through `utils/common/output.py` - `say()` (plain, taken
  literally), `ok()` / `warn()` / `error()` (green / yellow / red), `show()` for a line of rich
  markup with every name in it escaped (`styled(text, style)` or `escape()`; an unescaped
  "Song [Live]" loses its "[Live]"), `review_header(title, *notes)` for the banner above a batch
  review, `console` for a rich table. A plain `print()` is fine too, and for a coloured line right
  above a `questionary` prompt use the ANSI constants there (`RED`, `YELLOW`, `RESET`, …) - never
  hand-written `\033[...` codes and never `from rich import print` (tests check both). The module
  is in `utils/common` because the import and the data layer still print progress (ADR-0001).
  Several files changed in one go: `utils/ui/file_batch.apply_to_files()` (one bad file doesn't
  stop the rest; each failure in `debug.log`).
- Every yes/no question goes through `utils/ui/prompts.ask_yes_no()` (a bare Enter means yes,
  everywhere — the owner's choice), never `questionary.confirm()` directly; a test checks that.
  A checkbox list of items goes through `prompts.tick_items(question, items, label, checked=)`
  (the ticked items back, None on cancel); a test fakes it by patching `questionary.checkbox` on
  the `questionary` module itself, not on the review module. Filling a value in by hand after a
  lookup found none ("copied to the clipboard, empty = skip") is `prompts.ask_typed()`, typing a value
  for each of several items in turn ("[3/12]", empty = skip, Ctrl+C = stop; `later=` keeps a question for
  each item nothing was typed for, the pending questions) is `prompts.type_each()`,
  and a pick from a list ending in "Back" is `prompts.choose()` (None for Back and for Esc / Ctrl+C alike).
- The app's own small JSON files (settings, start-up state, ignore lists) are read and written
  with `utils/common/json_file.read_json(path, default, what)` / `write_json(path, value,
  atomic=)` - a missing, broken or wrongly typed file reads as `default`; `atomic` for one read
  at every start. Not for `musicdatabase_core` (standard library only) or the inbox's
  `_load_json()`, which must refuse an unreadable file it's about to rewrite.
- If a change touches setup, entry points, commands, or architecture, update this file in place.
- In user-facing text (prints, menu labels, prompts, review notes) the mobile client is "Leina
  Radio", its name — never "the phone". Comments and docstrings may say phone. Permissions belong
  to a MusicDatabase user, not to a device. `tests/test_help_menu.py` checks the string literals of
  Help, the sharing wizard, `sharing_setup.py` and Settings for "phone(s)".
- `execute_menu_item()` builds its labels once: a label holding a count ("Resolve new requests
  (N)") needs `refresh=` (a function building the action map again), or it stays stale after the
  action - as Manage database's did.
- A loop that finds several things needing a yes/no decision (a near-duplicate, a spelling
  correction, a junk-looking field) should queue them and ask in one batch after the loop, not
  interrupt per item. Twelve places already do this: `run_import_batch()` (shared by every
  importer — mp3-tag and YouTube-playlist import both feed it, see below),
  `check_spelling_menu()`, `seek_nonsense_names()`, and `import_from_playlist.py`'s
  `_review_artist_title_swaps()` (flags a parsed title that matches an existing artist, then asks
  Add/Swap/Don't add — see `docs/agent-notes/youtube-search-matching.md`),
  `_review_missing_artists()` (same file; asks for the artist of every entry the parser left
  without one, e.g. a `"Release - Topic"` upload whose description credits nobody) — these two
  are held back and asked only after `run_import_batch()`'s slow main loop, through its
  `late_entries` callback, so the user isn't kept waiting for the import to start; do the same
  for any new pre-import question — and `review_artist_splits()`
  (`utils/ui/artist_split_review.py`, one checkbox list of joined artist names to split), and
  `fill_missing_years.py`'s `_review_unsure_years()` (one checkbox list of years a module flagged
  `needs_review`, e.g. YouTube upload dates, or an imported title named - `fill_missing_years(songs,
  entries)`; all ticked, the ticked ones saved - but a live version's year of a release that isn't
  live, held by `_collect()`, starts unticked and has no facts, so nothing unattended takes it), and `review_swapped_albums()`
  (`utils/ui/album_swap_review.py`, end of Fill missing data → Albums: songs whose album was found
  only with artist and title swapped, none ticked, see `docs/agent-notes/discovery-modules.md`), and
  `review_album_guesses()` (`utils/ui/album_guess_review.py`, same place: albums only a
  `needs_review` source knew - Google's panel - none ticked), and
  `review_soundtrack_guesses()` (`utils/ui/soundtrack_review.py`, same place: artist names that may
  be a game or film, none ticked), and `review_cover_albums()` (same file as the guesses: a
  cover's album not known to be the performer's, none ticked; these four Albums lists are one
  `tick_album_pairs()`, with no rule - unattended they save nothing), and
  `offer_album_resolution()` (`utils/ui/album_resolution_review.py`, end of `run_import_batch()`:
  the album titles its new songs share with other artists) — see
  `docs/agent-notes/import-pipeline.md` for the fullest write-up (dedup-by-shared-object gotcha
  included) and follow the same shape for a new one rather than inventing another. That's for
  candidates *discovered* by scanning; a bulk `song_actions` op invoked directly on an
  already-selected list (e.g. `swap_titles_and_artist_names()`) instead asks one upfront confirm for the
  whole batch, since there's nothing to discover — but still needs the same
  dedup-by-`song.artist.id` gotcha if it mutates the shared `Artist` row (first song to hit a given
  artist wins, later ones by the same artist are skipped with a message, not silently re-applied).
  An `Artist` row is shared by all its songs, so the song side never renames it: the song editor
  (`edit_entry_menu()` in `edit_songs.py`) and Song actions offer "artist" / "Change artist"
  (`utils/ui/artist_change.change_songs_artist()` → `artist_reassignment.set_primary_artist()`:
  the song is credited to another, found or new, artist; an artist left without songs can be
  merged into it or deleted), while the artist's name / origin / Latin form / synonyms are edited only from
  Artist actions → Edit (= Manual management → "Edit artist") (renaming onto an existing name offers a merge). Spell check and Clean names
  never rename an artist onto a name another artist already has (`artist_change.has_artist_twin()`):
  that rename is held and asked at the end with the same merge offer
  (`review_held_artist_renames()`); unattended no rule takes it - spell check leaves it in the
  pending questions without rule or facts (a "case only" rule took "Beck" -> "BECK", another
  artist, on every run of 2026-12-11..15, reported as done while nothing was saved). `edit_db_entry()` changes only `EDITABLE_SONG_FIELDS` /
  `EDITABLE_ARTIST_FIELDS` (anything else is reported, not "Updated"); the editor offers only those. "Swap title and artist
  names" (`swap_titles_and_artist_names()`, the single-song editor and Song actions share it)
  renames the artist row only when it has no other song, or when the user picks "for all its
  songs"; otherwise the song moves to an artist named like its old title
  (`artist_reassignment.move_swapped_song()`, also behind `artist_identity.fix_swapped_song()`).
  The editor's "additional artists" entry (`edit_additional_artists_menu()`) is the only UI for
  multi-artist credits so far.

## Testing & verification

- `python -m pytest` runs the full suite (config in `pyproject.toml`; pytest from `requirements-dev.txt`) — ~5,000 tests, about 6 minutes, all
  mocked, no real network calls, except `tests/contract/`, which starts real servers on 127.0.0.1 with throwaway data. `python -m pytest tests/<file>.py` for one file while iterating.
  See [`tests/README.md`](tests/README.md) for what each file covers.
- `tests/conftest.py` cuts every test off the real databases and `.env` (`database_dir` → a missing
  folder, `.env` → an empty temp one), so a test that forgets to patch a DB engine fails every time
  with "unable to open database file". It also sends `debug.log`, `youtube_link_cache.log` and the
  spell-check cache (written at exit) to that temp folder, and Settings → "Name cleanup"'s file
  (`sanitize_settings.CONFIG_PATH`), Settings → "Run all: steps"' (`run_all_settings.CONFIG_PATH`)
  and every discovery kind's config and stats file (`discovery_settings.KINDS`), Settings →
  "Automation"'s config, state and misses (`automation_settings.*_PATH`) and the decision log
  (`decision_log.LOG_PATH`), so tests run the defaults; a test that saves rules or intervals
  deletes the file again, or every later test runs them. Give it temp-file databases; never undo the isolation. A function taking the `.env`
  path defaults to `None` (resolved to `env_file.ENV_FILE` when it runs), never `= ENV_FILE`: a
  default bound at import would keep pointing at the real `.env`.
- The Selenium fetchers are tested through `tests/fake_browser.FakeBrowser` (pages as HTML by URL,
  a wait succeeds when its CSS selector matches, no Chrome and no timeouts) — use it for a new
  scraping test instead of mocking the driver by hand (`tests/test_scraping_fetchers.py`).
- Don't claim a check passed unless you ran it in this workspace.
- Prefer `mdcli` (Agent command line, above) to driving the menus. Driving `main.py` yourself (asked to run a review and watch it): it's a `questionary` TUI, so
  run it under a pty and pick each option by its text, never by a count of arrow presses - a
  list's length varies (the request review adds a suggestion line), and a fixed count rejected two
  requests on 2026-11-21 (undo: runbook → "Songs to add"). A yes/no prompt answers on its key, so
  "n" + Enter also answers the next one. Close the app afterwards: it blocks the automation timer.
- Ask before creating or changing regression tests unless the task explicitly requires it.
- If the user is mid-import or mid-spellcheck, don't start the full suite alongside it.
- If you rename or remove something a test covers, update that test (and its row in
  `tests/README.md`) in the same change. A test can silently stop being collected or start
  asserting against an API that no longer exists, and nothing else will catch it —
  `test_import_mp3.py` sat broken and undetected for ~3.5 months this way before being deleted.

## Performance notes

- Importing MP3 tags is bottlenecked on MusicBrainz network calls, not local work. Full picture:
  `docs/agent-notes/import-pipeline.md`.
- Both the import path and the spell-check menu try the local DB first, and only fall back to
  MusicBrainz when there's no good local match.
- `check_spelling()` results — including "no match" answers — are cached on disk
  (`spellcheck_cache.py` → `data/spellcheck_cache.json`), so a re-import only pays network cost
  for genuinely new `(artist, title)` pairs. Delete the file to force fresh lookups. A lookup
  MusicBrainz didn't answer (503/429 after the retries, a timeout) is never cached: it comes back
  with `found` None (`text_utils.spelling_lookup_failed()`), which callers treat as "nothing to
  correct" and keep out of their own per-run caches too - never as "not on MusicBrainz".
  `python -m utils.common.spellcheck_cache --forget-not-found` (from `src/`, app closed) drops the
  cached "no match" answers once (runbook → "Requests from the phone").
- MusicBrainz tunables (`MUSICBRAINZ_API_TIMEOUT`, `MUSICBRAINZ_API_MIN_INTERVAL`,
  `MUSICBRAINZ_SPELLCHECK_USE_FALLBACK`, `SPELLCHECK_CACHE_FILE`) live in `constants.py`. An
  import prints an `MBStats` summary (requests, cache hits/misses, 429/503 counts, time throttling
  vs. in requests) at the end.

## Tools

- Check `tools/README.md` before writing a new reusable script; extend an existing tool if it
  already owns that operation family rather than adding a near-duplicate.
- `tools/db_inspect.py` — read-only report of both DBs (row counts, applied migrations, whether
  `main.py` is running). Run it before any direct, out-of-band DB read/write instead of retyping
  an ad-hoc `sqlite3` one-liner.
- `tools/audit_wired_packages.py` - known vulnerabilities in `wired/`'s packages; run it before installing a server.
- Don't create a tool for a one-line command — see `tools/README.md`'s own header for the bar.

## Git policy

- Preserve unrelated working-tree changes. Don't discard, rewrite, or overwrite the user's changes.
- Keep generated files and local DBs out of version control.
- Don't commit, push, or tag unless explicitly asked. Prefer small, single-purpose commits.
- The repo is public on GitHub. Nothing committed may carry this machine's or a user's private
  data — the Tailscale or LAN address, local paths (`/home/…`, `/media/…`), drive or host names,
  account names, the home Wi-Fi's name: write `<tailscale-ip>`, "the data drive", "the owner's
  account", documentation addresses in tests (`192.0.2.10`, `100.64.0.10`), or read the value at
  run time from `.env` (Machine settings). Such values live only in git-ignored local files
  (`.env`, `.agents/local.md`) (user's rule, 2026-10-21); what stays on this computer only
  (`~/system-docs`) may keep them.

## Topic notes (`docs/agent-notes/`)

- [database-search.md](docs/agent-notes/database-search.md) - the `database_getter` search API and the category system.
- [normalization-and-matching.md](docs/agent-notes/normalization-and-matching.md) - `normalize()`, `sanitize`, title splitting, similarity helpers, duplicate keys.
- [discovery-modules.md](docs/agent-notes/discovery-modules.md) - album, year, lyrics, language, genre and tracklist lookups, fetcher by fetcher.
- [import-pipeline.md](docs/agent-notes/import-pipeline.md) - the shared import engine and what MusicBrainz checks cost.
- [youtube-search-matching.md](docs/agent-notes/youtube-search-matching.md) - importing YouTube playlists and finding a song's video, with the known wrong matches.
- [common-modules.md](docs/agent-notes/common-modules.md) - settings, constants, cleaning and matching helpers, diagnostics, menus, tests.
- [catalog-songs.md](docs/agent-notes/catalog-songs.md) - covers, versions, projects, kinds, videos, duplicates, references to `songs.id`.
- [catalog-artists-albums.md](docs/agent-notes/catalog-artists-albums.md) - artist credits and splits, album rows, tracklists, soundtracks, showcase.
- [catalog-names-languages.md](docs/agent-notes/catalog-names-languages.md) - Latin forms, other titles, genres, languages, origins, lyrics.
- [phone-requests.md](docs/agent-notes/phone-requests.md) - Leina Radio's inbox, its review and the automatic pass.
- [sharing-and-sync.md](docs/agent-notes/sharing-and-sync.md) - the sharing server, users, sync, MusicDatabaseWired, the public copy.
- [clean-up-steps.md](docs/agent-notes/clean-up-steps.md) - `checks.db`, pending questions, "Run all", the timer's steps, Clean names.
- [folder-playlists.md](docs/agent-notes/folder-playlists.md) - files matched to songs, folder playlists, file fixes, mp3 covers.
