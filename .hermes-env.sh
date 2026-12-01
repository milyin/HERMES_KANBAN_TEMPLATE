# Shared settings for the project shell, direnv, and installer.
if [[ -n ${ZSH_VERSION-} ]]; then
    hermes_env_file=${(%):-%x}
else
    hermes_env_file=${BASH_SOURCE[0]}
fi

hermes_template=$(CDPATH= cd -- "$(dirname -- "$hermes_env_file")" && pwd -P) || return 1
hermes_workspace="${HERMES_KANBAN_SHELL_ROOT:-$hermes_template}"
hermes_home="$hermes_workspace/.hermes-local"
if [[ -L "$hermes_home" ]]; then
    printf 'The Hermes home must be local to %s.\n' "$hermes_workspace" >&2
    unset hermes_env_file hermes_template hermes_workspace hermes_home
    return 1
fi
unset hermes_env_file
hermes_dashboard_exports=
if [[ -f "$hermes_workspace/.hermes-local/dashboard.env" ]]; then
    if ! hermes_dashboard_exports=$(python3 "$hermes_template/scripts/hermes_dashboard.py" \
            --export-settings "$hermes_workspace/.hermes-local/dashboard.env"); then
        unset hermes_template hermes_workspace hermes_dashboard_exports hermes_home
        return 1
    fi
fi

hermes_project_board=
if [[ -f "$hermes_home/kanban-workflow/project-ref" ]]; then
    if ! hermes_project_board=$(python3 "$hermes_template/scripts/project.py" --board "$hermes_workspace"); then
        unset hermes_template hermes_workspace hermes_dashboard_exports hermes_home hermes_project_board
        return 1
    fi
fi

if [[ -n ${HERMES_KANBAN_HOME-} && "$HERMES_KANBAN_HOME" != "$hermes_home" ]]; then
    if [[ "${PATH%%:*}" == "$HERMES_KANBAN_HOME/bin" ]]; then
        export PATH="${PATH#*:}"
    fi
fi
export HERMES_HOME="$hermes_home"
export HERMES_KANBAN_HOME="$HERMES_HOME"
export HERMES_KANBAN_WORKSPACE="$hermes_workspace"
export CODEX_HOME="$HERMES_HOME/codex"
export HERMES_KANBAN_PROMPT='(hermes) '

if [[ $- == *i* && ${PS1-} != "$HERMES_KANBAN_PROMPT"* && ${PS1-} != *'${HERMES_KANBAN_PROMPT-}'* ]]; then
    PS1="$HERMES_KANBAN_PROMPT${PS1-}"
fi

unset HERMES_KANBAN_DB HERMES_KANBAN_BOARD HERMES_KANBAN_TASK HERMES_KANBAN_RUN_ID \
      HERMES_KANBAN_WORKSPACES_ROOT HERMES_KANBAN_ATTACHMENTS_ROOT

if [[ -n "$hermes_project_board" ]]; then
    export HERMES_KANBAN_BOARD="$hermes_project_board"
fi
unset hermes_project_board

if [[ -d "$HERMES_HOME/bin" && ${PATH%%:*} != "$HERMES_HOME/bin" ]]; then
    export PATH="$HERMES_HOME/bin:$PATH"
fi

eval "$hermes_dashboard_exports"
if [[ ${HERMES_DASHBOARD_AUTOSTART:-1} != 0 || $- == *i* || ${DIRENV_IN_ENVRC:-0} == 1 ]]; then
    python3 "$hermes_template/scripts/hermes_dashboard.py" --workspace "$hermes_workspace" || true
fi
unset hermes_template hermes_workspace hermes_dashboard_exports hermes_home
