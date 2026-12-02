"""Strategy ``panel``: reviewers with different lenses judge the work at the same time.

The attempt loop is the one of the single strategy, except that the review
step is the whole panel and runs whenever the checks pass.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from llmmanager import assets
from llmmanager.brief import REVIEW_FORMAT, task_block, worker_brief
from llmmanager.contracts import (
    AGENT_REVIEWER,
    AGENT_WORKER,
    MODE_FIX,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_PANEL,
    AttemptRecord,
    EngineResult,
    RunContext,
    Task,
    TaskResult,
    Verdict,
)
from llmmanager.site import ALIASES, THINKING_TOGGLE
from llmmanager.verdict import parse_verdict

DEFAULT_LENSES = ("correctness", "edge-cases", "simplicity")

LENS_INSTRUCTIONS = {
    "correctness": (
        "Check that the work does what the goal and every acceptance criterion ask. "
        "Look for wrong results, missing parts and behavior that differs from the task. "
        "Fail when a required part is missing or wrong."
    ),
    "edge-cases": (
        "Check the situations the author may have missed. "
        "Think of empty, missing, invalid, repeated, very large and boundary inputs. "
        "Think of errors from files and commands. "
        "Fail only when a missed case breaks what the task asks for."
    ),
    "simplicity": (
        "Check that the work is no more complicated than the task needs. "
        "Look for unused code, options nobody asked for, duplicated logic and changes outside the task. "
        "Fail only when the extra complexity makes the work hard to read or likely to break."
    ),
}

OUTPUT_TAIL_CHARS = 2000
WAIT_STEP_S = 0.1  # how long the wait for the lenses blocks before it can notice Ctrl-C


def _lenses(task: Task) -> list[str]:
    names = [part.strip() for part in str(task.options.get("lenses", "")).split(",")]
    return [name for name in names if name] or list(DEFAULT_LENSES)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _process_failure(run: EngineResult, who: str) -> str:
    """One line saying how the process of ``who`` (the agent or the reviewer) ended badly."""
    if run.timed_out:
        return "The %s timed out." % who
    if run.error:
        return "The %s could not run: %s" % (who, " ".join(run.error.split()))
    return "The %s exited with code %s." % (who, run.returncode)


def _engine_failure(run: EngineResult) -> str:
    """One line saying how the agent process ended badly, then the tail of its output."""
    what = _process_failure(run, "agent")
    outputs = (part.strip() for part in (run.text, run.raw_stdout, run.raw_stderr))
    tail = next((part for part in outputs if part), "")[-OUTPUT_TAIL_CHARS:]
    return "%s\nLast output:\n%s" % (what, tail) if tail else what


def _own_verdict(run: EngineResult) -> Verdict | None:
    """The verdict the reviewer gave in its reply, else in the raw output; None when it gave none."""
    for output in (run.text, run.raw_stdout):
        verdict = parse_verdict(output)
        if verdict.well_formed:
            return verdict
    return None


def _review_lens(
    task: Task, ctx: RunContext, workdir: Path, log_dir: Path, index: int, lens: str
) -> tuple[str, Verdict]:
    model = ALIASES[index % 2]
    instruction = LENS_INSTRUCTIONS.get(lens.lower(), "Review with a focus on %s." % lens)
    prompt = assets.fill(
        assets.read_text("prompts/panel.md"),
        lens=lens,
        instruction=instruction,
        review_format=REVIEW_FORMAT,
        task=task_block(task),
    )
    run = ctx.engine.run_agent(
        agent=AGENT_REVIEWER,
        model_alias=model,
        prompt=prompt,
        workdir=workdir,
        timeout_s=int(ctx.site.limit("review_timeout_s")),
        log_dir=log_dir / ("lens-%d" % (index + 1)),
    )
    ran = run.ok and not run.error  # an error means the reviewer never started, whatever ``ok`` says
    verdict = _own_verdict(run) if ran else None
    if verdict is None:
        # A reviewer whose process failed gave no judgment, whatever it printed before it ended.
        reason = "no verdict in the reviewer output" if ran else _process_failure(run, "reviewer")
        verdict = Verdict(passed=False, reasons=[reason], raw=run.text or run.raw_stdout, well_formed=False)
    elif not verdict.passed and not verdict.reasons:
        verdict.reasons = ["the reviewer answered FAIL without giving a reason"]
    return model, verdict


def run_panel(task: Task, ctx: RunContext, workdir: Path, log_dir: Path) -> tuple[bool, list[str], str]:
    """Run one read-only reviewer per lens at the same time; write and return the panel report."""
    lenses = _lenses(task)
    limit = max(1, min(int(ctx.site.limit("concurrency")), len(lenses)))
    # Set when a lens raised or the wait was interrupted: the lenses still in the queue must not start.
    stop = threading.Event()

    def review(index: int, lens: str) -> tuple[str, Verdict] | None:
        if stop.is_set():
            return None
        try:
            return _review_lens(task, ctx, workdir, log_dir, index, lens)
        except BaseException:
            stop.set()
            raise

    with ThreadPoolExecutor(max_workers=limit) as pool:
        try:
            futures = [pool.submit(review, index, lens) for index, lens in enumerate(lenses)]
            # Wait in short steps: on Windows with Python 3.9 a wait without a timeout cannot be
            # interrupted, so Ctrl-C would take effect only after a queued lens had already started.
            waiting = set(futures)
            while waiting:
                waiting = wait(waiting, timeout=WAIT_STEP_S).not_done
            # A skipped lens gives None only after another lens raised, and that error is raised here.
            results = [future.result() for future in futures]
            outcomes = [outcome for outcome in results if outcome is not None]  # none left: see above
        except BaseException:
            # Leaving the pool waits for the lenses that run: kill their sessions, so that wait is short.
            stop.set()  # first: a thread the kill frees must not start a queued lens
            from llmmanager import proc  # imported here to keep this module free of it

            proc.kill_all()
            raise
        finally:
            stop.set()

    passed = all(verdict.passed for _, verdict in outcomes)
    reasons: list[str] = []
    lines = ["# 패널 리뷰: %s" % (task.title or task.id), "", "종합 판정: %s" % ("통과" if passed else "실패")]
    for lens, (model, verdict) in zip(lenses, outcomes, strict=True):
        lines += [
            "",
            "## 관점: %s" % lens,
            "",
            "- 모델: %s" % model,
            "- 판정: %s" % ("PASS" if verdict.passed else "FAIL"),
        ]
        if verdict.reasons:
            lines.append("- 근거:")
            lines += ["  - %s" % reason for reason in verdict.reasons]
        else:
            lines.append("- 근거: 없음")
        if not verdict.passed:
            reasons += ["[%s] %s" % (lens, reason) for reason in verdict.reasons]
    text = "\n".join(lines) + "\n"
    _write(log_dir / "panel.md", text)
    return passed, reasons, text


def _run_checks(
    task: Task, ctx: RunContext, workdir: Path, attempt_dir: Path, record: AttemptRecord
) -> tuple[str, str]:
    """Machine checks for one attempt. Returns (short reason, feedback); both empty when they pass."""
    report = ctx.checker(task, workdir)
    record.checks_ok = report.ok
    summary = report.summary()
    _write(attempt_dir / "checks.txt", summary + "\n")
    if report.ok:
        return "", ""
    first = report.failures()[0]
    return "%s check failed: %s" % (first.kind, first.target), summary


def _run_review(
    task: Task, ctx: RunContext, workdir: Path, attempt_dir: Path, record: AttemptRecord, result: TaskResult
) -> tuple[str, str]:
    """The panel for one attempt. Returns (short reason, feedback); both empty when every lens passes."""
    passed, reasons, _ = run_panel(task, ctx, workdir, attempt_dir / "panel")
    record.review_ok = passed
    result.extra["panel_file"] = os.path.abspath(str(attempt_dir / "panel" / "panel.md"))
    if passed:
        return "", ""
    return "panel review failed: %s" % reasons[0], "Panel findings:\n" + "\n".join("- %s" % r for r in reasons)


def _review_only(task: Task, ctx: RunContext, workdir: Path, task_dir: Path, result: TaskResult) -> str:
    """Judge the work that is already in the folder. Returns the failure reason, "" on a pass."""
    started = time.monotonic()
    attempt_dir = task_dir / "attempt-1"
    record = AttemptRecord(number=1, model_alias="", engine_ok=True)  # no worker ran
    result.attempts.append(record)
    reasons = []
    if task.checks or task.deliverables:
        reasons.append(_run_checks(task, ctx, workdir, attempt_dir, record)[0])
    reasons.append(_run_review(task, ctx, workdir, attempt_dir, record, result)[0])
    record.failure = next((reason for reason in reasons if reason), "")
    record.duration_s = time.monotonic() - started
    return record.failure


def _work_attempts(task: Task, ctx: RunContext, workdir: Path, task_dir: Path, result: TaskResult) -> str:
    """Work, check and review until an attempt passes. Returns the last failure reason, "" on a pass."""
    feedback = ""
    previous: str | None = None
    for number, model in enumerate(ctx.site.attempt_order(), 1):
        started = time.monotonic()
        mode = MODE_FRESH
        if previous is not None:
            git = ctx.git_for(workdir) if model != previous else None
            if git is None:
                mode = MODE_FIX
            else:
                task_dir.mkdir(parents=True, exist_ok=True)
                git.save_patch(task_dir / ("attempt-%d.patch" % (number - 1)))
                git.discard_changes()
        previous = model
        attempt_dir = task_dir / ("attempt-%d" % number)
        record = AttemptRecord(number=number, model_alias=model, mode=mode)
        result.attempts.append(record)

        run = ctx.engine.run_agent(
            agent=AGENT_WORKER,
            model_alias=model,
            prompt=worker_brief(task, mode=mode, feedback=feedback, attempt=number),
            workdir=workdir,
            timeout_s=int(ctx.site.limit("execute_timeout_s")),
            log_dir=attempt_dir,
            variant="think" if ctx.site.model(model).thinking == THINKING_TOGGLE else "",
        )
        record.engine_ok = run.ok and not run.error  # an error means the agent never started, whatever ``ok`` says

        # The work may be complete even when the agent process ended badly, so judge it anyway.
        reason, problem = _run_checks(task, ctx, workdir, attempt_dir, record)
        # An agent that could not start did no work: passing checks prove nothing and there is nothing to review.
        started_work = not run.error
        if not reason and started_work:
            reason, problem = _run_review(task, ctx, workdir, attempt_dir, record, result)
        record.duration_s = time.monotonic() - started
        if not reason and started_work:
            return ""
        if not record.engine_ok:
            engine_problem = _engine_failure(run)
            reason = engine_problem.splitlines()[0]
            problem = "\n\n".join(part for part in (engine_problem, problem) if part)
        record.failure = reason
        feedback = problem
    return record.failure


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run one task with the review panel as its review step (``review_only=1``: only judge existing work)."""
    started = time.monotonic()
    result = TaskResult(task_id=task.id, status=STATUS_FAILED, strategy=STRATEGY_PANEL)
    try:
        if int(task.options.get("review_only", 0)) == 1:
            result.reason = _review_only(task, ctx, workdir, task_dir, result)
        else:
            result.reason = _work_attempts(task, ctx, workdir, task_dir, result)
        if not result.reason:
            result.status = STATUS_PASSED
    except Exception as exc:
        result.status = STATUS_ERROR
        result.reason = str(exc) or exc.__class__.__name__
    result.duration_s = time.monotonic() - started
    return result
