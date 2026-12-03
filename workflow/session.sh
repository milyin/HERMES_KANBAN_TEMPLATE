#!/usr/bin/env bash
set -euo pipefail

usage() {
    if [[ -n "$deployment_root" ]]; then
        printf 'Usage: ./session.sh <card-id> [--board <board>]\n'
    else
        printf 'Usage: %s <card-id> [--board <board>]\n' "$0"
        printf '       %s --deployment-root DIRECTORY <card-id> [--board <board>]\n' "$0"
    fi
}

deployment_root=
if [[ ${1:-} == --deployment-root ]]; then
    if [[ -z ${2:-} || $2 == -h || $2 == --help ]]; then
        usage >&2
        exit 2
    fi
    deployment_root=$2
    shift 2
fi
case ${1:-} in
    -h|--help)
        usage
        exit 0
        ;;
    '')
        usage >&2
        exit 2
        ;;
esac

template=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ -n "$deployment_root" ]]; then
    deployment_root=$(CDPATH= cd -- "$deployment_root" && pwd -P)
    workflow_home="$deployment_root/.hermes-local"
    if [[ -L "$workflow_home" || ! -f "$workflow_home/kanban-workflow/workspace-root" ||
          ( ! -f "$workflow_home/kanban-workflow/project-ref" &&
            ! -f "$workflow_home/kanban-workflow/plain-repository.json" ) ]]; then
        printf 'Initialize a Hermes project deployment in %s first.\n' "$deployment_root" >&2
        exit 1
    fi
    workflow_path=":$PATH:"
    for previous_home in "${HERMES_KANBAN_HOME:-}" "${HERMES_HOME:-}"; do
        if [[ -n "$previous_home" && "$previous_home" != "$workflow_home" ]]; then
            while [[ "$workflow_path" == *":$previous_home/bin:"* ]]; do
                workflow_path=${workflow_path//":$previous_home/bin:"/:}
            done
        fi
    done
    workflow_path=${workflow_path#:}
    PATH=${workflow_path%:}
    workspace=$(python3 "$template/scripts/project.py" --workspace "$workflow_home")
    if [[ -d "$workflow_home/bin" && ${PATH%%:*} != "$workflow_home/bin" ]]; then
        export PATH="$workflow_home/bin:$PATH"
    fi
    unset HERMES_KANBAN_DB HERMES_KANBAN_BOARD HERMES_KANBAN_TASK HERMES_KANBAN_RUN_ID \
          HERMES_KANBAN_WORKSPACES_ROOT HERMES_KANBAN_ATTACHMENTS_ROOT HERMES_KANBAN_APPROVED_SHA
    export HERMES_HOME="$workflow_home" HERMES_KANBAN_HOME="$workflow_home" CODEX_HOME="$workflow_home/codex"
    export HERMES_KANBAN_WORKSPACE="$workspace" HERMES_DASHBOARD_FILES_ROOT="$workspace"
    export HERMES_KANBAN_WORKFLOW_ROOT="$template" HERMES_KANBAN_SHELL_ROOT="$deployment_root" \
           HERMES_KANBAN_SHELL_WORKSPACE="$workspace"
else
    workflow_home=${HERMES_KANBAN_HOME:-${HERMES_HOME:-}}
    if [[ -z "$workflow_home" ]]; then
        workspace=$(python3 "$template/scripts/project.py" --default-workspace "$template")
        workflow_home=$(python3 "$template/scripts/project.py" --home "$workspace")
    fi
fi
board_option=
for argument in "$@"; do
    case $argument in
        --board|--board=*) board_option=1 ;;
    esac
done
if [[ -z "$board_option" && -z ${HERMES_KANBAN_BOARD-} ]] &&
   [[ -f "$workflow_home/kanban-workflow/project-ref" || -f "$workflow_home/kanban-workflow/plain-repository.json" ]]; then
    if [[ -z "$deployment_root" ]]; then
        workspace=$(python3 "$template/scripts/project.py" --workspace "$workflow_home")
    fi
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
