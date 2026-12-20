# AGENTS.md

Single source of truth for AI agents working in this repo. Persistent knowledge lives in exactly
two places: **this file** (curated, always-read, edited in place — never a dated changelog) and
**`docs/agent-notes/<topic>.md`** (deeper per-subsystem rationale). The `finalize-change` skill
maintains both.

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
- Full suite: `venv/bin/python -m pytest` — ~4,400 tests, about 4 minutes, mocked apart from `tests/contract/` (see Testing & verification)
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
Resolve new requests (`requests status|auto|list|answer <answers.json>`), Pending questions
(`pending list|answer <answers.json>`), the song / artist
editor (`song show|find|set|artist|kind|cover|add-video|remove-video|trim|feat|add|merge|delete`, `artist
show|find|rename|set|delete|split`), `share submit` and `share publish` (GitHub), answering in JSON
on stdout (messages on stderr; an answer's `case_id` is compared in NFC - a listed id may hold
decomposed Hangul). Use it rather than driving `main.py` in a pty. Reference, option keys and the answers
file: [`docs/runbooks/agent-cli.md`](docs/runbooks/agent-cli.md).
- Every command calls what the menu calls: the review's own choice lists
  (`inbox_request_review._choices()` / `_found_choices()` / `_correction_choices()` /
  `_song_request_choices()`) mapped to stable keys, then the same apply functions in the same
  order. A new menu answer needs its key in `agent_cli/request_review.py`, or `list` fails on it.
