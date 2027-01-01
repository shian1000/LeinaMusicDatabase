# Sharing server, users, sync, the public copy

Scope: what serves the phones: `sharing_server.py`, `src/musicdatabase_core/`, `wired/`, users' private data, the GitHub release.
The short index of every module is `AGENTS.md` → Module map.

## `sharing.py` / `sharing_server.py`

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
`/automation/runs` / `/automation/entries` / `/review/requests...` and their JSON).

## `users.py` - users and logging in

`users.py` — users and their private data (main menu → Users): one folder per user under `Settings.users_dir` on the data drive holding `user.db` (playlists,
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

## Playlist sync

`user_datatables.py` has the `user.db` models (keep them in step with `migrations/user/`),
`user_playlists.py` saves / deletes playlists and reads them back (`playlist_songs()`:
the music.db `Song` rows in order, plus the tracks with no song). A track saved before its song existed has
no `song_id`: it is resolved on every read by its video (`additional_videos.songs_by_video()`: a song's link,
its additional videos, settled requests), never by names, and the id isn't stored - that would be a new revision,
and every phone would download the playlist again for what it works out itself (1158 of 1730 such tracks,
2026-12-25). "Show playlists" shows them
through the same `display_songs()` / `display_song_links()` tables as Fetch songs, and lists the
tracks without a song underneath, since those tables need `Song` rows. Playlists sync with the
user's phones through the sharing server (`GET/PUT/DELETE /users/<name>/playlists`); the rules
(uid, per-user revision counter, newer `updated_at` wins, deletion = archived JSON + marker row,
song ids resolved against the shared music.db) are in `playlist_sync.py`, standard-library only
because the server imports it. Every write to `playlists` / `playlist_tracks` must go through
it, or bump the revision with `mark_changed()`, or the phones never see the change. Details:
`docs/runbooks/database.md` → "Playlists on the phone".

## Playlist and mood covers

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

## Moods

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

## Biblioteka folders

Folders of Leina Radio's Biblioteka (holding playlists and moods) sync the same way through
`folder_sync.py` (standard-library, user migration 0008, own `folder_revision` counter,
`/users/<name>/folders`): items are stored exactly as sent, never checked, unknown types kept.
A playlist or mood merge on the server rewrites folder refs to the kept uid
(`playlist_sync.replace_folder_refs()`); a new merge path must call it too. Folder calls need
0008, playlists/moods don't. The menu doesn't show folders. Details: `docs/runbooks/database.md`
→ "Folders on the phone".

## Listening stats

Plays for Leina Radio's listening stats sync through `listen_sync.py` (standard-library, user
migration 0009, own `listen_revision` counter, `GET/POST /users/<name>/listens`): only stored and
handed back, a play only added or lengthened (the longer `listened_ms` wins), fields kept as sent
(unknown keys in `extra`), `song_id` never checked nor remapped by `song_references`. Details:
`docs/runbooks/database.md` → "Listening stats on the phone".

## Saved songs and links

