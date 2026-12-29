# Shared modules: settings, constants, cleaning, matching helpers, diagnostics, menus

Scope: `src/settings.py`, `src/config/`, `src/utils/common/`, `src/menu/`, `tests/`.
The short index of every module is `AGENTS.md` → Module map.

## `src/settings.py`

`src/settings.py` — runtime paths and env-based config (SMB creds — see `AGENTS.md` → Secrets; this machine's
folders — see `AGENTS.md` → Machine settings). `database_dir`
defaults to `src/database/` but can be overridden via Settings → Server → Database location in the menu
(persisted by `utils/database/database_location.py`); takes effect after a restart, not
immediately — why: `docs/runbooks/database.md`. `local_library_dir` is the mp3 collection
(`MUSIC_LIBRARY_DIR`), on the data drive since 2026-10-12 (an older copy on another disk is no
longer the source). Its old
`.mp3_index.sqlite3` (made by some external tool; still used by "Copy songs from storage")
stores local paths on the data drive; `files.db` ([catalog-songs.md](catalog-songs.md)) is meant to replace it.

## `src/config/constants.py`

`src/config/constants.py` — every magic number / threshold / menu label. Add new ones here;
don't inline them. In particular the `"Singles"` album sentinel ("no real parent album" — the
fetchers, the singles-marker fallback, Years' per-title lookup and duplicate resolution all
agree on it) is `SINGLES_ALBUM`; never write the literal. `PROJECT_ROOT` (the repo folder) is
the one base for every state / settings / debug file (`*_FILE` here, `.debug`, `debug.log`,
`.env`, `.secrets/`): a new one is `PROJECT_ROOT / "name"`, never a bare relative path, which
would follow the current directory — run from elsewhere, the app silently ignored the database
folder override (`tests/test_state_paths.py`).

## `src/utils/database/` - overview

`src/utils/database/` — DB access, sessions, and the search/getter layer + song/artist
**category** system. Non-obvious ordering and category gotchas (alphabetical-not-best-match
results, `search_only_categories` is song-only, shared fallback filter):
`docs/agent-notes/database-search.md`. `backup.py` / `migrations.py` / `database_location.py` —
automatic backups, schema migrations, and the database folder override, all resolved at
startup: `docs/runbooks/database.md`. `fetch_data_settings.py` — persisted cap on how many songs
a single "Fetch database data" run processes (Settings → Max songs to process per fetch),
shared across every "Fill missing data" category (Albums, Years, ...), not just albums.

## `src/utils/common/sanitize/`

`src/utils/common/sanitize/` — the one place for cleaning names before they're stored
([ADR-0005](../decisions/0005-one-name-cleanup.md)): each
cleanup a named step, every source (`mp3`, `youtube`, `request`, `tracklist`, `stored`, ...) calling
`sanitize_raw()` / `sanitize_field()` / `sanitize_metadata()` / `sanitize_changes()` (all imported
from the package). `text.py` is what a step does to a text - pure functions: the YouTube title
cleanup (the `YOUTUBE_TITLE_JUNK_*` lists, `strip_junk_suffix()`, `strip_artist_from_title()`, ...),
Clean names' `strip_trailing_junk()`, junk phrases (`strip_trailing_junk_suffix()`, shared with the
comparison keys), download-site names (`strip_site_names()`: domains in `SITE_NAME_TLDS`, the
words in `src/config/file_name_junk.txt` - the owner's list, add entries there - and Y2Mate's
id/bitrate/timestamp suffix), Polish mojibake (`fix_cp1250_mojibake()`, see `normalizer.py` below), the dangling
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

## `artist_credits.py`

`src/utils/common/artist_credits.py` — who a name or title credits, as text only: a joined artist
name read as several (`propose_artist_split()`, `SplitProposal`; `utils/database/artist_splitting.py`
turns a proposal into rows after the review) and a title's featured artists (`feat_credits()`,
`split_feat_credits()`, `strip_feat_credits()`). No database - import it from anywhere.

