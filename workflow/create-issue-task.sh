#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || -z ${1:-} || $1 == --help || $1 == -h ]]; then
    printf 'Usage: %s <GitHub issue URL or path>\n' "$0" >&2
    if [[ $# -eq 1 && ( $1 == --help || $1 == -h ) ]]; then
        exit 0
    fi
    exit 2
fi

template=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
runtime_home=${HERMES_KANBAN_HOME:-${HERMES_HOME:-}}
if [[ -z "$runtime_home" ]]; then
    workspace=$(python3 "$template/scripts/project.py" --default-workspace "$template")
    runtime_home=$(python3 "$template/scripts/project.py" --home "$workspace")
fi
export HERMES_HOME="$runtime_home"
export HERMES_KANBAN_HOME="$runtime_home"
if [[ -d "$HERMES_HOME/bin" ]]; then
    export PATH="$HERMES_HOME/bin:$PATH"
fi

issue_path=$1
printf -v body 'Work on this issue and prepare a pull request.\n\nIssue: %s' "$issue_path"
if [[ -f "$HERMES_HOME/kanban-workflow/project-ref" || -f "$HERMES_HOME/kanban-workflow/plain-repository.json" ]]; then
    if [[ ! $issue_path =~ ^(https://github\.com/)?([[:alnum:]_.-]+/[[:alnum:]_.-]+)/issues/([1-9][0-9]*)/?$ ]]; then
        printf 'Expected a GitHub issue URL or owner/repository/issues/number.\n' >&2
        exit 2
    fi
    repository=${BASH_REMATCH[2]}
    issue=${BASH_REMATCH[3]}
    command=("$HERMES_HOME/workflow-venv/bin/python" "$HERMES_HOME/kanban-workflow/roles.py"
        create "Work on $repository issue #$issue" --body "https://github.com/$repository/issues/$issue"
        --key "github-issue:$(printf '%s' "$repository" | tr '[:upper:]' '[:lower:]'):$issue")
else
    command=(hermes kanban create "Work on issue $issue_path"
        --assignee developer --workspace scratch --body "$body")
fi

printf '%q' "${command[0]}"
printf ' %q' "${command[@]:1}"
printf '\n'
exec "${command[@]}"
