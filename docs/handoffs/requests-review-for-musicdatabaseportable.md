# Handoff for the MDB Portable agent: Leina Radio's requests settled from the phone

**Status (2027-01-01):** built and deployed: the units are installed and the sharing server restarted. Tried from the
phone the same day: two songs added, two requests rejected. A question from the import hasn't come up yet.

Answers `docs/handoffs/musicdatabase-requests-review.md` in MusicDatabasePortable. The endpoints,
JSON and states are as specified there; this says what was left open and what differs.

## Where it is

- `src/musicdatabase_core/request_review.py`: the list, the queue and the states, in
  `Inbox/request_review.db` (SQLite). Taking an answer and withdrawing it are one transaction each.
- `src/utils/database/sharing_server.py` (`_review`): the endpoints. It never opens music.db for them.
- `src/agent_cli/phone_review.py`: the worker, called by `auto_resolve_requests.py`. It applies answers
  with `request_review.apply_answers()`, the function behind `mdcli requests answer`.
- Permission `answer_requests`, label "Settle Leina Radio's requests from MDB Portable (songs are added,
  links changed)".

## What was open

- **When the list is made:** at the end of a run, when a file in `new/` or `review/` or the saved
  answers changed since the last list, after an answer that ended in `error`, and on `refresh`. A settled case is
  taken out of the stored list at once, without a new `prepared_at`.
- **Nothing is prepared until a phone asks.** The first permitted GET creates the file and wakes the
  worker, so the first answer is `prepared_at: null` and the list follows about a minute later.
- **How it starts:** the server rewrites `Inbox/request_review.wanted`, watched by the
  `musicdatabase-inbox.path` unit; without that unit the 5-minute timer does it.
- **Batches:** links, corrections, rejections and "the same song" go in one batch. Whatever can ask the import
  something (`add`, `add_as:`, `add_full_album`, `correct`, `fetch`) and any answer with `followups` runs alone, so its questions are
  its own and its followups reach no other case.
- **Order:** answers waiting are applied before the automatic pass, and again after it. A pass that is
  running stops after the song it is on when an answer comes or the list is asked for (`blocked_by: "automation"` until then).
- `fill_missing`: none; albums and years come with the automation's lookups.
- The answers aren't written to the automation log.

## What to expect in the fields

- `videos[].plays` of a request's own videos and `dead_video.plays`: false when YouTube says the video is
  gone, else null (being listed is no proof that it plays).
- `description` is cut to 600 characters; it, `title`, `channel` and `duration_s` are null when YouTube's API
  can't be used, and `youtube` is null when nothing is known.
- `song.duration_s`: its video's stored length, else that of its library file.
- An answer whose application crashed: `error` with `code: "failed"`; mdcli's own codes otherwise.
- `worker.blocked_by` is `other` also while music.db waits for a migration.

## Deployment (the owner)

1. Settings → Server → "Setup this PC for database sharing" writes the units, `musicdatabase-inbox.path` included,
   and restarts the server.
2. Users → Permissions: `answer_requests` for the owner's account.
3. On the phone: "Sprawdź uprawnienia" on the account screen.

Tests: `tests/contract/test_contract_review.py`, `tests/test_phone_review.py`.
