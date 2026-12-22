"""What a sharing server answers under /users/<name>/<segment>[/<key>]: the
synced collections (sync_collections.py), listens, cover pictures and the
user's covers of global moods. Both servers (sharing_server.py and MDW's
"sync" add-on) only route the request here, check whose token it is and read
the body; every rule and answer is UserData's. The app's contract is
tests/contract/."""

import json
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from http import HTTPStatus
from urllib.parse import parse_qs

from . import listen_sync, mood_sync, playlist_sync, user_covers
from .server_rules import COVER_CACHE_CONTROL, GLOBAL_MOOD_COVER_MAX_BODY_BYTES, LISTEN_MAX_BODY_BYTES, plain_int
from .sync_collections import COLLECTIONS, Collection


@dataclass(frozen=True)
class Answer:
    status: HTTPStatus
    body: bytes
    content_type: str
    cache_control: str = "no-store"


def json_answer(status: HTTPStatus, payload) -> Answer:
    return Answer(status, json.dumps(payload).encode(), "application/json")


def text_answer(status: HTTPStatus, detail: str | None = None) -> Answer:
    return Answer(status, f"{status.value} {status.phrase}{f' - {detail}' if detail else ''}\n".encode(),
                  "text/plain; charset=utf-8")


class _Refuse(Exception):
    """Ends a request with a short text answer."""

    def __init__(self, status: HTTPStatus, detail: str | None = None):
        self.status, self.detail = status, detail


_BAD = HTTPStatus.BAD_REQUEST


@dataclass(frozen=True)
class Endpoint:
    """One segment: what a server must know before it reads the body."""
    methods: tuple[str, ...]  # another one -> 405
    label: str                # "another user's <label>", for a foreign token's 403
    max_body: int             # of a PUT / POST
    run: Callable             # (username, method, key, query, body, content type) -> Answer
    # Whether the path has a key; None = with every method but GET, which lists
    keyed: bool | None = None

    def is_path(self, key: str | None) -> bool:
        return self.keyed is None or self.keyed == (key is not None)

    def serves(self, method: str, key: str | None) -> bool:
        """False -> 404."""
        return self.is_path(key) and (self.keyed is not None or (method == "GET") == (key is None))


