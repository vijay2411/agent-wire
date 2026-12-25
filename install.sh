#!/bin/sh
set -eu
cd -P "$(dirname "$0")"
command -v python3 >/dev/null 2>&1 || { echo "Install Python 3.9 or later first." >&2; exit 1; }
exec python3 -I setup_wire.py install "$@"
