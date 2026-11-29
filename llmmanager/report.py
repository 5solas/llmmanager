"""Summaries of one run: the Korean ``report.md`` text and the short status lines."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED, STATUS_PASSED, STATUS_SKIPPED
from llmmanager.runstate import RunDir

_STATUSES = (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)
_LABELS = {
    STATUS_PASSED: "통과",
    STATUS_FAILED: "실패",
    STATUS_SKIPPED: "건너뜀",
    STATUS_ERROR: "오류",
}
# Keys of TaskResult.extra that hold the path (or a list of paths) of a strategy's result file.
_RESULT_FILES = (
    ("comparison_file", "후보 비교"),
    ("answer_file", "답변"),
    ("panel_file", "패널 검토"),
    ("critique_files", "비평"),
)


def _text(record: dict, key: str) -> str:
    """One field as text; a missing or null field is empty."""
    value = record.get(key)
    return "" if value is None else str(value)


def _attempts(row: dict) -> List[dict]:
    attempts = row.get("attempts")
    return [attempt for attempt in attempts if isinstance(attempt, dict)] if isinstance(attempts, list) else []


def _latest_results(run: RunDir) -> List[dict]:
    """One result per task, in first-seen order; a resumed run's later line replaces the earlier one."""
    latest: Dict[str, dict] = {}
    for row in run.read_results():
        latest[_text(row, "task_id")] = row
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
    status = _text(row, "status")
    lines = [
        "### %s (%s)" % (_text(row, "task_id"), _LABELS.get(status, status)),
        "",
        "사유: %s" % (_text(row, "reason") or "기록된 사유가 없습니다."),
        "",
    ]
    attempts = _attempts(row)
    failure = _text(attempts[-1], "failure").strip() if attempts else ""
    if failure:
        last = attempts[-1]
        lines += [
            "마지막 시도 (%s회차, 모델 %s):"
            % (_text(last, "number") or len(attempts), _text(last, "model_alias") or "-"),
            "",
            _code_block(failure),
            "",
        ]
    return lines


def _result_file_lines(rows: List[dict]) -> List[str]:
    """One line per result file that a strategy recorded in a task's ``extra``."""
    lines: List[str] = []
    for row in rows:
        extra = row.get("extra")
        if not isinstance(extra, dict):
            continue
        for key, label in _RESULT_FILES:
            value = extra.get(key)
            for path in value if isinstance(value, list) else [value]:
                if path:
                    lines.append("- %s, %s: `%s`" % (_text(row, "task_id"), label, path))
    return lines


def _repository(workdir: str) -> str:
    """The nearest folder at or above the work folder that holds ``.git``; the work folder when there is none."""
    folder = Path(workdir)
    try:
        for candidate in [folder] + list(folder.parents):
            if (candidate / ".git").exists():
                return str(candidate)
    except (OSError, ValueError):  # an unreadable folder, or a path the system rejects
        pass
    return workdir


def _merge_lines(rows: List[dict]) -> List[str]:
    """One line per repository and run branch; tasks of one repository share the line."""
    merges: List[Tuple[str, str]] = []
    for row in rows:
        branch = _text(row, "branch")
        if not branch:
            continue
        workdir = _text(row, "workdir")
        merge = (_repository(workdir) if workdir else "", branch)
        if merge not in merges:
            merges.append(merge)
    return [
        "- 저장소 `%s`: 브랜치 `%s`" % (repository, branch) if repository else "- `%s`" % branch
        for repository, branch in merges
    ]


def _left_on_run_branch(state: dict) -> List[Tuple[str, str]]:
    """Folder and branch of every repository the runner could not return to its original branch."""
    entries = state.get("left_on_run_branch")
    left: List[Tuple[str, str]] = []
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and (_text(entry, "folder") or _text(entry, "branch")):
            left.append((_text(entry, "folder"), _text(entry, "branch")))
    return left