class UserData:
    def __init__(self, users_dir: str, music_db: str, max_playlist_bytes: int | None = None):
        """`max_playlist_bytes`: a playlist's or mood's body, instead of the collections' own limit."""
        self.users_dir, self.music_db = users_dir, music_db
        # Storing a blob, checking a cover exists + the write naming it, and the
        # clean-up never interleave, so a clean-up can't remove a blob between
        # the check and the commit
        self._covers_lock = threading.Lock()
        self.endpoints = {spec.path: Endpoint(
            ("GET", "PUT", "DELETE"), spec.label,
            max_playlist_bytes if max_playlist_bytes and spec.path in ("playlists", "moods") else spec.max_body,
            partial(self._collection, spec)) for spec in COLLECTIONS}
        self.endpoints["listens"] = Endpoint(("GET", "POST"), "listens", LISTEN_MAX_BODY_BYTES, self._listens, False)
        self.endpoints["covers"] = Endpoint(("GET", "PUT"), "covers", user_covers.MAX_COVER_BYTES, self._cover, True)
        self.endpoints["global-mood-covers"] = Endpoint(("GET", "PUT"), "covers", GLOBAL_MOOD_COVER_MAX_BODY_BYTES,
                                                        self._global_mood_covers)

    def answer(self, endpoint: Endpoint, username: str, method: str, key: str | None, query: str,
               body: bytes | None, content_type: str | None) -> Answer:
        """The answer to a request whose token is `username`'s, `body` read
        whole (None for a GET / DELETE)."""
        try:
            return endpoint.run(username, method, key, parse_qs(query), body, content_type)
        except _Refuse as exc:
            return text_answer(exc.status, exc.detail)
        except user_covers.CoverMissingError as exc:
            return json_answer(_BAD, {"error": "cover_missing", "cover": exc.cover})

    @contextmanager
    def _user_db(self, connect: Callable, username: str, log_name: str, action: str):
        """`username`'s user.db by `connect` (a sync module's). 503 when it
        isn't migrated yet (the server never migrates) or can't be read or written."""
        conn = None
        try:
            conn = connect(os.path.join(self.users_dir, username, playlist_sync.USER_DB_FILENAME))
            yield conn
        except playlist_sync.NotMigratedError as exc:
            print(f"{log_name}: {exc}", flush=True)
            raise _Refuse(HTTPStatus.SERVICE_UNAVAILABLE, "this user's database isn't ready yet") from None
        except (OSError, sqlite3.Error) as exc:
            print(f"{log_name}: {f'{action} failed: ' if conn else ''}{exc}", flush=True)
            raise _Refuse(HTTPStatus.SERVICE_UNAVAILABLE) from None
        finally:
            if conn is not None:
                conn.close()

    def _collection(self, spec: Collection, username, method, uid, query, data, _) -> Answer:
        body = _parsed_json(data) if method == "PUT" else None
        if uid is not None and not spec.uid_re.match(uid):
            raise _Refuse(_BAD, f"not a uid of {spec.label}")
        folder, log_name = os.path.join(self.users_dir, username), f"{spec.label} of {username}"
        checked_to = archived = None
        try:
            if method == "GET":
                since = _query_int(query, "since", default=0)
            elif method == "PUT":
                parsed = spec.parse(body)
                base_revision = playlist_sync.parse_base_revision(body.get("base_revision"))
                if body.get("uid", uid) != uid:
                    raise spec.bad_error("uid: differs from the one in the path")
                if spec.resolve:  # before the transaction: it reads another file
                    checked_to = spec.resolve(parsed, self.music_db)
            else:
                base_revision, deleted_at = _query_int(query, "base_revision"), _query_int(query, "deleted_at")
            with self._user_db(spec.connect, username, log_name, f"{method} {uid}") as conn:
                if method == "GET":
                    return json_answer(HTTPStatus.OK, spec.changes_since(conn, since))
                with self._covers_lock:
                    if method == "PUT":
                        if spec.uses_covers and parsed["cover"] is not playlist_sync.KEEP_COVER:
                            user_covers.require_blob(folder, parsed["cover"])
                        applied, stored = spec.store(conn, folder, username, uid, parsed, base_revision, checked_to)
                    else:
                        applied, stored, *rest = spec.delete(conn, folder, uid, base_revision, deleted_at)
                        archived = rest[0] if rest else None
                    if spec.uses_covers:
                        user_covers.clean_up_quietly(conn, folder, username)
        except spec.bad_error as exc:
            raise _Refuse(_BAD, str(exc)) from None
        if applied:
            if stored.get("deleted"):
                what = f"deleted (archived in {archived})" if archived else "deleted"
            else:
                key, noun = spec.counted or (None, None)
                what = f"stored ({len(stored.get(key, []))} {noun})" if key else "stored"
            print(f"{log_name}: {stored['uid']} {what}, revision {stored['revision']}", flush=True)
        return json_answer(HTTPStatus.OK if applied else HTTPStatus.CONFLICT, stored)

    def _listens(self, username, method, _key, query, data, _) -> Answer:
        """Plays, for the phone's listening stats."""
        try:
            if method == "GET":
                since = _query_int(query, "since", default=0)
                limit = _query_int(query, "limit", default=listen_sync.DEFAULT_LIMIT)
                if limit < 1:
                    raise listen_sync.BadListenError("limit: expected an integer >= 1")
            else:
                plays = listen_sync.parse_listens(_parsed_json(data))
        except listen_sync.BadListenError as exc:
            raise _Refuse(_BAD, str(exc)) from None
        with self._user_db(listen_sync.connect, username, f"Listens of {username}", method) as conn:
            if method == "GET":
                return json_answer(HTTPStatus.OK, listen_sync.changes_since(conn, since, limit))
            result = listen_sync.store_listens(conn, plays)
        if result["added"] or result["updated"]:
            print(f"Listens of {username}: {result['added']} added, {result['updated']} updated, "
                  f"revision {result['revision']}", flush=True)
        return json_answer(HTTPStatus.OK, {"revision": result["revision"]})

    def _cover(self, username, method, sha, _query, data, content_type) -> Answer:
        if not user_covers.is_sha256(sha):
            raise _Refuse(_BAD, "expected the lowercase hex sha256 of the picture")
        folder = os.path.join(self.users_dir, username)
        if method == "GET":
            path = user_covers.blob_path(folder, sha)
            try:
                picture = path.read_bytes() if path is not None else None
            except OSError:
                picture = None  # removed by a clean-up just now
            if picture is None:
                raise _Refuse(HTTPStatus.NOT_FOUND)
            return Answer(HTTPStatus.OK, picture, user_covers.content_type_of(path), COVER_CACHE_CONTROL)
        try:
            with self._covers_lock:
                created = user_covers.store_blob(folder, sha, data, content_type)
        except user_covers.HashMismatchError as exc:
            raise _Refuse(_BAD, str(exc)) from None
        except user_covers.UnsupportedImageError as exc:
            raise _Refuse(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, str(exc)) from None
        except OSError as exc:
            print(f"Storing cover {sha} of {username} failed: {exc}", flush=True)
            raise _Refuse(HTTPStatus.SERVICE_UNAVAILABLE) from None
        if created:
            print(f"Cover {sha} of {username} stored ({len(data)} bytes)", flush=True)
        return text_answer(*((HTTPStatus.CREATED, "stored") if created else (HTTPStatus.OK, "already stored")))

    def _global_mood_covers(self, username, method, key, query, data, _) -> Answer:
        """The user's private covers of global moods (mood_sync.py)."""
        try:
            if method == "GET":
                since = _query_int(query, "since", default=0)
            else:
                body = _parsed_json(data)
                if (plain_int(key) or 0) < 1:
                    raise mood_sync.BadMoodError("expected /global-mood-covers/<mood id>")
                mood_id, change = int(key), mood_sync.parse_global_cover(body)
                if body.get("mood_id", mood_id) != mood_id:
                    raise mood_sync.BadMoodError("mood_id: differs from the one in the path")
        except mood_sync.BadMoodError as exc:
            raise _Refuse(_BAD, str(exc)) from None
        folder = os.path.join(self.users_dir, username)
        with self._user_db(mood_sync.connect, username, f"Covers of {username}", f"PUT global mood {key}") as conn:
            if method == "GET":
                return json_answer(HTTPStatus.OK, mood_sync.global_covers_since(conn, since))
            with self._covers_lock:
                user_covers.require_blob(folder, change["cover"])
                applied, stored = mood_sync.store_global_cover(conn, mood_id, change["cover"],
                                                               change["base_revision"], change["updated_at"])
                user_covers.clean_up_quietly(conn, folder, username)
        if applied:
            print(f"Cover of global mood {mood_id} for {username}: {stored['cover'] or 'removed'}, "
                  f"revision {stored['revision']}", flush=True)
        return json_answer(HTTPStatus.OK if applied else HTTPStatus.CONFLICT, stored)


def _parsed_json(data: bytes):
    try:
        return json.loads(data)
    except ValueError:
        raise _Refuse(_BAD, "not JSON") from None


def _query_int(query: dict, name: str, default: int | None = None) -> int:
    values = query.get(name)
    if not values:
        if default is None:
            raise _Refuse(_BAD, f"{name}: missing")
        return default
    value = plain_int(values[0])
    if value is None:
        raise _Refuse(_BAD, f"{name}: expected an integer >= 0")
    return value
