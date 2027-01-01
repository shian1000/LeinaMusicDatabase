# Database: backup, restore, migrations, and sharing

Engine: SQLite via SQLAlchemy, two separate database files under `src/database/` (gitignored —
see `AGENTS.md` → Database safety before writing to either directly). Why two files and their
schemas: [`../data-model.md`](../data-model.md). Which layer is allowed to execute SQL:
`AGENTS.md` → Architecture boundaries (`src/utils/database/` only).

## Why this exists

The schema changed by hand at least 3 times in the project's history (`album`, `origin`,
`synonyms` columns were all added to already-existing tables — visible as `# NEW` comments in
`datatables.py`'s git history) with no record of which `.db` copies got which change. Meanwhile
`src/database/archive/` accumulated 200+ manually-made timestamped backups with no automation
behind them — a purely manual habit. This page describes the two pieces that replace both of
those with something repeatable: automatic backups (`src/utils/database/backup.py`) and a minimal
forward-only migration runner (`src/utils/database/migrations.py`).

## Database location

`Settings.database_dir` (`src/settings.py`) defaults to `src/database/`, but can be overridden
from the terminal UI: Settings → Server → Database location → Change database folder (browse via
`open_file_browser_terminal()` or type a path). The override is persisted to
`database_location_config.json` at the project root by `utils/database/database_location.py`;
"Reset to default" deletes that file.

**The change only takes effect after restarting the app, never immediately.** This isn't a UI
shortcoming — it falls out of the import graph: `music_db_manager.py`, `tag_db_manager.py`,
`backup.py`, and `migrations.py` all snapshot `Settings.database_dir` into module-level constants
(`BASE_DIR`, `DB_PATH`, `ARCHIVE_DIR`, `DB_FILES`, `ENGINE`) the instant they're first imported —
and that import already happens while `menu.main_menu` is being imported to build the main menu's
action map, i.e. before `main()` even runs, regardless of which menu item the user ends up
picking. Deferring those imports so they only happen inside "Enter database" was considered and
rejected: Python caches imported modules, so it would only work the *first* time in a session
(before "Enter database" has ever been visited) and would silently skip the daily backup/migration
run on any session that never opens the database menu at all.

## Backups

`backup_databases(reason)` copies every existing DB file (plus every user's `user.db`, see
Users' databases below) into `src/database/archive/`, named
`<name>.<YYMMDD-HHMM>.db` (or `_2`, `_3`, ... if that exact name is already taken — two backups
can legitimately happen a few milliseconds apart, see below). It uses SQLite's **online backup
API** (`sqlite3.Connection.backup()`), not a plain file copy, so it's safe even while the app
holds an open connection to the source file.

Cost: measured at ~2ms per database at this project's current sizes (a few hundred KB each) — the
whole thing is called synchronously and unconditionally; there was no need to make it async or
background it.

Two automatic triggers, both wired into `main.py`:

1. **Once per calendar day, at startup** — `backup_if_needed_today()`. Checks `archive/` for a
   file matching today's date before doing anything; a no-op on every startup after the first one
   that day. Failures here are logged and swallowed — a backup problem must never block the user
   from opening the app.
2. **Immediately before applying any pending migration** — inside
   `migrations.run_pending_migrations()`, unconditionally, even if today's backup already ran.
   Failures here are **not** swallowed: if the pre-migration backup fails, the migration does not
   proceed.

There is no retention/pruning yet — the archive only grows. At current DB sizes and one
backup/day this is on the order of tens of MB/year, which isn't worth solving pre-emptively; if it
becomes a real problem, add pruning as its own small tool rather than baking a retention policy
into the backup call.

### Manual backup

From the app: Settings → Server → "Back up database now" (`backup_database_now()` in
`src/menu/main_menu/settings/__init__.py`), which just calls `backup_databases(reason="manual")`.

From a shell/script:

```python
from utils.database.backup import backup_databases
backup_databases(reason="manual")
```

### Restore

There's no restore tool (a destructive operation like this benefits from a human doing it
deliberately, not a script). To restore an archived snapshot:

1. Confirm the app isn't running: `python tools/db_inspect.py` (first line, read from the app
   lock). Close it first if it is.
2. Copy the chosen file over the live one, e.g.:
   `cp src/database/archive/music.260910-1200.db src/database/music.db`
3. If the snapshot predates a migration that's since landed, the next `python main.py` run will
   detect and apply the pending migration(s) automatically (and back up again first) — you don't
   need to replay them by hand.

## Sharing with the mobile app

The MusicDatabaseApp phone client (separate Flutter repo, `../MusicDatabaseApp`, its
`docs/decisions/0002-database-download.md`) downloads the databases once a day over VPN.
The user enters a **folder URL** (`https://<address>:<port>/`) and the app fetches exactly
`<url>/music.db` and `<url>/tag.db` (and, from 2026-10-12, `<url>/files.db` — the music library
index; the app side is being told). It rejects anything that doesn't start with the
`SQLite format 3` header (keeping its previous copy) and swaps the two files as a pair. That
contract (the port — `SHARING_PORT`, default `SHARING_HTTP_PORT` = 8002 — and both file names) is
relied on by the app, so agree any change with the app side first. Port 8001 is taken by the APK share.

The app also reads the files' contents directly: the `songs` / `artists` /
`additional_song_artists` tables and `songs.youtube_video_id` (video id = linked, `"N/A"` =
confirmed no video, NULL or `""` = unknown). For songs with no value it may find a YouTube link
itself; that stays on the phone and is dropped once a downloaded `music.db` has its own value. So
when adding a migration that touches those tables, or changing what `youtube_video_id` can hold,
check the app side too. Phone-found data comes back as requests through the server's inbox (below)
and is reviewed here, never applied blindly. See [ADR-0003](../decisions/0003-phone-client-fills-gaps.md).

