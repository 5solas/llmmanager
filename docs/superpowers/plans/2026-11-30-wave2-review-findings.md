# Wave 2: Cross-review findings on the Claude-built modules

Reported by reviewers of a different model family (agy / Gemini 4 Neon) who reproduced each one.
The module owner confirms each finding against the code before fixing it.

## W1-01 proc

1. [should-fix] `llmmanager/proc.py` (around line 134): `Path(cwd).is_dir()` runs outside the try/except. On Python 3.9-3.11 `Path.is_dir()` raises `PermissionError` (inaccessible parent folder) or `ValueError` (NUL byte in `cwd`) instead of returning False, so `proc.run` raises instead of returning `ProcResult(returncode=None, error=...)`.

## W1-05 checks

No confirmed defect.

## W1-07 review

1. [should-fix] `llmmanager/review.py` (around lines 76-80): when both attempts are malformed and `result.raw_stdout` is empty while `result.text` is non-empty, iterating `(result.text, result.raw_stdout)` overwrites the verdict with the one parsed from `""`, so `ask_verdict` returns `Verdict(raw="")` and the agent's text is lost.
2. [should-fix] `llmmanager/review.py` (around line 73): on engine failure, `raw = result.text or result.raw_stdout` keeps a whitespace-only `result.text` (`"   "`) instead of falling back to `raw_stdout`.

## W1-10 single strategy

1. [should-fix] `llmmanager/strategies/single.py` (around line 146): `_engine_failure` computes `(run.text or run.raw_stdout, run.raw_stderr)` before stripping. A whitespace-only `run.text` is truthy and is then dropped, so `raw_stdout` never reaches the retry feedback (example: the feedback said `agent exited with code 137` without the `OOM killed` line that was in stdout).

## W1-12 refine strategy

1. [must-fix] `llmmanager/strategies/refine.py`: the `_FORMAT_ECHO` check wrongly rejects a valid `VERDICT: PASS` that has no `REASONS:` block, and injects the placeholder `<one reason per line>` as a reason on FAIL when the engine's extracted text contains the echoed brief (the format example from `brief.REVIEW_FORMAT`).

## W1-13 vote strategy

1. [should-fix] `llmmanager/strategies/vote.py`: after a `KeyboardInterrupt`, the thread pool still runs every queued sample before the interrupt takes effect. Queued work must be cancelled.

## W1-14 panel strategy

1. [must-fix] `llmmanager/strategies/panel.py`: a lens reviewer that timed out or exited non-zero still counts as PASS when its output contains `VERDICT: PASS`. An engine result with `ok == False` must be a FAIL for that lens, with the reason (timed out / exit code / error).
2. [must-fix] `llmmanager/strategies/panel.py`: the same `_FORMAT_ECHO` problem as refine (valid PASS without `REASONS:` rejected; placeholder reason injected when the brief is echoed).

## W1-15 compete strategy

