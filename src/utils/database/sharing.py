"""
Copy music.db, tag.db, files.db (the music library index) and lyrics.db into
the sharing folder (Settings.sharing_dir) that the MusicDatabaseApp mobile
client downloads from (lyrics.db only one song at a time, GET /lyrics/<id>), plus installing the systemd user service that serves
that folder over VPN (sharing_server.py) and the timer that runs the
automatic pass over the phone's requests (auto_resolve_requests.py).

Contract the app relies on (see docs/runbooks/database.md -> "Sharing with
the mobile app"):
- <sharing_dir>/music.db, tag.db and files.db are always complete SQLite
  files - each is written to a temp file next to it and os.replace()d in, so
  a download in progress never sees half a file;
- all come from the same moment - every temp copy is made before any
  is swapped in.

Two call sites:
- main.py, once a day after the daily backup and library scan (share_databases_quietly()).
- Settings -> "Submit database for sharing" (share_databases()).
"""

import os
import re
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from musicdatabase_core import request_review
from config.constants import (
    INBOX_AUTO_TICK,
    INBOX_AUTO_SERVICE_NAME,
    INBOX_AUTO_STARTUP_DELAY,
    PHONE_INBOX_LIMIT_BYTES,
    PHONE_REQUEST_MAX_BYTES,
    SHARING_SERVICE_NAME,
    SHARING_STARTUP_DELAY,
    SHARING_TLS_DIR,
)
from settings import VPN_OFF, VPN_TAILSCALE, Settings, drive_unavailable_message, sharing_dir_available
from utils.common.debug import flog, mlog
from utils.database.backup import DB_FILES
from utils.database.files_index import local_library_path

SHARING_DIR = Path(str(Settings.sharing_dir)) if Settings.sharing_dir else None
SHARING_DRIVE_MOUNT = Path(str(Settings.sharing_drive_mount)) if Settings.sharing_drive_mount else None
SHARING_LAN_INTERFACE = Settings.sharing_lan_interface
SHARING_VPN = Settings.sharing_vpn
SHARING_ADDRESSES = list(Settings.sharing_addresses)
PHONE_INBOX_DIR = Path(str(Settings.phone_inbox_dir)) if Settings.phone_inbox_dir else None
USERS_DIR = Path(str(Settings.users_dir)) if Settings.users_dir else None
GLOBAL_MOOD_CHANGES_DIR = Path(str(Settings.global_mood_changes_dir)) if Settings.global_mood_changes_dir else None
SERVER_SCRIPT = Path(__file__).with_name("sharing_server.py")
REPO_ROOT = Path(__file__).resolve().parents[3]
INBOX_AUTO_SCRIPT = REPO_ROOT / "auto_resolve_requests.py"
SYSTEMD_USER_DIR = Path.home() / ".config" / "systemd" / "user"

# Must never be named music.db / tag.db - the server would serve a half-written file.
_TMP_SUFFIX = ".tmp"


class SharingUnavailableError(Exception):
    """The sharing folder can't be written right now (e.g. the data drive isn't plugged in)."""


class NoListenAddressError(Exception):
    """The server unit would have no address to listen on: the server would
    exit at once ("No address to serve on")."""


def _ensure_sharing_dir() -> None:
    # Never mkdir under an unmounted mount point: the folder would land on the
    # system disk instead of the external drive. Without a drive the folder
    # itself must exist - the owner creates it, so a typo doesn't.
    if not sharing_dir_available(SHARING_DRIVE_MOUNT, SHARING_DIR):
        raise SharingUnavailableError(drive_unavailable_message(SHARING_DRIVE_MOUNT, SHARING_DIR))
    SHARING_DIR.mkdir(parents=True, exist_ok=True)


def _copy_to_tmp(src_path: Path, tmp_path: Path) -> None:
    tmp_path.unlink(missing_ok=True)
    src_conn = sqlite3.connect(str(src_path))
    dest_conn = sqlite3.connect(str(tmp_path))
    try:
        with dest_conn:
            src_conn.backup(dest_conn)
    finally:
        src_conn.close()
        dest_conn.close()


