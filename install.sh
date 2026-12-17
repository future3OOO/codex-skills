#!/usr/bin/env bash
# Install the codex-skills estate to the selected Codex home.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd -P)"
exec python3 -B "$SRC/scripts/install_estate.py"
