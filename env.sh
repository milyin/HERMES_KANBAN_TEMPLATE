#!/usr/bin/env bash

if [[ -n ${ZSH_VERSION-} ]]; then
    hermes_env_file=${(%):-%x}
else
    hermes_env_file=${BASH_SOURCE[0]}
fi

if [[ -n ${ZSH_VERSION-} && ${ZSH_EVAL_CONTEXT-} != *:file ||
      -z ${ZSH_VERSION-} && $hermes_env_file == "$0" ]]; then
    printf 'Load the project settings with source ./env.sh in your terminal.\n' >&2
    exit 1
fi

hermes_workspace=$(CDPATH= cd -- "$(dirname -- "$hermes_env_file")" && pwd -P) || return 1
unset hermes_env_file
hermes_dashboard_exports=
if [[ -f "$hermes_workspace/.hermes-local/dashboard.env" ]]; then
    if ! hermes_dashboard_exports=$(python3 "$hermes_workspace/scripts/hermes_dashboard.py" \
            --export-settings "$hermes_workspace/.hermes-local/dashboard.env"); then
        unset hermes_workspace hermes_dashboard_exports
        return 1
    fi
fi

export HERMES_HOME="$hermes_workspace/.hermes-local"
export HERMES_KANBAN_HOME="$HERMES_HOME"
export CODEX_HOME="$HERMES_HOME/codex"
export HERMES_KANBAN_PROMPT='(hermes) '

if [[ $- == *i* && ${PS1-} != "$HERMES_KANBAN_PROMPT"* && ${PS1-} != *'${HERMES_KANBAN_PROMPT-}'* ]]; then
    PS1="$HERMES_KANBAN_PROMPT${PS1-}"
fi

unset HERMES_KANBAN_DB HERMES_KANBAN_BOARD \
      HERMES_KANBAN_WORKSPACES_ROOT HERMES_KANBAN_ATTACHMENTS_ROOT

if [[ -d "$HERMES_HOME/bin" && ${PATH%%:*} != "$HERMES_HOME/bin" ]]; then
    export PATH="$HERMES_HOME/bin:$PATH"
fi

eval "$hermes_dashboard_exports"
if [[ ${HERMES_DASHBOARD_AUTOSTART:-1} != 0 || $- == *i* || ${DIRENV_IN_ENVRC:-0} == 1 ]]; then
    python3 "$hermes_workspace/scripts/hermes_dashboard.py" || true
fi
unset hermes_workspace hermes_dashboard_exports
