"""The task queue: one folder per state, one Markdown file per task.

Files are moved between ``draft``, ``ready``, ``done`` and ``failed``. Only
``ready`` is ever executed (see design 5.7 step 5 and 5.8).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from llmmanager.contracts import Task
from llmmanager.errors import LlmManagerError

STATES = ("draft", "ready", "done", "failed")


class QueueError(LlmManagerError):
    """The state folders could not be created, or a task file could not be moved between them."""


def _reason(exc: OSError) -> str:
    # os.strerror, not str(exc): the Windows text of an OSError is in the system language.
    return os.strerror(exc.errno) if exc.errno else type(exc).__name__


class Queue:
    """Task files under ``root``, grouped into state folders."""

    def __init__(self, root: Path, loader: Optional[Callable[[Path], Task]] = None) -> None:
        self.root = Path(root)
        self.errors: List[Tuple[Path, str]] = []  # files rejected by the last list_tasks/ready_in_order
        self._loader = loader

    def ensure_dirs(self) -> None:
        """Create the state folders that do not exist yet. Raises QueueError when it cannot."""
        for state in STATES:
            folder = self.dir(state)
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise QueueError(
                    "cannot create queue folder %s: %s; check queue_dir in the site file" % (folder, _reason(exc))
                )

    def dir(self, state: str) -> Path:
        """The folder holding the task files in ``state``."""
        if state not in STATES:
            raise ValueError("unknown queue state %r (expected one of %s)" % (state, ", ".join(STATES)))
        return self.root / state

    def list_tasks(self, state: str) -> List[Task]:
        """Tasks in ``state`` by file name. Rejected files are skipped and listed in ``self.errors``."""
        tasks, self.errors = self._read(state)
        return tasks

    def ready_in_order(self) -> List[Task]:
        """Ready tasks, each after the ready tasks it depends on, otherwise in file-name order.

        Of the files that share an id only the first by file name is returned; the others go to ``self.errors``.
        """
        pending = self._first_of_each_id(self.list_tasks("ready"))
        ready_ids = {task.id for task in pending}
        placed: Set[str] = set()
        ordered: List[Task] = []
        while pending:
            for index, task in enumerate(pending):
                if all(dep in placed or dep not in ready_ids for dep in task.depends):
                    break
            else:
                # Only tasks in or behind a dependency cycle are left: keep file-name order.
                ordered.extend(pending)
                break
            ordered.append(pending.pop(index))
            placed.add(task.id)
        return ordered

    def done_ids(self) -> Set[str]:
        """Ids of the tasks in ``done``. Leaves ``self.errors`` as it is."""
        return {task.id for task in self._read("done")[0]}

    def unmet_dependencies(self, task: Task, satisfied: Set[str]) -> List[str]:
        """The dependencies of ``task`` that are not in ``satisfied``."""
        return [dep for dep in task.depends if dep not in satisfied]

    def move(self, task: Task, state: str) -> Path:
        """Move the task's file into the ``state`` folder and update ``task.path``. Raises QueueError when it cannot."""
        folder = self.dir(state)
        source = task.path
        if source is None:
            raise ValueError("task %r has no file to move" % (task.id,))
        if source.parent.resolve() == folder.resolve():
            return source
        target = folder / source.name
        try:
            folder.mkdir(parents=True, exist_ok=True)
            number = 2
            while target.exists():
                target = folder / ("%s-%d%s" % (source.stem, number, source.suffix))
                number += 1
            source.rename(target)
        except OSError as exc:
            raise QueueError(
                "cannot move task file %s to %s: %s; check that the file is still there and not open "
                "in another program, then move it by hand" % (source, folder, _reason(exc))
            )
        task.path = target
        return target

    def _read(self, state: str) -> Tuple[List[Task], List[Tuple[Path, str]]]:
        folder = self.dir(state)
        tasks: List[Task] = []
        errors: List[Tuple[Path, str]] = []
        if not folder.is_dir():
            return tasks, errors
        for path in sorted(folder.glob("*.md"), key=lambda p: p.name):
            if not path.is_file():
                continue
            try:
                task = self._load(path)
            except Exception as exc:  # one bad file must not stop the queue
                errors.append((path, str(exc) or type(exc).__name__))
                continue
            if task.path is None:
                task.path = path
            tasks.append(task)
        return tasks, errors

    def _first_of_each_id(self, tasks: List[Task]) -> List[Task]:
        # Two files under one id would share a run folder and one line in the report.
        first: Dict[str, Task] = {}
        kept: List[Task] = []
        for task in tasks:
            owner = first.setdefault(task.id, task)
            if owner is task:
                kept.append(task)
            else:
                self.errors.append(
                    (
                        task.path,
                        "duplicate id %r, already used by %s; give this file its own id"
                        % (task.id, owner.path.name),
                    )
                )
        self.errors.sort(key=lambda error: error[0].name)
        return kept

    def _load(self, path: Path) -> Task:
        if self._loader is None:
            from llmmanager.taskfile import load_task

            self._loader = load_task
        return self._loader(path)
