"""The compete strategy: several candidates work in parallel, one is kept.

Each candidate gets its own workspace (a git worktree, or an empty folder
when the work folder is not a repository), its own model and approach hint.
A worktree holds the whole repository, so a candidate works in the task's
folder inside its worktree, which is the worktree root only when the work
folder is the repository root.
Machine checks decide who may win; a judge that sees only letters picks
between the candidates that passed.
"""

from __future__ import annotations

import re
import shutil
import string
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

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
from llmmanager.site import ALIAS_STRONG, ALIASES

BRANCH_PREFIX = "llmmanager/"
HINTS = (
    "Take the simplest direct approach.",
    "Take the most robust approach: handle edge cases first.",
    "Make the smallest possible change.",
)
SUMMARY_MAX_CHARS = 20000
JUDGE_UNPARSEABLE = "unparseable"
_WINNER_RE = re.compile(r"(?:candidate\s+)?([A-Z])[.)]?", re.IGNORECASE)


@dataclass
class _Candidate:
    letter: str
    model: str
    hint: str
    workspace: Path  # where the candidate works and is checked
    worktree: Optional[Path] = None  # git mode: the root of the candidate's worktree
    engine_ok: bool = False
    checks_ok: Optional[bool] = None  # None: not run
    checks_text: str = ""
    review_ok: Optional[bool] = None
    failure: str = ""
    duration_s: float = 0.0
    patch: Optional[Path] = None  # git mode: the saved changes, None when there are none


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run competing candidates and keep the one that passes the checks and wins the comparison."""
    started = time.monotonic()
    result = TaskResult(task_id=task.id, status=STATUS_FAILED, strategy=STRATEGY_COMPETE)
    result.extra.update(winner="", winner_model="")
    candidates: List[_Candidate] = []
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
    task: Task, ctx: RunContext, workdir: Path, task_dir: Path, candidates: List[_Candidate], result: TaskResult
) -> None:
    count = _candidate_count(task)
    git = ctx.git_for(workdir)
    below_root = Path()  # the work folder, relative to the root of its repository
    if git is not None:
        root = _repo_root(workdir)
        below_root = workdir.resolve().relative_to(root)
        if below_root.parts:
            # Patch paths start at the repository root, and git applies only the part of a
            # patch that lies below the folder it runs in: apply at the root to lose nothing.
            git = ctx.git_for(root) or git
    worktrees: List[Path] = []
    winner: Optional[_Candidate] = None
    try:
        for index in range(count):
            letter = string.ascii_uppercase[index]
            folder = task_dir / ("cand-%s" % letter)
            worktree: Optional[Path] = None
            if git is not None:
                branch = "%s%s-%s-%s" % (BRANCH_PREFIX, ctx.run_id, task.id, letter)
                worktree = Path(git.add_worktree(folder / "wt", branch))
                worktrees.append(worktree)
                workspace = worktree / below_root
                # A work folder with nothing committed in it yet is missing from the checkout.
                workspace.mkdir(parents=True, exist_ok=True)
            else:
                workspace = folder / "work"
                if workspace.exists():
                    shutil.rmtree(workspace)
                workspace.mkdir(parents=True)
            candidates.append(
                _Candidate(letter, ALIASES[index % 2], HINTS[index % len(HINTS)], Path(workspace), worktree)
            )

        limit = max(1, min(int(ctx.site.limit("concurrency")), count))
        with ThreadPoolExecutor(max_workers=limit) as pool:
            list(pool.map(lambda c: _run_candidate(task, ctx, c, task_dir), candidates))

        if git is not None:
            for c in candidates:
                _save_patch(ctx, c, task_dir)

        passing = [c for c in candidates if c.checks_ok]
        human = task.options.get("pick") == "human" and len(passing) >= 2
        judge_text = ""
        if len(passing) >= 2:
            picked, judge_text = _judge(task, ctx, task_dir, passing)
            if picked is None:
                result.extra["judge"] = JUDGE_UNPARSEABLE
                picked = passing[0]
        elif passing:
            picked = passing[0]
        else:
            picked = None
        winner = None if human else picked

        comparison = task_dir / "comparison.md"
        unparseable = result.extra.get("judge") == JUDGE_UNPARSEABLE
        _write(comparison, _comparison_text(task, ctx, candidates, judge_text, picked, human, unparseable))
        result.extra["comparison"] = str(comparison)

        if human:
            result.reason = "awaiting human pick"
            result.extra["needs_human"] = True
        elif winner is None:
            result.reason = "no candidate passed the checks"
        else:
            result.extra.update(winner=winner.letter, winner_model=winner.model)
            _apply(winner, git, workdir)
    finally:
        for path in worktrees:
            try:
                git.remove_worktree(path, delete_branch=True)
            except Exception as exc:
                ctx.log("warning: could not remove worktree %s: %s" % (path, exc))

    if winner is None:
        return
    if task.criteria:
        review = ctx.reviewer(task, ctx.site.opposite(winner.model), workdir, task_dir / "review")
        winner.review_ok = review.passed
        if not review.passed:
            winner.failure = "Reviewer findings: %s" % ("; ".join(review.reasons) or "no reasons given")
            result.reason = winner.failure
            return
    result.status = STATUS_PASSED


def _repo_root(workdir: Path) -> Path:
    """The folder at or above ``workdir`` that holds the repository's ``.git``; ``workdir`` when none is found."""
    here = workdir.resolve()
    for folder in [here] + list(here.parents):
        if (folder / ".git").exists():
            return folder
    return here


