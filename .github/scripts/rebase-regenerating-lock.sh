#!/usr/bin/env bash
# Rebase the current branch onto <onto>, regenerating uv.lock where it conflicts.
#
#     .github/scripts/rebase-regenerating-lock.sh <onto>
#
# uv.lock is generated, so a textual conflict in it has no meaning to resolve by
# hand: `main` and `vnext` lock different Python ranges, and every
# `uv lock --upgrade` on main rewrites hunks that vnext's lock also touches. When
# uv.lock is the only conflicted file, take the <onto> side and run `uv lock` against
# the pyproject.toml files already checked out: uv keeps the pinned versions and
# drops or adds only what the branch's constraints change.
#
# A release on main rewrites package versions and workspace floors in each
# pyproject.toml, on lines next to ones the branch may change. Those conflicts are
# resolved by resolve_release_metadata.py, which keeps the higher version and the
# branch's other edits. Conflicts in other files or other lines fail the rebase.
#
# The branch being rebased may carry an older copy of these scripts, so callers
# run a copy taken before checking that branch out.
#
# Regenerating runs uv's resolver over the branch's pyproject.toml files, so it is
# off unless REGENERATE_LOCK=true. A caller sets that only for branches whose
# content it trusts (not a fork PR).
#
# On failure the rebase is left in progress, so the caller can read the conflicted
# files and run `git rebase --abort`.

set -uo pipefail

main() {
  local onto=${1:?usage: rebase-regenerating-lock.sh <onto>}
  local here
  here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

  git rebase "$onto" && return 0

  # Each pass resolves one commit; a later commit may conflict again.
  while true; do
    local path lock=false
    local -a metadata=()
    while IFS= read -r path; do
      case "$path" in
        uv.lock) lock=true ;;
        pyproject.toml | packages/*/pyproject.toml) metadata+=("$path") ;;
        *) return 1 ;;
      esac
    done < <(git diff --name-only --diff-filter=U)
    $lock || [ ${#metadata[@]} -gt 0 ] || return 1

    if [ ${#metadata[@]} -gt 0 ]; then
      uv run --script "$here/resolve_release_metadata.py" "${metadata[@]}" || return 1
    fi
    if $lock; then
      [ "${REGENERATE_LOCK:-}" = "true" ] || return 1
      git checkout --ours uv.lock || return 1
      uv lock || return 1
      git add uv.lock || return 1
    fi
    GIT_EDITOR=true git rebase --continue && return 0
  done
}

main "$@"; exit $?
