# llmmanager Parallel Build Plan

> **For agentic workers:** you implement exactly ONE task section of this plan (your prompt names it).
> Read "Global Constraints" and your task section. Read the files named under "Read first".

**Goal:** Build `llmmanager`: generated, re-installable configs for Hermes / OpenCode 2 / OmO Native tuned for two weak self-hosted models, plus a general task harness (machine checks, cross-model review, retries, token-for-quality strategies).

**Architecture:** Contract-first. Shared data types and protocols live in `llmmanager/contracts.py`; the site file model in `llmmanager/site.py`. Every module receives its collaborators as arguments, so all modules of a wave are built at the same time by different workers that own disjoint files. A later wave wires them into CLI commands and runs end-to-end tests with a fake agent.

**Tech Stack:** Python 3.9+, standard library only, `unittest`.

**Spec:** `docs/superpowers/specs/2026-11-30-weak-model-agent-harness-design.md` (Korean). Verified external formats: `docs/research/2026-11-30-verified-formats.md`.

## Global Constraints

- Python **3.9-compatible** syntax and stdlib. Start every module with `from __future__ import annotations`. Do not use: `match`, `X | Y` in runtime expressions (`isinstance`, default values evaluated at runtime), `dataclass(slots=True)`, `zip(strict=True)`, `tomllib`, `datetime.UTC`, parenthesized multi-item `with`, `ExceptionGroup`. Use `typing.Optional/List/Dict` in any annotation that is evaluated at runtime.
- **No third-party packages.** No network access in tests except `127.0.0.1`.
- **Own only your files.** Create or edit only the files listed in your task. Never edit `llmmanager/contracts.py`, `llmmanager/site.py`, `llmmanager/cli.py`, `llmmanager/errors.py`, `llmmanager/brief.py`, `llmmanager/verdict.py`, `llmmanager/assets/__init__.py`, `tests/support.py`, or another task's files. If you believe a contract is wrong or missing something, finish your work with the contract as it is and describe the problem in your final report.
- **Do not import sibling modules that other workers are writing right now** at module import time. Take collaborators as parameters (the task says which). A default that needs a sibling module must import it lazily inside the function.
- **No git operations on this repository**: no commit, branch, stash, reset, checkout, clean. The coordinator commits. (Tests may create and use throwaway git repositories in temp folders.)
- **Tests:** `unittest`, in the test files your task names. Run only your own: `python -m unittest tests.<your_test_module> -v`. Other workers' tests may be failing while you work; ignore them. Tests must use temp folders and must never touch the real home directory: redirect `~` with the `LLMMANAGER_HOME` environment variable (see `llmmanager.site.home_dir`) or pass paths explicitly. Use `tests.support.make_site()` to get a valid `Site`.
- **Cross-platform:** Windows and Linux. Use `pathlib`. Always pass `encoding="utf-8"` when reading or writing text. Write generated files with `\n` newlines.
- **CLI output** (stdout/stderr of commands) is plain English ASCII. **Documents written for the user** (`report.md`, `INSTALL.md`, `README.md`) are Korean. **Prompts and skills read by the models** are English, short imperative sentences, one instruction per line.
- **Emit only verified keys.** Config generators may emit only keys listed in the spec appendix (section 7) or marked confirmed/verbatim in the research file. Anything else is not emitted; mention it in the artifact's `note` so INSTALL.md can say "verify on site".
- Errors the user can cause (bad file, missing tool) raise a subclass of `llmmanager.errors.LlmManagerError` with a one-line actionable message. Never let a traceback be the user-facing result of a predictable condition.
- Public functions get a one-line docstring. No dead code, no speculative options beyond this plan.

**Read first (everyone):** `llmmanager/contracts.py`, `llmmanager/site.py`, `site.example.json`, `tests/support.py`, and the spec sections your task cites.

**Final report format (everyone):** files created; the exact test command and its last lines of output; anything you could not do; any contract problem.

## Fixed names

- OpenCode agents: `llmm-worker`, `llmm-reviewer`, `llmm-planner` (constants `AGENT_WORKER`, `AGENT_REVIEWER`, `AGENT_PLANNER`).
- OpenCode commands: `/llmm-spec`, `/llmm-split`, `/llmm-verify`, `/llmm-review`.
- Skills: `llmm-stepwise`, `llmm-split`, `llmm-debug`, `llmm-verify-before-done`, `llmm-compete`, `llmm-refine`, `llmm-vote`, `llmm-panel-review`.
- Run branch prefix: `llmmanager/`.
- Queue states (folders under the queue dir): `draft`, `ready`, `done`, `failed`.
- CLI (the syntax skills and docs must use):

```
python -m llmmanager probe    [--site F] [--timeout N] [--json]
python -m llmmanager render   [--site F] [--out DIR]
python -m llmmanager install  [--site F] [--dry-run] [--only opencode,hermes,omo,skills]
python -m llmmanager restore  [--site F] [--list] [--backup NAME]
python -m llmmanager plan     REQUEST.md [--site F] [--workdir DIR]
python -m llmmanager run      [--site F] [--only ID ...] [--base REF] [--skip-preflight] [--stop-on-failure]
python -m llmmanager verify   TASK.md [--site F] [--workdir DIR]
python -m llmmanager status   [--site F] [--run ID]
python -m llmmanager report   [--site F] [--run ID]
python -m llmmanager feedback [--site F] [--run ID] [--out FILE]
python -m llmmanager compete  TASK.md [--site F] [--workdir DIR] [--candidates N] [--pick model|human]
python -m llmmanager refine   TASK.md [--site F] [--workdir DIR] [--rounds N]
python -m llmmanager vote     TASK.md [--site F] [--workdir DIR] [--samples N]
python -m llmmanager panel    TASK.md [--site F] [--workdir DIR]
```

## Review Focus

Failure modes most likely to bite a user; each is pinned to the task that owns the code.

1. A check command hangs forever (waits for input, starts a server) -> must be killed at the timeout with its child processes, and reported as a failed check. (W1-01 proc, W1-05 checks)
2. The agent prints nothing parseable or exits non-zero -> the attempt fails cleanly with the raw output saved; it never counts as passed. (W1-06 engine, W1-10 single)
3. The work folder has the user's uncommitted changes -> the run refuses that folder and changes nothing. (W1-08 gitsafe, W1-11 runner)
4. An existing config file is not valid JSON/JSONC, or has user keys next to ours -> install backs it up, keeps user keys, and reports; an unparseable file is not overwritten. (W1-21 install)
5. A task file written by a weak model is malformed (missing sections, wrong heading case, Korean headings, checks in a code fence) -> clear error naming the file and every problem; the queue keeps going with the other files. (W1-03 taskfile, W1-04 queue)

---

# Wave 1 (all tasks run at the same time)

### W1-01 proc

**Files:** `llmmanager/proc.py`, `tests/test_proc.py`

**Produces**
- `run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None) -> ProcResult` (matches `contracts.RunCommand`).
- `tail(text: str, max_chars: int = 4000) -> str`: last `max_chars` characters, prefixed with `...(truncated)...\n` when cut.

**Behavior**
- Never raises for a command that cannot start (missing executable, bad cwd): returns `ProcResult(returncode=None, error=<message>)`.
- On timeout: kill the whole process tree (Windows: `taskkill /T /F /PID`; POSIX: start the child in a new session and kill the process group), then return `timed_out=True, returncode=None` with the output captured so far.
- Decode output as UTF-8 with `errors="replace"`. stdin is closed (`DEVNULL`) unless `input_text` is given, so a command that waits for input ends instead of hanging.
- `env` entries are added on top of the current environment.
- `shell=True` accepts a string and uses the platform shell.

**Tests** (`python -m unittest tests.test_proc -v`), using `sys.executable -c ...` as the child:
- success captures stdout and stderr, `ok` is True; non-zero exit -> `ok` False with the code.
- missing executable -> `error` non-empty, no exception.
- timeout kills a child that spawned a grandchild sleeping 60s: returns within a few seconds, `timed_out` True, and the grandchild is gone (grandchild writes its pid to a temp file; assert the pid no longer exists after a short wait).
- a child reading stdin returns promptly (stdin closed); `input_text` is delivered.
- `shell=True` with a simple command string; non-UTF-8 bytes do not raise; `cwd` and `env` are honoured; `tail` cuts and marks.

### W1-02 probe (assigned to agy)

**Files:** `llmmanager/httpapi.py`, `llmmanager/probe.py`, `llmmanager/commands/probe.py`, `tests/fakes/fake_openai_server.py`, `tests/test_probe.py`

