#!/usr/bin/env bash
set -euo pipefail

if ! command -v python3 >/dev/null 2>&1; then
    printf 'Install Python 3.9 or later with venv support. See INSTALLATION.md.\n' >&2
    exit 1
fi

workspace=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$workspace/scripts/install.py" "$@"
