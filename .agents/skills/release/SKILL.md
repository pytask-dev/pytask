---
name: release
description: Prepare, tag, publish, and verify a pytask release. Use when asked to prepare a release, finalize CHANGELOG.md, create or push a version tag, publish to PyPI, or fill GitHub release notes.
---

# Releasing pytask

Human-facing process: `docs/source/reference_guides/developers_guide.md#how-to-release`.
Repository rules: `AGENTS.md`. Use `uv`, `just`, `git`, `gh`, and `rg` from the repo
root unless noted.

## How releases work

- The version comes from the git tag via hatch-vcs (`[tool.hatch] version.source = "vcs"`).
  There is no version number in `pyproject.toml` to bump and `src/_pytask/_version.py`
  is generated and gitignored. Do not edit it.
- A release is an annotated tag `vX.Y.Z` on a commit on `main`.
- Pushing the tag triggers `.github/workflows/publish-to-pypi.yml`: build sdist and
  wheel, publish to PyPI with trusted publishing, sign the artifacts with Sigstore,
  and create a GitHub release with empty notes. The PyPI upload triggers conda-forge.
- Releases follow semantic versioning in the `0.x` series: fixes bump the patch
  (`0.7.0` -> `0.7.1`), breaking changes or a new feature set bump the minor
  (`0.7.x` -> `0.8.0`). Confirm the target version with the user before tagging;
  a published version can never be reused on PyPI.

## Preconditions

Stop and ask the user when any of these do not hold:

1. `git fetch origin --tags` and check the latest tag:
   `git tag --sort=-v:refname | head -n 5`. Confirm the tag does not exist yet.
2. All intended changes are merged to `main`. Release from a clean worktree on the
   latest `origin/main`, not from a feature branch or dirty worktree.
3. `CHANGELOG.md` on `main` has a `## <version> - Unreleased` section for the target
   version (for example `## 0.8.0 - Unreleased`). Audit it against merged pull
   requests since the previous tag:
   `git log --oneline <last-tag>..origin/main`. Add missing entries only for
   user-visible changes you can verify; ask when unsure. Keep the existing style:
   bullet points with pull request links
   `[#NNNN](https://github.com/pytask-dev/pytask/pull/NNNN)` where available, and
   clearly label breaking changes.
## 1. Prepare the release pull request

1. Start from the latest `main` on a new branch, for example
   `git switch main && git pull --ff-only && git switch -c release-vX.Y.Z`.
2. Freeze the changelog in `CHANGELOG.md`:
   - Rename `## <version> - Unreleased` to `## <version> - YYYY-MM-DD` using the
     current date.
   - Review the order and wording of entries, keep pull request links, and make
     breaking changes explicit.
   - Do not add the next version's `Unreleased` section here; it is added with the
     first change of the next cycle.
3. Update the pytask version in the terminal snapshots under
   `docs/source/_static/md/`. Both forms appear:
   - `pytask <old-version>` in the `Platform: ...` lines, for example
     `pytask 0.7.1`.
   - `v<old-version>` in `help-page.md`, for example `v0.7.1`.
   Find them with `rg -l 'pytask 0\.7\.1|v0\.7\.1' docs/source/_static/md`
   (substitute the previous release version) and replace them with the new
   version. Do not edit `docs/source/plugin_list.md`; it is updated by a workflow.
4. Verify:
   - `just check` (lint, typing, tests).
   - `just docs` when documentation changed, to catch strict docs build errors.
   - `git diff --stat` and `git diff` to confirm only release files changed.
5. Commit with a Conventional Commit message, for example
   `docs: prepare the 0.8.0 changelog and terminal examples`, push the branch, and
   open a pull request following `.github/pull_request_template.md`. Wait for green
   CI and merge to `main`.

## 2. Test released pytask-dev plugins against the release candidate

Run this after the release pull request is merged to `main` and before tagging. It
detects incompatibilities between core changes and the latest published plugin
releases. If it finds an issue, stop and coordinate with the user before tagging.

1. Build a candidate wheel from the release commit on `main` with the target version.
   hatch-vcs reads `SETUPTOOLS_SCM_PRETEND_VERSION`, so no tag is needed:

   ```sh
   SETUPTOOLS_SCM_PRETEND_VERSION=X.Y.Z uv build --wheel --out-dir /tmp/pytask-X.Y.Z-wheel
   ```

   On PowerShell:

   ```powershell
   $env:SETUPTOOLS_SCM_PRETEND_VERSION = "X.Y.Z"
   uv build --wheel --out-dir "$env:TEMP\pytask-X.Y.Z-wheel"
   Remove-Item Env:SETUPTOOLS_SCM_PRETEND_VERSION
   ```

   Confirm the wheel is named `pytask-X.Y.Z-py3-none-any.whl`.

