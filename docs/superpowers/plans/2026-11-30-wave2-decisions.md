# Wave 2 Coordinator Decisions

Wave 1 built every module alone against the contracts. Putting them together showed gaps between
modules. These decisions settle them. They override the Wave 1 plan text where the two differ.
`llmmanager/contracts.py` and `llmmanager/site.py` already reflect them.

Global Constraints of `2026-11-30-llmmanager-parallel-build.md` still apply to everyone.

## D1. Git workspaces act on the whole repository

- `GitWorkspaceProtocol` gained `toplevel()`, `head_commit()`, `ensure_excluded(paths)` and `save_patch(dest, base=None)`. Read the docstrings in `contracts.py`.
- **gitsafe**: every git command runs at the repository root (`toplevel()`), whatever sub-folder the workspace was created from. `apply_patch` applies at the root. `save_patch` paths are relative to the root. With `base`, the patch holds everything that differs from that commit: commits made since, uncommitted changes and untracked files. `ensure_excluded` appends repository-relative entries (folders with a trailing `/`) to `.git/info/exclude` when they are missing, creating the file if needed, and ignores paths outside the work tree.
- **runner**: one workspace per `toplevel()`, not per work folder. Two tasks whose work folders are in the same repository share one workspace and one run branch; `finish_run()` is called once per repository.
- **compete**: record `base = worktree_git.head_commit()` right after `add_worktree`, and save each candidate patch with `save_patch(path, base=base)`, so work a candidate committed is not lost. Apply the winner through the main workspace's `apply_patch` (it applies at the root). Remove the hand-written repository-root lookup; use `toplevel()`. A candidate works in the same sub-folder of its worktree as the task's work folder is inside the repository.

## D2. Queue and run folders never dirty a work repository

- The `run` command and the strategy commands call `git.ensure_excluded([queue_dir, runs_dir])` on every repository they touch, before the clean check. Because excluded paths are ignored, they do not make the tree dirty, are not committed by `commit_all`, are not removed by `discard_changes`, and are not in patches.
- **runner**: with D2 in place, moving a task file in the queue no longer needs its own commit. Remove the extra `commit_all("... moved to done|failed")` calls.

## D3. Interrupted and failed tasks

- **runner**: when a task is interrupted or its rollback fails, save what can be saved (`interrupted.patch`), try `discard_changes()`, and always `finish_run()`. If `discard_changes()` itself fails, stay on the run branch (do not check out the original branch with someone else's changes in the tree) and say so in the log and the state file.
- **single**: an attempt whose agent process failed still passes when a gate (checks or review) actually ran and passed. It never passes when the agent could not start, or when the task had nothing to check and nothing to review.

## D4. One way to pick models and variants in every strategy

- Worker calls use `variant="think"` when that model's `thinking` is `"toggle"`, otherwise `""`. Reviewer, critic, judge, voter and panel calls use `variant=""`.
- The model that reviews work is always `site.role_model("review", worked_by=<model that did the work>)`. Do not call `site.opposite()` directly for that.
- `Task.options` values may be `str` or `int` (CLI flags set ints). Strategies convert with `int(...)`; `taskfile.validate_task` is the single place that rejects bad values.
- Strategy result file locations go into `TaskResult.extra` under these keys, as absolute path strings: `comparison_file` (compete), `answer_file` (vote), `panel_file` (panel), `critique_files` (refine: a list). Existing keys keep their meaning (`answer` is still the answer text of vote).
- An engine result with `ok == False` never counts as a positive judgment: a reviewer, critic, lens, voter or judge whose process failed or timed out is a FAIL / invalid sample / failed judgment, with the reason (timed out, exit code, or error text).
- A worker whose agent could not start (`EngineResult.error` set) fails that attempt or candidate, whatever the checks say.
- Thread pools stop on `KeyboardInterrupt`: cancel queued work (`executor.shutdown(wait=False, cancel_futures=True)` is Python 3.9+) and re-raise.
- Parsing agent output: use `llmmanager.verdict.parse_verdict` / `parse_marker`, which now skip echoed format examples and placeholder values. Remove module-local workarounds for echoed formats.
- Sample, candidate and round folders: `sample-1..N`, `cand-A..`, `attempt-1..N` (1-based).

## D5. Records and reports

- `TaskResult.workdir` exists. **runner** sets it to the work folder (absolute path string). **report** lists, per repository, the run branch to merge.
- Counts everywhere (report, status, feedback, the state file) use the LAST result line per task id, so a resumed run is not counted twice.
- Runs started by the strategy commands live under `<runs_dir>/adhoc/<run id>/`. `runstate.list_runs` and `latest_run` look only at the direct children of the runs root that are run folders, and skip `adhoc`. `new_run_id` stays second-resolution; a caller that finds the folder already existing appends `-2`, `-3`, ...
- `CheckReport.summary()` now keeps every header line and the first line of each failing detail, and cuts only the output below it. **checks**: update the tests that pinned the old truncation.

## D6. Site file

- `provider_id` may only contain letters, digits, `-` and `_` (validated in `site.py`). **render hermes / render opencode**: remove the code and tests that escape or quote unusual provider ids; that input can no longer occur.

## D7. Generated configuration

- `Artifact.note` and `HermesSetting.note` are written in **Korean** (they are printed in the Korean INSTALL.md). Empty note = fully verified. A note is only for something the user must verify or do on site; general advice does not go in `note`.
- **installdoc**: print each distinct note once, with the list of files it applies to.
- **render opencode**: also emit the verified key `"skills": [<skills_dir>]` so a non-default `skills_dir` is still discovered.
- **render hermes**: timeouts and toolset reduction are NOT emitted (toolset names and the timeout keys for the main model are not verified). Mention both in `hermes/cron-examples.md` or a short `hermes/NOTES.md` DOC artifact as things to tune by hand (`hermes tools`).
- **render omo**: keep `model_profile` at the top level; its note says the placement must be confirmed with `omo doctor --models`.

## D8. Running external tools on Windows

- **proc**: with `shell=False`, resolve `cmd[0]` with `shutil.which` before starting, so tools installed as `.cmd`/`.bat` shims (`opencode`, `omo`, `hermes`, `npm`) are found on Windows. A name that does not resolve keeps the existing "command not found" result. An explicit path is used as given.

## D9. Python 3.9

- `Path.write_text(..., newline=...)` does not exist before Python 3.10. Use `open(path, "w", encoding="utf-8", newline="\n")` or `path.write_bytes(text.encode("utf-8"))`. The suite must pass under Python 3.9: `"C:\Users\kite7\scoop\persist\uv\python\versions\cpython-3.9-windows-x86_64-none\python.exe" -m unittest <your test modules>` (run it in addition to the default `python`).

## D10. Feedback bundle

- **feedback**: log tails of failed tasks can contain task content. Keep them out by default; include them only when the caller passes `include_logs=True` (the `feedback` command gets `--include-logs`). The Korean note at the top says what is and is not included. Find attempt logs by walking the task's folder for `checks.txt` / `stderr.log` instead of assuming one layout.
