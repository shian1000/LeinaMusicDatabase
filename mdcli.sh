#!/bin/bash
# mdcli (mdcli.py) with the repo's venv, from any folder - paths given to it
# (an answers file) stay relative to where it was called from.
here="$(cd "$(dirname "$0")" && pwd)"
if [ ! -x "$here/venv/bin/python" ]; then
    echo "No venv here yet - see README.md -> Install (python3.13 -m venv venv, then pip install -r requirements.txt)." >&2
    exit 1
fi
exec "$here/venv/bin/python" "$here/mdcli.py" "$@"
