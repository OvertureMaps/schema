#!/usr/bin/env bash
# Keep a draft release PR current for one base branch, in two steps that run in
# separate jobs:
#
#     .github/scripts/release-pr.sh build <base> <release-branch> <out-dir>
#     .github/scripts/release-pr.sh publish <base> <release-branch> <out-dir>
#
# `build` runs the procedure in docs/versioning.md ("Keep a release PR's changelogs
# current"): drop the branch's `chore(release): draft ... changelogs` commit, rebase
# onto the base, write the bumps the fragments imply, and rebuild the changelogs as
# that last commit. It writes the result to <out-dir> as a git bundle and a few
# files, and needs no token. A commit a human pushed to the branch stays: the run
# drops and rebuilds only its own draft commit, and `scripts/infer_versions.py
# --apply` lowers only a line an automated commit set last and leaves alone a line a
# hand edit reset.
#
# `publish` reads <out-dir>, pushes the built branch with a lease on the tip `build`
# read, and creates or edits the draft PR. It runs no code from the release branch,
# so the token it holds is never in reach of what someone pushed there.
#
# The release notes are built from the changelog fragments on the base, so a note,
# the `overture-schema` section's included, changes through a fragment there: add a
# `packages/<package>/changelog.d/` fragment to the package whose section it belongs
# in, and the next run builds it in.
#
# RELEASE_DATE=<yyyy-mm-dd> stamps the changelog headings with that date and pushes
# the result even when the date is all that changed; without it a rebuild keeps the
# date of the last run that changed something else.
#
# `build` needs a full-history checkout (`fetch-depth: 0`), a git identity and `uv`.
# `publish` needs a checkout with the base's history and `gh` authenticated with a
# token that may push the branch and write pull requests.

set -euo pipefail

DRAFT_SUBJECT_RE='^chore\(release\): draft .* changelogs$'
TRAILER='Versions-Inferred-By: scripts/infer_versions.py'

package_version() {
  sed -n 's/^version = "\(.*\)"$/\1/p' "packages/$1/pyproject.toml" | head -n 1
}

# A hand commit pushed after the draft leaves it mid-branch, so find it by subject
# rather than assume it is the tip.
drop_draft_commit() {
  local base=$1 draft
  draft=$(git log --format='%H %s' "$base..HEAD" | sed -nE "s/^([0-9a-f]+) ${DRAFT_SUBJECT_RE#^}/\1/p" | head -n 1)
  [ -z "$draft" ] && return 0
  if ! git rebase -q --onto "$draft^" "$draft"; then
    git rebase --abort || true
    echo "ERROR: dropping the draft commit $draft conflicts with a later commit. If that commit edits a built CHANGELOG.md, remove it from $BRANCH and edit the changelog fragment on $BASE instead" >&2
    return 1
  fi
}

# True when a package (`$1`, default every package) has a changelog fragment,
# committed or not.
has_fragments() {
  git ls-files --cached --others --exclude-standard -- "packages/${1:-*}/changelog.d/*.md" |
    grep -v '/README.md$' >/dev/null
}

# True when `$1` and HEAD differ in nothing that needs a push. A rebuild on a later
# day changes only the date `make changelog` stamps on each section heading, and that
# alone is not pushed unless RELEASE_DATE asks for it.
unchanged_since() {
  if [ -n "${RELEASE_DATE:-}" ]; then
    git diff --quiet "$1" HEAD
  else
    git diff --exit-code -I'^## \[[^]]*\] - [0-9]{4}-[0-9]{2}-[0-9]{2}$' "$1" HEAD >/dev/null
  fi
}

# A package bumped only because a dependency was has no fragment of its own, so it
# would get no changelog section and fail the PR's `Require changelog on package
# change` check. Each such package gets a fragment naming the floors it raised. The
# build consumes it, so it is never committed and the next run decides again.
write_floor_fragments() {
  local dir version released floors
  for dir in packages/*/; do
    dir=${dir%/}
    has_fragments "${dir#packages/}" && continue
    version=$(package_version "${dir#packages/}")
    released=$(git show "origin/$BASE:$dir/pyproject.toml" 2>/dev/null | sed -n 's/^version = "\(.*\)"$/\1/p' | head -n 1)
    [ "$version" = "$released" ] && continue
    grep -qs "^## \[$version\]" "$dir/CHANGELOG.md" && continue
    # shellcheck disable=SC2016 # the backticks are Markdown
    floors=$(git diff -U0 "origin/$BASE" HEAD -- "$dir/pyproject.toml" |
      sed -nE 's/^\+[[:space:]]*"([A-Za-z0-9._-]+>=[^"]+)".*/`\1`/p' |
      awk 'NR > 1 { printf ", " } { printf "%s", $0 }')
    mkdir -p "$dir/changelog.d"
    if [ -n "$floors" ]; then
      echo "Raised dependency floors: $floors."
    else
      echo "Released to follow its dependencies, with no changes of its own."
    fi >"$dir/changelog.d/+raised-floors.misc.md"
  done
}

