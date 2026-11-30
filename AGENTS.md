# merge-evidence: agent instructions

One file, `merge_evidence.py`, standard library only. Tests live in `tests/test_merge_evidence.py` and run the real launcher against Git repositories built in a temp directory.

## Rules, and what checks them

- **No third-party imports.** Unenforced. Read the import block before adding one.
- **The launcher never changes the checkout.** No pull, reset, stash or clean. Covered by `test_moving_input_invalidates_success_and_preserves_edit` and the default-output tests, which assert a clean `git status` afterwards.
- **Every new guard needs a test that fails without it.** When you add or change a refusal, remove it once and confirm a test goes red. Known gaps today: no test fails if the `UV_*` and `GIT_CONFIG_*` scrubbing or the `--end-of-options` argument on the base lookup is removed, and the test that the selected Python is not run early covers the origin, clean-tree and hidden-index checks only.
- **Raw Git errors and remote URLs stay out of the receipt.** `run()` records fixed text or the exception type name. Covered by `test_secrets_in_remote_are_not_copied_into_receipt` (passing run) and `test_secrets_in_remote_stay_out_of_a_refusal` (refused run).
- **`--python` is never substituted.** A missing or unrunnable interpreter is refused. Covered by `test_missing_selected_python_is_refused_not_substituted` and `test_unrunnable_selected_python_is_refused`.
- **The selected Python is not executed before the checkout is verified.** Covered by `test_selected_python_is_not_run_before_the_checkout_is_verified`.

## Before you finish

Run `python -m unittest discover -s tests`. It takes a minute or two. Four tests skip on Windows. Two of them are the process-group tests, so a Windows pass does not cover that guard.

## Data in this repo

`merge-evidence.example.json` and the test fixtures use `example-org` repositories. Do not add real repository names, people or local paths to examples, tests or the README.
