#!/usr/bin/env bash

if [[ -z ${BASH_VERSION-} || ${BASH_SOURCE[0]} != "$0" ]]; then
    printf 'Run ./env.sh to open the project shell. Type exit to return.\n' >&2
    return 1
fi

set -euo pipefail

usage() {
    printf 'Usage: %s [project-workspace]\n' "$0"
    printf '       %s --deployment-root DIRECTORY\n' "$0"
}

template=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
case ${1:-} in
    --help|-h)
        if [[ $# -ne 1 ]]; then
            usage >&2
            exit 2
        fi
        usage
        exit 0
        ;;
    --deployment-root)
        if [[ $# -eq 3 && ( $3 == --help || $3 == -h ) ]]; then
            usage
            exit 0
        fi
        if [[ $# -ne 2 || -z $2 ]]; then
            usage >&2
            exit 2
        fi
        shell_root=$(CDPATH= cd -- "$2" && pwd -P)
        runtime_home="$shell_root/.hermes-local"
        if [[ -L "$runtime_home" || ! -f "$runtime_home/kanban-workflow/workspace-root" ||
              ( ! -f "$runtime_home/kanban-workflow/project-ref" &&
                ! -f "$runtime_home/kanban-workflow/plain-repository.json" ) ]]; then
            printf 'Initialize a Hermes project deployment in %s first.\n' "$shell_root" >&2
            exit 1
        fi
        workflow_python="$runtime_home/workflow-venv/bin/python"
        if [[ ! -f "$workflow_python" || ! -x "$workflow_python" ]]; then
            printf 'Workflow Python is missing or not executable at %s. Run ./install.sh init from the workflow checkout.\n' \
                "$workflow_python" >&2
            exit 1
        fi
        workspace=$("$workflow_python" "$template/scripts/project.py" --workspace "$runtime_home")
        ;;
    *)
        if [[ $# -gt 1 ]]; then
            usage >&2
            exit 2
        fi
        if [[ $# -eq 1 ]]; then
            workspace=$(CDPATH= cd -- "${1:-$template}" && pwd -P)
        else
            workspace=$(python3 "$template/scripts/project.py" --default-workspace "$template")
        fi
        runtime_home=$(python3 "$template/scripts/project.py" --home "$workspace")
        if [[ "$workspace" != "$template" && ! -f "$runtime_home/kanban-workflow/project-ref" &&
              ! -f "$runtime_home/kanban-workflow/plain-repository.json" ]]; then
            printf 'Initialize the Hermes project deployment in %s first.\n' "$workspace" >&2
            exit 1
        fi
        shell_root=$workspace
        ;;
esac
cd -- "$shell_root"
export HERMES_KANBAN_WORKFLOW_ROOT="$template"
export HERMES_KANBAN_SHELL_ROOT="$shell_root"
export HERMES_KANBAN_SHELL_WORKSPACE="$workspace"
unset DIRENV_DIR DIRENV_FILE DIRENV_DIFF DIRENV_WATCHES DIRENV_DUMP_FILE_PATH

startup=$(mktemp -d "${TMPDIR:-/tmp}/hermes-shell.XXXXXXXX")
trap 'rm -rf -- "$startup"' EXIT

user_shell=${SHELL:-bash}
if [[ ${user_shell##*/} == zsh ]]; then
    if [[ -n ${ZDOTDIR+x} ]]; then
        export HERMES_KANBAN_ZDOTDIR="$ZDOTDIR"
    else
        unset HERMES_KANBAN_ZDOTDIR
    fi
    cat > "$startup/.zshenv" <<'ZSHENV'
hermes_startup_zdotdir=$ZDOTDIR
if [[ -n ${HERMES_KANBAN_ZDOTDIR+x} ]]; then
    export ZDOTDIR=$HERMES_KANBAN_ZDOTDIR
else
    unset ZDOTDIR
fi
unset HERMES_KANBAN_ZDOTDIR
if [[ -r "${ZDOTDIR-$HOME}/.zshenv" ]]; then
    source "${ZDOTDIR-$HOME}/.zshenv"
fi
if [[ -n ${ZDOTDIR+x} ]]; then
    hermes_user_zdotdir=$ZDOTDIR
else
    unset hermes_user_zdotdir
fi
ZDOTDIR=$hermes_startup_zdotdir
unset hermes_startup_zdotdir
ZSHENV
    cat > "$startup/.zshrc" <<'ZSHRC'
if [[ -n ${hermes_user_zdotdir+x} ]]; then
    export ZDOTDIR=$hermes_user_zdotdir
else
    unset ZDOTDIR
fi
unset hermes_user_zdotdir
if [[ -r "${ZDOTDIR-$HOME}/.zshrc" ]]; then
    source "${ZDOTDIR-$HOME}/.zshrc"
fi
cd -- "$HERMES_KANBAN_SHELL_ROOT" && source "$HERMES_KANBAN_WORKFLOW_ROOT/.hermes-env.sh" || exit 1
ZSHRC
    ZDOTDIR="$startup" "$user_shell" -i
else
    cat > "$startup/bashrc" <<'BASHRC'
if [[ -r "$HOME/.bashrc" ]]; then
    source "$HOME/.bashrc"
fi
cd -- "$HERMES_KANBAN_SHELL_ROOT" && source "$HERMES_KANBAN_WORKFLOW_ROOT/.hermes-env.sh" || exit 1
BASHRC
    bash --rcfile "$startup/bashrc" -i
fi
