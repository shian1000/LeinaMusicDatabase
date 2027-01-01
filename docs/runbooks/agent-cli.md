# mdcli: commands for agents and scripts

`mdcli` does what an agent otherwise does by driving MusicDatabase's `questionary` menus in a
terminal (arrow keys, guessed cursor positions, wrapped options, prompts scrolled away, garbled
non-ASCII in a hardcopy): **Resolve new requests**, **Pending questions**, the song / artist editor, **Split joined artist names**, **Submit
database for sharing** and **Publish now** (GitHub), as commands answering in JSON.

```bash
./mdcli.sh requests list            # or: venv/bin/python mdcli.py requests list
```

- Code: `src/agent_cli/` (`main.py` the command line, `request_review.py`, `editing.py`,
  `run_all.py`, `pending.py`, `context.py` - the lock, the sessions, the questions answered unattended). A sibling of
  `src/menu/` ([ADR-0001](../decisions/0001-ui-independent-business-logic.md)): every command calls
  the functions the menus call (the review's own choice lists, `apply_dead_link_decision()`,
  `apply_field_correction()`, `run_import_batch()`, `edit_db_entry()`, `set_primary_artist()`,
  `merge_songs()`, ...), so an answer here does what the same answer in the menu does. A new
  command reuses a domain function, never SQL of its own.
- **Output:** one JSON object on stdout (UTF-8, not escaped): `{"ok": true, "command": "...", ...}`
  or `{"ok": false, "command": "...", "error": "...", "code": "...", ...}` (`code`: `locked`,
  `usage`, `not_found`, `ambiguous`, `needs_answer`, `in_use`, `bad_value`, `bad_arguments`,
  `no_inbox`, `bad_answers_file`, `migration_pending`, ...). Everything the app's functions print
  (progress, the import's summary, `song set`'s "Updated title for ...") goes to stderr - a tool
  showing both streams together shows it before the JSON, so parse stdout alone (`2>/dev/null` or
  `2>file`; `tests/test_agent_cli.py` checks it in a real process). Exit codes: 0 done, 1 refused / failed, 2 bad
  arguments, 3 the lock is held (the app is open, or the automatic pass / another mdcli / a script
  is writing - the error says which, `app_lock.lock_holder()`).
- **The lock:** a command that writes takes the automation's exclusive lock
  (`app_lock.wait_for_exclusive_lock()`) for its whole run, so it is refused (exit 3) at once while
  MusicDatabase is open and never runs alongside the automatic pass. While the pass or another writer
  has the lock it waits up to `MDCLI_LOCK_WAIT_SECONDS` (5 min), saying so on stderr; the pass makes way
  after the song its lookup is on and goes on afterwards (`app_lock.make_way()`), another mdcli doesn't.
  An app started meanwhile waits for it, like for the pass. `song show/find`, `artist show/find` and `requests status` only read and run any
  time. Every command refuses while music.db waits for a migration.
- **The timer:** `musicdatabase-inbox.timer` runs the automatic pass every 5 minutes, so a new
  request file is settled (songs added by the owner's rules) minutes after it arrives - before an
  agent has checked it. To look at requests
  first, `systemctl --user stop musicdatabase-inbox.timer` (a running pass finishes on its own),
  `start` it when done. The same pass does the daily GitHub publish: while the timer is off,
  nothing is published unless `share publish` is run.
- **Check with `song show`, not `sqlite3`:** the `music.db` in the sharing directory
  (`/media/shianman/T7/Shared/Music/Database/`) is the sharing copy, refreshed only by `share submit`
  / the automatic pass - a write made since then isn't in it (on 2026-12-03 Run all's added album
  tracks looked lost there).
- Never run it against the real databases from tests: tests use temp copies
  (`tests/test_agent_cli.py`).

## Run all (Manage database → "Run all clean-ups and lookups in order")

