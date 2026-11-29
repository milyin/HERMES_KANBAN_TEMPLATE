#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || -z ${1:-} || $1 == --help || $1 == -h ]]; then
    printf 'Usage: %s <GitHub issue URL or path>\n' "$0" >&2
    if [[ $# -eq 1 && ( $1 == --help || $1 == -h ) ]]; then
        exit 0
    fi
    exit 2
fi

workspace=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
export HERMES_HOME="${HERMES_HOME:-$workspace/.hermes-local}"
export HERMES_KANBAN_HOME="${HERMES_KANBAN_HOME:-$HERMES_HOME}"
if [[ -d "$HERMES_HOME/bin" ]]; then
    export PATH="$HERMES_HOME/bin:$PATH"
fi

issue_path=$1
printf -v body 'Work on this issue and prepare a pull request.\n\nIssue: %s' "$issue_path"
command=(hermes kanban create "Work on issue $issue_path"
    --assignee dev-codex-sol-6-2 --workspace scratch --body "$body")

printf '%q' "${command[0]}"
printf ' %q' "${command[@]:1}"
printf '\n'
exec "${command[@]}"
