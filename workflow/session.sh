#!/usr/bin/env bash
set -euo pipefail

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

template=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
workflow_home=${HERMES_KANBAN_HOME:-${HERMES_HOME:-}}
if [[ -z "$workflow_home" ]]; then
    workspace=$(python3 "$template/scripts/project.py" --default-workspace "$template")
    workflow_home=$(python3 "$template/scripts/project.py" --home "$workspace")
fi
board_option=
for argument in "$@"; do
    case $argument in
        --board|--board=*) board_option=1 ;;
    esac
done
if [[ -z "$board_option" && -z ${HERMES_KANBAN_BOARD-} ]] &&
   [[ -f "$workflow_home/kanban-workflow/project-ref" || -f "$workflow_home/kanban-workflow/plain-repository.json" ]]; then
    workspace=$(python3 "$template/scripts/project.py" --workspace "$workflow_home")
    HERMES_KANBAN_BOARD=$(python3 "$template/scripts/project.py" --board "$workspace")
    export HERMES_KANBAN_BOARD
fi
python="${HERMES_WORKFLOW_PYTHON:-$workflow_home/workflow-venv/bin/python}"
runtime="$workflow_home/kanban-workflow/kanban.py"
if [[ ! -x "$python" || ! -r "$runtime" ]]; then
    printf 'Install or update the Hermes Kanban workflow using INSTALLATION.md.\n' >&2
    exit 1
fi

exec "$python" "$runtime" connect "$@"
