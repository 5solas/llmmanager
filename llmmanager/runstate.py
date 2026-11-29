"""The run folder: where one run keeps its state, results and logs.

Layout of ``<runs root>/<run id>/``::

    state.json                  current run state (replaced atomically)
    results.jsonl               one JSON line per settled task
    tasks/<task id>/attempt-<n>/  briefs, agent output, check logs

Runs of the queue are direct children of the runs root. Runs started by a
strategy command live one level down, in ``<runs root>/adhoc/<run id>/``.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from llmmanager.contracts import TaskResult
from llmmanager.errors import LlmManagerError

STATE_FILE = "state.json"
RESULTS_FILE = "results.jsonl"
ADHOC_DIR = "adhoc"

_NUMBERED_ID = re.compile(r"^(\d{8}-\d{6})-(\d+)$")


def new_run_id(now: Optional[datetime] = None) -> str:
    """A run id made from the time: ``YYYYMMDD-HHMMSS``."""
    return (now or datetime.now()).strftime("%Y%m%d-%H%M%S")


class RunDir:
    """One run's folder under the runs root."""

    def __init__(self, runs_root: Path, run_id: str) -> None:
        self.run_id = run_id
        self.path = Path(runs_root) / run_id

    def ensure(self) -> None:
        """Create the run folder when it does not exist yet."""
        self.path.mkdir(parents=True, exist_ok=True)

    def task_dir(self, task_id: str) -> Path:
        """The folder of one task, created on demand."""
        path = self.path / "tasks" / task_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def attempt_dir(self, task_id: str, number: int) -> Path:
        """The folder of one attempt of a task, created on demand."""
        path = self.task_dir(task_id) / ("attempt-%d" % number)
        path.mkdir(exist_ok=True)
        return path

    def save_state(self, state: dict) -> None:
        """Replace ``state.json`` atomically, so an interruption never leaves half a file."""
        text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        temp = self.write_text(STATE_FILE + ".tmp", text)
        os.replace(str(temp), str(self.path / STATE_FILE))

    def load_state(self) -> dict:
        """The saved state, or ``{}`` when none was saved."""
        file = self.path / STATE_FILE
        try:
            state = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise LlmManagerError("cannot read run state file %s: %s" % (file, exc.strerror or exc))
        except ValueError as exc:
            raise LlmManagerError("run state file %s is not valid JSON: %s" % (file, exc))
        if not isinstance(state, dict):
            raise LlmManagerError("run state file %s must contain a JSON object" % file)
        return state

    def append_result(self, result: TaskResult) -> None:
        """Append one task result as a JSON line to ``results.jsonl``."""
        self.ensure()
        line = json.dumps(result.to_json(), ensure_ascii=False, default=str)
        with open(str(self.path / RESULTS_FILE), "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")

    def read_results(self) -> List[dict]:
        """Every recorded task result, oldest first. A line cut off by an interruption is skipped."""
        file = self.path / RESULTS_FILE
        try:
            data = file.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise LlmManagerError("cannot read run results file %s: %s" % (file, exc.strerror or exc))
        rows: List[dict] = []
        # Records end with "\n" only: text inside a record may hold U+2028 and other
        # characters that str.splitlines() treats as line ends. Each line is decoded on
        # its own, so a line cut inside a multibyte character does not hide the others.
        for line in data.split(b"\n"):
            try:
                row = json.loads(line.decode("utf-8"))
            except ValueError:  # includes UnicodeDecodeError
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def write_text(self, name: str, text: str) -> Path:
        """Write a text file inside the run folder and return its path."""
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path


def new_run_dir(runs_root: Path, now: Optional[datetime] = None, adhoc: bool = False) -> RunDir:
    """Create a fresh run folder; ``-2``, ``-3`` ... is added to the id when that folder exists."""
    root = Path(runs_root) / ADHOC_DIR if adhoc else Path(runs_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LlmManagerError("cannot create runs folder %s: %s" % (root, exc.strerror or exc))
    base = new_run_id(now)
    number = 1
    while True:
        run = RunDir(root, base if number == 1 else "%s-%d" % (base, number))
        try:
            # Creating the folder is the claim: two runs started together never share one.
            run.path.mkdir()
        except FileExistsError:
            number += 1
        except OSError as exc:
            raise LlmManagerError("cannot create run folder %s: %s" % (run.path, exc.strerror or exc))
        else:
            return run


def _run_order(run_id: str) -> Tuple[str, int]:
    """Sort key that puts ``<id>-10`` after ``<id>-2`` and before the next second."""
    numbered = _NUMBERED_ID.match(run_id)
    return (numbered.group(1), int(numbered.group(2))) if numbered else (run_id, 1)


def list_runs(runs_root: Path) -> List[str]:
    """Run ids under ``runs_root``, oldest first, without the adhoc folder; ``[]`` when the folder is missing."""
    root = Path(runs_root)
    if not root.is_dir():
        return []
    run_ids = [entry.name for entry in root.iterdir() if entry.is_dir() and entry.name != ADHOC_DIR]
    return sorted(run_ids, key=_run_order)


def latest_run(runs_root: Path) -> Optional[RunDir]:
    """The run with the newest id, or None when there are no runs."""
    run_ids = list_runs(runs_root)
    return RunDir(runs_root, run_ids[-1]) if run_ids else None
