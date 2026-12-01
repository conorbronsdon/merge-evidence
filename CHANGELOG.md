# Changelog

All notable changes to merge-evidence are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and the project uses
[semantic versioning](https://semver.org/).

## Unreleased

### Fixed

- A profile `environment` can no longer set the Git repository selectors,
  `GIT_CONFIG_*`, the `uv` project variables or `MERGE_EVIDENCE_PYTHON`. Setting
  one put back what the launcher removes before its own Git checks. The check
  ignores letter case, because Windows environment names do.
- The launcher's own Git checks no longer see the profile `environment` at all.
  A profile that set `HOME` or `XDG_CONFIG_HOME` could point them at a Git
  config inside the checkout and hide untracked files from the clean-tree check.
- A profile step may not be named `whitespace`, the name of the step the
  launcher adds, so a receipt never has two steps by that name.
- A tracked path that is not valid UTF-8 no longer leaves the receipt at
  `running`.
- A profile with no `sources` key, or a `python_handoff` that is not true or
  false, is refused with a plain reason.

## [0.1.0] - 2026-11-30

### Added

- Run a profile's steps against one checkout and write `receipt.json` with the
  head and base commits, each command, each log's SHA-256 and the state of the
  checkout afterwards.
- Refusals before any step runs: wrong origin, dirty tree, hidden index
  entries, a base that is not an ancestor, missing required paths, blocked
  paths, and a selected Python that is missing or will not start.
- `invalidated` status when the checkout changes during a run that otherwise passed.
- `--python` selection, with an optional handoff variable for shell
  entrypoints that look up Python themselves.
- Advisory `budget_seconds` per profile.
- `--manifest`, `--list`, `--base`, `--output` and `--timeout`.
