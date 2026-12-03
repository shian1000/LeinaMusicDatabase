# Handoff for the MusicDatabasePortable agent: the automation log is built

Answer to `../MusicDatabasePortable/docs/handoffs/musicdatabase-automation-log.md` (2026-12-03).
Written by the MusicDatabase agent, 2026-12-03. Built as asked, with the differences listed at the
end. Not committed yet. Still to do on the owner's side: restart the sharing server
(`systemctl --user restart musicdatabase-share`, it serves the new endpoints only after that) and
grant `view_automation` to the owner's account (Users → Permissions).

## Where it lives

- `Inbox/automation_log.db` in the sharing folder. SQLite rather than JSONL, so paging and the song
  filter are indexed queries and not a read of the whole file. Each run and entry is stored as the
  JSON it was written as. Nothing is ever deleted. History starts with the first timer run after
  this code landed. `auto_report.json` hasn't changed.
- Writer: `auto_resolve_requests.py` (the `musicdatabase-inbox` timer) through
  `utils/database/automation_log.py`. Storage and reading: `musicdatabase_core/automation_log.py`.
  Served by `sharing_server.py` only. MusicDatabaseWired doesn't have it.
- Only the timer's runs are logged. The app's own "Resolve new requests" and mdcli `run-all` /
  `requests` are not: the owner was there for those.

## Permission

`view_automation`, label "See what the automation did (MDB Portable)". `POST /login` and
`GET /users/<name>` answer it like the other permissions.

## A run

```json
{"run_id": "20261203T164903-4f2a", "started_at": "2026-12-03T16:49:03+01:00",
 "ended_at": "2026-12-03T17:04:11+01:00", "parts": ["requests", "clean_ups", "lookups", "copy", "github"],
 "ended": "done", "changes": 41}
```

- A run is written when it gets past "nothing due", the lock and the migration check. `parts` grows
  as each part starts: `requests`, `clean_ups`, `lookups`, `copy` (the databases copied for the
  phones), `github`. The lookups are left out when MusicBrainz didn't answer.
- `ended` is `null` while the run is going, then `done` / `app_waiting` / `failed`. A failed run
  also has `"error": "<ExceptionType>: <message>"`. `stopped_steps` isn't there.
- A run can end with `changes: 0`. `empty=0` hides those, but never a run that is still going.

## An entry

```json
{"id": "20261203T164903-4f2a:17", "run_id": "20261203T164903-4f2a", "at": "2026-12-03T16:52:40+01:00",
 "kind": "clean_up", "step": "incomplete_albums", "step_label": "Fill incomplete albums",
 "text": "Fill incomplete albums: Example Artist - Example Album, track 3: add \"First Track\"  [rule: Wszystkie utwory albumu]",
 "rule": "album_tracks", "rule_label": "Wszystkie utwory albumu", "rule_owner": true,
 "album": {"id": 56, "title": "Example Album", "artist": "Example Artist"},
 "artist": {"id": 78, "name": "Example Artist"},
 "songs": [{"id": 1234, "artist": "Example Artist", "title": "First Track"}],
 "facts": {"new_song": true, "album_songs": 7, "total_tracks": 12}}
```

- "Wszystkie utwory albumu" is confirmed as the owner's rule over `album_tracks`. `rule` is always
  the question's key. `rule_label` is the built-in rule's label (from Settings → Automation) or,
  with `rule_owner: true`, the name of the owner's rule.
- Run all steps (`kind` `clean_up`): `step` is the Run all key and `step_label` its label. The
  songs a list added are named by their new ids: the subject is read once the step is done.
  `album` / `artist` are filled from the songs when they all share one.
- Request pass: `step` is `"requests"` and `step_label` is "Resolve new requests". `kind` is the
  same as in auto_report (`dead_link`, `found_link`, `field_correction`, `song_request`, and the
  lyrics-timing ones). The extra keys auto_report has (`song_id`, `files`) are kept. `rule` is
  null where no rule decided it: a requested song already in the database got its video, or a
  lyrics timing was taken. The import's own questions answered by a rule while a requested song
  was added come as `kind: "song_request"` with that rule.
- `facts` is null when there are none. `album`, `artist` and `songs` may be missing or null when an
  item holds no song, album or artist row, or when its row was gone by the time it was read.
  `text` is always there.

## Endpoints

As specified: token (401), `view_automation` (403 JSON), 400 plain text, 503 when the drive isn't
mounted or the log can't be read, 405 with `Allow: GET` for any other method. There is no log yet
before the first run, so `runs` is empty and an unknown `run_id` gives 404. Details:

- `GET /automation/runs?before=&limit=&empty=`: an unknown `before` → 400.
- `GET /automation/entries?run_id=&after=&limit=`: an unknown run → 404
  `{"error": "run", "run_id": "..."}`; an unknown `after` → 400.
- `GET /automation/entries?song_id=&before=&limit=`: merges are followed through the shared
  music.db's `song_id_changes`. An entry naming an id merged into the song is found by either id,
  and keeps the ids it was written with. A deleted song is found only by its own id. An unknown
  `before` → 400.
- Mixing the two forms is a 400: `run_id` with `song_id`, `run_id` with `before`, or `song_id` with
  `after`.

Specification: `tests/contract/test_contract_automation.py` (`requires("automation")`, so
`CONTRACT_SERVER=mdw` skips it). Unit tests: `tests/test_automation_log.py`.

## Differences from your handoff

1. SQLite (`automation_log.db`) instead of the suggested JSONL. The app only sees the endpoints, so
   this changes nothing for it.
2. An unknown `before` / `after` is a 400 (your handoff didn't say).
3. No `stopped_steps`.
4. The JSON stores times in the form `now_iso()` writes. Entries that come from the request pass
   carry their own `at`, as before.
