"""`llmmanager version`: print the tool version."""

from __future__ import annotations

from llmmanager import __version__


def _run(args) -> int:
    print("llmmanager %s" % __version__)
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("version", help="print the tool version")
    parser.set_defaults(func=_run)
