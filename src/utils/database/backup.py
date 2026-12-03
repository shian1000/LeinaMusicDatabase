"""
Automatic backup of the SQLite databases (music.db, tag.db, files.db, lyrics.db, checks.db and every
user's user.db when the data drive is mounted - archived as
user-<name>.<timestamp>.db) into src/database/archive/, using SQLite's online backup API so a copy is safe to
take even while the app holds an open connection.

Two call sites trigger a backup:
- main.py, once per calendar day at startup (backup_if_needed_today()).
- migrations.run_pending_migrations(), unconditionally, right before applying
  any pending schema change.

See docs/runbooks/database.md for the full picture (why this exists, how to
restore, retention).
"""

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from config.constants import CHECKS_DB_FILENAME, FILES_DB_FILENAME, LYRICS_DB_FILENAME
from settings import Settings
from utils.common.debug import flog, mlog
from utils.database.users import user_db_files

ARCHIVE_DIR = Path(str(Settings.database_dir)) / "archive"
DB_FILES = {
    "music": Path(str(Settings.database_dir)) / "music.db",
    "tag": Path(str(Settings.database_dir)) / "tag.db",
    # The music library index (utils/database/files_index.py) - rebuildable
    # by a scan, except for matches set by hand
    "files": Path(str(Settings.database_dir)) / FILES_DB_FILENAME,
    # Songs' lyrics (utils/database/lyrics_store.py)
    "lyrics": Path(str(Settings.database_dir)) / LYRICS_DB_FILENAME,
    # Which step is done with which song (utils/database/done_checks.py)
    "checks": Path(str(Settings.database_dir)) / CHECKS_DB_FILENAME,
}

_TIMESTAMP_FORMAT = "%y%m%d-%H%M"
_DATE_FORMAT = "%y%m%d"


def _unique_dest_path(name: str, timestamp: str) -> Path:
    """
    `music.YYMMDD-HHMM.db`, or `music.YYMMDD-HHMM_2.db` / `_3` / ... if that
    name is already taken. Needed because two backups can legitimately
    happen within the same minute -- e.g. main.py runs the daily backup and
    then immediately checks for pending migrations, which takes its own
    backup right before applying anything. Without this, the second backup
    would silently overwrite the first instead of being a distinct snapshot.
    """
    dest_path = ARCHIVE_DIR / f"{name}.{timestamp}.db"
    suffix = 1
    while dest_path.exists():
        suffix += 1
        dest_path = ARCHIVE_DIR / f"{name}.{timestamp}_{suffix}.db"
    return dest_path


class BackupFailedError(Exception):
    """The daily backup couldn't be taken (full disk, unreadable database, ...)."""


def _backup_one(src_path: Path, name: str, timestamp: str) -> Path:
    """Copied under a hidden temporary name first and renamed when complete: an
    interrupted backup must never leave a truncated file that counts as one
    (has_backup_today() and newest_backup_time() go by the names)."""
    dest_path = _unique_dest_path(name, timestamp)
    partial = dest_path.with_name(f".{dest_path.name}.partial")
    src_conn = sqlite3.connect(str(src_path))
    try:
        dest_conn = sqlite3.connect(str(partial))
        try:
            with dest_conn:
                src_conn.backup(dest_conn)
        finally:
            dest_conn.close()
        os.replace(partial, dest_path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        src_conn.close()
    return dest_path


def backup_databases(reason: str = "manual") -> list[Path]:
    """
    Snapshot every existing DB file into archive/, timestamped to the minute
    (same `<name>.YYMMDD-HHMM.db` convention as the pre-existing manual
    backups already in that folder).

    Uses SQLite's online backup API (`sqlite3.Connection.backup()`), not a
    plain file copy, so it's safe regardless of a concurrently open
    connection. Measured at ~2ms per database at this project's current DB
    sizes (a few hundred KB) -- cheap enough to call unconditionally rather
    than trying to make it async.
    """
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime(_TIMESTAMP_FORMAT)
    created = []
    for name, src_path in DB_FILES.items():
        if not src_path.exists():
            continue
        created.append(_backup_one(src_path, name, timestamp))
    # Each user's user.db on the data drive is an original, not a copy - skipped
    # (not an error) while the drive isn't mounted
    for username, src_path in user_db_files().items():
        created.append(_backup_one(src_path, f"user-{username}", timestamp))
    if created:
        mlog(f"Database backup ({reason}): {[p.name for p in created]}")
    return created


def has_backup_today() -> bool:
    if not ARCHIVE_DIR.exists():
        return False
    today = datetime.now().strftime(_DATE_FORMAT)
    return any(ARCHIVE_DIR.glob(f"music.{today}-*.db"))


def newest_backup_time(archive_dir: Path | None = None) -> datetime | None:
    """When the newest backup of music.db was taken (from its name), or None."""
    archive_dir = archive_dir or ARCHIVE_DIR
    newest = None
    for path in archive_dir.glob("music.*.db") if archive_dir.exists() else []:
        stamp = path.name.split(".")[1].split("_")[0]
        try:
            taken = datetime.strptime(stamp, _TIMESTAMP_FORMAT)
        except ValueError:
            continue
        newest = max(newest, taken) if newest else taken
    return newest


def backup_if_needed_today(reason: str = "daily-startup") -> list[Path]:
    """
    Called once at app startup. No-op if a backup already exists for today
    (checked by scanning archive/ filenames, not a separate marker file, to
    stay consistent with the pre-existing naming convention).

    Returns the new backups, [] when today's exists already. A failure (e.g.
    a full disk) raises BackupFailedError, for the caller to show and carry
    on - it must not block the user from opening the app.
    """
    if has_backup_today():
        return []
    try:
        return backup_databases(reason=reason)
    except Exception as exc:
        flog(f"Daily database backup failed: {exc}")
        raise BackupFailedError(str(exc) or type(exc).__name__) from exc
