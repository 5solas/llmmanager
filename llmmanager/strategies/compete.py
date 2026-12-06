"""The compete strategy: several candidates work in parallel, one is kept.

Each candidate gets its own workspace (a git worktree, or an empty folder
when the work folder is not a repository), its own model and approach hint.
A worktree holds the whole repository, so a candidate works in the task's
folder inside its worktree, which is the worktree root only when the work
folder is the repository root.
Machine checks decide who may win, and only a candidate that changed
something can; a judge that sees only letters picks between those.
"""

from __future__ import annotations

import os
import re
import shutil
import string
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from llmmanager import assets, brief, verdict
from llmmanager.contracts import (
    AGENT_REVIEWER,
    AGENT_WORKER,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_COMPETE,
    AttemptRecord,
    EngineResult,
    GitWorkspaceProtocol,
    RunContext,
    Task,
    TaskResult,
)
from llmmanager.errors import GitError, LlmManagerError
from llmmanager.site import ALIAS_STRONG, ALIASES, THINKING_TOGGLE

BRANCH_PREFIX = "llmmanager/"
HINTS = (
    "Take the simplest direct approach.",
    "Take the most robust approach: handle edge cases first.",
    "Make the smallest possible change.",
)
SUMMARY_MAX_CHARS = 20000
INTERRUPT_POLL_S = 0.2  # how long the wait for the candidates may go without looking for Ctrl-C
JUDGE_UNPARSEABLE = "unparseable"  # the judge answered, but named no candidate it could pick
JUDGE_FAILED = "failed"  # the judge's process failed, so what it wrote decides nothing
NO_CHANGES = "made no changes"
RETRY_BRANCH_SUFFIXES = ("", "-2", "-3")  # tried in turn when a candidate's branch name is already taken
# The start of a WINNER value: markup, an optional "candidate", the letter, and the word after it if
# one follows directly. Whatever comes after that is the judge's reason and is not looked at.
_WINNER_RE = re.compile(r"\W*(?:(candidate)\s+)?([A-Z])(?![\w'])(?:\s+([A-Z']+))?", re.IGNORECASE)
# Words that may follow a bare letter and still leave it the name of a candidate ("B is simpler").
# Any other word makes the letter part of a sentence: "a tie", "I cannot decide".
_WINNER_LINK_WORDS = ("is", "was", "wins", "won", "because", "since", "as", "for", "due", "has")
# The letter written inside the brackets of the format example: "WINNER: <B>".
_BRACKETED_WINNER_RE = re.compile(r"^\s*[*_`]*WINNER[*_`]*\s*:\s*[*_`]*<\s*([A-Z])\s*>", re.IGNORECASE | re.MULTILINE)
_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")


