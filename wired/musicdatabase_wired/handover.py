"""`mdw.py handover`: the only thing the home server's ssh key can run here. It lists
and gives the valid requests and moves the confirmed ones to processed/; what it's told
is one of three exact words, and a confirmation names files by a request's name and
hash, so it reaches nothing else. The words are in musicdatabase_core/handover.py."""

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from musicdatabase_core import handover as protocol
from musicdatabase_core.inbox_files import INBOX_PROCESSED, INBOX_VALID
from musicdatabase_core.request_format import REQUEST_NAME_RE

from .config import Config
from .request_folders import PRIVATE_FOLDER


def _waiting(valid: Path) -> list[Path]:
    if not valid.is_dir():
        return []
    return sorted(path for path in valid.iterdir()
                  if REQUEST_NAME_RE.match(path.name) and path.is_file() and not path.is_symlink())


def _take(valid: Path) -> dict:
    waiting = _waiting(valid)
    requests, total = [], 0
    for path in waiting[:protocol.MAX_FILES]:
        data = path.read_bytes()
        total += len(data)
        requests.append({"name": path.name, "sha256": hashlib.sha256(data).hexdigest(),
                         "data": base64.b64encode(data).decode("ascii")})
        if total >= protocol.MAX_BATCH_BYTES:
            break
    return {"waiting": len(waiting), "requests": requests}


def _has(path: Path, sha256: str) -> bool:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == sha256
    except OSError:
        return False


def _done(inbox: Path, sent: bytes) -> dict:
    entries = json.loads(sent)["done"]
    processed = inbox / INBOX_PROCESSED
    processed.mkdir(mode=PRIVATE_FOLDER, exist_ok=True)
    done = []
    for entry in entries[:protocol.MAX_FILES]:
        name, sha256 = entry["name"], entry["sha256"]
        if not isinstance(name, str) or not REQUEST_NAME_RE.match(name):
            continue
        path, target = inbox / INBOX_VALID / name, processed / name
        if _has(path, sha256):
            os.replace(path, target)
            os.utime(target)  # processed/ is cleaned by when a file came into it
        elif not _has(target, sha256):
            continue
        done.append(name)
    return {"done": done}


def run(config: Config, command: str) -> int:
    os.umask(0o077)
    if command not in protocol.COMMANDS:
        print("This key can only fetch requests.", file=sys.stderr)
        return 2
    try:
        if command == protocol.TAKE:
            answer = _take(config.inbox_dir / INBOX_VALID)
        elif command == protocol.WAITING:
            answer = {"waiting": len(_waiting(config.inbox_dir / INBOX_VALID))}
        else:
            sent = sys.stdin.buffer.read(protocol.MAX_DONE_BYTES + 1)
            if len(sent) > protocol.MAX_DONE_BYTES:
                raise ValueError("too long")
            answer = _done(config.inbox_dir, sent)
    except (ValueError, KeyError, TypeError):
        print("The confirmation can't be read.", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"The inbox can't be read: {exc.strerror}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps({"format": protocol.FORMAT, **answer}))
    return 0