def _refresh_lyrics_latin() -> None:
    """The lyrics' Latin texts brought up to date before lyrics.db is copied;
    a failure only leaves them as they were (never blocks the copy)."""
    from utils.database.lyrics_store import lyrics_db_session, refresh_lyrics_latin
    from utils.database.user_datatables import sqlite_session

    lyrics_db, music_db = DB_FILES.get("lyrics"), DB_FILES.get("music")
    if not (lyrics_db and lyrics_db.exists() and music_db and music_db.exists()):
        return
    try:
        with sqlite_session(music_db) as music_session, lyrics_db_session(lyrics_db) as lyrics_session:
            refresh_lyrics_latin(music_session, lyrics_session)
    except Exception as exc:
        flog(f"Lyrics in Latin letters not refreshed (non-fatal): {exc}")


def _refresh_transliterations() -> None:
    """The automatic transliterations of names and titles brought up to date before
    music.db is copied (transliterations.py); a failure only leaves them as
    they were (never blocks the copy)."""
    from utils.database.transliterations import refresh_transliterations
    from utils.database.user_datatables import sqlite_session

    music_db = DB_FILES.get("music")
    if not (music_db and music_db.exists()):
        return
    try:
        with sqlite_session(music_db) as session:
            refresh_transliterations(session)
            session.commit()
    except Exception as exc:
        flog(f"Transliterations not refreshed (non-fatal): {exc}")


def share_databases() -> list[Path]:
    """
    Copy every existing DB file into SHARING_DIR and return the published
    paths. Uses SQLite's online backup API (like backup.py), so it's safe
    while the app has the database open.

    Raises SharingUnavailableError when the drive isn't mounted; other
    errors (disk full, ...) propagate too, after cleaning up temp files.
    """
    _ensure_sharing_dir()
    _refresh_transliterations()
    _refresh_lyrics_latin()
    pending = []
    try:
        for name, src_path in DB_FILES.items():
            # checks.db is the steps' own bookkeeping, of no use to Leina Radio
            if name == "checks" or not src_path.exists():
                continue
            dest_path = SHARING_DIR / src_path.name
            tmp_path = SHARING_DIR / (src_path.name + _TMP_SUFFIX)
            _copy_to_tmp(src_path, tmp_path)
            pending.append((tmp_path, dest_path))
        for tmp_path, dest_path in pending:
            os.replace(tmp_path, dest_path)
    finally:
        for tmp_path, _ in pending:
            tmp_path.unlink(missing_ok=True)
    published = [dest for _, dest in pending]
    if published:
        mlog(f"Databases shared to {SHARING_DIR}: {[p.name for p in published]}")
    return published


def share_databases_quietly() -> list[Path]:
    """
    share_databases() for the startup path: any failure is logged and
    swallowed, so a missing drive never blocks opening the app.
    """
    try:
        return share_databases()
    except SharingUnavailableError as exc:
        flog(f"Database sharing skipped: {exc}")
    except Exception as exc:
        flog(f"Database sharing failed (non-fatal): {exc}")
    return []


# ==================== systemd user service ====================

# Left unquoted in a unit, so units written before quoting stay the same
_SYSTEMD_PLAIN_ARG = re.compile(r"[A-Za-z0-9_./:@+=,-]+")


def _arg(value, variables: bool = True) -> str:
    """One argument of a unit's ExecStart= (or an Environment= assignment,
    `variables` False): systemd splits the line at spaces, so anything but
    plain characters goes in double quotes with \\ and " escaped, % (a
    specifier) doubled, and $ (a variable, ExecStart= only) too."""
    text = str(value)
    if _SYSTEMD_PLAIN_ARG.fullmatch(text):
        return text
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if variables:
        text = text.replace("$", "$$")
    return f'"{text}"'


