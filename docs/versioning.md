# Versioning and releases

Reference and how-to for package versions and releases. Branch mechanics and the
`vnext`/`main` workflow live in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Contents

- [Reference](#reference)
  - [Version scheme](#version-scheme)
  - [Version → destination](#version--destination)
  - [Workspace dependency floors](#workspace-dependency-floors)
  - [Tag scheme](#tag-scheme)
  - [Guardrails](#guardrails)
- [How to](#how-to)
  - [Changelog quick start](#changelog-quick-start)
  - [Add a changelog fragment](#add-a-changelog-fragment)
  - [Cut a release](#cut-a-release)
  - [Keep a release PR's changelogs current](#keep-a-release-prs-changelogs-current)
- [Why](#why)

## Reference

### Version scheme

Every distributable package under `packages/*` carries its own independent
`<major>.<minor>.<patch>` ([PEP 440](https://peps.python.org/pep-0440/)) in its `pyproject.toml`.

| Component | Owner | Set by |
|-----------|-------|--------|
| `<major>.<minor>.<patch>` | Human | Edited in `pyproject.toml` via a reviewed PR. Any increase, patch included, is a release. |
| `.post<N>+<stream>.<sha>` | CI | [`compute-version`](../.github/actions/compute-version/action.yml) stamps interim internal builds between releases. |

### Version → destination

| Event | Version | Destination |
|-------|---------|-------------|
| Push to `main`, no bump | `<version>.postN+main.<sha>` | CodeArtifact |
| Version bump on `main` | `<version>` | GitHub Release, then public PyPI |
| Push to `vnext` | `<version>.postN+vnext.<sha>` | Blocked on a dedicated dev repository ([ops-team#299](https://github.com/OvertureMaps/ops-team/issues/299)) |

Internal builds use PEP 440 post-releases so they order after the released
`<version>`: a consumer pinning `>=1.2.3` resolves `1.2.3.post4+main.abc1234`
from CodeArtifact when present (verified with uv), while `==1.2.3` still
selects the clean release. Pin with `>=`, never `>`: PEP 440 excludes
post-releases from exclusive ordered comparisons, so `>1.2.3` matches no
internal build. `N` is a per-version sequence: the first internal build of a
version is `.post0` (identical contents to the release), incrementing from
the highest `.postN` already published. The
`+main`/`+vnext` local label names the build stream but does not participate
in version ordering, so the two streams must never share a repository: in a
shared repo, a `>=` consumer can resolve a `vnext` build (breaking changes)
over the `main` one. `vnext` builds publish only once a separate dev
repository exists. Local labels are rejected by public PyPI, which keeps
internal builds off the public index by construction.

| Event | Workflow |
|-------|----------|
| Push to `main` | [`main-publish.yaml`](../.github/workflows/main-publish.yaml) detects packages changed without a version bump and publishes their `.postN` build to CodeArtifact. |
| Version bump merged to `main` | [`release-trigger.yaml`](../.github/workflows/release-trigger.yaml) cuts a GitHub Release per bumped package. |
| Release published | [`release-publish.yaml`](../.github/workflows/release-publish.yaml) builds that package at its released version and publishes to PyPI. |
| Manual dispatch | `release-publish.yaml` also runs on `workflow_dispatch`: pick a package, build a synthetic `<version>.dev0` (never the on-disk release version), and publish it to Test PyPI via that package's `test-pypi-<package>` environment. `workflow_dispatch` already requires repo write access to trigger; there's no separate approval gate. Originally also primed real PyPI's Trusted Publishers (see [#653](https://github.com/OvertureMaps/schema/issues/653)); that path was removed once all 12 packages were primed ([#688](https://github.com/OvertureMaps/schema/issues/688)). |

`release-trigger` creates releases with the `overture-release-publisher` app's
installation token, not `GITHUB_TOKEN`: a `GITHUB_TOKEN`-created release does
not fire the `release: published` event `release-publish` listens for.

### Workspace dependency floors

Intra-repo dependencies follow uv's
[dual declaration](https://docs.astral.sh/uv/concepts/projects/dependencies/#workspace-member)
pattern: an explicit specifier in `project.dependencies` (e.g.
`overture-schema-common>=0.1.1`) alongside a `[tool.uv.sources]` workspace
entry. Development resolves against the workspace source; built wheels carry
the specifier.

A floor names a release version, never a `.postN` suffix. At release time
`scripts/infer_versions.py --apply` raises every floor the version cascade
implies: a package that depends on a bumped package gets a floor at the
dependency's new version, whether or not its own code changed, so that upgrading
the dependent also delivers the dependency's fix
([OvertureMaps/schema-wg#441](https://github.com/OvertureMaps/schema-wg/issues/441)).
A floor raised for any other reason, such as a change that needs something from a
newer dependency version, is edited by hand.

To keep a floor lower than `--apply` writes it, or to drop it, edit it in a commit
after the one holding the `--apply` output and its trailer (see
[Cut a release](#cut-a-release)); a later `--apply` then leaves it alone. Without
that trailer in the branch's history, the next `--apply` raises a lower floor again
and stops on a removed one. A floor on a dependency that takes a major bump cannot
stay lower: `--apply` leaves it, and the version check fails (see
[Guardrails](#guardrails)).

### Tag scheme

Each package has its own release series: tag `<package>-v<major>.<minor>.<patch>`,
title `<package> v<version>`. The umbrella `overture-schema` release is
flagged **Latest**, and additionally continues the historical bare series
(`v0.4.0` … `v1.18.0`) as a vanity tag: each umbrella release also creates a
bare `v<version>` git tag at the same commit, with no second GitHub Release
attached, and takes that tag as its title (`v2.0.0`) so the release list reads
as one continuous series. The umbrella package is the primary entrypoint for most consumers,
so its bare tags keep the long-standing convention alive; all other packages
use only the package-prefixed scheme.

The umbrella `overture-schema` release additionally carries **`overture-schema.json`**
as a release asset. This is the Pydantic-generated unified JSON Schema for the
whole official Overture schema, generated at release time by
`$ overture-schema json-schema --tag overture`. Including `overture-schema.json`
as a release artifact provides a bridge for any consumers who were using the
now-deprecated hand-authored YAML-mastered JSON Schema under `schema/` and want
to continue consuming JSON Schema. We attach this artifact only to the umbrella
`overture-schema` release, not for any other package.

### Guardrails

- A changelog fragment is **required** on any change to a package, enforced by
  the `Changelog fragment verification` check.
- `release-trigger` fails if the target tag already exists, or if a version goes
  backwards.
- Major bumps cascade: a package whose workspace dependency takes a major bump
  must take one itself, and its floor on that dependency must be raised, since
  the old floor would admit a breaking version. Enforced at PR time by the
  version check and again by `release-trigger`.

## How to

### Changelog quick start

The `Changelog fragment verification` check failed, or you're about to open a
PR that touches a package. The whole fix, using a places-theme bugfix as the
example:

```bash
# 1. One small markdown file, named <issue-or-pr>.<type>.md
echo 'Fixed brand enum values rejecting valid entries.' \
  > packages/overture-schema-theme-places/changelog.d/561.bugfix.md

# 2. Commit it with your change
git add packages/overture-schema-theme-places/changelog.d/561.bugfix.md
git commit -m 'Add changelog fragment'
```

That's the entire contribution-time cost: one sentence in one file, one per
changed package. No tool to install, no config to touch. towncrier only runs
at release time, when a maintainer folds the accumulated fragments into
`CHANGELOG.md` (see [Cut a release](#cut-a-release)).

> [!NOTE]
> `towncrier build` consumes fragments: it deletes them from `changelog.d/`
> as it folds them into `CHANGELOG.md`. The fragment directory only ever
> holds unreleased changes, and the committed `CHANGELOG.md` is the sole
> durable record of past releases.

### Add a changelog fragment

Release notes are assembled from
[towncrier](https://towncrier.readthedocs.io) fragments. Add one for every change
to a package, including patch-level fixes and internal work (use the `misc`
type), under the affected package:

```text
packages/<package>/changelog.d/<issue-or-pr>.<type>.md
```

| `<type>` | For |
|----------|-----|
| `breaking` | Backward-incompatible changes |
| `feature` | New functionality |
| `bugfix` | Bug fixes |
| `docs` | Documentation-only changes |
| `misc` | Tooling / internal changes |

The file body is the note itself, written in past tense
(e.g. `Added `provider` to the sources resource.`). Wrap it or not: `make changelog`
joins each paragraph onto one line before the build, since GitHub renders every newline
in a release's notes as a line break. Preview the rendered section:

```bash
# from the repo root
uv run towncrier build --config pyproject.toml --dir packages/<package> --draft --version <version>
```

A fragment (or an already-built `CHANGELOG.md` entry) is required on any PR that
changes that package, whether or not it bumps the version.

> [!NOTE]
> The towncrier categories above are defined once in the root `pyproject.toml`.
> A package can override them by adding its own `[tool.towncrier]` block and
> building from that package directory (towncrier replaces, not merges).

### Cut a release

1. On a release branch, write the bumps into each released package's
   `pyproject.toml` and commit them on their own, then fold the fragments of every
   package into its `CHANGELOG.md`, from the repo root:

   ```bash
   uv run --script scripts/infer_versions.py --apply
   uv lock
   git add packages/*/pyproject.toml uv.lock
   git commit --signoff --trailer 'Versions-Inferred-By: scripts/infer_versions.py' \
     -m 'chore(release): apply inferred versions'
   git log -1 --format='%(trailers:key=Versions-Inferred-By)'  # prints the trailer
   make changelog [PACKAGE=<package>] [DATE=<yyyy-mm-dd>]
   git add -A packages
   git commit --signoff -m 'chore(release): draft <version> changelogs'
   ```

   `--apply` writes the version the table infers for each bumped package and the
   floors the cascade raises. A version or floor raised by hand stays, and every
   dependent of a raised version takes a bump at least the size of the step from
   the last release to it. Commit a hand raise before running `--apply`, so it
   stays out of the commit below.

   A line an automated commit set last is derived again on each run: it comes down
   when its fragment is reverted or reclassified, but not below what a person last
   left there. `--apply` leaves alone a version or floor line that a hand edit
   lowered after an automated commit set it, a removed floor included, even when a
   later fragment calls for more, and the table's `Overrides` column names it. The
   step from the last release to a version kept this way is the package's bump, so
   a package held at its released version gives its dependents nothing to take.
   Setting the line back to the value `--apply` wrote undoes the override.
   Automated commits are the ones with the trailer
   `Versions-Inferred-By: scripts/infer_versions.py`:

   - Commit the `--apply` output with the trailer and nothing else in the commit,
     since an edit made inside it counts as inferred. Make a hand edit in a later
     commit without the trailer, and keep the two apart when rewriting history.
   - Git reads a trailer only from the last paragraph of a message. A
     `commit-msg` hook that appends its own paragraph, such as a sign-off added
     after a blank line, pushes the trailer out, and the commit no longer counts.
     `--signoff` adds to the same paragraph. When the `git log` command above
     prints nothing, run `git commit --amend --no-verify`, which skips the hook,
     and make the trailer part of the last paragraph.

   History is read since the merge-base with `--base` (default: the nearer of
   `origin/main` and `origin/vnext`, or `origin/$GITHUB_BASE_REF`). The base ref
   and the history since the merge-base must be readable. A shallow clone is
   deepened from `origin` until they are; `--apply` exits with an error when it
   cannot be, and on a missing base in a complete clone.

   The target runs `uv run towncrier build --config pyproject.toml --dir
   packages/<package> --version <version> --yes` for each package with
   fragments, at the version in that package's own `pyproject.toml`: the
   version `scripts/infer_versions.py` wrote. `PACKAGE` restricts the build to
   one package under `packages/`. The
   version is passed explicitly because towncrier only discovers one from its
   [config file](https://towncrier.readthedocs.io/en/stable/configuration.html)
   (`version` or `package` key), and our config is the shared root
   `pyproject.toml`, which deliberately has neither so one number can't stamp
   every package. `DATE` stamps the sections with a day other than today. The
   target fails on a package whose `CHANGELOG.md` already has a section for its
   version.

   Patch and minor bumps target `main`; major bumps go via `vnext` and reach
   `main` through a release merge.

   Version and floor lines that conflict with unreleased `vnext` work need no
   manual fix: the vnext compatibility check and the rebase after the merge
   resolve them and keep the higher value.
2. On merge to `main`, `release-trigger` publishes one GitHub Release per bumped
   package: tag `<package>-v<version>`, notes from that package's
   `CHANGELOG.md`.
3. Publishing the release starts the PyPI publish via Trusted Publishing
   (OIDC); no further manual approval gates it. The version-bump PR review
   is the approval.
4. Publishing the `overture-schema` release also pushes its vanity tag (see
   [Tag scheme](#tag-scheme)), which `docs-publish.yml` reacts to dispatch
   a production docs rebuild so the generated schema reference stays in sync
   (see #679). The tag push is the trigger and the filter: no other
   package's release creates a bare `v*` tag, and the tag itself is passed
   straight through as the docs build's `schema-ref`, no lookup needed.
   Dispatching cross-repo uses the `overture-releaser` app (#637, #689).

```mermaid
flowchart LR
    A[bump + towncrier build<br/>merged to main] --> B[release-trigger:<br/>GitHub Release per package]
    B --> C[PyPI publish<br/>Trusted Publishing] --> D[public PyPI]
    B --> E[overture-schema.json<br/>attached to umbrella overture-schema GitHub release]
    B --> G[docs-publish:<br/>overture-schema vanity tag] --> H[docs site rebuild]
    I[no-bump merge] --> F[.postN internal build<br/>CodeArtifact only]
```

### Keep a release PR's changelogs current

A release PR opened ahead of the release has the built changelogs, so reviewers
read them next to the version bumps. A build consumes fragments, so a change that
lands on `main` afterward is handled by rebuilding, never by running the build
again on top. Keep the build in the last commit of the branch,
`chore(release): draft <version> changelogs`, so it can be dropped and redone.
After a hand edit, drop the drafted commit as in step 1, commit the `uv.lock` that
`uv lock` rewrites, then apply and rebuild as in steps 2 and 3 below, which puts
the build last again. Reword a release note in its fragment on `main`: a commit
that edits a drafted `CHANGELOG.md` conflicts with dropping the drafted commit.

[`release-pr.yaml`](../.github/workflows/release-pr.yaml) runs these steps for
`release/next` through
[`release-pr.sh`](../.github/scripts/release-pr.sh): it drops the drafted commit
wherever it sits (a hand commit pushed after it leaves it mid-branch), rebases, applies
the inferred versions in a commit with the `Versions-Inferred-By` trailer, rebuilds the
draft commit, pushes with a lease on the tip it read, and creates or edits the draft PR. A
package held at its released version builds nothing and keeps its fragments
(`make changelog SKIP_RELEASED=1`), and a package bumped only because a dependency was
gets a fragment naming the floors it raised. The build runs the release branch's own
`Makefile`, scripts and dependencies, so it runs in a job with no token that can write;
a second job runs `main`'s copy of the script to push the result and edit the PR.
`tests/test_release_pr.py` runs it against a throwaway origin. Squash-merge the PR it
opens: each run that changes something adds a commit to the branch, and that history
matters only while the PR is open. A rebuild whose only change is the date on the
changelog headings is not pushed, so on the day you merge, run the workflow with `date`
set to that day to restamp them (`gh workflow run release-pr.yaml -f date=<yyyy-mm-dd>`). A release note, the `overture-schema` section's
included, changes through a fragment on `main`, which the next run builds in.

1. Record the branch tip (`OLD`), drop the drafted commit and rebase onto the new
   `main`. Consumed fragments come back to `changelog.d/`, next to the ones `main`
   gained:

   ```bash
   git rev-parse <release-branch>
   git fetch origin
   git switch <release-branch>
   git rebase --onto <drafted-commit>~1 <drafted-commit>
   git rebase origin/main
   ```

2. Reconcile the version table. For each package, compare
   `git log <package>-v<last-released>..origin/main -- packages/<package>` with its
   fragments. `uv run --script scripts/infer_versions.py --apply` writes the bump
   the fragments imply for each package; run `uv lock`, and commit what changed
   with the trailer, as in [Cut a release](#cut-a-release). `--apply` also
   cascades each bump to every dependent, transitively, at the highest class among
   a package's dependencies, its own fragments and a version raised by hand, and
   writes the floors each package raises in its `pyproject.toml`.
   `overture-schema-pyspark` follows `overture-schema` although it does not
   declare it, because its wheel bundles code generated from the umbrella's
   models; it has no floor to raise. Floors raised for any other reason are not
   inferred and stay a manual comparison.
3. Rebuild and commit:

   ```bash
   make changelog [DATE=<yyyy-mm-dd>]
   git add -A packages
   git commit --signoff -m "chore(release): draft <version> changelogs"
   ```

4. A change that needs this release, such as a raised workspace floor, lands as a PR
   stacked on this branch. It adds fragments, and a version bump for a package this
   branch does not yet bump, but builds nothing, because the build belongs to this
   branch. After each rebuild of this branch, move it onto the new tip:

   ```bash
   git rebase --onto <release-branch> OLD <stacked-branch>
   ```

   Once it merges into this branch, its fragments sit after the drafted commit. Drop
   that commit, then apply and rebuild as in steps 2 and 3:

   ```bash
   git rebase --onto <drafted-commit>~1 <drafted-commit>
   ```

Two conflicts to expect: a change to a fragment this branch deleted gives a
modify/delete conflict in step 1 (keep the file, then rebuild), and a `main` commit
that edits a drafted `CHANGELOG.md` conflicts there too (take `main`'s side, then
rebuild).

## Why

- **Humans own the full version.** Every released `<major>.<minor>.<patch>` is
  a reviewed decision, so patch-level bug fixes can ship to PyPI without
  masquerading as minor releases. CI versions only the interim `.postN`
  builds between releases.
- **Post-releases for internal builds.** `.postN` orders after the released
  version, so `>=<version>` specifiers pick up the freshest internal build
  from CodeArtifact; the `+main`/`+vnext` label separates the two streams and
  keeps the builds off public PyPI.
- **Independent per-package versions.** Packages evolve at their own pace.
  Consumers pin only `overture-schema`, which depends on the theme/support
  packages, giving them a coherent set without tracking each one.
- **towncrier fragments.** Notes are written in context per PR and assembled
  automatically, with no merge conflicts on a shared changelog and no
  hand-written notes at release time.
- **CI never writes to `main`.** Every commit on `main` arrives through a
  reviewed PR; CI is a pure reader. Automation that commits back to `main`
  needs a bot identity with branch-protection bypass (a compromised workflow
  can then push arbitrary code), skip-guards against re-triggering
  push-driven workflows on its own commits, and retry logic for races with
  human merges, and every synthetic commit is an unreviewed change on the
  protected branch. Designs that require a write-back (e.g. on-demand
  changelog generation with post-release fragment cleanup) are rejected on
  this principle.
