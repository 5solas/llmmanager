"""The vote strategy: ask one short question in independent sessions and compare the answers.

A majority of identical answers is adopted. Anything else goes to a human,
with every sample's reasoning written to ``answer.md``.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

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

# The example answer in the format line of prompts/vote.md. A weak model may copy it
# verbatim; that is an echo of the brief, not an answer.
_PLACEHOLDER = "<short answer>"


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
            log_dir=task_dir / ("sample-%d" % index),
        )
    except Exception as exc:  # one broken session must not lose the other samples
        return _Sample(index, model, "", "", False, 0.0, "engine error: %s" % exc)
    text = result.text or result.raw_stdout
    answer = parse_marker(text, "ANSWER") or ""
    echoed = normalize_answer(answer) == normalize_answer(_PLACEHOLDER)
    if echoed or not normalize_answer(answer):
        answer = ""
    if answer:
        failure = ""
    elif echoed:
        failure = "placeholder instead of an answer"
    elif result.timed_out:
        failure = "timed out"
    elif result.error:
        failure = result.error
    elif not result.ok:
        failure = "exit code %s" % result.returncode
    else:
        failure = "no ANSWER line"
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
            "- 로그 폴더: sample-%d" % sample.index,
            "",
            "근거:",
            "",
            sample.text.strip() or "(출력 없음)",
        ]
    return "\n".join(lines) + "\n"


def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
    """Run the task with the vote strategy: N independent answers, adopted when more than half agree."""
    started = time.monotonic()
    raw_count = task.options.get("samples", 3)
    try:
        count = int(raw_count)
    except ValueError:
        count = 0
    if count < 1:
        return TaskResult(
            task.id, STATUS_ERROR, STRATEGY_VOTE, reason="samples must be a positive integer, got %r" % (raw_count,)
        )

    prompt = build_prompt(task)
    timeout_s = ctx.site.limit("review_timeout_s")
    with ThreadPoolExecutor(max_workers=min(count, ctx.site.limit("concurrency"))) as pool:
        samples = list(pool.map(lambda i: _run_sample(ctx, prompt, workdir, task_dir, timeout_s, i), range(count)))

    groups: Dict[str, List[_Sample]] = {}  # normalized answer -> the samples that gave it
    for sample in samples:
        if sample.answer:
            groups.setdefault(normalize_answer(sample.answer), []).append(sample)
    ranked = sorted(groups.values(), key=len, reverse=True)
    # Each group is shown with the answer text of its first sample.
    tally = dict((members[0].answer, len(members)) for members in ranked)
    winner = ranked[0][0].answer if ranked and len(ranked[0]) * 2 > count else ""

    _write(task_dir / "answer.md", _answer_md(task, samples, tally, winner))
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
        duration_s=time.monotonic() - started,
        extra={"answer": winner, "tally": tally},
    )
    if not winner:
        result.reason = "no agreement"
        result.extra["needs_human"] = True
    return result