**Copying** (`utils/database/sharing.py`) puts every file in `backup.DB_FILES` (music, tag,
files) in `Settings.sharing_dir`
(`SHARING_DIR` in `.env`, either on the system disk or on an external drive mounted at
`SHARING_DRIVE_MOUNT`; see `.env.example`, or set both in Settings → Server → "Folders and
network", read at the next start):

- Automatically once a day in `main.py`: after a *successful* daily backup, the startup
  migrations and the library scan (`scan_library_quietly()`, then `share_databases_quietly()`;
  both log and swallow every failure). The pre-migration backup does not trigger it.
- On demand: Settings → Server → "Submit database for sharing" (`share_databases()`), which prints where
  and when, or the error.
- It uses the online backup API into `music.db.tmp` / `tag.db.tmp` in the same folder. Both temp
  copies are made first, then both are `os.replace()`d in, so a download in progress never gets
  half a file and the pair comes from one moment. Temp names must never be `music.db`/`tag.db`.
- Where the folder may be is one rule, `settings.sharing_dir_available()`, shared by sharing,
  users and the inbox (and mirrored in the server's `data_available()`):
  - **On an external drive** (`SHARING_DRIVE_MOUNT` set — the owner's: an exFAT drive,
    automounted at login, not in fstab): usable only while the mount point is mounted.
    Otherwise the copy raises `SharingUnavailableError` and never `mkdir`s — creating the folder
    under an empty mount point would fill the system disk instead of the drive.
  - **On the system disk** (`SHARING_DRIVE_MOUNT` empty, e.g. a friend's one-disk PC): usable
    when `SHARING_DIR` exists and is writable. The app never creates it on its own (a typo
    mustn't become a folder); "Folders and network" offers to create it when it's set.
  - With `SHARING_DIR` unset it's the same error, and users, the inbox and mood changes are
    unavailable too (`drive_unavailable_message()` names which of the three cases it is).
- The service gets `--mount` only with a drive; without it the server answers 503 while
  `--dir` is missing, as it does for an unmounted drive.

**Serving** (`utils/database/sharing_server.py`) is a stdlib-only script run on the system
`python3` by the systemd user units `musicdatabase-share.service` + `.timer` in
`~/.config/systemd/user/`. Settings → Server → "Setup this PC for database sharing"
(`install_sharing_service()`) writes them; re-running it overwrites the units and restarts the
server. Tests: `tests/test_database_sharing.py`. The same menu first offers the step-by-step
setup (`utils/ui/sharing_wizard.py`, logic in `utils/common/sharing_setup.py`, tests
`tests/test_sharing_wizard.py`): the four `.env` keys one at a time (saved like "Folders and
network", only when a new value is picked), then — after restarting the app with
`main.py --continue-sharing-setup`, since `Settings` reads `.env` at start — the addresses it
will listen on (`listening_plan()`), the first copy, the first user, the units (`service_unit_current()`: the installed unit equals
what would be written now) and lingering, and a summary with the phone's addresses (a `HEAD
/music.db` on each tells serving / no copy / 503 / not answering).

- Only `GET`/`HEAD /music.db`, `/tag.db` and `/files.db` are served (`SHARED_FILES`). A change
  to that list needs `systemctl --user restart musicdatabase-share` — the running server read
  the script at start. Everything else is a 404 with no
  directory listing; this is why plain `python -m http.server` is not used. `Cache-Control:
  no-store` is set. The other files it serves are the library's audio files, below.
- **Who in the log (2026-11-05):** a request's journal line has the user of a valid token in the
  `authuser` place: `<address> - <user> [<date>] "GET ..." 200 -`, and `-` without one (databases,
  library files, a bad token). Never the token itself.
- **Library files (2026-10-14):** `GET`/`HEAD /library/<files.id>` serves one file of the music
  library, so Leina Radio can play a song from the server (its source "Serwer"). The service
  gets `--library` = `Settings.local_library_dir` (`files_index.local_library_path()`; left out
  for an `smb://` library, and then every `/library/...` is a 404). The id is looked up in the
  **shared** `files.db` copy, the one the phone downloaded, opened read-only and `immutable` per
  request. No token, the same reach as the databases (the owner's choice, 2026-10-14).
  - Safety: the path never comes from the request. A row's path is resolved with `realpath`
    and must stay under the library's real path, so a `..`, an absolute path or a symlink out
    of the library is a 404 and is never opened. Only `LIBRARY_AUDIO_EXTENSIONS` (the server's own
    copy, kept equal by a test) and only regular files. No directory listing.
  - One byte range per request (`bytes=a-b`, `a-`, `-n`) → 206 + `Content-Range`. Several
    ranges, or a malformed header, → 200 with the whole file. A range starting past the end →
    416 with `Content-Range: bytes */<size>`. Copied in 64 KiB chunks.
  - 404 unknown id, not an id, file gone / not audio / outside the library, no shared `files.db`;
    503 data drive not mounted or the library folder missing. `Cache-Control: no-cache`, since a row keeps
    its id when the file's contents change.
  - The player drops the connection on every seek or skip; a hang-up mid-body ends that request
    quietly (nothing in the journal) and a stalled reader is cut off after 60 s.
- **Lyrics (2026-11-12):** `GET`/`HEAD /lyrics/<songs.id>` → 200 JSON `{"song_id", "plain",
  "synced" (LRC or null), "instrumental", "source"}` from the **shared** `lyrics.db` copy, which the
  sharing copy makes with the others but the server never serves whole (not in `SHARED_FILES`:
  ~25 MB, and the phone needs one song at a time). An id merged since the phone's music.db is
  followed through the shared music.db's `song_id_changes` (`song_id` in the answer says which
  song it is). 404: no lyrics, a deleted song, no `lyrics.db`, not an id - Leina Radio then looks
  the lyrics up on LRCLIB itself, as before; 503 data drive not mounted or `lyrics.db` unreadable.
  No token, like the databases. Filled by Fetch database data → Fill missing data → "Lyrics"
  (`docs/data-model.md` → `lyrics.db`). Never published on GitHub (the lyrics' licence).
  Since 2026-12-03 an answer with synced lines also has `"synced_hash"` and `"offsets"`
  `{"youtube:<video id>" / "server:<files.id>": ms}`: Leina Radio's lyrics timing per recording,
  sent in requests' `lyrics_offsets` table and settled by the automatic pass without review
  (`utils/database/lyrics_offsets.py`, below; [handoff](../handoffs/lyrics-offsets-for-musicdatabaseapp.md)).
- It listens on the addresses below, one socket each, with the same handler and port
  (`SHARING_PORT` in `.env`, default 8002, passed as `--port`):
  - **VPN** (`SHARING_VPN`, 2026-10-22, any provider): `tailscale` — the address from
    `tailscale ip -4` (the owner's setup; the unit gets no flag, so units from before the key stay
    the same; without Tailscale installed its socket just keeps waiting); empty or `off` —
    `--no-tailscale` (empty meant `tailscale` until 2026-10-22 — the owner's rule: nothing is
    listened on unless chosen, and Tailscale is never assumed);
    an interface name (`wg0`, `tun0`, ...) — `--no-tailscale --vpn-interface <name>`, its private or
    100.64.0.0/10 address (`vpn_interface_ipv4()`, never a public one).
  - **LAN:** the private IPv4 address of the interface named in `Settings.sharing_lan_interface`
    (`SHARING_LAN_INTERFACE` in `.env`, e.g. `enp2s0`, passed as `--lan-interface`). The phone uses it on the home Wi-Fi and silently falls
    back to the remote address when it doesn't answer.
  - **Chosen addresses** (2026-10-21): `SHARING_ADDRESSES` in `.env`, comma-separated, each as
    `--address` — any other address of the PC. Bound exactly as given.
  - With none of them the server exits with code 2 instead of serving nobody; the setup doesn't
    offer to install it then. How the phone reaches an address is the user's choice — the setup,
    Help and README describe the options and recommend none (owner's rule).
  - The server was Tailscale-only at first. Adding the LAN address on 2026-10-10 was a deliberate
    widening, not a workaround: anyone on the home network can now download the two files
    (read-only, nothing else).
  - The interface is chosen by *name*, not as "the first private address", because `docker0` /
    `br-*` bridges also have private addresses and must never be exposed. A public or
    Tailscale-range address on that interface is rejected.
  - Each socket waits and retries every 10 s in its own thread until its address exists. A
    missing LAN address never delays the Tailscale socket, or the other way round.
  - It never binds to `0.0.0.0` unless the owner puts it in `SHARING_ADDRESSES` (the setup warns).
  - The phone has the LAN address typed in (the server's address on that interface, from DHCP). If the router hands out a
    different one, local access quietly stops working; the fix is a DHCP reservation on the router.
  - A firewall on the PC (e.g. `ufw`) must let the port in from where the phones connect; the
    setup says so.
- HTTPS (2026-11-04, `SHARING_TLS`, empty = on; `off` = plain HTTP as before): every socket
  serves TLS (`--tls-dir`, `constants.SHARING_TLS_DIR` = `.secrets/sharing-tls/`, never
  committed). On its first start the server makes its own certificate with `openssl` (EC
  P-256, 10 years; the key and folder this user's only) and prints its **code** in the journal:
  the certificate's SHA-256 in base32, first 12 characters, `XXXX-XXXX-XXXX`
  (`certificate_code()`). The setup and Settings -> Server -> Setup show the same code
  (`sharing_setup.certificate_code()`). Leina Radio shows the code the first time it meets the
  server ("Czy to Twój serwer?"), the owner compares and confirms, and the app pins that
  certificate (the app's ADR 0015). Why not a public certificate: the server has no public name
  on the home network. Why at all: logins, tokens and users' playlists went in the clear on the
  home Wi-Fi. Each handshake runs in the connection's own thread with a 15 s limit
  (`SharingServer`), so a client that never finishes it holds nothing else up, and a failed one
  (a plain-HTTP client) is dropped quietly. **A new certificate** (the folder deleted) means every
  phone must forget the old one (Leina Radio: Ustawienia › Serwer › Zapomnij) and confirm the new
  code. An older Leina Radio, without pinning, can't connect over HTTPS: update the app with the
  server.
- Host header (2026-11-03, DNS rebinding): a request is answered only when its Host is an IP
  address, `localhost`, the machine's host name (`socket.gethostname()`) or its Tailscale
  MagicDNS name (`tailscale status --json`, asked each time a socket comes up, so a name Tailscale
  gets later is added then); with no Host at all (HTTP/1.0) too. Anything else gets
  `421 Misdirected Request` before any handler runs, and one line in the journal. Why: a web page
  can point its own domain at this server's address, and a browser on the home network or the
  tailnet would then send its requests here with that domain as Host. Leina Radio uses the
  address, so it's unaffected; a client using another name (a DNS entry on the router, say) needs
  that name added in `main()`.
- Connections (2026-11-04): a client that connects and sends no request (or stops mid-headers)
  is dropped after 60 s (`REQUEST_SOCKET_TIMEOUT`, the handler's `timeout`, set on the socket when
  the connection starts; downloads, streaming and uploads keep their own 60 s). At most 64
  connections are served at once over all sockets together (`MAX_CONNECTIONS`, one
  `BoundedSemaphore` in `CappedHTTPServer`, which `SharingServer` extends); one more is closed at
  once, before it gets a thread, with one journal line per run of refusals. Why: before, 50 idle
  sockets held 50 threads for ever.
- Tokens before bodies (2026-11-04): every `--users` route and a signed inbox upload check the
  token (after the mount check, so an unmounted drive is still 503) before reading the body, so a
  stranger's 8 MiB never gets read: 401 / 403 come on the headers alone, with `Connection: close`
  (a body left unread can't be followed by another request). The order of answers for a valid
  token is unchanged (411 / 413 / 400).
- If the data drive is unmounted it keeps running and answers 503, so the phone retries the next day.
- `Restart=always`, not `on-failure`: on 2026-10-10 a stray SIGTERM (something killing whatever
  was on port 8002) stopped it for good, because `on-failure` treats a clean SIGTERM as success.
  `systemctl --user stop` still stops it normally.
- `RestartPreventExitStatus=2`: exit code 2 is a setup error ("No address to serve on", a bad
  argument), which a restart can't fix - it stays failed instead of restarting every 10 s (Elosy,
  2026-10-22). The setup never writes such a unit anyway: `install_sharing_service()` refuses when
  the settings MusicDatabase started with give no address, and "just install the service" asks for a
  restart first when `.env` changed since start-up (the unit is written from the settings read then).
- The timer uses `OnStartupSec=1min`, counted from the user's systemd manager start. With
  `Linger=no` (the owner chose this on 2026-10-10) that means one minute after login, not after
  boot. That's fine here because the machine logs into GNOME, and the data drive is only mounted after login
  anyway.

**Requests from the phone (inbox, 2026-10-13).** The phone keeps an outbox of requests (app ADR
0005, format in the app's `docs/handoffs/musicdatabase-outbox.md`) and sends each as one SQLite file:
`PUT /inbox/[<user>_]YYYY-MM-DD_HH-MM-SS_NNN.db` on the same port and addresses. The service runs
with `--inbox` = `Settings.phone_inbox_dir` (`.../Database/Inbox`):

- The server stores it in `Inbox/new/`, written as a dot-named `.part` file and `os.replace()`d
  in. It never overwrites and never serves inbox files back (a GET is a 404). Answers: 201 stored,
  200 the same file is already in `new/`, `valid/`, `review/` or `processed/` (a resend), 409 another file under that
  name, 400 bad name or not SQLite, 411 no `Content-Length`, 413 over `PHONE_REQUEST_MAX_BYTES`
  (1 MiB), 429 too many requests without logging in (below), 507 inbox full, 503 data drive not
  mounted (nothing is created then). Checked in this order: name, drive, token, the unsigned
  rate limit, then the body (length, SQLite header) and the room.
- **Inbox limit:** while the files in `new/`, `valid/` and `review/` total `PHONE_INBOX_LIMIT_BYTES` (100 MiB,
  the owner's choice) nothing more is taken; the phone keeps the request and retries later. Settling
  a file moves it to `processed/`, which frees the room; `processed/` doesn't count. A resend of a
  file in any of the three folders is a 200.
- **Unsigned requests (2026-11-04, owner's decision to keep them):** a name without a user part
  is limited to 30 uploads per hour per client address (`ANONYMOUS_UPLOADS_PER_WINDOW`,
  `UploadLimiter`, in memory like the login lockout: 429 + `Retry-After`; every try counts, a
  resend too), and such files may fill at most half the inbox limit (`ANONYMOUS_INBOX_SHARE`,
  counted by name in `new/` + `review/`; 507 "inbox full for requests without logging in"), so a
  logged-in user always has room.
- Reading a request file (`inbox_requests.read_request_file()`): `mode=ro&immutable=1` and
  `PRAGMA trusted_schema=OFF`, so a file's own views and triggers can't call functions with side
  effects. That's the only place a phone's SQLite file is opened; `request_packages.py` only
  checks the header before putting a file in `new/`.
- Anyone on the home network can send a request, the same trust as downloading. That's why the
  name, size and header checks are there, and why a request only ever reaches the database through
  the review below, or through the automatic pass in the narrow cases it may settle.
- **Lyrics timing (2026-12-03):** a file's `lyrics_offsets` rows are taken into lyrics.db's
  `waiting_lyrics_offsets` by the automatic pass and settled there at every pass, never asked
  about: stored per (song, recording) when the song's synced lines are the ones the offset was set
  against, LRCLIB's record fetched and stored first when Leina Radio's lines came from LRCLIB and
  MusicDatabase has no lyrics of its own (the Lyrics step's checks), else dropped; a song not in
  music.db yet waits for its song request (90 days at most). Each stored offset is a line of
  `auto_report.json`; dropped ones are only in `debug.log`'s `mlog()` lines. The timer skips its
  run while lyrics.db, like music.db, waits for a migration. Rules: `utils/database/lyrics_offsets.py`.
- **Start and end of recordings (2026-12-18):** a file's `recording_trims` rows (where a video's /
  library file's music starts and ends) from a logged-in user with the `edit_recording_trims`
  permission (Users → Permissions; anyone else's are dropped) are taken into `Inbox/recording_trims.json` by the
  automatic pass (latest `set_at` per recording) and stored in music.db's `youtube_video_trims` /
  files.db's `file_trims` for a recording a song has, while Settings → Automation's rule
  "Requests - start and end of a recording, songs inside it" is on; off, they wait for the owner at the end of
  "Resolve new requests" (ticked = saved, the rest dropped on a yes). A requested song's video
  waits for its request (90 days at most), a rejected one is dropped. A bad row (kind, id shape,
  negative / reversed / past-the-length times) sends the whole file to `rejected/`. The owner sets
  them in Song actions → "Start and end of recordings" or `mdcli song trim`; those are never
  replaced by Leina Radio's (`set_by_owner`, a cleared one kept as an empty row). Each stored trim is a
  line of `auto_report.json`. Rules: `utils/database/recording_trims.py`.
- **Songs inside a recording (2027-01-01):** `recording_tracklists` rows (a compilation's list: which
  song starts when) go the same way as the trims above - same permission, rule, waiting file (keys
  `tracks:...`) and review - into music.db's `youtube_video_tracks` / files.db's `file_tracks`, each
  replacing the recording's whole list. The owner's side: Song actions → "Songs inside a recording"
  or `mdcli song tracks`. Entries without a song are matched again after each import that added
  songs. Rules: `utils/database/recording_tracklists.py`.
- **Automatic pass (2026-10-14)** — `utils/database/inbox_auto.py`, run by the `musicdatabase-inbox`
  systemd user timer (`auto_resolve_requests.py` at the repo root, the venv's python with
  `venv/bin` on PATH for yt-dlp/deno; installed with the sharing service by
  `install_sharing_service()`), and by "Resolve new requests" itself before asking. Since
  2026-11-13 the timer wakes every `INBOX_AUTO_TICK` (5 min) and each run does only what
  Settings → "Automation" makes due (`utils/common/automation_settings.py`: new requests every
  15 min, the GitHub publish every 24 h by default, both in minutes; last runs in
  `data/automation_state.json`, GitHub's from `public_database.json`'s last attempt), so an
  interval changes without rewriting the unit. Order: the pass; the clean-ups (Run all's
  `UNATTENDED_STEPS`, nobody asked - each checkbox list takes what it ticks at first when its rule
  is on, see AGENTS.md → Run all; only when music.db, tag.db or the automation / Run all / name
  cleanup settings changed since their last run, `files_changed()`; ~10 s on the catalog), and
  the lookups (spell check, albums, years, genres, lyrics; their own interval, default 15 min
  counted from their end - a run of them outlasts it, so the next one used to follow at once -,
  skipped while musicbrainz.org can't be reached; at most "Max songs to process per fetch" songs
  and Settings → "Automation"'s minutes per step - 3 by default -, a proposal no rule took waits
  in Manage database → "Pending questions" and isn't looked up again until it is answered there); an app starting during a run waits only for the song
  a step is on (it holds `.musicdatabase.waiting` while it waits, the steps ask
  `app_lock.app_waiting()` per song and stop, the GitHub publish is left to the app); mdcli waiting to
  write (`.musicdatabase.writer`) gets the databases the same way between two steps, and the run goes
  on with the next one (`app_lock.make_way()`; not given back in 3 min or an app open = the run ends);
  the copy for Leina Radio when a database file changed during the run; then `publish_if_due()`; everything skipped while the app is open (the app
  publishes at start when due). Each kind of change the pass makes on its own is a rule there
  (`constants.AUTOMATION_RULE_LABELS`: dead link, found link, field correction - on by default -
  then one or two per clean-up step, off by default; `rules` in `automation_config.json`); a
  request rule turned off leaves its cases in `review/` with a note saying so. Besides the
  built-in rules, "My rules" holds the owner's own (`user_rules` in `automation_config.json`):
  for one question of `constants.AUTOMATION_QUESTIONS`, blocks "fact operator value" (numbers
  `>= <= = !=`, yes/no `is`, texts `is / is not / contains / doesn't contain`, normalized), all of
  which must hold; a fact unknown for an item never holds, a rule without blocks never does. The
  request pass asks its own questions there (2026-11-13): a dead link, a found link, a field
  correction and a song to add (`song_request`), each case's facts kept in `auto_checks.json` and
  logged with the owner's answer. A blocker no rule overrides: for links nothing checked or no
  video to put in; for a song to add an artist name several database artists go by - name, Latin
  form or a transliteration, case aside, in any alphabet (2026-12-01: the Lithuanian "Rondo" was
  credited to the Russian "Рондо", Latin form "Rondo"; "Beck" / "BECK" the same) - the note
  naming them ('several artists go by "Rondo": Рондо (#307), Rondo (#5113)',
  `import_engine.same_name_artists()`), and the import (in the review too) asks which of them it
  is or "A new artist", never picking one unattended (the entry is left out); one artist found
  only by its Latin form or a transliteration is still taken unasked; for corrections a value that can't be stored, the song gone, the row no longer
  the song's, several artists of that name or one credited already, a rename that merges artists
  or albums, a video found bad or not checked. A song a rule takes is added through
  `run_import_batch()` inside `prompts.unattended()`: its "use the similar song / artist?"
  questions are `import_existing_song` / `import_existing_artist`, answered by the owner's rules
  for them, else no (a new song or artist - require `closest_song_of_artist_score` (not
  `closest_song_score`, mostly the title across all artists) / `artist_known` in the
  `song_request` rule to keep that from happening). When MusicBrainz couldn't be reached (503s,
  timeouts) the `musicbrainz_*` facts are unknown, so no rule holds on them, and the note says
  MusicBrainz couldn't be reached; such an answer isn't cached (`check_spelling()` gives `found`
  None, `spelling_lookup_failed()`), the next pass asks again. Until 2026-11-25 it was cached as
  "not on MusicBrainz" (AURORA's "Forgotten Love"; 130 such entries): to ask again about every
  cached "no match" answer once, with the app and the automation closed, run
  `cd src && ../venv/bin/python -m utils.common.spellcheck_cache --forget-not-found`
  (it refuses while the app lock is held). The `add_songs` permission is only a fact. The owner's answers (no `by` in `decisions.json`) go into the decision log with the
  pass's note, `data/decision_log.jsonl` (`utils/common/decision_log.py`), as do every
  `tick_items()` / `ask_yes_no()` answer, under the menu entry or "Run all" step they were asked
  in - the material for new rules; only appended, the app never reads it.
  A readable file first moves from `new/` to `valid/` (`read_new_requests()`, ADR-0006), and only what's in
  `valid/` goes further. The pass settles what needs no answer, replaces a dead link only when the
  phone's suggestion and our own search found the same video and it plays here, and saves a field
  correction only when the newest report came from a logged-in user with the `apply_corrections`
  permission (Users → Permissions; the file name's user part, which the server verified) and
  nothing needs a judgement (`field_correction_verdict()`: storable, unchanged since the phone's
  copy, no other value asked for, the song still has that title / artist / album, no artist or
  album twin, no "rename the whole album" alternative). Everything else gets a note (why) in
  `Inbox/auto_checks.json`, together with its YouTube check, and its file goes to `Inbox/review/`;
  the review shows the note and reuses the check for `INBOX_CHECK_MAX_AGE_HOURS` (24 h). What it
  changed is in `Inbox/auto_report.json`; `main.py` prints the entries not shown yet at startup, and
  the review screen lists them all. `decisions.json` entries it wrote carry `"by": "auto"`.
  The timer (`auto_resolve_requests.py`, not the app's own pass) also keeps every run that had
  something to do, with its changes, in `Inbox/automation_log.db` for the owner's MDB Portable
  (`musicdatabase_core/automation_log.py` stores and reads it, `utils/database/automation_log.py`
  turns the changes into entries: run, step, rule - built-in or the owner's, with its name - the
  facts, and the songs / album / artist with their ids and names as they were). Served by the
  sharing server only, at `GET /automation/runs` and `GET /automation/entries` (paging and errors:
  its docstring; `tests/contract/test_contract_automation.py`), to users granted `view_automation`.
  Kept since 2026-12-03, never pruned; `auto_report.json` is unchanged beside it.
  The owner's answers sent from MDB Portable wait in `Inbox/request_review.db` and are applied by the same
  timer script, at once when the `musicdatabase-inbox.path` unit is installed (it watches
  `Inbox/request_review.wanted`); [handoff](../handoffs/requests-review-for-musicdatabaseportable.md).
  The `apply_corrections` permission is a user's (account.json), not a device's. Leina Radio
  shows nothing for it. It stores permission names it doesn't know as text and checks only the
  ones it knows (its tests cover `apply_corrections`). A new permission therefore needs no change
  in the app unless the app should act on it (confirmed 2026-10-14).
- **The pass never runs while the app is open:** both write music.db, and the open app's ORM
  objects would go stale (`utils/database/app_lock.py`: `main.py` holds an `flock` on
  `<database_dir>/.musicdatabase.lock` shared for its whole run, the pass needs it exclusive and
  skips the run otherwise; an app started during a run waits for it). It also skips while the data drive isn't
  mounted or music.db has a pending migration (`migrations.has_pending_migrations()`), and copies
  the databases for the phones after any change. Log: `journalctl --user -u musicdatabase-inbox`,
  or - Settings → "Automation" → "Show each run in a terminal window" on (off by default) - a
  terminal window per run with something to do (`utils/common/automation_window.py`: the timer
  starts the script again in `gnome-terminal --wait` / konsole / xfce4-terminal / xterm, using the
  `DISPLAY` / `WAYLAND_DISPLAY` the desktop session gave the systemd user manager; with none, or a
  window that didn't start the run, it runs hidden). Which Run all steps it runs: Settings →
  "Automation" → "Steps the automation runs" (Languages and Fill incomplete albums off at first).
- Manage database → "Resolve new requests (N)" (`utils/ui/inbox_request_review.py`, logic in
  `utils/database/inbox_requests.py`; `main.py` prints a line at startup when some are waiting; N
  counts `new/` + `review/`). It shows how many files are new (unchecked) and how many wait for
  review, then runs the automatic pass over `new/` and asks about everything in `review/`.
  The same without the menu, for an agent or a script: `mdcli requests status|auto|list|answer`
  ([agent-cli runbook](agent-cli.md)).
  For `dead_youtube_links`: follows `song_id` through `song_id_changes`, settles without asking a
  report whose song is gone or whose link already changed (another id or "N/A"), groups repeats of
  one (song, dead video), checks with yt-dlp whether the dead link and the phone's video play and
  runs our own `search_video_ytdlp()` (`check_link_cases()`: one batched Data API call for
  every id, yt-dlp only for candidates the API didn't rule out, the dead link not replayed), then
  asks per song: use the suggested link / use the
  link our search found / several of them are correct / paste a link / "N/A" / keep the current
  link / skip ("Use" takes a new video, "Keep" leaves the database's). "Use" is offered even
  when the check says the video doesn't play. "Several are correct" (found links too; offered for at
  least two videos that aren't known not to play and aren't another song's,
  `videos_correct_together()`) asks which is the main link and saves the rest in
  `additional_youtube_videos`; a reported link YouTube didn't confirm gone may stay the main one. The check is `video_playability()`: True / False / None, where
  None means YouTube blocked it (HTTP 429, "confirm you're not a bot") and is shown as "couldn't
  check", never as dead — on 2026-10-13 a video that played fine on the phone looked dead this way.
  A video the Data API lists as a live or upcoming stream or 0 seconds long (`case.streams`; an
  ended stream without a recording is listed fine - LRT OPUS's 02eMuzRAapY, 2026-11-25) is never
  counted as playing: not asked of yt-dlp, `None`, shown as a stream. Such a video, and one whose
  title as Leina Radio sent it names a version the song isn't (`read_version()`: "Nemreš Bolivit
  (Space Cat Remix)" for Renman's original, 2026-11-25, with a warning on its line and choice),
  comes after the other candidate in the list, so it isn't the one pre-selected. Answers go to `Inbox/decisions.json`; only "kept" is read
  back (it changes nothing in the database, so a pending or repeated report would otherwise be asked
  again, unless it was detected after the answer).
- For `field_corrections` (`utils/database/inbox_field_corrections.py`, app handoff
  `musicdatabase-field-corrections.md`, answer [`docs/handoffs/field-corrections-for-musicdatabaseapp.md`](../handoffs/field-corrections-for-musicdatabaseapp.md)):
  rows are grouped by (table, current row, column), the newest `corrected_at` offered. Settled
  without asking: the row is gone (a song through `song_id_changes`; an artist or album has no
  such log, so a merged one just counts as gone), the database already has the value, or the
  owner answered that field after the newest report (any answer is in `decisions.json` under
  `field:<table>:<id>:<column>`, since a rejection changes nothing). Shown per field: phone's old
  value, current value (flagged when it changed since), correction; then save / edit / keep the
  current value / skip. Extras: a `songs.album` correction can rename the song's whole album
  instead of moving just that song (`albums.rename_album()`); an `albums.title` that equals
  another album of the artist merges the two (`merge_albums()`, the album with a cover, else the
  older id, kept) and always rewrites the songs' `album` text; an `artists.name` that is another
  artist's name offers merging into it (`merge_artists_in_db()`). A value that can't be stored
  (not a number, an unknown album type, an empty title) can only be edited. Applied through the
  ORM, so the album listener does what it does after any edit. Latin forms (`songs.title_latin`,
  `artists.name_latin`, `albums.title_latin`, 2026-10-14, app handoff
  `musicdatabase-latin-names.md`, answer [`docs/handoffs/latin-names-for-musicdatabaseapp.md`](../handoffs/latin-names-for-musicdatabaseapp.md))
  are plain text fields; the review shows the name and a suggestion next to them. A title / name
  correction on a row that has a Latin form is flagged (the form stays), and the automatic pass
  leaves it for review.
  A song's genre (`songs.genre`, 2026-10-16, app handoff `musicdatabase-genres.md`, answer
  [`docs/handoffs/genres-for-musicdatabaseapp.md`](../handoffs/genres-for-musicdatabaseapp.md)) is
  a text field stored in the database's spelling (`genres.clean_genres()`: "Synthpop , Indie Pop"
  is offered and saved as "synth-pop, indie pop"); empty clears it.
  A song's kind (`songs.kind`, migration 0014, 2026-10-16, handoff
  [`docs/handoffs/song-kind-for-musicdatabaseapp.md`](../handoffs/song-kind-for-musicdatabaseapp.md)):
  `full_album` or empty (a song); applied through `song_kinds.set_song_kind()`, which files a full
  album with no album under its own title.
  A cover (2026-11-21, app handoff `musicdatabase-cover-songs.md`, answer in
  [`docs/handoffs/cover-songs-for-musicdatabaseapp.md`](../handoffs/cover-songs-for-musicdatabaseapp.md)):
  `songs.covered_artist_id` comes like `songs.artist_id`, with the covered artist's name (NULL =
  no cover of an artist) - an existing artist of that name is offered, else a new one; never the
  song's own artist (`covered_artist_error()`, only editing is offered). `songs.covered_title` is
  plain text. Both through `covers.set_covered_artist()` / `set_covered_title()`, so a song left
  with neither loses `cover_translated`; the title is never touched. The automatic pass saves a
  covered artist only when exactly one artist has that name, and leaves for review what would
  leave the old covered artist with no song nor cover.
  A version (2026-12-23, app handoff `musicdatabase-song-versions.md`, answer in
  [`docs/handoffs/song-versions-for-musicdatabaseapp.md`](../handoffs/song-versions-for-musicdatabaseapp.md)):
  `songs.version_kind` is one of `VERSION_KINDS` or empty (not a version), applied through
  `versions.correct_version_kind()`: a song new as a version gets its original looked up and loses a
  marker left in its title; another kind keeps the label and the original; empty clears all three.
  `songs.version_label` is plain text, only for a version (`version_label_error()`): the kind is
  always settled first, and a label emptied with it isn't asked about (`settled_meanwhile()`).
  YouTube links set by hand (2026-10-15, app handoff `musicdatabase-youtube-links-by-hand.md`,
  answer [`docs/handoffs/youtube-links-by-hand-for-musicdatabaseapp.md`](../handoffs/youtube-links-by-hand-for-musicdatabaseapp.md)):
  `songs.youtube_video_id` (a video id, `"N/A"` or NULL = search again) and
  `songs.music_video_youtube_id` (a video id or NULL, migration 0012). Leina Radio plays / opens
  its user's link at once and keeps it while music.db still has the `old_value`, so a rejected one
  leaves that copy on the user's link (the review says so). Accepting a `youtube_video_id` is a
  manual pick: the video comes off `bad_youtube_videos`, and the review asks (default no) whether
  the replaced video goes on it as `wrong_for_song`. `check_correction_videos()` asks YouTube
  whether the new video plays (Data API, then yt-dlp); the automatic pass saves a link from a user
  with `apply_corrections` only when it plays and isn't in `bad_youtube_videos` for the song
  ("N/A" / NULL need no check), and the review reuses that check. A newer `youtube_video_id`
  correction of a song settles older dead link / found link reports of it in the same batch
  (`inbox_requests.links_set_by_hand()`). Taking a correction back (any column: a newer report
  with `new_value` = `old_value`) is "already set"; that's recorded in `decisions.json` as of the
  newest report, so an older report of the field waiting in another file is answered too, never
  offered on its own.
- For `found_youtube_links` (2026-10-14, `utils/database/inbox_found_links.py`, app handoff
  `musicdatabase-found-youtube-links.md`, answer [`docs/handoffs/found-links-for-musicdatabaseapp.md`](../handoffs/found-links-for-musicdatabaseapp.md)):
  a video Leina Radio found and plays for a song music.db has no link for (NULL or `""`, not "N/A").
  One case per song (through `song_id_changes`), every video offered, the newest `found_at` first.
  Settled without asking: the song is gone, it has a link or "N/A" now, or every video named is in
  `bad_youtube_videos` (below). The automatic pass saves a link by the dead-link rule (our search found
  the same video and it plays here; `link_verdict()`), settles the case when none of the videos plays
  here (Leina Radio then finds another and reports it), and leaves the rest for review: use Leina
  Radio's video / the one our search found / paste / "N/A" / "Wrong video" (the song stays without a link,
  the videos are remembered as wrong for it) / skip.
- **Videos found bad** (music.db's `bad_youtube_videos`, migration 0010, owner's request
  2026-10-14; `load_bad_videos()` / `mark_bad_videos()` / `unmark_bad_video()` in
  `inbox_requests.py`). Leina Radio reads the table too (app handoff `musicdatabase-bad-videos.md`,
  answer [`docs/handoffs/bad-videos-for-musicdatabaseapp.md`](../handoffs/bad-videos-for-musicdatabaseapp.md))
  and stops using those videos. `song_id` NULL = bad for every song: `removed` per the Data API,
  `unplayable` per yt-dlp (only a `False`, never a blocked `None`), `replaced_dead_link` (a dead link
  replaced or set to "N/A"). Otherwise wrong for that song: `wrong_for_song` (the owner chose "Wrong
  video") or `no_video_for_song` ("N/A" while Leina Radio had videos). The codes are
  `constants.BAD_VIDEO_REASONS`. A trigger on `song_id_changes` moves per-song rows to the kept song
  of a merge and drops them with a deleted song, so `song_id` is always a current id. The check
  commits what it finds, and the automatic pass copies the databases for sharing when it found any. A found link naming one is turned
  down without asking YouTube; a dead link's suggestion naming one is left out (shown dimmed in the
  review, still choosable) and our own search never offers one. Choosing a video, or keeping a link
  reported dead, takes it off the list. Delete a row (app closed) to give a video another chance.
- **Songs to add** (`song_requests`, owner's request 2026-10-18; `inbox_song_requests.py`, app
  handoff `musicdatabase-song-requests.md`, answer
  [`docs/handoffs/song-requests-for-musicdatabaseapp.md`](../handoffs/song-requests-for-musicdatabaseapp.md)):
  a song Leina Radio played that music.db doesn't have. Never added automatically: the automatic
  pass only settles one already in the database (`LocalSongMatcher`, or its video is a song's
  link) or rejected before, and leaves the rest for review - add it (as asked, or with the artist /
  title corrected; the approved ones go through `run_import_batch()` together), skip, or reject.
  A rejection is a row of music.db's `rejected_song_requests` (migration 0015), read by the phone
  with the next copy for sharing, so it doesn't ask again; a later request matching one by artist +
  title (normalized), YouTube video or Spotify track is settled without asking. Deleting a row (app
  closed) only stops the phone showing the track as rejected - it asks for a song once ever (its
  outbox remembers what it sent; seen 2026-11-24: "already requested: 2"), so it won't ask again by
  itself; add a wanted song by hand instead. A rejection made by mistake is undone from
  "Resolve new requests" → "Reopen rejected requests" (2026-11-26; `rejected_requests()` /
  `reopen_rejected_requests()`): it lists the rejections newest first (artist, title, video,
  date; a `decisions.json` "rejected" answer with the rows its reports' names, videos or Spotify
  tracks match, then rows no answer names), and for each ticked one deletes those rows through
  the session (committed first), moves the answer into `decisions_reopened_<date>.json` (what
  was done by hand on 2026-11-18 and 2026-11-21, `inbox_requests.move_decisions()`, with
  `reopened_at`) and its file(s) from `processed/` back to `review/`; the review is offered
  right after. With no rows left, nothing settles it as "rejected before", and Leina Radio stops
  showing the track as rejected from the next copy. A file no longer in `processed/` is left
  where it is (the screen says which can't be asked again). The other way round, a song found in the
  database or added is a row of `settled_song_requests` (migration 0024) with its `songs.id`:
  Leina Radio then shows its track as that song, and a later request matching one the same way
  is settled as that song. The rows for requests settled before the table were written once
  from `Inbox/processed/` and `decisions.json` (`run_settled_requests_backfill()`, at the start
  that applied the migration; with the data drive missing then, nothing is backfilled - run
  `backfill_settled_requests()` by hand).
  **Deleting a requested song** (2026-11-24): Leina Radio asks for a song only once (any request
  it sent blocks asking again), and the settled rows go with a deleted song (the trigger), so a
  plain "Delete it anyway" leaves its track outside the database for good - never asked for again,
  and nothing left to reject (#6969 / #6970, deleted that day). The delete dialog
  (`utils/ui/song_delete_review.py`) therefore also offers, for a song used by Leina Radio
  requests, "Delete it and reject the request(s) - Leina Radio won't ask for it again": once the
  deletion is confirmed, each settled request becomes `rejected_song_requests` rows as a rejection
  in the review writes them (`song_request_rejections.reject_settled_requests()` →
  `reject_song_request()`), its settled rows removed, and the answer replaces the "added" one in
  `decisions.json` (`deleted_song_id`, `was_added_as`, the files kept). Leina Radio then shows the
  track as rejected by the database.
  **Requests whose song was deleted earlier**: "Resolve new requests" lists, after everything in
  `review/` (also when nothing else waits; the start screen counts them as "Songs Leina Radio asked
  for, deleted since"), every request `decisions.json` records as added whose song is gone -
  `song_id_changes` followed, a merge being the kept song - and that no rejected or settled row
  answers since (`deleted_song_requests()`; the reports read from the request files the answer
  names, else its names alone). Only an answer with the song id counts (since 2026-11-18;
  older ones name only the artist and title); a request settled as "already in the database" leaves no answer, so one of
  those deleted plainly can't be found this way. Per item: "Reject - Leina Radio won't ask for it
  again" (`reject_deleted_song_request()`), "Skip for now" (asked again next time) or stop. No
  "ask again" choice: removing a settled row doesn't make Leina Radio ask again. The automatic
  pass never answers these.
  Checked on "Dla Ani 2" (2026-11-21): the review shows the video's length (`duration_s`, sent by
  Leina Radio since that day) and flags 20 minutes and more (`FULL_ALBUM_MIN_DURATION_S`) as a
  likely mix or full album, whose names may be the video's; the rules get it as `video_minutes`.
- **Whole albums to fetch** (`album_requests`, 2026-12-02; `inbox_album_requests.py`, app hand-off
  `musicdatabase-album-requests.md`, answer
  [`docs/handoffs/album-requests-for-musicdatabaseapp.md`](../handoffs/album-requests-for-musicdatabaseapp.md)):
  a song list in a file on the phone named "Artist - Album [album]" and music.db had neither that full
  album nor its songs. Never decided automatically. Settled without asking when rejected before or
  whole already (a full-album recording of that name, or the album row with as many songs as its
  `total_tracks`). In the review, before the songs to add: "Fetch the album" (Manage database →
  "Fetch albums"' lookup, `utils/ui/album_tracks_review.fetch_album()`; recorded as fetched only
  once the database has songs of it - no tracklist found or nothing ticked leaves it open),
  correct the artist / album first, reject (a row of `rejected_album_requests`, migration 0029),
  skip or stop. The tracks Leina Radio added from Spotify / YouTube for the same album come as
  ordinary song requests too (the owner accepted the duplicates); asked after the albums, most
  are then "already in the database".
  `closest_song_of_artist_score` compares only the artist's own songs (`closest_song_score`
  is mostly the title: another artist's "Wena" scored 1.0) - the owner's "MusicBrainz agrees"
  rule requires it `<= 0.84`, so "czas pomyka" next to Voo Voo's "Czas pomyka II" (0.88) waits
  for review. Nor does it see a band under its two names: on 2026-11-26 one run added both
  #7018 "Bajaga i Instruktori - Moji drugovi" and #7019 "Bajaga - Moji drugovi" (two files, two
  artists in music.db). So, whatever the rules say, the pass leaves for review a request that
  would add a title (normalized, as stored) another request of the same run adds first for an
  artist of a related name - equal, one name starting the other by whole words
  (`related_artist_names()`), or the same database artist - or that an artist of a related
  name other than its own already has (`twin_of_added_song()`, the note says which). For an
  artist the matcher doesn't find, one name *ending* the other by whole words is related too
  (owner, 2026-12-01: "Carlos Santana - Bella" was added as a new artist next to "Santana -
  Bella" #675; only this fallback - an artist found the normal way is trusted; the same
  `SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS` for the shorter name).
  **Mixes and compilations are added, not rejected** (owner, 2026-11-26): a request as long as a
  full album or a mix (`full_album_offer()`: `FULL_ALBUM_MIN_DURATION_S`, or a full-album marker
  in its title) is offered "Add it as a full album / mix (artist - title)" first, with the names
  as asked; one with no length whose title names a mix / mixtape / playlist / compilation (a word
  of its own, not "remix") gets it offered after "as asked"; "Correct ..." then asks whether it
  is one. It is imported with the entry's `full_album` set: `create_song_entry()` marks the new
  song `full_album` (`set_song_kind()`, filed under its own title - as "Andrea Ferro - Italian
  Disco/Funk Mixtape") and never reads its "... Mix" as a remix (`mark_new_song_version()` isn't
  run for it). A song the import finds instead keeps its kind. The automatic pass doesn't mark
  anything so - a long video may be a long song. A title the pass adds written all in lower / upper case takes MusicBrainz's
  spelling of the same words (`title_as_musicbrainz_spells()`).
  Checked on 2026-11-25 (`shianman_2026-11-25_13-00-00_014.db`): a new song or artist the import
  adds - asked for or by a rule, in the menu or unattended - takes MusicBrainz's accents when they
  are all its spelling adds (`import_engine.musicbrainz_accents()` → `normalizer.with_diacritics_of()`:
  "Plesem sama" → "Plešem sama", the request's own case kept; "Kese etikete" stays, MusicBrainz's
  "Kese Etikete" being a case change only) - but not when the entry's YouTube channel has the
  same words without those accents (`_channel_spells_plain()`: "KASTYTIS KERBEDIS", channel
  "Kastytis Kerbedis Official", stays, though MusicBrainz's own data spells him "Kąstytis
  Kerbedis", 2026-12-01). The playlist import's entry carries its channel; a request, which Leina
  Radio sends without one, has its video's fetched (yt-dlp, `_entry_channel()`), only when
  MusicBrainz would add accents. Not the video's title: the request's names are mostly read from
  it, so it would undo every accent ("Plesem sama"). An artist whose name says "and" another way is the same
  artist (`normalizer.and_word_key()`, `import_engine.and_word_twins()`): "Florence and the Machine"
  is "Florence + the Machine", and a request by "The Ball And Chain" finds the song of a duplicate
  "The Ball & Chain" (the matcher tries the twin after the artist of that very name); "A & B"
  still never finds "A". A file stays in `review/` while any of its cases is open, whatever was
  added from it in the same run (`finish_request_files()`; tests in
  `test_inbox_request_review.py` / `test_inbox_song_requests.py`).
  Checked on "Preuzeti (2018.05)" (2026-11-22, 61 requests): the artist it adds is spelt as
  music.db spells it, else as MusicBrainz does when they differ only in case
  (`artist_as_musicbrainz_spells()`: "nina simone" -> "Nina Simone"; "alt-J" kept, not
  MusicBrainz's "alt‐J"). `musicbrainz_title_similarity` is now at most how alike the title *as it
  would be stored* and MusicBrainz's are, evening out only case, accents, apostrophe / dash /
  quote characters and spaces (`_stored_title_similarity()`): check_spelling()'s own figure
  compares normalized forms, which rated "(∆) Breezeblocks" 1.0 against "Breezeblocks", so the
  rule added the "(∆)"; such a request now waits for review. The "already in the database"
  check also tries the title without what only a request's title carries
  (`title_without_request_junk()`, for the lookup only, never stored): an unbracketed producer
  credit ("Czarne lustra prod. White House"), a trailing upload word of
  `DUPLICATE_TITLE_EXTRA_JUNK` ("Bloom lyrics"), a bracket naming the song a cover is of
  ("(Bob Dylan's 'Man Gave Names to All the Animals')"), the artist heading it before ":". A
  request whose artist is nothing but a site-like name ("dylan.pl") keeps it - sanitize empties
  such a field only for an mp3 tag or a YouTube channel, where something else names the artist
  (`_EMPTIES_SITE_NAME_FIELDS`). The import finds an "A feat. B" entry's song among A's songs,
  B credited as feat, before it makes the joined artist ("Pokahontaz feat. Bob One" - "Czarne
  lustra" is #3742; `find_song_of_main_artist()`); a song A lacks still makes "A feat. B" and its
  split review. A "... Mix" bracket on a recording as long as a full album or a mix is the mix's
  name, never a remix version (`versions.names_a_mix()`). An event's video title
  "`<event 2018> | <artist> | <song>[ | <channel>]`" reads as that artist and song
  (`split_event_pipes()`, Leina Radio the same), and Years offers a version label's year
  ("Live, Fryderyki 2018") for review instead of looking the title up.
  A request carrying a YouTube channel as the artist and the whole video title as the title
  ("familyboombox" / "Бумбокс - Твiй на 100%", Leina Radio's search results before
  [`youtube-search-requests-for-musicdatabaseapp.md`](../handoffs/youtube-search-requests-for-musicdatabaseapp.md))
  gets a suggested split (`suggested_artist_title()`): the title's part before " - " (or,
  without a dash, before ": " after at most `SONG_REQUEST_COLON_ARTIST_MAX_WORDS` words — a
  label's channel: "Fueled By Ramen" / "Travie McCoy: Billionaire ft. Bruno Mars") is the
  artist when the channel is one music.db doesn't know (that artist then may be new too) or is
  that same artist (name / synonym / Latin form); another known artist's channel is left as
  asked. A title with no separator at all ("фан Тіна кароль" / "Бумбокс і Тіна Кароль Безодня",
  a fan channel) is split only when it starts with artists music.db knows by exactly that name
  (name / synonym / Latin form, never a fuzzy guess), joined by "і" / "&" / "x" / "," / ...
  and suggested joined by " & " for the import's split review ("Бумбокс & Тіна Кароль" /
  "Безодня"); an artist music.db doesn't know counts only when the channel's name holds it, since
  where an unknown name ends is otherwise a guess. One lone artist needs
  `SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS` ("Air" starts too many titles), and a title left as
  only a bracket is no split (Leina Radio's swapped "I Follow Rivers" / "Lykke Li (La Vie
  d'Adèle)", which the swap below reads). Checked against every real request in the inbox (2026-10-27): only correct new
  suggestions. A title that as a whole is an artist music.db knows by exactly that name, the
  request's artist being one it doesn't know, is suggested swapped ("Chciałem być" / "Krzysztof
  Krawczyk" -> Krzysztof Krawczyk / "Chciałem być"; brackets aside - "Summer Vibe" / "Walk off the
  Earth (Original)" -, one naming a version kept on the title; same length rule, never for a
  generic Topic channel, only ever a suggestion). A request with no artist at all (a file on Leina Radio's phone without an artist
  tag, named "Title Artist") is also split when its title *ends* with one artist music.db knows by
  exactly that name, same length rules ("Arriving somewhere but not here Porcupine Tree" ->
  Porcupine Tree / "Arriving somewhere but not here", then settled as already in the database),
  and so is one whose artist is a channel music.db doesn't know, an uploader's (2026-12-01:
  "sonka1965" / "Zacznij od Bacha Zbigniew Wodecki" -> Zbigniew Wodecki / "Zacznij od Bacha",
  settled as #645 - the "already in the database" check tries the suggestion first). Never with
  a known artist's channel (the likelier artist then), a generic Topic channel, or a name only
  one of several joined ("Eslabon Armado y Peso Pluma"); a title that is wholly known artists is
  the swap below first. When music.db
  knows neither side, the owner's review (never the automatic pass, which never uses it) asks
  MusicBrainz (`musicbrainz_suggestion()`, through the cached `check_spelling()`): a recording
  titled like the request's artist by an artist named like its title suggests the swap ("Moya" /
  "Godspeed You! Black Emperor" -> Godspeed You! Black Emperor / "Moya", 2026-11-25), and a
  recording by an artist the title starts with suggests the split ("Behnam37" / "Sylvie Vartan
  L'amour c'est comme une cigarette" -> Sylvie Vartan / "L'amour c'est comme une cigarette"), each
  only when the recording is at least `SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY` alike on both
  names, and not when MusicBrainz has the request as asked. The split reads the recording
  `check_spelling()` keeps (`mb_artist` / `mb_title`); an answer cached before 2026-11-26 has none,
  so each cut of the title's first `SONG_REQUEST_TITLE_ARTIST_MAX_WORDS` words is looked up once.
  A MusicBrainz suggestion settles nothing (no "already in the database" check by it). It is
  asked for one case at a time, right before that case is shown (`suggest_from_musicbrainz()`,
  `MusicBrainzLookups`): asked for every case first, 24 requests kept the owner ~12 minutes
  before the first question (2026-11-26, rate limit and 503 retries). Each case may make at
  most `SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS` lookups MusicBrainz must answer (cached ones are
  free), and once one goes unanswered the rest of the review asks it nothing.
  Right before MusicBrainz, the review offers a YouTube request's channel name as its artist
  when the artist (unknown to music.db) is only a stylised spelling of it
  (`suggest_from_channel_spelling()`, `channel_spelling_reading()`; the channel from yt-dlp,
  `video_info()`): "Šventinão bankuchenão" / "Vãsaraš atostogaš" on the channel "Šventinis
  bankuchenas" -> Šventinis bankuchenas / "Vãsaraš atostogaš" (2026-12-10). Compared letters
  only (normalize()d, no spaces; the channel without " - Topic" / an affix), at least
  `SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY` alike but not equal, the shorter at least
  `SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS` letters; never for an uploader's unlike channel
  ("Zas" on "Dat Guy"), a generic Topic channel or an equal Topic / VEVO one. Like MusicBrainz's,
  it is pre-selected as every reading is, settles nothing and the automatic pass never uses it.
  The title is read without the punctuation at its ends and without a first / last " - " part
  naming only a record label and a year (`without_label_parts()`: "Ella Baila Sola" / "-
  Eslabon Armado y Peso Pluma - DEL Records 2023" had been suggested as artist "- Eslabon
  Armado y Peso Pluma", title "DEL Records 2023"); a whole title of known artists joined by
  "y" / "&" / ... is the swap too ("Eslabon Armado & Peso Pluma" / "Ella Baila Sola"), and a
  label's part is never a split's title. A title is split at ": " only when the request's artist
  isn't a credit of several artists (`credits_several_artists()`): "Sandfall Interactive and
  Lorien Testard" / "Clair Obscur: Expedition 33" is a work's title, not the band Clair Obscur's
  "Expedition 33" - such a split needs MusicBrainz's recording of it (the split above). A
  channel named as an artist plus a channel affix (`channel_base_name()`: "Official" before or
  after, "Music" or "VEVO" after, spaced or CamelCase - "PomplamooseMusic", "OfficialClutch";
  not "Records", "TV", "Band", which end real names) is that artist when music.db knows it by
  exactly that name (the automatic pass too), else - the review only - when MusicBrainz has an
  artist of that name (`utils/common/musicbrainz_artists.py`, one cached artist search per name,
  `data/musicbrainz_artists.json`).
  The review offers it first, and the "already
  in the database" / "rejected before" checks use the others too.
  A song added from a request whose title ends with a bracket that only names the album Fill
  missing data → Albums then finds for it ("Mandalay - Another [Empathy]", album "Empathy",
  2026-11-25) loses that bracket (`requested_title_without_album()`: a `settled_song_requests`
  row for the song, case and accents aside).
  A request from Spotify gets none of these: its artist is Spotify's credit, never a channel
  ("Petite Meller" / "High Forever" was suggested "The High - Forever", 2026-11-21). It is only
  suggested without the artists Spotify also lists that its title already credits, a guest or the
  remixer (`spotify_credits()`: "Petite Meller, Oslo Green" / "Watson (feat. Oslo Green)" ->
  Petite Meller, Oslo Green as feat; the first artist always stays). Its track page becomes the
  song's `spotify_url` - the song added, or the one found, when it has none.
  A YouTube request whose artist is a generic Topic channel (`GENERIC_TOPIC_CHANNELS`: "Release",
  "Various Artists", with or without " - Topic"; Leina Radio sends just the bare title) is never
  offered "as asked": when nothing else settles it, the video's description is fetched (yt-dlp,
  once per run, so the `yt-dlp` of the venv must be on PATH - the app's launcher and the inbox
  timer have it) and its "<Title> · <Artist> · <Artist 2>" line, if it names the requested title,
  gives one suggestion per credited artist as the main one, the others as "(feat. ...)" in the
  title. The one with most songs in music.db comes first: the description's order isn't main
  artist first ("Śniadanie · Natalia Przybysz · Fisz Emade Tworzywo"). A credited name music.db
  doesn't know that is known artists side by side is split into as many of them as possible
  ("Fisz Emade Tworzywo" -> "Fisz / Emade / Tworzywo Sztuczne", though "Fisz Emade" is an artist
  too), up to `SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS` words.
  A YouTube request whose title (or the title its "<artist> - <title>" split leaves) is only an
  upload annotation ("Glow" / "Lyric Video (English / French)": Leina Radio split the video title
  "Glow - Lyric Video (English / French)" itself, the real artist being only the channel) gets
  the video's title and channel fetched (yt-dlp, once per video per run, only when nothing else
  settles it) and read by the playlist import's `build_metadata_from_item()`: suggested "Attic
  Ocean" / "Glow" (`SUGGESTED_FROM_CHANNEL`), the artist as music.db spells it.
  **Checked on a 59-song request of 2026-12-02** (fixes of that day):
  - *Found in the database although written otherwise.* The matcher's last step
    (`import_engine.find_song_loosely()` → `_spaceless_or_censored()`, one artist's songs only) takes
    the one song whose title differs only in its spaces ("Igra rokenrol cela Jugoslavija" = "Igra
    rok en rol ...", `FILE_TITLE_SPACELESS_MIN_CHARS` without spaces, so a CJK title's "〜" for a "/"
    too) or that a title censored with "*" stands for ("Bułgarskie centrum hu***y" = "... Hujozy",
    `FILE_TITLE_CENSORED_MIN_LETTERS`). A channel named a known artist (name, Latin form, synonym)
    followed by "Official" / "Music" / "VEVO" / a quoted title is that artist
    (`known_at_channel_start()`: 'Miki Matsubara Official "stay with me"' → 松原みき). A request whose
    unknown artist and title are the halves of the one song titled "<artist> - <title>" ("В Питере" /
    "пить" = Ленинград's "В Питере — пить", `joined_title_song()`) is settled as it when that title
    is `SONG_REQUEST_JOINED_TITLE_MIN_CHARS` long and 3 words or more, else only offered.
  - *Offered first, never settled by itself:* `case.possible` (`possible_song()`): a known artist's
    one song titled as the artist itself, the request's title about as alike to that name
    (`SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY`: "Defekt Muzgó" / "Defekt mózgu"); or its one song
    whose title (any of `song_titles()`) the request's is, normalized, once the import's cleaning,
    the cover credit (`read_cover()`, a nameless "(jazz cover)" too) and a trailing "by <the
    artist / a synonym>" are cut (`_credited_title_song()`: CeZik's "Ona tańczy dla mnie (jazz
    cover) by CeZik" = #382, 2026-12-09). The review shows
    "May be: #id ..." and offers "It is #id ... already - nothing to add" first (mdcli `same_as:<id>`,
    `settle_as_song()`: settled_song_requests, its videos, the answer recorded as added as that song).
    The automatic pass leaves such a request with a note.
  - *Same title under another artist:* `song_request_facts()` has `same_title_other_artist` (another
    artist's song of this very title, other titles and Latin forms counted). For a requested artist
    the database doesn't know, the automatic pass doesn't add it even when a rule of the owner's holds
    ("Виктор Цой" / "Группа Крови" next to Кино's "Группа крови" was added with a new artist by
    "MusicBrainz agrees") - unless that rule has a block on `same_title_other_artist` itself
    (`automation_settings.rule_names_fact()`). An artist it knows is trusted, as for
    `twin_of_added_song()` ("Carlos Santana" known beside "Santana"). The owner's existing rules
    are unchanged and keep adding everything else.
  - *Raw names and joined artists (2026-12-09):* the same kind of hold, each unless the taking rule
    has a block on the fact: `artist_is_channel` (the artist is only the video's channel name,
    normalized - math letters folded -, not " - Topic" / a VEVO or "Official" channel /
    `channel_base_name()`, an artist music.db knows or one MusicBrainz knows by exactly that name:
    "Bat Orkhon", "wigwambam", "iluvflorenceballard"), `title_looks_raw()` ("Lyrics" / "Official
    Video" as words, a TV show - "Top of the Pops" -, "Nina Simone-I Loves You Porgy" with a known
    artist or the channel-named artist's head before a run-on dash) and `artist_looks_joined`
    (`artist_splitting.proposed_split_of_new_name()`: a new artist the import's split review would
    propose splitting, which the automatic pass ticks nothing in - "Gloria Estefan, Miami Sound
    Machine" became one artist; not a "feat."-less name with a one-word or "the ..." part MusicBrainz
    knows whole, `looks_like_one_band()`: "Hall & Oates", "Sonny & Cher"; a rule of the owner's for
    `split_artists` that takes the split lets it through). The video's channel comes from yt-dlp
    (`video_info()`, once per video per run).
  - *Readings ("Looks like")*: a video title "<known artist> | <rest>" (exactly two parts, no " - ",
    `split_artist_pipe()`) reads as that artist's rest without its quoted / bracketed upload note
    (`pipe_title_suggestion()`: 'Madonna | American Life "Director's Cut UNCENSORED Version"' ->
    Madonna / American Life; the video's title fetched only for a request titled with a known
    artist's name); a reading titled with the video's channel name is dropped
    (`without_channel_titled()`: the swap "Madonna" / "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶" was offered pre-selected).
    Never one whose title is only a version word (`is_version_only()`:
    "Gothic" / "REMIX" out of "[REMIX] SIEKAM CEBULKĘ" / "GOTHIC REMIX", "Gothic" being a known
    artist), one whose artist is only a bracket, or one whose title is a bracket and a year only
    ("(Audio 1994)"); a request whose artist starts with a version / upload tag in brackets
    (`leading_tag()`) gets no reading from its names - with a version as its title, the video's
    channel and "<rest> (<title>)" (`tagged_channel_suggestion()`, yt-dlp: "Kistru" / "Siekam
    cebulkę (Gothic Remix)"). A title that only describes the song (`describes_song()`: "(Lithuanian
    Song)", "Bosnian Patriotic Song", "Srpska verzija" - a language / nation or "patriotic", "folk"...
    and "song" / "version"; "Love Song" is a title) is read as the artist part being the title,
    quotes and a translation bracket dropped, a version kept in brackets, the channel as the artist
    (`described_channel_suggestion()`). A request the import would store cleaned of upload junk only
    is offered that way (`cleaned_reading()`: "Đurđevdan - (Audio 1994)" → "Đurđevdan", "Bosanac -" →
    "Bosanac"; nothing offered for a letter fixed alone or a credit moved out). A known artist's request
    titled "<other artist> -<title>" with the dash run into a word, the other known by name or surname
    alone (`SONG_REQUEST_SURNAME_MIN_CHARS`, one artist ending so), reads as a duet ("Kayah" /
    "Bregovic -Byłam Różą" → "Kayah & Goran Bregović" / "Byłam Różą"). Not done: a trailing band name
    in capitals after the title ("Wakacje w Rumunii (pam param ...) WSP WSCIEKLE PIESCI WEZA").
  - *Mixes:* a title naming a mix / megamix / mixtape / "składanka" as a word of its own (not "Club
    Mix", "Radio Mix", "Extended Mix"...) is offered as a full album first from `MIX_MIN_DURATION_S`
    (10 min) on, not only from 20 (`full_album_offer()`: "MIX DO ROBIENIA WSTYDU NA WSI", 14 min). Words
    made only of box-drawing / block characters ("█▬█ █ ▀█▀") are cut from titles (sanitize's
    `block_decorations` step, "Junk in titles").
  - *Import*: an artist the local lookup finds whose name is the requested one with words of another
    alphabet more ("ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺" for "Zbigniew Stonoga") is asked about after the
    batch ("Do you wish to use the artist already in the database?", rule `import_existing_artist`),
    never taken silently; unattended it's a new artist unless a rule says so.
  **Checked on a request of 2026-12-03** (fixes of that day):
  - *A plain "<word> Version" isn't the original.* Matching keeps a plain "version" (kind `other`,
    `song_kinds.sure_version()` false: "Best Version Ever" may be a title; "URM version" is offered
    unticked by Find versions) with the originals, so "The Beatles" / "While My Guitar Gently Weeps
    [Love Version]" was settled as the 1968 song and its video saved there. A request whose title (as
    asked or read) names any version the song found by its names isn't one of is no longer settled
    (`song_request_songs._names_another_version()`; a video already the song's link still settles
    it): it goes to the owner. `sure_version()` itself is unchanged.
  - *Found although spelt otherwise* (`find_song_loosely()`, one artist only, the one song fitting):
    a dropped g on either side ("Since I've Been Lovin' You" = "... Loving You", `_dropped_g_twin()`),
    and "A / B" as a stored "A (B)" with B about the same (`FILE_TITLE_SIMILARITY_THRESHOLD`: "Losing
    Time / Grande Finale" = "Losing Time (Grand Finale)", `_slash_as_bracket()`) - never a stored title
    without that bracket ("Penny Lane / Strawberry Fields Forever" isn't "Penny Lane").
  - *Readings*: a starred quality tag at the end of a title ("*CD Quality*", "*HQ*") is cut before
    reading (`without_label_parts()`), and a reading whose title is brackets plus upload junk only
    (a starred tag, a `TITLE_JUNK_SUFFIXES` phrase) is no reading (`_no_title_left()`): "Bullets" /
    "Archive (Controlling Crowds) *CD Quality*" reads Archive / "Bullets" (the album bracket dropped
    as in any swap), not Archive / "(Controlling Crowds) *CD Quality*". A request whose title after
    its own dash is junk only ("Glow - Lyric Video (...)", no artist) still gets the channel reading.
- A file moves to `Inbox/processed/` once every row is settled. It stays in `review/` while a row is
  skipped, while it has a table this version doesn't know (a future request type), or while its
  `request.format` isn't 1. An unreadable file goes to `Inbox/rejected/`.

**Logging in from the phone (2026-10-13).** The phone (app ADR 0006) logs in as a MusicDatabase
user (main menu → Users) and keeps a token, never the password. The service runs with `--users` =
`Settings.users_dir`; the checks are in `utils/database/account_auth.py`, standard-library only
because the server imports it too (as a sibling module), and `users.py` uses it as well.

- `POST /login`, JSON `{"username", "password"}` (username as typed; trimmed and lowercased),
  optionally `"device"`: the phone's model name ("Pixel 7a", 2026-11-04), stored with the token so
  one phone's token can be told apart and revoked. Cleaned by `account_auth.clean_device_name()`
  (control / format characters dropped, trimmed, at most 64 characters; empty → left out); a
  non-string is ignored, never a 400, and older phones simply don't send it →
  200 `{"username": <normalized>, "token"}`, 401 wrong username or password (never says which; an
  unknown user costs the same scrypt time), 400 malformed body, 503 data drive not mounted (hashes and
  tokens only live there — decided not to cache them elsewhere).
- Tokens: 32 random bytes; only their SHA-256 is stored, in `Users/<name>/tokens.json` (not in
  `user.db`, which may be sent to the phone one day). No expiry. `POST /logout` with
  `Authorization: Bearer <token>` revokes one (always 204). `change_password()`, `rename_user()`
  and `delete_user()` drop all of a user's tokens (a renamed user's file names change too).
- `tokens.json` for a tool outside the repo (e.g. one that revokes a single phone's token): the file
  is `Users/<name>/tokens.json` in the folder the server runs with (`--users`, `Settings.users_dir`
  under the sharing folder), shaped `{"tokens": [{"hash", "created_at", "device"?}]}` — `device`
  missing on entries from older phones. The server caches nothing: every request with a token reads
  the file again, so a removed entry is refused (401, the phone logs in again) from the next request
  on, no restart. To write it: hold an exclusive `flock` on `Users/<name>/.tokens.lock` (create it if
  missing) for the whole read-modify-write — the server and the app take the same lock — write the
  new JSON to `.tokens.json.tmp` in that folder and `os.replace()` it over `tokens.json` (or delete
  `tokens.json` when no entry is left); keep the other entries and any key you don't know as they
  are. Never edit it in place: a reader may see half a file.
- Lockout: 5 failed logins within 15 minutes from one client address *or* for one username lock
  that address/username out for 5 minutes (429 + `Retry-After`). In memory only.
- Signed uploads: the user part of a request file name is always a verified sender, so "Resolve
  new requests" can trust it without an extra record. A name with a user part needs that user's
  token (none, unknown or revoked → 401, which the phone takes as "log in again"; another user's →
  403). A name without one is accepted with or without a token (old phones, requests made before
  logging in), but a token that is sent must be valid. Auth is checked after the mount check, so a
  a missing data drive is a 503, never a 401. The name pattern's user part is `USERNAME_PATTERN` (may hold
  `_`; the fixed-shape date keeps the split unambiguous).

**Playlists on the phone (2026-10-13).** A logged-in phone syncs the user's playlists with their
`user.db` through the server, which is the hub; phones never talk to each other. The owner's
decisions and the phone's side are in the app's `docs/handoffs/musicdatabase-playlists.md`; the
answer, with the final contract, is [`docs/handoffs/playlists-for-musicdatabaseapp.md`](../handoffs/playlists-for-musicdatabaseapp.md).
The rules live in `utils/database/playlist_sync.py`, standard-library only like `account_auth.py`,
because the server and the app's own writes (`user_playlists.py`) both use it.

- `GET /users/<name>/playlists?since=<revision>`, `PUT /users/<name>/playlists/<uid>` (whole
  playlist + `base_revision`), `DELETE /users/<name>/playlists/<uid>?base_revision=&deleted_at=`.
  Every call needs `<name>`'s token (401 none/unknown, 403 another user's); 503 when the data drive isn't
  mounted or that `user.db` hasn't got migration `user/0004_playlist_sync.sql` (the server never
  migrates; the app does at startup). Bodies up to `--max-playlist-bytes` (8 MiB).
- **Revisions:** every change to a playlist, from any writer, gives it the next number of the
  user's `playlist_revision` counter: a phone, the menu (create, delete), and
  `apply_song_id_changes()` when a merge or deletion changes a track's `song_id`.
- **Conflicts:** the newer change wins. A change based on the stored revision is applied; one
  based on an older revision only if its `updated_at` (the device's clock, stored as sent) is
  later, otherwise the answer is 409 with the stored playlist. A deletion uses `deleted_at` the
  same way. A resend after a lost answer gets a 409 that matches what it sent.
- **Same import on two phones:** a PUT of an unknown uid whose `source` + `source_id` match a live
  playlist updates that one instead, and the answer carries the existing uid.
- **Tracks removed from an imported playlist (2026-10-15):** `excluded_source_tracks`, a JSON list of
  the ids in the playlist's source (YouTube video ids, Spotify track ids) of tracks the user removed,
  so importing the playlist again on any phone leaves them out. It is part of the playlist, like the
  cover: user migration 0007 (`playlists.excluded_source_tracks`, NULL = `[]`), always in the answers,
  a PUT without the key keeps the stored list, anything but a list of non-empty strings is 400. The
  whole list goes with the winning side (also in the same-import merge), never merged. A deleted
  playlist drops it; the archive JSON keeps it. The app's request:
  `docs/handoffs/musicdatabase-excluded-tracks.md`; the answer:
  [`docs/handoffs/excluded-tracks-for-musicdatabaseapp.md`](../handoffs/excluded-tracks-for-musicdatabaseapp.md).
  The menu only makes folder playlists, so it never writes the list; a future menu re-import of a
  YouTube/Spotify playlist into an existing one must leave those ids out too.
- **Tracks added by hand to an imported playlist (2026-10-31):** each track carries `added`
  (`true` = the user added it to a YouTube / Spotify playlist, which a phone keeps after the source
  track it followed when it imports the playlist again). User migration 0011
  (`playlist_tracks.added`, 0/1), always in the answers; a track sent without the key is `false`,
  anything but `true`/`false` is 400. It goes with the tracks, so the winning side brings its marks.
  The menu ignores it. The app's request: `docs/handoffs/musicdatabase-added-tracks.md`; the answer:
  [`docs/handoffs/added-tracks-for-musicdatabaseapp.md`](../handoffs/added-tracks-for-musicdatabaseapp.md).
- **Song ids** from a phone's older `music.db` are run through `song_id_changes` of the *shared
  copy* in `--dir` before they're stored (merged → kept song, chains followed, deleted → NULL; an
  id that's neither a song nor in the log → NULL, unless it's above every id the copy knows). That
  copy can be a day behind, so the playlist keeps `song_ids_checked_to` = the last log entry
  checked, and the next `apply_song_id_changes()` replays the entries between that and the file's
  cursor for that playlist only. The "above every id" exception is a song added after the copy was
  shared: a folder playlist's new song, sent back by a phone before the next share, used to lose
  its id that way (2026-10-16, 333 tracks in 11 playlists, restored from the backups). It relies
  on new songs being numbered above every id songs or the log ever held (`song_references.py`):
  change that numbering and this check has to change with it. Moods use the same function.
- **Deleting** (phone or Users → "Show playlists" → "Delete playlist") keeps the row as a marker
  without tracks, so every phone hears about it. Before the tracks go, the whole playlist is written
  to `Users/<name>/archive/playlists/<uid>.<YYMMDD-HHMM>.json` (the deletion time; `_2`, `_3` …
  if the name is taken; never overwritten). Nothing reads that folder: it's for recovering a
  playlist by hand. It isn't part of the backups; those files are already the backup.
- The server writes `user.db` with `sqlite3`, one `BEGIN IMMEDIATE` transaction per request with
  a 15 s busy timeout, so a request and the app's own writes queue up instead of interleaving.

**Moods on the phone (2026-10-13).** Moods ("Nastroje" in the app) are sets of songs with the same
feel, without order; the phone plays one shuffled. The owner's decisions are in the app's
`docs/handoffs/musicdatabase-moods.md`; the answer, with the final contract, is
[`docs/handoffs/moods-for-musicdatabaseapp.md`](../handoffs/moods-for-musicdatabaseapp.md). Only songs in
`music.db` can be in a mood (song ids, no title fallback).

- **Kinds of tags.** `tags.kind` (tag migration 0003, user migration 0005) is `'mood'` or
  `'marker'`. Every older tag, including `spellchecked` / `album_checked`, is a marker and is never
  listed or sent as a mood. `tags.name` is unique per file, so a global mood can't take a marker's
  name; creating, renaming or promoting onto one is refused (`utils/database/moods.py`).
- **Global moods** are `tag.db` tags with kind `'mood'`; every user sees them in the downloaded
  `tag.db`. Only the owner creates, renames and deletes them: main menu → Users → Moods → "Global
  moods", which also adds and removes songs.
- **A user's own moods** are private tags in their `user.db`, synced exactly like playlists
  (`utils/database/mood_sync.py`, built on `playlist_sync.py`): `GET /users/<name>/moods?since=`,
  `PUT /users/<name>/moods/<uid>`, `DELETE …?base_revision=&deleted_at=`, same codes, own
  `mood_revision` counter, song ids resolved against the shared `music.db` (a deleted or unknown
  id is dropped, not kept as NULL), `song_ids_checked_to` caught up by `apply_song_id_changes()`.
  Names are unique among a user's live moods: a new uid with a live mood's name is merged into it
  (union of songs, the answer carries the existing uid), and a rename onto another mood's name
  merges into that one and leaves a marker with `merged_into`. Deleted moods are archived to
  `Users/<name>/archive/moods/<uid>.<YYMMDD-HHMM>.json`. The table was rebuilt by migration 0005
  so a deleted mood's name is free again (unique index over live rows only).
- **The owner sees every user's moods** without their password: Users → Moods → "Users' moods".
  "Promote to a global mood" moves one into `tag.db`: a new global mood of that name, or merged
  (union) into an existing one; refused if a marker has the name. The user's mood then becomes a
  marker with `promoted_to` / `promoted_to_name`, so their phones switch to the global one. A
  promoted or merged mood is never revived by a later PUT (409 with the marker).
- **Permissions** live in `account.json` (`"permissions": [...]`, `account_auth.PERMISSIONS`),
  not in `user.db`: they're what the owner trusts a user with. Users → Permissions ticks them per
  user (`users.set_permissions()`); the first is `edit_global_moods`, more go into
  `PERMISSIONS` + `PERMISSION_LABELS`. `POST /login` answers them, and `GET /users/<name>` (that
  user's token) returns `{"username", "permissions"}`. The server reads the file on every request,
  so a revoked permission works at once.

**Global moods from the phone.** A user with `edit_global_moods` adds or removes songs with
`PUT` / `DELETE /global-moods/<mood id>/songs/<song id>` (no body). Nothing is reviewed — the
permission is the trust — but everything is recorded (`utils/database/global_mood_log.py`):

- The server checks the token (401), the permission (403 with JSON
  `{"error": "permission", "permission": "edit_global_moods"}`, which the phone tells apart from
  the plain-text "another user" 403), that the mood is a mood in the *shared* `tag.db` (404
  `{"error": "mood"}`; 503 when that copy can't be read, so the phone retries instead of
  taking the mood for gone) and resolves the song against the shared `music.db` (merged → kept song;
  deleted or unknown → 404 `{"error": "song"}`). It then writes one JSON file into
  `Settings.global_mood_changes_dir/pending/` (`--mood-changes`, `.../Database/MoodChanges`) and
  answers 202 `{"mood_id", "song_id", "action"}`. **It never writes `tag.db`**: the original is on
  the system disk and `main.py` may hold it open.
- MusicDatabase applies the pending files in arrival order, which is file-name order
  (`moods.apply_global_mood_changes()`; `record_change()` makes `received_at`, the name's
  prefix, strictly increasing, since the threaded server can get two changes in one millisecond
  and the uuid after it is random):
  at startup (after `apply_song_id_changes()`), before every copy for the phones (startup and
  "Submit database for sharing"), and when the Moods menu shows global moods or the log. Song ids
  are followed through `song_id_changes` past what the server checked. Each change is appended to
  `MoodChanges/history.jsonl` with `applied_at` and a result (`added`, `removed`, `unchanged`,
  `mood_gone`, `song_gone`), then its file is deleted. A crash in between re-applies the same
  changes next time, which ends in the same state.
- **Delay:** other phones get the change with the next copy of `tag.db` — the daily one at
  MusicDatabase's startup, or Settings → Server → "Submit database for sharing". The phone that made
  it keeps it locally until its downloaded `tag.db` has it.
- **Seeing and undoing:** Users → Moods → "Changes from Leina Radio" lists who added or removed which
  song in which mood, newest first (100 shown; the whole log is `history.jsonl`). Undo by hand in
  "Global moods" → the mood → "Add a song" / "Remove songs". `MoodChanges/` isn't backed up; tag.db is.

**Covers on the phone (2026-10-13).** A playlist or mood can have a cover the user picked from their
photos on the phone. It syncs with the user's account like the rest of the playlist/mood. The owner's
decisions are in the app's `docs/handoffs/musicdatabase-covers.md`; the answer, with the final
contract, is [`docs/handoffs/covers-for-musicdatabaseapp.md`](../handoffs/covers-for-musicdatabaseapp.md).
MusicDatabase only stores covers; the menu can't set them, it just adds ", cover" to the playlist
and mood lists.

- **Pictures are files, not rows** (`musicdatabase_core/user_covers.py`): `Users/<name>/covers/<sha256>.png|.jpg`,
  named by the SHA-256 of the exact bytes. `PUT /users/<name>/covers/<sha256>` (body = the image,
  `image/png` or `image/jpeg`, at most 4 MiB, signature checked, never decoded) answers 201 new /
  200 already stored, 400 hash mismatch, 413, 415; `GET` serves it with `Cache-Control: immutable`.
  Same token rules as playlists.
- **References** are `cover_sha256` on `playlists`, on mood `tags` rows and in
  `global_mood_covers` (user migration 0006; until a user.db has it - now 0007, see "Playlists on
  the phone" - every playlist / mood / cover call for that user is 503). Playlist and mood JSON carry `"cover"`: a PUT without the key
  keeps the stored one (older app versions), `null` removes it, a hash with no blob is 400
  `{"error": "cover_missing", "cover": …}`. Merges: the side with the newer `updated_at` keeps its
  cover, or the other side's when it has none (same import on two phones, same mood name).
- **Private covers of global moods** (`mood_sync.py`): `GET /users/<name>/global-mood-covers?since=`
  and `PUT …/global-mood-covers/<tag.db mood id>` with `base_revision`, `updated_at`, `cover`.
  Own counter (`global_mood_cover_revision`), the playlist conflict rule, removal = `cover: null`
  (the row stays). Promoting a user's mood moves its cover here.
- **Deleting** a playlist or mood copies its blob to `Users/<name>/archive/covers/` next to the
  archived JSON and clears the reference. **Clean-up** (`user_covers.clean_up()`) runs on the server
  after every applied write of that user and removes blobs nothing refers to once their file is
  24 hours old (mtime; a re-upload touches it). The grace period is there because the phone uploads
  the blob before the PUT that names it. Blob writes, the "blob exists" check plus its write, and
  the clean-up share one lock in the server.
- `covers/` lives in the user's folder on the data drive, which the backups don't copy (they copy `user.db`).
  A restored user.db may name blobs the folder no longer has; the phone then re-uploads on
  `cover_missing`, and a GET of a missing blob is 404.

**Folders on the phone (2026-10-16).** Leina Radio's Biblioteka has folders holding playlists and
moods; they sync between the user's phones like playlists. Only the folders: the sort order and
"recently opened" stay on each phone. The owner's decisions are in the app's
`docs/handoffs/musicdatabase-folders.md` (app ADR 0011); the answer, with the final contract, is
[`docs/handoffs/folders-for-musicdatabaseapp.md`](../handoffs/folders-for-musicdatabaseapp.md).

- `GET /users/<name>/folders?since=`, `PUT /users/<name>/folders/<uid>` (`name`, `items`,
  `created_at`, `updated_at`, `base_revision`), `DELETE …?base_revision=&deleted_at=`. The same
  token rules, answers and conflict rule as playlists, own `folder_revision` counter, bodies up to
  1 MiB. A uid is 1–64 characters `[A-Za-z0-9-]` (folders made before syncing keep a short base-36
  id). 503 until that `user.db` has user migration 0008 (`folders`); playlists and moods don't need it.
- **Items are stored as sent** (`folders.items`, JSON, in the user's order), never checked: a
  folder may name a playlist only one phone has, and unknown item types are kept for later app
  versions. Each item only has to be an object with a string `type`. Private, no review, no
  permission; folders don't nest and the phone keeps an item in one folder at most.
- **Deleting** keeps the row as a marker without name or items; nothing is archived (a folder
  holds only references). A later PUT whose `updated_at` is newer brings it back.
- **Merges follow:** when the server merges a playlist (same import on two phones) or a mood (same
  name, or a rename onto another's name) into another, `folder_sync.replace_refs()` points the
  user's live folders at the kept uid in the same transaction, each changed folder under a new
  revision, dropping a ref that would then appear twice. A promoted mood's refs are left alone
  (the phone switches via `promoted_to`); a playlist deleted from the menu leaves its ref too.
- The rules live in `utils/database/folder_sync.py` (standard-library, built on `playlist_sync.py`).
  MusicDatabase's menu doesn't show or edit folders.

**Listening stats on the phone (2026-10-16).** Leina Radio records each song it plays with how long
it was really heard ("a play") and computes Spotify-like stats from them; MusicDatabase only stores
and hands back the plays, so both of the owner's phones count together. The owner's decisions are in
the app's `docs/handoffs/musicdatabase-listening-stats.md` (app ADR 0012); the answer, with the
final contract, is
[`docs/handoffs/listening-stats-for-musicdatabaseapp.md`](../handoffs/listening-stats-for-musicdatabaseapp.md).

- `GET /users/<name>/listens?since=&limit=` (limit default and cap 1000) →
  `{"revision", "listens", "more"}`; with `more` the revision is the last listed play's.
  `POST /users/<name>/listens` with `{"listens": [...]}` → `{"revision"}`. Same token rules and
  errors as folders, bodies up to 1 MiB, own `listen_revision` counter. 503 until that `user.db` has
  user migration 0009 (`listens`).
- **Only added or lengthened:** a known `uid` is updated (new revision) only when its `listened_ms`
  is larger, `duration_ms` then filled in if it was NULL; nothing else changes, no deletions. A batch
  with one bad play is 400 and nothing is stored.
- **Stored as sent:** `song_id`, `global_mood_id`, playlist/mood uids are never checked, and
  `song_references.apply_song_id_changes()` deliberately doesn't remap `listens.song_id` (that
  would change plays behind the phones' backs); a reader resolves old ids through music.db's
  `song_id_changes`. Keys the server doesn't know are kept in `listens.extra` and served back.
- The rules live in `utils/database/listen_sync.py` (standard-library, built on `playlist_sync.py`).
  Private, no review, no permission. MusicDatabase's menu doesn't show plays yet.

**Saved songs and links on the phone (2026-10-21).** Leina Radio's liked songs ("Polubione
utwory"), songs saved "Na później" and links saved "Na później" from the link sheet were kept only on
the phone and lost with a reinstall; they sync with the user's account now. The owner's decisions are
in the app's `docs/handoffs/musicdatabase-saved-songs.md` (app ADR 0013); the answer, with the final
contract, is [`docs/handoffs/saved-songs-for-musicdatabaseapp.md`](../handoffs/saved-songs-for-musicdatabaseapp.md).

- `GET /users/<name>/saved-songs?since=` → `{"revision", "songs"}`, `GET /users/<name>/later-links?since=`
  → `{"revision", "links"}`; `PUT …/<uid>` (the item + `updated_at`, `base_revision`) and
  `DELETE …/<uid>?base_revision=&deleted_at=` on both. The folder rules: same token rules, answers and
  conflict rule, one counter per collection (`saved_song_revision`, `later_link_revision`), bodies up to
  64 KiB, uid 1–64 `[A-Za-z0-9-]`. 503 until that `user.db` has user migration 0010.
- **One item = one song on one list, or one link**, stored verbatim (`data`, JSON: every key but
  `uid` / `revision` / `updated_at` / `deleted` / `base_revision`, unknown ones included). A song needs
  a `list` string, an `added_at` and a `song` object with a string `title`; a link a `url` and a
  `saved_at`. Never checked against music.db, the URL never fetched. A song's uid is a hash of list +
  song, so a `base_revision` 0 PUT on an existing uid is normal (the same song on two phones) and the
  usual rule decides.
- **Deleting** keeps the row as a marker without data — also for a uid never seen, so other phones
  drop it. A later PUT with a newer `updated_at` brings it back.
- **Merges follow:** `apply_song_id_changes()` points saved songs at the song theirs was merged into
  (`saved_sync.follow_song_merges()`, the whole log each time — idempotent since ids are never
  reused, and it catches items stored from a phone's older music.db), each under a new revision. A
  deleted song's id stays: the item still has its title and video.
- The rules live in `utils/database/saved_sync.py` (standard-library, built on `playlist_sync.py`).
  Private, no review, no permission. MusicDatabase's menu doesn't show them.

Check (with HTTPS `curl -k` and `https://`; `<port>` = `SHARING_PORT`): `systemctl --user status musicdatabase-share`,
`journalctl --user -u musicdatabase-share | grep 'certificate code'`, `curl -kI https://$(tailscale ip -4):<port>/music.db`
(200), `/` and any other path (404), `curl -X POST -d '{"username":"x","password":"y"}' …/login` (401), `curl …/users/<name>/playlists`, `…/moods`, `…/folders`, `…/listens`, `…/saved-songs` and `…/later-links` (401 without a token), the same for `https://<lan-address>:<port>/`, and
`curl -kI -H 'Host: evil.example' …/music.db` (421), `ss -ltnp 'sport = :<port>'`, which should list exactly two addresses: Tailscale and the LAN address.
Disable: `systemctl --user disable --now musicdatabase-share.timer musicdatabase-share.service`,
then delete the two unit files and run `systemctl --user daemon-reload`.

## Public database on GitHub and request packages

For Leina Radio phones that can't reach the sharing server (friends without Tailscale; the home
router forwards no ports — owner's rule), two **extra** ways, replacing nothing (app ADR 0014,
handoff `../MusicDatabaseApp/docs/handoffs/musicdatabase-public-database.md`, answer
`docs/handoffs/public-database-for-musicdatabaseapp.md`):

**The public copy** (`utils/database/public_export.py`). Built in a temporary folder from
music.db and tag.db (backup API, read-only; the originals are never touched):

- **Allow-list:** `MUSIC_SPEC` / `TAG_SPEC` name every table kept and the columns whose values are
  published. Another table is dropped; another column stays in the schema (the phone reads these
  files and the server's copies with the same code) but is set to NULL; a NOT NULL column nobody
  listed fails the export. So a new migration's table or column is out until someone lists it.
  Withheld today: `album_covers.path` (a file in `covers/`). tag.db keeps only `kind = 'mood'` tags
  and their `song_tags` (the `spellchecked` / `album_checked` markers are the owner's work state).
  Never in it: anything of `user.db` or `files.db`, the inbox.
- **Self-check** (`check_public_database()`), on the built files, before anything is uploaded:
  integrity check; only allowed tables (a `user.db` / `files.db` table name — read from their
  migrations — is named as such); no views, no triggers on other tables; withheld columns all
  NULL; no row a filter drops; no text value looking like a local path (`/home/`, `/media/`,
  `/mnt/`, …, `smb://`, `file:/`, a drive letter, `\\server\`, `~/`, or this machine's own folders
  from `Settings`). A failure publishes nothing and logs why (`flog`, without the value).
- **"Changed":** `content_digest()` hashes the schema and every row in a fixed order, so it doesn't
  depend on SQLite writing identical bytes (it does today, but nothing relies on it).

**Publishing** (`utils/database/public_database.py`, `github_release.py`, plain REST over
`requests`):

- `GITHUB_DB_REPO` (`owner/repo`) and `GITHUB_DB_TOKEN` in `.env` — a fine-grained token with only
  Contents: read and write on that repo. Settings → Server → "Public database on GitHub" sets both
  (the token hidden), shows the last result, publishes, switches the daily publish and prints the
  token steps. The token never reaches a message, an exception or the log.
- **The owner's token expires 2026-12-31** (set 2026-10-21). After that every publish fails with
  "GitHub refused the token (401)" (shown in that menu and at startup): make a new one with the
  same steps and paste it with "Enter the token".
- One release with the fixed tag `PUBLIC_DB_RELEASE_TAG` (`database`), created the first time with
  `make_latest: false`. Phones download
  `https://github.com/<repo>/releases/download/database/<file>`, so the tag and the asset names are
  a contract with the app.
- Assets `music.db`, `tag.db`, then `version.json` **last**
  (`{"format": 1, "published_at": "…Z", "files": {"music.db": {"size", "sha256", "content_sha256"}, …}}`).
  Each goes up as `<name>.uploading`, then the old asset is deleted and the new one renamed (the
  old file is missing only between those two calls); a leftover `.uploading` is deleted first.
- Only when changed: the published `version.json`'s `content_sha256`s are compared with the new
  export; equal (and the databases still in the release) → nothing uploaded. "Publish now" then
  offers to publish anyway.
- **Daily:** `main.py`, after the daily backup, the library scan and the sharing copy, when the
  switch (`data/public_database.json`, on by default) is on. Not set up, no network, GitHub
  refusing, the check failing: recorded and printed, never blocking the start; tried again the
  next day.
- Tests: `tests/test_public_database.py` (a fake GitHub on localhost).

**Request packages** (`utils/database/request_packages.py`, Manage database → "Import a request
package", `utils/ui/request_package_import.py`). A `.zip` of the phone's outbox files, sent by hand:

- Taken only if every entry is what `PUT /inbox/<name>` would take: a top-level file, a request
  file name (`sharing_server.REQUEST_NAME_RE`), at most `PHONE_REQUEST_MAX_BYTES`, the SQLite
  header; at most `REQUEST_PACKAGE_MAX_FILES` (1000) files and `REQUEST_PACKAGE_MAX_BYTES` (50 MiB)
  read in total — sizes counted while reading, not taken from the zip. A folder, `..`, an absolute
  path, a symlink, an encrypted entry or a name twice refuses the whole package. The inbox limit
  applies as for the server.
- A name already in `new/`, `review/` or `processed/` is skipped and named (`sharing_server.INBOX_KEPT_FOLDERS`,
  the server's own list). A file rejected as unreadable may come back fixed: its name in `rejected/` doesn't stop it.
- Files go to `Inbox/new/` (dot-named `.part`, then renamed) and are recorded first in
  `Inbox/packages.json` (name → typed sender name, package, time). Such a file's user part is a
  name typed on the phone, not a login: `RequestFile.sender` is None for it, so it never gets an
  account's permissions (the automatic pass leaves its corrections for review, "imported from a
  request package"); the review lists it as "<file> (from <name>, imported from a package)". The
  automatic pass handles the rest as for any request (dead / found links when our search agrees).

**The Leina server** (`utils/database/leina_server.py`): requests fetched from a rented server, treated like
a package's. Set up in Settings → Server → "Leina server", in this order: "Set the address", "Show this
computer's key" (put on the server as `wired/README.md` says), "Accept the server's key" (compare the code
with the one the server itself prints), "Check the connection". Then "Fetch requests now", also in Manage
database; "Turn automatic fetching on" lets the automation do it every 15 minutes (Settings → "Automation").
After 24 hours of failures the app says so at its start, once per outage. A request stays on the server
until it's stored here, so after an error just fetch again.

## Users' databases

Users are managed from the main menu → Users (create, log in, list, rename, change password,
delete). Each user has `Settings.users_dir/<username>/` = `<SHARING_DIR>/Users/<username>/`
with `user.db` (their playlists and private tags) and `account.json` (password hash). The logic is in `utils/database/users.py`, and why it works
this way is in [ADR-0004](../decisions/0004-per-user-data.md). Notes:

- **These are the only copies.** Backups (daily, manual and pre-migration) archive each one as
  `archive/user-<name>.<YYMMDD-HHMM>.db` next to `music.*.db`. Restore it like the others: copy
  it back to the user's folder while the app is closed.
- **Migrations:** `migrations/user/NNNN_*.sql`, applied to every user's `user.db` at startup
  (`run_pending_user_migrations()`, one backup first). A new user gets every file at creation
  (`initialize_user_db()`), with no bootstrap step as in `music.db`'s adoption below.
- **Data drive not mounted:** users are skipped by backups and migrations (the next startup with the data drive
  mounted catches up on migrations), and "Create a new user" refuses. Nothing is ever created
  under an empty mount point. The daily backup still counts as done for that day, so a day
  with the data drive unplugged at startup has no user backup.
- **Deleting a user** moves their folder to `src/database/archive/deleted-users/<name>.<YYMMDD-HHMM>/`
  (on the system disk). To undo, move it back into `Users/` under its name.
- **Not served as files.** The sharing server serves only `music.db` / `tag.db` / `files.db` and
  the library's audio files by id, so `Users/` and everything in it is a 404. Playlists, moods and folders reach the logged-in user's phones
  through their endpoints above; other private tags (kind `'marker'`) don't go anywhere.
- **Deleted playlists** are copied to `Users/<name>/archive/playlists/<uid>.<YYMMDD-HHMM>.json`
  first (see "Playlists on the phone" above). To recover one, read its tracks from that file.

## Music library index (`files.db`)

The mp3 collection is at `Settings.local_library_dir` (`MUSIC_LIBRARY_DIR` in `.env`;
on the data drive since 2026-10-12). `files.db` (beside `music.db`, schema in [data-model.md](../data-model.md))
maps each file in it to its song:

- **Scanning:** Settings → Server → "Index music library", and once a day at startup after the
  backup. Only new or changed files (size/mtime) are read; an unchanged library takes ~3 s, the
  first scan of ~4300 files ~3 min. Files without a song are listed on request and in
  `debug.log` (`flog`). "Import data from YouTube playlist" ends by offering the same scan for
  its songs that have no file yet (`utils/ui/library_link_prompt.py`; asked only when the library
  is there): the import changed the catalog, so every file without a song is tried again, and the
  files linked to the imported songs are listed (`IndexReport.matched`).
- **Backed up and migrated** like tag.db (`backup.DB_FILES`, `migrations.DB_FILES`); everything
  but a future hand-set match can be rebuilt by deleting the file and scanning again.
- The data drive not mounted → the library folder is missing → the scan is skipped
  (`LibraryUnavailableError`), the index is left as it was.
- The sharing server serves the files themselves at `/library/<files.id>` (see "Sharing with the
  mobile app"), using the ids in the shared copy. Ids are never reused, so a stale copy on the
  phone at worst gets a 404 for a file that moved, never another song's file.

## Album covers directory

`<database_dir>/covers/` (`albums.covers_dir()`) holds the album cover images, which never go
into `music.db`. The folder is beside the DB files and gitignored with them, and
`album_covers.path` is relative to it. It's written by Fetch database data → "Import covers from
mp3 tags" (`utils/discoveries/mp3_covers.py`). That defaults to
`Settings.local_library_dir_str` and re-encodes to ≤600 px JPEG (~60–80 MB for the whole
library rather than ~300 MB of originals). Notes:

- **Backups don't include it.** `backup_databases()` copies only the DB files. Every image
  can be regenerated by re-running the import.
- **Sharing doesn't include it yet.** The sharing copy and server only handle `music.db` /
  `tag.db`. Serving covers to the phone (e.g. `GET /covers/<album_id>.jpg`) is a separate,
  not-yet-agreed step, because it widens the server's contract (above).
- If you restore an old `music.db` whose album ids differ, the images no longer match their rows.
  Re-run the cover import.

## Migrations

`migrations/<db_name>/NNNN_description.sql` — one numbered SQL file per schema change, `db_name`
is `music` or `tag`. Applied in filename order by `run_pending_migrations(db_name)`
(`run_all_pending_migrations()` runs both), tracked in a `schema_version` table inside that same
database file (`filename`, `applied_at`). Called once at every `main.py` startup — cheap to check
(one query + a directory listing) when there's nothing pending, which is the common case.

### Adopting this on an existing installation

The first time the runner sees a DB file with no `schema_version` table yet, it records every
`.sql` file **currently on disk** as already applied, without executing any of them — the
assumption is that an existing installation's tables already match the current model (that's what
`0001_baseline.sql` in each track documents: a snapshot of the schema at the moment migrations
were adopted, for reference, not something that runs for real). Only files added *after* that
bootstrap moment actually execute.

### Adding a migration

1. Edit the model in `datatables.py` (music) or `tag_db_manager.py` (tag) — this file is still the
   schema's source of truth for the *current* shape.
2. Add `migrations/<db_name>/NNNN_description.sql` with the matching DDL, e.g.
   `ALTER TABLE songs ADD COLUMN rating INTEGER;`. Use the next number after whatever's already in
   that folder. A **trigger** (or anything else a model can't declare) must also go into the model
   as a `DDL` on an `after_create` event. `create_all()` builds the test databases and a fresh
   install, and the bootstrap marks every migration applied there without running it, so a
   trigger only in the `.sql` file would silently never exist there. Hang it on the table it fires
   *on*: `bad_youtube_videos_follow_songs` hangs on `song_id_changes` in `datatables.py`, since
   creating a trigger on a table that doesn't exist yet fails.
3. **One logical change per file, no BEGIN/COMMIT in it.** The runner applies a file and its
   `schema_version` row in one transaction (DDL is transactional in SQLite), so a file that fails
   or is interrupted leaves nothing of itself and runs again cleanly at the next start. A file
   that ends the transaction itself (`COMMIT`, `VACUUM`) would split itself from that row again;
   `tests/test_migrations.py` runs every real file through the runner and fails on that. The
   mandatory backup taken right before stays the last safety net.
4. Never edit a migration file after it might have been applied anywhere (your own machine counts
   — once you've run it once, it's shipped). Add a new file for any further change, even a typo
   fix in a comment inside an old one that's already been applied.
5. Run `python main.py` once — the pending migration is picked up, backed up for, and applied
   automatically. No separate command to remember.

A migration that needs data work SQL can't do (anything using `normalize()`) gets a Python step
that `main.py` runs right after `run_all_pending_migrations()` reports that file as applied. So
far there is one: `0006_song_album_id.sql` → `albums.run_album_backfill()`, which links every
existing song to its album row. On the 2026-10-11 data (5480 songs with album text) it made 4131
albums (405 of them singles) and left 372 songs on 127 titles shared by several artists for the
resolver. It took a few seconds.

## Test database

There isn't one. The test suite (`tests/`) mocks the DB layer rather than exercising a real SQLite
file — see `AGENTS.md` → Testing & verification. If a test ever needs a real database, point
`create_music_db()` / `create_tag_db()` at a temporary path rather than reusing the dev DB.

## First start without databases

A fresh clone has no `music.db` / `tag.db`. `main.py` calls `utils/ui/first_run_prompt.ensure_databases()`
right after taking the app lock, before the backup and the migrations, and asks until one of
these is done (logic: `utils/database/first_run.py`, tests: `tests/test_first_run.py`):

- **Download the public catalog** — the files the owner's daily publish puts in the GitHub
  Release `database` (see "Public database on GitHub" above) of `GITHUB_DB_REPO`, or of
  `PUBLIC_CATALOG_DEFAULT_REPO` (this project) when unset. `version.json` is read first (format
  must be `PUBLIC_DB_FORMAT`); each file is downloaded to `<name>.download` next to its place,
  must have exactly the announced size and SHA-256 and pass SQLite's integrity check, and only
  then are both moved in together. Any failure leaves nothing behind (`CatalogDownloadError`),
  and the question comes again. An existing database is never overwritten.
- **Start with an empty database** — `create_music_db()` / `create_tag_db()` (`create_all()` on
  the models). The migration run right after finds no `schema_version` and adopts every file,
  as for any database made that way. `tag_db_manager.AppliedSongChange` exists so tag.db gets
  tag migration 0002's table this way too.
- Only `tag.db` missing: an empty one, without asking (the owner's tags wouldn't fit someone
  else's songs).

What a downloaded catalog lacks compared with the owner's own database: tag.db holds only the
global moods (no `spellchecked` / `album_checked` markers, so every song counts as not yet
checked), `album_covers.path` is empty and there's no `covers/` folder (Fetch database data →
"Import covers from mp3 tags" makes them), there's no `files.db` (built by the library scan) and
no users. `song_id_changes` and `schema_version` come with it, so the startup migrations apply
on top only what is newer than the published copy.
