"""Command line entry point.

Each module in ``llmmanager.commands`` adds one or more subcommands by
exposing ``register(subparsers)``. A command sets ``func`` on its parser;
``func(args)`` returns the process exit code. Adding a command never needs a
change to this file.
"""

from __future__ import annotations

import argparse
import importlib
import pkgutil
import sys
from typing import List, Optional

from llmmanager import __version__
from llmmanager.errors import LlmManagerError
from llmmanager.site import DEFAULT_SITE_PATH, Site, load_site

EXIT_OK = 0
EXIT_FAILED = 1  # the command ran and reports a failure (e.g. tasks failed)
EXIT_USAGE = 2  # bad input: site file, arguments, environment


def add_site_argument(parser: argparse.ArgumentParser) -> None:
    """Give a subcommand the standard ``--site`` option."""
    parser.add_argument(
        "--site",
        default=DEFAULT_SITE_PATH,
        help="path to the site file (default: %(default)s)",
    )


def site_from_args(args: argparse.Namespace) -> Site:
    return load_site(args.site)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llmmanager",
        description="Agent configs and a task harness for weak self-hosted models.",
    )
    parser.add_argument("--version", action="version", version="llmmanager %s" % __version__)
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    import llmmanager.commands as commands_pkg

    for info in sorted(pkgutil.iter_modules(commands_pkg.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module("llmmanager.commands.%s" % info.name)
        register = getattr(module, "register", None)
        if register is not None:
            register(subparsers)
    return parser


def _safe_streams() -> None:
    """Never crash on a console that cannot encode a character (legacy Windows code pages)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: Optional[List[str]] = None) -> int:
    _safe_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return EXIT_USAGE
    try:
        code = func(args)
    except LlmManagerError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return EXIT_OK if code is None else int(code)
