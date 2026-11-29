#!/usr/bin/env bash
set -euo pipefail

case ${1:-} in
    attach|resume) shift ;; # Commands in older card comments still work.
esac

case ${1:-} in
    -h|--help)
        printf 'Usage: %s <card-id> [--board <board>]\n' "$0"
        exit 0
        ;;
    '')
        printf 'Usage: %s <card-id> [--board <board>]\n' "$0" >&2
        exit 2
        ;;
esac

workspace=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
workflow_home="${HERMES_HOME:-$workspace/.hermes-local}"
python="${HERMES_WORKFLOW_PYTHON:-$workflow_home/workflow-venv/bin/python}"
runtime="$workflow_home/kanban-workflow/kanban.py"
if [[ ! -x "$python" || ! -r "$runtime" ]]; then
    printf 'Install or update the Hermes Kanban workflow using INSTALLATION.md.\n' >&2
    exit 1
fi

HERMES_KANBAN_BOARD=default exec "$python" "$runtime" connect "$@"
