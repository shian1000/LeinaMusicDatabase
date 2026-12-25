"""
Fetching Leina Player's requests from the "Leina server": a rented machine
running MusicDatabaseWired, for people without a way to this one (ADR-0006,
"First public use"; the app's ADR 0020). Settings -> Server -> "Leina server"
sets it up, Manage database -> "Fetch requests from the Leina server" fetches,
and so does the automation when switched on there (off by default).

This side always opens the connection, over ssh with a key of its own that can
only run the server's handover command (musicdatabase_core/handover.py has the
words). Nothing that comes back is trusted: each file passes the checks a
request package's does and is recorded like one, so no account's permissions
ever apply to it. The server is told a request is done only once the file is on
the disk here; whatever fails before that is offered again, and skipped then if
it had got here after all.

Everything about it is in LEINA_SERVER_DIR (.secrets/, never committed):
config.json, our key pair, the server's accepted key (known_hosts), state.json.
"""

import base64
import binascii
import contextlib
import hashlib
import json
import re
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from config.constants import (LEINA_SERVER_DIR, LEINA_SERVER_SILENT_HOURS, LEINA_SERVER_TIMEOUT,
                              PHONE_REQUEST_MAX_BYTES)
from musicdatabase_core import handover as protocol
from musicdatabase_core.file_tools import now_iso, write_atomically
from musicdatabase_core.inbox_files import INBOX_KEPT_FOLDERS
from musicdatabase_core.request_format import REQUEST_NAME_RE, SQLITE_HEADER
from utils.common.debug import flog
from utils.common.json_file import read_json
from utils.database import inbox_requests
from utils.database.request_packages import PackageError, PackageFile, add_to_inbox

FOLDER = LEINA_SERVER_DIR
TIMEOUT_SECONDS = LEINA_SERVER_TIMEOUT
# Neither may look like an ssh option
_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}")
_USER_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_MAX_BATCHES = 50


class LeinaServerError(Exception):
    """Fetching failed; the message says why. What wasn't confirmed is still on the server."""


class StoringPostponed(LeinaServerError):
    """The app opened meanwhile: not a problem of the server's, so not remembered as one."""


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    user: str


@dataclass
class FetchResult:
    added: list[str] = field(default_factory=list)
    already_there: list[str] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)  # (name, why): stays on the server


# ==================== setup ====================

def config_path():
    return FOLDER / "config.json"


def key_path():
    return FOLDER / "id_ed25519"


def known_hosts_path():
    return FOLDER / "known_hosts"


def state_path():
    return FOLDER / "state.json"


def _write(path, value) -> None:
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomically(path, json.dumps(value, indent=2) if not isinstance(value, str) else value)


def load_config() -> ServerConfig | None:
    saved = read_json(config_path(), {}, "Leina server config")
    try:
        config = ServerConfig(saved["host"], saved["port"], saved["user"])
        _check(config)
    except (KeyError, TypeError, ValueError):
        return None
    return config


def _check(config: ServerConfig) -> None:
    if not _HOST_RE.fullmatch(config.host):
        raise ValueError(f"{config.host!r} isn't a server's address")
    if not isinstance(config.port, int) or not 1 <= config.port <= 65535:
        raise ValueError(f"{config.port} isn't a port")
    if not _USER_RE.fullmatch(config.user):
        raise ValueError(f"{config.user!r} isn't a user name")


def save_config(config: ServerConfig) -> None:
    _check(config)
    before = load_config()
    if before is not None and (before.host, before.port) != (config.host, config.port):
        known_hosts_path().unlink(missing_ok=True)
    _write(config_path(), {**read_json(config_path(), {}), **asdict(config)})


def automatic() -> bool:
    return read_json(config_path(), {}).get("automatic") is True and not missing_setup()


def set_automatic(on: bool) -> None:
    _write(config_path(), {**read_json(config_path(), {}), "automatic": bool(on)})


def missing_setup() -> list[str]:
    missing = []
    if load_config() is None:
        missing.append("the address isn't set")
    if not key_path().exists():
        missing.append("there's no key yet")
    if not known_hosts_path().exists():
        missing.append("the server's key isn't accepted yet")
    return missing


def public_key() -> str:
    """Our public key, the pair made the first time."""
    if not key_path().exists():
        FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "musicdatabase-fetch",
                            "-f", str(key_path())], check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise LeinaServerError(f"the key couldn't be made: {exc}") from None
    return key_path().with_name(key_path().name + ".pub").read_text().strip()


