"""The add-on "sync": users' data kept in step between their phones, and the music catalog with
its tags served to them. Not part of MDW's base, which only checks requests. It isn't loaded
unless WIRED_ADDONS names it. The rules behind each route are the shared core's."""

import os
from collections.abc import Callable
from email.utils import formatdate
from http import HTTPStatus

from fastapi import Request, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from musicdatabase_core import account_auth
from musicdatabase_core.user_data import Endpoint, UserData

from ..config import Config
from ..http_tools import Refuse, _json, read_body, respond

SHARED_FILES = ("music.db", "tag.db")
DOWNLOAD_CHUNK_BYTES = 64 * 1024


def add_routes(app, route: Callable, config: Config, authorize: Callable) -> None:
    users_dir = str(config.users_dir)
    # ---- the catalog ----

    def shared_file(name: str):
        async def serve(request: Request):
            if not config.catalog_dir.is_dir():
                raise Refuse(HTTPStatus.SERVICE_UNAVAILABLE)
            try:
                # Files are swapped in with os.replace(), so the opened file
                # stays one complete version even if it's replaced mid-download.
                file = await run_in_threadpool(open, config.catalog_dir / name, "rb")
            except FileNotFoundError:
                raise Refuse(HTTPStatus.NOT_FOUND) from None
            except OSError:
                raise Refuse(HTTPStatus.SERVICE_UNAVAILABLE) from None
            status = os.fstat(file.fileno())
            headers = {"Content-Length": str(status.st_size), "Cache-Control": "no-store",
                       "Last-Modified": formatdate(status.st_mtime, usegmt=True)}
            if request.method == "HEAD":
                file.close()
                return Response(status_code=200, media_type="application/vnd.sqlite3", headers=headers)

            async def chunks():
                try:
                    while chunk := await run_in_threadpool(file.read, DOWNLOAD_CHUNK_BYTES):
                        yield chunk
                finally:
                    file.close()
            return StreamingResponse(chunks(), media_type="application/vnd.sqlite3", headers=headers)
        return serve

    for name in SHARED_FILES:
        route(f"/{name}", ("GET", "HEAD"), shared_file(name), others=HTTPStatus.NOT_FOUND)

    async def profile(request: Request, user: str):
        await run_in_threadpool(authorize, request, user, "another user")
        return _json(request, HTTPStatus.OK, {"username": user, "permissions": account_auth.user_permissions(users_dir, user)})

    route("/users/{user}", ("GET",), profile)

    # ---- the user's own data (musicdatabase_core.user_data) ----

    def data_handler(endpoint: Endpoint):
        async def handle(request: Request, user: str, key: str | None = None):
            if not endpoint.serves(request.method, key):
                raise Refuse(HTTPStatus.NOT_FOUND)
            # The token before the body: a stranger's upload is never read
            await run_in_threadpool(authorize, request, user, f"another user's {endpoint.label}")
            body = await read_body(request, endpoint.max_body) if request.method in ("PUT", "POST") else None
            return respond(request, await run_in_threadpool(
                user_data.answer, endpoint, user, request.method, key, request.url.query, body,
                request.headers.get("content-type")))
        return handle

    user_data = UserData(users_dir, str(config.catalog_dir / "music.db"))
    for segment, endpoint in user_data.endpoints.items():
        for key in (None, "{key}"):
            if endpoint.is_path(key):
                route(f"/users/{{user}}/{segment}{f'/{key}' if key else ''}", endpoint.methods, data_handler(endpoint))
