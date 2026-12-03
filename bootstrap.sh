#!/usr/bin/env bash
# Copyright (c) 2026

set -euo pipefail

repository=https://github.com/milyin/hermes-kanban-workflow.git
checkout_name=.hermes-kanban-workflow
# Set this to main when the bootstrap is released on that branch.
default_ref=project-aware-kanban
staging=
reserved=

fail() {
    printf 'Bootstrap failed: %s\n' "$*" >&2
    exit 1
}

cleanup() {
    if [[ -n $reserved ]]; then
        rmdir -- "$reserved" 2>/dev/null || true
    fi
    if [[ -n $staging ]]; then
        rm -rf -- "$staging"
    fi
}

clone_template() {
    local parent=$1 template=$2 ref=$3
    local GIT_TERMINAL_PROMPT=0
    export GIT_TERMINAL_PROMPT
    staging=$(mktemp -d "$parent/.hermes-template.XXXXXXXX")
    git -c core.hooksPath=/dev/null clone --no-tags --single-branch --branch "$ref" -- \
        "$repository" "$staging/checkout" </dev/null
    mkdir -- "$template" || fail "The template path appeared during download: $template"
    reserved=$template
    python3 -c 'import os, sys; os.rename(sys.argv[1], sys.argv[2])' "$staging/checkout" "$template"
    reserved=
}

owned_workflow_origin() {
    local origin=$1
    case $(printf '%s' "${origin%/}" | LC_ALL=C tr '[:upper:]' '[:lower:]' | sed 's/\.git$//') in
        https://github.com/milyin/hermes-kanban-workflow|git@github.com:milyin/hermes-kanban-workflow|\
        ssh://git@github.com/milyin/hermes-kanban-workflow|https://github.com/milyin/hermes_kanban_template|\
        git@github.com:milyin/hermes_kanban_template|ssh://git@github.com/milyin/hermes_kanban_template) return 0 ;;
        *) return 1 ;;
    esac
}

update_template() {
    local template=$1 ref=$2 root origin branch changes revision
    local GIT_TERMINAL_PROMPT=0
    export GIT_TERMINAL_PROMPT
    [[ -d $template && ! -L $template ]] || fail "The template path is not a regular directory: $template"
    root=$(git -C "$template" rev-parse --show-toplevel 2>/dev/null) ||
        fail "The existing path is not a template checkout: $template"
    [[ $root == "$template" ]] || fail "The existing path is not a checkout root: $template"
    origin=$(git -C "$template" config --local --get remote.origin.url) ||
        fail "The existing template has no origin: $template"
    owned_workflow_origin "$origin" || fail "The existing workflow checkout has a different origin: $template"
    branch=$(git -C "$template" symbolic-ref --quiet --short HEAD) ||
        fail "The existing template has a detached HEAD: $template"
    [[ $branch == "$ref" ]] ||
        fail "The existing template uses branch $branch. Switch it to $ref or choose another installation parent."
    changes=$(git -C "$template" -c core.fsmonitor=false status --porcelain=v1 \
        --untracked-files=all --ignore-submodules=none)
    [[ -z $changes ]] || fail "The existing template has local changes: $template"
    git -C "$template" fetch --no-tags --no-recurse-submodules -- "$repository" \
        "refs/heads/$ref:refs/remotes/origin/$ref" </dev/null
    revision=$(git -C "$template" rev-parse --verify "refs/remotes/origin/$ref^{commit}")
    git -C "$template" merge-base --is-ancestor HEAD "$revision" ||
        fail "The existing template has local commits absent from $ref: $template"
    if [[ -f $template/scripts/template_guard.py ]]; then
        python3 -B "$template/scripts/template_guard.py" "$template" "$revision"
    else
        git -C "$template" -c core.hooksPath=/dev/null merge --ff-only --no-overwrite-ignore "$revision"
    fi
    [[ $(git -C "$template" rev-parse HEAD) == "$revision" ]] ||
        fail "The template changed during the update: $template"
}

resolve_parent() {
    python3 -c '
from pathlib import Path
import sys

value = sys.argv[1]
try:
    home = Path.home().resolve()
    if value == "~" or value.startswith("~/"):
        candidate = (home / value[2:].lstrip("/")).resolve()
    elif value.startswith("~"):
        sys.exit("Use ~/ for your home directory or give the full path.")
    else:
        candidate = Path(value).resolve()
    if candidate == home or (candidate.exists() and home.exists() and candidate.samefile(home)):
        print("Choose a subdirectory or another location. The installation directory cannot be your home directory.",
              file=sys.stderr)
        sys.exit(2)
    print(candidate)
except (OSError, RuntimeError) as error:
    sys.exit(f"Could not resolve the installation directory: {error}")
' "$1"
}

