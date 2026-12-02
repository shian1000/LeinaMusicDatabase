"""mdcli: MusicDatabase's commands for an AI agent or a script, instead of
driving the menus (src/agent_cli/). JSON on stdout, messages on stderr.

    venv/bin/python mdcli.py requests list
    ./mdcli.sh song show 4601

Every command and the answers file: docs/runbooks/agent-cli.md. Commands
that write refuse while MusicDatabase is open (the automation's lock)."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

import menu.main_menu  # noqa: E402,F401 - imported first, as main.py does (menu packages import in a circle)
from agent_cli.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