## `decision_log.py`

`src/utils/common/decision_log.py` — every answer the owner gives (`prompts.tick_items()` /
`ask_yes_no()`, the request review's decisions without `by`, with the pass's note) as one JSON
line in `data/decision_log.jsonl`, under the menu entry (`execute_menu_item()`) or "Run all"
step it was asked in (`decision_log.step()`): the material the owner asks new automation rules
from. Only appended, never read by the app.

## `song_entry.py`

`src/utils/common/song_entry.py` — `SongEntry`, one song as an import or a request reads it: for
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

## `title_patterns.py`

`src/utils/common/title_patterns.py` — regex pieces the title rules share, one spelling each:
`FEAT_WORD` ("feat." / "ft" / "featuring"; `FEAT_OR_WITH_WORD` inside a bracket), `BRACKETED`
("(...)" / "[...]"), `YOUTUBE_BRACKETED` / `YOUTUBE_BRACKET_PAIRS` (with "【】", "（）", "［］"),
`PIPE` ("|" and its look-alikes), `YEAR`. A new pattern of that kind is built from these, never respelt. No app imports.

## `normalizer.py`

`src/utils/common/normalizer.py` — the one canonical string `normalize()` / `compare()`. Never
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

## `text_utils.py`

`src/utils/common/text_utils.py` — similarity helpers and `check_spelling()`. Signature and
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

## `script_utils.py`

`src/utils/common/script_utils.py` — matching across alphabets: `matching_key()` romanizes both
sides of a comparison (Cyrillic incl. uk/be letters, Greek, Georgian, Hangul, kana; no
kanji/hanzi/Arabic yet, which would need new dependencies), used by `text_utils.title_resembles()`
and the fetch manager's artist check. `cyrillic_search_variant()` gives a Latin-transliterated
query a Cyrillic spelling for one more search when the rest of the entry is Cyrillic. Separate
from `utils/youtube/transliteration.py`, the precise Belarusian Lacinka used for YouTube search.
`docs/agent-notes/normalization-and-matching.md`.

## `romanize.py`

`src/utils/common/romanize.py` — `suggest_latin()`: a readable Latin form to *offer* for a
name (English-style Russian "Alyona"/"Zhuki", Ukrainian national system, Belarusian Lacinka
via `transliteration.py`, Bulgarian streamlined and Mongolian (MNS, also for Tuvan) - only by
the song's language or the artist's origin, they have no letter of their own -, Serbian Latin, Greek, Georgian, Hangul, Japanese Hepburn by `cutlet` (MeCab + UniDic:
kanji, word breaks, loanwords as spelt; kana a dictionary splits into single letters read letter
by letter) and Mandarin pinyin by `pypinyin`, Cantonese Jyutping by `ToJyutping`, loaded on first use, told apart
by kana, the song's language, the origin, or a character Japanese doesn't write; a loanword cutlet
spells as the wrong word goes into `_JAPANESE_LOANWORDS`; Arabic by `mishkal`'s guessed vowels,
basis "vowels", never ticked nor taken by the rule; Persian / Urdu → None). Never stored without the owner accepting it. Not a matching key — that's
`script_utils.matching_key()`.

## `selenium_sessions.py`

`src/utils/common/selenium_sessions.py` — one process-wide headless Chrome shared by the
fetchers that still need a browser (Spotify, Genius, Google), started by the first
`get_global_driver()`. iTunes and YouTube Music's album search use plain `requests`
(`request_pacing.RequestPacer` spaces the calls). Lifecycle rules (close in `finally`): `docs/agent-notes/discovery-modules.md`.

## `musicbrainz_client.py`

`src/utils/common/musicbrainz_client.py` — the single MusicBrainz HTTP entry point (`mb_get()`):
shared session, process-wide ~1 req/s limiter, hard timeout, split retry policy. Don't call
`requests.get` against `musicbrainz.org` from anywhere else. `music_brainz_fetcher.py`'s
`musicbrainzngs` calls are sent by it too (`_read_through_mb_get()`) — see
`docs/agent-notes/import-pipeline.md`.

