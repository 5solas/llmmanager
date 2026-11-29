# Wave 2: cross-module notes from the fix pass

Each module owner wrote down what other modules or the wiring must know, and what was left open.
These are leads for the final integration pass, not confirmed defects.

## W1-01 proc (refixed)

### Notes for other modules

1. Arguments passed to a .cmd/.bat shim are re-read by cmd.exe. D8 makes this path reachable (before it, the shim was simply not found). Reproduced with a shim that echoes %1: the argument `a&ver` ran `ver` as a second command; `100%PATHEXT%` arrived as `100.COM`; `a^b` arrived as `ab`; `a" & echo INJECTED & "` ran the echo; `x|y` failed with exit 255. An argument with spaces and no quote or percent sign (`plain & echo X`, `two words`) arrived intact. engine.build_command puts the prompt text on argv through `{prompt}`, so with opencode/omo/hermes installed as npm shims, task text containing `"`, `%`, `&`, `|`, `^`, `<` or `>` can be mangled or executed as a command. File-reference prompt mode limits this to the brief path, which can still contain `%`, `&` or `^`. This needs a coordinator decision (for example: always file-reference or stdin for shim tools, or proc refusing unsafe arguments when the resolved file is .cmd/.bat); proc does not guard against it.
2. On Windows before Python 3.12, shutil.which looks in the process's current folder first and matches every PATHEXT extension, so a `git.cmd` or `npm.bat` in the folder llmmanager is started from now wins over the real tool on PATH. That is how cmd.exe itself behaves, but it is new for proc.run: CreateProcess alone only matched `<name>.exe` there.
3. A PATH passed in `env` now decides where the command is looked up on Windows too (it already did on POSIX). Previously Windows searched the parent process's PATH.
4. Relative PATH entries are resolved against the llmmanager process's current folder, not the command's `cwd`. On POSIX this differs from the earlier behaviour (execvp resolved them after the chdir).
5. ProcResult.argv is unchanged by D8: it holds the command as given, not the resolved shim path.
6. New error text for an unreadable work folder: 'cannot use working directory <cwd>: <reason>' (the 'working directory does not exist: <cwd>' text is unchanged). | For engine and wiring: with `engines.opencode.prompt_mode: "inline"` and opencode installed as a .cmd/.bat shim on Windows, a multi-line prompt no longer reaches the agent cut to its first line. `proc.run` now returns `returncode=None` with `error="cannot start opencode: argument N has a line break, which a .cmd/.bat file cannot receive"`, so `EngineResult.error` is set and the attempt fails as "agent could not start".

This is a decision I took where D8 was silent, and the coordinator should confirm it. Inline mode cannot work with a multi-line brief through a .cmd shim. Options on the engine side are to fall back to `file-reference` in that case, or to have site validation or preflight warn about inline mode on Windows. The default `file-reference` mode sends a one-line prompt and works, including brief paths that hold `%NAME%`, `^`, `&` or spaces.

Other things callers may notice:
- Batch files are started with `/d`, so cmd.exe AutoRun registry commands no longer run for them.
- An argument holding anything beyond ASCII letters, digits and `#$*+-./:?@\_` reaches the batch file in double quotes (for example `"--flag=value"`). The program behind `%*` receives the same value as before; a batch file comparing `%1` with such a text sees the quotes.
- `ProcResult.argv` is still the caller's list.
- No contract problem found; `contracts.py`, `site.py` and `verdict.py` were re-read and not edited.

### Left open

