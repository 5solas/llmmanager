"""Command line entry point.

Each module in ``llmmanager.commands`` adds one or more subcommands by
exposing ``register(subparsers)``. A command sets ``func`` on its parser;
``func(args)`` returns the process exit code. Adding a command never needs a
change to this file.
"""

from __future__ import annotations

import argparse
import importlib
import os
import pkgutil
import sys
from pathlib import Path

from llmmanager import __version__
from llmmanager.errors import LlmManagerError, SiteError
from llmmanager.site import DEFAULT_SITE_PATH, SITE_ENV, Site, expand_path, load_site

EXIT_OK = 0
EXIT_FAILED = 1  # the command ran and reports a failure (e.g. tasks failed)
EXIT_USAGE = 2  # bad input: site file, arguments, environment

# The folder that holds the ``llmmanager`` package: the checkout, where the user keeps site.json.
TOOL_DIR = Path(__file__).resolve().parent.parent


def add_site_argument(parser: argparse.ArgumentParser) -> None:
    """Give a subcommand the standard ``--site`` option."""
    parser.add_argument(
        "--site",
        default=DEFAULT_SITE_PATH,
        help="path to the site file (default: %(default)s in the current folder, "
        "else the file named by LLMMANAGER_SITE, else site.json beside the llmmanager package)",
    )


def find_site_path(args: argparse.Namespace) -> Path | None:
    """The site file a command reads, or None when ``--site`` was not given and no site file is found.

    ``--site F`` is used as given. Without it: ``site.json`` in the current
    folder when it exists, else the file named by ``LLMMANAGER_SITE``, else
    ``site.json`` in the folder that holds the ``llmmanager`` package. The
    last two let a command run in a project folder, where an agent works.
    """
    if args.site != DEFAULT_SITE_PATH:
        return Path(args.site)
    here = Path(DEFAULT_SITE_PATH)
    if here.exists():
        return here
    named = os.environ.get(SITE_ENV, "")
    if named:
        return expand_path(named)
    beside_package = TOOL_DIR / DEFAULT_SITE_PATH
    return beside_package if beside_package.exists() else None


def site_from_args(args: argparse.Namespace) -> Site:
    """Load the site file chosen by :func:`find_site_path`. Raises :class:`SiteError`."""
    path = find_site_path(args)
    if path is None:
        raise SiteError(
            "site file not found: %s (also looked for %s; copy site.example.json to site.json there "
            "and fill it in, or pass --site F, or set %s)" % (DEFAULT_SITE_PATH, TOOL_DIR / DEFAULT_SITE_PATH, SITE_ENV)
        )
    return load_site(path)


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
            except ValueError, OSError:
                pass


MIN_PYTHON = (3, 14)


def python_problem(version: tuple[int, ...], gil_enabled: bool) -> tuple[str, bool] | None:
    """What is wrong with this interpreter for llmmanager, and whether it is fatal; None when it fits."""
    if tuple(version[:2]) < MIN_PYTHON:
        return (
            "llmmanager needs Python %d.%d or newer (the standard build, not free-threaded); this is Python %s"
            % (MIN_PYTHON + (".".join(str(part) for part in version[:3]),)),
            True,
        )
    if not gil_enabled:
        # Free-threaded builds still trip up C extensions and tools on Windows; the GIL build is the supported one.
        return (
            "this is a free-threaded Python build with the GIL off; llmmanager is supported on the standard build"
            " (on Windows, python.exe rather than python3.14t.exe), or set PYTHON_GIL=1",
            False,
        )
    return None


def main(argv: list[str] | None = None) -> int:
    _safe_streams()
    problem = python_problem(sys.version_info[:3], getattr(sys, "_is_gil_enabled", lambda: True)())
    if problem is not None:
        message, fatal = problem
        print("%s: %s" % ("error" if fatal else "warning", message), file=sys.stderr)
        if fatal:
            return EXIT_USAGE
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
