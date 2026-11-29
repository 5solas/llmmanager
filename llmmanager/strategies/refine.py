"""The refine strategy: draft, critique by the opposite model, fix, repeat.

One model does the work. After each pass the machine checks run and the
other model lists blocking defects. The pass is accepted when the checks
pass and the critic finds no blocking defect; otherwise the worker repairs
its own work with the failures as feedback, up to ``rounds`` passes.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional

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
    STRATEGY_REFINE,
    AttemptRecord,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
    TaskResult,
    Verdict,
)
from llmmanager.site import THINKING_TOGGLE
from llmmanager.verdict import parse_verdict

DEFAULT_ROUNDS = 3
NO_VERDICT = "critique had no verdict"
NO_REASONS = "the critic found a blocking defect but gave no reasons"
# What parsing finds when the output only repeats our own format text (the agent
# reading the brief back) and the critic gave no verdict of its own.
_FORMAT_ECHO = parse_verdict(REVIEW_FORMAT).reasons


def critique_prompt(task: Task) -> str:
    """The instructions for the critic: list blocking defects, end with a verdict."""
    # The task is filled last so placeholder-like text inside it is left as written.
    return assets.fill(assets.read_text("prompts/critique.md"), format=REVIEW_FORMAT, task=task_block(task))


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run one task with the refine strategy."""
    result = TaskResult(task_id=task.id, status=STATUS_FAILED, strategy=STRATEGY_REFINE)
    started = time.monotonic()
    try:
        _refine(task, ctx, workdir, task_dir, result)
    except Exception as exc:  # a collaborator broke: record it, let the run continue
        result.status = STATUS_ERROR
        result.reason = str(exc) or type(exc).__name__
    result.extra["rounds_used"] = len(result.attempts)
    result.duration_s = time.monotonic() - started
    return result


def _refine(task: Task, ctx: RunContext, workdir: Path, task_dir: Path, result: TaskResult) -> None:
    rounds = _rounds(task)
    if rounds < 1:
        result.status = STATUS_ERROR
        result.reason = "option rounds must be a positive whole number, got %r" % (task.options.get("rounds"),)
        return
    site = ctx.site
    worker = site.role_model("execute")
    critic = site.opposite(worker)
    variant = "think" if site.model(worker).thinking == THINKING_TOGGLE else ""
    task_dir.mkdir(parents=True, exist_ok=True)

    feedback = ""
    for number in range(1, rounds + 1):
        pass_started = time.monotonic()
        mode = MODE_FRESH if number == 1 else MODE_FIX
        attempt_dir = task_dir / ("attempt-%d" % number)
        attempt_dir.mkdir(parents=True, exist_ok=True)

        work = ctx.engine.run_agent(
            agent=AGENT_WORKER,
            model_alias=worker,
            prompt=worker_brief(task, mode=mode, feedback=feedback, attempt=number),
            workdir=workdir,
            timeout_s=site.limit("execute_timeout_s"),
            log_dir=attempt_dir,
            variant=variant,
        )
        # The checks and the critic decide; a worker process that ended badly may still have finished the work.
        report = ctx.checker(task, workdir)
        _write(attempt_dir / "checks.txt", report.summary())

        critique = ctx.engine.run_agent(
            agent=AGENT_REVIEWER,
            model_alias=critic,
            prompt=critique_prompt(task),
            workdir=workdir,
            timeout_s=site.limit("review_timeout_s"),
            log_dir=attempt_dir / "critique",
        )
        verdict = _critic_verdict(critique)
        _write(task_dir / ("critique-%d.md" % number), verdict.raw.strip() or "(the critic produced no output)")

        accepted = report.ok and verdict.passed
        result.attempts.append(
            AttemptRecord(
                number=number,
                model_alias=worker,
                mode=mode,
                engine_ok=work.ok,
                checks_ok=report.ok,
                review_ok=verdict.passed,
                duration_s=time.monotonic() - pass_started,
                failure="" if accepted else _short_failure(report, verdict),
            )
        )
        if accepted:
            result.status = STATUS_PASSED
            return
        feedback = _feedback(report, verdict)

    result.reason = result.attempts[-1].failure


def _write(path: Path, text: str) -> None:
    """Write a log file with ``\\n`` newlines on every platform."""
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


def _rounds(task: Task) -> int:
    """The maximum number of work passes; 0 when the option is not a number."""
    try:
        return int(task.options.get("rounds", DEFAULT_ROUNDS))
    except ValueError:
        return 0


def _critic_verdict(critique: EngineResult) -> Verdict:
    """The critic's verdict. A failed run or a missing VERDICT line is a FAIL."""
    verdict = _stated_verdict(critique)
    raw = verdict.raw if verdict else critique.text or critique.raw_stdout
    if not critique.ok:
        # Partial output may quote "VERDICT: PASS" without the critic having reached a verdict.
        if critique.timed_out:
            cause = "timed out"
        elif critique.error:
            cause = critique.error
        else:
            cause = "exit code %s" % critique.returncode
        return Verdict(passed=False, reasons=["critic run failed: %s" % cause], raw=raw, well_formed=False)
    if verdict is None:
        return Verdict(passed=False, reasons=[NO_VERDICT], raw=raw, well_formed=False)
    if not verdict.passed and not verdict.reasons:
        verdict.reasons = [NO_REASONS]
    return verdict


def _stated_verdict(critique: EngineResult) -> Optional[Verdict]:
    """The verdict the critic wrote itself (text first, then raw stdout), or None."""
    for output in (critique.text, critique.raw_stdout):
        verdict = parse_verdict(output)
        if verdict.well_formed and verdict.reasons != _FORMAT_ECHO:
            return verdict
    return None


def _feedback(report: CheckReport, verdict: Verdict) -> str:
    """What the next pass must repair: the failing check summary plus the critic's reasons."""
    parts: List[str] = []
    if not report.ok:
        parts.append("Check results:\n%s" % report.summary())
    if not verdict.passed:
        parts.append("Critic findings (blocking defects):\n%s" % "\n".join("- %s" % r for r in verdict.reasons))
    return "\n\n".join(parts)


def _short_failure(report: CheckReport, verdict: Verdict) -> str:
    """One line saying why a pass was not accepted."""
    parts: List[str] = []
    if not report.ok:
        parts.append("checks failed: %s" % report.failures()[0].target)
    if not verdict.passed:
        parts.append("critic: %s" % verdict.reasons[0])
    return " ".join("; ".join(parts).split())
