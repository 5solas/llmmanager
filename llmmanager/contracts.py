"""Shared data types and protocols.

Every module exchanges these types, so they are defined once here. Modules
receive their collaborators as arguments (dependency injection) instead of
importing each other, which lets each module be built and tested alone.

Python 3.9 compatible: annotations are strings (``from __future__``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Union

# --------------------------------------------------------------------------
# Processes
# --------------------------------------------------------------------------


@dataclass
class ProcResult:
    """Outcome of one external command."""

    argv: Union[List[str], str]
    returncode: Optional[int]  # None when it timed out or could not start
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    error: str = ""  # non-empty when the process could not be started

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error


class RunCommand(Protocol):
    """Signature of ``llmmanager.proc.run``."""

    def __call__(
        self,
        cmd: Union[Sequence[str], str],
        *,
        cwd: Optional[Path] = None,
        timeout: Optional[float] = None,
        env: Optional[Dict[str, str]] = None,
        shell: bool = False,
        input_text: Optional[str] = None,
    ) -> ProcResult: ...


# --------------------------------------------------------------------------
# Generated configuration
# --------------------------------------------------------------------------

AGENT_OPENCODE = "opencode"
AGENT_HERMES = "hermes"
AGENT_OMO = "omo"
AGENT_SKILLS = "skills"
AGENT_DOCS = "docs"
INSTALLABLE_AGENTS = (AGENT_OPENCODE, AGENT_HERMES, AGENT_OMO, AGENT_SKILLS)

KIND_OWNED = "owned"  # file fully owned by llmmanager: replace whole file
KIND_JSON_MERGE = "json-merge"  # shared JSON/JSONC file: merge managed keys only
KIND_HERMES_SET = "hermes-set"  # shared YAML: apply with `hermes config set`
KIND_DOC = "doc"  # written to out/ only, never installed


@dataclass
class HermesSetting:
    """One `hermes config set <key> <value>` call."""

    key: str  # dotted key, e.g. "auxiliary.compression.model"
    value: Any  # str, int, float, bool or list
    verified: bool = True  # False: key name not confirmed from docs
    note: str = ""


@dataclass
class Artifact:
    """One generated file.

    ``relpath`` is where `render` writes it under the output folder (posix
    separators). ``dest`` is where `install` puts it; it may start with ``~``
    and is empty for KIND_DOC.

    ``managed`` depends on ``kind``:
      KIND_JSON_MERGE -> dict: the JSON subtree llmmanager manages
      KIND_HERMES_SET -> list[HermesSetting]
      otherwise       -> None
    """

    agent: str
    relpath: str
    content: str
    kind: str
    dest: str = ""
    managed: Any = None
    note: str = ""  # verification status shown in INSTALL.md


# --------------------------------------------------------------------------
# Tasks and checks
# --------------------------------------------------------------------------

STRATEGY_SINGLE = "single"
STRATEGY_COMPETE = "compete"
STRATEGY_REFINE = "refine"
STRATEGY_VOTE = "vote"
STRATEGY_PANEL = "panel"
STRATEGIES = (
    STRATEGY_SINGLE,
    STRATEGY_COMPETE,
    STRATEGY_REFINE,
    STRATEGY_VOTE,
    STRATEGY_PANEL,
)


@dataclass
class Task:
    """One task file (see design 5.6)."""

    id: str
    title: str
    goal: str
    context: str = ""
    deliverables: List[str] = field(default_factory=list)
    checks: List[str] = field(default_factory=list)
    criteria: List[str] = field(default_factory=list)
    depends: List[str] = field(default_factory=list)
    workdir: Optional[Path] = None  # None: the directory `run` was started in
    strategy: str = STRATEGY_SINGLE
    options: Dict[str, str] = field(default_factory=dict)  # candidates, rounds, samples, pick
    path: Optional[Path] = None  # file it was parsed from
    raw: str = ""


@dataclass
class CheckItem:
    kind: str  # "deliverable" | "command"
    target: str  # file path or command line
    ok: bool
    detail: str = ""  # reason, or the tail of the command output
    duration_s: float = 0.0


@dataclass
class CheckReport:
    items: List[CheckItem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.items)

    def failures(self) -> List[CheckItem]:
        return [item for item in self.items if not item.ok]

    def summary(self, max_chars: int = 4000) -> str:
        """Text for feeding failures back to the model, truncated at the head."""
        lines: List[str] = []
        for item in self.items:
            mark = "PASS" if item.ok else "FAIL"
            lines.append("[%s] %s: %s" % (mark, item.kind, item.target))
            if not item.ok and item.detail:
                lines.append(item.detail.rstrip())
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = "...(truncated)...\n" + text[-max_chars:]
        return text


# --------------------------------------------------------------------------
# Engine and review
# --------------------------------------------------------------------------


@dataclass
class EngineResult:
    """Outcome of one agent invocation."""

    ok: bool  # process exited 0 and did not time out
    text: str  # best-effort final assistant text
    raw_stdout: str = ""
    raw_stderr: str = ""
    returncode: Optional[int] = None
    timed_out: bool = False
    duration_s: float = 0.0
    argv: List[str] = field(default_factory=list)
    error: str = ""


# Names of the OpenCode agents llmmanager generates and calls.
AGENT_WORKER = "llmm-worker"  # does the work; may edit and run commands
AGENT_REVIEWER = "llmm-reviewer"  # read-only; judges, critiques, answers
AGENT_PLANNER = "llmm-planner"  # writes task files into the queue draft folder


class EngineProtocol(Protocol):
    """Runs one agent session to completion. ``llmmanager.engine.Engine`` implements it."""

    def run_agent(
        self,
        *,
        agent: str,  # AGENT_WORKER | AGENT_REVIEWER | AGENT_PLANNER
        model_alias: str,  # "strong" | "fast"
        prompt: str,  # full brief text
        workdir: Path,
        timeout_s: int,
        log_dir: Optional[Path] = None,
        variant: str = "",
    ) -> EngineResult: ...


@dataclass
class Verdict:
    passed: bool
    reasons: List[str] = field(default_factory=list)
    raw: str = ""
    well_formed: bool = True  # False: no VERDICT line was found


# --------------------------------------------------------------------------
# Git safety
# --------------------------------------------------------------------------


class GitWorkspaceProtocol(Protocol):
    """Safe git operations on one working directory. ``llmmanager.gitsafe.GitWorkspace`` implements it."""

    def is_repo(self) -> bool: ...

    def is_clean(self) -> bool: ...

    def current_branch(self) -> str: ...

    def start_run_branch(self, run_id: str, base: Optional[str] = None) -> str:
        """Create and check out ``llmmanager/<run_id>``; remember the original branch. Returns the branch name."""
        ...

    def commit_all(self, message: str) -> str:
        """Stage everything and commit. Returns the commit hash, or "" when there was nothing to commit."""
        ...

    def save_patch(self, dest: Path) -> bool:
        """Write uncommitted changes (tracked and untracked) as a patch. False when there are none."""
        ...

    def discard_changes(self) -> None:
        """Return the tree to the last commit. Refuses unless on a ``llmmanager/`` branch."""
        ...

    def finish_run(self) -> None:
        """Check out the branch that was current before ``start_run_branch``."""
        ...

    def unmerged_run_branches(self) -> List[str]: ...

    def add_worktree(self, path: Path, branch: str) -> Path:
        """Create a worktree at ``path`` on a new branch ``branch`` starting from the current commit."""
        ...

    def remove_worktree(self, path: Path, delete_branch: bool = True) -> None: ...

    def apply_patch(self, patch: Path) -> None:
        """Apply a patch written by ``save_patch`` to this working directory. Raises GitError on conflict."""
        ...


# --------------------------------------------------------------------------
# Run records
# --------------------------------------------------------------------------

STATUS_PASSED = "passed"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
STATUS_ERROR = "error"

MODE_FRESH = "fresh"  # start from a clean state
MODE_FIX = "fix"  # continue on the previous attempt's state


@dataclass
class AttemptRecord:
    number: int
    model_alias: str
    mode: str = MODE_FRESH
    engine_ok: bool = False
    checks_ok: Optional[bool] = None  # None: not run
    review_ok: Optional[bool] = None  # None: not run
    duration_s: float = 0.0
    failure: str = ""  # short reason when the attempt did not pass


@dataclass
class TaskResult:
    task_id: str
    status: str
    strategy: str = STRATEGY_SINGLE
    attempts: List[AttemptRecord] = field(default_factory=list)
    duration_s: float = 0.0
    reason: str = ""
    branch: str = ""
    commit: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)  # strategy-specific (comparison path, vote tally ...)

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RunContext:
    """Everything a strategy needs. Built by the `run` command; faked in tests.

    ``site`` is a ``llmmanager.site.Site``.
    ``checker(task, workdir)`` runs deliverable and command checks in ``workdir``.
    ``reviewer(task, model_alias, workdir, log_dir)`` returns the cross-review verdict.
    ``git_for(workdir)`` returns a git workspace, or None when ``workdir`` is not a repository.
    """

    site: Any
    engine: EngineProtocol
    run_id: str
    run_dir: Path
    checker: Callable[[Task, Path], CheckReport]
    reviewer: Callable[[Task, str, Path, Path], Verdict]
    git_for: Callable[[Path], Optional[GitWorkspaceProtocol]]
    log: Callable[[str], None] = print


class StrategyProtocol(Protocol):
    """A way of executing one task. Modules under ``llmmanager.strategies`` expose ``execute``."""

    def __call__(self, task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult: ...
