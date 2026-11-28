#!/usr/bin/env bash
# Thin shim over the sole in-process advisor consult module.
set -euo pipefail
exec python3 "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/advisor_consult.py" "$@"