**Spec:** design 5.3. Research file section "Model serving".

**Produces**
- `httpapi.get_json(url, *, api_key="", timeout=30) -> Any`, `httpapi.post_json(url, payload, *, api_key="", timeout=60) -> Any`; both raise `httpapi.HttpError(status: Optional[int], message: str)` (subclass of `LlmManagerError`) for HTTP errors, connection failures, timeouts and non-JSON bodies. `urllib` only.
- `httpapi.list_models(spec: ModelSpec, *, timeout=30) -> List[dict]` (the `data` array of `GET {base_url}/models`).
- `httpapi.chat(spec, messages, *, tools=None, extra=None, max_tokens=256, timeout=120) -> dict`: POST `{base_url}/chat/completions`. `extra` is merged into the top level of the JSON body (vLLM takes `chat_template_kwargs`, `top_k` at top level). Sends `Authorization: Bearer <key>` only when the key is non-empty.
- `probe.ProbeCheck` dataclass: `name, status ("ok"|"fail"|"warn"|"skip"), detail, suggestion=""`.
- `probe.probe_model(spec, *, timeout=60) -> List[ProbeCheck]`, `probe.probe_site(site, *, timeout=60) -> Dict[str, List[ProbeCheck]]`, `probe.format_report(results) -> str` (ASCII table per model), `probe.has_failures(results) -> bool`.
- Command `probe` (`register(subparsers)`; options `--site`, `--timeout`, `--json`); exit code 1 when any check failed, else 0.
- `tests.fakes.fake_openai_server.FakeOpenAIServer`: context manager starting an HTTP server on `127.0.0.1` with an ephemeral port in a thread; attribute `base_url` (ends with `/v1`); constructor options to script behavior: `models` (list of dicts for `/v1/models`), `require_key`, `tool_mode` (`"structured"` | `"text"` | `"none"`), `thinking` (`"toggle"` | `"always"` | `"never"`), `image_ok` (bool), `fail_status` (int or None); attribute `requests` (list of received JSON bodies). Other tasks' later end-to-end tests may reuse it, so keep it dependency-free.

**Checks performed by `probe_model`, in order; one failing check never stops the rest**
1. `models`: endpoint reachable. `fail` with a suggestion when the configured `model_id` is not in the list (list the ids that are). When an entry has `max_model_len`, compare to `spec.context`: `warn` and suggest the server value when `spec.context` is larger; `ok` otherwise. No `max_model_len` -> `warn` "server does not report its context limit".
2. `chat`: a one-line prompt returns non-empty content (or reasoning content).
3. `tools`: send one tool definition and a prompt that requires it. `ok` when `message.tool_calls` holds a call with that function name and JSON-parseable arguments; `fail` with suggestion "enable server-side tool-call parsing (vLLM: --enable-auto-tool-choice --tool-call-parser ...)" when the call shows up as text in `content` or not at all.
4. `thinking`: only when `spec.thinking == "toggle"`: request once with `chat_template_kwargs.enable_thinking` true and once false; `ok` when reasoning text (`reasoning` or `reasoning_content`) is present with true and absent with false; otherwise `warn` describing what was seen. `spec.thinking == "off"`: one request with `enable_thinking` false must return content with no reasoning (`warn` if reasoning appears). `"none"` -> `skip`.
5. `image`: only when `spec.image_input`: send a tiny embedded PNG as a `data:` URL `image_url` part; `ok` on a 200 with content, `fail` otherwise. Else `skip`.

**Tests**: against `FakeOpenAIServer` for every branch above (all ok; wrong model id; context larger than server; tool call as text; no tool call; thinking not toggling; image rejected; server down -> all fail without exception; API key required and missing -> fail). Command test: `--json` prints valid JSON and exit code reflects failures.

### W1-03 taskfile

**Files:** `llmmanager/taskfile.py`, `tests/test_taskfile.py`

**Spec:** design 5.6.

**Produces**
- `parse_task(text: str, path: Optional[Path] = None) -> Task`; `load_task(path) -> Task`; both raise `TaskFileError` whose message names the file and lists every problem.
- `validate_task(task: Task) -> List[str]` (problems; empty when valid).
- `render_task(task: Task) -> str`: canonical text that `parse_task` reads back to an equal task.

**Format**
- Optional frontmatter between `---` lines: flat `key: value`. Keys: `id`, `workdir`, `depends`, `strategy`, and option keys `candidates`, `rounds`, `samples`, `pick`, `lenses`, `review_only` (stored in `Task.options` as strings). `depends` accepts `a, b` or `[a, b]`. Unknown keys are a problem.
- Title: the first `# ` heading. `id` defaults to the file stem (or `"task"` without a path). `id` must match `[A-Za-z0-9._-]+`.
- Sections by `## ` heading, case-insensitive, with Korean aliases: `Goal`/`목표`, `Context`/`맥락`, `Deliverables`/`산출물`, `Checks`/`검사`, `Criteria`/`완료 기준`. Unknown sections are kept out of the task and are not an error.
- `Deliverables` and `Criteria`: bullet items (`-`, `*`, or `1.`). `Checks`: one command per line; a fenced code block is unwrapped; blank lines and lines starting with `#` are skipped; a leading `- ` or `$ ` is stripped.
- `workdir`: `~` expanded with `llmmanager.site.expand_path`; kept as given otherwise (absolute or relative).

**Validation**: goal non-empty; at least one of deliverables/checks/criteria; no checks -> criteria required; `strategy` in `contracts.STRATEGIES`; `candidates`/`rounds`/`samples` positive integers; `pick` in `model|human`.

**Tests**: full example from the spec; Korean headings; mixed heading case; checks inside a fence with `$ ` prefixes; missing goal; no gates at all; no checks and no criteria; bad id; unknown frontmatter key; bad strategy; `depends` in both list forms; a file with a UTF-8 BOM and CRLF newlines; `render_task` round trip; error message contains the path and all problems.

### W1-04 queue

**Files:** `llmmanager/queue.py`, `tests/test_queue.py`

**Spec:** design 5.7 step 5, 5.8.

**Produces**
- `Queue(root: Path, loader: Optional[Callable[[Path], Task]] = None)`; when `loader` is None it lazily uses `llmmanager.taskfile.load_task`. Tests pass a fake loader.
- `ensure_dirs() -> None`; `dir(state: str) -> Path`.
- `list_tasks(state: str) -> List[Task]`: `*.md` in that folder sorted by file name; a file the loader rejects is skipped and recorded in `self.errors: List[Tuple[Path, str]]` (reset on each call).
- `ready_in_order() -> List[Task]`: ready tasks ordered so a task comes after the ready tasks it depends on; ties and everything else in file-name order; a dependency cycle does not raise (those tasks keep file-name order).
- `done_ids() -> Set[str]`.
- `unmet_dependencies(task: Task, satisfied: Set[str]) -> List[str]`: dependencies not in `satisfied`.
- `move(task: Task, state: str) -> Path`: moves `task.path` into the state folder; on a name collision appends `-2`, `-3`, ... before the suffix; updates `task.path`.

**Tests**: ordering with and without dependencies; cycle; invalid file recorded and others still listed; `move` and collision; `done_ids`; missing folders are created by `ensure_dirs` and listing a missing folder returns `[]`.

### W1-05 checks

**Files:** `llmmanager/checks.py`, `tests/test_checks.py`

**Spec:** design 5.6, 5.7 step 2.

**Produces**
- `run_checks(task: Task, workdir: Path, *, timeout_s: int, run: Optional[RunCommand] = None) -> CheckReport`; `run` defaults to a lazy import of `llmmanager.proc.run`. Tests pass a fake `run`.

**Behavior**
- Deliverables first: each path relative to `workdir` (absolute paths allowed) must be an existing file with size > 0. Detail says `missing` or `empty`. A directory is a failure (`not a file`).
- Then every check command, in order, all of them even after a failure: `run(command, cwd=workdir, timeout=timeout_s, shell=True)`. Item `ok` iff `ProcResult.ok`. Detail for failures: `exit code N` / `timed out after Ns` / the start error, followed by the tail (4000 chars) of stdout+stderr.
- A task with no deliverables and no checks returns an empty, passing report.

**Tests**: missing / empty / directory deliverable; all commands run after a failure; timeout detail; start error detail; passing report; `CheckReport.summary()` of a mixed report contains the failing command and its output tail.

### W1-06 engine (assigned to agy)

**Files:** `llmmanager/engine.py`, `tests/fakes/fake_agent.py`, `tests/test_engine.py`

