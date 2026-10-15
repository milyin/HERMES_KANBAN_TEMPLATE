#!/usr/bin/env bash
# Clone the standard ZENOH development checkouts as sibling directories, then
# switch each to main and pull. Existing checkouts are re-cloned only with
# --force; this script never uses submodules.
#
# Usage:
#   ./download_repositories.sh
#   ./download_repositories.sh --force
#   ./download_repositories.sh --force --skip zenoh-pico [--skip ...]
set -euo pipefail

workspace=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

repositories=(
  "zenoh|git@github.com:eclipse-zenoh/zenoh.git"
  "zenoh-c|git@github.com:eclipse-zenoh/zenoh-c.git"
  "zenoh-pico|git@github.com:eclipse-zenoh/zenoh-pico.git"
  "zenoh-cpp|git@github.com:eclipse-zenoh/zenoh-cpp.git"
  "zenoh-python|git@github.com:eclipse-zenoh/zenoh-python.git"
)

force=0
skipped=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      force=1
      shift
      ;;
    --skip)
      [[ $# -ge 2 ]] || { printf '%s: --skip needs a repository name\n' "$0" >&2; exit 2; }
      skipped+=("$2")
      shift 2
      ;;
    -h|--help)
      sed -n '2,9p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      printf '%s: unknown argument %s\n' "$0" "$1" >&2
      exit 2
      ;;
  esac
done

is_skipped() {
  local candidate=$1 entry
  for entry in ${skipped+"${skipped[@]}"}; do
    [[ "$entry" == "$candidate" ]] && return 0
  done
  return 1
}

# A checkout is safe to discard only when nothing lives in it that the remote
# does not already have: no dirty files, no stashes, and no local-only commits.
has_local_state() {
  local destination=$1

  [[ -n $(git -C "$destination" status --porcelain) ]] && return 0
  [[ -n $(git -C "$destination" stash list) ]] && return 0
  [[ -n $(git -C "$destination" log --branches --not --remotes --format=%H) ]] && return 0
  return 1
}

for repository in "${repositories[@]}"; do
  name=${repository%%|*}
  remote=${repository#*|}
  destination="$workspace/$name"

  slug=${remote#*:}
  slug=${slug%.git}

  if is_skipped "$name"; then
    printf 'Skipping %s: excluded with --skip\n' "$slug"
    continue
  fi

  if [[ -e "$destination" ]]; then
    if ! git -C "$destination" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      printf 'Refusing to overwrite %s: it exists but is not a Git repository\n' "$destination" >&2
      exit 1
    fi

    if (( force )); then
      if has_local_state "$destination"; then
        printf 'Refusing to re-clone %s: %s has local changes, stashes, or unpushed commits\n' \
          "$slug" "$destination" >&2
        exit 1
      fi

      printf 'Removing %s for a fresh clone...\n' "$destination"
      rm -rf "$destination"
    fi
  fi

  if [[ ! -e "$destination" ]]; then
    printf 'Cloning %s...\n' "$slug"
    git clone "$remote" "$destination"
  else
    actual=$(git -C "$destination" remote get-url origin 2>/dev/null || true)
    actual=${actual#*:}
    actual=${actual%.git}
    if [[ -n "$actual" && "$actual" != "$slug" ]]; then
      printf 'Warning: %s tracks %s, not %s\n' "$destination" "$actual" "$slug" >&2
      slug=$actual
    fi
  fi

  printf 'Updating %s: checkout main, pull\n' "$slug"
  git -C "$destination" checkout main && git -C "$destination" pull --ff-only ||
    printf 'Warning: could not update %s at %s\n' "$slug" "$destination" >&2
done