1. [must-fix] `llmmanager/strategies/compete.py` (around lines 143-183, 213-236): when the agent cannot start (`EngineResult.ok == False` with `error` set, for example `opencode` not installed) and the task's checks already pass on the untouched checkout with no criteria, every candidate gets `checks_ok=True`, the judge also fails to run, the first candidate is chosen, the patch is empty, and the task is reported `STATUS_PASSED` although no work happened. A candidate whose agent could not start is failed; a candidate with nothing changed is not a winner.
2. [must-fix] `llmmanager/strategies/compete.py`: `WINNER` parsing short-circuits on the echoed `compare.md` (it reads the format example instead of the judge's answer), and a judge run with `ok == False` is not treated as a failed judgment.
3. [should-fix] `llmmanager/strategies/compete.py`: after a `KeyboardInterrupt`, queued candidates still run.
4. [should-fix] `llmmanager/strategies/compete.py`: worker calls omit `variant="think"` for toggle models (see decision D4), and `assets.fill` fills `{{task}}` before `{{candidates}}`, so a task text containing `{{candidates}}` is substituted.

Integration check that passed: the real `GitWorkspace` handled the compete and panel call sequences (Korean and spaced paths, CRLF, binary and deleted files, a work folder below the repository root) without losing candidate work.

## Echoed prompts (applies to review, refine, vote, panel, compete)

Engine text extraction can return the brief itself next to the answer (the agent reads the brief file and the tool output is part of the stream). The brief contains the format example (`VERDICT: PASS`, `VERDICT: FAIL`, `ANSWER: <short answer>`, `WINNER: <letter>`, `<one reason per line>`). Every parser of agent output must therefore:

- take the LAST marker in the text;
- ignore a marker whose value is a placeholder in angle brackets;
- never report a placeholder line as a reason.

`llmmanager/verdict.py` is updated by the coordinator to do this centrally (`parse_verdict` drops placeholder reasons; `parse_marker` skips placeholder values). Strategy modules remove their own `_FORMAT_ECHO` workarounds and rely on it.

## W1-16 render: OpenCode

1. [must-fix] `tests/test_render_opencode.py` (around line 418): a test builds a site with an unusual `provider_id`, which `site.py` now rejects (decision D6). Remove that test and the quoting code it covered.

## W1-17 render: Hermes

1. [must-fix] `tests/test_render_hermes.py` (around lines 353-422): six tests use provider ids with dots or other special characters, which `site.py` now rejects (decision D6). Remove those tests and the escaping code they covered.
2. [should-fix] `llmmanager/render/hermes.py`: `Artifact.note` and `HermesSetting.note` are English but are printed in the Korean INSTALL.md (decision D7: notes are Korean, and only for things to verify on site).

## W1-18 render: OmO Native

1. [should-fix] `llmmanager/render/omo.py` (around line 32): the header comment tells the user to run `render` to update `~/.omo/omo.jsonc`; the command that updates installed files is `install`.

## W1-19 shared skills, W1-20 render orchestration

No confirmed defect. Integration check that passed: real `render_all` -> install -> second install -> upgrade -> restore was idempotent and restored byte for byte, including Korean and spaced paths; every emitted key matched the verified lists.

## W1-03 taskfile

1. [must-fix] `llmmanager/taskfile.py` (around lines 124-166): `_split_body()` toggles "inside a code fence" on any line starting with ``` or `~~~`, without matching the fence character and length and without handling a fence opened and closed on one line. Confirmed: a single-line "```pytest -q```" in Checks swallows the following "## Criteria" section into the checks; "~~~" inside a "```" fence, or "```" inside a "````" fence, closes the fence early, so text in Context that looks like "## Checks" followed by a command becomes a real check command. A fence closes only on a line with the same character and at least the same length; a line that opens and closes a fence is not a fence.

## W1-04 queue, W1-22 planner

No confirmed defect.

## W1-09 runstate and report

1. [should-fix] `llmmanager/runstate.py` (around lines 59-85): `load_state()` and `read_results()` only catch `FileNotFoundError`; an unreadable file, or a folder at that path, leaks `PermissionError` / `IsADirectoryError`. Raise `LlmManagerError` with a one-line message. A line of `results.jsonl` that is not valid JSON (a run killed mid-write) is skipped, not fatal.
2. [should-fix] `llmmanager/report.py` (around lines 57-59): `_failure_lines()` calls `.strip()` on `attempts[-1].get("failure", "")` and crashes with `AttributeError` when the JSON has `"failure": null`. Treat null and missing fields as empty everywhere in the report.

## W1-11 runner

1. [must-fix] `llmmanager/runner.py` (around lines 203-212): an exception from `queue.move()` (for example the task file was deleted while the task ran) aborts `run_queue` before the result is appended and recorded and before the state is saved as finished. The result of an already settled and committed task is lost and `state.json` stays `running`. Record the result first; a failed move is logged and noted in the result's `reason`/`extra`, and the run continues.

## W1-23 preflight and feedback

1. [must-fix] `llmmanager/feedback.py` (around lines 222-231): `run_id` is joined to `runs_root` without validation; `""`, `"."`, `".."` and `"../dir"` pass the folder check and read outside the runs folder. Reject anything that is not a plain run folder name with `LlmManagerError`.
2. [must-fix] `llmmanager/preflight.py` (around lines 11, 31-41): the fingerprint regular expression has no trailing boundary and the check is "site fingerprint appears among all matches". Confirmed false positives: `// llmmanager-fingerprint: <fp>xyz`, and a config whose header carries a different fingerprint while an old comment further down carries the current one. Use exactly the first marker in the file and compare the whole token.
3. [should-fix] `llmmanager/feedback.py`: failed-task logs are searched only under `tasks/<id>/attempt-<n>/`; logs written by compete (`cand-<L>/`) and vote (`sample-<i>/`) are missed. See decision D10: walk the task folder.
4. [should-fix] `llmmanager/feedback.py` (around lines 54, 90-91): `redact()` replaces the home path without a path boundary (`.../kimberly/file.py` becomes `~berly\file.py` when home is `.../kim`), and the URL pattern eats trailing punctuation on URLs without a path (`(http://other.corp:8000), retrying` becomes `(http://<host> retrying`).
