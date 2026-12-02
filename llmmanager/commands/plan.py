"""`llmmanager plan`: split a request document into draft task files."""

from __future__ import annotations

import argparse
from pathlib import Path

from llmmanager import planner, runstate, wiring
from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.engine import Engine
from llmmanager.errors import LlmManagerError
from llmmanager.site import expand_path


def _read_request(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise LlmManagerError("request file not found: %s" % path) from None
    except OSError as exc:
        raise LlmManagerError("cannot read request file %s: %s" % (path, exc.strerror or exc)) from exc
    except UnicodeDecodeError:
        raise LlmManagerError("request file is not valid UTF-8 text: %s" % path) from None
    if not text.strip():
        raise LlmManagerError("request file is empty: %s" % path)
    return text


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    request_text = _read_request(Path(args.request))
    cwd = Path.cwd()
    queue_dir, runs_dir = wiring.resolve_dirs(site, cwd)
    workdir = (cwd / expand_path(args.workdir)).resolve() if args.workdir else cwd.resolve()

    wiring.prepare_repositories([workdir], queue_dir, runs_dir, log=print)
    run_dir = runstate.new_run_dir(runs_dir, adhoc=True)
    engine = Engine(site)
    outcome = planner.plan_request(
        engine,
        site,
        request_text,
        queue_dir,
        workdir=workdir,
        log_dir=run_dir.path / "plan",
    )

    print(outcome.message)
    for path in outcome.created:
        print("created: %s" % path)
    for path, error in outcome.invalid:
        print("invalid: %s: %s" % (path, error))
    if outcome.created:
        print("review drafts in %s and move approved files to %s" % (queue_dir / "draft", queue_dir / "ready"))
        return EXIT_OK
    return EXIT_FAILED


def register(subparsers) -> None:
    """Register the ``plan`` subcommand."""
    parser = subparsers.add_parser("plan", help="turn a request document into draft task files")
    parser.add_argument("request", metavar="REQUEST.md", help="path to the request file")
    add_site_argument(parser)
    parser.add_argument("--workdir", default=None, help="working directory for the planned tasks")
    parser.set_defaults(func=_run)
