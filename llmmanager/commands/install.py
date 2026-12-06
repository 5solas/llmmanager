"""`llmmanager install`: render and install agent configurations safely."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import TextIO

from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.contracts import Artifact, RunCommand
from llmmanager.errors import InstallError
from llmmanager.install import apply_install, plan_install
from llmmanager.invocation import invocation_text, uv_warning
from llmmanager.site import Site


def _parse_only(raw: str | None) -> list[str] | None:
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
    only: Sequence[str] | None = None,
    renderer: Callable[[Site], list[Artifact]] | None = None,
    run: RunCommand | None = None,
    env: Mapping[str, str] | None = None,
    out: TextIO | None = None,
) -> int:
    """Render artifacts, build an install plan, and apply it unless ``dry_run`` is set."""
    stream = sys.stdout if out is None else out
    if renderer is None:
        from llmmanager.render import render_all

        renderer = render_all

    warning = uv_warning(site)
    if warning:
        stream.write(warning + "\n")
    artifacts = renderer(site)
    plan = plan_install(site, artifacts, only=only, env=env)
    if dry_run:
        stream.write(plan.describe())
        return EXIT_FAILED if plan.nothing_to_install else EXIT_OK

    result = apply_install(plan, run=run)
    stream.write(result.format_summary())
    if site.translation_enabled():
        stream.write("대화형 에이전트를 쓰기 전에 `%s proxy`를 띄우세요.\n" % invocation_text(site))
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