def _unmoved(rows: List[dict]) -> List[Tuple[dict, str]]:
    """Every settled task whose file the runner could not move out of ``ready``, with the recorded error."""
    unmoved: List[Tuple[dict, str]] = []
    for row in rows:
        extra = row.get("extra")
        note = _text(extra, "queue_move_error") if isinstance(extra, dict) else ""
        if note:
            unmoved.append((row, note))
    return unmoved


def _warning_lines(run: RunDir, rows: List[dict]) -> List[str]:
    """Sections for what the person must put right by hand; nothing when the run left nothing behind."""
    lines: List[str] = []
    left = _left_on_run_branch(run.load_state())
    if left:
        lines += [
            "## 실행 브랜치에 남은 저장소",
            "",
            "아래 저장소는 원래 브랜치로 돌아가지 못하고 실행 브랜치에 남아 있습니다. "
            "작업이 남긴 변경이 작업 트리에 있을 수 있습니다.",
            "저장소에서 `git status`로 남은 변경을 확인해 정리한 다음 원래 브랜치를 직접 체크아웃하세요. "
            "변경이 남아 있는 동안에는 이 저장소의 작업을 다음 실행에서 건너뜁니다.",
            "",
        ]
        lines += ["- 저장소 `%s`: 브랜치 `%s`" % entry for entry in left]
        lines.append("")
    unmoved = _unmoved(rows)
    if unmoved:
        lines += [
            "## 옮기지 못한 작업 파일",
            "",
            "아래 작업은 결과가 확정됐지만 작업 파일을 옮기지 못했습니다. "
            "파일이 `ready/`에 남아 있으면 다음 실행에서 다시 실행되므로 직접 옮기세요.",
            "",
        ]
        for row, note in unmoved:
            status = _text(row, "status")
            lines.append(
                "- %s (%s): 옮길 곳 `%s/`. 기록된 오류: %s"
                % (
                    _text(row, "task_id"),
                    _LABELS.get(status, status),
                    "done" if status == STATUS_PASSED else "failed",
                    " ".join(note.split()),
                )
            )
        lines.append("")
    return lines


def build_report(run: RunDir) -> str:
    """The Korean Markdown report of a run: warnings, counts, a task table, failure causes, files and branches."""
    lines = [
        "# llmmanager 실행 보고서",
        "",
        "- 실행 ID: `%s`" % run.run_id,
        "- 실행 폴더: `%s`" % run.path,
        "",
    ]
    rows = _latest_results(run)
    lines += _warning_lines(run, rows)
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
        status = _text(row, "status")
        attempts = _attempts(row)
        cells = [
            _text(row, "task_id"),
            _LABELS.get(status, status),
            _text(row, "strategy"),
            len(attempts),
            ", ".join(_text(attempt, "model_alias") or "-" for attempt in attempts) or "-",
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
        lines += ["- %s: %s" % (_text(row, "task_id"), _text(row, "reason") or "-") for row in skipped]
        lines.append("")

    result_files = _result_file_lines(rows)
    if result_files:
        lines += ["## 결과 파일", ""] + result_files + [""]

    lines += ["## 병합할 브랜치", ""]
    lines += _merge_lines(rows) or ["병합할 브랜치가 없습니다."]
    lines.append("")
    return "\n".join(lines)


def build_status(run: RunDir) -> str:
    """A few plain lines for the terminal: run id, state, counts and a line per kind of warning."""
    rows = _latest_results(run)
    counts = _counts(rows)
    state = run.load_state()
    lines = [
        "run: %s" % run.run_id,
        "status: %s" % (_text(state, "status") or "unknown"),
        "  ".join("%s: %d" % (status, counts[status]) for status in _STATUSES),
    ]
    left = _left_on_run_branch(state)
    if left:
        lines.append("warning: repository left on its run branch: %s" % "; ".join("%s (%s)" % entry for entry in left))
    unmoved = _unmoved(rows)
    if unmoved:
        lines.append(
            "warning: task file not moved, runs again while it is in ready: %s"
            % ", ".join(_text(row, "task_id") for row, _ in unmoved)
        )
    return "\n".join(lines)
