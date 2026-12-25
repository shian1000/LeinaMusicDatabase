# MusicDatabaseWired

A server for [Leina Player](https://github.com/shian1000/LeinaPlayer) that runs on its own. For now it
does one thing: a logged-in phone hands over a request and the server checks it. It needs nothing from
MusicDatabaseHomeServer, the rest of this repository. Syncing users' data and serving the music catalog
are an add-on, off by default (`WIRED_ADDONS=sync`).

It's early: the plan is in [ADR-0006](../docs/decisions/0006-lite-sharing-server.md). It's ready for a trial on a
rented server, set up as below; it hasn't run on one yet.

## Install

Python 3.13 and `openssl`, on Linux. No other version of Python has been tried.

```bash
cd wired
python3 -m venv venv
venv/bin/pip install --no-deps -r requirements.txt
cp .env.example .env
```

Set `WIRED_ADDRESSES` in `.env`. It never listens anywhere you didn't name.

## Run

```bash
venv/bin/python mdw.py serve
```

It prints a certificate code, which you compare once in Leina Player when you add the server.

```bash
venv/bin/python mdw.py menu
```

The menu makes users, changes passwords, logs phones out, shows the requests and the server's state. It only changes
files the server reads, so it can be used while the server runs.

## Handing requests over

`mdw.py handover` gives the home server the valid requests and moves the ones it confirms to `processed/`.
It is meant for an ssh key that can run nothing else. In MusicDatabase, Settings → Server → "Leina server" →
"Show this computer's key" prints the key; put it as one line in `~/.ssh/authorized_keys` of the user MDW
runs as:

```
restrict,command="/path/to/wired/venv/bin/python /path/to/wired/mdw.py handover" ssh-ed25519 AAAA... musicdatabase-fetch
```

The installer below does the same in sshd's own settings, where the account can't change it.

`restrict` turns off the terminal and all forwarding, and `command` runs whatever is asked for. The command
accepts three words (`waiting`, `take`, `done`) and reaches only the inbox. Administer the server with another key.

## Installing on a rented server

For a server with Debian 13 that does nothing else, and requests only: the bundle has no add-ons.

1. Put your own ssh key on the server and log in with it once.
2. In the repository: `wired/deploy/make_bundle.sh`, then copy `musicdatabase-wired.tar.gz` to the server.
3. There, as root: `tar -xzf musicdatabase-wired.tar.gz`, then `musicdatabase-wired/wired/deploy/install.sh`.
   It says what each step changes and asks before it. The same again updates the program, keeping the data
   and `.env`.
4. `mdw-menu` makes the users.
5. In MusicDatabase: Settings → Server → "Leina server": the address, the user `mdw`, "Accept the server's key",
   "Check the connection".

What it sets up: the program in `/opt/musicdatabase-wired`, which only root can change; an account `mdw` without a
password or admin rights, with its data in `/var/lib/musicdatabase-wired`; a service that comes back after a failure
or a restart, sees nothing else on the machine and gets at most 400 MB; ssh by key only; a firewall for IPv4 and IPv6
that lets in ssh, the server's port and ping; Debian's security updates by themselves. If the firewall locks you out,
it switches itself off after 90 seconds.

A hosting company that shares one IPv4 address forwards only some ports to the server: give the installer the port
as the server sees it, and the phones the outside one. The log (`journalctl -u musicdatabase-wired`) shows the address of each
login. If every phone has the same one, the company hides them: set `WIRED_CONNECTIONS_PER_ADDRESS=64`, and don't give
the server to users yet, since five wrong passwords would lock everyone out for five minutes.

## Limits

| What | Limit | Then |
|---|---|---|
| Passwords checked at once | 2, and 10 waiting | 503, try again |
| Wrong passwords per user or address (IPv6: per /64) | 5 in 15 minutes | 429 for 5 minutes |
| Connections | 64, 16 of them per address | closed |
| A connection without data / one request | 60 seconds / 5 minutes | closed |
| One request | 1 MB | 413 |
| Requests waiting | 100 MB, 20 MB per user | 507, the phone sends it later |
| Free disk space | at least 300 MB | 507 |
| Fetched requests (`processed/`) | 30 days, 200 MB | the oldest are deleted |

Someone who knows a user's name can keep that user from logging in by guessing wrong. Phones already logged in
aren't affected.

## What's different from the home server

- No login, no requests: a request without an account is refused.
- A request arrives in `inbox/new/` and is checked at once. A correct one is kept in `inbox/valid/` as a
  new file made from the checked rows. A kind this version doesn't know waits in `inbox/held/` until the
  menu checks it again, and a failed one goes to `inbox/rejected/`. Only the server's account can open
  them, so it won't start on a drive that can't keep permissions, such as exFAT.
- No syncing, music catalog, streaming or global moods without an add-on. A phone asking for those is told the server doesn't offer them.

Data lives in `data/` (`catalog/`, `users/`, `inbox/`, `tls/`, `archive/`), or wherever `WIRED_DATA_DIR`
points. Back up `users/`: nothing else holds it.

## Dependencies

Only the packages in [DEPENDENCIES.md](DEPENDENCIES.md), each pinned, and a test fails on any other
import. `python3 tools/audit_wired_packages.py` in the repository asks OSV about known vulnerabilities; run it before
installing or updating a server. From the repository root, with the home server's venv for pytest:

```bash
CONTRACT_SERVER=mdw venv/bin/python -m pytest tests/contract
```

```bash
venv/bin/python -m pytest tests/test_wired.py tests/test_wired_hardening.py tests/test_wired_vetting.py tests/test_wired_imports.py
```