`run-all [--steps a,b,...] [--answers <file>]` runs `RUN_ALL_STEPS` in `RUN_ALL_STEP_LABELS`' order
(the keys there: `requests`, `clean_names`, `split_artists`, ..., `showcase_artists`, ..., `genres`, `lyrics`, `languages`,
`latin_forms`; default: the steps on in Settings → "Run all: steps"; the given order doesn't matter)
under the lock, every question answered from the file's `followups` or by the unattended defaults
(the import's split list too - no menu defaults here), as `requests answer` does. Answers `steps`:
per step `status` (`done`, or `failed` with `error` - its unsaved part undone, the next steps still
run), `seconds`, `questions` (the followups log of that step: `prompt`, `kind`, `question`, `about`,
`options`, `menu_default`, `answer`, `source`) and `taken_by_rules`; `unanswered` counts the
questions the defaults answered. A per-item question names its item in `about`
("What is this album?": `album "<title>": <artist - title (year)>; ...`), and an unanswered one
skips that item, so every album is logged. A question about an item left unanswered - by the
defaults too - goes to the pending questions (below) and its step doesn't ask about it again: answer
it with `pending answer`, not with a second `run-all` pass (since 2026-12-03; before, the lookups
offered their unanswered lists to every pass).

## Pending questions (Manage database → "Pending questions")

What a step asked about one song / artist / album and nobody answered ("no", an empty answer, an
unticked item, a cancelled list, the automation or `run-all` with no rule or answer taking it) waits in
checks.db's `pending_questions` (`done_checks.ask_later()`, the `later=` of `prompts.tick_items()` /
`ask_yes_no()` / `type_each()`); the step skips those items until each is answered.

- `pending list` - every open question, oldest first: `id`, `step` (+ `step_label`), `kind` and `ids`
  (music.db ids), `label`, `question`, `proposals` (`label`, `value`), `typed`, `saves` (how a value is
  saved, `pending_review.SAVES`; null = only `dismiss` / `again`), `answers` (what it takes), `facts`,
  `asked_at`. One whose value was filled in since, or whose items are gone, is left out (and settled at
  the next write).
- `pending answer <file>` - a JSON list (or `{"answers": [...]}`) of `{"id": <id>, "answer": ...}`, the
  answer `"dismiss"` (done, nothing saved), `"again"` (its step asks again at its next run - then
  `run-all --steps <step>`), `{"pick": <position or a piece of a proposal's label>}` or
  `{"value": "<what to save>"}`. Every answer is checked first; one that can't be applied (an unknown
  id, a value for a question that takes none, a year out of range) stops the command with nothing
  saved. Answers `answered` (`id`, `label`, `done`) and `left`. Saved through the menu's own
  `pending_review.apply_answer()`: the step's save (`edit_db_entry()`, `set_song_genre()`,
  `set_latin_form()`, `save_lyrics()`, ...), then the item marked done by its step. A long file is
  slow and holds the lock throughout (1,471 answers: 2-3 min, 2026-12-23), so run it in the
  background: another mdcli waits for it at most 5 minutes, then gets `locked`.
- `pending rules` - answers the open questions the automation's rules take by now
  (`pending_review.apply_rules()`, also run by the timer after its steps and at the start of the menu's
  "Pending questions"): a question keeps the `rule` and `facts` it was asked with (checks.db migration
  0003), so a rule turned on or one of "My rules" added later reaches it; a genre question's album /
  artist agreement is read again from the database. Answers `answered` (`id`, `label`, `value`, `rule`,
  `by`) and `left`.

Answering a long list for the owner - what went wrong when guessing (1,490 questions, 2027-01-01):
- A language read from the stored lyrics is only as good as the text: LRCLIB files other songs' texts
  under the right artist and title, in every one of its records for the song (KSU's "Martwy rok" had the
  Khasi anthem). An odd language isn't proof either: Kult's "Dziewczyna o perłowych włosach" is sung in
  Hungarian. Settle it with the official upload's description, which often holds the words, before
  saving a language or dropping the text. There is no mdcli command for lyrics: `lyrics_store.reject_lyrics()`
  / `save_lyrics()` under `app_lock.wait_for_exclusive_lock()`.
- A `duplicated_songs` label names only the kept song's artist: "Levell: keep [45111] Fantasy  <-  [2999]
  Fantasy" was Levell's and Dyé's song. Look both up with `song show` before saying yes.
- `stored_years`: MusicBrainz's first release of a title may be another recording. For a box of live
  versions take each recording's `first-release-date` from the release itself (`release/<id>?inc=recordings`).