def _service_unit(python: str) -> str:
    command = f"{_arg(python)} {_arg(SERVER_SCRIPT)} --dir {_arg(SHARING_DIR)}"
    # No --mount: SHARING_DIR is on the system disk
    if SHARING_DRIVE_MOUNT is not None:
        command += f" --mount {_arg(SHARING_DRIVE_MOUNT)}"
    command += f" --port {Settings.sharing_port}"
    if SHARING_LAN_INTERFACE:
        command += f" --lan-interface {_arg(SHARING_LAN_INTERFACE)}"
    # Nothing added for Tailscale (the server script's own default), so a
    # unit written before SHARING_VPN existed stays the same
    if SHARING_VPN != VPN_TAILSCALE:
        command += " --no-tailscale"
    if SHARING_VPN not in (VPN_TAILSCALE, VPN_OFF):
        command += f" --vpn-interface {_arg(SHARING_VPN)}"
    for address in SHARING_ADDRESSES:
        command += f" --address {_arg(address)}"
    command += (f" --inbox {_arg(PHONE_INBOX_DIR)} --max-request-bytes {PHONE_REQUEST_MAX_BYTES}"
                f" --inbox-limit-bytes {PHONE_INBOX_LIMIT_BYTES}")
    command += f" --users {_arg(USERS_DIR)} --mood-changes {_arg(GLOBAL_MOOD_CHANGES_DIR)}"
    # The library's files for /library/<files.id>; an smb:// library isn't served
    library = local_library_path()
    if library is not None:
        command += f" --library {_arg(library)}"
    if Settings.sharing_tls:
        command += f" --tls-dir {_arg(SHARING_TLS_DIR)}"
    return f"""[Unit]
Description=MusicDatabase - serve music.db/tag.db/files.db and the music library's files to the mobile app, log it in and take its requests, over VPN and the LAN

[Service]
ExecStart={command}
Restart=always
RestartSec=10
RestartPreventExitStatus=2
"""


def _timer_unit() -> str:
    return f"""[Unit]
Description=Start the MusicDatabase sharing server shortly after login

[Timer]
OnStartupSec={SHARING_STARTUP_DELAY}
Unit={SHARING_SERVICE_NAME}.service

[Install]
WantedBy=timers.target
"""


def _inbox_service_unit(python: str) -> str:
    # The venv's bin first: the YouTube checks run its yt-dlp (and deno)
    path = f"{Path(python).parent}:/usr/local/bin:/usr/bin:/bin"
    return f"""[Unit]
Description=MusicDatabase automation - settle Leina Radio's new requests where its rules allow, share the databases, publish them on GitHub

[Service]
Type=oneshot
WorkingDirectory={str(REPO_ROOT).replace("%", "%%")}
Environment={_arg(f"PATH={path}", variables=False)}
ExecStart={_arg(python)} {_arg(INBOX_AUTO_SCRIPT)}
Nice=10
"""


def _inbox_timer_unit() -> str:
    return f"""[Unit]
Description=Run the MusicDatabase automation every {INBOX_AUTO_TICK} - each run does what Settings -> Automation makes due

[Timer]
OnStartupSec={INBOX_AUTO_STARTUP_DELAY}
OnUnitActiveSec={INBOX_AUTO_TICK}
Unit={INBOX_AUTO_SERVICE_NAME}.service

[Install]
WantedBy=timers.target
"""


def _inbox_path_unit() -> str:
    # PathChanged=, not PathExists=: with the app open the answers have to
    # wait, and a file that stays there would start the service over and over
    return f"""[Unit]
Description=Run the MusicDatabase automation as soon as an answer from MDB Portable comes

[Path]
PathChanged={f"{PHONE_INBOX_DIR}/{request_review.WAKE_FILE}".replace("%", "%%")}
Unit={INBOX_AUTO_SERVICE_NAME}.service

[Install]
WantedBy=paths.target
"""


def _systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True, capture_output=True, text=True)


def server_python() -> str:
    # The server is stdlib-only, so it runs on the system interpreter and
    # keeps working if the venv is rebuilt.
    return shutil.which("python3", path="/usr/bin:/bin") or sys.executable


def service_unit_path() -> Path:
    return SYSTEMD_USER_DIR / f"{SHARING_SERVICE_NAME}.service"


def service_unit_current() -> bool:
    """Whether the installed server unit is the one install_sharing_service()
    would write now (same folders, interface and library)."""
    path = service_unit_path()
    return path.exists() and path.read_text() == _service_unit(server_python())


def service_unit_has_address() -> bool:
    """Whether the unit _service_unit() writes gives the server an address -
    from the settings this process started with, which are what it writes,
    not .env (that may have changed since; see sharing_setup.restart_needed())."""
    return bool(SHARING_LAN_INTERFACE or SHARING_VPN != VPN_OFF or SHARING_ADDRESSES)