**Spec:** design 5.2 (engine command), 5.7 step 1. Research file: OpenCode `run` flags; the JSON event shape of `--format json` is NOT documented, so text extraction must not assume a schema.

**Produces**
- `Engine(site, run: Optional[RunCommand] = None, engine_name: str = "opencode")` with `run_agent(*, agent, model_alias, prompt, workdir, timeout_s, log_dir=None, variant="") -> EngineResult` (implements `contracts.EngineProtocol`). `run` defaults to a lazy import of `llmmanager.proc.run`.
- `build_command(site, *, agent, model_alias, variant, prompt_text, brief_path) -> List[str]`: substitutes `{agent}`, `{model}` (= `site.opencode_model_ref(alias, variant)`), `{prompt}`, `{brief}` in `site.engines["opencode"]["command"]`.
- `extract_text(stdout: str, output_mode: str) -> str`: `"text"` -> stdout stripped. `"json-lines"` -> parse each line as JSON when possible and collect, in order, every string found under a key named `text` or `content` anywhere in the object (recursively), joined with newlines; lines that are not JSON are kept as they are; if nothing was collected, return stdout stripped.

**Behavior**
- `prompt_mode == "file-reference"`: write the brief to `<log_dir>/brief.md` (a temp folder when `log_dir` is None) and pass `llmmanager.brief.file_reference_prompt(absolute_path)` as `{prompt}`. `"inline"`: `{prompt}` is the brief itself. `{brief}` is always the absolute brief path.
- When `log_dir` is given, write `brief.md`, `command.json` (argv, cwd, timeout), `stdout.log`, `stderr.log` there (create the folder).
- Returns `EngineResult(ok=...)`: `ok` iff exit code 0 and not timed out. A command that cannot start gives `ok=False` and `error` set; it does not raise.
- Run with `cwd=workdir`.

**`tests/fakes/fake_agent.py`** (a standalone script, also used by later end-to-end tests): invoked like the real engine command (`python fake_agent.py run --agent A --model M --format json --auto PROMPT`). It reads a scenario file named by the environment variable `FAKE_AGENT_SCENARIO` (JSON: a list of steps) and a counter file next to it, and performs the next step on each invocation: `{"expect_agent": str?, "write": {relpath: content}?, "append": {relpath: content}?, "say": str?, "format": "json"|"text"?, "exit": int?, "sleep": float?, "copy_brief_to": relpath?}`. Files are written relative to the current working directory. When steps run out, the last step repeats. It appends one line per call to `<scenario>.calls.jsonl` with argv, cwd and the brief text it was pointed at (it extracts the path from a `file_reference_prompt` sentence), so tests can assert what each call received. Document this in the script's module docstring. Provide `tests.fakes.fake_agent.command(python=sys.executable) -> List[str]` returning an engine command template that runs the script with the `{agent}`, `{model}`, `{prompt}` placeholders.

**Tests**: command substitution incl. variant; file-reference vs inline; logs written; json-lines extraction over a few unknown-shaped events; non-JSON lines; timeout -> `ok` False, `timed_out` True (fake `run`); start failure; a real subprocess round trip using `fake_agent.py` through `llmmanager.proc.run` if that module exists, else through a minimal local `subprocess` wrapper passed as `run`.

### W1-07 review

**Files:** `llmmanager/review.py`, `llmmanager/assets/prompts/review.md`, `tests/test_review.py`

**Spec:** design 5.7 step 3.

**Produces**
- `build_review_prompt(task: Task, *, check_summary: str = "") -> str`: fills `assets/prompts/review.md` (placeholders `{{task}}`, `{{checks}}`, `{{format}}` using `brief.task_block` and `brief.REVIEW_FORMAT`).
- `ask_verdict(engine, *, model_alias: str, prompt: str, workdir: Path, log_dir: Path, timeout_s: int) -> Verdict`: runs `AGENT_REVIEWER`; parses with `llmmanager.verdict.parse_verdict` on `result.text`, falling back to `result.raw_stdout`; when the verdict is not well formed, asks once more (log dir `<log_dir>/retry`) with the prompt plus a reminder of the format; still malformed -> `Verdict(passed=False, reasons=["review output had no VERDICT line"], well_formed=False)`. Engine failure (`ok` False) -> failed verdict with the reason (`timed out`, exit code, or error).
- `review_task(engine, site, task, model_alias, workdir, log_dir, *, check_summary="") -> Verdict`: `ask_verdict` with `build_review_prompt` and `site.limit("review_timeout_s")`.

**Prompt content** (`review.md`, English): you are a strict reviewer; you cannot edit; inspect the working folder; for each acceptance criterion decide met / not met with the evidence (file and line); the work fails if any criterion is not met or a deliverable is missing; do not trust claims, look at the files; then the fixed ending format.

**Tests** with a fake engine object: pass; fail with reasons; malformed then well-formed on retry (two calls); malformed twice; engine timeout; verdict only present in `raw_stdout`; prompt contains every criterion and the format.

### W1-08 gitsafe (assigned to agy)

**Files:** `llmmanager/gitsafe.py`, `tests/test_gitsafe.py`

**Spec:** design 5.7 safety rules, 5.12 (worktrees for `compete`).

**Produces**
- `RUN_BRANCH_PREFIX = "llmmanager/"`.
- `GitWorkspace(workdir: Path)` implementing every method of `contracts.GitWorkspaceProtocol`.
- `git_for(workdir: Path) -> Optional[GitWorkspace]`: None when `git` is not installed or `workdir` is not inside a work tree.

**Behavior**
- Call `git` with `subprocess` directly (argv lists, `cwd=workdir`, UTF-8, `errors="replace"`). A failing git command raises `GitError` with the command and stderr.
- `is_clean()`: no staged, unstaged or untracked changes (`git status --porcelain` empty).
- `start_run_branch(run_id, base=None)`: remember the current branch (or commit when detached); create and check out `llmmanager/<run_id>` from `base` or `HEAD`; if that branch already exists (a resumed run), just check it out. Returns the name.
- `commit_all(message)`: `git add -A`; nothing staged -> return `""`; commit, supplying `-c user.name=llmmanager -c user.email=llmmanager@localhost` only when the repository has no `user.email` configured. Returns the full hash.
- `save_patch(dest)`: a patch of all uncommitted changes including untracked files, without leaving anything staged. False (no file) when there is nothing.
- `discard_changes()`: `git reset --hard HEAD` and `git clean -fd` (ignored files are kept). Raises `GitError` unless the current branch starts with `RUN_BRANCH_PREFIX`.
- `finish_run()`: check out the remembered original branch; no-op when `start_run_branch` was not called.
- `unmerged_run_branches()`: local `llmmanager/*` branches not merged into the current `HEAD`, excluding the current branch.
- `add_worktree(path, branch)`: new worktree at `path` on new branch `branch` from the current commit. `remove_worktree(path, delete_branch=True)`: force-remove it and (optionally) delete its branch.
- `apply_patch(patch)`: apply a patch produced by `save_patch`; conflict -> `GitError`.
- Never pushes, never touches remotes, never commits on a branch that does not start with the prefix except through `commit_all` when the caller is on a run branch (if the current branch lacks the prefix, `commit_all` raises `GitError`).

**Tests** on throwaway repositories in temp folders (configure a local identity for the test repos; skip the whole module when git is not installed): clean / dirty detection incl. untracked; branch start, resume, finish returns to the original branch; commit returns a hash and "" when nothing changed; commit works with no identity configured (use `GIT_CONFIG_GLOBAL`/`GIT_CONFIG_NOSYSTEM` pointing at empty files to simulate); patch contains tracked edits and new files and leaves nothing staged; `discard_changes` refuses on a normal branch and on a run branch removes edits and new files but keeps ignored files; `commit_all` refuses on a normal branch; unmerged branch listing; worktree add / remove; `apply_patch` of a saved patch reproduces the files; `git_for` on a non-repository returns None. The user's original branch never gains a commit in any test.

### W1-09 runstate and report

**Files:** `llmmanager/runstate.py`, `llmmanager/report.py`, `tests/test_runstate.py`, `tests/test_report.py`

**Spec:** design 5.9.