main() {
    local parent= ref=$default_ref template input status
    local installer_args=()
    while (( $# )); do
        case $1 in
            --project-ref)
                [[ $# -ge 2 && -n $2 ]] || fail "$1 requires a value"
                [[ $2 == refs/remotes/origin/* && $2 != refs/remotes/origin/HEAD ]] && git check-ref-format "$2" ||
                    fail "Use --project-ref refs/remotes/origin/BRANCH for the trusted project definition."
                installer_args+=(--project-ref "$2")
                shift 2 ;;
            --workspace-repo|--workspace-branch|--workflow-repo|--workflow-branch)
                [[ $# -ge 2 && -n $2 ]] || fail "$1 requires a value"
                installer_args+=("$1" "$2")
                shift 2 ;;
            --parent|--ref)
                [[ $# -ge 2 && -n $2 ]] || fail "$1 requires a value"
                if [[ $1 == --parent ]]; then parent=$2; else ref=$2; fi
                shift 2 ;;
            -h|--help)
                printf 'Usage: bootstrap.sh [--parent DIRECTORY] [--ref BRANCH] [--workspace-repo OWNER/REPO] [--workspace-branch BRANCH] [--workflow-repo OWNER/REPO] [--workflow-branch BRANCH] [--project-ref refs/remotes/origin/BRANCH]\n'
                return ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
    command -v git >/dev/null || fail "Install Git first."
    command -v python3 >/dev/null || fail "Install Python 3 first."
    [[ $ref != -* ]] && git check-ref-format "refs/heads/$ref" ||
        fail "Choose a valid Git branch with --ref."
    if [[ -n $parent ]]; then
        parent=$(resolve_parent "$parent") || exit "$?"
    fi
    if ! { exec 3</dev/tty; } 2>/dev/null; then
        fail "Run setup from an interactive terminal."
    fi
    printf '%s\n' \
        'Hermes Kanban Workflow setup' \
        'The directory you choose will be the root of this local Hermes instance.' \
        '  The .hermes-local/ directory stores the runtime and state.' \
        '  .hermes-kanban-workflow/ holds the workflow managed by the installer.' \
        '  The workspace GitHub repository supplies the code and project documents used by Kanban cards.' \
        '    .hermes-kanban-project-workspace/ supplies the Git worktrees for those cards.' \
        '  The workflow GitHub repository supplies role prompts and settings in .hermes-kanban-project-workflow/' \
        '    Setup adds, commits, and pushes missing workflow files to the chosen branch.' \
        '  You choose a branch for each repository. Press Enter to use main.' >&2
    while [[ -z $parent ]]; do
        printf 'Choose a dedicated installation directory, for example ~/HERMES_DEV/HERMES_KANBAN_PREBINDGEN.\n' >&2
        printf 'Enter an absolute path or a path relative to %s.\n' "$(pwd -P)" >&2
        printf 'Installation directory > ' >&2
        IFS= read -r input <&3 || fail "Installation cancelled."
        [[ -n $input ]] || continue
        if parent=$(resolve_parent "$input"); then
            break
        else
            status=$?
            [[ $status == 2 ]] || exit "$status"
        fi
    done
    mkdir -p -- "$parent"
    parent=$(resolve_parent "$parent") || exit "$?"
    printf 'Using %s as the local Hermes instance root.\n' "$parent" >&2
    template=$parent/$checkout_name
    if [[ ! -e $template && ! -L $template &&
          ( -e $parent/.hermes-local/kanban-workflow/workspace-root ||
            -L $parent/.hermes-local/kanban-workflow/workspace-root ) ]]; then
        fail "An existing Hermes deployment is bound here. Update it from its existing workflow checkout or choose a separate installation directory."
    fi
    trap cleanup EXIT
    if [[ -e $template || -L $template ]]; then
        update_template "$template" "$ref"
    else
        clone_template "$parent" "$template" "$ref"
    fi
    [[ -f $template/install.sh && ! -L $template/install.sh ]] ||
        fail "The selected template branch has no installer: $ref"
    cleanup
    trap - EXIT
    cd -- "$parent"
    HERMES_INSTALL_PARENT=$parent exec bash "$template/install.sh" ${installer_args[@]+"${installer_args[@]}"} <&3 3<&-
}

main "$@"