def offered_server_key() -> tuple[str, str]:
    """(the known_hosts line, its SHA256 code) the server shows now, for the
    owner to compare before accept_server_key()."""
    config = load_config()
    if config is None:
        raise LeinaServerError("the address isn't set")
    try:
        scan = subprocess.run(["ssh-keyscan", "-T", "10", "-t", "ed25519", "-p", str(config.port), config.host],
                              capture_output=True, text=True, timeout=30)
        lines = [line for line in scan.stdout.splitlines() if line and not line.startswith("#")]
        if len(lines) != 1:
            raise LeinaServerError(f"{config.host} port {config.port} didn't show a key")
        shown = subprocess.run(["ssh-keygen", "-l", "-f", "-"], input=lines[0] + "\n", capture_output=True, text=True,
                               timeout=10, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LeinaServerError(f"the server's key can't be read: {exc}") from None
    return lines[0], shown.stdout.split()[1]


def accept_server_key(line: str) -> None:
    _write(known_hosts_path(), line + "\n")


# ==================== the connection ====================

def ssh_command(command: str) -> list[str]:
    config = load_config()
    # -F /dev/null: nothing from the owner's own ssh settings (another key, an agent, a proxy)
    return ["ssh", "-F", "/dev/null", "-T", "-i", str(key_path()), "-p", str(config.port), "-l", config.user,
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts_path()}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no",
            "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2", "--", config.host, command]


def _run(command: str, sent: bytes = b"") -> bytes:
    """What the server answers to one of protocol.COMMANDS."""
    timed_out = threading.Event()
    with tempfile.TemporaryFile() as told, tempfile.TemporaryFile() as stdin:
        stdin.write(sent)
        stdin.seek(0)
        try:
            process = subprocess.Popen(ssh_command(command), stdin=stdin, stdout=subprocess.PIPE, stderr=told)
        except OSError as exc:
            raise LeinaServerError(f"ssh can't be started: {exc}") from None

        def give_up():
            timed_out.set()
            process.kill()
        timer = threading.Timer(TIMEOUT_SECONDS, give_up)
        timer.start()
        try:
            with process.stdout as output:
                answer = output.read(protocol.MAX_ANSWER_BYTES + 1)
            if len(answer) > protocol.MAX_ANSWER_BYTES:
                process.kill()
            code = process.wait()
        finally:
            timer.cancel()
        if len(answer) > protocol.MAX_ANSWER_BYTES:
            raise LeinaServerError("the server's answer is too long")
        if timed_out.is_set():
            raise LeinaServerError("the server didn't answer in time")
        if code != 0:
            told.seek(0)
            lines = told.read(4000).decode("utf-8", "replace").split("\n")
            # Printed in a terminal: no control characters from another machine
            reason = " ".join("".join(c for c in line if c.isprintable()) for line in lines if line.strip())
            if "HOST IDENTIFICATION HAS CHANGED" in reason:
                reason = ("another server answers at that address, or it was set up anew: its key isn't the accepted "
                          "one. If you didn't change it, don't accept the new key")
            raise LeinaServerError(reason or f"ssh ended with {code}")
    return answer


def _ask(command: str, sent: bytes = b"") -> dict:
    try:
        answer = json.loads(_run(command, sent))
    except (ValueError, RecursionError):
        raise LeinaServerError("the server's answer can't be read") from None
    if not isinstance(answer, dict) or answer.get("format") != protocol.FORMAT:
        raise LeinaServerError("the server speaks another version - update MusicDatabase there or here")
    return answer


def waiting_on_server() -> int:
    waiting = _ask(protocol.WAITING).get("waiting")
    if not isinstance(waiting, int):
        raise LeinaServerError("the server's answer can't be read")
    return waiting


# ==================== fetching ====================

def _shown(name) -> str:
    return "".join(c for c in str(name)[:120] if c.isprintable())


def _checked(entry: dict) -> tuple[PackageFile | None, str | None]:
    """(the file, None), or (None, why it isn't taken)."""
    name = entry.get("name")
    match = REQUEST_NAME_RE.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        return None, "isn't a request file name"
    try:
        data = base64.b64decode(entry.get("data"), validate=True)
    except (binascii.Error, TypeError, ValueError):
        return None, "came damaged"
    if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
        return None, "came damaged"
    if len(data) > PHONE_REQUEST_MAX_BYTES:
        return None, f"is bigger than {PHONE_REQUEST_MAX_BYTES} bytes"
    if not data.startswith(SQLITE_HEADER):
        return None, "isn't an SQLite file"
    return PackageFile(name, data, match.group("user")), None


