"""Manage database -> "Fetch requests from the Leina server": what waits there
into the inbox (utils/database/leina_server.py), then, if wanted, straight on to
"Resolve new requests"."""

from utils.common.output import error, warn
from utils.database import leina_server
from utils.ui.inbox_request_review import resolve_new_requests
from utils.ui.prompts import ask_yes_no


def fetch_from_leina_server(after_import=None) -> None:
    """`after_import` goes to resolve_new_requests()."""
    print("Asking the Leina server...")
    try:
        result = leina_server.fetch_requests()
    except leina_server.LeinaServerError as exc:
        error(f"Leina server: {exc}")
        return
    print(f"Fetched: {len(result.added)} new request file(s).")
    if result.already_there:
        print(f"{len(result.already_there)} were in the inbox already.")
    for name, why in result.refused:
        warn(f"{name} {why} - not taken, left on the server.")
    if result.added and ask_yes_no("Resolve the new requests now?"):
        resolve_new_requests(after_import)
