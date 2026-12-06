"""`llmmanager probe`: check configured model endpoints against the site file."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.errors import LlmManagerError
from llmmanager.invocation import uv_warning
from llmmanager.probe import format_report, has_failures, probe_site


def _emit_progress(line: str) -> None:
    ascii_line = line.encode("ascii", errors="replace").decode("ascii")
    print(ascii_line, file=sys.stderr, flush=True)


def _run(args) -> int:
    if args.timeout <= 0:
        raise LlmManagerError("--timeout must be a positive integer")
    site = site_from_args(args)
    warning = uv_warning(site)
    if warning:
        # Standard error with --json, so that standard output stays parseable.
        print(warning, file=sys.stderr if args.as_json else sys.stdout)
    results = probe_site(site, timeout=args.timeout, progress=_emit_progress)
    if args.as_json:
        payload = {alias: [asdict(check) for check in checks] for alias, checks in results.items()}
        print(json.dumps(payload, indent=2))
    else:
        print(format_report(results))
    return EXIT_FAILED if has_failures(results) else EXIT_OK


def register(subparsers) -> None:
    """Register the ``probe`` subcommand on the CLI parser."""
    parser = subparsers.add_parser("probe", help="probe configured model endpoints")
    add_site_argument(parser)
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="per-request timeout in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="print probe results as JSON",
    )
    parser.set_defaults(func=_run)
