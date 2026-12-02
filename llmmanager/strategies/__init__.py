"""Ways of executing one task.

Each strategy is a module in this package that exposes
``execute(task, ctx, workdir, task_dir) -> TaskResult``. A strategy is found
by its module name, so adding one means adding one file.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from llmmanager.contracts import StrategyProtocol, Task
from llmmanager.errors import LlmManagerError


def get_strategy(name: str) -> StrategyProtocol:
    """Return ``llmmanager.strategies.<name>.execute``. Raises LlmManagerError for an unknown name."""
    unknown = LlmManagerError("unknown strategy: %s" % (name,))
    if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
        raise unknown
    module_name = "%s.%s" % (__name__, name)
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:
            raise  # the strategy exists but one of its own imports is broken
        raise unknown from exc
    execute = getattr(module, "execute", None)
    if not callable(execute):
        raise unknown
    return execute


def task_workdir(task: Task, default: Path) -> Path:
    """The folder a task works in: its own workdir (relative ones resolve against ``default``) or ``default``."""
    if task.workdir is None:
        return default
    return default / task.workdir
