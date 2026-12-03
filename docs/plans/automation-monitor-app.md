# Plan: watching the automation from a phone

The owner's wish (2026-12-03). Point 1 is being built as MDB Portable (`../MusicDatabasePortable`):
the structured log it reads is done on this side - `Inbox/automation_log.db`, `GET /automation/runs`
/ `entries`, permission `view_automation`
([handoff](../handoffs/automation-log-for-musicdatabaseportable.md)). Point 2 is not started.

## What the owner wants

A phone app (or a part of one) for the owner to:

1. **See what the automation did, spread over time**, in a readable form: what the timer
   (`musicdatabase-inbox`) added or changed, when, grouped so that a run like 2026-12-03's - 287
   songs added from 30 albums' tracklists between 16:49 and 18:56 by the rule "Wszystkie utwory
   albumu" - reads as "these albums got these songs", not as 295 lines. A timeline by day / run,
   with each item's rule and a way into the song.
2. **Answer the questions the program leaves for the owner** from the phone (later step).

Whether it is Leina Radio (MusicDatabaseApp) or a separate app is open: today Leina Radio is for
every user, while this is the owner's only.

## What exists to build on

- `Inbox/auto_report.json` (in the sharing folder): every change the timer made, one entry per
  item - `at`, `kind` (`clean_up`, `song_request`, `found_link`, `field_correction`,
  `dead_link`), `text` (the list's label with `[rule: <name>]`), `shown` (printed at the app's
  next start). Kept since 2026-10-14. Plain text only: no song ids, step key or run id, so
  grouping by album / run means parsing `text` - a structured entry would be the first change.
- `data/decision_log.jsonl`: the owner's own answers (menus, Run all, mdcli), with the facts per
  item. The timer's unattended answers are *not* there (they go to `auto_report.json`).
- The journal of `musicdatabase-inbox.service` (`journalctl --user`): the full output of every
  run, including "Added Song '...' with id N".
- Pending questions: checks.db's `pending_questions`, answered through
  `pending_review.apply_answer()` (mdcli `pending list` / `pending answer`) - the natural thing
  for point 2 to call, through the sharing server or MusicDatabaseWired, never by writing
  checks.db from the phone. The inbox's `review/` cases (mdcli `requests list` / `answer`) are
  the other set of questions.
- The sharing server already logs users in and has permissions (`account_auth.PERMISSIONS`): an
  owner-only permission would gate these endpoints.
