#!/usr/bin/env bash
# Run the bug-triage-reproducer Copilot agent once, unattended, from this
# workspace. All tool, path and URL permissions are granted and the agent
# cannot ask questions. Output is also saved to logs/bug-triage-<timestamp>.log.
#
# Usage:
#   ./run_bug_triage.sh                      # default prompt
#   ./run_bug_triage.sh "reproduce issue 1234"
#   ./run_bug_triage.sh "triage external bugs" --model claude-fable-5.1
set -euo pipefail

workspace=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
prompt=${1:-"Triage external bugs: find one and reproduce it. The eclipse-zenoh/zenoh checkout is ./zenoh."}
shift $(( $# > 0 ? 1 : 0 ))

mkdir -p "$workspace/logs"
log="$workspace/logs/bug-triage-$(date +%Y%m%d-%H%M%S).log"

cd "$workspace"
copilot -p "$prompt" \
  --agent bug-triage-reproducer \
  --add-dir "$workspace" \
  --yolo --no-ask-user \
  "$@" 2>&1 | tee "$log"
