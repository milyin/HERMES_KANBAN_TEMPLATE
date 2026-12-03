#!/usr/bin/env bash
# Copyright (c) 2026

set -euo pipefail

fail() {
    printf 'Update failed: %s\n' "$*" >&2
    exit 1
}

template_git() {
    git --no-replace-objects -C "$template" "$@"
}

require_clean_template() {
    local changes
    changes=$(template_git -c core.fsmonitor=false status --porcelain=v1 \
        --untracked-files=all --ignore-submodules=none) || fail "Could not check the template worktree."
    [[ -z $changes ]] || fail "The template checkout has local changes. Keep them before updating: $template"
}

deployed_workspace() {
    local root=$1 runtime workspace
    local project=$template/scripts/project.py
    if [[ -n $root ]]; then
        root=$(CDPATH= cd -- "$root" && pwd -P) || fail "The deployment root is unavailable: $root"
        runtime=$root/.hermes-local
        [[ -d $runtime && ! -L $runtime ]] || fail "There is no Hermes deployment at $runtime"
        workspace=$(python3 "$project" --workspace "$runtime") || exit "$?"
        [[ $workspace != "$root" && ${workspace%/*} == "$root" ]] ||
            fail "There is no project workspace bound to $runtime"
        [[ $(python3 "$project" --home "$workspace") == "$runtime" ]] ||
            fail "The workspace does not use this Hermes deployment: $workspace"
    else
        workspace=$(python3 "$project" --default-workspace "$template") || exit "$?"
        runtime=$(python3 "$project" --home "$workspace") || exit "$?"
        [[ -d $runtime && ! -L $runtime ]] || fail "There is no Hermes deployment at $runtime. Run install.sh first."
    fi
    [[ -d $workspace ]] || fail "The deployed workspace is unavailable: $workspace"
    printf '%s\n' "$workspace"
}

main() {
    local root= template workspace create_pr=false
    while (( $# )); do
        case $1 in
            --deployment-root)
                [[ $# -ge 2 && -n $2 ]] || fail "--deployment-root requires a directory."
                root=$2
                shift 2 ;;
            --create-pr) create_pr=true; shift ;;
            -h|--help)
                printf 'Usage: update.sh [--deployment-root DIRECTORY] [--create-pr]\n'
                printf 'Merge upstream template changes and refresh the installed Hermes workflow.\n'
                printf 'Use --create-pr to publish the merged local changes for review on GitHub.\n'
                return ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
    command -v git >/dev/null || fail "Install Git first."
    command -v python3 >/dev/null || fail "Install Python 3 first."
    template=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    [[ $(template_git rev-parse --show-toplevel) == "$template" ]] ||
        fail "The template directory must be a Git checkout root: $template"
    if [[ -f $(template_git rev-parse --path-format=absolute --git-path MERGE_HEAD) ]]; then
        fail "A template merge is unresolved. Resolve and commit it, or run git merge --abort in $template. Then rerun the update."
    fi
    require_clean_template
    workspace=$(deployed_workspace "$root")
    if [[ $create_pr == true ]]; then
        set -- --create-pr
    fi
    exec python3 -B "$template/scripts/template_update.py" "$template" "$workspace" "$@"
}

main "$@"