pr_body() {
  local table=$1
  cat <<EOF
Automated by \`.github/workflows/release-pr.yaml\` from the commits on \`$BASE\`. Commits you push to \`$BRANCH\` stay; each run drops and rebuilds only its own \`chore(release): draft ... changelogs\` commit.

$(cat "$table")

# Change a bump

Push a commit to \`$BRANCH\` that sets the version in a package's \`pyproject.toml\`. A run lowers only a version or floor its own commit set last, when the fragments no longer call for it. A line you lower after a run set it is left alone from then on, even if a later fragment calls for more; the table's \`Overrides\` column names those lines. A line you raise is kept, and still rises if a later fragment calls for more. A package held at its released version builds no changelog section, keeps its fragments and gives its dependents no bump.

# Change the release notes

The notes are built from the changelog fragments on \`$BASE\`. To reword a note, edit its fragment there; to add one, such as a line in the \`overture-schema\` section saying what this release brings, add a fragment to that package's \`changelog.d/\` on \`$BASE\`. The next run builds it in. A commit here that edits a built \`CHANGELOG.md\` stops the next run.

# Merge

Squash-merge this PR. Each run that changes something adds a commit here, and the history only matters while the PR is open.

The changelog headings carry the date of the last run that changed something else. On the day you merge, restamp them by running the workflow with \`date\` set to that day: Actions, "Release PR", "Run workflow", or \`gh workflow run release-pr.yaml -f date=<yyyy-mm-dd>\`.

# Floors

The script raises the floor of every dependent of a bumped package, whether or not the dependent's own code changed, so that upgrading it delivers the dependency's fix ([schema-wg#441](https://github.com/OvertureMaps/schema-wg/issues/441)). To keep a floor lower, or to drop it, edit it in a commit on \`$BRANCH\`. A floor on a dependency that takes a major bump has to be raised.
EOF
}

# Writes to <out-dir>: `nothing` when there is nothing to build; otherwise `head`
# and `old` (the built tip, and the branch tip this run read, empty for a new
# branch), `current` when the built tip differs from `old` in nothing that needs a
# push, `same-tree` when it changes nothing on the base, `version`, `table.md`, and
# `branch.bundle` holding its commits that the base does not have.
build() {
  local out=$3 old="" workdir version
  case ${RELEASE_DATE:-} in
    '' | [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
    *)
      echo "ERROR: RELEASE_DATE must be yyyy-mm-dd, not $RELEASE_DATE" >&2
      return 1
      ;;
  esac
  mkdir -p "$out"
  workdir=$(mktemp -d)

  # The release branch can hold older copies of these scripts, so the rebase runs
  # the ones in the checkout this run started from.
  cp -R .github/scripts "$workdir/scripts"

  git fetch --no-tags origin "$BASE"
  if git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null; then
    git fetch --no-tags origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH"
    old=$(git rev-parse "origin/$BRANCH")
    git checkout -q -B "$BRANCH" "origin/$BRANCH"
    drop_draft_commit "origin/$BASE"
    if ! REGENERATE_LOCK=true "$workdir/scripts/rebase-regenerating-lock.sh" "origin/$BASE"; then
      git status --short >&2
      git rebase --abort || true
      echo "ERROR: rebasing $BRANCH onto origin/$BASE conflicts. Rebase it by hand and push it; the next run starts from what you pushed" >&2
      return 1
    fi
  else
    git checkout -q -B "$BRANCH" "origin/$BASE"
  fi

  # An existing branch goes on without fragments: its bumps have to come down.
  if [ -z "$old" ] && ! has_fragments; then
    echo "No changelog fragments on $BASE; nothing to release."
    : >"$out/nothing"
    return 0
  fi

  uv run --script scripts/infer_versions.py --ref HEAD --base "origin/$BASE" --apply >"$out/table.md"
  uv lock
  if ! git diff --quiet; then
    git add -u -- pyproject.toml 'packages/*/pyproject.toml' uv.lock
    git commit -q --signoff -m "chore(release): bump package versions" -m "$TRAILER"
  fi

  version=$(package_version overture-schema)
  write_floor_fragments
  if has_fragments; then
    # A package a hand commit holds at its released version keeps its fragments.
    make changelog SKIP_RELEASED=1 ${RELEASE_DATE:+DATE=$RELEASE_DATE}
    git add -A packages
    if ! git diff --cached --quiet; then
      git commit -q --signoff -m "chore(release): draft $version changelogs"
    fi
  fi

  git rev-parse HEAD >"$out/head"
  echo "$old" >"$out/old"
  echo "$version" >"$out/version"
  # The subjects differ when a commit pushed over the draft is now under it.
  if [ -n "$old" ] && git merge-base --is-ancestor "origin/$BASE" "$old" && unchanged_since "$old" &&
    [ "$(git log --format=%s "origin/$BASE..$old")" = "$(git log --format=%s "origin/$BASE..HEAD")" ]; then
    : >"$out/current"
  fi
  if git diff --quiet "origin/$BASE" HEAD; then
    : >"$out/same-tree"
  fi
  # A branch whose fragments were all reverted can net to the base's tree in commits
  # of its own, which still have to reach origin.
  if [ "$(git rev-parse HEAD)" != "$(git rev-parse "origin/$BASE")" ]; then
    git bundle create -q "$out/branch.bundle" "refs/heads/$BRANCH" "^origin/$BASE"
  fi
}

publish() {
  local out=$3 head old number title
  if [ -e "$out/nothing" ]; then
    echo "Nothing to release on $BRANCH; no pull request opened."
    return 0
  fi
  head=$(cat "$out/head")
  old=$(cat "$out/old")

  number=$(gh pr list --head "$BRANCH" --base "$BASE" --state open --json number --jq '.[0].number // empty')
  # With no open PR, a branch that matches the base has nothing to propose. With one
  # open, the branch is pushed anyway: a run whose fragments were all reverted takes
  # the bumps back off, and the PR has to show that.
  if [ -z "$number" ] && [ -e "$out/same-tree" ]; then
    echo "Nothing to release on $BRANCH; no pull request opened."
    return 0
  fi

  git fetch -q --no-tags origin "$BASE"
  if [ -e "$out/branch.bundle" ]; then
    git fetch -q "$out/branch.bundle" "+refs/heads/$BRANCH:refs/release-pr/built"
    if [ "$(git rev-parse refs/release-pr/built)" != "$head" ]; then
      echo "ERROR: the bundle in $out does not hold $head" >&2
      return 1
    fi
  fi

  if [ -e "$out/current" ]; then
    echo "$BRANCH is already current."
  elif [ -n "$old" ]; then
    git push --force-with-lease="refs/heads/$BRANCH:$old" origin "$head:refs/heads/$BRANCH"
  else
    git push origin "$head:refs/heads/$BRANCH"
  fi

  pr_body "$out/table.md" >"$out/body.md"
  title="chore(release): proposed release ($(cat "$out/version"))"
  if [ -n "$number" ]; then
    gh pr edit "$number" --title "$title" --body-file "$out/body.md"
  else
    gh pr create --draft --base "$BASE" --head "$BRANCH" --title "$title" \
      --body-file "$out/body.md"
  fi
}

main() {
  local usage="usage: release-pr.sh build|publish <base> <release-branch> <out-dir>"
  local step=${1:?$usage}
  BASE=${2:?$usage}
  BRANCH=${3:?$usage}
  : "${4:?$usage}"
  case $BRANCH in
    release/?*) ;;
    *)
      echo "ERROR: refusing $BRANCH: this script force-pushes its branch, so it takes only one under release/" >&2
      return 1
      ;;
  esac
  case $step in
    build) build "$BASE" "$BRANCH" "$4" ;;
    publish) publish "$BASE" "$BRANCH" "$4" ;;
    *)
      echo "$usage" >&2
      return 2
      ;;
  esac
}

main "$@"; exit $?