**Produces**
- `runstate.new_run_id(now: Optional[datetime] = None) -> str`: `YYYYMMDD-HHMMSS`.
- `runstate.RunDir(runs_root: Path, run_id: str)`: `.run_id`, `.path`; `ensure() -> None`; `task_dir(task_id) -> Path`; `attempt_dir(task_id, number) -> Path` (`<task>/attempt-<n>`; both created on demand); `save_state(state: dict) -> None` / `load_state() -> dict` (`state.json`, written atomically via a temp file and `os.replace`; `{}` when missing); `append_result(result: TaskResult) -> None` (one JSON line appended to `results.jsonl`); `read_results() -> List[dict]`; `write_text(name, text) -> Path`.
- `runstate.list_runs(runs_root) -> List[str]` (sorted run ids; `[]` when the folder is missing); `runstate.latest_run(runs_root) -> Optional[RunDir]`.
- `report.build_report(run: RunDir) -> str`: Korean Markdown: run id, counts of passed / failed / skipped / error, a table (task, status, strategy, attempts, models per attempt, duration), a "실패 원인" section with each failed task's reason and last attempt failure, a "병합할 브랜치" section listing distinct non-empty `branch` values, and the path of the run folder.
- `report.build_status(run: RunDir) -> str`: a few ASCII lines (run id, state `status` value, counts).

**Tests**: ids; state round trip and atomic write; results append/read with a `TaskResult` carrying attempts; `latest_run`; report text for a mixed run contains each task id, the Korean section headings, counts and branch; empty run report says there are no results.

### W1-10 single strategy

**Files:** `llmmanager/strategies/__init__.py`, `llmmanager/strategies/single.py`, `tests/test_strategy_single.py`

**Spec:** design 5.7 steps 1-4.

**Produces**
- `strategies.get_strategy(name: str)`: returns `llmmanager.strategies.<name>.execute` via `importlib` (lazy); unknown name or missing module -> `LlmManagerError("unknown strategy: ...")`. No registry list to edit: other tasks only add their module file.
- `strategies.task_workdir(task: Task, default: Path) -> Path` (task.workdir when set, else default; relative workdirs resolve against `default`).
- `single.execute(task, ctx, workdir, task_dir) -> TaskResult`.

**`single.execute` behavior**
- Attempt models: `ctx.site.attempt_order()`.
- Attempt n, model m: mode is `MODE_FRESH` for the first attempt. For later attempts: same model as the previous attempt -> `MODE_FIX`; different model -> if `ctx.git_for(workdir)` returns a workspace: `save_patch(task_dir/"attempt-<n-1>.patch")`, `discard_changes()`, `MODE_FRESH`; no git -> `MODE_FIX`.
- Brief: `brief.worker_brief(task, mode=..., feedback=<previous failure text>, attempt=n)`. Run `ctx.engine.run_agent(agent=AGENT_WORKER, model_alias=m, prompt=brief, workdir=workdir, timeout_s=site.limit("execute_timeout_s"), log_dir=task_dir/"attempt-<n>")`. For a model whose `thinking` is `"toggle"` pass `variant="think"`.
- Engine not ok -> attempt fails with feedback describing it (timed out / exit code / error and the tail of the output); still run the checks, because the work may be complete even if the agent process ended badly: if the checks (and review) pass, the attempt passes.
- Checks: `ctx.checker(task, workdir)`; save `report.summary()` to `attempt-<n>/checks.txt`. Failure feedback = that summary.
- Review, only when checks passed and `task.criteria` is non-empty: reviewer model = `site.role_model("review", worked_by=m)`; `ctx.reviewer(task, reviewer_model, workdir, attempt_dir/"review")`. Failure feedback = "Reviewer findings:" plus the reasons.
- First passing attempt -> `TaskResult(status=STATUS_PASSED)`. All attempts used -> `STATUS_FAILED` with `reason` = the last failure's first line. Every attempt is recorded as an `AttemptRecord`. An unexpected exception from a collaborator -> `STATUS_ERROR` with the message (do not swallow `KeyboardInterrupt`).

**Tests** with a fake engine, checker, reviewer and git: pass on first attempt (no review when no criteria; review called with the opposite model when criteria exist); fail-then-pass with fix mode and feedback in the second brief; model switch with git saves a patch, discards and uses fresh mode; model switch without git uses fix mode; engine failure but checks pass -> passed; all attempts fail -> failed with records and reason; reviewer fail feeds reasons into the next brief; collaborator exception -> error status; `get_strategy("single")` works and an unknown name raises.

### W1-11 runner

**Files:** `llmmanager/runner.py`, `tests/test_runner.py`

**Spec:** design 5.7 (step 5, safety rules, pre-run check is NOT in this module).

**Produces**
- `RunOptions` dataclass: `base: Optional[str] = None`, `only_ids: Optional[List[str]] = None`, `stop_on_failure: bool = False`, `default_workdir: Path = Path(".")`.
- `run_queue(ctx: RunContext, queue, recorder, options: RunOptions, *, get_strategy=None) -> List[TaskResult]`.
  - `queue`: object with `ready_in_order()`, `done_ids()`, `unmet_dependencies(task, satisfied)`, `move(task, state)`, `errors` (the `Queue` of W1-04; faked in tests).
  - `recorder`: object with `append_result(result)` and `save_state(dict)` (the `RunDir` of W1-09; faked in tests). Task folders are `ctx.run_dir / "tasks" / <task id>`.
  - `get_strategy` defaults to a lazy import of `llmmanager.strategies.get_strategy`.

**Behavior**
- Tasks: `queue.ready_in_order()`, filtered by `only_ids` when given. Invalid task files in `queue.errors` are logged through `ctx.log` and do not stop the run.
- Dependencies: `satisfied = queue.done_ids() + ids passed in this run`. Unmet -> `STATUS_SKIPPED` with reason `waiting for: a, b`; the file stays in `ready`.
- Work folder per task: task.workdir (relative ones resolve against `options.default_workdir`) or `options.default_workdir`.
- Git, per distinct work folder, the first time a task uses it: `git = ctx.git_for(workdir)`. If a workspace is returned: when `not git.is_clean()` -> every task of that folder is `STATUS_SKIPPED` with reason `work folder has uncommitted changes` and nothing is touched; otherwise log `git.unmerged_run_branches()` as a warning when non-empty, then `git.start_run_branch(ctx.run_id, options.base)`.
- Execute: `get_strategy(task.strategy)(task, ctx, workdir, task_dir)`.
- After a pass with git: `commit = git.commit_all("llmmanager: <task id> <title>")`; set `result.branch` and `result.commit`. After a failure or error with git: `git.save_patch(task_dir/"failed.patch")` then `git.discard_changes()`.
- After a failure without git: the remaining tasks of that same work folder are `STATUS_SKIPPED` with reason `earlier task failed in a folder without git`.
- Queue moves: passed -> `done`, failed/error -> `failed`, skipped stays.
- `options.stop_on_failure`: after the first failed/error task, remaining tasks are skipped with reason `stopped after a failure`.
- Recording: `recorder.append_result` for every task as soon as it is settled; `recorder.save_state({"status": "running", ...})` at the start and `"finished"` at the end with counts.
- Always, also when an exception or `KeyboardInterrupt` escapes: call `finish_run()` on every git workspace that was started (in a `finally`), then re-raise.

**Tests** with fakes for everything: order and results; dependency skip and later satisfaction inside the same run; dirty folder skipped untouched; commit after pass sets branch/commit; failed task saves patch and discards; non-git failure skips the rest of that folder but not other folders; `stop_on_failure`; `only_ids`; `finish_run` called when a strategy raises `KeyboardInterrupt`; state saved as running then finished; two tasks in one repository start the run branch once.

### W1-12 refine strategy

**Files:** `llmmanager/strategies/refine.py`, `llmmanager/assets/prompts/critique.md`, `tests/test_strategy_refine.py`

**Spec:** design 5.12 `refine`.

**Produces** `execute(task, ctx, workdir, task_dir) -> TaskResult` (strategy `refine`).

**Behavior**
- `rounds = int(task.options.get("rounds", 3))`: the maximum number of work passes.
- Pass 1: worker (model `site.role_model("execute")`) with `worker_brief(task)`.
- After each pass: `ctx.checker(task, workdir)`; then a critic: the opposite model via `ctx.engine.run_agent(agent=AGENT_REVIEWER, ...)` with the critique prompt (fills `critique.md`: list blocking defects against goal and criteria, each with file and evidence; non-blocking remarks separately; end with the `brief.REVIEW_FORMAT` ending where PASS means "no blocking defect"); parse with `verdict.parse_verdict` (text, then raw stdout). Save `critique-<n>.md`.
- Pass is accepted when checks pass and the critic verdict is PASS -> `STATUS_PASSED`. Otherwise the next pass is a `MODE_FIX` worker brief whose feedback is the failing check summary plus the critic's reasons. A malformed critic verdict counts as FAIL with reason "critique had no verdict".
- No acceptance within `rounds` passes -> `STATUS_FAILED`. One `AttemptRecord` per pass (`review_ok` = critic verdict). `extra["rounds_used"]`.