Not fixed, and outside D8 as written: arguments are not made safe for .cmd/.bat shims (see cross_module_notes). The POSIX branch of the new tests (a #!/bin/sh script instead of a .cmd shim) was written but could not be run here; only Windows was exercised, under Python 3.15.2 and 3.9.25. | The two locked folders the verifier left behind are still there: `C:\Users\kite7\AppData\Local\Temp\llmm-v3-m_zcmzsy\locked` and `C:\Users\kite7\AppData\Local\Temp\llmm-v3-sm1phwt6\locked`. Removing them needs an elevated prompt (`icacls <folder> /reset /T`, then delete the two `llmm-v3-*` folders).

Two limits of the shim fix remain. A command line longer than cmd.exe's 8191 characters still fails inside cmd.exe with returncode 1 (visible, not silent, and not new). A shim that itself turns on delayed expansion would still read `!NAME!` in an argument; npm shims do not.

### Findings the owner rejected

- Finding W1-01 #1, ValueError half (NUL byte in cwd makes Path.is_dir() raise on Python 3.9-3.11): not reproduced. Under Python 3.9.25 and 3.15.2, proc.run with cwd=Path('bad\0folder') and cwd='bad\0folder' already returned ProcResult(returncode=None, error='working directory does not exist: ...') before any change; Path.is_dir() has caught ValueError since 3.8. No code change for it. test_cwd_with_a_nul_byte_returns_error_without_raising is kept as a guard (it passed before the fix).

## W1-05 checks (verified)

### Notes for other modules

run_checks now returns a plain CheckReport, so everything below describes the contract summary in llmmanager/contracts.py (not edited by me). Callers in single, refine, panel and compete all call summary() with the default and none relies on a length bound, so nothing breaks, but the coordinator should know three things the removed override used to cover:

1. summary(max_chars) is not an upper bound on the length. Each failing item with a detail gets max(200, max_chars // n) characters of output, on top of the header and reason lines. One failing command with 4000+ chars of output gives a default summary of about 4050 chars.

2. The divisor counts failing items that have no output. With one missing deliverable ("missing") and one failing command with 3000 chars of output, the command output is cut to 2000 chars although the whole summary would fit in 4000. Unused budget from short outputs is not passed to long ones.

3. checks.py stores a failing detail as "<reason>\n...(truncated)...\n<last 4000 chars>". When the per-item budget falls between 4001 and 4017 the summary cut lands inside that mark and leaves a partial one ("...(truncated)...\nated)...\n..."). It cannot happen with the default max_chars=4000 (budget is at most 4000); it needs a caller that passes a larger max_chars.

No wiring change is needed: the signature of run_checks and the CheckItem detail format are unchanged.

### Left open

Nothing left open for this module. No static linter was run (pyflakes is not installed); the imports left in checks.py were checked by reading.

## W1-07 review (refixed)

### Notes for other modules

verdict.py gap (coordinator-owned, not edited): parse_verdict recognises the echoed format example only when the placeholder line is a plain bullet. When the brief is echoed with a per-line prefix ("00023| - <one reason per line>" as in line-numbered read-tool output, "> " quoting, "12: ", "12<TAB>"), _BULLET_RE does not match, the reasons list is empty, and the example's last line "VERDICT: FAIL" is returned as a well-formed FAIL with no reasons. In review this means: if the reviewer's reply has no verdict and such an echo is in result.text or raw_stdout, ask_verdict returns a FAIL with empty reasons and does not ask again (the removed local workaround produced a retry and then "review output had no VERDICT line"). It never becomes a PASS, but only because REVIEW_FORMAT ends with the FAIL example; reordering that format in brief.py would turn it into a false PASS. Refine and panel use the same parser and are probably affected the same way. A fix in verdict.py would be to tolerate a short line prefix before the bullet when looking for placeholder reasons.

Behaviour callers should know: Verdict.raw for a malformed or engine-failed review is now the agent's text when it is non-blank, otherwise raw_stdout (before, it could be "" or the raw stream even when text existed). A reply that literally copies "- <one reason per line>" above its VERDICT line now counts as no verdict and triggers the one retry.

Files: D:\work\llmmanager\llmmanager\review.py, D:\work\llmmanager\tests\test_review.py (D:\work\llmmanager\llmmanager\assets\prompts\review.md untouched). | verdict.py (coordinator-owned) still has the gap: parse_verdict only skips the echoed example when the placeholder line matches _BULLET_RE at the line start, so a line-prefixed echo ('00033| - <one reason per line>', '> - <...>', '12: - <...>') is taken as a real verdict. Any other caller that parses raw_stdout or text containing a read-tool echo of the brief (refine, panel, and parse_marker users with 'ANSWER: <short answer>' / 'WINNER: <letter>' behind a line prefix, since parse_marker anchors the marker at the line start with only whitespace allowed before it) is exposed the same way; I did not test those modules. Suggested central fix in verdict.py: in normalize() or at the top of parse_verdict, apply re.sub(r"^(?:(?![^\W\d_])[^\n])*?([-*•][ \t]+<[^<>\n]*>[*_`\"' \t\r.]*)$", r"\1", body, flags=re.MULTILINE), or let _reasons_before treat a line as a placeholder when it has a letter-free prefix followed by a placeholder bullet. Once verdict.py does this, review.py's _parse and _PREFIXED_EXAMPLE_RE can be deleted and ask_verdict can call parse_verdict directly again; the tests in tests/test_review.py will keep pinning the behaviour. review.py now imports normalize from llmmanager.verdict in addition to parse_verdict, and sets Verdict.raw to the unmodified engine output.

### Left open

Nothing in scope was left undone. One behaviour was lost by following D4 and is not fixable in my files: a prefixed echo of the brief is no longer recognised as an echo (see cross_module_notes). | The root cause in llmmanager/verdict.py was not fixed, because it is a shared file I may not edit. The fix is a pre-normalization step inside review.py. This departs from the letter of D4 ("Remove module-local workarounds for echoed formats"): review.py again holds a small echo-related helper, although the decision whether a verdict is an echoed example is still made only by parse_verdict. Not covered: a doubly JSON-escaped echo (tool output that is itself JSON inside a JSON event), where normalize leaves a trailing backslash on each line and neither verdict.py nor the new helper recognises the placeholder line; and an echo whose line prefix contains letters (for example grep output 'brief.md:33:- <one reason per line>').

## W1-10 single strategy (verified)

### Notes for other modules

1. single passes an engine-failed attempt only when the report from ctx.checker has at least one item or the task has criteria. It trusts ctx.checker to return one CheckItem per deliverable and check command; a checker that returns an empty report for a task that has checks would make an engine-failed attempt fail with only the engine message.
2. On a model switch single calls git.save_patch(task_dir/'attempt-<n-1>.patch') without base, then discard_changes(). That covers uncommitted and untracked work only. If a worker commits despite brief rule 6, that commit is neither in the patch nor removed by discard_changes. D1 gives compete a base commit for this case; no decision asks for it in single, so it was left as is.
3. single never calls ensure_excluded; it relies on the run command / runner doing so (D2) so that task_dir files (attempt-N.patch, checks.txt) are not removed by discard_changes when runs_dir is inside the repository.
4. The D3 rule that a failed reviewer process is never a positive judgment is enforced in the reviewer passed as ctx.reviewer (review module), not in single; single only reads Verdict.passed and Verdict.reasons.

### Left open

Nothing outstanding. Files changed: D:\work\llmmanager\llmmanager\strategies\single.py (2 lines) and D:\work\llmmanager\tests\test_strategy_single.py (3 tests added, 27 -> 30). No shared file was edited and no git command was run.

## W1-12 refine strategy (verified)

### Notes for other modules

1. refine no longer validates `rounds` itself. A non-numeric value gives STATUS_ERROR with Python's int() message, and `rounds` of 0 or less gives STATUS_ERROR with reason "list index out of range". The wiring must run `taskfile.validate_task` on the task after CLI flags (`refine --rounds N`) are merged into `Task.options`, before calling `execute`.
2. With `roles.review` pinned to the same alias as `roles.execute`, the critic is now the same model as the worker (consequence of D4's `role_model("review", worked_by=...)`).
3. `TaskResult.extra["critique_files"]` (list of absolute path strings) is always present for refine, and may be shorter than `extra["rounds_used"]`: a pass whose worker could not start writes no critique file.
4. When the worker agent cannot start, refine does not call `ctx.checker` or the critic for that pass, so there is no `attempt-<n>/checks.txt` for it; all remaining rounds are still tried (each fails immediately if the cause persists).

### Left open

Not fixed because it is outside the listed items: in `_critic_verdict`, `raw = ... critique.text or critique.raw_stdout` keeps a whitespace-only `text`, so when no verdict is found and `text` is only whitespace, critique-<n>.md says "(the critic produced no output)" although raw_stdout has content. Same pattern as finding W1-07 #2; it affects only the saved critique file, not the verdict. Also: the half of the finding about the placeholder being injected as a reason no longer reproduces against the updated verdict.py (the central parser already drops it); only the wrongly-rejected-verdict half reproduced, and that is what the fix addresses.

## W1-13 vote strategy (refixed)

### Notes for other modules

1. vote.execute no longer validates the samples option: a value that is not a positive integer now raises ValueError (int() or ThreadPoolExecutor) instead of returning STATUS_ERROR. The vote command and the runner must run taskfile.validate_task (including on a --samples flag value) before calling the strategy.
2. On an interrupt, execute re-raises KeyboardInterrupt without waiting for sessions that are already running (shutdown(wait=False), as D4 prescribes). Those read-only reviewer sessions finish in background threads, and Python joins them at interpreter exit, so the process can linger until they end or time out unless the caller kills the engine subprocesses.
3. The 0.2 s polling wait is an addition beyond the literal decision text. It was needed because, measured here on Windows under both Python 3.15 and 3.9, a main thread blocked in future.result() did not see the interrupt until the running session ended, by which time the worker had already started the next queued sample. Compete and panel use the same pool pattern and may have the same gap.
4. Sample log folders are now sample-1..N. llmm-vote/SKILL.md already says so, and report.py already reads extra['answer_file']. | No shared files edited and no contract change. The other pool-based strategies (compete, panel) may have the same submit-everything-up-front pattern; if they do, the same fix applies: the main thread submits the next item only after one finishes. I did not inspect them.

### Left open

Nothing in scope was left out. Two things are not covered by a test: (1) the interrupt test simulates Ctrl+C with _thread.interrupt_main(); a real console Ctrl+C was not exercised. (2) A KeyboardInterrupt raised inside a worker thread (not possible with the real engine, where the signal reaches only the main thread) surfaces only after all samples finish. | A session that is already running when Ctrl+C arrives still runs to its end, and the process cannot exit before it does (pool threads are joined at exit). The engine contract has no cancel call, so this cannot be fixed inside the vote module. There is also an unavoidable window of a few instructions: if Ctrl+C arrives just after the main thread has submitted a sample, that sample runs. Not tested with a real opencode child or a real console Ctrl+C; the tests use _thread.interrupt_main() and a fake engine.

## W1-14 panel strategy (refixed)

### Notes for other modules

For wiring (W2-01) and report code: (1) the panel report location is now TaskResult.extra["panel_file"] (absolute path string); the old key "panel_report" no longer exists. The key is absent when no panel ran (checks failed in every attempt, or the worker could not start). (2) review_only accepts "1" or the integer 1; any value int() cannot convert gives STATUS_ERROR, so taskfile.validate_task must stay the gate for bad values. (3) Lens failure reasons in panel.md and in the worker feedback now read "[<lens>] The reviewer timed out." / "exited with code N." / "could not run: ...". (4) If the coordinator wants the panel's lens models chosen through site.role_model("review", worked_by=...) rather than alternating strong / fast, that is a behavior change to the W1-14 plan and needs a decision; review-only mode has no worked_by model. Files touched: D:\work\llmmanager\llmmanager\strategies\panel.py and D:\work\llmmanager\tests\test_strategy_panel.py. D:\work\llmmanager\llmmanager\assets\prompts\panel.md is unchanged. | No shared file was edited and no public signature changed (execute and run_panel are unchanged). One visible behaviour change: for the panel strategy AttemptRecord.engine_ok is now False whenever EngineResult.error is set, even if ok is True, which matches single.py. The verifier described the same uninterruptible-wait problem as specific to Python 3.9 on Windows; any other strategy that blocks in future.result() without a timeout (vote, compete, refine) may have it too. I did not check those files.

### Left open

Nothing left open from the listed items. Two things deliberately not changed: (1) the thread pool keeps its stop-event mechanism instead of executor.shutdown(wait=False, cancel_futures=True); queued lenses are cancelled and the interrupt is re-raised, but lenses already running are waited for before it propagates. (2) Lens models still alternate strong / fast by lens index as the W1-14 plan says; panel never called site.opposite(), and I read D4's role_model("review", worked_by=...) rule as applying to single-reviewer steps, not to the panel. | Two limits of the Ctrl-C fix remain. (1) A narrow race: if a running lens finishes within the 0.1 s wait step after Ctrl-C, the pool thread can still take one queued lens before stop is set. Python handles signals only in the main thread, so this cannot be closed completely. (2) After the interrupt, run_panel still waits for the lenses that are already running, because the 'with ThreadPoolExecutor' exit joins them; that can last up to review_timeout_s unless the reviewer process itself dies from the console Ctrl-C. This was outside the reported gap and I did not change it. llmmanager/assets/prompts/panel.md needed no change.

## W1-15 compete strategy (refixed)

### Notes for other modules

- `TaskResult.extra` for compete: `comparison_file` (absolute path) replaces `comparison`. New value `extra["judge"] == "failed"` with `extra["judge_reason"]`, next to the existing `"unparseable"`. report.py already reads `comparison_file`.
- The failure reason is now always `no candidate produced a passing change`; `no candidate passed the checks` is no longer produced. `llmmanager/assets/skills/llmm-compete/SKILL.md` line 36 still says "If no candidate passed the checks", which is only prose, not a string match.
- compete no longer validates `candidates` itself. A Task that reaches `execute` without `taskfile.validate_task` gets a raw error for a non-number or for more than 26, and for 0 fails with the 'no passing change' reason. `commands/strategy.py` does validate.
- compete calls `ctx.git_for(worktree)` once per candidate and needs `toplevel()`, `head_commit()` and `save_patch(dest, base=...)` on what it returns. The real `gitsafe` now has them, and the real-git tests in `tests/test_strategy_compete.py` ran against it, not skipped.
- I did not use `assets.fill` for compare.md because it substitutes in keyword order; other callers that put user text into a template with several placeholders have the same exposure. | 1. Any other strategy pool that waits without a time limit (`pool.map`, `Future.result()`, `as_completed` or `wait` with no timeout) has the same problem on Windows with Python 3.9: Ctrl-C is not seen until a running item ends, and queued items start meanwhile. D4's literal text (`shutdown(wait=False, cancel_futures=True)` in an except branch) is not enough there. I only changed compete; panel, vote and refine were not checked by me. The pattern that works is a loop over `concurrent.futures.wait(running, timeout=0.2)`.

2. After the interrupt, candidates that were already running keep running in their pool threads (threads cannot be stopped). Two consequences outside this module, neither verified end to end: (a) compete's `finally` removes the worktrees while an agent may still be working in one; a failed removal is only logged as a warning, so the runner may find leftover `cand-X/wt` folders and `llmmanager/<run>-<task>-<letter>` branches; (b) Python joins pool threads at interpreter exit, so the process ends only when those agent calls return. That depends on proc/engine ending the child processes on interrupt.

3. The new test sets the SIGINT handler to `signal.default_int_handler` for its duration and restores the previous one; it skips itself when not run in the main thread.

### Left open

Nothing left open for this module. Two things I did not address because they are outside the listed items: (1) patches are saved after the checks run, so untracked files a check command creates (for example `__pycache__` when not ignored) end up in the candidate patch and count as a change; (2) on an interrupt, candidates still running are not waited for, so their worktrees are removed under them and their work is not saved. | Nothing in this module is left open. I did not re-run the console Ctrl-C probe on Python 3.15.2, only the `raise_signal` probe there. I did not test a full interrupted run end to end with real agent processes (see the cross-module notes).

### Findings the owner rejected

- Finding 3 as written ('after a KeyboardInterrupt, queued candidates still run') is not reproduced. `pool.map`'s result iterator already cancels pending futures when the interrupt propagates, on both Python 3.9 and 3.15; the test `test_keyboard_interrupt_cancels_candidates_that_have_not_started` passes against the Wave 1 code. The real defect nearby was that the interrupt waited for running candidates, which is fixed under D4. The test is kept as a pin.

## W1-16 render: OpenCode (refixed)

### Notes for other modules

1. opencode.jsonc `managed` has a new top-level key `skills` (list of one string, the site's skills_dir exactly as written in the site file). install/jsonmerge.py merges lists generically (keeps user items, adds ours, drops our previous ones), so no install change is needed; any wiring or end-to-end test that pins the exact top-level key set of the OpenCode config must add `skills`. tests/test_install_apply.py builds its own managed dict and is unaffected.
2. The opencode.jsonc note changed: it is now only "instructions 경로의 ~ 가 홈 폴더로 풀리는지 문서에 없다. 풀리지 않으면 절대 경로로 바꾼다." Anything that pinned the old text (the word `variants`) must be updated; none found in tests/test_render_all.py.
3. Possible gap for the coordinator (site.py, not mine): OpenCode resolves a relative `skills` entry from its own working directory, not from the config file, and only the `~/` form of home expansion is documented. A site file with a relative `paths.skills_dir`, or one written as `~\...`, installs the skills in one place while OpenCode may look in another. site.py accepts both forms today. I emitted the value unchanged and added no note; if this matters, validating `paths.*` in site.py (absolute or `~/`) would be the single place to fix it. The same applies to the `instructions` entry built from `opencode_dir`.
4. Files changed: D:\work\llmmanager\llmmanager\render\opencode.py, D:\work\llmmanager\tests\test_render_opencode.py. No asset files changed. No git commands that change the repository were run. | Coordinator: site.py should use `_ID_RE.fullmatch(provider_id)` (or `\Z` instead of `$`) at line 289, so "corp\n" is rejected when the site file is loaded. Until then:
- render hermes and render omo, and anything else that writes provider_id into a config key or model string, still receive "corp\n" from a site that passes validation. I did not check what they produce.
- render.opencode.build() can now raise SiteError (an LlmManagerError, which cli.py already catches and prints with exit code 2). After the site.py fix this path cannot be reached from a loaded site file.
- render opencode keeps its own copy of the id rule (`_PROVIDER_ID` in llmmanager/render/opencode.py). If the allowed characters in site.py ever change, that pattern and the message text must change with it.

### Left open

Nothing outstanding for this module. Not done on purpose: no path normalisation or extra note for a relative or backslash-form skills_dir (see cross-module notes); no rewording of VERIFY_NOTE. | The root cause is not fixed because it is in a shared file: D:\work\llmmanager\llmmanager\site.py line 40 (`_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")`) used with `.match` at line 289 still accepts a provider id with a trailing newline. The OpenCode renderer now refuses such a site, but other consumers of provider_id are not protected by my change.

## W1-17 render: Hermes (refixed)

### Notes for other modules

1. hermes.build() now returns five artifacts; the new last one is hermes/NOTES.md (KIND_DOC, no dest). tests/test_render_all.py uses fake builders and still passes (34 tests), but any wiring or documentation that lists the Hermes output files should add it.
2. Verified HermesSettings can carry a note: auxiliary.<task>.base_url has the api_key note when the model has api_key_env. This relies on installdoc printing notes of verified settings, which its current code does; if that changes, the api_key remark disappears from INSTALL.md because the artifact-level copy was removed.
3. site.py accepts provider ids that YAML does not read as strings (123, true, null, ...). hermes quotes them in the YAML rendering; whether `hermes config set providers.123.base_url` creates a string key is unknown. Tightening _ID_RE to require a leading letter would remove the case for every renderer.
4. The config.yaml header comments stay English while the per-key note comments are now Korean, since they are the same note strings. | Coordinator (site.py): line 40 `_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")` is used with `.match` at line 289, and `$` also matches before a trailing newline, so "provider_id": "corp\n" passes validation. Use `\Z` or `_ID_RE.fullmatch(...)`. Until then HermesSetting.key for the providers section can contain a line break ('providers.corp\n.base_url'), which the install module hands to `hermes config set`; render opencode builds model refs from the same id and is likely affected too. When site.py is fixed, tests.test_render_hermes test_a_provider_id_ending_in_a_line_break_stays_a_one_line_key will report as skipped (by design), not failed.

### Left open

The root cause is not fixed because it is in a shared file I may not edit: llmmanager/site.py still accepts a provider_id with a trailing line break. So the managed setting keys are still 'providers.corp\n.base_url' etc., and the install step would pass that key to `hermes config set`. Only the generated YAML text is now valid.

### Findings the owner rejected

- Finding W1-17 #1 / D6, in part: 'that input can no longer occur' is not true for every quoted id. site.py's rule [A-Za-z0-9_-]+ still accepts provider ids such as 123, 1e3, true, No, null and -x, which a YAML reader takes as a number, boolean or null when written as a bare key in the hand-merge config.yaml. I kept the small _yaml_key quoting for exactly those (simplified to plain double quotes, no escaping) and kept one test, trimmed to those valid ids. All dot/backslash/special-character escaping and its tests are removed as decided.

## W1-18 render: OmO Native (verified)

### Notes for other modules

The omo.jsonc note text changed (the model_profile sentence is longer and now contains `omo doctor --models` twice across the whole note: once for the model refs, once for the model_profile placement). The note is still a single string of Korean sentences joined by spaces, so installdoc's "each distinct note once" handling is unaffected. No contract problem found; only llmmanager/render/omo.py and tests/test_render_omo.py were edited.

### Left open

Left as they were, as judgment calls: (1) the note keeps its sentence that the `reasoning` value "high" was not checked against the schema's allowed list. I read it as something to verify on site under D7, not general advice; say so if the coordinator wants it dropped. (2) D:\work\llmmanager\llmmanager\assets\omo\SETUP.md line 32 still says to re-run both `render` and `install` after changing `omo.refs`. That is accurate (render refreshes the out folder, install updates the installed file) and the finding named only the header comment, so I did not touch it.

## W1-19 render: shared skills and templates (verified)

### Notes for other modules

The skills now promise behaviour that W2-01 (commands/strategy.py) and the strategy modules must deliver:
1. Each strategy command must print the absolute path of its result file, taken from TaskResult.extra per D4: comparison_file (compete), answer_file (vote), panel_file (panel), and every entry of critique_files (refine). The skills tell the agent "The command prints the path of `comparison.md`" and so on, and no longer say "read the last lines of the output".
2. File names the skills quote: comparison.md, answer.md, panel.md, critique-1.md, critique-2.md ...
3. Folder layout the skills quote: `cand-A`, `cand-B` ... next to comparison.md; `sample-1`, `sample-2` ... next to answer.md (1-based); `attempt-1`, `attempt-2` ... in the same run as the critique files; for the panel command, reviewer logs under `attempt-1` of the same run (true while the panel command sets review_only=1).
As of this pass the strategy modules still use the old extra keys (compete: extra["comparison"], panel: extra["panel_report"]; vote and refine set no file key). Their owners need to apply D4; nothing in this module depends on the key names, only on the command printing the paths.
Also: skills keep the fixed syntax `TASK.md` only; they do not mention that the strategy commands also accept a plain text request (W2-01).

### Left open

Three things were confirmed as already correct rather than fixed, so no failing test existed for them first: D7 (the note was already Korean), D9 (no write_text(newline=) in this module) and the exact CLI lines. The tests added for them passed on the unchanged code. The skills do not say where under the runs folder the result lies (<runs_dir>/adhoc/<run id>/ from D5): commands/strategy.py does not exist yet, so the skills rely only on the path the command prints.

## W1-20 render orchestration and INSTALL.md (verified)

### Notes for other modules

For the render hermes owner (llmmanager/render/hermes.py), because INSTALL.md now prints every non-empty HermesSetting.note under "사내 확인 필요", including notes on verified settings:
1. `_THRESHOLD_NOTE` on `compression.threshold` ("Hermes floors models under 512K context at 0.75") is general advice. Under D7 it should not be in `note`, or it shows up as an on-site check item.
2. The `auxiliary.<task>.base_url` notes differ only by the task name, so they print as five separate items (five with the default site), next to the artifact-level note that says the same thing. Use one identical text for all of them, or keep only the artifact note, and they collapse to one item.
3. At the time of my run the Hermes notes were still English; INSTALL.md prints them as they are.

Notes are compared after collapsing whitespace, so identical text across files or keys is all that is needed for them to merge. The list layout in INSTALL.md changed from one line per file (`- \`file\`: note`) to a note line followed by indented `  - \`file\`` lines; anything outside this module that parses that section (I found none in my files) would need to follow.

### Left open

Nothing left undone in this module. The test fixtures `opencode_builder` and `hermes_builder` still use English note strings; they are fake data and I left them to keep the change small (the new tests use Korean notes).

## W1-03 taskfile (refixed)

### Notes for other modules

1. validate_task rejects bool option values: review_only=True and candidates=True are problems; only 0/1 (int or str) pass for review_only. The wiring must set review_only=1, not True. 2. panel.py still compares task.options.get("review_only") == "1" and calls .split on lenses; with D4 an int 1 set by the CLI would not match the string comparison, so panel needs int(...) there (not my file). 3. validate_task now rejects a lenses value with no names ("," or ""); panel's own fallback to the default lenses for that input is only reachable for tasks that skip validate_task. 4. Closing-fence rule follows CommonMark: a line like ```sh inside a ``` fence does not close it (the finding only required same character and at least the same length). 5. contracts.py still annotates Task.options as Dict[str, str] with the comment "candidates, rounds, samples, pick"; D4 makes it str or int and adds lenses and review_only (shared file, not edited). 6. I ran tests.test_queue and tests.test_planner as a read-only check of taskfile's callers: 67 tests OK. | 1. compete: validate_task now rejects candidates above 26 (taskfile.MAX_CANDIDATES), so the check in llmmanager/strategies/compete.py lines 106-110 is a duplicate for any task that went through parse_task or validate_task. It is harmless to keep; if compete drops it under D4, the limit is still enforced. commands/strategy.py sets task.options['candidates'] from a CLI flag: that path is only covered if it calls validate_task after setting the option (I did not check). 2. Queue and planner: a task file with a code fence that never closes is now rejected by parse_task/load_task with a TaskFileError naming the line. Before, such a file was accepted and the text after the fence was run as check commands. Any fixture or generated task file with an unclosed fence will now fail to load; the full suite shows none today. 3. _split_body's signature changed to (lines, kinds); it is private and has no caller outside taskfile.py.

### Left open

Nothing left open from the listed items. Three things I chose not to do, because they go beyond the items: (1) a task file with a code fence that never closes is still accepted, and the fence takes the rest of the file as before; stricter fence matching makes this slightly more likely (for example a ```` fence closed with ```), so reporting it as a problem may be worth a decision. (2) validate_task does not reject unknown option keys set by code (render_task refuses them; the frontmatter parser already rejects them in files). (3) _escape rescans the text once per unclosed fence, so it is quadratic on a goal with very many unclosed fences (0.8 s for 1500 of them); normal goals are unaffected. | Nothing left open in this module. I did not edit llmmanager/strategies/compete.py (not my file): it still has its own 'at most 26 candidates' check at lines 106-110.

## W1-09 runstate and report (verified)

### Notes for other modules

Wiring (W2-01): use runstate.new_run_dir(runs_root) for `run` and runstate.new_run_dir(runs_root, adhoc=True) for compete / refine / vote / panel; it returns a RunDir whose folder already exists and whose run_id may carry a -2, -3 suffix, so take ctx.run_id and the git run branch name from run.run_id, not from a separate new_run_id() call. An adhoc RunDir is RunDir(runs_root / runstate.ADHOC_DIR, run_id); latest_run and list_runs never return adhoc runs, so `status` / `report` / `feedback --run ID` for an adhoc run must build that RunDir themselves. load_state() and read_results() can now raise LlmManagerError for an unreadable file. The report shows result files only when strategies store them under the D4 keys as path strings (critique_files as a list); at the time of this pass no strategy module contained those keys yet. The last-result-per-task helper is still private (report._latest_results); runner and feedback need their own or a shared one for the D5 counts. Runner: the merge section relies on TaskResult.workdir being an absolute path.

### Left open

Nothing left open in this module. Two things I chose that the coordinator may want to change: (1) 'per repository' in the report is resolved by walking up from TaskResult.workdir to the nearest folder that holds `.git`, at report time; if none is found (folder moved or deleted) the work folder itself is shown. So a task that ran in a sub-folder is listed under the repository root, not under its work folder. (2) list_runs treats every direct child folder except `adhoc` as a run; it does not require the YYYYMMDD-HHMMSS name pattern.

## W1-11 runner (refixed)

### Notes for other modules

Files: D:\work\llmmanager\llmmanager\runner.py, D:\work\llmmanager\tests\test_runner.py.

- **run command:** it must call `git.ensure_excluded([queue_dir, runs_dir])` on every repository before `run_queue`. The runner no longer commits queue moves, so a tracked or un-excluded queue folder inside a work repository would have its moves undone by a later rollback and would dirty the tree at `finish_run`.
- **report / status:** `state.json` may now hold `left_on_run_branch` (a list of `{"folder", "branch"}`), on both `running` (interrupted) and `finished` states. Those repositories are still on the run branch with uncommitted changes; nothing reads this key yet.
- **report / feedback:** a result may carry `extra["queue_move_error"]`, with the same text appended to `reason`. A passed task whose file could not be moved stays in `ready` and will run again on the next run unless the user moves it by hand.
- **report:** `TaskResult.workdir` is the task's work folder, not the repository root. Group by repository through `toplevel()` or `branch` when listing the run branch to merge.
- **runner dependency:** the runner calls `git.toplevel()` before `is_clean()` and keys repositories on its absolute path. An exception from `toplevel()` escapes `run_queue`, as one from `start_run_branch` already did.
- **Not handled, protocol gap:** if an agent commits on the run branch during a task that then fails, `failed.patch` (no `base`) misses that work and `discard_changes()` leaves the commit on the run branch. Fixing it needs `head_commit()` before the task plus a way to reset to a commit, which the protocol does not have.
- **Shared scratchpad:** another worker overwrote a helper script of mine in the scratchpad during the run, so workers share that folder. It had no effect on the repository files. | state.json key left_on_run_branch (list of {"folder": <repository root>, "branch": <run branch>}) now has two causes: the roll-back did not complete (failed or interrupted; the tree may still hold the task's changes) or finish_run() failed (tree clean, checkout of the original branch failed). It can appear in a state whose status is "running" (interrupted run) as well as "finished". No other module reads this key today (grep finds it only in runner.py and tests/test_runner.py); report/status could surface it. After a second interrupt during the roll-back there may be no interrupted.patch in the task folder, because the changes are still in the work tree.

### Left open

The finding says "record the result first". I attempt the move before `append_result` and catch its failure, so the single recorded line carries the move note. A `KeyboardInterrupt` during the move itself (one rename) is therefore still not recorded. An interrupted run's state file still says `running`, as before; I did not add an `interrupted` status. | Two related windows are still open; neither was in the gap list and I left them alone. (1) A KeyboardInterrupt raised inside finish_run() itself, in _finish, is not caught (only Exception is): the remaining repositories are not switched back and left_on_run_branch is not saved for that exit. (2) An interrupt inside _open_folder between start_run_branch() and the registration of the repository leaves that repository on its run branch without finish_run and without a state entry. Also, left_on_run_branch entries keep the shape {folder, branch} with no reason field, so the state file alone does not tell "tree still holds changes" from "checkout failed, tree clean"; the log line does.

## W1-23 preflight and feedback (refixed)

### Notes for other modules

Wiring (`feedback` command):
- Add `--include-logs` and pass `include_logs=args.include_logs` to `feedback.build_feedback`. The default is False.
- `feedback.NOTE` no longer exists. It is now private (`_NOTE` plus two variants); nothing in the repository imported it.
- `run_id` must be a plain folder name. `adhoc/<id>` and `adhoc` raise LlmManagerError. To build a bundle for a strategy-command run, pass `runs_root=<runs_dir>/adhoc` and the bare run id.
- With `run_id=None`, feedback picks the last direct child of the runs root by plain string sort, skipping `adhoc`. `runstate.list_runs` now sorts with `_run_order`, so the two differ only when ten or more runs start in the same second (`<id>-10` against `<id>-9`). feedback does not import runstate, per the plan. For an identical 'latest' across commands, pass `run_id=runstate.latest_run(runs_root).run_id`.

compete: the feedback log walk skips folders named `wt` and `work` below a task folder, and any folder containing `.git`. Those are the candidate checkouts at `tasks/<id>/cand-<L>/wt` and `.../work`. If compete renames its non-git workspace folder, `_WORK_DIRS` in `llmmanager/feedback.py` must be updated, or user files named `checks.txt` / `stderr.log` could enter a bundle built with `--include-logs`.

All strategies: with `--include-logs`, feedback picks up any file named `checks.txt` or `stderr.log` anywhere below `tasks/<id>/`, limited to the highest-numbered `attempt-<n>` folder. Logs under other names (`stdout.log`, `panel.md`, `compare.md`) are not included.

preflight: `check_installed` now requires the fingerprint header to be the first `llmmanager-fingerprint:` marker in the OpenCode config, with the fingerprint as a whitespace-delimited token on the same line. The current render and install output (`// llmmanager-fingerprint: <fp>` as a header line) satisfies this. A user comment containing the marker text above the header would make preflight fail. | feedback._run_order duplicates runstate._run_order on purpose (feedback must not import runstate). llmmanager/commands/feedback.py names the output file from runstate.latest_run, so the two orders must stay equal; tests/test_feedback.py::test_latest_run_is_the_one_runstate_calls_latest imports runstate and will fail if runstate's ordering of run ids changes (including for non-standard ids such as 'manual-run' or '20261130-010203-x', which both currently sort as (run_id, 1)).

### Left open

The `feedback` command's `--include-logs` flag is not added: it belongs to the wiring (cli.py / commands), which this module does not own. `build_feedback(include_logs=...)` is ready for it.

`build_feedback` cannot report on a run under `<runs>/adhoc/` through `run_id`, because finding 1 rejects anything with a separator; see the cross-module notes for the way round it.

The home-path boundary is ASCII-only on purpose. A home path directly followed by a Korean particle is still masked; the cost is that a sibling folder whose name extends the home folder name with non-ASCII characters is still rewritten to `~<rest>`. | Left as is, outside both gaps and outside the plan's http(s)-only rule: (1) a non-http URL glued to an http URL still leaks its host, e.g. 'http://p:1,socks5://b.corp:2' becomes 'http://<host>://b.corp:2' (a socks5 host standing alone is not masked either, by spec). (2) Separators other than the stripped trailing punctuation between glued URLs are masked together with the host rather than kept, e.g. '(http://a.corp),(http://[::1]:80).' becomes '(http://<host>http://<host>).' and 'http://px:3128;https_proxy=https://px2:3129' becomes 'http://<host>https://<host>'. No host leaks in these cases; only some surrounding text is lost.
