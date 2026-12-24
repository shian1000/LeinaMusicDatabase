# Clean-up and lookup steps, and the automation timer

Scope: `checks.db`, pending questions, "Run all", unattended runs, Clean names.
The short index of every module is `AGENTS.md` → Module map.

## `done_checks.py` - checks.db and pending questions

`done_checks.py` — `checks.db` (a sixth file next to music.db, `migrations/checks/`, backed up
and migrated with the others, never copied for Leina Radio nor published): which step
(`constants.DONE_CHECK_LABELS` = the Run all keys plus `spelling_duplicates`, `stored_years`, `lyrics_language`) is
done with which song / artist / album, so it never looks at it again - Run all, its menu entry
and the timer alike (owner, 2026-12-02: a lookup that found nothing is done too). A step reads
`done_ids(step, kind)` before its scan and calls `mark_done()` for what it looked at once nothing
about it waits for an answer (a proposal nobody answered unattended stays unmarked); a step that
scanned every song marks the ones it has no question about with `mark_nothing_to_ask()`. Its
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
its `info`, never `event.contains()`, which goes by `id()` like the session factories' check, `song_references.py` in [catalog-songs.md](catalog-songs.md)). A song whose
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

## `name_cleanup.py`

`src/utils/database/name_cleanup.py` — Clean names' work on the stored catalog, no UI:
`apply_step()` runs one sanitize step over songs' title / artist name / album text, holding an
artist rename onto another artist's name (`hold_artist_rename()`, the artist row's own session),
plus the record-level repairs that aren't steps (`repair_polish_mojibake()`,
`compose_decomposed_letters()` for every column) and a review step's proposals
(`review_step_proposals()` / `apply_proposals()`). The menu only prints and asks.

## "Run all" and the automation timer's steps

Manage database → "Run all clean-ups and lookups in order" (`run_all_steps()` in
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
done for good (checks.db, `done_checks.py` above). A per-item question nobody answered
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

## `clean_names.py`

`src/menu/main_menu/enter_database/manage_database/clean_names.py` (Manage database → "Clean names") — per-field song
cleanup rules are sanitize steps run by `name_cleanup.apply_step()` (each one skipped when its
step is off for the "stored" source). Add a rule as a step there, not another per-field loop.
`seek_nonsense_names()` first auto-strips a known trailing junk annotation off the
title via `name_cleanup.junk_title_fix()` (plain suffix and bracket-wrapped, e.g. "Song Music Video" or
"Song 《Official Music Video》" -> "Song" — any bracket pair, since uploaders also use CJK ones)
with no confirmation, then queues whatever's still blacklisted (album/title) and asks about it in
one batch at the end - one question per artist + album for all its songs, and nothing about a
song whose album row a store / MusicBrainz knows (`name_cleanup.from_known_release()`: an id or
`total_tracks`; "The Anthology", "Gold" were real names asked song by song until 2026-12-08) (see `AGENTS.md` → Coding conventions). Its exact-phrase list,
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
