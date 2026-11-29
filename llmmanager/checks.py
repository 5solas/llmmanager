"""Machine checks for one task: deliverable files, then check commands.

The runner calls this instead of trusting the agent's own claim of success
(design 5.6, 5.7 step 2).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Optional

from llmmanager.contracts import CheckItem, CheckReport, ProcResult, RunCommand, Task

OUTPUT_TAIL_CHARS = 4000
TRUNCATED = "...(truncated)...\n"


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
    report = CheckReport()
    for target in task.deliverables:
        report.items.append(_deliverable_item(target, workdir))
    for command in task.checks:
        result = run(command, cwd=workdir, timeout=timeout_s, shell=True)
        detail = "" if result.ok else _failure_detail(result, timeout_s)
        report.items.append(
            CheckItem(kind="command", target=command, ok=result.ok, detail=detail, duration_s=result.duration_s)
        )
    return report
