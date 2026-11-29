"""The vote strategy: ask one short question in independent sessions and compare the answers.

A majority of identical answers is adopted. Anything else goes to a human,
with every sample's reasoning written to ``answer.md``. An adopted answer
passes the task only when the task's deliverables and checks pass as well.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set

from llmmanager import assets
from llmmanager.contracts import (
    AGENT_REVIEWER,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_VOTE,
    AttemptRecord,
    RunContext,
    Task,
    TaskResult,
)
from llmmanager.site import ALIASES
from llmmanager.verdict import parse_marker

# Quotes, sentence punctuation, brackets and Markdown emphasis. Characters that can
# change an answer's meaning (+ - # % $ /) are kept, so "C++" is not "C" and "-1" is not "1".
_SURROUNDING = " .,;:!?\"'`*_()[]{}<>“”‘’"

# How often the wait for the samples wakes up. A wait without a timeout does not notice
# Ctrl+C on Windows until a session ends.
_POLL_S = 0.2


@dataclass
class _Sample:
    index: int
    model: str
    answer: str  # "" when the sample is invalid
    text: str  # the session's reply: the reasoning
    engine_ok: bool
    duration_s: float
    failure: str


def normalize_answer(text: str) -> str:
    """The form answers are compared in: casefolded, whitespace collapsed, surrounding punctuation and quotes removed."""
    return " ".join(text.casefold().split()).strip(_SURROUNDING)


def build_prompt(task: Task) -> str:
    """The brief every sample session receives."""
    question = task.goal.strip()
    if task.context.strip():
        question += "\n\n## Context\n" + task.context.strip()
    return assets.fill(assets.read_text("prompts/vote.md"), question=question)


def _run_sample(ctx: RunContext, prompt: str, workdir: Path, task_dir: Path, timeout_s: int, index: int) -> _Sample:
    model = ALIASES[index % 2]
    try:
        result = ctx.engine.run_agent(
            agent=AGENT_REVIEWER,
            model_alias=model,
            prompt=prompt,
            workdir=workdir,
            timeout_s=timeout_s,
            log_dir=task_dir / ("sample-%d" % (index + 1)),
            variant="",
        )
    except Exception as exc:  # one broken session must not lose the other samples
        return _Sample(index, model, "", "", False, 0.0, "engine error: %s" % exc)
    text = result.text or result.raw_stdout
    answer = ""
    if not result.ok:  # whatever a failed session printed is not an answer
        failure = "timed out" if result.timed_out else result.error or "exit code %s" % result.returncode
    else:
        answer = parse_marker(text, "ANSWER") or ""
        if not normalize_answer(answer):
            answer = ""
        failure = "" if answer else "no ANSWER line"
    return _Sample(index, model, answer, text, result.ok, result.duration_s, failure)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _answer_md(task: Task, samples: List[_Sample], tally: Dict[str, int], winner: str) -> str:
    lines = ["# 투표 결과: %s" % (task.title or task.id), "", "## 질문", "", task.goal.strip(), "", "## 결정", ""]
    if winner:
        lines.append("%s (표본 %d개 중 %d개 일치)" % (winner, len(samples), tally[winner]))
    else:
        lines += ["합의 없음", "", "과반이 같은 답을 내지 않았습니다. 아래 근거를 읽고 사람이 결정해야 합니다."]
    lines += ["", "## 집계", "", "| 답 | 표본 수 |", "|---|---|"]
    for answer, count in tally.items():
        lines.append("| %s | %d |" % (answer.replace("|", "\\|"), count))
    invalid = len(samples) - sum(tally.values())
    if invalid:
        lines.append("| (답 없음) | %d |" % invalid)
    lines += ["", "## 표본별 답과 근거"]
    for sample in samples:
        lines += [
            "",
            "### 표본 %d" % (sample.index + 1),
            "",
            "- 모델: %s" % sample.model,
            "- 답: %s" % (sample.answer or "답 없음 (%s)" % sample.failure),
            "- 로그 폴더: sample-%d" % (sample.index + 1),
            "",
            "근거:",
            "",
            sample.text.strip() or "(출력 없음)",
        ]
    return "\n".join(lines) + "\n"


def _checks_md(summary: str) -> str:
    """The section of ``answer.md`` that says the adopted answer did not pass the task's checks."""
    lines = [
        "",
        "## 검사",
        "",
        "답은 과반으로 정해졌지만 작업 파일의 산출물·검사 항목을 통과하지 못했습니다. 이 작업은 실패로 기록됩니다.",
        "",
        "```",
        summary,
        "```",
    ]
    return "\n".join(lines) + "\n"


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run the task with the vote strategy: N independent answers, adopted when more than half agree.

    A task that lists deliverables or checks passes only when those pass as well.
    """
    started = time.monotonic()
    count = int(task.options.get("samples", 3))  # taskfile.validate_task has rejected bad values
    prompt = build_prompt(task)
    timeout_s = ctx.site.limit("review_timeout_s")
    workers = min(count, ctx.site.limit("concurrency"))
    pool = ThreadPoolExecutor(max_workers=workers)
    futures: List[Future] = []
    running: Set[Future] = set()
    try:
        # This thread hands a sample to the pool only when a worker is free, so nothing waits
        # in the pool's queue. KeyboardInterrupt is raised in this thread: once Ctrl+C is
        # pending, no further sample starts, even when the same Ctrl+C ended a running session.
        while len(futures) < count or running:
            while len(futures) < count and len(running) < workers:
                future = pool.submit(_run_sample, ctx, prompt, workdir, task_dir, timeout_s, len(futures))
                futures.append(future)
                running.add(future)
            running = wait(running, timeout=_POLL_S, return_when=FIRST_COMPLETED).not_done
    except BaseException:  # KeyboardInterrupt: do not wait for the running sessions, kill them
        pool.shutdown(wait=False, cancel_futures=True)
        from llmmanager import proc  # imported here to keep this module free of it

        proc.kill_all()
        raise
    pool.shutdown()
    samples = [future.result() for future in futures]

    groups: Dict[str, List[_Sample]] = {}  # normalized answer -> the samples that gave it
    for sample in samples:
        if sample.answer:
            groups.setdefault(normalize_answer(sample.answer), []).append(sample)
    ranked = sorted(groups.values(), key=len, reverse=True)
    # Each group is shown with the answer text of its first sample.
    tally = dict((members[0].answer, len(members)) for members in ranked)
    winner = ranked[0][0].answer if ranked and len(ranked[0]) * 2 > count else ""

    answer_file = task_dir / "answer.md"
    answer_text = _answer_md(task, samples, tally, winner)
    _write(answer_file, answer_text)
    if winner and len(task.deliverables) == 1:
        _write(workdir / task.deliverables[0], winner + "\n")

    result = TaskResult(
        task_id=task.id,
        status=STATUS_PASSED if winner else STATUS_FAILED,
        strategy=STRATEGY_VOTE,
        attempts=[
            AttemptRecord(
                number=s.index + 1,
                model_alias=s.model,
                engine_ok=s.engine_ok,
                duration_s=s.duration_s,
                failure=s.failure,
            )
            for s in samples
        ],
        extra={"answer": winner, "tally": tally, "answer_file": os.path.abspath(str(answer_file))},
    )
    if not winner:
        result.reason = "no agreement"
        result.extra["needs_human"] = True
    elif task.checks or task.deliverables:
        # Agreement adopts the answer; the task's own gates still decide whether it is done.
        checks_ok: Optional[bool] = None
        try:
            report = ctx.checker(task, workdir)
        except Exception as exc:
            result.status = STATUS_ERROR
            result.reason = "check error: %s" % (str(exc) or exc.__class__.__name__)
        else:
            checks_ok = report.ok
            summary = report.summary()
            _write(task_dir / "checks.txt", summary + "\n")
            if not report.ok:
                first = report.failures()[0]
                result.status = STATUS_FAILED
                result.reason = "%s check failed: %s" % (first.kind, first.target)
                _write(answer_file, answer_text + _checks_md(summary))
        for record, sample in zip(result.attempts, samples):
            if sample in ranked[0]:  # the samples whose answer was checked
                record.checks_ok = checks_ok
    result.duration_s = time.monotonic() - started
    return result