@dataclass
class _Candidate:
    letter: str
    model: str
    hint: str
    workspace: Path  # where the candidate works and is checked
    worktree: Path | None = None  # git mode: the root of the candidate's worktree
    git: GitWorkspaceProtocol | None = None  # git mode: the workspace of that worktree
    base: str = ""  # git mode: the commit the worktree started from
    engine_ok: bool = False
    checks_ok: bool | None = None  # None: not run
    checks_text: str = ""
    review_ok: bool | None = None
    failure: str = ""
    duration_s: float = 0.0
    patch: Path | None = None  # git mode: the saved changes, None when there are none
    changed: bool = False  # it produced something that can be applied


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run competing candidates and keep the one that passes the checks and wins the comparison."""
    started = time.monotonic()
    result = TaskResult(task_id=task.id, status=STATUS_FAILED, strategy=STRATEGY_COMPETE)
    result.extra.update(winner="", winner_model="")
    candidates: list[_Candidate] = []
    try:
        _compete(task, ctx, Path(workdir), Path(task_dir), candidates, result)
    except Exception as exc:
        result.status = STATUS_ERROR
        result.reason = str(exc) or exc.__class__.__name__
    result.extra["candidates"] = {c.letter: {"model": c.model, "checks_ok": bool(c.checks_ok)} for c in candidates}
    result.attempts = [
        AttemptRecord(
            number=number,
            model_alias=c.model,
            engine_ok=c.engine_ok,
            checks_ok=c.checks_ok,
            review_ok=c.review_ok,
            duration_s=c.duration_s,
            failure=c.failure,
        )
        for number, c in enumerate(candidates, 1)
    ]
    result.duration_s = time.monotonic() - started
    return result


def _compete(
    task: Task, ctx: RunContext, workdir: Path, task_dir: Path, candidates: list[_Candidate], result: TaskResult
) -> None:
    count = int(task.options.get("candidates", 2))  # taskfile.validate_task has rejected bad values
    if not workdir.is_dir():
        # A folder that is missing is never a repository. Going on would create it and copy the winner
        # into it without a run branch, even when it was meant to be a folder inside a repository.
        raise LlmManagerError("work folder does not exist: %s" % workdir)
    git = ctx.git_for(workdir)
    below_root = Path()  # the work folder, relative to the root of its repository
    if git is not None:
        below_root = workdir.resolve().relative_to(Path(git.toplevel()).resolve())
    worktrees: list[Path] = []
    winner: _Candidate | None = None
    try:
        for index in range(count):
            letter = string.ascii_uppercase[index]
            folder = task_dir / ("cand-%s" % letter)
            worktree: Path | None = None
            cand_git: GitWorkspaceProtocol | None = None
            base = ""
            if git is not None:
                branch = "%s%s-%s-%s" % (BRANCH_PREFIX, ctx.run_id, task.id, letter)
                worktree = _add_worktree(git, folder / "wt", branch)
                worktrees.append(worktree)
                cand_git = ctx.git_for(worktree)
                if cand_git is None:
                    raise GitError("candidate worktree is not a git repository: %s" % worktree)
                # Read now: a candidate that commits its work moves the worktree off this commit.
                base = cand_git.head_commit()
                workspace = worktree / below_root
                # A work folder with nothing committed in it yet is missing from the checkout.
                workspace.mkdir(parents=True, exist_ok=True)
            else:
                workspace = folder / "work"
                if workspace.exists():
                    shutil.rmtree(workspace)
                workspace.mkdir(parents=True)
            candidate = _Candidate(letter, ALIASES[index % 2], HINTS[index % len(HINTS)], Path(workspace), worktree)
            candidate.git, candidate.base = cand_git, base
            candidates.append(candidate)

        limit = max(1, min(int(ctx.site.limit("concurrency")), count))
        pool = ThreadPoolExecutor(max_workers=limit)
        try:
            running = {pool.submit(_run_candidate, task, ctx, c, task_dir) for c in candidates}
            while running:
                # A wait without a time limit can keep Ctrl-C from being seen until a candidate ends
                # (Windows with Python 3.9), so come back to the interpreter at short intervals.
                ended, running = wait(running, timeout=INTERRUPT_POLL_S)
                for future in ended:
                    future.result()  # an interrupt raised inside a candidate comes out here
        except BaseException:
            # An interrupt: drop the candidates that have not started and do not wait for the running ones.
            pool.shutdown(wait=False, cancel_futures=True)
            # Kill the running sessions here, before the worktrees are removed below: Windows cannot
            # delete a folder a process still works in. Imported here to keep this module free of it.
            from llmmanager import proc

            proc.kill_all()
            raise
        pool.shutdown()

        for c in candidates:
            _record_changes(c, task_dir)

        passing = [c for c in candidates if c.checks_ok and c.changed]
        human = task.options.get("pick") == "human" and len(passing) >= 2
        judge_text = ""
        judge_state = ""
        if len(passing) >= 2:
            picked, judge_text, problem = _judge(task, ctx, task_dir, passing)
            if picked is None:
                judge_state = JUDGE_FAILED if problem else JUDGE_UNPARSEABLE
                result.extra["judge"] = judge_state
                if problem:
                    result.extra["judge_reason"] = problem
                picked = passing[0]
        elif passing:
            picked = passing[0]
        else:
            picked = None
        winner = None if human else picked

        comparison = task_dir / "comparison.md"
        _write(comparison, _comparison_text(task, ctx, candidates, judge_text, picked, human, judge_state))
        result.extra["comparison_file"] = os.path.abspath(str(comparison))

        if human:
            result.reason = "awaiting human pick"
            result.extra["needs_human"] = True
        elif winner is None:
            result.reason = "no candidate produced a passing change"
        else:
            result.extra.update(winner=winner.letter, winner_model=winner.model)
            _apply(winner, git, workdir)
    finally:
        for path in worktrees:
            if git is None:  # worktrees are only made with git
                break
            try:
                git.remove_worktree(path, delete_branch=True)
            except Exception as exc:
                ctx.log("warning: could not remove worktree %s: %s" % (path, exc))

    if winner is None:
        return
    if task.criteria:
        reviewer_model = ctx.site.role_model("review", worked_by=winner.model)
        review = ctx.reviewer(task, reviewer_model, workdir, task_dir / "review")
        winner.review_ok = review.passed
        if not review.passed:
            winner.failure = "Reviewer findings: %s" % ("; ".join(review.reasons) or "no reasons given")
            result.reason = winner.failure
            return
    result.status = STATUS_PASSED


def _add_worktree(git: GitWorkspaceProtocol, path: Path, branch: str) -> Path:
    """Create a candidate's worktree, getting past what an earlier pass of the same task left behind.

    A run that was cut off is resumed under the same run id, so the folder and the branch of a
    candidate can still be there. The leftover worktree is removed with its branch. A branch that
    has lost its worktree cannot be removed from here; the candidate then gets a new branch name.
    """
    try:
        return Path(git.add_worktree(path, branch))
    except GitError as exc:
        problem = exc
    try:
        git.remove_worktree(path, delete_branch=True)
    except Exception:
        pass  # git does not know a worktree there
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)  # what is left of a folder that could not be deleted
    for suffix in RETRY_BRANCH_SUFFIXES:
        try:
            return Path(git.add_worktree(path, branch + suffix))
        except GitError as exc:
            problem = exc
    raise problem


def _run_candidate(task: Task, ctx: RunContext, c: _Candidate, task_dir: Path) -> None:
    """Do the work and run the checks for one candidate. Never raises: a problem fails this candidate only."""
    started = time.monotonic()
    log_dir = task_dir / ("cand-%s" % c.letter)
    try:
        try:
            run = ctx.engine.run_agent(
                agent=AGENT_WORKER,
                model_alias=c.model,
                prompt=brief.worker_brief(task, hint=c.hint),
                workdir=c.workspace,
                timeout_s=ctx.site.limit("execute_timeout_s"),
                log_dir=log_dir,
                variant="think" if ctx.site.model(c.model).thinking == THINKING_TOGGLE else "",
            )
        except Exception as exc:
            c.failure = "engine error: %s" % (str(exc) or exc.__class__.__name__)
            return
        c.engine_ok = bool(run.ok)
        if run.error:
            # The agent never started, so whatever the checks say is not about its work.
            c.failure = _engine_problem(run)
            return
        try:
            report = ctx.checker(task, c.workspace)
            c.checks_text = report.summary()
            _write(log_dir / "checks.txt", c.checks_text + "\n")
        except Exception as exc:
            c.checks_ok = False
            c.failure = "check error: %s" % (str(exc) or exc.__class__.__name__)
            return
        c.checks_ok = report.ok
        if not report.ok:
            c.failure = c.checks_text if run.ok else "%s\n%s" % (_engine_problem(run), c.checks_text)
    finally:
        c.duration_s = time.monotonic() - started


def _engine_problem(run: EngineResult) -> str:
    if run.timed_out:
        return "agent timed out"
    if run.error:
        return "agent error: %s" % run.error
    return "agent exit code %s" % run.returncode


def _record_changes(c: _Candidate, task_dir: Path) -> None:
    """Save what the candidate produced (git mode: as a patch) and note whether there is anything."""
    if c.git is not None:
        dest = task_dir / ("cand-%s.patch" % c.letter)
        # From the starting commit, so work the candidate committed is in the patch as well.
        if c.git.save_patch(dest, base=c.base):
            c.patch = dest
        c.changed = c.patch is not None
    else:
        c.changed = any(p.is_file() for p in c.workspace.rglob("*"))
    if c.checks_ok and not c.changed:
        c.failure = NO_CHANGES


def _summary(c: _Candidate) -> str:
    """What the candidate produced: its patch in git mode, else its files with sizes."""
    if c.patch is not None:
        text = c.patch.read_text(encoding="utf-8", errors="replace")
    else:
        files = sorted(p for p in c.workspace.rglob("*") if p.is_file())
        text = "\n".join("- %s (%d bytes)" % (p.relative_to(c.workspace).as_posix(), p.stat().st_size) for p in files)
    if len(text) > SUMMARY_MAX_CHARS:
        text = text[:SUMMARY_MAX_CHARS] + "\n...(cut)..."
    return text


def _judge(
    task: Task, ctx: RunContext, task_dir: Path, passing: list[_Candidate]
) -> tuple[_Candidate | None, str, str]:
    """Ask the judge to compare.

    Returns (the picked candidate or None, the text for ``comparison.md``, why the judgment failed or "").
    """
    sections = ["## Candidate %s\nFolder: %s\n\n%s" % (c.letter, c.workspace, _summary(c)) for c in passing]
    values: dict[str, str] = {
        "letters": ", ".join(c.letter for c in passing),
        "task": brief.task_block(task),
        "candidates": "\n\n".join(sections),
    }
    # One pass, so a placeholder written inside the task or inside a candidate's files stays as it is.
    prompt = _PLACEHOLDER_RE.sub(
        lambda found: values.get(found.group(1), found.group(0)), assets.read_text("prompts/compare.md")
    )
    try:
        run = ctx.engine.run_agent(
            agent=AGENT_REVIEWER,
            model_alias=ALIAS_STRONG,
            prompt=prompt,
            workdir=task_dir,
            timeout_s=ctx.site.limit("review_timeout_s"),
            log_dir=task_dir / "judge",
        )
    except Exception as exc:
        problem = "engine error: %s" % (str(exc) or exc.__class__.__name__)
        return None, "판정 모델 실행이 실패했습니다: %s." % problem, problem
    text = (run.text or verdict.normalize(run.raw_stdout)).strip()
    if not run.ok:
        note = "판정 모델 실행이 실패했습니다: %s. 아래 답은 판정에 쓰지 않았습니다." % _failure_cause(run)
        return None, (note + "\n\n" + text).strip(), _engine_problem(run)
    letter = _winner_letter(run.text, run.raw_stdout)
    picked = next((c for c in passing if c.letter == letter), None)
    return picked, text or "판정 모델이 빈 답을 돌려주었습니다.", ""


def _winner_letter(text: str, raw_stdout: str) -> str:
    """The candidate letter the judge's WINNER line names, "" when it names none."""
    value = verdict.parse_marker(text, verdict.WINNER_MARKER) or verdict.parse_marker(raw_stdout, verdict.WINNER_MARKER)
    if not value:
        # ``parse_marker`` skips ``<...>`` values as the echoed format example. One letter in the
        # brackets is not the example (that says ``<letter>``): the judge kept the brackets.
        for source in (text, raw_stdout):
            bracketed = _BRACKETED_WINNER_RE.findall(verdict.normalize(source))
            if bracketed:
                return bracketed[-1].upper()
        return ""
    found = _WINNER_RE.match(value)
    if not found:
        return ""
    said_candidate, letter, next_word = found.groups()
    if next_word and not said_candidate and next_word.lower() not in _WINNER_LINK_WORDS:
        return ""
    return letter.upper()


