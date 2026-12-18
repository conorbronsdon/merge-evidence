<h1 align="center">merge-evidence</h1>

<p align="center"><strong>Run your checks on one exact commit and keep a receipt that says so.</strong></p>

<p align="center">
  <a href="https://github.com/conorbronsdon/merge-evidence/stargazers"><img src="https://img.shields.io/github/stars/conorbronsdon/merge-evidence?style=social" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="License: MIT"></a>
  <a href="https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=merge-evidence"><img src="https://img.shields.io/badge/Podcast-Chain_of_Thought-purple?style=flat-square" alt="Podcast: Chain of Thought"></a>
  <a href="https://x.com/ConorBronsdon"><img src="https://img.shields.io/badge/X-@ConorBronsdon-black?style=flat-square" alt="X: @ConorBronsdon"></a>
</p>

<p align="center">
  <img src="docs/demo.gif" width="820"
       alt="Terminal demo: merge-evidence runs a repository's checks on a clean checkout, reports passed, and the receipt shows the head commit and inputs_changed false. After one uncommitted edit, the same command reports setup_failed because the checkout must be clean." />
</p>

A single-file Python launcher for local CI. You describe each repository's checks once in a manifest. `merge-evidence` refuses a checkout it cannot vouch for, runs the checks, and writes a `receipt.json` bound to the commit it tested. Standard library only.

## The problem

Coding agents open far more pull requests than a person does, and hosted CI bills by the run. Moving checks to your own machine fixes the bill and creates a new problem: "tests pass locally" stops meaning anything. Which commit? Was the tree clean? Did the run use the virtual environment you think it did? Did a check edit a file while it ran?

`merge-evidence` makes a local run answer those questions in writing. A receipt names the head and base commits, every command, the SHA-256 of each log, and the state of the checkout afterwards. Paste it into the pull request, and a reviewer can tell what was tested without trusting the summary.

## Quickstart

Python 3.10 or newer and Git. Nothing to install.

```bash
git clone https://github.com/conorbronsdon/merge-evidence
cd merge-evidence
cp merge-evidence.example.json merge-evidence.json
python merge_evidence.py --list
```

On macOS and Linux the command may be `python3`.

The example profiles point at repositories that do not exist, so edit `merge-evidence.json` before the first real run: set `origin` to your GitHub `owner/name`, `branch` to its default branch, `sources` to files that exist in it, and `steps` to the commands your project already uses. In the checkout you want to validate, add `/.tmp/` to `.gitignore` and commit it, because receipts are written there by default. Then:

```bash
python merge_evidence.py --repo web-app --root /path/to/clean/checkout
```

The run prints each step and ends with one line. The first step, `whitespace`, is added by the launcher: it runs `git diff --check` between the base and the head, and fails on trailing whitespace or conflict markers in the change.

```
RUN web-app: whitespace
RUN web-app: build
RUN web-app: tests
web-app: passed; receipt=/path/to/clean/checkout/.tmp/merge-evidence/20260120T101500Z-6bd49f87/receipt.json
```

A refused or failed run says why on that last line:

```
web-app: setup_failed (checkout must be clean, including untracked files); receipt=...
web-app: failed (step tests: exited 1); receipt=...
```

Some refusals that come from Git itself, such as a base ref that does not exist, report only the error type. Raw Git output is kept out of the receipt because it can carry credentials from a remote URL.

Exit code 0 means every step passed and the checkout did not change. A run that did not pass exits 1, or 130 when interrupted. A bad command line exits 2.

Keep the launcher and its manifest outside the repositories they validate. A change under review should not be able to rewrite its own gate.

## The manifest

`merge-evidence.json` sits beside the script (or pass `--manifest PATH`). Each key is a profile:

```json
{
  "web-app": {
    "origin": "example-org/web-app",
    "branch": "main",
    "budget_seconds": 180,
    "sources": ["package.json", "package-lock.json"],
    "environment": {"CI": "1"},
    "steps": [
      ["build", "{npm}", "run", "build"],
      ["tests", "{npm}", "test"]
    ]
  }
}
```