def _candidate_count(task: Task) -> int:
    value = task.options.get("candidates", 2)
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = 0
    if not 1 <= count <= len(string.ascii_uppercase):
        raise LlmManagerError(
            "task %s: candidates must be a number from 1 to %d, got %r" % (task.id, len(string.ascii_uppercase), value)
        )
    return count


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
            )
        except Exception as exc:
            c.failure = "engine error: %s" % (str(exc) or exc.__class__.__name__)
            return
        c.engine_ok = bool(run.ok)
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


def _save_patch(ctx: RunContext, c: _Candidate, task_dir: Path) -> None:
    cand_git = ctx.git_for(c.worktree)
    if cand_git is None:
        raise GitError("candidate worktree is not a git repository: %s" % c.worktree)
    dest = task_dir / ("cand-%s.patch" % c.letter)
    if cand_git.save_patch(dest):
        c.patch = dest


def _summary(c: _Candidate) -> str:
    """What the candidate produced: its patch in git mode, else its files with sizes."""
    if c.worktree is not None:
        # Without a patch nothing changed; the worktree's files are the repository's, not the candidate's.
        text = c.patch.read_text(encoding="utf-8", errors="replace") if c.patch is not None else ""
    else:
        files = sorted(p for p in c.workspace.rglob("*") if p.is_file())
        text = "\n".join("- %s (%d bytes)" % (p.relative_to(c.workspace).as_posix(), p.stat().st_size) for p in files)
    if not text.strip():
        return "(no changes)"
    if len(text) > SUMMARY_MAX_CHARS:
        text = text[:SUMMARY_MAX_CHARS] + "\n...(cut)..."
    return text


def _judge(task: Task, ctx: RunContext, task_dir: Path, passing: List[_Candidate]) -> Tuple[Optional[_Candidate], str]:
    """Ask the judge to compare. Returns (the picked candidate or None, the judge's text or why there is none)."""
    sections = ["## Candidate %s\nFolder: %s\n\n%s" % (c.letter, c.workspace, _summary(c)) for c in passing]
    prompt = assets.fill(
        assets.read_text("prompts/compare.md"),
        letters=", ".join(c.letter for c in passing),
        task=brief.task_block(task),
        candidates="\n\n".join(sections),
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
        return None, "judge error: %s" % (str(exc) or exc.__class__.__name__)
    value = verdict.parse_marker(run.text, "WINNER") or verdict.parse_marker(run.raw_stdout, "WINNER") or ""
    found = _WINNER_RE.fullmatch(value.strip())
    letter = found.group(1).upper() if found else ""
    picked = next((c for c in passing if c.letter == letter), None)
    text = run.text or verdict.normalize(run.raw_stdout)
    if not text.strip():
        text = "판정 모델을 실행했지만 답을 받지 못했습니다: %s." % _no_answer_cause(run)
    return picked, text


def _no_answer_cause(run: EngineResult) -> str:
    """Why the judge session left no text, in the language of ``comparison.md``."""
    if run.timed_out:
        return "제한 시간을 넘겼습니다"
    if run.error:
        return "실행 오류 (%s)" % run.error
    if not run.ok:
        return "종료 코드 %s" % run.returncode
    return "빈 답을 돌려주었습니다"


def _apply(winner: _Candidate, git: Optional[GitWorkspaceProtocol], workdir: Path) -> None:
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
    candidates: List[_Candidate],
    judge_text: str,
    picked: Optional[_Candidate],
    human: bool,
    unparseable: bool,
) -> str:
    lines = ["# 후보 비교: %s" % (task.title or task.id), "", "## 후보", ""]
    lines += ["| 후보 | 모델 | 접근 지시 | 검사 | 결과물 |", "|---|---|---|---|---|"]
    for c in candidates:
        # A worktree is removed after the run, so only its patch is worth pointing at.
        if c.patch is not None:
            output = str(c.patch)
        elif c.worktree is not None:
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
        lines.append("검사를 통과한 후보가 둘 이상일 때만 비교합니다. 이번에는 비교하지 않았습니다.")

    lines += ["", "## 선택", ""]
    if picked is None:
        lines.append("- 검사를 통과한 후보가 없습니다. 반영한 것이 없습니다.")
    elif human:
        lines.append("- 사람의 선택을 기다립니다. 반영한 것이 없습니다.")
        if unparseable:
            lines.append("- 판정 모델의 답에서 추천을 읽지 못했습니다.")
        else:
            lines.append("- 판정 모델의 추천: 후보 %s" % picked.letter)
        lines.append("- 고른 후보의 결과물(위 표의 패치 파일 또는 폴더)을 작업 폴더에 직접 반영하세요.")
    else:
        if unparseable:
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
