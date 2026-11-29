"""Machine checks for one task: deliverable files, then check commands.

The runner calls this instead of trusting the agent's own claim of success
(design 5.6, 5.7 step 2).
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import replace
from pathlib import Path
from typing import List, Optional, Tuple

from llmmanager.contracts import CheckItem, CheckReport, ProcResult, RunCommand, Task

OUTPUT_TAIL_CHARS = 4000
TRUNCATED = "...(truncated)...\n"


def _fair_shares(sizes: List[int], budget: int) -> List[int]:
    """Split ``budget`` between the sizes: none gets more than it needs, the smallest are served first."""
    shares = [0] * len(sizes)
    order = sorted(range(len(sizes)), key=lambda index: sizes[index])
    for served, index in enumerate(order):
        shares[index] = min(sizes[index], budget // (len(order) - served))
        budget -= shares[index]
    return shares


def _reason_and_output(item: CheckItem) -> Tuple[str, str, bool]:
    """Split a failed item's detail into its reason line, its output and "the output is already cut"."""
    if item.ok:
        return item.detail, "", False
    reason, _, output = item.detail.rstrip().partition("\n")
    if output.startswith(TRUNCATED):
        return reason, output[len(TRUNCATED) :], True
    return reason, output, False


class _FittedReport(CheckReport):
    """The report ``run_checks`` returns: a summary over budget loses command output, not what failed."""

    def summary(self, max_chars: int = 4000) -> str:
        """Text for feeding failures back to the model; each long output is cut at its head."""
        full = super().summary(sys.maxsize)
        if len(full) <= max_chars:
            return full
        parts = [_reason_and_output(item) for item in self.items]
        bare = CheckReport([replace(item, detail=part[0]) for item, part in zip(self.items, parts)])
        cut_marks = sum(1 for part in parts if part[1]) * (1 + len(TRUNCATED))
        budget = max_chars - len(bare.summary(sys.maxsize)) - cut_marks
        if budget < 0:  # the header and reason lines alone do not fit
            return super().summary(max_chars)
        shares = _fair_shares([len(part[1]) for part in parts], budget)
        fitted = CheckReport()
        for item, (detail, output, already_cut), share in zip(self.items, parts, shares):
            if output:
                mark = TRUNCATED if already_cut or share < len(output) else ""
                detail = "%s\n%s%s" % (detail, mark, output[len(output) - share :])
            fitted.items.append(replace(item, detail=detail))
        return fitted.summary(sys.maxsize)


def _deliverable_item(target: str, workdir: Path) -> CheckItem:
    path = workdir / target  # an absolute target replaces workdir
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        detail = "missing"
    except (OSError, ValueError) as exc:  # no permission, name too long, NUL in the name, ...
        code = getattr(exc, "errno", None)
        # os.strerror, not exc.strerror: on Windows the latter is in the system language.
        detail = "cannot check: %s" % (os.strerror(code) if code else exc)
    else:
        if not stat.S_ISREG(info.st_mode):
            detail = "not a file"
        elif info.st_size == 0:
            detail = "empty"
        else:
            detail = ""
    return CheckItem(kind="deliverable", target=target, ok=not detail, detail=detail)


def _failure_detail(result: ProcResult, timeout_s: int) -> str:
    if result.timed_out:
        reason = "timed out after %ds" % timeout_s
    elif result.error:
        reason = result.error
    else:
        reason = "exit code %s" % result.returncode
    output = "\n".join(part.rstrip() for part in (result.stdout, result.stderr) if part.strip())
    if len(output) > OUTPUT_TAIL_CHARS:
        output = TRUNCATED + output[-OUTPUT_TAIL_CHARS:]
    return "%s\n%s" % (reason, output) if output else reason


def run_checks(task: Task, workdir: Path, *, timeout_s: int, run: Optional[RunCommand] = None) -> CheckReport:
    """Check the task's deliverable files, then run every check command in ``workdir``."""
    if run is None:
        from llmmanager.proc import run
    workdir = Path(workdir)
    report = _FittedReport()
    for target in task.deliverables:
        report.items.append(_deliverable_item(target, workdir))
    for command in task.checks:
        result = run(command, cwd=workdir, timeout=timeout_s, shell=True)
        detail = "" if result.ok else _failure_detail(result, timeout_s)
        report.items.append(
            CheckItem(kind="command", target=command, ok=result.ok, detail=detail, duration_s=result.duration_s)
        )
    return report
