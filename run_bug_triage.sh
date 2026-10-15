#!/usr/bin/env bash
# Run the bug-triage-reproducer Copilot agent once, unattended, against any
# GitHub repository. The repository is cloned into this workspace if needed.
# All tool, path and URL permissions are granted and the agent cannot ask
# questions. Output is also saved to logs/bug-triage-<name>-<timestamp>.log.
#
# Usage:
#   ./run_bug_triage.sh                                  # eclipse-zenoh/zenoh
#   ./run_bug_triage.sh -r eclipse-zenoh/zenoh-c
#   ./run_bug_triage.sh -r eclipse-zenoh/zenoh "reproduce issue 1234"
#   ./run_bug_triage.sh -r OWNER/NAME "triage external bugs" --model claude-fable-5.1
set -euo pipefail

workspace=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

repo=eclipse-zenoh/zenoh
if [[ ${1-} == -r ]]; then
  [[ $# -ge 2 ]] || { printf '%s: -r needs OWNER/NAME\n' "$0" >&2; exit 2; }
  repo=$2
  shift 2
fi
task=${1:-"Triage external bugs: pick one at random and reproduce it."}
shift $(( $# > 0 ? 1 : 0 ))

name=${repo#*/}
checkout="$workspace/$name"
[[ -d "$checkout" ]] || gh repo clone "$repo" "$checkout"

mkdir -p "$workspace/logs"
log="$workspace/logs/bug-triage-$name-$(date +%Y%m%d-%H%M%S).log"

cd "$checkout"
copilot -p "Target repository: $repo (local checkout: $checkout). $task" \
  --agent bug-triage-reproducer \
  --add-dir "$workspace" \
  --yolo --no-ask-user \
  "$@" 2>&1 | tee "$log"