## `musicbrainz_artists.py`

`src/utils/common/musicbrainz_artists.py` — `artist_on_musicbrainz(name)`: whether MusicBrainz
has an artist called exactly that (one artist search, cached in `data/musicbrainz_artists.json`,
an unanswered one None and not cached); for channel names and "A and B" credits. `conftest.py`
points its cache away and stubs its `mb_get` for every test.

## `spellcheck_cache.py`

`src/utils/common/spellcheck_cache.py` — disk cache for `check_spelling()` results at
`data/spellcheck_cache.json`, saved every 20 answers and when the process exits (`atexit`), so a
test that fills it must leave `_CACHE_PATH` where `conftest.py` put it. A lookup MusicBrainz
didn't answer is never put there (`AGENTS.md` → Performance notes); `forget_not_found()` (also its `__main__`,
`--forget-not-found`, refused while the app lock is held) drops the "no match" answers. `docs/agent-notes/import-pipeline.md`.

## `debug.py` and `trace.py`

`src/utils/common/debug.py` — diagnostics, never messages for the user (those go through
`utils/common/output.py`, see `AGENTS.md` → Coding conventions → "Output"). `slog(var)` / `mlog(message)` are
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

## `src/utils/youtube/`

`src/utils/youtube/` — YouTube playlist/download helpers, `score_result()` match ranking
(DB → YouTube), and `import_from_playlist.py` (YouTube → DB, "Import data from YouTube
playlist"). `docs/agent-notes/youtube-search-matching.md`. Whether a video plays:
`video_playability()` (yt-dlp: True / False - also "only available to Music Premium members" / None = YouTube blocked the check — rate limiting,
"not a bot" wall — never treat None as dead; first a quick run without the JS challenges, 2-4 s, and only
a video it lists no formats for is asked in full, 6-12 s and ~380 MB of deno) and `videos_exist_via_api()` (Data API, batched,
no bot wall; a region block in `YOUTUBE_REGION` counts as gone; only its False is final). `ytdlp_update.py` — once a day after the backup `main.py`
offers a newer yt-dlp from PyPI (`utils/ui/ytdlp_update_prompt.py`) and re-pins
requirements.txt. yt-dlp is installed as `yt-dlp[default]` (with `yt-dlp-ejs`) plus the pinned
`deno` package as its JS runtime, all in the venv; without deno YouTube blocks it much sooner.
Start yt-dlp only through `manage_youtube_playlists.run_ytdlp()` (`ytdlp_command()`), never a bare
`"yt-dlp"`: this machine has none on the system PATH, so outside an activated venv
(`venv/bin/python main.py`) a bare call fails; it takes the venv's yt-dlp and puts `venv/bin` first
on PATH so yt-dlp finds the venv's deno (a test checks no other `subprocess.run(` in those modules).

## `src/utils/ui/menu_utils.py`

`src/utils/ui/menu_utils.py` — shared menu flows, including `search_and_pick_db_object()`. Reuse
it for "search then resolve to one DB row" rather than re-duplicating.
`docs/agent-notes/database-search.md`.

## `src/menu/`

`src/menu/` — the terminal menu tree (presentation + workflow wiring). Main menu → Help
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

## `tests/`

`tests/` — regression tests, catalogued in [`tests/README.md`](../../tests/README.md) (what each file
covers — keep it in sync with the tests). App code never imports from `tests/`.
`tests/manual/` holds manual diagnostic scripts (real imports + live network), excluded from
collection via its own `conftest.py`. Each calls `_sandbox.enter_sandbox()` before importing the
app: the databases are copied into a temp folder and the app (database folder, `.env`, `debug.log`,
`youtube_link_cache.log`, verbosity) is pointed there - a new script must do the same. Not
redirected: `data/` and the settings files at the repo root - a script running lookups writes
the real spell check cache and `genre_lookup_misses.json` (song ids of the copy are the real
ones), so point those at the sandbox too when that matters.
