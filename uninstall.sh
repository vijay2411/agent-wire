#!/bin/sh
set -eu
cd -P "$(dirname "$0")"
exec python3 -I setup_wire.py uninstall "$@"