- After `again`, give `run-all --answers` the names, not `"all"`: the step may list more items by then.

## Requests (Manage database → "Resolve new requests")

| Command | Does |
| --- | --- |
| `requests status` | The counts the screen starts with: `new_files` (new/ + valid/, not checked yet), `review_files`, `deleted_requested_songs`, `rejected_requests`, `automatic_changes_not_shown`, `menu_count` (the menu label's number). |
| `requests auto` | The automatic pass over new/ (`inbox_auto.auto_resolve()`, what the review runs first and the timer runs), under the same lock. Returns its changes, the files moved / left for review, the unreadable ones. Its report shows at the app's next start. |
| `requests list [--no-lookups]` | Every case in review/ the review would ask about, each with `case_id`, `kind`, its data, `auto_note` (the pass's "Left for you by the automatic check: ..."), `files` and `options` (a stable `key`, the menu's `label`, `preselected` - the first, questionary's default - and `params` it needs; `target` = the artist or album a correction's option names, `videos` / `keep_main` = what "both links" may pick). Videos carry `duration_s` and the start of their `description`, a song request its `request.videos`, a dead link its `dead_video`, songs their `album`, `year` and `duration_s`. Also `settled` (cases needing no answer), `unreadable` / `unsupported` files and `new_files_not_checked` (run `requests auto` first to include them). Runs the review's slow lookups (YouTube checks, MusicBrainz suggestions); the YouTube checks are kept in `auto_checks.json` (merged, the pass's facts kept) so `answer` reuses them (and saves the videos found not to play). Changes nothing in music.db. The lookups run under the lock the whole time: the videos are asked of the Data API at once (123 requests: ~0.5-1 min with MusicBrainz's answers cached; a name it wasn't asked about yet adds a request, at least a second), without the API yt-dlp takes ~5 s per song request. `--no-lookups` is fast but may offer fewer options than `answer` will - enough when every answer is a `correct`, which every song request takes. |
| `requests answer <answers.json> [--no-fill]` | Applies the answers in the review's order (dead links, found links, field corrections, whole albums to fetch, songs to add - the approved ones through one `run_import_batch()`, then the missing albums / years for them unless `--no-fill` - then the files with nothing open moved to processed/, last the requested songs deleted since). Unreadable files go to rejected/ as in the menu. A case not answered stays, with its file, in review/. |
| `requests repoint <id> <song id>` | A request settled as the wrong song (`<id>`: its row in music.db's `settled_song_requests`) is that song from now on, and so is a later request like it. Returns the `request`, the `old` and the `new` song; `not_found` for a row or song that doesn't exist. Changes only that row: a video saved on the old song is moved with `song remove-video` / `song set`. |

### Case ids and kinds

| `kind` | `case_id` | Data |
| --- | --- | --- |
| `dead_link` | `dead:<song id>:<dead video>` | `song`, `dead_video_id`, `videos` (Leina Radio's, our search's, those found bad before - each with `plays`, `stream`, `names_version_song_isnt`, `version_warning` - why it may be another recording: it names a version the song isn't, or the song is a version it doesn't name) |
| `found_link` | `found:<song id>` | as above, for a song without a link |
| `field_correction` | `field:<table>:<row id>:<column>` | `field`, `leina_radio_had`, `now`, `correction`, `error`, `warnings`, `earlier_values` |
| `song_request` | `song:<artist>\|<title>` (normalized) | `request` (artist, title, sources, length, album, year, YouTube / Spotify ids), `looks_like` (the "Looks like" readings) and `looks_like_from`, `may_be` (a song of the database it may be although nothing settled it: `id`, `artist`, `title`, `why` - else null), `may_be_doubt` (why `same_as` isn't first: the request names another known performer - else null), `full_album_offer` |
| `album_request` | `album:<artist>\|<album>` (normalized) | `request` (artist, album, year, Spotify album / YouTube playlist ids, sources) |
| `deleted_song_request` | `deleted:song:<artist>\|<title>` | `request`, `added_as` (the song deleted since) |

The ids are the keys answers are saved under in `decisions.json`, so they stay the same across
runs; one case groups every report of it, from any file.

### Option keys

| Kind | Keys |
| --- | --- |
| links | `use:<video id>` (each video offered, ours and those found bad before included), `both_links` / `several_links` (params `videos` - default both - and `main`: one of them, or `"keep"` when the reported link may stay the main one; the rest become additional videos), `paste_link` (`url`), `na` (no YouTube video, `"N/A"`), `keep` (dead links: keep the current link), `wrong_video` (found links: Leina Radio's videos are wrong for the song), `skip` |
| field corrections | `accept`, `edit` (`value` and optional `anyway: true` to save despite its warnings; for the song's / covered artist `artist` and, with several of that name, `artist_id` or `new: true`), `keep` (the current value), `rename_album`, `merge_artist:<id>`, `move_to_artist:<id>` / `new_artist` (credit only this song; `old_artist_role`: `main` / `feat` / `none` / `skip` when that artist is already on the song, `emptied_artist`: `keep` / `merge` / `delete` for the old artist left without songs), `old_video_wrong: true` (a link correction: remember the replaced video as wrong), `skip` |
| song requests | `same_as:<song id>` (only with `may_be`, then first unless `may_be_doubt`: it is that song already - settled as one found in the database, its videos saved on it, the answer recorded as added as it), `add_full_album`, `add_as:<n>` (the n-th "Looks like" reading), `add` (as asked), `correct` (`artist`, `title`, `full_album`: an explicit `true` is kept even where the review doesn't offer a full album), `reject`, `skip` |
| album requests | `fetch` (the tracklist looked up and its changes offered in one list - a `followups` entry for rule `album_tracks` answers it, else nothing is done; `left_open` when no tracklist was found), `correct` (`artist`, `album`, then fetched), `reject`, `skip` |
| deleted song requests | `reject`, `skip` |

An option a case doesn't offer, or a parameter that doesn't fit, gives that case `"status":
"error"` with what it offers - nothing guessed; the other answers still apply. An id that isn't an
open case now (answered, settled, its file gone, mistyped) is listed in `unknown_cases`.

### The answers file

```json
{
  "answers": [
    {"case_id": "dead:4601:dQw4w9WgXcQ", "option": "use:aBcDeFgHiJk"},
    {"case_id": "found:4602", "option": "paste_link", "url": "https://youtu.be/aBcDeFgHiJk"},
    {"case_id": "found:4610", "option": "both_links", "main": "aBcDeFgHiJk"},
    {"case_id": "field:songs:4601:year", "option": "edit", "value": 2021},
    {"case_id": "field:songs:4603:artist_id", "option": "move_to_artist:10", "emptied_artist": "merge"},
    {"case_id": "song:vulfpeck|dean town live", "option": "add_as:0"},
    {"case_id": "song:vulfpek|animal spirits", "option": "correct", "artist": "Vulfpeck", "title": "Animal Spirits"},
    {"case_id": "song:hey|zazdrosc", "option": "add", "artist_id": 237},
    {"case_id": "song:nobody|junk", "option": "reject"}
  ],
  "followups": [
    {"kind": "import_existing_song", "answer": true},
    {"question": "Which artist is \"Rondo\"", "answer": "#21"}
  ],
  "fill_missing": ["albums", "years"]
}
```

A song request lists `artists_named`: the database's artists going by its artist's name (or a reading's), with their
origin, number of songs and three titles. Any answer that adds the song takes `"artist_id"`: one of those ids, or
`"new"` for another artist of that name - without it a name of two artists ("Hey") is asked about by the import and the
song left out when unanswered, and a name differing only in case ("Scandal" / "SCANDAL") is the stored artist's.

A bare list is read as `answers`. With many songs added and `run-all` coming next, pass `--no-fill`: its albums and years steps look them up anyway. `fill_missing`: what to fill for the added songs, default both
(what the menu ticks at first), `false` = nothing.

### Follow-up questions

Whatever the menu would ask on the way - the import's similar artist / song ("use the one already
in the database?"), which of several same-name artists, splitting joined artist names, albums
shared with other artists, the unsure years and album guesses of Fill missing data, a picker of
some menu - never waits. The whole `answer` runs inside `prompts.scripted()`: unattended mode (what
the automation timer runs in) with the answers file's `followups` looked up first. Each question
gets:

1. the case's own parameter (`old_artist_role`, `emptied_artist`, `old_video_wrong`, `anyway`), else
2. a `followups` entry matching it - `kind` (the question's rule, e.g. `import_existing_song`,
   `import_existing_artist`, or `"<module>.<function>"` asking it, as the output shows) and / or
   `question` (a piece of its text, any case); the first match wins; a dict `{"<kind or piece>":
   answer}` works too - else
3. the unattended default, the automatic pass's: yes / ticked only where a built-in rule or one
   of the owner's rules (Settings → Automation) takes it, else no / nothing ticked / nothing
   picked / nothing typed; a question asked through `questionary` directly is cancelled (every
   caller takes that as back / skip / keep); the old artist left without songs is kept. One
   exception: the import's **split of joined artist names** ("Select the names to split", kind
   `split_artists`) takes what the menu ticks at first - a "feat." / " x " credit, or every part
   an artist already - as the owner pressing Enter would (`prompts.scripted(menu_defaults=)`;
   2026-12-02 "Mezo & Tabb feat. Kasia Wilk" had stayed one artist). Answer `"none"` to keep a
   name whole. The automatic pass itself still ticks nothing without its rule, so it doesn't
   add a requested song whose new artist that list would propose splitting (fact
   `artist_looks_joined`, "Gloria Estefan, Miami Sound Machine", 2026-12-09) unless a rule of the
   owner's for `split_artists` takes the split - it waits in the review; a duo MusicBrainz knows
   whole ("Hall & Oates", "Sonny & Cher") is added as one.

Answers: yes/no `true` / `false`; a pick - a piece of the option's text or its position; a
checkbox - `"all"`, `"none"`, `"checked"` (as the menu ticks it at first) or a list of pieces /
positions; text - the string.

A yes/no question or a pick about one item carries `about` in the output (a pick: "What is this
album?" - `album "<title>": <its songs>`, "Merge them?" - `#<id> <name> / #<id> <name>`) - for the import's "Do you wish to
use the song already in the database?" `"<artist> - <title as imported>: the song already in the
database, #<id> <artist> - <title>"`, for "... the artist already in the database?" `"<name>: the
artist already in the database, #<id> <name>"` - and its `facts`. A `question` piece matches the
question's text *or* its `about`, so answer one entry, not all of them: `{"kind":
"import_existing_song", "question": "Ticho (Fraction)", "answer": false}` or `{"question": "#4601",
"answer": true}`. A blanket `{"kind": "import_existing_song", "answer": true}` takes every similar
song - on 2026-12-02 it folded Ewa Farna's Czech "Ticho (Fraction)" into her "Cicho"; run `requests
list` / a first `answer` and read the `about`s before answering them all.

Every question reached is in the output's `followups` (`prompt`, `kind`, `question`, `options`,
`menu_default` - what Enter would take in the menu -, `answer`, `source`: `answers`, `case`,
`default`, `rule ...`), and what the rules took in `taken_by_rules`, so the caller can fix a
default afterwards (song / artist commands below) or answer it next time.

### The answer's output

`results`: per case `status` (`done`, `added` with `song_id` and `new_song`, `settled` with
`song_id` - a `same_as` answer -, `left_out` (`why` says what the import said), `rejected`, `skipped`, `error`) and what changed (`youtube_video_id` before / after,
`additional_videos`, a field's `before` / `after`, the old artist). `files`:
`moved_to_processed`, `left_in_review`, `rejected_unreadable`. `import`: the song ids added and
found. `unknown_cases`, `followups`, `taken_by_rules`.

## Songs and artists (Manual management)

Each change answers with `changes`: `{field: {"before": ..., "after": ...}}` of the song (`song
show`'s fields) or the artist.

| Command | Does (the menu's way) |
| --- | --- |
| `song show <id>` | Every field: artists with roles, album / album_id / track, year, language, genre, kind, Latin title, other titles, links, additional videos, cover, version, project. |
| `song find <words...>` | The editor's search ("name": every word in the artist or the title; `song find "Vulfpeck" "Dean Town"`), `--limit`. |
| `song set <id> <field> <value>` | `title`, `album` (another album clears the track / disc number), `year`, `language` (`edit_db_entry()`), `genre` (`set_song_genre()`, one spelling per genre), `other_titles` (";"-separated), `title_latin`, `youtube` (link / id, or `N/A`), `music_video`, `spotify`, `version` (a kind - `live`, `remix`, ... - with `--label` and `--of <original id>` / `--of none`; the title loses its marker as in the editor), `covered_title`, `translated` (`yes` / `no`, covers only), `project` (a project the dictionary has, by any of its spellings; `not_found` lists them), `track_number` / `disc_number` (from 1, a song on an album). `--clear` empties album (with album_id, track and disc number), year, genre, other titles, Latin title, links, version, covered title, project, track and disc number. |
| `song artist <id> "<name>"` | Credit the song to another artist, never renaming the shared row (`set_primary_artist()`): the one artist going by that name (its name or Latin form), `--id <artist id>`, or `--new`. Several of that name, or none: refused with the `candidates` / `similar` ones. `--old-artist-role main\|feat\|none` is needed when that artist is already on the song; `--emptied keep\|merge\|delete` for the old artist left without songs (default keep). |
| `song kind <id> song\|full_album` | `set_song_kind()` (a full album without an album gets its title as one). |
| `song cover <id> --artist "<name>\|<id>"` | `set_covered_artist()` (a name: that artist, a new one when none); `--none` = no cover of an artist; `--title "<original>"` (`-` = none); `--translated yes\|no`. |
| `song add-video <id> <video>` | An additional YouTube video (`add_additional_video()`, source `manual`); refused when it is any song's video already. |
| `song remove-video <id> <video>` | Takes an additional video off the song (`drop_additional_videos()`); the song's own link is refused (`song set <id> youtube ...` / `--clear`). There is no "make it a song of its own": remove it, then `song add ... --youtube <video>`. |
| `song trim <id> [--video <v> \| --file <files.id>] [--start <t>] [--end <t>] [--clear]` | Where the music of one of the song's recordings (its link, music video, additional videos, library files) starts and ends (`recording_trims.store_trim()`, as Song actions → "Start and end of recordings"). Without `--video` / `--file`: the recordings and their trims. Times like `0:05.5` / `3:45`; `-` = at the very start / end, left out = unchanged; `--clear` = no trim. Set here = the owner's: Leina Radio's trims never replace it (`--clear` keeps an empty row for that). A recording that isn't the song's: `not_found` with the list. |
| `song tracks <id> [--video <v> \| --file <files.id>] [--set <text file>] [--clear] [--replaceable]` | The songs inside one of the song's recordings, for a compilation in one video / file (`recording_tracklists.store_tracklist()`, as Song actions → "Songs inside a recording"). Without `--set` / `--clear`: the lists, each track with its `song_id` (null = not in the database) and `without_song`, their count. `--set` replaces the whole list with the file's: one `4:38 Artist - Title` a line, other lines passed over, a leading `*` = muted when a line says `* = muted`; songs are matched by name, one kept under the same names keeps its id. Set or cleared here = the owner's: Leina Radio's lists never replace it, except with `--replaceable` (times nobody checked by ear). |
| `song feat <id> add\|remove "<name>"` | The editor's "additional artists": `add` credits the one artist going by that name (or `--id <artist id>`, `--new` for a new one) as `--role feat` (guest, default) or `main` (co-artist) - an artist already credited gets its role changed; `remove` drops the credit (the artist stays). `add_additional_artist()` / `set_additional_artist_role()` / `remove_additional_artist()`. |
| `song add --artist "<name>" --title "<title>"` | A song the database lacks, without a request: one entry through `run_import_batch()`, as the review adds an approved request (the artist found or made, similar songs / artists and joined names asked about) - names as typed, no cleanup. `--youtube <link or id>` (refused when another song has it), `--kind full_album`, `--artist-id <id>` or `new` (whose song it is, when several artists have the name; `new` = another artist of that name), `--followups <file>` (a JSON object whose `followups` answer the import's questions, as in the answers file; else the defaults above, the split one included). Answers with the song, `new_song` (false: the import found it there) and `followups`. A song of the very names with another video is asked about (`import_existing_song`, fact `maybe_another_recording`): unanswered, the song is added on its own; `left_out` when the import left it out. |
| `song merge <dropped id> --into <kept id>` | `merge_songs()`: the kept song's empty fields filled from the dropped one (album, year, track number among them - a merge never clears a field), links, artists, references moved. |
| `song delete <id>` | A song used in playlists, moods, the library index or Leina Radio's requests is refused (`in_use`, with `merge_candidates` - merge it instead) unless `--anyway`; one Leina Radio asked for also needs `--requests reject` (it won't ask again) or `--requests keep` (its track stays outside the database for good). |
| `album fill <album id>` | Manage database → "Fill incomplete albums" for this one album (`albums.id`), looked up before or not: its tracklist's songs put on it or numbered, the ones it lacks added through the import as its artist's. `--followups <file>`: the list of changes is rule `album_tracks` (`{"kind": "album_tracks", "answer": [...]}` - the changes to take, `[]` = none, to see them first), the import's questions as for `song add`. Unanswered it takes what the menu ticks: every change, or none on an album that may be a compilation; what isn't taken waits in the pending questions. Answers with `album`, `source`, `tracks` (`was` before, `song` now, null = not added), `other_artists`, `followups`. Fails with `compilation`, `not_found` (no tracklist, or no such album) or `lookup_failed` (no source could be asked). |
| `file show <file id>` / `file set <file id> song <song id>` | A file of the music library (`files.id`; `song trim <song id>` lists a song's files): `path`, the tags' artist and title, `duration_s`, `match_source`, `song`. `set` pins it to another song (`link_file_to_song()`, `match_source` "manual"), `--clear` to no song: no later index of the library changes either. Its trim stays with the file. Leina Radio gets it with the next `share submit`. |
| `artist show <id>` / `artist find "<name>"` | The row, its song and cover counts; `find` gives the exact (normalized, Latin form too) matches and the search's. |
| `artist rename <id> "<name>"` | The row, for all its songs. Onto a name another artist has: refused with the candidates, `--merge-into <id>` merges into that one instead, `--anyway` renames anyway. The Latin form stays (`latin_form_kept`). |
| `artist set <id> origin\|name_latin\|synonyms\|showcase_hidden <value>` | `--clear` for the Latin form and synonyms; `showcase_hidden` 1 / 0 (kept off Leina Radio's showcase - the owner's decision only). |
| `artist delete <id>` | Only an artist without songs. |
| `artist split <id>... [--apply]` | Manage database → "Split joined artist names" for these artists: the proposals `find_split_candidates()` makes for them (`main`, `feat`, the parts that are artists already, `preselected` - what the menu ticks), `not_proposed` for the rest; `--apply` splits every proposal (`apply_artist_split()`: songs onto the parts, existing artists reused, the joined artist deleted once unused). A name joined by "and" may be looked up on MusicBrainz. |
| `share submit` | Settings → Server → "Submit database for sharing": the phones' global mood changes applied, the databases copied to the sharing folder. |
| `share publish [--force]` | Settings → Server → "Public database on GitHub" → "Publish now": the global mood changes applied, then `public_database.publish()`. Answers `status` (`published`, `unchanged` - nothing uploaded, `--force` publishes anyway, the menu's "Publish it anyway?"), `message`, `url` (the release); `not_set_up` (exit 1, `missing`) without `GITHUB_DB_REPO` / `GITHUB_DB_TOKEN`, `publish_failed` when the export's check or GitHub failed. |

**Clearing an album:** `song set <id> album --clear`, or `-` typed for the album in the song editor
(Manual management → Edit song → album): the album text, its row link and the track / disc number
go (`albums.clear_song_albums()`; the album row stays, like any album nobody is on). Fill missing
data → Albums may look the song up again later; a remix, edit, live or acoustic version takes only a fitting
release ([discovery-modules note](../agent-notes/discovery-modules.md)).

**Clearing a year:** `song set <id> year --clear`, or `-` typed for the year in the song editor - for
a year that belongs to another recording (a cover kept its original's, a live version its studio
album's, 2026-12-18). Years doesn't look a song it is done with up again (checks.db).
