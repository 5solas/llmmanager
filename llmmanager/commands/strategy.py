"""Standalone strategy commands: ``compete``, ``refine``, ``vote`` and ``panel``."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from llmmanager import runner, runstate, strategies, taskfile, wiring
from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.contracts import (
    STATUS_PASSED,
    STRATEGY_COMPETE,
    STRATEGY_PANEL,
    STRATEGY_REFINE,
    STRATEGY_VOTE,
    Task,
    TaskResult,
)
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.site import expand_path

_PLAIN_CRITERION = "The result fully addresses the request"
_INVALID_ID_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_SECTION_HEADING = re.compile(r"^##[ \t]+(.*\S)", re.MULTILINE)
# Headings that mark a text as a task file (as taskfile reads them: lower case, spaces removed).
# "Context" is left out: a plain request may well have such a heading.
_TASK_HEADINGS = frozenset(("goal", "목표", "deliverables", "산출물", "checks", "검사", "criteria", "완료기준"))


class _SingleTaskQueue:
    """In-memory one-task queue for running file-modifying strategies through ``runner.run_queue``."""

    def __init__(self, task: Task) -> None:
        self._task = task
        self.errors: list[tuple[Path, str]] = []

    def ready_in_order(self) -> list[Task]:
        return [self._task]

    def done_ids(self) -> set[str]:
        return set()

    def unmet_dependencies(self, task: Task, satisfied: set[str]) -> list[str]:
        return []

    def move(self, task: Task, state: str) -> Path:
        return task.path if task.path is not None else Path(task.id)


def _derive_task_id(path: Path) -> str:
    """A task id made from the file name: what an id cannot hold becomes ``-``."""
    cleaned = _INVALID_ID_CHARS.sub("-", path.stem).strip(".")
    return cleaned if cleaned.strip("-") else "task"


def _looks_like_task_file(text: str) -> bool:
    """True for text with frontmatter or a task section heading: its mistakes are reported, never hidden."""
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if first_line == "---":
        return True
    names = ("".join(found.group(1).split()).rstrip(":").casefold() for found in _SECTION_HEADING.finditer(text))
    return any(name in _TASK_HEADINGS for name in names)


def _load_task_or_request(path: Path) -> Task:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise LlmManagerError("task or request file not found: %s" % path) from None
    except OSError as exc:
        raise LlmManagerError("cannot read %s: %s" % (path, exc.strerror or exc)) from exc
    except UnicodeDecodeError:
        raise LlmManagerError("file is not valid UTF-8 text: %s" % path) from None

    # A file without an ``id:`` line takes its id from the file name. A name an id cannot hold
    # (a space, Korean) is cleaned first; it must not turn a task file into a plain request.
    task_id = _derive_task_id(path)
    named = path if task_id == path.stem else path.with_name(task_id + ".md")
    try:
        task = taskfile.parse_task(text, named)
    except TaskFileError as exc:
        if _looks_like_task_file(text):
            # Wrapping it as a request would drop its checks, deliverables and work folder without a word.
            raise TaskFileError(str(exc).replace(str(named), str(path), 1)) from exc
        if not text.strip():
            raise LlmManagerError("request file is empty: %s" % path) from exc
        return Task(
            id=task_id,
            title=path.stem,
            goal=text.strip(),
            criteria=[_PLAIN_CRITERION],
            path=path,
            raw=text,
        )
    task.path = path
    return task


def _apply_overrides(task: Task, strategy_name: str, args: argparse.Namespace) -> None:
    task.strategy = strategy_name
    if strategy_name == STRATEGY_COMPETE:
        if args.candidates is not None:
            task.options["candidates"] = str(args.candidates)
        if args.pick is not None:
            task.options["pick"] = args.pick
    elif strategy_name == STRATEGY_REFINE:
        if args.rounds is not None:
            task.options["rounds"] = str(args.rounds)
    elif strategy_name == STRATEGY_VOTE:
        if args.samples is not None:
            task.options["samples"] = str(args.samples)
    elif strategy_name == STRATEGY_PANEL:
        task.options["review_only"] = "1"

    problems = taskfile.validate_task(task)
    if problems:
        raise TaskFileError("%s: %s" % (task.path or task.id, "; ".join(problems)))


def _print_result(result: TaskResult) -> None:
    print("status: %s" % result.status)
    if result.status != STATUS_PASSED and result.reason:
        print("reason: %s" % result.reason)
    for key in sorted(result.extra):
        if not (key.endswith("_file") or key.endswith("_files")):
            continue
        value = result.extra[key]
        paths = value if isinstance(value, list) else [value]
        for item in paths:
            if item:
                print("%s: %s" % (key, item))
    if result.branch:
        print("branch: %s" % result.branch)


def _changes_files(task: Task) -> bool:
    """True when the strategy may write into the work folder, so the git safety rules of a run apply."""
    if task.strategy in (STRATEGY_COMPETE, STRATEGY_REFINE):
        return True
    # vote writes the adopted answer into the task's deliverable; panel only reviews here (review_only).
    return task.strategy == STRATEGY_VOTE and bool(task.deliverables)


def _run_strategy(strategy_name: str, args: argparse.Namespace) -> int:
    site = site_from_args(args)
    task_file = Path(args.task)
    task = _load_task_or_request(task_file)
    _apply_overrides(task, strategy_name, args)

    cwd = Path.cwd()
    queue_dir, runs_dir = wiring.resolve_dirs(site, cwd)
    if args.workdir:
        workdir = (cwd / expand_path(args.workdir)).resolve()
    elif task.workdir is not None:
        workdir = (cwd / task.workdir).resolve()
    else:
        workdir = cwd.resolve()

    if not workdir.is_dir():
        raise LlmManagerError("work folder does not exist: %s" % workdir)

    # For every strategy, before the run folder is made: nothing this command writes into the work
    # repository (D2) or was handed as input there may count as the user's uncommitted change.
    wiring.prepare_repositories([workdir], queue_dir, runs_dir, log=print, inputs=[task_file, Path(args.site)])
    run_dir = runstate.new_run_dir(runs_dir, adhoc=True)
    ctx = wiring.build_context(site, run_dir.path, run_dir.run_id, log=print)

    if _changes_files(task):
        task.workdir = workdir
        results = runner.run_queue(
            ctx,
            _SingleTaskQueue(task),
            run_dir,
            runner.RunOptions(default_workdir=workdir),
        )
        result = results[0]
    else:
        task_dir = run_dir.task_dir(task.id)
        execute_fn = strategies.get_strategy(strategy_name)
        result = execute_fn(task, ctx, workdir, task_dir)
        result.workdir = str(workdir)
        run_dir.append_result(result)
        run_dir.save_state(
            {
                "status": "finished",
                "run_id": run_dir.run_id,
                "tasks": [task.id],
                "counts": {result.status: 1},
            }
        )

    _print_result(result)
    print("run: %s" % run_dir.run_id)
    return EXIT_OK if result.status == STATUS_PASSED else EXIT_FAILED


def register(subparsers) -> None:
    """Register the ``compete``, ``refine``, ``vote`` and ``panel`` subcommands."""
    compete_parser = subparsers.add_parser("compete", help="run competing candidates and pick the best")
    compete_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(compete_parser)
    compete_parser.add_argument("--workdir", default=None, help="working directory override")
    compete_parser.add_argument("--candidates", type=int, default=None, metavar="N", help="number of candidates")
    compete_parser.add_argument(
        "--pick",
        choices=("model", "human"),
        default=None,
        help="who picks between passing candidates",
    )
    compete_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_COMPETE, args))

    refine_parser = subparsers.add_parser("refine", help="iteratively draft, critique and fix")
    refine_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(refine_parser)
    refine_parser.add_argument("--workdir", default=None, help="working directory override")
    refine_parser.add_argument("--rounds", type=int, default=None, metavar="N", help="maximum number of passes")
    refine_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_REFINE, args))

    vote_parser = subparsers.add_parser("vote", help="ask independent sessions and adopt the majority answer")
    vote_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(vote_parser)
    vote_parser.add_argument("--workdir", default=None, help="working directory override")
    vote_parser.add_argument("--samples", type=int, default=None, metavar="N", help="number of samples")
    vote_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_VOTE, args))

    panel_parser = subparsers.add_parser("panel", help="review existing work with a multi-lens panel")
    panel_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(panel_parser)
    panel_parser.add_argument("--workdir", default=None, help="working directory override")
    panel_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_PANEL, args))
