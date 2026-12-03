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

update_template() {
    local head branch remote source tracking revision
    head=$(template_git symbolic-ref --quiet HEAD) ||
        fail "The template has a detached HEAD. Switch to its tracking branch before updating."
    branch=${head#refs/heads/}
    remote=$(template_git config --get "branch.$branch.remote") ||
        fail "Template branch $branch has no tracking remote."
    source=$(template_git config --get "branch.$branch.merge") ||
        fail "Template branch $branch has no tracking branch."
    tracking=$(template_git for-each-ref --format='%(upstream)' -- "$head")
    [[ $source == refs/heads/* && $tracking == "refs/remotes/$remote/"* ]] &&
        template_git config --get "remote.$remote.url" >/dev/null ||
        fail "Template branch $branch must track a branch on a configured Git remote."
    require_clean_template
    printf 'Updating template branch %s from %s/%s.\n' "$branch" "$remote" "${source#refs/heads/}"
    template_git fetch --no-tags --no-recurse-submodules -- "$remote" "+$source:$tracking"
    revision=$(template_git rev-parse --verify "$tracking^{commit}")
    [[ $(template_git symbolic-ref --quiet HEAD) == "$head" ]] ||
        fail "The template branch changed during the fetch."
    require_clean_template
    template_git merge-base --is-ancestor HEAD "$revision" ||
        fail "Template branch $branch has local commits absent from its upstream. Reconcile them before updating."
    if [[ -f $template/scripts/template_guard.py ]]; then
        python3 -B "$template/scripts/template_guard.py" "$template" "$revision"
    else
        git -C "$template" -c core.hooksPath=/dev/null merge --ff-only --no-overwrite-ignore "$revision"
    fi
    [[ $(template_git symbolic-ref --quiet HEAD) == "$head" &&
        $(template_git rev-parse --verify HEAD) == "$revision" ]] ||
        fail "The template changed during the update."
    require_clean_template
}

main() {
    local root= template workspace runtime project_policy=false
    while (( $# )); do
        case $1 in
            --deployment-root)
                [[ $# -ge 2 && -n $2 ]] || fail "--deployment-root requires a directory."
                root=$2
                shift 2 ;;
            --project-policy) project_policy=true; shift ;;
            -h|--help)
                printf 'Usage: update.sh [--deployment-root DIRECTORY] [--project-policy]\n'
                printf 'Fast-forward the current template branch and refresh the installed Hermes workflow.\n'
                printf 'Use --project-policy to review and apply the committed project permissions.\n'
                return ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
    command -v git >/dev/null || fail "Install Git first."
    command -v python3 >/dev/null || fail "Install Python 3 first."
    template=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    [[ $(template_git rev-parse --show-toplevel) == "$template" ]] ||
        fail "The template directory must be a Git checkout root: $template"
    require_clean_template
    workspace=$(deployed_workspace "$root")
    if [[ $project_policy == true ]]; then
        runtime=$(python3 -B "$template/scripts/project.py" --home "$workspace")
        exec python3 -B "$runtime/kanban-workflow/project_policy.py" --home "$runtime" review
    fi
    update_template
    [[ -f $template/install.sh && ! -L $template/install.sh ]] ||
        fail "The updated template has no install.sh file."
    [[ $(deployed_workspace "$root") == "$workspace" ]] ||
        fail "The deployment binding changed during the update."
    exec bash "$template/install.sh" update "$workspace"
}

main "$@"