def install_sharing_service() -> list[str]:
    """
    Write (or overwrite) the user service + timer, enable the timer and
    (re)start the server now. Idempotent: re-running replaces the units and
    restarts the server on the current script/paths. Returns a log of the
    steps taken, for the menu to print.

    Raises NoListenAddressError, writing nothing, when the server would have
    no address to listen on - never an installed server that can't start -
    and SharingUnavailableError when SHARING_DIR isn't set.
    """
    if SHARING_DIR is None:
        raise SharingUnavailableError(drive_unavailable_message(None))
    if not service_unit_has_address():
        raise NoListenAddressError(
            "the server would have no address to listen on (SHARING_LAN_INTERFACE, SHARING_VPN and "
            "SHARING_ADDRESSES are all empty in the settings MusicDatabase started with)")
    python = server_python()
    SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)
    service_path = service_unit_path()
    timer_path = SYSTEMD_USER_DIR / f"{SHARING_SERVICE_NAME}.timer"
    service_path.write_text(_service_unit(python))
    timer_path.write_text(_timer_unit())
    # The automatic pass needs the app's packages: the venv's interpreter
    inbox_service_path = SYSTEMD_USER_DIR / f"{INBOX_AUTO_SERVICE_NAME}.service"
    inbox_timer_path = SYSTEMD_USER_DIR / f"{INBOX_AUTO_SERVICE_NAME}.timer"
    inbox_service_path.write_text(_inbox_service_unit(sys.executable))
    inbox_path_path = SYSTEMD_USER_DIR / f"{INBOX_AUTO_SERVICE_NAME}.path"
    inbox_timer_path.write_text(_inbox_timer_unit())
    inbox_path_path.write_text(_inbox_path_unit())
    steps = [f"Wrote {path}" for path in (service_path, timer_path, inbox_service_path, inbox_timer_path,
                                          inbox_path_path)]

    _systemctl("daemon-reload")
    _systemctl("enable", f"{SHARING_SERVICE_NAME}.timer")
    steps.append(f"Enabled {SHARING_SERVICE_NAME}.timer (starts the server {SHARING_STARTUP_DELAY} after login)")
    _systemctl("restart", f"{SHARING_SERVICE_NAME}.service")
    steps.append(f"Started {SHARING_SERVICE_NAME}.service now")
    _systemctl("enable", "--now", f"{INBOX_AUTO_SERVICE_NAME}.timer")
    steps.append(f"Enabled {INBOX_AUTO_SERVICE_NAME}.timer (wakes every {INBOX_AUTO_TICK}: new requests and the "
                 "GitHub publish, as often as Settings -> Automation says)")
    _systemctl("enable", "--now", f"{INBOX_AUTO_SERVICE_NAME}.path")
    steps.append(f"Enabled {INBOX_AUTO_SERVICE_NAME}.path (the same at once when MDB Portable sends an answer)")
    return steps


@dataclass(frozen=True)
class UnitFile:
    path: Path
    installed: bool
    text: str
    # Installed, but not what install_sharing_service() would write now
    outdated: bool = False


def unit_files() -> list[UnitFile]:
    """The five units, read-only for Help: each as installed on disk, or -
    when it isn't - what install_sharing_service() would write now."""
    python = server_python()
    expected = {
        f"{SHARING_SERVICE_NAME}.service": _service_unit(python),
        f"{SHARING_SERVICE_NAME}.timer": _timer_unit(),
        f"{INBOX_AUTO_SERVICE_NAME}.service": _inbox_service_unit(sys.executable),
        f"{INBOX_AUTO_SERVICE_NAME}.timer": _inbox_timer_unit(),
        f"{INBOX_AUTO_SERVICE_NAME}.path": _inbox_path_unit(),
    }
    files = []
    for name, would_write in expected.items():
        path = SYSTEMD_USER_DIR / name
        try:
            text = path.read_text()
        except OSError:
            files.append(UnitFile(path, False, would_write))
            continue
        files.append(UnitFile(path, True, text, outdated=text != would_write))
    return files


def sharing_service_disable_hint() -> str:
    units = [f"{name}.{kind}" for name in (SHARING_SERVICE_NAME, INBOX_AUTO_SERVICE_NAME)
             for kind in ("timer", "service")] + [f"{INBOX_AUTO_SERVICE_NAME}.path"]
    return (
        f"systemctl --user disable --now {' '.join(units)}\n"
        f"rm {' '.join(f'{SYSTEMD_USER_DIR}/{unit}' for unit in units)}\n"
        f"systemctl --user daemon-reload"
    )
