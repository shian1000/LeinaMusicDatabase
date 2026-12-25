"""Settings -> Server -> "Leina server": the rented server that takes requests
from people without a way to this one (utils/database/leina_server.py)."""

import questionary

from utils.common.automation_settings import interval_minutes, minutes_text
from utils.common.output import error, warn
from utils.database import leina_server
from utils.database.leina_server import LeinaServerError, ServerConfig
from utils.ui.leina_server_fetch import fetch_from_leina_server
from utils.ui.prompts import ask_yes_no

_FETCH, _CHECK = "Fetch requests now", "Check the connection"
_ADDRESS, _KEY, _ACCEPT = "Set the address", "Show this computer's key", "Accept the server's key"


def _status_lines() -> list[str]:
    config = leina_server.load_config()
    lines = [f"Address: {config.host} port {config.port}, user {config.user}" if config else "Address: (not set)"]
    missing = leina_server.missing_setup()
    if missing:
        lines.append(f"Not set up yet: {', '.join(missing)}.")
    every = minutes_text(interval_minutes("leina_server"))
    lines.append(f"Automatic fetching (every {every} - Settings -> Automation -, "
                 f"while MusicDatabase is closed): {'on' if leina_server.automatic() else 'off'}")
    status = leina_server.status()
    lines.append(f"Last fetched: {status.get('last_ok') or 'never'}")
    if status.get("failing_since"):
        lines.append(f"Failing since {status['failing_since']}: {status.get('problem')}")
    return lines


def leina_server_menu() -> None:
    actions = {_FETCH: fetch_from_leina_server, _CHECK: _check_connection,
               _ADDRESS: _set_address, _KEY: _show_key, _ACCEPT: _accept_key}
    while True:
        print()
        for line in _status_lines():
            print(line)
        automatic = f"Turn automatic fetching {'off' if leina_server.automatic() else 'on'}"
        action = questionary.select("Leina server:", choices=[*actions, automatic, "Back"]).ask()
        if action in (None, "Back"):
            return
        try:
            if action == automatic:
                _switch_automatic()
            else:
                actions[action]()
        except LeinaServerError as exc:
            error(f"Leina server: {exc}")


def _switch_automatic() -> None:
    if leina_server.automatic():
        leina_server.set_automatic(False)
    elif leina_server.missing_setup():
        warn(f"Not set up yet: {', '.join(leina_server.missing_setup())}.")
    else:
        leina_server.set_automatic(True)


def _check_connection() -> None:
    missing = leina_server.missing_setup()
    if missing:
        warn(f"Not set up yet: {', '.join(missing)}.")
        return
    print(f"The server answers: {leina_server.waiting_on_server()} request(s) waiting there.")


def _set_address() -> None:
    before = leina_server.load_config()
    host = questionary.text("The server's address:", default=before.host if before else "").ask()
    port = host and questionary.text("Its SSH port:", default=str(before.port if before else 22)).ask()
    user = port and questionary.text("The user MusicDatabaseWired runs as there:",
                                     default=before.user if before else "wired").ask()
    if not user:
        print("Cancelled, nothing changed.")
        return
    try:
        leina_server.save_config(ServerConfig(host.strip(), int(port), user.strip()))
    except ValueError as exc:
        error(f"Not saved: {exc}")
        return
    print("Saved.")


def _show_key() -> None:
    print("This key can only fetch requests, once it's put on the server as wired/README.md says")
    print("(\"Handing requests over\"):\n")
    print(leina_server.public_key())


def _accept_key() -> None:
    line, code = leina_server.offered_server_key()
    print(f"The server shows this key:\n\n  {code}\n")
    print("Compare it with what this prints on the server itself (its provider's console):")
    print("  ssh-keygen -l -f /etc/ssh/ssh_host_ed25519_key.pub")
    if ask_yes_no("Are they the same?"):
        leina_server.accept_server_key(line)
        print("Accepted: another key from this address will be refused.")
    else:
        warn("Not accepted.")
