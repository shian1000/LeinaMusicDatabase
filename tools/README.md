# tools/

Reusable scripts for operations that were repeated by hand enough times to be worth documenting.
Not a place for one-off commands — see `AGENTS.md` → Tools before adding another one here.

## `db_inspect.py`

**What it does:** prints a read-only report of the SQLite databases (`music.db`, `tag.db`, `files.db`) — file path, size, row
counts for the key tables, which migrations (`schema_version`) have been applied, whether
the app (or the automatic inbox pass) is using them right now, and how many backups exist in
`src/database/archive/`.

**When to use it:** before any direct, out-of-band read/write against `music.db`, `tag.db` or `files.db` —
exactly the moment `AGENTS.md` → Database safety says to confirm the exact DB state and check for
a live `main.py` process. Replaces retyping an ad-hoc `sqlite3 ... "SELECT COUNT(*) ..."` each
time.

**Invocation:**

```bash
python tools/db_inspect.py
```

**Files or data it may change:** none. Every database connection is opened read-only (SQLite's
`mode=ro` URI) — it cannot mutate any database even by accident.

**Dry-run / backup behavior:** not applicable; this tool never writes.

**Known limitations:** row/migration counts only — it doesn't run `PRAGMA integrity_check`,
validate foreign keys, or inspect what's actually inside `archive/` snapshots beyond counting
them. Whether the app runs is read from its lock (`utils/database/app_lock.py`, flock, so
Linux/macOS only): "yes" for an open app, "no, but … writing now" while the automatic pass, mdcli or a script
holds it, "unknown" (treat as running) when
the lock can't be checked. It takes the lock exclusively for an instant, so an app starting at
that moment waits that long; it never creates the lock file.