| Field | Meaning |
|---|---|
| `origin` | Required. The GitHub `owner/name` the checkout's `origin` remote must point at |
| `branch` | Required. The default base is `origin/<branch>`; override with `--base` |
| `sources` | Required; the list may be empty. Files that define the checks. The receipt records each one's blob ID at the tested commit |
| `steps` | Required. Each step is a name followed by a command. The first failure stops the run |
| `environment` | Variables set for every step. It may not set the Git repository selectors (`GIT_DIR`, `GIT_INDEX_FILE` and the rest), `GIT_CONFIG_*`, the two `uv` project variables or `MERGE_EVIDENCE_PYTHON`, in any letter case. The launcher puts the selected Python's directory at the front of `PATH` after applying it |
| `required_paths` | Paths that must exist first, such as an installed virtual environment. An untracked path here has to be ignored by Git, or the clean-tree check refuses the checkout first |
| `absent` | Paths that must not exist, such as a handoff note that should never merge |
| `budget_seconds` | Advisory time budget for the steps. Going over prints a warning and never fails the run |
| `python_handoff`, `python_identity_marker` | See "Selected Python" below |

Step arguments can use `{root}`, `{output}`, `{head}` and `{base}`. A step's program can be `{python}`, `{bash}`, `{node}`, `{npm}` or `{uv}`, which resolve to real executables. Because arguments go through Python string formatting, write a literal brace as `{{` or `}}`.

## What it refuses

Before any step runs, the launcher stops with `setup_failed` when:

- `--root` is not the top of a Git checkout
- the `origin` remote is not the profile's repository
- the working tree is dirty, including untracked files
- any path is marked assume-unchanged or skip-worktree, which would hide an edit from `git status`
- the base commit is not an ancestor of the head
- a `required_paths` entry is missing or an `absent` entry exists
- the Python passed to `--python` is missing or will not start
- a step's program is named `python`, `python3` or `py`, with or without a directory in front. Use `{python}`. Only the program is checked; a `python3` typed inside a shell command or passed to `{uv}` is not seen
- a `sources` file does not exist at the head commit
- the profile is malformed: no steps, a step that is not a list of strings, a step name with characters other than letters, digits, `.`, `_` and `-`, an `environment` value that is not a string, or a step argument with an unknown `{placeholder}`

It never pulls, resets, stashes or cleans. It reads the base ref as it is locally, so fetch first.

## What makes a pass count

A run is recorded as `passed` only when all of these hold:

- every step exited 0 inside the timeout
- on POSIX, nothing in a step's process group was still running when the step ended
- afterwards the head is the same commit, the tree is still clean and no index entry is hidden

If the checkout changed during a run that otherwise passed, the status becomes `invalidated`. A run that failed for another reason keeps that status, with `inputs_changed` recorded in the receipt. Nothing is reverted.

Other statuses are `failed`, `timeout`, `interrupted`, `setup_failed` and `error`. A partial run still leaves a receipt, with the steps that never started listed under `not_run`.

## Selected Python

`--python` names the interpreter the checks must use (default: the one running the launcher). Its directory goes first on the child `PATH`, and `{python}` expands to its absolute path. That covers steps you launch directly.

A shell entrypoint that looks up `python3` itself can still pick a different interpreter. A Windows virtual environment has no `python3`, so the lookup falls through to whatever is next on `PATH`. For that case, set `"python_handoff": true` and a `python_identity_marker` in the profile. The launcher then exports `MERGE_EVIDENCE_PYTHON`, and your entrypoint must run that path and print one line: the marker followed by `{"executable": ..., "prefix": ...}` as JSON. If the entrypoint prints no identity, or prints a different prefix, the run is `invalidated`.

## The receipt

Trimmed, with paths shortened:

```json
{
  "schema_version": 1,
  "repository": "web-app",
  "status": "passed",
  "head": "c162d71bb4dfae34ffec4767fdd30c19912bb366",
  "base": "9d0c3f2a51d6b9e0c8f4a7b1e2d3c4b5a6978877",
  "base_ref": "origin/main",
  "steps": [
    {
      "name": "tests",
      "command": ["/usr/bin/npm", "test"],
      "log": "02-tests.log",
      "status": "passed",
      "exit_code": 0,
      "seconds": 41.2,
      "log_sha256": "d1d03e9836879931acd781d5d47747f0e9c6abd6c1943afa0502181647c35a37"
    }
  ],
  "not_run": [],
  "source_blobs": {"package.json": "7194d43a45b647f6f547ab7eb8eb75f8673fe1e8"},
  "launcher_sha256": "...",
  "launcher_manifest_sha256": "...",
  "head_after": "c162d71bb4dfae34ffec4767fdd30c19912bb366",
  "status_after": "",
  "inputs_changed": false
}
```

By default the receipt and logs go to `<root>/.tmp/merge-evidence/<timestamp>-<id>/`. That path must be ignored by Git (add `/.tmp/` to `.gitignore`), or the launcher refuses to write there. Pass `--output DIR` to put them elsewhere.

Receipts and logs contain local paths and whatever your checks print. Read them before you share them.

## Limits

- **GitHub remotes only.** The origin check understands `https://github.com/...` and `git@github.com:...` URLs, and ignores case.
- **The profile's `environment` reaches the steps only.** The launcher's own Git checks, the `whitespace` step included, run with your environment after the removals below, and never see the profile's values, so a profile cannot point them at another config through `HOME` or `XDG_CONFIG_HOME`.
- **Steps inherit your environment, with a few changes.** Git's repository selectors, `GIT_CONFIG_*`, and two `uv` project variables are removed, and the profile's steps do not see an inherited `MERGE_EVIDENCE_PYTHON`. `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8` are set, so on Windows a suite can behave differently here than when you run it by hand. Tokens and keys in your shell reach every step.
- **A step can hide its own changes.** Steps run as you, inside the checkout. A step that adds a pattern to `.git/info/exclude` and then writes a matching file leaves a tree the after-check reads as clean.
- **Ignored files are invisible.** The clean-tree check uses `git status`, which does not report ignored files. A stale build directory or an ignored `.env` can change a result while the receipt says the tree was clean.
- **A receipt is a record, not a signature.** Anyone who can run the launcher can write a receipt by hand. It makes an honest run easy to verify. It does not stop a dishonest one.
- **It reports what the steps report.** A step that skips half its tests and exits 0 is recorded as passed. Read the log.
- **Windows cannot check for leftover child processes.** The receipt says `"descendants": "unavailable"` there.
- **Detached processes are not seen.** On POSIX the launcher waits for the step's own process group. A step that starts work in a new session (`setsid`, `start_new_session`) can exit 0 while that work is still running, and the receipt will say `"descendants": "none"`.
- **No batching.** One run covers one head commit.

## Development

```bash
python -m unittest discover -s tests
```

The tests build real Git repositories in a temp directory and run real child processes, so they take a minute or two. Four skip on Windows: the two process-group tests, and two that need a POSIX execute bit or a symlinked virtual environment.

The demo GIF is recorded from `demo.tape` with [vhs](https://github.com/charmbracelet/vhs). `demo/setup.sh` builds the checkout and manifest it uses.

---

## Disclaimer

*This is an independent personal project, not affiliated with, sponsored by, or endorsed by any company. All views expressed are my own.*

## More from me

- [avoid-ai-writing](https://github.com/conorbronsdon/avoid-ai-writing): a skill that audits and rewrites text to remove AI writing patterns.
- [What I'm building](https://conorbronsdon.com/builds/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=merge-evidence): agent skills, MCP servers and creator tools.
- [Chain of Thought](https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=merge-evidence): conversations with the people shipping AI systems.

## License

MIT. See [LICENSE](LICENSE).

## About

Built by [Conor Bronsdon](https://conorbronsdon.com/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=merge-evidence), host of [Chain of Thought](https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=merge-evidence). More projects on [GitHub](https://github.com/conorbronsdon). Find me on [X](https://x.com/ConorBronsdon) and [LinkedIn](https://www.linkedin.com/in/conorbronsdon/).
