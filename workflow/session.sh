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
runtime="${HERMES_HOME:-$workspace/.hermes-local}/kanban-workflow/operator-launcher.sh"
if [[ ! -r "$runtime" ]]; then
    printf 'Install or update the Hermes Kanban workflow using INSTALLATION.md.\n' >&2
    exit 1
fi

HERMES_KANBAN_BOARD=default exec bash "$runtime" connect "$@"
