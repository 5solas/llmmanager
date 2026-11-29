"""Exception types shared by all modules."""

from __future__ import annotations


class LlmManagerError(Exception):
    """Base class. The CLI prints the message and exits with code 2."""


class SiteError(LlmManagerError):
    """The site file is missing, unreadable or invalid."""

    def __init__(self, problems):
        if isinstance(problems, str):
            problems = [problems]
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


class TaskFileError(LlmManagerError):
    """A task file does not follow the task format."""


class EngineError(LlmManagerError):
    """The agent engine command could not be built or started."""


class InstallError(LlmManagerError):
    """Installing, backing up or restoring configuration failed."""


class GitError(LlmManagerError):
    """A git operation needed for run safety failed."""