Leina Radio's liked songs, songs and links saved "Na później" sync through `saved_sync.py`
(standard-library, user migration 0010, `/users/<name>/saved-songs` and `/later-links`, one
counter each): the folder rules, one item = one song on one list or one link, stored verbatim
(JSON `data`, never checked); a DELETE of a uid never seen stores the marker. Saved songs follow
song merges (`follow_song_merges()` from `song_references`, the whole log, a deleted id kept).
Every reader of `song_id_changes` outside the cursor replay (these, the server's
`resolve_song_ids()`, the inbox's `resolve_song_id()`) walks a chain with the one rule
`playlist_sync.follow_song_id_changes()` — don't write another loop.
Details: `docs/runbooks/database.md` → "Saved songs and links on the phone".

## Adding a synced collection or an endpoint

A new synced collection reuses the shared pieces instead of copying a handler: its counter is a
`playlist_sync.RevisionCounter(counter_table, data_table)` (which also answers `changes_since()` /
`row_by_uid()`), and an item-by-item one (GET since / PUT / DELETE by uid) is one row of
`musicdatabase_core/sync_collections.COLLECTIONS`, a function a test patches wrapped in a lambda there, looked up per call.

What a request about a user's own data does is written once, in
`musicdatabase_core/user_data.UserData`: an `Endpoint` (its methods, body limit, whether it takes
a key) per path segment after `/users/<name>/`, answered as an `Answer` (status, body, content
type). The user.db is opened there too (503 when not migrated or unreadable). Both servers only
check the login, read the body and send the `Answer`: `sharing_server.ShareHandler._user_data()`
and MDW's `addons/sync.py` `data_handler()`. So a new endpoint of this kind is one `Endpoint` in
`UserData`, and a rule changed there changes in both. What only this program has (the profile,
global mood songs, the automation log) is a row of `sharing_server.USER_ROUTES`. Either way
`_route_users()` is the one method check (another method → 405 with `Allow`), and `_read_body()`
reads the body (411 / 413 / a short body closes without an answer).

`ShareHandler` is a class of its own; `make_handler()` only sets its class attributes for one
server (folders, limits, `timeout`).

## `src/musicdatabase_core/`

`src/musicdatabase_core/` — what this program shares with MusicDatabaseWired
([ADR-0006](../decisions/0006-lite-sharing-server.md)): `account_auth`, `user_covers`, the `*_sync`
modules and `global_mood_log`, plus `user_data.py` (what each request about a user's data does, above), `accounts.py` (making an account), `user_schema.py` (applying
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

## `wired/` - MusicDatabaseWired

`wired/` — MusicDatabaseWired, a program of its own with its own `venv/`, `.env` and README
([ADR-0006](../decisions/0006-lite-sharing-server.md)). FastAPI, with the rules in the core. Its base only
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
Its first public use takes requests only; the ADR's addendum has why. `wired/deploy/` installs that on a rented
Debian 13 server (not run on a real one yet), from a bundle without `addons/`. Rules that are easy to break:

- The phone never sends a request again once it's answered 200 / 201, nor after a 400, 409, 411 or 413. So 201
  only after the file and its folder are fsynced, and our own trouble (a full disk) is 503 / 507, never
  "refused": `vet_request()` turns SQLite
  errors of our own writing into `OSError`, and `receive()` then takes the file out of `new/`, or the next try
  would be "already received".
- `handover.py` is another process moving files out of `valid/` while the server counts and compares them.
- Every kind of file that can pile up needs a limit; `processed/` isn't in the inbox's, so it has its own.
- `tests/test_wired_hardening.py` fills a real 4 MB disk (a tmpfs in a user namespace; skipped where those aren't
  allowed), kills the server mid-write and logs in 40 times at once.

MDHS's side:

- `src/utils/database/leina_server.py` fetches them over ssh (Settings → Server → "Leina server", Manage
  database → "Fetch requests from the Leina server", and the automation once switched on there, off by
  default); `wired/musicdatabase_wired/handover.py` (`mdw.py handover`) answers, and
  `src/musicdatabase_core/handover.py` has the words both use - a change there bumps `FORMAT`.
- A request is confirmed only after it's stored here (`request_packages.add_to_inbox()`), so any failure
  means it's offered again and skipped as already here. Keep that order.
- What comes back is untrusted: checked again here, and recorded in `packages.json` with `leina_server`, so
  `RequestFile.sender` is None and no account's permissions apply. Don't give fetched files a sender: whoever
  took the rented server over could name a file after the owner's account.
- One that fails the checks stays on the server and is named in the result.
- Address, our key, the server's accepted key and how it went are in `.secrets/leina-server/`; ssh runs with
  `-F /dev/null`, so nothing from the owner's own ssh settings applies.
- The automation holds the app's lock only while storing, never while waiting for the network.

## `public_export.py` / `public_database.py` / `github_release.py`

`src/utils/database/public_export.py` / `public_database.py` / `github_release.py` — the public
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
