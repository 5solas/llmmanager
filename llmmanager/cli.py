"""Command line entry point.

Each module in ``llmmanager.commands`` adds one or more subcommands by
exposing ``register(subparsers)``. A command sets ``func`` on its parser;
``func(args)`` returns the process exit code. Adding a command never needs a
change to this file.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import os
import pkgutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from llmmanager import __version__, invocation
from llmmanager.errors import LlmManagerError, SiteError
from llmmanager.site import DEFAULT_SITE_PATH, SITE_ENV, Site, expand_path, load_site

EXIT_OK = 0
EXIT_FAILED = 1  # the command ran and reports a failure (e.g. tasks failed)
EXIT_USAGE = 2  # bad input: site file, arguments, environment

# The folder that holds the ``llmmanager`` package: the checkout, where the user keeps site.json.
TOOL_DIR = invocation.TOOL_DIR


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
            "llmmanager needs Python %d.%d or newer (the standard build, not free-threaded); this is Python %s."
            " Pin it with 'uv python pin 3.14' (.python-version) and run 'uv sync --frozen'"
            % (MIN_PYTHON + (".".join(str(part) for part in version[:3]),)),
            True,
        )
    if not gil_enabled:
        # Free-threaded builds still trip up C extensions and tools on Windows; the GIL build is the supported one.
        return (
            "this is a free-threaded Python build with the GIL off; llmmanager is supported on the standard build"
            " (create the uv venv with a standard Python 3.14, e.g. 'uv sync --frozen --python 3.14'), or set PYTHON_GIL=1",
            False,
        )
    return None


ALLOW_NO_VENV_ENV = "LLMM_ALLOW_NO_VENV"
_NO_VENV_OK = ("restore", "version")


def venv_problem(
    command: str | None,
    *,
    prefix: str,
    base_prefix: str,
    env: Mapping[str, str],
    tool_dir: Path,
    requires: tuple[str, ...],
    has_module: Callable[[str], bool],
) -> tuple[str, bool] | None:
    """What is wrong with the environment llmmanager runs in, and whether it is fatal; None when it fits."""
    run_hint = invocation.invocation_text()
    if prefix == base_prefix:
        if command in _NO_VENV_OK and env.get(ALLOW_NO_VENV_ENV) == "1":
            return None
        return (
            "llmmanager는 uv 가상환경 안에서만 실행됩니다. 먼저 %s 폴더에서 'uv sync --frozen'을 실행하고, "
            "'%s' 로 실행하세요. (restore와 --version만 %s=1 로 가상환경 없이 실행할 수 있습니다.)"
            % (tool_dir, run_hint, ALLOW_NO_VENV_ENV),
            True,
        )
    if not (tool_dir / "pyproject.toml").is_file():
        return (
            "%s 에서 pyproject.toml을 찾지 못했습니다. llmmanager를 --no-editable 로 설치한 것이면 "
            "체크아웃 폴더에서 'uv sync --frozen'으로 다시 설치하세요." % tool_dir,
            True,
        )
    missing = [name for name in requires if not has_module(name)]
    if missing:
        return (
            "'%s' 명령에 필요한 패키지가 없습니다: %s. %s 폴더에서 'uv sync --frozen'을 실행하세요."
            % (command, ", ".join(missing), tool_dir),
            True,
        )
    expected = [tool_dir / ".venv"]
    configured = env.get("UV_PROJECT_ENVIRONMENT", "")
    if configured:
        expected.append(tool_dir / configured)  # uv resolves a relative value against the project
    if not any(_same_path(prefix, str(path)) for path in expected):
        return (
            "다른 가상환경(%s)에서 실행 중입니다. 기본 위치는 %s 입니다. '%s' 로 실행하는 것을 권장합니다."
            % (prefix, tool_dir / ".venv", run_hint),
            False,
        )
    return None


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _command_from_argv(argv: list[str]) -> str | None:
    """The subcommand argparse will pick: the first non-option token before any ``--``.

    ``--version`` counts only as a global option, before the command. ``-h``/``--help`` before the
    command gives None, which the venv gate treats like any command that is not exempt.
    """
    for token in argv:
        if token == "--":
            return None
        if token == "--version":
            return "version"
        if token in ("-h", "--help"):
            return None
        if not token.startswith("-"):
            return token
    return None


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ImportError, ValueError:
        return False


def _check_venv(command: str | None, requires: tuple[str, ...], *, warn: bool = True) -> bool:
    """Print any venv problem; True when it is fatal."""
    problem = venv_problem(
        command,
        prefix=sys.prefix,
        base_prefix=sys.base_prefix,
        env=os.environ,
        tool_dir=TOOL_DIR,
        requires=requires,
        has_module=_has_module,
    )
    if problem is None:
        return False
    message, fatal = problem
    if fatal or warn:
        print("%s: %s" % ("error" if fatal else "warning", message), file=sys.stderr)
    return fatal


def main(argv: list[str] | None = None) -> int:
    _safe_streams()
    problem = python_problem(sys.version_info[:3], getattr(sys, "_is_gil_enabled", lambda: True)())
    if problem is not None:
        message, fatal = problem
        print("%s: %s" % ("error" if fatal else "warning", message), file=sys.stderr)
        if fatal:
            return EXIT_USAGE
    raw = list(sys.argv[1:] if argv is None else argv)
    if _check_venv(_command_from_argv(raw), ()):
        return EXIT_USAGE
    parser = build_parser()
    args = parser.parse_args(raw)
    requires = tuple(getattr(args, "requires", ()))
    if requires and _check_venv(getattr(args, "command", None) or _command_from_argv(raw), requires, warn=False):
        return EXIT_USAGE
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
