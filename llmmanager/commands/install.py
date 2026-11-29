"""`llmmanager install`: render and install agent configurations safely."""

from __future__ import annotations

import argparse
import sys
from typing import Callable, List, Mapping, Optional, Sequence, TextIO

from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.contracts import Artifact, RunCommand
from llmmanager.errors import InstallError
from llmmanager.install import apply_install, plan_install
from llmmanager.site import Site


def _parse_only(raw: Optional[str]) -> Optional[List[str]]:
    if raw is None:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        raise InstallError("--only requires at least one agent name")
    return items


def execute_install(
    site: Site,
    *,
    dry_run: bool = False,
    only: Optional[Sequence[str]] = None,
    renderer: Optional[Callable[[Site], List[Artifact]]] = None,
    run: Optional[RunCommand] = None,
    env: Optional[Mapping[str, str]] = None,
    out: Optional[TextIO] = None,
) -> int:
    """Render artifacts, build an install plan, and apply it unless ``dry_run`` is set."""
    stream = sys.stdout if out is None else out
    if renderer is None:
        from llmmanager.render import render_all

        renderer = render_all

    artifacts = renderer(site)
    plan = plan_install(site, artifacts, only=only, env=env)
    if dry_run:
        stream.write(plan.describe())
        return EXIT_FAILED if plan.nothing_to_install else EXIT_OK

    result = apply_install(plan, run=run)
    stream.write(result.format_summary())
    return EXIT_FAILED if result.nothing_installed else EXIT_OK


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    only = _parse_only(args.only)
    return execute_install(site, dry_run=bool(args.dry_run), only=only)


def register(subparsers) -> None:
    """Register the ``install`` subcommand."""
    parser = subparsers.add_parser("install", help="install generated agent configs")
    add_site_argument(parser)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show planned changes without writing any files",
    )
    parser.add_argument(
        "--only",
        default=None,
        help="comma-separated list of targets: opencode,hermes,omo,skills",
    )
    parser.set_defaults(func=_run)
