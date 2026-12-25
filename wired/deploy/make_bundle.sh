#!/bin/bash
# Packs what a requests-only server needs into one file to copy there: MDW without its add-ons
# (so no setting can switch them on), the core and the user.db migrations. Nothing private goes in:
# only files git tracks. Usage: wired/deploy/make_bundle.sh [target.tar.gz]
set -euo pipefail
cd "$(dirname "$0")/../.."
target=$(realpath -m "${1:-musicdatabase-wired.tar.gz}")
git ls-files -z -- wired src/musicdatabase_core migrations/user ':!:wired/musicdatabase_wired/addons' \
    | tar --null --files-from=- --owner=0 --group=0 --transform='s,^,musicdatabase-wired/,' -czf "$target"
echo "Packed: $target"
