#!/usr/bin/env bash
set -euo pipefail

workflow_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
workspace=$(dirname -- "$workflow_dir")

export HERMES_HOME="$workspace/.hermes-local"
export HERMES_KANBAN_HOME="$HERMES_HOME"
unset HERMES_KANBAN_DB HERMES_KANBAN_BOARD HERMES_KANBAN_WORKSPACES_ROOT HERMES_KANBAN_ATTACHMENTS_ROOT

install_stamp="$HERMES_HOME/.zenoh-workflow-installed"
workflow_lock="$HERMES_HOME/.zenoh-workflow-lock"

usage() {
    printf 'Usage: %s install | submit <issue-number>\n' "$0" >&2
    exit 2
}

lock_workflow() {
    mkdir -p -- "$HERMES_HOME"
    if ! mkdir -- "$workflow_lock"; then
        printf 'If no workflow command is running, remove the empty lock directory at %s and retry.\n' "$workflow_lock" >&2
        exit 1
    fi
    trap 'rmdir -- "$workflow_lock"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

install_workflow() {
    local profile_source
    rm -f -- "$install_stamp"
    for profile_source in "$workflow_dir"/profiles/*; do
        hermes profile install "$profile_source" --force --yes
    done

    hermes -p zenoh-manager plugins install advanced-delegation --force --enable
    hermes -p zenoh-manager tools enable delegation --platform cli
    hermes -p zenoh-manager config set delegation.backends.profile_routes.profiles \
        "$(cat "$workflow_dir/profile-routes.yaml")"
    hermes -p zenoh-manager config set delegation.backend profile_routes
    hermes kanban --board default init
    touch -- "$install_stamp"
}

submit_issue() {
    local issue=$1
    local checkout="$workspace/zenoh"

    if [[ $(git -C "$checkout" rev-parse --show-toplevel 2>/dev/null) != "$checkout" ]]; then
        printf 'Clone the Zenoh repository into %s before submitting an issue.\n' "$checkout" >&2
        exit 1
    fi
    if [[ ! -f "$install_stamp" || ! -f "$HERMES_HOME/profiles/zenoh-manager/distribution.yaml" ]]; then
        printf 'Install the workflow first with %s install.\n' "$0" >&2
        exit 1
    fi

    hermes kanban --board default create "Process Zenoh issue #$issue" \
        --assignee zenoh-manager \
        --workspace "dir:$checkout" \
        --idempotency-key "eclipse-zenoh/zenoh#$issue" \
        --body "Process https://github.com/eclipse-zenoh/zenoh/issues/$issue using the Zenoh issue workflow."
}

case ${1:-} in
    install)
        [[ $# -eq 1 ]] || usage
        lock_workflow
        install_workflow
        ;;
    submit)
        [[ $# -eq 2 && $2 =~ ^[1-9][0-9]*$ ]] || usage
        lock_workflow
        submit_issue "$2"
        ;;
    *) usage ;;
esac