- Writing commands hold `app_lock.try_exclusive_lock()` (refused, exit 3, while the app is open or
  the automatic pass / another mdcli / a script writes - `app_lock.busy_reason()` says which, as the
  timer's "Skipped" line does).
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
  (`albums.clear_song_albums()`: text, row link, track / disc number); `merge_songs()` fills empty
  fields from the dropped song, so a merge never clears one.
- Never run it against the real databases from a test or a check: tests use temp copies
  (`tests/test_agent_cli.py`).

## Module map

One line per module — what it owns, and where the depth lives. Read the linked topic note before
non-trivial work in that area.

- `src/settings.py` — runtime paths and env-based config (SMB creds — see Secrets; this machine's
  folders — see Machine settings). `database_dir`
  defaults to `src/database/` but can be overridden via Settings → Server → Database location in the menu
  (persisted by `utils/database/database_location.py`); takes effect after a restart, not
  immediately — why: `docs/runbooks/database.md`. `local_library_dir` is the mp3 collection
  (`MUSIC_LIBRARY_DIR`), on the data drive since 2026-10-12 (an older copy on another disk is no
  longer the source). Its old
  `.mp3_index.sqlite3` (made by some external tool; still used by "Copy songs from storage")
  stores local paths on the data drive; `files.db` below is meant to replace it.
- `src/utils/database/files_index.py` — `files.db`, the music library index: one row per audio
  file under `local_library_dir` (path relative to it), its `songs.id` matched with
  `read_file_metadata()` + `LocalSongMatcher`, artist/title from tags as a fallback. Settings →
  Server → "Index music library", and once a day at startup after the backup, right before the
  databases are copied for the phone (which downloads `files.db` too). Only new/changed files are
  re-read, and old unmatched ones are rematched only when the catalog fingerprint changes — the
  shared artist search is slow (~90 ms per lookup), so the scan's matcher loads the artists once
  (`LocalSongMatcher(load_artists_once=True)` → `database_getter.ArtistPool`). "Import data from
  YouTube playlist" ends by offering that scan for its songs without a file
  (`utils/ui/library_link_prompt.py`). Schema only from `migrations/files/`;
  merges/deletions reach it through `song_references.apply_song_id_changes()`. Details:
  `docs/data-model.md`, `docs/runbooks/database.md`.
- `src/utils/database/lyrics_store.py` — `lyrics.db`, songs' lyrics (a fifth file next to
  music.db, `migrations/lyrics/`, in `DB_FILES` so backups, migrations and the sharing copy take
  it): one row per song (plain, LRC `synced`, `instrumental`, `source`), `lyrics_module_misses`
  per song **and module** (not found = that module asked again after `LYRICS_RETRY_DAYS`, its text
  rejected by the owner = never; a new module asks every song once; each miss holds the name it
  was asked by, `lyrics_key()`, so a renamed song is asked again). A module that *fails* (no
  network, LRCLIB's 429) must raise, never return [] - [] is remembered as "doesn't know the song"
  (it was, 2026-11-12). Songs with `language` "zxx" (no words) or an instrumental version are never
  looked up; the run ends offering to mark the songs nothing had words for (only one something hints
  is instrumental - a source, an "Intro" / "Interlude" title, `INSTRUMENTAL_GENRE_HINTS`, its album - is
  left in the pending questions, `_may_be_instrumental()`) (ticked: those a source
  says are instrumental; its facts also give the song's genres and its album's share of
  instrumental songs, `lyrics_store.album_instrumental_shares()`, for the owner's rules). Filled by
  Fetch database data → Fill missing data → "Lyrics" (`utils/ui/lyrics_review.py`, also the last
  Run all step; Song actions → "Lyrics" shows one and looks it up again - `forget_lookups()` -,
  takes a pasted text or one read from a page the owner gives - `utils/discoveries/lyrics_pages.py`,
  a module's own reader for its site, else the page's block with the most lines; source `manual`,
  the address in `source_ref` - or removes it). The page-reading modules share `lyrics_pages.fetch_page()` /
  `text_lines()` (404 = no page, anything else not 200 raises) from the `get_lyrics()` discovery
  modules (`library_tags_fetcher` = the song's own mp3 USLT tags, `lrclib_fetcher`,
  `genius_lyrics_fetcher` = Genius's site search + lyrics page, `musixmatch_fetcher`,
  `lyricstranslate_fetcher`, `tekstowo_fetcher`, `fajnanuta_fetcher` and `cuspajz_fetcher` = the page
  their names make, `tekstovi_pjesama_fetcher` = the song on its artist's page; no keys, the last seven plain text only), asked `discoveries_manager._lyrics_queries()` in turn (the
  name, synonyms, a joined name's parts, the main artists and them joined by "&" × the title, it
  without brackets, the other titles; a cover's covered artist; last a medley's songs one by one -
  a text of one of them is only reviewed), checked by
  `discoveries_manager.discover_lyrics()` (same title + artist = sure, a resembling title reviewed, and so is
  a text mostly in a script the song's stored language isn't written in - `language_names.written_otherwise()`:
  LRCLIB's "Fisz Emade - Serce" held Jandro's Russian; the next module's sure text wins;
  the length - ±3 s of ours - only decides whether the synced lines are kept).
  Not a music.db table on purpose: ~25 MB that Leina Radio would download whole; the server
  answers one song at `GET /lyrics/<songs.id>` and the phone falls back to its own LRCLIB lookup
  ([handoff](docs/handoffs/lyrics-for-musicdatabaseapp.md)). Its `lyrics_offsets` (migration 0005)
  hold Leina Radio's lyrics timing per recording (a library file by `files.id`, a YouTube video),
  sent as requests' `lyrics_offsets` table and served in that answer's `"offsets"` while the song's
  synced lines keep the `synced_hash` they were set against (`musicdatabase_core/lyrics_timing.py`,
  the hash the phone computes too); `utils/database/lyrics_offsets.py` takes them in the automatic
  pass (`waiting_lyrics_offsets` until the song / LRCLIB's lines are settled) - no review, like
  recording trims (`recording_trims.py`, below) the only phone values that land without it (timings, no catalog data; the lyrics a case fetches
  from LRCLIB pass the Lyrics step's checks, `discoveries_manager.check_lyrics()`)
  ([handoff](docs/handoffs/lyrics-offsets-for-musicdatabaseapp.md)). Its `lyrics_latin` holds the lyrics in Latin
  letters (`utils/common/lyrics_latin.py`: romanize's rules per line, Ukrainian also in the
  owner's Slavic alphabet, `romanize.ukrainian_slavic()`), refreshed by `share_databases()` before
  the copy and sent with the lyrics ([handoff](docs/handoffs/lyrics-latin-for-musicdatabaseapp.md)). **Never public** (the lyrics'
  licence): `public_export` refuses its tables. Details: `docs/data-model.md`,
  `docs/agent-notes/discovery-modules.md`.
- `src/config/constants.py` — every magic number / threshold / menu label. Add new ones here;
  don't inline them. In particular the `"Singles"` album sentinel ("no real parent album" — the
  fetchers, the singles-marker fallback, Years' per-title lookup and duplicate resolution all
  agree on it) is `SINGLES_ALBUM`; never write the literal. `PROJECT_ROOT` (the repo folder) is
  the one base for every state / settings / debug file (`*_FILE` here, `.debug`, `debug.log`,
  `.env`, `.secrets/`): a new one is `PROJECT_ROOT / "name"`, never a bare relative path, which
  would follow the current directory — run from elsewhere, the app silently ignored the database
  folder override (`tests/test_state_paths.py`).
- `src/utils/database/` — DB access, sessions, and the search/getter layer + song/artist
  **category** system. Non-obvious ordering and category gotchas (alphabetical-not-best-match
  results, `search_only_categories` is song-only, shared fallback filter):
  `docs/agent-notes/database-search.md`. `backup.py` / `migrations.py` / `database_location.py` —
  automatic backups, schema migrations, and the database folder override, all resolved at
  startup: `docs/runbooks/database.md`. `fetch_data_settings.py` — persisted cap on how many songs
  a single "Fetch database data" run processes (Settings → Max songs to process per fetch),
  shared across every "Fill missing data" category (Albums, Years, ...), not just albums.
  `sharing.py` / `sharing_server.py` copy the DBs for the MusicDatabaseApp phone client and serve
  them. The copy runs after each daily backup and from Settings → Server → "Submit database for sharing";
  it goes to `Settings.sharing_dir` on the data drive. The server is a systemd user service
  installed from Settings → Server → "Setup this PC for database sharing". It serves only `music.db` /
  `tag.db` / `files.db` and, with `--library`, the library's audio files by `files.id`
  (`GET`/`HEAD /library/<id>`, looked up in the shared `files.db`, path checked to stay inside
  the library, byte ranges for the player, no token), and takes the phone's requests (`PUT /inbox/<name>.db` → `Settings.phone_inbox_dir`/`new/`, signed with a login token when the name carries a user,
  at most 1 MiB each, nothing while `new/` holds 100 MiB; unsigned names - no user part - 30 an hour
  per address and at most half of that room), syncs a logged-in user's playlists
  (`/users/<name>/playlists`, below), on one port (`SHARING_PORT`, default 8002) and, unless `SHARING_TLS=off`, over HTTPS with a certificate it makes for itself (`--tls-dir` = `constants.SHARING_TLS_DIR` under `.secrets/`; Leina Radio pins it after the owner compares its code, `certificate_code()` - keep it the same as the app's `codeOfDigest()`; runbook → "Sharing with the mobile app"), only on the named LAN interface from `Settings.sharing_lan_interface`, the VPN of `SHARING_VPN`
  (empty / `tailscale` = the Tailscale IP, `off`, or any provider's interface by name → `--vpn-interface`)
  and the exact `SHARING_ADDRESSES`. It never binds to `0.0.0.0` unless
  that's one of them, and the interface is chosen by
  name because docker bridges also have private IPs. A connection that sends nothing is dropped
  after 60 s, at most 64 are served at once (`CappedHTTPServer`), and a token is checked before
  any body is read. A request whose Host header isn't an IP
  address, `localhost`, the machine's host name or its Tailscale MagicDNS name (read at run time,
  `tailscale_dns_name()`) gets 421 before any handler runs (`host_allowed()`, DNS rebinding); a new
  way of reaching the server by name must add that name there. The app depends on that contract, so don't change
  the port or file names unilaterally (nor `/library/<id>`, nor `/lyrics/<song id>` and its JSON, nor the inbox URL, name pattern or answers, nor the playlist / mood / global-mood / cover / listens / saved-songs / later-links / `GET /users/<name>`
  endpoints and their JSON, nor the folder endpoints, nor the permission names, nor MDB Portable's
  `/automation/runs` / `/automation/entries` and their JSON).
  `inbox_requests.py` reads that inbox and settles dead YouTube link reports (an answer reaches
  `decisions.json` only when the music session holding its change commits: `save_decision(...,
  session)`, so a failed commit leaves the case open; ids in a phone file are checked to be numbers;
  `check_link_cases()` keeps every checked video's YouTube title and channel - the snippet of its one
  `videos_exist_via_api(details=)` call - in the case's `videos` and `auto_checks.json`, shown next
  to every link in the review, and read by `link_facts()` for our search's video too, which Leina
  Radio sent nothing about; a search yt-dlp didn't answer is the case's `search_failed`, never
  "found nothing", and isn't saved, so the next pass searches again);
  `inbox_field_corrections.py` does the same for the phone's field corrections (title, year, an
  artist's origin, an album's title, a YouTube link or music video set by hand, ...; the song's
  artist, `songs.artist_id`, comes as a name and credits only that song to the artist of that name
  via `set_primary_artist()`, never renaming the shared row; a cover's `covered_artist_id` comes the
  same way, by name, and `covered_title` as text, both through `covers.py`; an `artists.name` rename to a name not
  resembling the old one is offered as crediting only its song first, and never saved by the
  automatic pass), `inbox_found_links.py` for links the phone found for
  songs without one (grouped and decided with the dead links' `group_link_reports()` /
  `set_link_decision()` / `record_link_decision()` - a new kind of link report reuses them), and `inbox_song_requests.py` for songs the phone played that music.db doesn't
  have (`song_requests`): added automatically only by a rule of the owner's for
  `song_request` (owner's choice 2026-11-13, ending "never automatically";
  `song_request_facts()`, the import run unattended; MusicBrainz unreachable = its facts None) - else the owner adds them (the review
  may suggest a swap or split MusicBrainz knows, `musicbrainz_suggestion()` - before it the video's channel name for an artist only stylised from it, `suggest_from_channel_spelling()` -, asked per case right
  before it's shown, never the pass; a rejection is undone by its menu's "Reopen rejected
  requests", `reopen_rejected_requests()`; through
  `run_import_batch()`; a "ft. X" / "(feat. X)" in the title becomes the metadata's `feat_artists`, which
  `create_song_entry()` credits as feat - as for the mp3 / YouTube imports, see `sanitize`'s
  `feat_to_credits`, "ft. A and B" as two guests when they're known artists, `split_joined_feat_names()`;
  a request that may be a song nothing settled is offered as it first, `possible_song()` / `settle_as_song()`
  (also read loosely as the import's similar-song question reads it, `_loosely_named_song()`: a similar title,
  upload junk after it, a known artist named in the title, a bracket as a Latin title, a live performance's
  studio song - never an edit / remix / acoustic one's -, an uploader's distinctive title only one song has;
  last, `named_artist_song()`: a known artist and one of their titles named anywhere in the request,
  each title a whole piece between separators, `_title_chunk_keys()` - "Mafia 2: Held for Questioning -
  Farrell ''Rusty'' Draper", "Paulina by No Doubt", "Renegade Styx with lyrics", a soundtrack / radio artist's
  unique title; the video's title and an artist's "- Topic" / own-name channel only right before the case is
  shown, `offer_named_song()`, as a real title needs no video data. A song the video names another
  performer beside isn't pre-selected, `another_artist_named()` → `case.possible_doubt` (`_possible_doubt()`:
  also the studio song of a request naming a live version, and an uploader reading's song when the unknown
  artist looks real - its Topic / VEVO channel, a video title "<artist> - ", MusicBrainz, `_performer_named()`;
  Rick Astley got The Black Keys' song, 2026-12-18; never a known artist's name that is a whole " / " piece
  of a title another piece of which is the song's - "Štefan / Stephen / Штефан", `_slash_title_pieces()` -,
  nor one opening what the request's artist field adds after the song's artist with words naming nobody -
  "Held Gothic Hip Hop", a series, `_artist_descriptor()`; 2026-12-19); of songs it names equally well, the
  requested artist's cover of every other one's artist wins ("Daft Punk | Something About Us | Pomplamoose",
  `_requested_performers_cover()`), a cover credit's joined artists ("Daft Punk & Pharrell Williams Cover") each
  count as the original's; a cover request by a known artist is also offered that artist's one cover whose
  distinctive title stands in it ("If Pumped Up Kicks was an 80s song... (Synthwave Cover)",
  `_performers_cover_inside()`); `title_without_request_junk()` also cuts a subtitled upload's tail ("PL
  (polskie napisy)", a bracket Leina Radio cut: "PL (polskie", `_without_subtitle_tail()`)), and readings with a
  number or a lone title word for an artist are dropped, `drop_implausible_readings()`; 2026-12-11's
  100-song playlist: 39 → 82 settled or offered; a request saying "cover" also names the artist's one cover
  of another artist named there. Also `_resembling_artist_song()`: the one song of the title whose artist
  the requested name starts / is started by ("Elijah N" / "Elijah"; never pre-selected, owner 2026-12-17: "Queen" / Queen Latifah), is one of its joined
  artists ("Vanic x K.Flay" / Zella Day's with K.Flay) or is a typo apart ("Meja" / "Maja", the title too,
  `TitleIndex.resembling()`), none of them pre-selected; and, right before the case is shown, a request
  with no artist (" - Topic") is the one song of its title crediting every artist of its video's
  "Provided to YouTube" line, by surname too, `described_song()` - 2026-12-16; `named_artist_song()`
  also reads yt-dlp's YouTube Music credit, `artists` / `track` - "Группа крови" on the band's own channel
  "Группа КИНО" -, artist names in Latin letters (`matching_key()`, "N.R.M." / "Н.Р.М."), without a leading
  "The" (6+ letters) and a joined name's parts in any order (`ArtistNames`), and a stored title by each part
  of "<title> - <translation>", bracketed when nothing else is left ("? (Fragezeichen)") or in the other
  alphabet ("Minsk-Mensk" / "Мінск-Менск"), `_title_phrases()` - 2026-12-18);
  a reading that cut a known artist out of a title MusicBrainz has as asked ("Mountain" / "Mississippi Queen")
  isn't pre-selected, `doubt_title_split()` → `case.reading_doubt`, and a record label's channel
  (`RECORD_LABEL_CHANNELS`, "... Records") is never read as the artist, `is_label_channel()`;
  the pass never adds an unknown artist's title another artist has unless the taking rule names
  `same_title_other_artist`; runbook → "Checked on a 59-song request of 2026-12-02" and "... of 2026-12-03";
  a request as long as a mix (or titled a mix and 10 min+) is offered "as a full album / mix", `full_album_offer()` → the entry's
  `full_album` → `songs.kind`; an artist "A feat. B" is looked up as A's song crediting B before any artist
  is made, `import_engine.find_song_of_main_artist()` - sanitize never splits an artist field,
  the split review does), skips or rejects them; a rejected one goes to music.db's
  `rejected_song_requests` (migration 0015), which the phone reads so it doesn't ask again; one
  found in the database or added goes to `settled_song_requests` (migration 0024, with the song's
  id, `record_settled_request()`; a trigger keeps `song_id` current), so the phone recognises its
  track as that song when nothing else connects them, and a later request matching a row (names,
  video or Spotify track as sent) is that song without matching ([handoff](docs/handoffs/settled-song-requests-for-musicdatabaseapp.md);
  backfilled once from `Inbox/processed/` at the start the migration lands). The trigger drops a
  deleted song's rows, and Leina Radio asks for a song only once, so a requested song deleted
  plainly is outside the database on the phone for good: the delete dialog offers rejecting its
  requests with it (`reject_settled_requests()`, through `reject_song_request()`). The pass saves a request's
  video on the song it already is only if yt-dlp doesn't find it unplayable (`collect_song_request_cases(...,
  video_check=VideoCheck())`, `_playable_links()`; one that doesn't play goes to `bad_youtube_videos`, the
  request still settled - PocketMonstersMusic's "UNPLAYABLE" uploads became six songs' links, 2026-12-11;
  tests answer "unknown", conftest's `no_request_video_playability`; the review's "It is #id already"
and every import of a request - review or pass - check it too, `unplayable_videos()`: `metadata()` then
carries no such link - bFeBa0ly4EA, "Video unavailable", became a song's link through the review,
2026-12-18), and "Resolve new
  requests" ends with the requests `decisions.json` has as added whose song is gone since
  (`deleted_song_requests()`, only reject / skip, never the automatic pass; runbook → "Deleting a
  requested song"). Videos found bad (gone, unplayable, or wrong for a song) are remembered in
  music.db's `bad_youtube_videos` (migration 0010, `inbox_requests.mark_bad_videos()`), so a later
  request naming one is turned down without asking YouTube again, and the phone, which reads the
  table, stops using them. A trigger on `song_id_changes` keeps its `song_id` current. `inbox_auto.py` is the automatic pass: a
  systemd user timer (`musicdatabase-inbox`, `auto_resolve_requests.py` at the repo root, installed
  with the sharing service, waking every `INBOX_AUTO_TICK` and doing only what Settings →
  "Automation"'s intervals make due - `utils/common/automation_settings.py`, so an interval never
  needs a new unit) moves each readable file from `Inbox/new/` to `Inbox/valid/` (`read_new_requests()`, the only way on) and works from there. It replaces a dead link, or fills a missing one the phone
  found, only when the phone's and our search agree and the video plays. It saves a correction only from a user with the
  `apply_corrections` permission and when nothing conflicts. Each of those three is a built-in
  rule of Settings → "Automation" (`constants.AUTOMATION_RULE_LABELS`, all on; a new one gets a
  key there and a `_rule_off()` check at its place in the pass). The owner's own rules ("My
  rules", `constants.AUTOMATION_QUESTIONS`: the three plus `song_request`) take a case by its
  facts (`link_facts()`, `field_correction_facts()`, `song_request_facts()`, kept in
  `auto_checks.json` and logged with the owner's answer) - except what a blocker stops
  (`link_blocker()`, `field_correction_blocker()`: a value that can't be stored, a song or row
  gone, an artist that can't be told apart, a merge, a bad or unchecked video; for a song to add,
  an artist name several database artists go by, `import_engine.same_name_artists()` - which the
  import itself always asks about, never picking one unattended), which no rule
  overrides. A user's `add_songs` permission is only such a fact. The rest goes to `Inbox/review/` with
  a note why. Lyrics timing (`lyrics_offsets`) is never reviewed: taken into lyrics.db
  (`lyrics_offsets.py`, the lyrics.db entry above); recording trims are taken by the built-in rule
  `recording_trims` (`recording_trims.py`, below). Manage database → "Resolve new requests" (`utils/ui/inbox_request_review.py`) runs the
  same pass, then asks about `review/`. Otherwise a phone's value never lands without review or a
  rule the owner made. The
  pass never runs while the app is open (`app_lock.py`: `main.py` holds an flock shared, the pass
  needs it exclusive); an app starting during a run holds a second flock while it waits
  (`.musicdatabase.waiting`), and the run's steps stop at their next song (`prompts.stop_requested()`,
  `app_lock.app_waiting()`), as they do after Settings → "Automation"'s minutes per lookup step
  (`prompts.time_limit()`; a run of 106 songs a step took 13-15 min every 15 min and the app
  waited each time, 2026-11-13). A new long loop in a step asks `stop_requested()` per item. What it changed is printed at the next start (`Inbox/auto_report.json`), and
  each timer run with its changes goes into `Inbox/automation_log.db` for the owner's MDB Portable
  (`utils/database/automation_log.py` -> `musicdatabase_core/automation_log.py`, served by the
  sharing server only, permission `view_automation`): a list item a rule took is a `prompts.Taken`
  (step, text + rule, owner's rule, facts, item), its songs / album / artist read by
  `automation_log.subject_of()` once its step is done (`settle()`, so added songs have ids) - an
  item holding no Song / Album / Artist (directly, or as song / songs / album / artist / row) is
  logged with its text only; a yes/no question names it with `ask_yes_no(subject=)`. A request
  change's structured part rides in its `"log"` key, which `add_auto_report()` drops
  ([handoff](docs/handoffs/automation-log-for-musicdatabaseportable.md)).
  Details: `docs/runbooks/database.md` → "Requests from the phone". The app also depends on the `songs` / `artists` /
  `additional_song_artists` schema and on `songs.youtube_video_id`'s values (video id = linked,
  `"N/A"` = confirmed no video, NULL/`""` = unknown, which the phone may search for itself) —
  coordinate schema or sentinel changes with the app
  ([ADR-0003](docs/decisions/0003-phone-client-fills-gaps.md)). The service also lives outside
  the repo, so record changes to it in `~/system-docs/README.md` too. Details: `docs/runbooks/database.md`.
  `other_titles.py` — `songs.other_titles` (migration 0023, ";"-separated): a song's titles in other
  languages, a wrong title it's known by, a line of its lyrics, an older spelling; search and every
  matcher count them as titles (`latin_names.song_titles()`), merges keep both songs'
  (`keep_other_titles_on_merge()`). Write them through `set_other_titles()` / `add_other_titles()`.
  Leina Radio reads them ([handoff](docs/handoffs/other-titles-for-musicdatabaseapp.md)).
  `transliterations.py` — `name_transliterations` (migration 0027): Latin forms of a name per
  method (`constants.TRANSLITERATION_METHODS`, Ukrainian's `uk-national` / `uk-slavic` apart),
  keyed by (table, row id, column), so songs' and albums' titles fit, only artists filled
  (`refresh_artist_transliterations()`, source `romanize`, before every sharing copy and in
  Resolve duplicates → "Resolve duplicated additional names of artists", which then removes
  synonyms repeating a name - exact ones unasked, `normalize()`-equal ones ticked). The owner's
  rows (source `owner`) are never refreshed; triggers drop a deleted row's forms and a renamed
  one's automatic ones, merges carry the owner's (`keep_transliterations_on_merge()`).
  `Artist.transliterations` (view-only, loaded with the artists) counts like synonyms: in
  `artist_match_synonyms()`, `artist_own_names()`, SQL `transliterated_artist_ids()` - a new
  artist-name lookup takes them through those. In the public copy, since every artist load reads
  the table ([handoff](docs/handoffs/name-transliterations-for-musicdatabaseapp.md)).
  `latin_names.py` — Latin forms of names in other alphabets (`songs.title_latin`,
  `artists.name_latin`, `albums.title_latin`, migration 0011; "Кино" → "Kino"), which Leina Radio
  shows as "Кино (Kino)" and sends as field corrections. The owner writes them (song/artist
  editor, Manage database → "Fill in Latin forms of names in other alphabets" =
  `utils/ui/latin_forms_review.py` - suggestions left unticked are remembered as having no Latin
  form on a yes, a stylised name like "✻H+3+ЯД✻7luCJIo0T6..." (owner, 2026-12-03), the rest - and a
  name left empty one by one - wait in the pending questions -, a Run all step after Languages, or a reviewed correction);
  suggestions come from `utils/common/romanize.py`, each with what chose its system
  (`latin_basis()`: the alphabet, the song's language - for a song without one, "artist's songs":
  the language nearly all its artist's other songs have, `languages.artist_main_language()`, the
  Languages step's own proposal rule (Монеточка's "Заново", 2026-12-03) -, letters only one language has - Bulgarian's ъ before a
  consonant too -, those letters in the artist's other names (`artist_letters`: its name and songs' titles,
  so Тіна Кароль, born in Russia, is Ukrainian), the artist's origin, or a guess). All but the last two are ticked at first and taken by the
  `latin_forms` automation rule, on by default (owner, 2026-11-22); the step is one of
  `CLEAN_UP_STEPS` since the owner approved a sample (2026-11-25). A name is stored in its own alphabet (owner, 2026-11-12); a Belarusian
  one in Cyrillic, its Latin form in Belarusian Lacinka, even when the upload is in Lacinka; what a
  band itself writes in Latin stays, the Cyrillic as another title (data-model.md). Search treats them as names, matching as synonyms / second titles:
  code that hands an artist's synonyms to matching passes `artist_match_synonyms(artist)`, not
  `artist.synonyms` (as a list of names: `artist_synonyms(artist)`; any synonyms text is split by
  `artist_credits.split_synonyms()`, never by hand). Details: `docs/data-model.md`.
  `genres.py` — `songs.genre` (migration 0013), read by Leina Radio's song radio: genres
  comma-separated, main one first, **one spelling per genre** across the database (the phone only
  matches equal names). Every write goes through `clean_genres()` / `set_song_genre()`
  (MusicBrainz's genre list `src/config/musicbrainz_genres.txt`, `GENRE_SYNONYMS`, then the
  spelling music.db already uses); never assign `song.genre` raw text.
  `languages.py` — `songs.language` (Leina Radio's stats "Języki" and search use the exact value):
  ISO 639-3 codes, one per language ([ADR-0008](docs/decisions/0008-language-codes.md); macrolanguages as such - `zho`, `nor`,
  `hbs` beside `hrv` / `srp`), several joined by " / " (`eng / jpn`), `LANGUAGE_UNKNOWN` `"und"` the
  imports' placeholder, `LANGUAGE_INSTRUMENTAL` `"zxx"` = no words, ISO's local-use range for what it
  has no code for (`qiv` invented, `qpl` pseudo-Latin, `qpd` Podlachian, `constants.LANGUAGE_NAMES`).
  Leina Radio shows each code's name in its own language
  ([handoff](docs/handoffs/language-codes-for-musicdatabaseapp.md)). The detection rules work in
  codes too; a name is only shown (`language_name()` / `language_label()`, "jpn (Japanese)") or read
  (`language_code()`: ISO 639-1 / -2 / -3 codes, pycountry's English names, `LANGUAGE_NAMES`,
  `LANGUAGE_SYNONYMS`, other ISO codes of one language through `LANGUAGE_CODE_ALIASES`).
  Unlike genres, cleaning needs no database: `Song`'s `@validates("language")` runs
  `utils/common/language_names.clean_language()` on every ORM write, so a typed or sent name is
  stored as its code (a name with no code is kept as written). Older rows: Manage database →
  "Unify language and country names" (`utils/ui/language_review.py`, `languages.spelling_fixes()`);
  a new synonym needs it run once. Leina Radio's language corrections are compared as codes
  (`inbox_field_corrections.same_value(..., column)`). `romanize.py` and `transliteration.py` key
  on the codes as well.
  `artists.origin` the same way (`Artist`'s validator → `utils/common/origin_names.clean_origin()`):
  "Country - Region - City", the country in one English form (owner, 2026-11-19: translated for
  display later, one form stored; `ORIGIN_COUNTRY_SYNONYMS`, pycountry with `ORIGIN_COUNTRY_NAMES`),
  the UK's countries as "United Kingdom - England", "City, Country" turned around, the old "#"
  dropped, junk from mp3 tags cleared. Leina Radio takes the part before the first " - " as the
  country. Filled by Fill missing data →
  "Languages" (same file; only for a song whose lyrics are stored or that every lyrics module on has
  answered for, however long ago - `lyrics_store.songs_missing_lyrics(..., songs=, retry=False)`;
  the rest wait for the Lyrics step unmarked, whether it runs or not (owner, 2026-12-15) -
  `_after_lyrics()`; then at most "Max songs to process per fetch" a run, local modules too, the
  rest unmarked for the next run; the `get_language()` kind: the stored lyrics read by langdetect with the
  owner's rules in `language_names.song_language()` - alphabet and letters narrow the field, each
  line counts once, the stanzas vote, a text holding a translation isn't read, a few languages
  langdetect lacks come from their letters / words (`LANGUAGE_MARKS`), a reading where it puts
  them (Hungarian, Slovenian, ...) is sure only with that language's own words (`LANGUAGE_PROOF_WORDS`),
  invented ones never, the
  ex-Yugoslav languages go by country and year (`YUGOSLAV_COUNTRIES`; neither known = asked at the
  end: typed now or looked up again once the artist's origin is known) -, Musixmatch, MusicBrainz's
  work (`never_sure`: the work's language, an instrumental cover's too), last YouTube's audio language of the song's own video (`youtube_language_fetcher`, the
  Data API with `YOUTUBE_API_KEY` only, ~1/3 of videos, ~94% right: `never_sure`, always the
  owner's review list) - `docs/agent-notes/discovery-modules.md`). A Run all step, in
  `LOOKUP_STEPS` but off for the timer by default (`AUTOMATION_STEPS_OFF_BY_DEFAULT`; the owner
  turned it on in Settings → "Automation" on 2026-12-15, once it waited for Lyrics and took the
  per-run cap - see Run all below).
  `additional_videos.py` — `additional_youtube_videos` (migration 0018): a song's YouTube videos
  other than its own link, keyed by video, only so Leina Radio (after `songs.youtube_video_id`,
  which wins) and the inbox's song requests (`song_for_video()`) recognise another upload as the
  song; never played or searched for. Filled from the compared folder playlist (above), by
  `merge_songs()` (the dropped song's link), by "Resolve new requests" (several links marked
  correct, the owner picks the main one) and by an import or a song request that finds the song
  under another link (`import_engine._backfill_youtube_link()`, `inbox_song_requests._settle()`;
  a song without a link gets the video as its own; owner's choice 2026-11-17, a phone playlist
  showed such songs as not in the database); a trigger follows merges / deletions,
  `mark_bad_videos()` for a song drops its row. Look a video's song up with `song_for_video()`.
  `video_durations.py` — `youtube_video_durations` (migration 0017), YouTube videos' lengths by id,
  asked once (`video_durations_via_api()`, each batch stored as it comes); "Find full albums" reads
  them, Leina Radio sums them for playlists. A live stream's 0 is never stored. Song requests
  Leina Radio sent without a length get their video's (`inbox_song_requests.fill_video_lengths()`,
  in `collect_song_request_cases()`, one batched API call for all, stored uncommitted in the
  caller's session), so `SongRequestCase.duration_s` - the `video_minutes` fact, the full-album
  offer - is known for them too; no API = unknown, never 0.
  `recording_trims.py` — where a recording's music starts and ends (the intro / outro around the
  song), per recording, never per song: music.db's public `youtube_video_trims` (migration 0030,
  by video like the durations) and files.db's private `file_trims` (files/0002 - never music.db,
  which would publish library file ids); NULL start / end = the very start / end. `set_by_owner`
  1 = the owner's (Song actions / mdcli): never replaced from Leina Radio, a cleared one kept as a
  row with neither time; Leina Radio's cleared trim deletes the row, the latest of its `set_at`s
  wins. Taken only from a logged-in user with the `edit_recording_trims` permission (owner,
  2026-12-18; `take_trims(requests, may)`), anyone else's rows dropped. Leina Radio sends `recording_trims`
  request rows (one check, `musicdatabase_core/recording_trims.trim_problem()`, in the inbox reader
  and MDW's vetting: a bad row rejects the file); the automatic pass takes them into
  `Inbox/recording_trims.json` and stores those of a recording a song has (link, music video,
  additional video, a settled request's video, any files.db file) while the built-in rule
  `recording_trims` is on - off, they wait for the owner at the end of "Resolve new requests"
  (`utils/ui/trim_review.py`); a requested song's video waits for its request (90 days). The owner
  sets them in Song actions → "Start and end of recordings" and `mdcli song trim`. Names and
  columns are the app's contract ([handoff](docs/handoffs/recording-trims-for-musicdatabaseapp.md)).
  `projects.py` — the `projects` dictionary and `songs.project_id` (migration 0019): the series a
  recording was made for (Tiny Desk, Like a Version). The artist stays the real one, shown "Project:
  Artist - Title". A project's recording and the studio song of that title are two rows:
  `songs_for_entry(..., project)` is what keeps them apart in every matcher, so an entry's
  `project` must reach it; duplicate search keys on the project too. A song with no project may
  also be that recording not marked yet (a project read from a file name, "Męskie Granie Orkiestra
  2019 - Sobie i Wam.mp3", made a duplicate on 2026-11-09), and nothing in its data tells which:
  folder playlists ask (`LocalSongMatcher.without_project()`, a yes marks the song), never decide. Names are read from the
  dictionary only, by whole spellings (`utils/common/project_names.py`): sanitize's `project_name`
  step for what comes in, Manage database → "Projects" (`utils/ui/project_review.py`) ticks stored
  songs not looked at yet (`project_checked` marker; changing the dictionary clears it, or a new
  project would find nothing in checked songs). Details: `docs/data-model.md`.
  `covers.py` — `songs.covered_artist_id` (migration 0020): the artist a song is a cover of, artists only;
  `songs.covered_title` (migration 0021) is the original's title when it differs or there's no artist
  ("Bella Ciao", shown in the credit only without an artist; such a name read from a file isn't made an artist,
  `mark_cover_of()`). The title loses the credit, shown "Artist - Title (Original cover)" (`cover_names.title_with_cover()`, also what
  goes into files). A title's credit is read by `utils/common/cover_names.py`: sanitize's `cover_credit`
  step for what comes in, Manage database → "Find covers" (`utils/ui/cover_review.py`, `find_covers()`,
  `cover_checked` marker) for stored songs - a title saying only "cover" is asked about right there
  (`name_cover()`, "-" = not a cover, marked checked; an unbracketed "cover" with more title words
  after it, not "of" / "by", is a verb: "Cover My Face") - and Song actions → "Set covered artist" by hand.
  `songs.cover_translated` (migration 0026, 1 = words of its own in another language: Mistmorn's
  Ukrainian "Дарма" of "Never Meant"): ticked in one list after every way of marking a cover, and
  Song actions → "Set translated cover" (`cover_review.tick_translated()`, which offers to forget the
  newly marked songs' stored lyrics and remembered answers - often the original's text). Such a
  cover is never asked nor matched as the original for lyrics; one that isn't takes its original's
  stored language in Languages before any module, unattended too (`languages.original_language()`,
  `covers.original_song()`; a version - `songs.version_of` - too, and its original's genres in Genres,
  `genres.original_genres()`; 2026-12-16), and the language rules go by the original's year and the covered
  artist (`words_basis()`; `words_artist()` names that artist, so the Serbian / Croatian / Bosnian
  "origin isn't known" list says a cover waits for its covered artist's origin). Not in `MUSIC_SPEC` until the owner decides
  ([handoff](docs/handoffs/translated-covers-for-musicdatabaseapp.md)). No `ForeignKey`
  in the model (the migration has one): a second one onto `artists` makes every `join(Artist)`
  ambiguous. An artist only covered is kept (`is_unused()`); merges follow through
  `reassign_additional_artist_links()`. Every matcher keeps covers apart (`song_kinds.songs_for_entry(...,
  cover)`, `SongEntry.is_cover`, `song_kinds.is_cover()`): a cover entry - credit moved out or still in the
  title - matches only covers, the rest try covers last ("Oktobar 1864 - Nadji me (Band Cover)", a song request,
  was settled as the original until 2026-11-17). One exception, only in the request review's offers
  (`named_artist_song()`): a credit naming the original's artist ("(Lady Gaga Cover)") also lets the performer's
  song of that title through when it isn't marked as a cover yet - a credit naming nobody ("(Band Cover)") never.
  `versions.py` — `songs.version_kind` / `version_label` / `version_of` (migration 0022,
  [ADR-0007](docs/decisions/0007-song-versions.md)): a live / remix / acoustic... version stays a row of
  its own, titled without the marker, shown "Title (Marker)" (`version_names.title_with_version()`, also
  inside `title_with_cover()`, so in files too); `version_of` is the original when music.db has it, never
  another version. A marker is read by `utils/common/version_names.py` (`read_version()`; "Radio Edit",
  "Remastered", "Bonus track", "Studio Version", "(Squeaky) Clean" / "Censored" / "Explicit Version", "Album / Radio / Original Mix" name a release, not a version - "Studio Mix" is a remix (another mix, 2026-12-20) - a dash-set one, "-2021 Remastered-", leaves
  every title, sanitize's `remaster_suffix` step, shared with `track_key()`; "slowed + reverb", "sped up",
  "nightcore" are remixes, and a halfwidth "ﾉ" sets a marker off like a dash; unbracketed only a trailing
  "remix by X" - "Nice Day remix by Chris Cox" - never "<title> <name> remix", which reads like a title): a new song gets it in `create_song_entry()`,
  stored ones through Manage database → "Find versions" (`utils/ui/version_review.py`, `version_checked`
  marker; checks.db's "versions" marks), Song actions → "Set version" by hand; its
  pending questions carry the proposal and save it (`pending_review` saves `version`). The marker words
  (`_KIND_WORDS`, normalize()d: "akustinė versija" is "akustine versija") cover the catalog's
  languages, not only Polish and English (Lithuanian #9250 stayed a plain song until 2026-12-03);
  a new word is measured on the catalog first, and changing them makes Find versions ask again
  about the songs passed over that read as a version now (`READING_RULES`). A contest's or a radio's take ("Eurovision Song
  Contest 2011", "BBC Session") is live; of several dashed suffixes the shortest naming a version is
  the marker, and one naming only the release ("- Radio Version") stops the reading. `song_kinds.songs_for_entry()` keeps versions and
  originals apart for every matcher (a title still holding a marker counts as that version; an entry
  with the marker run on, no bracket or dash - "Dancing Shoes KAMP! REMIX" - which `read_version()`
  can't cut, still names the version whose `title_with_version()` normalizes to it, a year between them
  left out, and then never the plain song it starts with: "... Like Mine 1976 Extended Meow Mix" got the
  plain song pre-selected, 2026-12-18; the request review doubts a plain song such a tail names a version
  of, `_names_another_version()`). The import's
  `resolve_song()` then asks `import_existing_song` about an artist's only version(s) of a plain entry's
  very title, or takes it unasked when the entry's own text names that kind (`version_twin()`,
  `version_names.names_version_kind()`): a request answered with "The Musical Ghost" / "Die House" added a
  duplicate of the remix #864 unasked (2026-12-11); the question's facts compare `title_with_version()`, so a
  "same when normalized" rule never takes a remix for a plain title. An entry with `full_album` (a request
  answered as one) matches full albums whatever its length (`songs_for_entry(..., full_album=)`). A plain
  "version" marker (kind `other`) never narrows a match nor marks a new song: it is often part of the
  title ("Toccata (Best Version Ever)" lost its candidates that way in a folder-playlist test),
  unless the rest names a genre ("Disco Version", "wersja rock": `song_kinds.sure_version()`; a
  song request "Heart Of Glass (Disco Version)" was settled as the plain song, 2026-11-13) or an
  arrangement ("Harp Arrangement", "T. Stirnos aranžuotė": an album tracklist's track was taken for
  the plain song, 2026-12-03);
  `song_titles()` and `find_existing_song()` compare the marked title too; duplicates are keyed by it.
  Albums and Years look a song up by artist and title, so a version gets its original's release:
  for a kind in `constants.VERSIONS_NEEDING_OWN_RELEASE` (live, remix, edit; owner 2026-11-24) a
  found album / year is saved unasked only when `version_names.lookup_fits_version()` holds (the
  release's or matched recording's title reads as live, or the source's `release_kind` says so -
  MusicBrainz's "Live" / "Remix" release group); else it goes to that step's review unticked and the timer
  never saves it. Every lookup writing `songs.album` / `songs.year` for a song (`fill_missing_albums()`
  incl. `_save_album_details()`, `fill_missing_years._collect()`) goes through that one check -
  a new one must too; it holds a cover's found release too unless the source names the performer
  as its artist (`matched_artist`; LiSA's EP for Sati Akura's "Gurenge" cover, 2026-12-18) ([discovery-modules note](docs/agent-notes/discovery-modules.md) → "A live
  version takes only a live release's album and year").
  A version's YouTube search names its marker (`project_names.search_title()` = `title_with_version()`
  plus a project) and `score_result()` takes only an upload naming that kind in its title or tags
  (`version_names.video_names_version()`; "version" alone narrows nothing): Alabama Shakes' live
  "Gimme All Your Love" got the studio "(Official Audio)", 2026-12-15. A video's title reads a
  concert's full date after the song's name ("... Forty Kleparz 04.07.2021") as live -
  `video_version()`, for video titles only, never `read_version()` - and the request review's link
  cases warn both ways (`inbox_request_review._version_warning()`: a version the song isn't, or the
  song's version the title doesn't name), offering such a video after the other.
  Merges move the versions (`move_versions()`), a deleted original is dropped from its versions
  (`song_references`' flush listener).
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
  artist, whose album or artists name the work as whole words - so requests, folder playlists and
  the library index find it; Albums' soundtrack guesses offer "<work> OST". A soundtrack the owner
  confirms goes on the list (`list_album_work()`: ticked in "Resolve soundtrack album names", or
  saved from Albums' soundtrack guesses; its other spellings as aliases). Seeded 2026-11-18 from
  the catalog's OST albums by hand - real bands left out ("Beck", "AIR").
  `done_checks.py` — `checks.db` (a sixth file next to music.db, `migrations/checks/`, backed up
  and migrated with the others, never copied for Leina Radio nor published): which step
  (`constants.DONE_CHECK_LABELS` = the Run all keys plus `spelling_duplicates`, `stored_years`) is
  done with which song / artist / album, so it never looks at it again - Run all, its menu entry
  and the timer alike (owner, 2026-12-02: a lookup that found nothing is done too). A step reads
  `done_ids(step, kind)` before its scan and calls `mark_done()` for what it looked at once nothing
  about it waits for an answer (a proposal nobody answered unattended stays unmarked). Its
  `pending_questions` (migration 0002, `ask_later()` / `Question`) hold what a step asked about an
  item that the owner left unanswered - "no", an empty answer, an unticked item, a cancelled list,
  the timer / `run-all` with no rule or answer taking it (owner, 2026-12-03): kept with the label,
  question, proposals (label, value), whether a value may be typed, the facts and `saves` (how an
  answer is saved, `utils/ui/pending_review.SAVES`; None = the step asks it again). `done_ids()`
  counts them, so the step neither asks nor looks the item up again; a question keeps the `rule`
  and `facts` it was asked with (migration 0003), and `pending_review.apply_rules()` - the timer after its
  steps, the menu's start, mdcli `pending rules` - answers those a rule turned on or added later takes
  (genres: the album / artist agreement read again); Manage database → "Pending
  questions (N)" (`pending_review.py`, mdcli `pending`) answers them through the step's own saves
  (`apply_answer()`: save + `settle()` = mark done, dismiss = mark, "again" = `forget()`); a
  question whose value got filled in since, or whose items are gone, settles itself when read.
  They replaced `data/automation_misses.json` (the timer's 14 days). A question is asked through
  `prompts`' `later=` (`tick_items()`: each item not picked; `ask_yes_no()`: unless yes;
  `type_each()`: each item nothing was typed for) or `prompts.leave_for_later()`; a new per-item
  question of a step passes one too. Renames, `forget()` and `forget_step()` drop an item's
  questions with its marks; a checks.db not migrated yet (the timer before the app's start) takes
  the marks and skips the questions (`flog`). Marks and
  `forget()` wait on the music session and reach the file only when it commits (rollback drops
  them; a listener on the session factory, and on any session a mark is queued on - flagged in
  its `info`, never `event.contains()`, which goes by `id()` like the factories' check below). A song whose
  title or main artist changes, an artist renamed (and its songs), an album retitled lose their
  marks at that commit (`_after_flush()`; synonyms only the artist's, a song's album text only the
  album steps'); the step that made the change marks after it and keeps its own - so a step
  proposing a value another step turns straight back (spell check's MusicBrainz quotes, which
  Clean names drops) loops on every timer run: compare the proposal after `sanitize_field(...,
  "stored")` first, as `check_spelling_menu()` does. Every artist
  merge forgets both artists' songs (`merge_artist_synonyms()`), new lyrics forget the song's
  Languages mark (`save_lyrics()`). `forget_when_changed(step, fingerprint(...))`: Clean names'
  marks hold while Settings → "Name cleanup"'s switches stay, the showcase step's while its word
  list does, Find versions' while its marker words do (it returns whether they changed, True also
  the first time, when nothing is forgotten: the step then forgets what it can tell itself); the projects' dictionary changing calls `forget_step("projects")`. Song actions →
  "Remove check protection" forgets every step of the songs, Manage database → "Look at everything
  again (forget finished steps)" whole steps. A new whole-catalog step marks too, or it repeats its
  work on every run. Created on first use, moving tag.db's old markers (`spellchecked` → spell_check,
  `album_checked` → clean_names, `project_checked`, `cover_checked`, `version_checked`,
  `year_checked` → stored_years; then deleted from tag.db) and the `data/*.json` "remembered"
  lists in (`import_old_marks()`; the JSON files stay, no longer read). Tests get a fresh one each
  (`conftest.own_checks_db`).
  `song_kinds.py` — `songs.kind` (migration 0014, `'full_album'` = a whole album in one recording),
  written only by `set_song_kind()`; `songs_for_entry()` is the rule every song matcher applies so
  a track never matches the full album of its name. Details: `docs/data-model.md`,
  `docs/agent-notes/normalization-and-matching.md`. Filled by Fill missing data
  → "Genres" (`utils/ui/genre_review.py`: a version takes its original's genres first, unasked; then the `get_genre()` discovery kind through
  `discoveries_manager.discover_genre()` - MusicBrainz first, song tags → album → artist, its song
  and album genres saved; the artist level, and Wikipedia's infobox / iTunes' store genre /
  Last.fm's tags (`LASTFM_API_KEY`) / Google's panel - `GENRE_NEVER_SURE`, asked only while nothing has answered - in one list, only
  the artist level ticked; only names on MusicBrainz's genre list kept; misses per module in
  `data/genre_lookup_misses.json`, so a new module asks every song once, an unticked answer counts
  as that module's miss; a song every module missed is then offered the genres half its artist's
  other songs share, `genres.artist_genre_proposal()` - from 2 such songs, never of a stand-in
  artist like "Unknown Artist" (`PLACEHOLDER_TAG_ARTISTS`, `COMPILATION_ARTIST_NAMES`) -, own rule `genres_artist_songs`, off; before the never_sure list, the genres its album's other songs by the same artist share, `genres.album_genres()` keyed (album, artist) - a soundtrack's other artists don't count -, rule `genres_album_songs`, off), the editor, Song actions →
  "Set genre", or a reviewed correction. Details: `docs/data-model.md`.
  `song_duplicates.py` — duplicate songs of one artist (titles differing only in spelling, a
  "feat." credit or a junk bracket like "(Visualiser)"; remix / cover / live brackets are songs of
  their own) and `merge_songs()`, the one way to fold a duplicate: the kept row (most data) gets
  the other's missing fields and extra artists, references follow via `record_song_merge()`.
  "Resolve duplicated artists" folds spelling-only ones silently (`remove_duplicate_songs()`,
  with `remove_duplicate_artists()`, the pair repeated only while a round still merged something;
  artists whose names differ only in case, apostrophe, a look-alike letter or a word for "and" -
  "&" / "+" / "and" / "i" / "y" / "et" / "und" / "oraz", `normalizer.SAME_AS_AND`, a whole word
  only - are one: "The Ball & Chain" / "The Ball And Chain", 2026-11-25);
  Manage database → Resolve duplicates → "Resolve duplicated songs"
  (`utils/ui/song_duplicate_review.py`) asks in one checkbox list, version-looking pairs unticked,
  then in a second one whether to credit the featured artists only a folded title named
  (`missing_feat_artists()` → `credit_feat_artists()`, role `feat`, an existing artist reused).
  The same list ends with `find_cross_artist_groups()`, unticked: one title under different
  main artists who share another artist (feat. credits in the title count) or a YouTube /
  Spotify link ("Hasiok x Maleńczuk" / "Yugopolis x Maleńczuk"); kept is the song naming every
  artist, else the one on a real album over "Singles", else the most data; the dropped song's main
  artist is not carried over, and is removed when left without songs. Never silently merged.
  Deleting a song that is used in playlists, moods, the library index or Leina Radio's settled
  requests (`song_references.song_uses()`) first offers merging it into a song it may duplicate
  (`merge_candidates()`; `utils/ui/song_delete_review.py`, every song-deleting menu path): a deletion
  leaves the playlists' tracks without a song, which is how five wrongly read folder-playlist songs
  got lost on 2026-10-17/18, and two duplicates a request added left Leina Radio's tracks of their
  videos unrecognised on 2026-11-18. A song with settled requests is also offered "Delete it and
  reject the request(s)": `merge_instead_of_deleting()` returns a `SongsToDelete` list, and every
  caller runs `reject_requests_before_deleting()` after its yes and before `delete_db_entry()` (a
  new song-deleting path must too).
  The groups left unticked can be remembered on a yes (checks.db, below); a group is left out
  while all its songs are marked.
  `showcase.py` — `artists.showcase_hidden` (migration 0028, 1 = Leina Radio keeps the artist's
  songs off Home's "Nowe w bazie" and Odkrywaj; public): only ever the owner's decision, per artist.
  Manage database → "Find artists to keep off Leina Radio's showcase" (`utils/ui/showcase_review.py`,
  the Run all step `showcase_artists`, a clean-up with **no** automation rule: unattended it marks
  nothing and remembers no "no") lists the artists of songs whose title / Latin form holds a word
  of the owner's `src/config/showcase_words.txt` (stems / word starts / whole words, masked
  "f*ck" too), none ticked; the songs asked about are marked done in checks.db once answered (a
  changed word list forgets them). Merges keep the flag (`merge_artist_synonyms()`); `divide_artist()`
  and `apply_artist_split()` hand it to the parts (`inherit_showcase_flag()`), which the menus ask
  about (`confirm_inherited_flags()`). [Handoff](docs/handoffs/showcase-hidden-for-musicdatabaseapp.md), the app's: MusicDatabaseApp
  `docs/handoffs/musicdatabase-showcase-artists.md`.
  `artist_reassignment.py` — crediting a song to another artist row (`set_primary_artist()`)
  instead of renaming the shared row, removing an artist left without songs (album rows go to its
  heir, so album ids stay stable), and the swapped "Title - Artist" fixes; see Coding conventions.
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
  `song_artists.py` — the only way to read/query a song's artists (primary `songs.artist_id` +
  `additional_song_artists`, role `main`/`feat`): labels, search filters, YouTube credits, and
  `reassign_additional_artist_links()` plus `merge_artist_synonyms()`, which every artist merge must
  call (the latter keeps the deleted row's synonyms and name, otherwise lost with it, and its `showcase_hidden`). Any other
  write of `artists.synonyms` goes through `set_artist_synonyms(artist, names)` (trims, drops
  empties, repeats after `normalize()` and the artist's own name / Latin form; none = NULL) - the
  artist editor's "synonyms" entry and Artist actions → "Add synonym" / "Remove synonym" use it.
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
  good, 2026-12-08), "Fetch albums" only warns (one whose changes nobody ticked waits in the pending questions, asked again by the step
  once answered "again" there). `inbox_album_requests.py` reads
  Leina Radio's `album_requests` (a "[album]" line of a song list file): never decided by the
  automatic pass, the review asks them before the songs to add (fetch / correct / reject / skip),
  a rejection goes to music.db's public `rejected_album_requests`
  ([handoff](docs/handoffs/album-requests-for-musicdatabaseapp.md)); MDW's `vetting.py` knows the
  table and its source (`ALBUM_REQUEST_SOURCES`).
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
  to fix swapped artist/title songs (`artist_identity.py`), the usual reason a title looks shared. Rules, the "Singles" one-song albums, stable ids:
  `docs/data-model.md`. `users.py` — users and their private data (main menu → Users): one folder per user under `Settings.users_dir` on the data drive holding `user.db` (playlists,
  private tags; schema only from `migrations/user/`) and `account.json` (salted scrypt password
  hash). Those files are originals, so backups and startup migrations cover every user. A drive
  that isn't mounted means users are skipped, never created on the system disk. Main menu → Users
  (`src/menu/main_menu/users/`) creates users, logs into one (`verify_user()`), and lists /
  renames / re-passwords / deletes them. Delete moves the folder to `archive/deleted-users/`, it doesn't erase it.
  The phone logs in as a user through the sharing server (`POST /login` → a token; `account_auth.py`,
  standard-library only because `sharing_server.py` imports it too). Tokens are kept only as hashes in
  `Users/<name>/tokens.json`; re-password / rename / delete must keep dropping them
  (`revoke_all_tokens()`). A request file name's user part is always a verified sender. Details:
  `docs/runbooks/database.md` → "Logging in from the phone". Both the server and the app rewrite
  `tokens.json`, so every read-modify-write holds an flock on `.tokens.lock` next to it
  (`account_auth._tokens_locked()`), not just a thread lock. Each entry may carry the phone's model name (`device`,
  sent with `POST /login`, `clean_device_name()`), so the owner's separate server manager can revoke
  one phone by removing its entry - the server re-reads the file per request, no cache (runbook). Permissions the owner grants
  (Users → Permissions, `users.set_permissions()`) live in `account.json`, not `user.db`; a new one
  goes into `account_auth.PERMISSIONS` + `constants.PERMISSION_LABELS`. Leina Radio ignores names it
  doesn't know, so adding one needs no app change; renaming or removing one does. The server reads them per
  request (`/login` and `GET /users/<name>` answer them).
  `user_datatables.py` has the `user.db` models (keep them in step with `migrations/user/`),
  `user_playlists.py` saves / deletes playlists and reads them back (`playlist_songs()`:
  the music.db `Song` rows in order, plus the tracks with no song). "Show playlists" shows them
  through the same `display_songs()` / `display_song_links()` tables as Fetch songs, and lists the
  tracks without a song underneath, since those tables need `Song` rows. Playlists sync with the
  user's phones through the sharing server (`GET/PUT/DELETE /users/<name>/playlists`); the rules
  (uid, per-user revision counter, newer `updated_at` wins, deletion = archived JSON + marker row,
  song ids resolved against the shared music.db) are in `playlist_sync.py`, standard-library only
  because the server imports it. Every write to `playlists` / `playlist_tracks` must go through
  it, or bump the revision with `mark_changed()`, or the phones never see the change. Details:
  `docs/runbooks/database.md` → "Playlists on the phone".
  Covers of playlists and moods (picked on the phone): `musicdatabase_core/user_covers.py` (standard-library) stores the
  pictures as files `Users/<name>/covers/<sha256>.png|.jpg`, never in a DB; rows hold only
  `cover_sha256` (user migration 0006). Every sync `connect()` requires the newest user migration
  the sync code reads (`playlist_sync.NEWEST_SYNC_MIGRATION`, 0011: `playlist_tracks.added`, a track added by
  hand to an imported playlist, false when a PUT's track lacks the key; 0007 before it added
  `playlists.excluded_source_tracks`, the tracks removed from one, kept when a PUT lacks the key); bump that
  constant when a new one adds a synced column, or the server writes a column a user.db lacks. Served and
  uploaded at `/users/<name>/covers/<sha256>`; private covers of global moods sync through
  `/users/<name>/global-mood-covers` (`mood_sync.py`). A PUT without `cover` keeps the stored one.
  Unreferenced blobs go only after 24 h (the phone uploads before the PUT naming it). Details:
  `docs/runbooks/database.md` → "Covers on the phone".
  Moods ("Nastroje" on the phone): `tags.kind` (`'mood'` / `'marker'`) in tag.db and user.db.
  A marker (a tag added by hand; the steps' old `spellchecked` / ... markers moved to checks.db)
  must never show up as a mood. Names are unique per
  file across kinds. A user's own moods sync like playlists through `mood_sync.py`
  (standard-library, built on `playlist_sync.py`, own `mood_revision` counter, same-name moods
  merged). `moods.py` owns global moods (tag.db), promoting a user's mood into one, and applying
  the phones' global-mood changes. Those come from `PUT/DELETE /global-moods/<id>/songs/<id>` by users
  with `edit_global_moods` and are only *recorded* by the server (`global_mood_log.py`, files in
  `Settings.global_mood_changes_dir` on the data drive): the server never writes tag.db. The app applies them at
  startup, before every sharing copy and in the Moods menu. Owner's menu: Users → Moods
  (`menu/main_menu/users/moods.py`). Details: `docs/runbooks/database.md` → "Moods on the phone".
  Folders of Leina Radio's Biblioteka (holding playlists and moods) sync the same way through
  `folder_sync.py` (standard-library, user migration 0008, own `folder_revision` counter,
  `/users/<name>/folders`): items are stored exactly as sent, never checked, unknown types kept.
  A playlist or mood merge on the server rewrites folder refs to the kept uid
  (`playlist_sync.replace_folder_refs()`); a new merge path must call it too. Folder calls need
  0008, playlists/moods don't. The menu doesn't show folders. Details: `docs/runbooks/database.md`
  → "Folders on the phone".
  Plays for Leina Radio's listening stats sync through `listen_sync.py` (standard-library, user
  migration 0009, own `listen_revision` counter, `GET/POST /users/<name>/listens`): only stored and
  handed back, a play only added or lengthened (the longer `listened_ms` wins), fields kept as sent
  (unknown keys in `extra`), `song_id` never checked nor remapped by `song_references`. Details:
  `docs/runbooks/database.md` → "Listening stats on the phone".
  Leina Radio's liked songs, songs and links saved "Na później" sync through `saved_sync.py`
  (standard-library, user migration 0010, `/users/<name>/saved-songs` and `/later-links`, one
  counter each): the folder rules, one item = one song on one list or one link, stored verbatim
  (JSON `data`, never checked); a DELETE of a uid never seen stores the marker. Saved songs follow
  song merges (`follow_song_merges()` from `song_references`, the whole log, a deleted id kept).
  Every reader of `song_id_changes` outside the cursor replay (these, the server's
  `resolve_song_ids()`, the inbox's `resolve_song_id()`) walks a chain with the one rule
  `playlist_sync.follow_song_id_changes()` — don't write another loop.
  Details: `docs/runbooks/database.md` → "Saved songs and links on the phone".
  A new synced collection reuses the shared pieces instead of copying a handler: its counter is a
  `playlist_sync.RevisionCounter(counter_table, data_table)` (which also answers `changes_since()` /
  `row_by_uid()`), and an item-by-item one (GET since / PUT / DELETE by uid) is one row of
  `musicdatabase_core/sync_collections.COLLECTIONS`, which both servers serve through one handler
  (`sharing_server._collection()`, MDW's `collection_handler()`) - a function a test patches is
  wrapped in a lambda there, looked up per call. Any other endpoint is a row of
  `sharing_server.USER_ROUTES` (the one method check: another method → 405 with `Allow`), its body
  read by `_read_body()` / `_read_json_body()` (411 / 413 / a short body closes without an answer)
  and the user.db opened by `_open_user_db()` (503 when not migrated or unreadable).
  `song_references.py` keeps every reference to
  `songs.id` from another file valid: tag.db's tags, files.db's library files, lyrics.db's lyrics, and users' playlist
  tracks, private tags and saved songs (a mood whose songs change gets a new revision too).
  music.db logs each id that stops existing in `song_id_changes`. Deletions are logged by a
  flush listener; merges must call `record_song_merge()` and bulk `query().delete()` must call
  `record_song_deletions()`. Each referencing file replays the log past its own cursor in
  `apply_song_id_changes()`. A deleted id is never handed to a new song (the same listener numbers
  new songs). Rules and why: the module docstring and `docs/data-model.md`. Session-factory
  listeners (this one, `albums.register_album_sync()`) are guarded by a `WeakSet` of registered
  factories, not `event.contains()`: SQLAlchemy keys that by `id()`, so a new factory reusing a
  collected one's address looked registered and never logged (flaky in tests, one factory each). `artist_splitting.py` —
  splitting a joined name ("A feat. B", "A x B") into separate artists, always behind the
  `review_artist_splits()` batch review (Manage database → "Split joined artist names", and at the
  end of every `run_import_batch()` for the artists it created); rejected names are marked done
  in checks.db (by artist id). Schema and split rules: `docs/data-model.md`.
- `src/musicdatabase_core/` — what this program shares with MusicDatabaseWired
  ([ADR-0006](docs/decisions/0006-lite-sharing-server.md)): `account_auth`, `user_covers`, the `*_sync`
  modules and `global_mood_log`, plus `accounts.py` (making an account), `user_schema.py` (applying
  `migrations/user/`), `song_id_replay.py` (replaying `song_id_changes` on a plain connection, the
  rules behind `song_references.py`), `request_format.py`, `certificates.py`, `server_rules.py` (limits, the bearer token,
  the Host check, the login and upload limiters), `sync_collections.py` (the synced collections both
  servers serve, above), `file_tools.py` (`connect_read_only()` - every read-only SQLite open,
  `write_atomically()` - every whole-file write through a temporary one, `sqlite_problem()` - the
  header + integrity check of a downloaded database, `now_iso()` - the time
  stamp stored in JSON, with the offset) and `inbox_files.py` (storing a request). Standard library
  only, nothing from this program (`tests/test_musicdatabase_core.py`), so a value it shares with
  `constants.py` is a copy that test compares. The old `utils/database/<name>.py` files of the moved
  modules are redirects (`sys.modules`) to the same module, so `utils.database.playlist_sync` still
  works, for tests' patches too; change the code in the core. `sharing_server.py` stays where it
  is, because the systemd unit runs it by that path. `tests/contract/` is the sharing API as a
  black box over HTTP, the specification for both servers: a change to an endpoint, status, header
  or JSON shape the app relies on changes it too. It imports no server code; `CONTRACT_SERVER=mdw`
  runs it against MDW's base and `mdw-sync` with that add-on.
- `wired/` — MusicDatabaseWired, a program of its own with its own `venv/`, `.env` and README
  ([ADR-0006](docs/decisions/0006-lite-sharing-server.md)). FastAPI, with the rules in the core. Its base only
  logs phones in and checks requests; syncing and the catalog are the `addons/` package, off by default, so
  anything beyond that goes there and not into `app.py`. It imports
  only the core and the owner-approved packages (`wired/DEPENDENCIES.md`,
  `tests/test_wired_imports.py`), never this program. A new or upgraded package there is the owner's
  decision. FastAPI requires `opentelemetry-api`, which MDW keeps switched off: no SDK or exporter may be added.
  `vetting.py` checks each request with Pydantic and hands on a new file: a new table, column, format or
  correctable field of the app's requests needs a model there too, or those requests wait in `held/`
  (the inbox's folders are `request_folders.py`; the programs share only that layout)
  (`CORRECTABLE_FIELDS` in the core mirrors `inbox_field_corrections.FIELDS`). Pytest runs from
  this program's venv and treats MDW as a black box (`tests/test_wired.py`).
- `src/utils/database/public_export.py` / `public_database.py` / `github_release.py` — the public
  copy of music.db / tag.db for Leina Radio phones without the sharing server, as the assets of one
  GitHub Release (fixed tag `database` in `GITHUB_DB_REPO`; `music.db`, `tag.db`, then
  `version.json` last), when changed, once Settings → "Automation"'s interval (a day) is up since the
  last attempt - at the app's start and from the automation timer (`publish_if_due()`; switch in
  Settings → Server → "Public database on GitHub") - and from that menu. **Allow-list:** a table or column reaches the public
  file only when listed in `MUSIC_SPEC` / `TAG_SPEC` (other columns stay, NULLed — same schema as
  the server's copy); a new migration's data stays private until someone lists it on purpose, and
  `check_public_database()` refuses the publish otherwise (user / files.db tables, withheld values,
  local paths - named by row ids, never the value; a drive letter only with a folder name right
  after it, as Blank Banshee's "B:/ Start Up" is a title -, integrity). tag.db: moods only. The tag, asset names and `version.json` are the
  app's contract. `request_packages.py` (Manage database → "Import a request package") puts a
  hand-sent `.zip` of the phone's outbox into `Inbox/new/` under the server's own checks; its files
  are recorded in `Inbox/packages.json` and their user part is a typed name, never a login
  (`RequestFile.sender` None — no permissions). Details: `docs/runbooks/database.md` → "Public
  database on GitHub and request packages". The same release is also the starting catalog of a
  fresh install: `first_run.py` (asked by `utils/ui/first_run_prompt.py` from `main.py` while
  music.db is missing) downloads it, checks size + SHA-256 against `version.json` and SQLite
  integrity, and moves both files in only together; or creates empty databases through the
  models. So `version.json`'s `files.<name>.size` / `sha256` and `format` are this repo's own
  contract too. Details: `docs/runbooks/database.md` → "First start without databases".
- `src/utils/discoveries/` — external-metadata fetchers (one kind of lookup per function a
  module defines - albums, years, lyrics, album tracklists: `discovery_settings.KINDS`, each with its own config and
  stats file; a new kind is a row there, never a copy of the functions), the MP3-tag import (metadata-building only
  now — the actual resolve/create/conflict-review engine moved to `import_engine.py`, shared with
  `utils/youtube/import_from_playlist.py`). `import_engine.LocalSongMatcher` is the read-only
  "which existing song is this file?" lookup, shared by the cover import and playlists from a
  folder. It's deliberately looser than the import's own `find_existing_song()` check: it matches
  the main artist of "A ft. B", a tag title that starts with the artists ("A & B — Title",
  `import_engine.title_after_artists()`), and titles with brackets, trailing junk, a trailing
  unbracketed "feat. X" (tried after the title with it, so an original beats its "ft." version), a
  trailing year ("... [Full Length] 2006", on both sides, so "Party Like It's 1999" still meets itself), a leading track number
  ("T03: ", `text_utils.strip_track_number_prefix()`), a leading "The" (tried after the title with it, so
  "The Man" beats "Man") and words standing for "&"
  (`TITLE_AMPERSAND_WORDS`: "and", "i", "und", ...; `normalize()` drops the "&" itself) stripped. Don't swap one
  for the other: a loose "already exists" in the import would skip genuinely new songs. The import's
  `find_existing_song()` takes a stored title only with a bracket or trailing junk more ("Engel" is
  "Engel (Remastered)"), never one merely containing it: "Drzewa" was "Dlaczego drzewa nic nie
  mówią" until 2026-11-12, and a folder playlist gave that song another one's video. A word's
  "-in'" counts as "-ing" there ("Singin' That Rock'n'roll" is "Singing that rock'n'roll", which the
  owner was asked about, answered no and got twice, 2026-12-08).
  `folder_playlist.py` is Users → Enter user database → "Create playlist from folder". It puts
  every mp3 in alphabetical path order. Files with no song are walked through one by one (name,
  folder, what was read). For each, the user can search by title across all artists
  (`import_engine.find_songs_by_title()`, for files with no usable artist). Picking a candidate
  isn't final: the user confirms it or switches to the manual search. They can also search the
  database (`search_and_pick_db_object()`; one file per cleared screen, the previous file's
  decision on top, a key press first when auto-accepted files were listed), add it as a new song (`folder_playlist.add_song_for_file()`,
  the existing artist/song reused, a title that is a known artist offered swapping, `possible_swap_artist()`), keep it in the playlist without a song (a track with
  `song_id` NULL), or leave it out of the playlist (the file itself is never touched). Only "Stop"
  leaves the playlist unsaved. A file whose tag artist the artist search can't find (a typo: "Liiquid tension
  experiment" — the search is substring-based, so it gets no candidates at all) gets
  `LocalSongMatcher.match_similar()`'s suggestion first — unless it's the same title with an artist
  spelt at least `load_auto_accept_artist_similarity()` alike (Settings → "Auto-accept similar
  artist names", `utils/discoveries/file_matching_settings.py`, default 0.9, 1 = always ask;
  `match_confident()`), which is matched without asking, listed after matching and offered the
  name/tag fix — (the tags' artist and title swapped, else a
  similar title of the tag artist — `FILE_TITLE_SIMILARITY_THRESHOLD`, "Losing TimeGrande Finale",
  or a stored title's part after "〜" / "～" ("悲しみがとまらない 〜I CAN'T STOP THE LONELINESS"),
  or one the file's title starts with, `FILE_TITLE_PREFIX_MIN_LENGTH`, "Tubthumping  Officiel …",
  never taken by `match()` since nobody confirms there; for a file with no artist, the one song
  with its title, also not in `match()`, and when 2–5 songs share it, a list to pick from
  (`title_candidates()`, `FILE_TITLE_CANDIDATES_MAX`) — else
  same title by a resembling artist — its name, a synonym, or one part of a joined name not split
  yet, "College" of "College & Electric Youth" — only when exactly one song fits; else a tag artist
  the database doesn't know (or one left without songs) read with the title as one, "Svefn" - "g-englar" → "Svefn-G-Englar"
  (`joined_title()`, for a split name once written back into the file; never auto-accepted)), which the user confirms.
  When none of those fits, up to 3 closest songs by `LocalSongMatcher.best_guesses()` /
  `match_score()` are offered (title, and the artist when the file has one, the tags also read with
  artist and title swapped, a surely joined artist as its main artists ("A feat. B" as A), and a
  title "X By Y" as X by Y when the database knows an artist Y,
  `by_artist()`; the title alone must
  reach Settings → "Closest songs: minimum score", default 0.6, kept with the auto-accept setting in
  `file_matching_settings.py`), the cursor on "None of these". Every suggestion shows its score; the
  only one reaching Settings → "Closest songs: auto-accept score" (default 0.99) is taken without
  asking and listed as auto-accepted — for a file with no artist (scored on its title alone) only the
  one song with its title, and only a distinctive title (`import_engine.is_distinctive_title()`,
  `NAMELESS_AUTO_ACCEPT_MIN_WORDS` / `_CHARS`: "Intro" always asks), unless its title "X By Y"
  names a known artist Y, then like a file with an artist. `match()` (files.db, covers) takes
  `match_similar()`'s safe guesses without asking, never the title-only ones nor these. After saving, files whose song was confirmed or picked are offered "Fix the names and
  tags" (`mp3_utils.rename_to_song()` → "Artist - Title.mp3", never overwriting), the rest a plain
  tag update (`mp3_utils.write_song_tags()`, which never writes the "Singles" sentinel as an album).
  `file_fixes.py` is Manage database → "Fix names and tags for mp3 files that are in the database"
  (`utils/ui/file_fix_review.py`): a folder's files matched by `build_folder_playlist()` without
  asking (no closest-song guesses), renamed / re-tagged after their song on one confirm; files in
  the library folder get a warning (a renamed file is new to files.db).
  `folder_youtube_playlist.py` is "Create playlist from folder and compare with YT playlist": the
  same folder playlist, each file paired with a video of a YouTube playlist (same database song, the
  song's own link, else resembling artist + title - from the tags or the file name, whichever fits
  the video better (`_readings()`; wrong tags like "Track 05" are common), or for a file with no artist the same title when
  only one video has it, the video's artist then taken for the file; the rest by hand from the unpaired ones — only the
  `FILE_PAIR_VIDEO_CHOICES_MAX` most alike listed plus a search, since a `questionary` list taller
  than the terminal draws its hidden part as blank lines; the cursor on "Keep it without a YouTube
  link", since the most alike is often another song of the artist and an Enter took it), whose
  link becomes the track's (`FolderTrack.youtube_link`, which `assign_song()` keeps). Once the
  playlist is saved, the videos are offered to their songs in one checkbox list
  (`utils/ui/video_link_review.py`; certain pairings ticked - the same song, picked by hand under a
  resembling name - ones by resembling names or picked by hand under another title not): a song without a link gets the video as its own, one with a link (or
  "N/A") as an additional video (`utils/database/additional_videos.py`, below). A saved playlist's
  "Save its YouTube videos on the songs" offers the same, none ticked. A video
  without a file can be a track with `file` None; one whose title is a known artist and whose artist
  is not gets the import's swap check (`possible_swap_artist()`) and a choice to read it the other way
  round, never unasked. That screen also offers the closest songs (`closest_songs()`), the cursor on
  adding the video (a video with no closest song and no swap to offer, its song found or not, is added without asking, and so is one whose closest song the auto-accept settings take as for a file, `sure_song()`); turning them down sets `YouTubeEntry.closest_rejected` (their ids), or the review after it would ask about them twice, and so would adding the video as a new song (`_closest_to_typed()` skips them, and the search altogether for the names as read). Deleted / private videos and those giving neither
  an artist nor a title are skipped (`youtube_entries()`), only counted. Saved in the YouTube playlist's order, unpaired
  files last, with source `folder`, not `youtube`: Leina Radio re-imports `youtube` playlists from
  their source.
  `mp3_covers.py` is Fetch database data → "Import covers from mp3 tags": embedded APIC pictures → one ≤600 px JPEG per album in
  `<database_dir>/covers/`, matched to songs like the tag import (`read_file_metadata()`,
  `find_existing_song()`), non-square video frames skipped; see its docstring and
  `docs/runbooks/database.md`. `docs/agent-notes/discovery-modules.md` (fetcher
  loading, result validation, shared browser, scraping failure modes) and
  `docs/agent-notes/import-pipeline.md` (why import is slow, the shared engine).
- `src/utils/common/sanitize/` — the one place for cleaning names before they're stored
  ([ADR-0005](docs/decisions/0005-one-name-cleanup.md)): each
  cleanup a named step, every source (`mp3`, `youtube`, `request`, `tracklist`, `stored`, ...) calling
  `sanitize_raw()` / `sanitize_field()` / `sanitize_metadata()` / `sanitize_changes()` (all imported
  from the package). `text.py` is what a step does to a text - pure functions: the YouTube title
  cleanup (the `YOUTUBE_TITLE_JUNK_*` lists, `strip_junk_suffix()`, `strip_artist_from_title()`, ...),
  Clean names' `strip_trailing_junk()`, junk phrases (`strip_trailing_junk_suffix()`, shared with the
  comparison keys), download-site names (`strip_site_names()`: domains in `SITE_NAME_TLDS`, the
  words in `src/config/file_name_junk.txt` - the owner's list, add entries there - and Y2Mate's
  id/bitrate/timestamp suffix), Polish mojibake (`fix_cp1250_mojibake()`, below), the dangling
  separator; `pipeline.py` is which step runs when (`STEPS`, `SWITCHES`, `RAW_ORDER` /
  `FIELD_ORDER`, `runs_for()`, the runners); `settings.py` the settings file. The defaults did exactly what each source did before
  (`tests/test_name_cleanup_characterization.py`); a default changed since is marked "Changed:" there,
  measured on the catalog first (normalization note). The YouTube import (`build_metadata_from_item()`) and the mp3 import
  (`read_file_metadata()`, `extract_unknown_data()`, folder playlists' file names) run through it;
  so do Clean names (`utils/database/name_cleanup.py`, the "stored" source) and song requests
  (`SongRequestCase.metadata()`, the "request" source; `song_key()` stays the names as sent - it
  is also the saved case id). Settings → "Name cleanup" (`menu/main_menu/settings/name_cleanup.py`)
  turns each of its 15 switches (`SWITCHES`, a few `STEPS` each) on or off for every source at once
  (`set_switch_on()`; where a step runs follows from
  what it works on, `runs_for()`, owner's choice 2026-11-01: the same everywhere, so every step must be
  safe for every name - measure on the catalog before adding or loosening one; a source outside
  `FIELD_SOURCES` / `RAW_SOURCES` runs no step at all, as `manual` - album tracklists were passed
  as it and kept "(T.Love cover)" in titles until 2026-12-03), saved in
  `sanitize_config.json` (`sanitize/settings.py`, only a switch turned off, read once
  per process); Clean names runs every step that is on (`name_cleanup.stored_step_passes()`, with the
  song's artist) and never empties a stored name. The order (owner, 2026-11-01, also the Settings
  order): characters, then what a title says (kept on the entry - featured artists, the year), then
  removing, then tidying - normalization note → "Step order". A new step gets a switch (or joins one)
  and a place in that order; labels and examples in `constants.SANITIZE_SWITCH_LABELS` (a test checks).
  A new cleanup goes in as a step here, not into a caller. Comparison keys (`normalize()`, `name_key()`, `_title_core()`) are not
  steps. Featured artists leave every title (`feat_to_credits`, 2026-11-01, owner's choice: know what is
  what, show it as we like): the imports credit them to the song created or found (`find_existing_song()`
  reads a stored title without its credit and tries the songs crediting the entry's guests first, so a
  "ft. X" version isn't taken for the plain song); Clean names moves the catalog's in a checkbox list
  (`name_cleanup.feat_move_proposals()`). Code that keeps only an entry's cleaned title must carry its
  `feat_artists` along, or the names are lost for good (`FolderTrack.feat_artists`). `docs/agent-notes/normalization-and-matching.md` → "Cleaning
  before storing".
- `src/utils/common/artist_credits.py` — who a name or title credits, as text only: a joined artist
  name read as several (`propose_artist_split()`, `SplitProposal`; `utils/database/artist_splitting.py`
  turns a proposal into rows after the review) and a title's featured artists (`feat_credits()`,
  `split_feat_credits()`, `strip_feat_credits()`). No database - import it from anywhere.
- `src/utils/common/decision_log.py` — every answer the owner gives (`prompts.tick_items()` /
  `ask_yes_no()`, the request review's decisions without `by`, with the pass's note) as one JSON
  line in `data/decision_log.jsonl`, under the menu entry (`execute_menu_item()`) or "Run all"
  step it was asked in (`decision_log.step()`): the material the owner asks new automation rules
  from. Only appended, never read by the app.
- `src/utils/common/song_entry.py` — `SongEntry`, one song as an import or a request reads it: for
  now a `dict` of the import's metadata keys (also attributes: `entry.artist` = `"artist_name"`)
  plus where it came from (`source`, `raw_text`, `originals`, `parsed_by`, `channel`, `file`) and what
  the cleanup cut (`removed`, from `sanitize.CUTTING_STEPS`) with `hints` read from it (a year, a
  remaster, "from …", an official clip, a track number, featured artists - only offered, unused yet); built
  by `build_metadata_from_item()`, `read_file_metadata()`, `SongRequestCase.metadata()`; the import engine,
  `LocalSongMatcher` and the reviews read attributes (`metadata = as_entry(metadata)` first). Copy with
  `copy_with()` - `{**entry}` drops the attributes; never a `Song`. Only in memory: `run_import_batch()`
  returns an `ImportResult` (the added songs as a list, plus `entries`: song id -> its SongEntry, added
  or found; and each entry's `song_id`, None for one the import left out - check it before recording an
  entry as added: two song requests marked added that the import had skipped were never asked again)
  for the steps run right after: the end of the mp3 / YouTube import and of the request review
  offers Albums and Years for those songs (`fill_missing_for_import()`, in the `fill_missing_data`
  menu package; `resolve_new_requests(after_import=...)`). `docs/agent-notes/import-pipeline.md`.
- `src/utils/common/title_patterns.py` — regex pieces the title rules share, one spelling each:
  `FEAT_WORD` ("feat." / "ft" / "featuring"; `FEAT_OR_WITH_WORD` inside a bracket), `BRACKETED`
  ("(...)" / "[...]"), `YOUTUBE_BRACKETED` / `YOUTUBE_BRACKET_PAIRS` (with "【】", "（）", "［］"),
  `PIPE` ("|" and its look-alikes), `YEAR`. A new pattern of that kind is built from these, never respelt. No app imports.
- `src/utils/database/name_cleanup.py` — Clean names' work on the stored catalog, no UI:
  `apply_step()` runs one sanitize step over songs' title / artist name / album text, holding an
  artist rename onto another artist's name (`hold_artist_rename()`, the artist row's own session),
  plus the record-level repairs that aren't steps (`repair_polish_mojibake()`,
  `compose_decomposed_letters()` for every column) and a review step's proposals
  (`review_step_proposals()` / `apply_proposals()`). The menu only prints and asks.
- `src/utils/common/normalizer.py` — the one canonical string `normalize()` / `compare()`. Never
  write a second one. A word mixing Latin and Cyrillic look-alike letters is normalized as written
  in one alphabet ("Песнi" with a Latin i = "Песні", `script_utils.fix_mixed_script_words()`). `fold_diacritics()` is the one accent fold that keeps every other character
  (one for one, so positions map back; YouTube scoring and sanitize's artist stripping share it). `composed()` is the NFC form every stored name is kept in: the models'
  `@validates` (`datatables.COMPOSED_FIELDS`) compose each ORM write, Clean names the older rows
  (decomposed letters from YouTube titles / macOS file names defeat MusicBrainz's search;
  `docs/data-model.md`). `sanitize.text.fix_cp1250_mojibake()` repairs Polish tags misread as Latin-1 / Windows-1252 ("Ma³pa"),
  only when a never-genuine character shows it - in the mp3 import, and for older rows in Clean
  names (`repair_polish_mojibake()`, album rows through `rename_album()` so a twin merges). There
  a sure sign in one field of a song repairs its other fields too (`force=True`; never the shared
  artist row), and a text without one only when every re-read word is already a word of the
  catalog (`fix_cp1250_mojibake_by_words()`: "Mêskie" -> "Męskie", "Efêmera" stays). `normalize()` is `lru_cache`d (pure function of its arguments): the artist
  search re-normalizes every artist per lookup, so keep it free of side effects and global state. `docs/agent-notes/normalization-and-matching.md`.
- `src/utils/common/text_utils.py` — similarity helpers and `check_spelling()`. Signature and
  short-string-threshold pitfalls: `docs/agent-notes/normalization-and-matching.md`. The
  `check_spelling()` cost path and return shape: `docs/agent-notes/import-pipeline.md`.
  `title_spelling_variant()` is the import's "found similar song" test (`find_similar_song()`): the
  same words each a typo apart, never similarity alone ("The Seed" / "The Essence" was 0.74).
  `copy_to_clipboard()` falls back to an OSC 52 terminal escape sequence when `pyperclip` finds no
  clipboard mechanism — the normal case when the app is launched via the root `MusicDatabase-
  Remote.sh` script, which runs the whole program on a remote host over `ssh -t` (no local
  display for xclip/xsel/wl-clipboard to attach to). OSC 52 asks the local terminal emulator
  itself to set the clipboard, so it works headless; the plain "Clipboard unavailable" warning
  only prints if that also fails (e.g. non-interactive stdout, or a terminal that doesn't support
  OSC 52 writes).
- `src/utils/common/script_utils.py` — matching across alphabets: `matching_key()` romanizes both
  sides of a comparison (Cyrillic incl. uk/be letters, Greek, Georgian, Hangul, kana; no
  kanji/hanzi/Arabic yet, which would need new dependencies), used by `text_utils.title_resembles()`
  and the fetch manager's artist check. `cyrillic_search_variant()` gives a Latin-transliterated
  query a Cyrillic spelling for one more search when the rest of the entry is Cyrillic. Separate
  from `utils/youtube/transliteration.py`, the precise Belarusian Lacinka used for YouTube search.
  `docs/agent-notes/normalization-and-matching.md`.
- `src/utils/common/romanize.py` — `suggest_latin()`: a readable Latin form to *offer* for a
  name (English-style Russian "Alyona"/"Zhuki", Ukrainian national system, Belarusian Lacinka
  via `transliteration.py`, Bulgarian streamlined and Mongolian (MNS, also for Tuvan) - only by
  the song's language or the artist's origin, they have no letter of their own -, Serbian Latin, Greek, Georgian, Hangul, Japanese Hepburn by `cutlet` (MeCab + UniDic:
  kanji, word breaks, loanwords as spelt; kana a dictionary splits into single letters read letter
  by letter) and Mandarin pinyin by `pypinyin`, Cantonese Jyutping by `ToJyutping`, loaded on first use, told apart
  by kana, the song's language, the origin, or a character Japanese doesn't write; a loanword cutlet
  spells as the wrong word goes into `_JAPANESE_LOANWORDS`; Arabic by `mishkal`'s guessed vowels,
  basis "vowels", never ticked nor taken by the rule; Persian / Urdu → None). Never stored without the owner accepting it. Not a matching key — that's
  `script_utils.matching_key()`.
- `src/utils/common/selenium_sessions.py` — one process-wide headless Chrome shared by the
  fetchers that still need a browser (Spotify, Genius, Google), started by the first
  `get_global_driver()`. iTunes and YouTube Music's album search use plain `requests`
  (`request_pacing.RequestPacer` spaces the calls). Lifecycle rules (close in `finally`): `docs/agent-notes/discovery-modules.md`.
- `src/utils/common/musicbrainz_client.py` — the single MusicBrainz HTTP entry point (`mb_get()`):
  shared session, process-wide ~1 req/s limiter, hard timeout, split retry policy. Don't call
  `requests.get` against `musicbrainz.org` from anywhere else. Known unmigrated exception:
  `music_brainz_fetcher.py` still goes through the raw `musicbrainzngs` library instead — see
  `docs/agent-notes/import-pipeline.md`.
- `src/utils/common/musicbrainz_artists.py` — `artist_on_musicbrainz(name)`: whether MusicBrainz
  has an artist called exactly that (one artist search, cached in `data/musicbrainz_artists.json`,
  an unanswered one None and not cached); for channel names and "A and B" credits. `conftest.py`
  points its cache away and stubs its `mb_get` for every test.
- `src/utils/common/spellcheck_cache.py` — disk cache for `check_spelling()` results at
  `data/spellcheck_cache.json`, saved every 20 answers and when the process exits (`atexit`), so a
  test that fills it must leave `_CACHE_PATH` where `conftest.py` put it. A lookup MusicBrainz
  didn't answer is never put there (Performance notes); `forget_not_found()` (also its `__main__`,
  `--forget-not-found`, refused while the app lock is held) drops the "no match" answers. `docs/agent-notes/import-pipeline.md`.
- `src/utils/common/debug.py` — diagnostics, never messages for the user (those go through
  `utils/common/output.py`, see Coding conventions → "Output"). `slog(var)` / `mlog(message)` are
  for debugging: both reach `debug.log` (gitignored, timestamped) when `priority >= 3 - verbosity`,
  and the console too only with `console = on`. Both come from the `.debug` file at the repo root
  (`verbosity = N`, `console = on|off`; a file without the console line prints, as it always did),
  which Settings → "Debug log" writes and applies at once (`save_debug_settings()`); without it
  only `slog(..., priority=3)` gets there. `conftest.py` points `DEBUG_FILE` away and resets both,
  so the owner's setting never reaches the tests. `utils/common/trace.py` is the import's trace:
  it counts yt-dlp runs (`run_ytdlp()`), YouTube Data API requests (wrap every `.execute()` in
  `trace.api_call()`), SQL statements of every engine and MusicBrainz's `MBStats`, and
  `trace.phase()` logs a step with what it called. Levels: 1 (`trace.TRACE`) = phases, every
  external call with its time, one `[Parse]` line per video and one `[Entry]` line per imported
  entry; 2 (`trace.DETAIL`) = why (cache hits, matches, slow SQL); 3 = every `slog()`. A log
  message is built even when nothing is logged, so it must not assume more than the code
  around it does (tests pass fakes). `flog(message)` is for anything that must be diagnosable afterwards - *why a lookup
  came up empty* (a fetcher returning nothing, a result the manager discarded, a yt-dlp ERROR
  line, a Spotify page that didn't load, which is then saved to `debug_spotify.html`) and *why an
  operation failed where the user may not see it* (backup, sharing, a migration, a caught
  `except Exception` the app carries on after) - always appended with a timestamp. Grep
  `debug.log` for `***Lookup***`. Use `flog()` for new failure paths, not `slog()`, and never a
  bare `except Exception: pass`. `debug.log` is rotated at 2 MB (`debug.log.1` … `.3`), and so is
  `youtube_link_cache.log`, which keeps only the reuse / validate / persist flow of stored video
  links (`_logger` in `manage_youtube_playlists.py`); a failed yt-dlp check goes to `flog()`.
- `src/utils/youtube/` — YouTube playlist/download helpers, `score_result()` match ranking
  (DB → YouTube), and `import_from_playlist.py` (YouTube → DB, "Import data from YouTube
  playlist"). `docs/agent-notes/youtube-search-matching.md`. Whether a video plays:
  `video_playability()` (yt-dlp: True / False - also "only available to Music Premium members" / None = YouTube blocked the check — rate limiting,
  "not a bot" wall — never treat None as dead) and `videos_exist_via_api()` (Data API, batched,
  no bot wall; a region block in `YOUTUBE_REGION` counts as gone; only its False is final). `ytdlp_update.py` — once a day after the backup `main.py`
  offers a newer yt-dlp from PyPI (`utils/ui/ytdlp_update_prompt.py`) and re-pins
  requirements.txt. yt-dlp is installed as `yt-dlp[default]` (with `yt-dlp-ejs`) plus the pinned
  `deno` package as its JS runtime, all in the venv; without deno YouTube blocks it much sooner.
  Start yt-dlp only through `manage_youtube_playlists.run_ytdlp()` (`ytdlp_command()`), never a bare
  `"yt-dlp"`: this machine has none on the system PATH, so outside an activated venv
  (`venv/bin/python main.py`) a bare call fails; it takes the venv's yt-dlp and puts `venv/bin` first
  on PATH so yt-dlp finds the venv's deno (a test checks no other `subprocess.run(` in those modules).
- `src/utils/ui/menu_utils.py` — shared menu flows, including `search_and_pick_db_object()`. Reuse
  it for "search then resolve to one DB row" rather than re-duplicating.
  `docs/agent-notes/database-search.md`.
- `src/menu/` — the terminal menu tree (presentation + workflow wiring). Main menu → Help
  (`menu/main_menu/help.py`) explains the menus to a newcomer: a renamed or new menu entry it
  quotes needs its text updated (`tests/test_help_menu.py` checks every quoted label exists). Its
  "Libraries" topic (`LIBRARIES`) describes every library the program imports itself, with the
  same text in README.md → Libraries: a new direct dependency gets a line in both (the test fails
  otherwise); "What happens at start-up" is built from `startup_settings` with the switches' state. "Background services (Linux)" explains the four systemd units; its
  option (`TOPIC_ACTIONS`) prints them via `sharing.unit_files()` — read-only, from disk or from
  the same `_service_unit()` / `_timer_unit()` / `_inbox_*` the setup writes with: a change to a
  unit updates that topic's text too. Known fragility:
  importing `menu.song_actions` before `menu.main_menu` triggers a circular import
  (`song_actions/__init__.py` ↔ `main_menu/enter_database/fetch_songs/__init__.py`) — doesn't
  affect `main.py` itself (its own import order avoids it); a test or script importing
  `menu.song_actions` must import `menu.main_menu` first. Not yet fixed; not a reason to avoid
  importing `menu.song_actions` normally through `main.py`'s own path. Separately, several menu
  submodules are shadowed by a *function* of the same name that their package's `__init__.py`
  imports: `manage_database/resolve_duplicates.py`, `manage_database/clean_names.py`,
  `fill_missing_data/fill_missing_years.py`. A plain `from ...manage_database import clean_names`
  binds the function, not the submodule; tests that need the submodule (to monkeypatch something
  in it) must `importlib.import_module("menu.main_menu.enter_database.manage_database.clean_names")`
  instead (see `tests/test_resolve_duplicates.py`, `tests/test_review_screens.py`).
- Manage database → "Run all clean-ups and lookups in order" (`run_all_steps()` in
  `manage_database/__init__.py`) runs `RUN_ALL_STEPS`, the whole-catalog steps of that menu, in an
  order explained in the comment above it (requests → names → duplicates → swapped songs → spell
  check → what a song is → artists without songs → showcase artists → albums → incomplete albums → years / genres → lyrics → languages → Latin forms). Their order and labels are
  `constants.RUN_ALL_STEP_LABELS` (same keys); Settings → "Run all: steps"
  (`menu/main_menu/settings/run_all_steps.py`) turns them off, saved by key in `run_all_config.json`
  (`utils/common/run_all_settings.py`, only the ones off, so a new step starts on). A new
  whole-catalog step of that menu goes into both at its place, and into Help's "Keeping the
  catalog clean" text. The timer runs the working tree, uncommitted code included: a key added to
  `CLEAN_UP_STEPS` / `LOOKUP_STEPS` runs on the real catalog within minutes (a half-built
  languages step saved 2,658 songs' languages that way, 2026-11-19), so a new unattended step goes
  into `constants.AUTOMATION_STEPS_OFF_BY_DEFAULT` too until it is finished and agreed with the
  owner. Which of those steps the timer runs is Settings → "Automation" → "Steps the automation
  runs" (`automation_settings.step_on()`: saved per step, else off for the off-by-default ones,
  else as "Run all: steps" has it). The automation timer runs `CLEAN_UP_STEPS` (no internet, when the
  databases or settings changed) and `LOOKUP_STEPS` (spell check, albums, incomplete albums, years,
  genres, lyrics, languages; their own interval, only while MusicBrainz answers) - steps asking only through `prompts` -
  through `run_unattended_steps(keys)` inside `prompts.unattended()`: a checkbox list takes what
  it ticks at first when its `rule=` (a key of `constants.AUTOMATION_RULE_LABELS`, Settings →
  "Automation"; step rules start off, `AUTOMATION_RULES_ON_BY_DEFAULT`) is on, plus every item
  whose `facts=` (a dict per item of the facts `constants.AUTOMATION_QUESTIONS[rule]` lists,
  None = unknown) make one of the owner's own rules hold ("My rules": blocks "fact op value", all
  must hold, `automation_settings.user_rule_taking()`); a yes/no question answers yes the same two
  ways, else no; typing and picking return nothing, and a step marks as looked at only `prompts.decided()` items.
  What a step looked at and settled - found something, found nothing, or an answered proposal - is
  done for good (checks.db, `done_checks.py` in the Module map). A per-item question nobody answered
  (no rule took it, or the owner said no / left it empty / unticked) goes to the pending questions
  (`later=`, same entry): the step - the timer's, Run all's, mdcli's - doesn't ask nor look it up
  again until the owner answers it in Manage database → "Pending questions" (mdcli `pending
  answer`, not a second `run-all` pass). So such a step never calls `questionary` or `input()`
  outside a guard, and a new list in it passes a `rule=` (with a label saying which items it
  ticks) and `facts=` (the question and its facts in `AUTOMATION_QUESTIONS`, each of a kind of
  `FACT_OPERATORS` - a test checks) or nothing is ever taken unattended. The facts also go into the decision
  log with the owner's answers - what the owner reads to set a block's threshold - so they're
  computed for every item a list shows, and must not fail on any of them. What the lists took goes into
  `Inbox/auto_report.json` (kind `clean_up`), shown at the next start.
- `src/menu/main_menu/enter_database/manage_database/clean_names.py` (Manage database → "Clean names") — per-field song
  cleanup rules are sanitize steps run by `name_cleanup.apply_step()` (each one skipped when its
  step is off for the "stored" source). Add a rule as a step there, not another per-field loop.
  `seek_nonsense_names()` first auto-strips a known trailing junk annotation off the
  title via `name_cleanup.junk_title_fix()` (plain suffix and bracket-wrapped, e.g. "Song Music Video" or
  "Song 《Official Music Video》" -> "Song" — any bracket pair, since uploaders also use CJK ones)
  with no confirmation, then queues whatever's still blacklisted (album/title) and asks about it in
  one batch at the end - one question per artist + album for all its songs, and nothing about a
  song whose album row a store / MusicBrainz knows (`name_cleanup.from_known_release()`: an id or
  `total_tracks`; "The Anthology", "Gold" were real names asked song by song until 2026-12-08) (see the Coding conventions entry above). Its exact-phrase list,
  `TITLE_JUNK_SUFFIXES` (`constants.py`, applied by `sanitize.text.strip_trailing_junk_suffix()`),
  is shared with the YouTube playlist import, which uses it for *unbracketed* trailing junk
  ("Golden Official Lyric Video" -> "Golden"). The import's bracket-only lists
  (`YOUTUBE_TITLE_JUNK_PHRASES`/`*_MARKER_WORDS`, see `docs/agent-notes/youtube-search-matching.md`)
  stay separate on purpose: they also match marker words anywhere in a bracket, which is too loose
  to auto-apply to existing data. A new exact phrase goes in `TITLE_JUNK_SUFFIXES` once and is
  caught in both places. `resolve_unknown_artist()` still applies its
  artist/title split unconditionally (no yes/no there) but prints one summary instead of pausing
  per song. `split_artists_from_titles()` does the same for "Artists / Title"
  (`artist_reassignment.split_title_artists()`): only when the names before " / " include the
  song's main artist (its name, a synonym or the surname — "Malenczuk" of "Maciej Maleńczuk", not
  any word: "Orkiestra" of "Męskie Granie Orkiestra 2022" is a title) or the song is a
  compilation's (`COMPILATION_ARTIST_NAMES`), and every other name is an existing artist — so
  "Old Love / New Love" stays. `title_after_artists()` accepts " / " too, so files still
  tagged the old way match the cleaned song.
- `tests/` — regression tests, catalogued in [`tests/README.md`](tests/README.md) (what each file
  covers — keep it in sync with the tests). App code never imports from `tests/`.
  `tests/manual/` holds manual diagnostic scripts (real imports + live network), excluded from
  collection via its own `conftest.py`. Each calls `_sandbox.enter_sandbox()` before importing the
  app: the databases are copied into a temp folder and the app (database folder, `.env`, `debug.log`,
  `youtube_link_cache.log`, verbosity) is pointed there - a new script must do the same. Not
  redirected: `data/` and the settings files at the repo root - a script running lookups writes
  the real spell check cache and `genre_lookup_misses.json` (song ids of the copy are the real
  ones), so point those at the sandbox too when that matters.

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
  file's are files.db's `file_trims`; [handoff](docs/handoffs/recording-trims-for-musicdatabaseapp.md)). Matching keeps a track apart from the full album of the same name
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
  primary one) — see the `src/utils/database/` Module map entry — and `albums` / `album_covers`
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
  be a game or film, none ticked), and `review_version_albums()` (same file as the guesses: a
  live version's album that isn't a live release, none ticked; these four Albums lists are one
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

- `python -m pytest` runs the full suite (config in `pyproject.toml`; pytest from `requirements-dev.txt`) — ~4,400 tests, about 4 minutes, all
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

- [database-search.md](docs/agent-notes/database-search.md) — the `database_getter` search API and
  category system: why `get_artists_from_db_session()` returns alphabetical order rather than best
  match (the "Sting" → "POLKADOT STINGRAY" bug), the shared `_normalized_python_filter` fallback,
  why `search_only_categories` must never reach artist search (`KeyError: None`), and the shared
  `search_and_pick_db_object()` flow.
- [normalization-and-matching.md](docs/agent-notes/normalization-and-matching.md) — the one
  canonical `normalizer`, the three ordered fallback stages of `split_artist_title()` (used for mp3
  filename parsing via `extract_unknown_data()`, and directly for YouTube video titles), the three
  distinct `text_utils` similarity functions (and the `TypeError` from
  confusing them), why artist-name matching uses `scaled_similarity_threshold()` for short
  strings, and why a typo inside an artist name defeats the local fuzzy lookup (substring-only
  candidates) and how `LocalSongMatcher.match_similar()` works around it, and why the duplicate-song
  key keeps non-junk brackets (remixes and covers are songs of their own).
- [discovery-modules.md](docs/agent-notes/discovery-modules.md) — the genre lookups (MusicBrainz sure, Wikipedia / iTunes / Google only reviewed, misses per module), the language lookups (langdetect on the stored lyrics, measured accuracy, what it confuses), why `discoveries_manager.py`
  re-validates every fetcher's result instead of trusting each module, the `DiscoveryResult`
  contract (with the track position and the lazy tracklist behind Albums' per-run
  `AlbumTrackCache`, which writes `songs.track_number`, and the year / album type / ids the same
  answer carries, saved by Albums into empty fields - the year only from a module on for Years), why the Settings menu reads `MODULE_NAME` by static parsing, the shared headless-Chrome
  lifecycle (including the snap-Chromium `DevToolsActivePort` gotcha and `ChromeDriverLaunchError`),
  why MusicBrainz takes the earliest release and never a reissue (a release years after the
  recording first appeared anywhere), why other modules' years are held against that first
  appearance (`year_after_the_song()`: a store's date is its reissue's) and stored years checked against it (Years'
  second step, `_check_stored_years()`, one request per album only when its songs share one stored year and it isn't a compilation (by type or name), else per song, `year_checked` marker), compilation words in every language and spans of years in
  `blacklist.txt` / `is_blacklisted_album()`, the last-resort fallbacks when every fetcher is empty (soundtrack-like artist "Tekken 5 OST" →
  artist name as album; a `SINGLES_MARKER` word like "cover"/"unplugged" → `SINGLES_ALBUM`), `google_search_fetcher.py`'s two look-alike failure modes (cookie consent vs. CAPTCHA — don't
  try to evade the latter), the three kinds of fetcher (Curl / Curl + API / Selenium), API modules off by default, how
  `discovery_stats.py` counts per-fetcher invocations/successes for the Statistics menu, and the
  separate `get_release_year()` contract/config/stats for "Fill missing data -> Years" (including
  why it batch-writes a year to every song sharing an album, unlike the per-song album fetchers,
  why a project's recording without an album is looked up by its project, never its title,
  why a stored `Song.spotify_url` (set by hand or from a Spotify song request) is read before any module,
  and why `youtube_fetcher.py`'s YouTube-date years are flagged `needs_review` and reviewed by the user).
- [import-pipeline.md](docs/agent-notes/import-pipeline.md) — the MusicBrainz cost path shared by
  every importer via `utils/discoveries/import_engine.py`'s `run_import_batch()` (mp3-tag import
  and YouTube-playlist import are both just metadata builders feeding the same engine now — see
  youtube-search-matching.md for the YouTube-side builder): why MusicBrainz `check_spelling()`
  dominates, the layered defenses (DB-first shortcut, disk-backed cache, process-wide rate limiter /
  timeout / split retry in `musicbrainz_client`), why the fielded query gets only one attempt, the
  `check_spelling()` return shape, the `MBStats` run summary, why ambiguous-artist and similar-song
  matches are both queued (`pending_artist_conflicts`, `deferred_entries`) and asked about in two
  end-of-batch passes — artists then songs — instead of interrupting the import per entry, and the
  `Song.youtube_video_id` backfill an import can silently apply to an existing (not newly-added) row.
  The "Spell check existing data" menu (`check_spelling_menu()`) batches its own artist/title
  correction prompts the same way, with a `song.artist.id`-keyed dict to dedupe the shared-`Artist`-
  object rename question.
- [youtube-search-matching.md](docs/agent-notes/youtube-search-matching.md) — covers both
  directions under `src/utils/youtube/`. **Import FROM a playlist** (`import_from_playlist.py`,
  "Import data from YouTube playlist" menu item): why playlist fetching must use yt-dlp's
  `--flat-playlist` (without it, a large playlist blows past the subprocess timeout and looks like
  a hang), the Topic-channel/channel-name artist-detection fallback, the three extensible title
  cleanup word lists (`YOUTUBE_TITLE_JUNK_PHRASES`, `YOUTUBE_TITLE_JUNK_MARKER_WORDS`,
  `YOUTUBE_TITLE_JUNK_MARKER_WORDS_ANYWHERE`, now in `sanitize`) and diacritic-insensitive `strip_artist_from_title()`,
  why album-name scraping was investigated but not implemented, `SPECIAL_DESCRIPTION_CHANNELS`'
  reverse-search resolution (`resolve_special_channel_metadata()`) for channels whose titles carry
  no "Artist - Title" structure at all, and a since-fixed debug video limiter. **Search matching**
  (DB → YouTube, the older
  half of the file): why
  `manage_youtube_playlists.score_result()` is built the way it is (title-only relevance,
  containment matching, dynamic thresholds, Topic-channel/official-release awareness via `track`
  metadata, popularity/tags signals, typo tolerance, the `artists.synonyms` column for real name
  changes, a `MIN_ARTIST_RELEVANCE` floor, and `Song.youtube_video_id` as both a manual escape
  hatch for a video excluded from search results entirely and a self-populating cache — written by
  `save_video_id_to_song()` after every fresh search hit, re-validated by `is_video_id_valid()`
  before reuse, and cleared back to `None` if a stale link fails both validation and a fallback
  re-search, both logged to `youtube_link_cache.log`; see also `NO_VIDEO_SENTINEL`, the separate
  `"N/A"` annotation for "confirmed no video exists at all," set via the songs menu's "Report no
  YouTube video" or the inbox's NO_VIDEO decision; playlists leave such a song out, never
  overwriting it, and Years' YouTube date lookup and the album lookup skip it too),
  `transliteration.py`'s alternate-script
  retry for a title only findable under the other alphabet (Cyrillic↔Lacinka only so far, triggered
  when the winning pick isn't a confirmed official release, not by a relevance floor), why a collab
  track credited in the DB solely to a featured/guest artist defeats matching entirely (no scoring
  fix can help — it's a `songs.artist_id` data problem), a regression checklist of real wrong-match
  bugs it fixes, and remaining open limitations (non-Cyrillic scripts). Regression tests in
  `tests/test_youtube_search.py` are pinned to the exact expected video per song via two mirrored
  parametrized suites over the same ~36 real cases —
  `test_regression_suite_resolves_via_fresh_search` (no DB involved at all) and
  `test_regression_suite_resolves_via_db_reference` (resolving via `Song.youtube_video_id`
  instead) — so a resolution change in either path is a test failure to review, not a silent
  update. Also: the MusicDatabaseApp phone app has its own, intentionally simpler matcher for
  songs with no link here — not a port, not kept in sync.