def _log_different(files: list[PackageFile]) -> None:
    """Of those already here by name: ones with other contents, kept only in the server's processed/."""
    for file in files:
        for folder in INBOX_KEPT_FOLDERS:
            path = inbox_requests.INBOX_DIR / folder / file.name
            if path.is_file() and path.read_bytes() != file.data:
                flog(f"Leina server: {file.name} is in the inbox already with other contents - kept as it was")


def _fetch_batch(result: FetchResult, storing) -> bool:
    """One take and its confirmation; whether more is worth asking for."""
    answer = _ask(protocol.TAKE)
    entries, waiting = answer.get("requests"), answer.get("waiting")
    if not isinstance(entries, list) or not isinstance(waiting, int) or not all(isinstance(e, dict) for e in entries):
        raise LeinaServerError("the server's answer can't be read")
    files, seen = [], {name for name, _why in result.refused}
    for entry in entries:
        file, why = _checked(entry)
        if file is not None:
            files.append(file)
        elif _shown(entry.get("name")) not in seen:
            result.refused.append((_shown(entry.get("name")), why))
    files = list({file.name: file for file in files}.values())
    if not files:
        return False
    try:
        with storing():
            stored = add_to_inbox(files, {"package": "Leina server", "leina_server": True})
            _log_different([file for file in files if file.name in stored.already_there])
    except (PackageError, OSError, inbox_requests.InboxFileError) as exc:
        raise LeinaServerError(f"the requests can't be stored: {exc}") from None
    result.added += stored.added
    result.already_there += stored.already_there
    confirmed = _ask(protocol.DONE, json.dumps({"done": [
        {"name": file.name, "sha256": hashlib.sha256(file.data).hexdigest()} for file in files]}).encode()).get("done")
    if not isinstance(confirmed, list):
        raise LeinaServerError("the server's answer can't be read")
    return bool(confirmed) and waiting > len(entries)


def fetch_requests(storing=contextlib.nullcontext) -> FetchResult:
    """Everything waiting on the server into the inbox's new/. Raises
    LeinaServerError; what had been stored until then stays stored. `storing`
    is entered only while writing into the inbox: the automation takes its
    lock there, so the app never waits for the network."""
    missing = missing_setup()
    if missing:
        raise LeinaServerError(f"not set up: {', '.join(missing)}")
    if not inbox_requests.inbox_available():
        raise LeinaServerError(f"the inbox isn't available: {inbox_requests.inbox_unavailable_message()}")
    result = FetchResult()
    try:
        for _ in range(_MAX_BATCHES):
            if not _fetch_batch(result, storing):
                break
    except StoringPostponed:
        raise
    except LeinaServerError as exc:
        _remember_failure(str(exc))
        raise
    _write(state_path(), {"last_ok": now_iso()})
    return result


def result_text(result: FetchResult) -> str:
    parts = [f"{len(result.added)} new request file(s)"]
    if result.already_there:
        parts.append(f"{len(result.already_there)} already here")
    if result.refused:
        parts.append(f"{len(result.refused)} not taken, left on the server: "
                     + "; ".join(f"{name} {why}" for name, why in result.refused[:5]))
    return ", ".join(parts)


# ==================== how it has been going ====================

def status() -> dict:
    """{"last_ok"} and, while it fails, {"failing_since", "problem", "reported"}."""
    return read_json(state_path(), {})


def _remember_failure(problem: str) -> None:
    state = status()
    _write(state_path(), {**state, "failing_since": state.get("failing_since") or now_iso(), "problem": problem})


def silent_too_long() -> str | None:
    """A sentence once fetching has failed for LEINA_SERVER_SILENT_HOURS, else None."""
    state = status()
    try:
        since = datetime.fromisoformat(state["failing_since"])
        long = datetime.now(since.tzinfo) - since >= timedelta(hours=LEINA_SERVER_SILENT_HOURS)
    except (KeyError, TypeError, ValueError):
        return None
    return (f"Requests can't be fetched from the Leina server since {since:%Y-%m-%d %H:%M}: "
            f"{state.get('problem')}") if long else None


def report_long_silence() -> None:
    """For the automation: once per outage, among what the app shows at its next start."""
    message = silent_too_long()
    if message is None or status().get("reported"):
        return
    try:
        inbox_requests.add_auto_report([{"at": now_iso(), "kind": "leina_server", "text": message}])
    except inbox_requests.InboxFileError:
        return
    _write(state_path(), {**status(), "reported": True})
