"""The default strategy: work, machine checks, cross-review, retries (design 5.7 steps 1-4)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from llmmanager import brief
from llmmanager.contracts import (
    AGENT_WORKER,
    MODE_FIX,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_SINGLE,
    AttemptRecord,
    EngineResult,
    RunContext,
    Task,
    TaskResult,
)
from llmmanager.errors import LlmManagerError
from llmmanager.site import THINKING_TOGGLE

OUTPUT_TAIL_CHARS = 2000


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run one task: attempt, check, review, and retry with the failure fed back."""
    started = time.monotonic()
    result = TaskResult(task_id=task.id, status=STATUS_FAILED, strategy=STRATEGY_SINGLE)
    try:
        feedback = ""
        previous_model: Optional[str] = None
        for number, model in enumerate(ctx.site.attempt_order(), start=1):
            mode = _attempt_mode(ctx, workdir, task_dir, number, model, previous_model)
            record = AttemptRecord(number=number, model_alias=model, mode=mode)
            result.attempts.append(record)
            attempt_started = time.monotonic()
            try:
                feedback = _run_attempt(task, ctx, workdir, task_dir / ("attempt-%d" % number), record, feedback)
            finally:
                record.duration_s = time.monotonic() - attempt_started
            if not feedback:
                result.status = STATUS_PASSED
                break
            previous_model = model
        else:
            result.reason = _first_line(result.attempts[-1].failure)  # the site file guarantees an attempt
    except Exception as exc:  # a collaborator broke; KeyboardInterrupt is not an Exception and passes through
        result.status = STATUS_ERROR
        result.reason = str(exc) if isinstance(exc, LlmManagerError) else "%s: %s" % (type(exc).__name__, exc)
        if result.attempts and not result.attempts[-1].failure:
            result.attempts[-1].failure = result.reason
    result.duration_s = time.monotonic() - started
    return result


def _attempt_mode(
    ctx: RunContext, workdir: Path, task_dir: Path, number: int, model: str, previous_model: Optional[str]
) -> str:
    """Decide fresh or fix. A model switch in a git folder saves the old attempt as a patch and removes it."""
    if previous_model is None:
        return MODE_FRESH
    if model == previous_model:
        return MODE_FIX
    git = ctx.git_for(workdir)
    if git is None:
        return MODE_FIX
    task_dir.mkdir(parents=True, exist_ok=True)
    git.save_patch(task_dir / ("attempt-%d.patch" % (number - 1)))
    git.discard_changes()
    return MODE_FRESH


def _run_attempt(
    task: Task, ctx: RunContext, workdir: Path, attempt_dir: Path, record: AttemptRecord, feedback: str
) -> str:
    """Run one attempt and fill ``record``. Returns the failure text for the next brief, "" when it passed."""
    site = ctx.site
    model = record.model_alias
    timeout_s = site.limit("execute_timeout_s")
    run = ctx.engine.run_agent(
        agent=AGENT_WORKER,
        model_alias=model,
        prompt=brief.worker_brief(task, mode=record.mode, feedback=feedback, attempt=record.number),
        workdir=workdir,
        timeout_s=timeout_s,
        log_dir=attempt_dir,
        variant="think" if site.model(model).thinking == THINKING_TOGGLE else "",
    )
    record.engine_ok = run.ok and not run.error  # an error means the agent never started, whatever ``ok`` says
    engine_failure = "" if record.engine_ok else _engine_failure(run, timeout_s)

    # The checks run even after a bad agent exit: the work itself may be complete.
    report = ctx.checker(task, workdir)
    record.checks_ok = report.ok
    summary = report.summary()
    attempt_dir.mkdir(parents=True, exist_ok=True)
    with open(attempt_dir / "checks.txt", "w", encoding="utf-8", newline="\n") as handle:
        handle.write(summary)
    if not report.ok:
        failed = report.failures()[0]
        headline = "check failed: %s %s" % (failed.kind, _first_line(failed.target))
        return _fail(record, engine_failure, headline, summary)

    if run.error:
        # The agent never started: checks that were already green prove nothing, and there is no work to review.
        return _fail(record, engine_failure, "", "")

    if task.criteria:
        reviewer_model = site.role_model("review", worked_by=model)
        verdict = ctx.reviewer(task, reviewer_model, workdir, attempt_dir / "review")
        record.review_ok = verdict.passed
        if not verdict.passed:
            reasons = verdict.reasons or ["the reviewer gave no reasons"]
            findings = "Reviewer findings:\n" + "\n".join("- %s" % reason for reason in reasons)
            return _fail(record, engine_failure, "review failed: %s" % _first_line(reasons[0]), findings)
    elif engine_failure and not report.items:
        # Nothing was checked or reviewed, so a failed agent run cannot count as done.
        return _fail(record, engine_failure, "", "")
    return ""


def _fail(record: AttemptRecord, engine_failure: str, headline: str, detail: str) -> str:
    """Record a one-line failure and return the feedback text, engine trouble first."""
    record.failure = "; ".join(part for part in (_first_line(engine_failure), headline) if part)
    return "\n\n".join(part for part in (engine_failure, detail) if part)


def _first_line(text: str) -> str:
    """The first non-blank line of ``text``, stripped; "" when there is none."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _engine_failure(run: EngineResult, timeout_s: int) -> str:
    """Describe a failed agent run: what happened on the first line, then the tail of its output."""
    if run.timed_out:
        headline = "agent timed out after %ss" % timeout_s
    elif run.error:
        headline = "agent could not run: %s" % " ".join(run.error.split())
    else:
        headline = "agent exited with code %s" % run.returncode
    output = "\n".join(part.strip() for part in (run.text.strip() or run.raw_stdout, run.raw_stderr) if part.strip())
    if not output:
        return headline
    return "%s\nEnd of the agent output:\n%s" % (headline, output[-OUTPUT_TAIL_CHARS:])