def _failure_cause(run: EngineResult) -> str:
    """``_engine_problem`` in the language of ``comparison.md``."""
    if run.timed_out:
        return "제한 시간을 넘겼습니다"
    if run.error:
        return "실행 오류 (%s)" % run.error
    return "종료 코드 %s" % run.returncode


def _apply(winner: _Candidate, git: GitWorkspaceProtocol | None, workdir: Path) -> None:
    """Bring the winner's work into the work folder."""
    if git is not None:
        if winner.patch is not None:
            git.apply_patch(winner.patch)
        return
    for source in sorted(winner.workspace.rglob("*")):
        if source.is_file():
            dest = workdir / source.relative_to(winner.workspace)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)


def _comparison_text(
    task: Task,
    ctx: RunContext,
    candidates: list[_Candidate],
    judge_text: str,
    picked: _Candidate | None,
    human: bool,
    judge_state: str,
) -> str:
    lines = ["# 후보 비교: %s" % (task.title or task.id), "", "## 후보", ""]
    lines += ["| 후보 | 모델 | 접근 지시 | 검사 | 결과물 |", "|---|---|---|---|---|"]
    for c in candidates:
        # A worktree is removed after the run, so only its patch is worth pointing at.
        if c.patch is not None:
            output = str(c.patch)
        elif not c.changed:
            output = "변경 없음"
        else:
            output = str(c.workspace)
        model = "%s (%s)" % (c.model, ctx.site.model(c.model).model_id)
        lines.append("| %s | %s | %s | %s | %s |" % (c.letter, model, c.hint, _check_label(c), output))

    lines += ["", "## 검사 결과"]
    for c in candidates:
        detail = c.checks_text or c.failure or "검사 항목 없음"
        lines += ["", "### 후보 %s: %s" % (c.letter, _check_label(c)), "", "```", detail, "```"]

    lines += ["", "## 판정 모델의 비교", ""]
    if judge_text.strip():
        lines.append(judge_text.strip())
    else:
        lines.append("검사를 통과하고 변경을 만든 후보가 둘 이상일 때만 비교합니다. 이번에는 비교하지 않았습니다.")

    lines += ["", "## 선택", ""]
    if picked is None:
        lines.append("- 검사를 통과하고 변경을 만든 후보가 없습니다. 반영한 것이 없습니다.")
    elif human:
        lines.append("- 사람의 선택을 기다립니다. 반영한 것이 없습니다.")
        if judge_state == JUDGE_FAILED:
            lines.append("- 판정 모델 실행이 실패해 추천이 없습니다.")
        elif judge_state == JUDGE_UNPARSEABLE:
            lines.append("- 판정 모델의 답에서 추천을 읽지 못했습니다.")
        else:
            lines.append("- 판정 모델의 추천: 후보 %s" % picked.letter)
        lines.append("- 고른 후보의 결과물(위 표의 패치 파일 또는 폴더)을 작업 폴더에 직접 반영하세요.")
    else:
        if judge_state == JUDGE_FAILED:
            lines.append("- 판정 모델 실행이 실패해, 검사를 통과한 첫 후보를 골랐습니다.")
        elif judge_state == JUDGE_UNPARSEABLE:
            lines.append("- 판정 모델의 답에서 선택을 읽지 못해, 검사를 통과한 첫 후보를 골랐습니다.")
        lines.append("- 채택: 후보 %s (%s)" % (picked.letter, picked.model))
    return "\n".join(lines) + "\n"


def _check_label(c: _Candidate) -> str:
    if c.checks_ok is None:
        return "실행 안 함"
    return "통과" if c.checks_ok else "실패"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
