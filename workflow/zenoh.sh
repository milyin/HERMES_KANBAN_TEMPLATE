#!/usr/bin/env bash
set -euo pipefail

workflow_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
workspace=$(dirname -- "$workflow_dir")

export HERMES_HOME="$workspace/.hermes-local"
export HERMES_KANBAN_HOME="$HERMES_HOME"
unset HERMES_KANBAN_DB HERMES_KANBAN_BOARD HERMES_KANBAN_WORKSPACES_ROOT HERMES_KANBAN_ATTACHMENTS_ROOT

install_stamp="$HERMES_HOME/.zenoh-workflow-installed"
workflow_lock="$HERMES_HOME/.zenoh-workflow-lock"
workflow_version=0.3.0
checkout="$workspace/zenoh"
issue_base=https://github.com/eclipse-zenoh/zenoh/issues
profiles=(zenoh-reproducer zenoh-developer zenoh-reviewer)

usage() {
    printf 'Usage: %s install | submit <issue-number-or-url> | fix <reproduction-card-id>\n' "$0" >&2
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
    local profile provider codex_bin
    local codex_home="$HERMES_HOME/codex"

    if ! codex_bin=$(command -v codex); then
        printf 'Install the Codex CLI before installing the Zenoh workflow.\n' >&2
        exit 1
    fi

    rm -f -- "$install_stamp"
    for profile in "${profiles[@]}"; do
        hermes profile install "$workflow_dir/profiles/$profile" --force --yes
        provider=$(hermes -p "$profile" config get model.provider --json 2>/dev/null || :)
        if [[ $provider != '"openai-codex"' ]]; then
            hermes -p "$profile" config set model.default gpt-5.4
        fi
        hermes -p "$profile" config set model.provider openai-codex
        hermes -p "$profile" config set model.openai_runtime codex_app_server
        hermes -p "$profile" config set model.codex_bin "$codex_bin"
        hermes -p "$profile" config set CODEX_HOME "$codex_home"
    done

    CODEX_HOME="$codex_home" hermes codex-runtime migrate
    hermes kanban --board default init
    printf '%s\n' "$workflow_version" > "$install_stamp"
}

require_workflow() {
    local profile

    if [[ $(git -C "$checkout" rev-parse --show-toplevel 2>/dev/null) != "$checkout" ]]; then
        printf 'Clone the Zenoh repository into %s before creating a workflow card.\n' "$checkout" >&2
        exit 1
    fi
    if [[ ! -f "$install_stamp" || $(< "$install_stamp") != "$workflow_version" ]]; then
        printf 'Install the workflow first with %s install.\n' "$0" >&2
        exit 1
    fi
    for profile in "${profiles[@]}"; do
        if [[ ! -f "$HERMES_HOME/profiles/$profile/distribution.yaml" ]]; then
            printf 'Refresh the missing %s profile with %s install.\n' "$profile" "$0" >&2
            exit 1
        fi
    done
}

submit_issue() {
    local issue=${1#"$issue_base/"}
    issue=${issue%/}
    [[ $issue =~ ^[1-9][0-9]*$ ]] || usage

    hermes kanban --board default create "Reproduce Zenoh issue #$issue" \
        --assignee zenoh-reproducer \
        --workspace "worktree:$checkout" \
        --idempotency-key "eclipse-zenoh/zenoh#$issue:reproduction" \
        --body "Issue: $issue_base/$issue
Workflow stage: reproduction

Publish a draft test PR, verify the named test in CI, and request reproduction review."
}

queue_fix() {
    local parent=$1 parent_json issue

    parent_json=$(hermes kanban --board default show --json -- "$parent")
    issue=$(python3 -c '
import json
import re
import sys

task = json.load(sys.stdin)["task"]
lines = (task.get("body") or "").splitlines()
if task["status"] == "archived" or "Workflow stage: reproduction" not in lines:
    sys.exit("Choose a non-archived reproduction card created with submit.")

for line in lines:
    match = re.fullmatch(r"Issue: " + re.escape(sys.argv[1]) + r"/([1-9][0-9]*)", line)
    if match:
        print(match[1])
        break
else:
    sys.exit("The reproduction card needs its Zenoh issue URL in the body.")
' "$issue_base" <<< "$parent_json")

    hermes kanban --board default create "Fix Zenoh issue #$issue" \
        --assignee zenoh-developer \
        --parent "$parent" \
        --workspace "worktree:$checkout" \
        --idempotency-key "$parent:fix" \
        --body "Issue: $issue_base/$issue
Workflow stage: fix

Read the reproduction card's discussion and reviewer handoff before working on the fix PR."
}

case ${1:-} in
    install)
        [[ $# -eq 1 ]] || usage
        lock_workflow
        install_workflow
        ;;
    submit)
        [[ $# -eq 2 ]] || usage
        lock_workflow
        require_workflow
        submit_issue "$2"
        ;;
    fix)
        [[ $# -eq 2 && $2 =~ ^t_[a-f0-9]+$ ]] || usage
        lock_workflow
        require_workflow
        queue_fix "$2"
        ;;
    *) usage ;;
esac