2. Test the latest released versions of the pytask-dev plugins with published
   releases: `pytask-julia`, `pytask-latex`, `pytask-parallel`, `pytask-r`,
   `pytask-stata`, and `pytask-vscode`. Include any newer pytask-dev plugin that has
   a published release. For each plugin, check out its latest release tag in a
   temporary directory and run its tests:

   ```sh
   plugin=pytask-parallel
   tag=$(git ls-remote --tags --refs --sort=-version:refname \
     "https://github.com/pytask-dev/$plugin.git" | head -n 1 | sed 's#.*refs/tags/##')
   git clone --depth 1 --branch "$tag" \
     "https://github.com/pytask-dev/$plugin.git" "/tmp/pytask-plugin-check/$plugin"
   cd "/tmp/pytask-plugin-check/$plugin"

   uv sync --group test --no-install-package pytask
   uv pip install --python .venv --force-reinstall \
     /tmp/pytask-X.Y.Z-wheel/pytask-X.Y.Z-py3-none-any.whl
   uv run --no-sync --group test pytest
   ```

   Use the plugin's own CI invocation when it needs more dependency groups or a
   different test command: check its `justfile` and `.github/workflows/main.yml`, and
   pass the same groups to both `uv sync` and `uv run --no-sync`. For example,
   `pytask-stata` tests with `--group test --group test-mock-stata`. Tests that require
   external runtimes (R, Julia, LaTeX, Stata) may fail or skip when the tool is not
   installed locally; distinguish missing tools from compatibility failures and report
   the gap instead of treating it as a pass.

3. Record a short result for every plugin and release tag
   (`plugin`, `tag`, `passed`/`failed`). If any plugin fails, report the plugin, its
   version, the failing tests, and relevant output to the user, and wait for
   instructions before tagging. Do not edit plugin repositories or release plugins
   from this skill.

## 3. Tag and publish

1. Update `main` and verify the release commit is the merged release pull request:
   `git switch main && git pull --ff-only && git log --oneline -n 3`.
2. Create and push the annotated tag from `main`:

   ```sh
   git tag vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

   Only push the tag after the release commit is on `main` and CI is green. Never
   force-push or move a tag once the publish workflow has been triggered.

## 4. Verify publication and fill release notes

1. Watch the publish workflow:
   `gh run list --workflow publish-to-pypi.yml --limit 5` and
   `gh run watch <run-id>`. It should pass build, `publish-to-pypi`, and
   `github-release` jobs.
2. Confirm the version appears on PyPI and that conda-forge has created or updated
   its recipe (`conda-forge/pytask-feedstock`). Do not wait synchronously for
   conda-forge; report the status if the bot has not run yet.
3. The workflow creates the GitHub release with empty notes. Edit it to summarize
   the release from the changelog section, in the style of previous releases:
   highlights grouped under a short heading (for example `## What's Changed`),
   migration or breaking-change notes when present, and links to the full changelog
   and comparison:

   ```sh
   gh release view vX.Y.Z --repo pytask-dev/pytask
   gh release edit vX.Y.Z --repo pytask-dev/pytask --notes-file release-notes.md
   ```

   Links:
   `https://github.com/pytask-dev/pytask/blob/vX.Y.Z/CHANGELOG.md` and
   `https://github.com/pytask-dev/pytask/compare/v<previous>...vX.Y.Z`.
4. Confirm the Sigstore signatures and `.whl`/`.tar.gz` artifacts are attached to
   the GitHub release, and that the Read the Docs build for the tag succeeds.
5. Do not add the next `## <next-version> - Unreleased` heading unless requested or
   together with the first change of that cycle.

## Failure handling

Any failure at any point in the release process (checks, plugin compatibility tests,
the publish workflow, PyPI/conda-forge/GitHub release, or docs build) must be
reported to the user with the failing step, relevant output, and affected version.
Stop and coordinate with the user before retrying, deleting or moving a tag, or
publishing anything else.

- Failure before the tag is pushed: report it, then fix through a pull request if the
  user agrees.
- Failure after the tag is pushed but before PyPI accepts the upload: inspect the
  workflow logs and report to the user. Only delete and re-push the tag when nothing
  was published and the user explicitly confirms.
- Failure after PyPI published the version: never reuse the version. Coordinate with
  the user on preparing the next patch release and repairing the GitHub release,
  signatures, or conda-forge status.

## Guardrails

- Never run destructive git operations (`git tag -d`, `git push --force`, history
  rewrites) without explicit user confirmation.
- Do not commit directly to `main`, skip `just check`, or tag from a non-`main`
  branch or dirty worktree.
- Keep release PRs scoped to `CHANGELOG.md`, terminal snapshot versions, and
  release-note changes; leave unrelated code and generated files alone.