**Tests** with fakes: accepted on pass 1; rejected then accepted (second brief is fix mode and contains the critic's reasons); checks failing keeps iterating even when the critic passes; exhausted rounds -> failed; `rounds` option honoured; critic runs on the opposite model.

### W1-13 vote strategy

**Files:** `llmmanager/strategies/vote.py`, `llmmanager/assets/prompts/vote.md`, `tests/test_strategy_vote.py`

**Spec:** design 5.12 `vote`.

**Produces** `execute(task, ctx, workdir, task_dir) -> TaskResult` (strategy `vote`); `normalize_answer(text: str) -> str` (casefold, collapse whitespace, strip surrounding punctuation and quotes).

**Behavior**
- `samples = int(task.options.get("samples", 3))`. Sample i uses model `("strong", "fast")[i % 2]`.
- Each sample is an independent `AGENT_REVIEWER` session (read-only) with the vote prompt (fills `vote.md`: investigate the question in the working folder, give short reasoning, end with one line `ANSWER: <short answer>`; answer with a single word or number when the question allows). Timeout `review_timeout_s`. Log dir `task_dir/sample-<i>`.
- Samples run concurrently, at most `site.limit("concurrency")` at a time (`concurrent.futures.ThreadPoolExecutor`).
- Answer = `verdict.parse_marker(text or raw_stdout, "ANSWER")`; a sample without one is invalid.
- Majority = an identical normalized answer in more than half of ALL requested samples. Majority -> `STATUS_PASSED`; else `STATUS_FAILED` with reason `no agreement` and `extra["needs_human"] = True`.
- Always write `task_dir/answer.md` (Korean headings): the question, the decision or "합의 없음", the tally table, and each sample's model, answer and reasoning text. When the task has exactly one deliverable and there is a majority, also write the winning answer text to that path under `workdir`.
- `extra["answer"]`, `extra["tally"]` (answer -> count). One `AttemptRecord` per sample.

**Tests** with a fake engine (thread-safe): unanimous; 2 of 3; three different answers -> failed and needs_human; a sample without an ANSWER line; normalization merges `"Yes."` and `yes`; concurrency limit respected (fake engine records the maximum simultaneous calls); deliverable written; models alternate.

### W1-14 panel strategy

**Files:** `llmmanager/strategies/panel.py`, `llmmanager/assets/prompts/panel.md`, `tests/test_strategy_panel.py`

**Spec:** design 5.12 `panel`.

**Produces** `execute(task, ctx, workdir, task_dir) -> TaskResult` (strategy `panel`); `run_panel(task, ctx, workdir, log_dir) -> Tuple[bool, List[str], str]` (all lenses passed, merged failure reasons, Markdown text of the panel report).

**Behavior**
- Lenses: `task.options["lenses"]` (comma-separated) or default `correctness, edge-cases, simplicity`. Each lens has a one-paragraph instruction in the prompt (unknown lens names get a generic "review with a focus on <name>").
- `run_panel`: one `AGENT_REVIEWER` session per lens, concurrently (limit `concurrency`), models alternating strong / fast by lens index, prompt from `panel.md` (task block, lens instruction, `REVIEW_FORMAT`). Verdict per lens via `parse_verdict` (malformed = FAIL). Writes `<log_dir>/panel.md` (Korean headings): per lens the model, verdict and reasons.
- `execute` with `task.options.get("review_only") == "1"`: no work is done; run checks (when the task has any) and `run_panel`; passed iff both pass. One `AttemptRecord`.
- `execute` otherwise: the same attempt loop as the single strategy (attempt order, fix / fresh modes with git patch-and-discard on a model switch, checks, feedback), but the cross-review step is `run_panel`, run when checks pass, regardless of whether the task has criteria. Implement the loop in this file; do not import `strategies.single`.

**Tests** with fakes: all lenses pass; one lens fails -> next attempt gets that lens's reasons; custom lenses; malformed lens output; review-only mode makes no worker call; concurrency limit respected; `panel.md` written.

### W1-15 compete strategy

**Files:** `llmmanager/strategies/compete.py`, `llmmanager/assets/prompts/compare.md`, `tests/test_strategy_compete.py`

**Spec:** design 5.12 `compete`.

**Produces** `execute(task, ctx, workdir, task_dir) -> TaskResult` (strategy `compete`).

**Behavior**
- `n = int(task.options.get("candidates", 2))`. Candidate i (letters A, B, C ...): model `("strong", "fast")[i % 2]`; approach hint i from `["Take the simplest direct approach.", "Take the most robust approach: handle edge cases first.", "Make the smallest possible change."]` (cycled).
- Workspace per candidate: `git = ctx.git_for(workdir)`. With git: `git.add_worktree(task_dir/"cand-<L>"/"wt", "llmmanager/<run_id>-<task id>-<L>")`. Without git: an empty folder `task_dir/"cand-<L>"/"work"`.
- Candidates run concurrently (limit `concurrency`): `AGENT_WORKER` with `worker_brief(task, hint=...)` in the candidate workspace, then `ctx.checker(task, candidate_workspace)`. Engine or checker exceptions fail that candidate only.
- Passing candidates = checks passed. None -> `STATUS_FAILED` (`reason` "no candidate passed the checks"). One -> it wins. Two or more -> comparison: an `AGENT_REVIEWER` session on the strong model in `task_dir` with `compare.md` filled with the task block and, per candidate letter only (no model names), its folder path and a file summary (for git worktrees: the patch text from `ctx.git_for(candidate_ws).save_patch(...)` cut to 20000 characters; without git: the list of files with sizes); it must write pros and cons per candidate and end with `WINNER: <letter>`. Parsed with `verdict.parse_marker`; an unparseable or unknown letter -> the first passing candidate wins and `extra["judge"] = "unparseable"`. Write `task_dir/comparison.md` (Korean headings): candidates, models (revealed here), check results, the judge's text, the winner.
- `task.options.get("pick") == "human"` with two or more passing candidates: write `comparison.md`, keep candidate patches, apply nothing, return `STATUS_FAILED` with reason `awaiting human pick` and `extra["needs_human"] = True`.
- Applying the winner: with git: `save_patch(task_dir/"cand-<L>.patch")` in every candidate worktree (before removal), then `ctx.git_for(workdir).apply_patch(winner patch)`; without git: copy the winner's files into `workdir`, keeping relative paths. Then remove every worktree (`remove_worktree(path, delete_branch=True)`), also on failure paths (`finally`).
- If the task has criteria, run `ctx.reviewer(task, <opposite of winner's model>, workdir, task_dir/"review")` after applying; a FAIL makes the result `STATUS_FAILED` with the reasons (the runner will then roll the folder back).
- `extra`: `winner`, `winner_model`, `candidates` (letter -> model, checks ok). One `AttemptRecord` per candidate.

**Tests** with fakes (fake git records calls and returns candidate folders): two pass -> judge picks B -> B's patch applied, both worktrees removed; one passes -> no judge call; none pass; judge output unparseable; `pick=human`; non-git mode copies winner files; candidate engine exception isolated; worktrees removed when applying fails; criteria review failing fails the task; judge prompt contains letters but no model ids.

### W1-16 render: OpenCode

**Files:** `llmmanager/render/opencode.py`, `llmmanager/assets/opencode/**`, `tests/test_render_opencode.py`

**Spec:** design 5.4, 5.5 (OpenCode), 5.11, appendix 7 "OpenCode 2". Research file section "OpenCode 2".

**Produces** `build(site) -> List[Artifact]`.

**Artifacts**
1. `opencode/opencode.jsonc` - `KIND_JSON_MERGE`, `dest = site.paths["opencode_config"]`, `managed` = the dict below, `content` = a `// llmmanager ...` header comment block containing `site.fingerprint_line()`, followed by the dict as indented JSON.
   - `$schema`: `https://opencode.ai/config.json`.
   - `model`: `site.opencode_model_ref(site.role_model("execute"))`.
   - `providers`: one entry per `site.providers()`: `name`, `package: "@opencode/ai/providers/openai-compatible"`, `settings: {baseURL, apiKey: "{env:<api_key_env>}"}` (omit `apiKey` when no env name), `models`: key = alias, value = `{modelID, name, capabilities: {tools: true, input: ["text"] or ["text","image"], output: ["text"]}, limit: {context, output}, body: {...}, variants: [...]}`.
     - `body` = the model's `sampling` dict, plus `chat_template_kwargs: {enable_thinking: false}` when `thinking == "off"`.
     - `variants` only when `thinking == "toggle"`: `think` (`body.chat_template_kwargs.enable_thinking = true`), `fast` (`enable_thinking = false`), and for `family == "nemotron"` also `medium` (`enable_thinking = true, medium_effort = true`).
   - `agents`: `build` and `plan` -> `{model: <plan/execute role ref, with #think when that model toggles>}`; `explore` -> explore role; `title` -> title role; `compaction` -> compaction role. Do NOT set `system` on built-in agents.
   - `instructions`: `["<opencode_dir>/llmm-protocol.md"]` (the `~` form from `site.paths`).
   - `compaction`: `{auto: true, buffer: "20%"}`.
   - `permissions` (global, appended to the user's): ask for `external_directory *`; deny `shell` for `git push *`, `git reset --hard *`, `git clean *`, `rm -rf /*`, `sudo *`.
2. `opencode/llmm-protocol.md` - `KIND_OWNED`, dest `<opencode_dir>/llmm-protocol.md`: the work protocol for interactive use (design 5.11): plan in 3-5 lines first; one step at a time; run the check after each change; never claim done without showing check output; after two failed fixes stop and report; before declaring done call the `llmm-reviewer` subagent; use `/llmm-verify`. Starts with an HTML comment holding the fingerprint line.
3. `opencode/agents/llmm-worker.md`, `llmm-reviewer.md`, `llmm-planner.md` - `KIND_OWNED`, dest `<opencode_dir>/agents/<name>.md`. YAML frontmatter exactly in the verified V2 form (`description`, `mode`, `model`, `steps`, `permissions` list of `action`/`resource`/`effect`), then the system prompt body from the assets.
   - worker: `mode: primary`, model = execute role ref, `steps: site.limit("agent_steps")`, permissions: deny the same shell patterns as global.
   - reviewer: `mode: all`, model = `site.opencode_model_ref("fast")` (the harness overrides the model per call with `--model`), permissions: deny `edit *`; shell allowed (it may run read-only commands and tests).
   - planner: `mode: primary`, model = plan role ref, permissions: deny `shell *`; `edit` denied for `*` then allowed for `*queue/draft/*` (last match wins).
4. `opencode/commands/llmm-spec.md`, `llmm-split.md`, `llmm-verify.md`, `llmm-review.md` - `KIND_OWNED`, dest `<opencode_dir>/commands/<name>.md`, in the verified command file format (frontmatter `description`, optional `agent`, `subagent`; body template using `$ARGUMENTS`).
   - `/llmm-spec <request>`: turn the request into a short spec (goal, non-goals, deliverables, check commands, acceptance criteria) and stop for the user to confirm.
   - `/llmm-split <spec file>`: `agent: llmm-planner`; write one task file per unit of work into `queue/draft/` in the task format (include the format in the template).
   - `/llmm-verify <task file>`: body runs ``!`python -m llmmanager verify $ARGUMENTS` `` and asks the agent to explain each failing check and fix it.
   - `/llmm-review <task file or description>`: `agent: llmm-reviewer`, `subagent: true`; review against the criteria with the fixed ending format.

**Assets** you write (English, for weak models, concise): the three agent system prompts, the protocol, the four command templates. Use `{{name}}` placeholders with `llmmanager.assets.fill` where values come from the site.

**Tests**: with `make_site()`: artifact list and kinds; `managed` is JSON-serializable and equals the JSON part of `content`; fingerprint line present in every artifact's content; one provider vs two providers; variants only for toggle models and `medium` only for nemotron; `enable_thinking: false` body for an `off` model; image capability follows `image_input`; `apiKey` omitted without env name; compaction role follows `site.role_model("compaction")`; agent frontmatter parses as the expected simple YAML (write a tiny line-based check, no YAML library); reviewer denies edit; planner edit rules end with the allow rule; no artifact contains a key outside the allowed set (assert the exact top-level key set of `managed`).

### W1-17 render: Hermes

**Files:** `llmmanager/render/hermes.py`, `llmmanager/assets/hermes/**`, `tests/test_render_hermes.py`

**Spec:** design 5.4, 5.5 (Hermes), 5.13 (Hermes via `hermes config set`), appendix 7 "Hermes". Research file section "Hermes".

**Produces** `build(site) -> List[Artifact]`.

**Artifacts**
1. `hermes/config.yaml` - `KIND_HERMES_SET`, `dest = <hermes_dir>/config.yaml`, `managed` = ordered `List[HermesSetting]`, `content` = a human-readable YAML rendering of the same settings (hand-formatted nested YAML with `#` comments for `note`s and a first comment line with the fingerprint) for people who prefer to merge by hand.
   - `model.provider = "custom"`, `model.default = <strong model_id>`, `model.base_url`, `model.key_env` (only when set), `model.context_length = <strong context>`.
   - When the two models are on different providers: `providers.<fast provider_id>.base_url`, `.key_env`, `.api_mode = "chat_completions"` (`verified=False`, note: field names differ between docs pages; check with `hermes config check`).
   - `auxiliary.<task>.model` and `auxiliary.<task>.base_url` (and `.api_key` omitted; note to set the key through the env var) for `vision` (vision role), `web_extract` (explore role), `session_search` (explore role), `title_generation` (title role), `compression` (compaction role).
   - `compression.enabled = true`, `compression.threshold = 0.75` (note: Hermes floors models under 512K context at 0.75), `compression.protect_last_n = 20`.
   - `delegation.model = <delegate role model_id>`, `delegation.base_url`, `delegation.max_iterations = site.limit("hermes_delegation_max_iterations")`, `delegation.max_concurrent_children = site.limit("concurrency")`: all four `verified=False` (keys read from a summary only).
   - `agent.max_turns = site.limit("hermes_max_turns")`, `agent.tool_use_enforcement = true`.
   - `skills.external_dirs = [site.paths["skills_dir"]]` (`verified=False`, note: list values through `hermes config set` are not confirmed; if it is refused add it by hand).
   - If the compaction role resolves to a model whose context is smaller than the strong model's, do not emit it for compression; the site model already prevents this via `role_model("compaction")`, assert it in a test.
2. `hermes/skills/llmmanager-run/SKILL.md` - `KIND_OWNED`, dest `<hermes_dir>/skills/llmmanager/llmmanager-run/SKILL.md`. Frontmatter `name`, `description`, `version`. Body (English): when asked to run the queue or the nightly job: run exactly `python -m llmmanager run` in the given folder, wait for it, then run `python -m llmmanager report`, and relay the report summary in Korean; do not rewrite task files; do not retry by hand; if the command fails to start, report the error text.
3. `hermes/cron-examples.md` - `KIND_DOC` (Korean): `hermes cron create` examples using the verified syntax (`"0 22 * * 1-5"` schedule, prompt, `--skill llmmanager-run`, `--workdir <absolute path>`), the note that the gateway must be running, and the one-shot form `hermes -z "<prompt>"`.
4. `hermes/SOUL-addendum.md` - `KIND_DOC` (English text the user may append to `~/.hermes/SOUL.md`): the weak-model work protocol in 8-10 lines.

**Tests**: settings list contains each expected key with the value from the site; unverified keys are flagged; one-provider site emits no `providers.*`; two-provider site does; YAML content contains the fingerprint and every key path; skill frontmatter fields; cron doc contains `--skill llmmanager-run` and `--workdir`; values are plain JSON types.

### W1-18 render: OmO Native

**Files:** `llmmanager/render/omo.py`, `llmmanager/assets/omo/**`, `tests/test_render_omo.py`

**Spec:** design 5.5 (OmO Native), appendix 7 "OmO Native". Research file section "OmO Native".

**Produces** `build(site) -> List[Artifact]`.

**Artifacts**
1. `omo/omo.jsonc` - `KIND_JSON_MERGE`, `dest = <omo_dir>/omo.jsonc`, `managed` = dict, `content` = header comment with the fingerprint line + JSON.
   - `$schema`: the documented schema URL.
   - `model_profile`: `site.omo_model_ref("strong")`.
   - `agents`: `explore` and `librarian` -> `{models: [fast ref, strong ref]}`; `plan-consultant` -> `{models: [strong ref], reasoning: "high"}`; `plan-reviewer` -> `{models: [strong ref], reasoning: "high"}` (the docs warn that a small fast model rubber-stamps plans).
   - `categories`: `quick` -> `{models: [fast ref, strong ref]}`; `unspecified-low`, `unspecified-high`, `deep-low`, `deep-high`, `ultrabrain`, `architect`, `artistry`, `visual-engineering`, `writing` -> `{models: [strong ref, fast ref]}`, with `reasoning: "high"` on `deep-high`, `ultrabrain`, `architect`. Omit `reasoning` entirely when the strong model's `thinking` is not `"toggle"`.
   - `task`: `{default_concurrency: site.limit("concurrency")}`.
2. `omo/SETUP.md` - `KIND_DOC` (Korean): OmO Native needs the two models registered first (`omo setup`, or the engine's `models.json` + `/login`), because the key names of `models.json` are not documented and llmmanager does not write it; the `provider/model` references used in `omo.jsonc` (print them) must match what was registered, or be overridden with `omo.refs` in the site file; verify with `omo doctor --models`; the interactive default model is set with `/model` or `settings.json` (`defaultProvider` / `defaultModel`); the documented caveat that models outside OmO's supported list run on the generic prompt.

**Tests**: every built-in agent (4) and category (10) is overridden; refs follow `site.omo_model_ref` and `omo.refs` overrides; `reasoning` omitted for a non-toggle strong model; concurrency from the site; `managed` equals the JSON part of `content`; exact top-level key set; SETUP.md contains both refs and `omo doctor --models`.

### W1-19 render: shared skills and templates

**Files:** `llmmanager/render/shared.py`, `llmmanager/assets/skills/**`, `llmmanager/assets/templates/AGENTS.md`, `tests/test_render_shared.py`

**Spec:** design 5.11, 5.12 (skills table). Research file: skill locations (OpenCode reads `~/.agents/skills`; Hermes via `skills.external_dirs`; OmO Native state folder `~/.omo/agent/skills/`).

**Produces** `build(site) -> List[Artifact]`.

**Artifacts**
- For each of the 8 skills (names in "Fixed names"): `skills/<name>/SKILL.md` - `KIND_OWNED`, agent `skills`, dest `<skills_dir>/<name>/SKILL.md`; and a second artifact with the same content, agent `omo`, relpath `omo/skills/<name>/SKILL.md`, dest `<omo_dir>/agent/skills/<name>/SKILL.md`.
- `templates/AGENTS.md` - `KIND_DOC`: a project rules template to copy into a repository (sections to fill: build command, test command, lint command, forbidden actions, folder map, exact tool-argument reminders) with the weak-model work rules pre-written.

**Skill file format**: frontmatter `name` (the skill name) and `description` (one sentence saying when to use it; required by all three agents); body English, under 60 lines, imperative, numbered steps. Each strategy skill (`llmm-compete`, `llmm-refine`, `llmm-vote`, `llmm-panel-review`): section 1 "Use the tool" with the exact CLI line from "Fixed names" and how to write the small task file it needs (show a minimal example); section 2 "Without the tool" giving the same procedure as plain steps the agent can follow itself. `llmm-stepwise`: write the plan as text, do one step, check it, repeat, then re-read the original request in a fresh look and compare. `llmm-split`: how to cut a request into task files (one deliverable each, each with a check command or criteria) and the task file format. `llmm-debug`: reproduce, read the full error, one hypothesis at a time, smallest change, re-run; stop after two failed fixes and report. `llmm-verify-before-done`: run the checks, show the output, call the reviewer, only then say done.

**Tests**: 16 skill artifacts (8 names x 2 destinations) with correct dests; every SKILL.md starts with frontmatter holding `name` equal to its folder and a non-empty `description`; strategy skills contain their exact CLI line; bodies are under 60 lines; template is a DOC artifact.

### W1-20 render orchestration and INSTALL.md

**Files:** `llmmanager/render/__init__.py`, `llmmanager/render/installdoc.py`, `llmmanager/commands/render.py`, `tests/test_render_all.py`

**Spec:** design 5.5 (common), 5.13.

**Produces**
- `render_all(site, builders: Optional[Sequence[Callable[[Site], List[Artifact]]]] = None) -> List[Artifact]`: default builders are `render.opencode.build`, `render.hermes.build`, `render.omo.build`, `render.shared.build`, imported lazily inside the function; appends the INSTALL.md artifact from `installdoc.build`. Raises `LlmManagerError` when two artifacts share a `relpath` or two installable artifacts share a `dest`.
- `write_out(artifacts, out_dir: Path) -> List[Path]`: writes every artifact's `content` to `out_dir/relpath` (UTF-8, `\n`), creating folders; returns the paths.
- `installdoc.build(site, artifacts) -> Artifact` (`KIND_DOC`, relpath `INSTALL.md`, Korean): what each file is and where it goes (table from the artifacts: relpath, dest, kind in plain words), the recommended way (`python -m llmmanager install --dry-run` then `install`), the manual way, the check commands (`hermes config check`, `omo doctor --models`, an `opencode run --agent llmm-worker ...` smoke call), a "사내 확인 필요" list built from every artifact `note` and every unverified `HermesSetting`, and the restore command.
- Command `render` (`--site`, `--out`, default `out`): prints the written paths count and the out folder; exit 0.

**Tests** with fake builders returning small artifacts: duplicate relpath / dest detection; files written with `\n`; INSTALL.md lists every artifact and every note; command writes into a temp `--out` using a temp site file (monkeypatch the default builders through the `builders` hook or `unittest.mock.patch`).

### W1-21 install subsystem (assigned to agy)

**Files:** `llmmanager/jsonc.py`, `llmmanager/install/__init__.py`, `llmmanager/install/manifest.py`, `llmmanager/install/backup.py`, `llmmanager/install/jsonmerge.py`, `llmmanager/install/hermesset.py`, `llmmanager/commands/install.py`, `llmmanager/commands/restore.py`, `tests/test_jsonc.py`, `tests/test_install_core.py`, `tests/test_install_apply.py`

**Spec:** design 5.13 (read it fully; it is the requirement).

**Produces**
- `jsonc.loads(text) -> Any`: JSON with `//` and `/* */` comments, trailing commas and a BOM (comment markers inside strings are data). Raises `ValueError`. `jsonc.dumps(obj, header_lines: Sequence[str] = ()) -> str`: `// ` comment lines, then 2-space JSON, `ensure_ascii=False`, trailing newline.
- `manifest.Manifest`: persisted at `<state_dir>/manifest.json` (`state_dir` from the site paths). Records, per install: tool version, site fingerprint, time, owned files (`dest` -> sha256 of the installed content), and per shared file the managed subtree that was written (`dest` -> managed dict) and the hermes keys that were set. `load(path) -> Manifest` (empty when missing), `save()`.
- `backup.create_backup(files: Sequence[Path], backups_root: Path, *, label: str) -> Path`: copies each existing file into `<backups_root>/<timestamp>-<label>/` preserving its path under a root-anchored layout and writes an index file mapping backup copies to original locations (including which listed files did not exist, so restore can remove files that the install created). `backup.list_backups(backups_root) -> List[str]`; `backup.restore_backup(backup_dir: Path) -> List[Path]`: puts every file back and deletes files that did not exist before.
- `jsonmerge.merge_managed(existing: Any, managed: dict, previous: Optional[dict]) -> Tuple[dict, List[str]]`: returns the merged document and a list of human-readable changes. Rules: dicts merge recursively; a scalar under a managed key is replaced (reported when the old value differed); lists are merged as "user items + our items": remove items equal to those in `previous` at the same key path, then append our items that are not already present; keys that were in `previous` but are no longer in `managed` are removed if their current value still equals the previous managed value; keys the user owns are untouched.
- `hermesset.apply_settings(settings: Sequence[HermesSetting], run: RunCommand, *, hermes_cmd: str = "hermes") -> List[SetResult]` where `SetResult(key, ok, message)`: one `hermes config set <key> <value>` call per setting (booleans as `true`/`false`, lists as a JSON literal); a refused key is recorded and does not stop the rest. `hermesset.is_available(run, hermes_cmd="hermes") -> bool`.
- `install.plan_install(site, artifacts, *, only: Optional[Sequence[str]] = None, env=None) -> InstallPlan`: resolves destinations with `site.expand_path`/`LLMMANAGER_HOME`, reads existing files, loads the manifest, and produces a list of actions: `write` owned file (new / replace / replace-modified-by-user), `delete` owned file that an earlier install wrote and this one no longer ships, `merge` JSON file (with the change list), `hermes-set` (keys), `skip` (with the reason: agent not selected by `only`; target tool folder absent, i.e. the agent is not installed, detected by the absence of its config directory unless the artifact is for `skills`; existing JSON file unparseable). `InstallPlan.describe() -> str` (ASCII) for `--dry-run`.
- `install.apply_install(plan, *, run: Optional[RunCommand] = None) -> InstallResult`: backs up every file it will touch or delete (one backup folder under `<state_dir>/backups/`), performs the actions, runs the hermes settings, runs `hermes config check` and `omo doctor --models` when those tools exist and records their output, updates the manifest, and returns what was done, what was skipped and why, which user-modified owned files were replaced, and the backup folder.
- Commands: `install` (`--site`, `--dry-run`, `--only a,b`); `restore` (`--site`, `--list`, `--backup NAME`; default restores the latest backup). `install` renders artifacts by lazily importing `llmmanager.render.render_all`; accept an injected renderer in the function the command calls so tests can pass fake artifacts.

**Behavior that must hold**
- Idempotent: running install twice in a row leaves the files byte-identical after the second run and the second plan reports no content changes.
- An existing JSON/JSONC config that cannot be parsed is never overwritten: the action is `skip` with a clear reason and the rest of the install continues.
- User keys and user list items in shared files survive any number of installs; removing a managed key in a newer version removes it from the file only if the user did not change it.
- Owned files that the user edited (hash differs from the manifest) are backed up and replaced, and listed in the result.
- Files not in the manifest are never deleted.
- `--dry-run` writes nothing at all (no backup folder, no manifest).
- A missing `hermes` command: hermes settings are skipped with a message that points to `out/hermes/config.yaml` for manual merging.
- The merged JSON file is written with the artifact's header comment lines (fingerprint) at the top.

**Tests** (temp folders, `LLMMANAGER_HOME` redirect, fake `run`): jsonc cases (comments in strings, nested trailing commas, block comments, BOM, invalid input); manifest round trip; backup + restore including deletion of files created by the install; every `merge_managed` rule; hermes value formatting, a refused key, missing hermes; first install into an empty home; install over a pre-existing user config keeps user keys and list items; second install is a no-op; upgrade that drops a managed key and an owned file; user-modified owned file is replaced and reported; unparseable JSON skipped; `--only`; agent folder absent -> skipped; `--dry-run` writes nothing; `restore` returns the home to the pre-install state byte for byte.

### W1-22 planner

**Files:** `llmmanager/planner.py`, `llmmanager/assets/prompts/plan.md`, `tests/test_planner.py`

**Spec:** design 5.8.

**Produces**
- `PlanOutcome` dataclass: `created: List[Path]`, `invalid: List[Tuple[Path, str]]`, `engine_ok: bool`, `message: str`.
- `plan_request(engine, site, request_text: str, queue_root: Path, *, workdir: Path, log_dir: Path, parse: Optional[Callable[[str, Path], Task]] = None) -> PlanOutcome`; `parse` defaults to a lazy import of `llmmanager.taskfile.parse_task`.

**Behavior**
- Ensures `queue_root/draft` exists; notes the `.md` files already there.
- Runs `AGENT_PLANNER` on the plan-role model (`variant="think"` when that model toggles) in `workdir`, timeout `plan_timeout_s`, with the prompt from `plan.md`: the request text; the absolute draft folder; the exact task file format with one complete example; the rules: one deliverable per task, 3 to 10 tasks, each task has check commands or acceptance criteria, check commands are single commands without pipes or `&&`, file names `NNN-short-name.md` with ids equal to the file stem, `depends` lists earlier ids, the `workdir` frontmatter is the absolute path of the work folder, do not do the work itself, write only into the draft folder.
- After the session: every new `.md` file in draft is parsed; valid ones go to `created`, invalid ones to `invalid` with the error text (the files stay in draft for a human to fix). No new files -> `message` says so.

**Tests** with a fake engine that writes files into the draft folder: valid files listed; invalid file reported with its error; pre-existing drafts are not reported; engine failure with no files; prompt contains the draft path, the format example and the rules.

### W1-23 preflight and feedback

**Files:** `llmmanager/preflight.py`, `llmmanager/feedback.py`, `tests/test_preflight.py`, `tests/test_feedback.py`

**Spec:** design 5.7 "실행 전 사전 점검", 5.13 "피드백 묶음".

**Produces**
- `preflight.PreflightResult` dataclass: `ok: bool`, `message: str`.
- `preflight.check_installed(site, env=None) -> PreflightResult`: reads the file at `site.path("opencode_config", env)` as text and looks for `site.FINGERPRINT_MARKER` followed by a fingerprint. Missing file -> not ok ("OpenCode config not found ... run: python -m llmmanager install"); no marker -> not ok ("config was not installed by llmmanager"); different fingerprint -> not ok ("site file changed since the last install; run install again"); equal -> ok.
- `feedback.redact(text: str, site) -> str`: replaces the host part of every model `base_url` (and any other `http(s)://host[:port]` found) with `<host>`, any value of the API key environment variables that is present in the environment with `<key>`, the user's home directory path with `~`, and `Authorization`/`Bearer` tokens with `<key>`.
- `feedback.build_feedback(site, *, runs_root: Path, run_id: Optional[str] = None, tool_versions: Optional[Dict[str, str]] = None, probe_text: str = "", check_outputs: Optional[Dict[str, str]] = None, max_log_chars: int = 2000) -> str`: one plain-text bundle: llmmanager version, Python version and platform, `tool_versions`, a redacted summary of the site file (model ids, contexts, thinking modes, roles, limits, engine command; no URLs or keys), `probe_text`, `check_outputs`, and for the chosen (default: latest) run: the counts, the `results.jsonl` lines with task ids replaced by `task-1`, `task-2`, ... (task titles and reasons are kept out; statuses, strategies, attempt models, durations and the `failure` first lines are kept), and for each failed task the tail (`max_log_chars`) of the last attempt's `checks.txt` and `stderr.log` when present. The whole text passes through `redact`. Begins with a Korean note telling the user to read it before sharing and that task content and code are not included by default.
- Read run data through plain file access (`results.jsonl`, `state.json`, `tasks/<id>/attempt-<n>/...` under the run folder); do not import `runstate`.

**Tests**: preflight branches; redaction of hosts, keys present in a fake environment, home path, bearer tokens; bundle contains versions and counts, replaces task ids, omits base URLs and titles, includes failed-task log tails, and handles a runs folder with no runs.

---

# Wave 2 (after Wave 1 is merged; tasks run at the same time)

### W2-01 wiring and run commands

**Files:** `llmmanager/wiring.py`, `llmmanager/commands/run.py`, `llmmanager/commands/verify.py`, `llmmanager/commands/status.py`, `llmmanager/commands/report.py`, `llmmanager/commands/plan.py`, `llmmanager/commands/feedback.py`, `llmmanager/commands/strategy.py`, `tests/test_wiring.py`, `tests/test_e2e_run.py`, `tests/test_e2e_strategies.py`

- `wiring.build_context(site, run_dir, run_id, *, log=print) -> RunContext` with the real `Engine`, `checks.run_checks`, `review.review_task`, `gitsafe.git_for`.
- `run`: preflight (unless `--skip-preflight`), resume an interrupted run when the latest run's state is `running`, otherwise a new run id; `run_queue`; write `report.md`; exit 1 when any task failed or errored.
- `verify TASK.md`: checks only; prints the summary; exit 1 on failure.
- `status`, `report`, `plan`, `feedback` (collects tool versions with `--version` calls that are allowed to fail, and probe output unless `--no-probe`).
- `strategy.py` registers `compete`, `refine`, `vote`, `panel`: accept a task file, or a plain text request which is wrapped into a task (goal = the text, one criterion "The result fully addresses the request"); option flags override task options; `panel` sets `review_only=1`; runs outside the queue in a new run folder; prints where the result files are.
- End-to-end tests drive the real modules with `tests/fakes/fake_agent.py` as the engine command in a temp git repository and a temp non-git folder: pass first time; fail then pass with feedback visible in the second brief; review rejection; timeout; dependency skip; dirty repository refused; commit on the run branch and original branch untouched; failed task rolled back with patch saved; resume after an interruption; each strategy command once.

### W2-02 user documentation

**Files:** `README.md` (Korean), `CHANGELOG.md`, `docs/usage-ko.md`

Install and upgrade flow, daily use (interactive and queue), nightly Hermes run, choosing a strategy, writing task files, the feedback loop, what must be verified on site.

### W2-03 cross-review and fixes

Independent review of every Wave 1 module by a different model family than its author, findings verified, fixes applied by the module owner's side, then the full test suite under Python 3.9 and the newest Python.
