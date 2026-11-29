"""Summaries of one run: the Korean ``report.md`` text and the short status lines."""

from __future__ import annotations

from typing import Dict, List

from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED, STATUS_PASSED, STATUS_SKIPPED
from llmmanager.runstate import RunDir

_STATUSES = (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)
_LABELS = {
    STATUS_PASSED: "통과",
    STATUS_FAILED: "실패",
    STATUS_SKIPPED: "건너뜀",
    STATUS_ERROR: "오류",
}


def _latest_results(run: RunDir) -> List[dict]:
    """One result per task, in first-seen order; a resumed run's later line replaces the earlier one."""
    latest: Dict[str, dict] = {}
    for row in run.read_results():
        latest[str(row.get("task_id", ""))] = row
    return list(latest.values())


def _counts(rows: List[dict]) -> Dict[str, int]:
    return {status: sum(1 for row in rows if row.get("status") == status) for status in _STATUSES}


def _cell(value: object) -> str:
    """Text that is safe inside one Markdown table cell."""
    return " ".join(str(value).split()).replace("|", "\\|")


def _duration(seconds: object) -> str:
    seconds = float(seconds or 0)
    if seconds < 60:
        return "%.1f초" % seconds
    minutes, rest = divmod(int(round(seconds)), 60)
    return "%d분 %02d초" % (minutes, rest)


def _code_block(text: str) -> str:
    """An indented code block: unlike a fence, no content can end it early."""
    return "\n".join("    " + line for line in text.splitlines())


def _failure_lines(row: dict) -> List[str]:
    status = row.get("status", "")
    lines = [
        "### %s (%s)" % (row.get("task_id", ""), _LABELS.get(status, status)),
        "",
        "사유: %s" % (row.get("reason") or "기록된 사유가 없습니다."),
        "",
    ]
    attempts = row.get("attempts") or []
    failure = attempts[-1].get("failure", "") if attempts else ""
    if failure.strip():
        last = attempts[-1]
        lines += [
            "마지막 시도 (%s회차, 모델 %s):" % (last.get("number", len(attempts)), last.get("model_alias", "")),
            "",
            _code_block(failure.strip()),
            "",
        ]
    return lines


def build_report(run: RunDir) -> str:
    """The Korean Markdown report of a run: counts, a task table, failure causes and branches to merge."""
    lines = [
        "# llmmanager 실행 보고서",
        "",
        "- 실행 ID: `%s`" % run.run_id,
        "- 실행 폴더: `%s`" % run.path,
        "",
    ]
    rows = _latest_results(run)
    if not rows:
        lines += ["기록된 작업 결과가 없습니다.", ""]
        return "\n".join(lines)

    counts = _counts(rows)
    lines += ["## 요약", "", "- 전체: %d" % len(rows)]
    lines += ["- %s: %d" % (_LABELS[status], counts[status]) for status in _STATUSES]
    lines += [
        "",
        "## 작업",
        "",
        "| 작업 | 상태 | 전략 | 시도 | 시도별 모델 | 소요 시간 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        status = row.get("status", "")
        attempts = row.get("attempts") or []
        cells = [
            row.get("task_id", ""),
            _LABELS.get(status, status),
            row.get("strategy", ""),
            len(attempts),
            ", ".join(str(attempt.get("model_alias", "")) for attempt in attempts) or "-",
            _duration(row.get("duration_s")),
        ]
        lines.append("| %s |" % " | ".join(_cell(cell) for cell in cells))

    lines += ["", "## 실패 원인", ""]
    failed = [row for row in rows if row.get("status") in (STATUS_FAILED, STATUS_ERROR)]
    if not failed:
        lines += ["실패한 작업이 없습니다.", ""]
    for row in failed:
        lines += _failure_lines(row)

    skipped = [row for row in rows if row.get("status") == STATUS_SKIPPED]
    if skipped:
        lines += ["## 건너뛴 작업", ""]
        lines += ["- %s: %s" % (row.get("task_id", ""), row.get("reason") or "-") for row in skipped]
        lines.append("")

    lines += ["## 병합할 브랜치", ""]
    branches: List[str] = []
    for row in rows:
        branch = row.get("branch") or ""
        if branch and branch not in branches:
            branches.append(branch)
    if branches:
        lines += ["- `%s`" % branch for branch in branches]
    else:
        lines.append("병합할 브랜치가 없습니다.")
    lines.append("")
    return "\n".join(lines)


def build_status(run: RunDir) -> str:
    """A few plain lines for the terminal: run id, state and counts."""
    counts = _counts(_latest_results(run))
    return "\n".join(
        [
            "run: %s" % run.run_id,
            "status: %s" % run.load_state().get("status", "unknown"),
            "  ".join("%s: %d" % (status, counts[status]) for status in _STATUSES),
        ]
    )
