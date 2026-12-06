"""`llmmanager render`: write the generated configuration files to an output folder."""

from __future__ import annotations

import sys
from pathlib import Path

from llmmanager.cli import add_site_argument, site_from_args
from llmmanager.invocation import uv_warning
from llmmanager.render import render_all, write_out


def _run(args) -> int:
    site = site_from_args(args)
    out_dir = Path(args.out)
    warning = uv_warning(site)
    if warning:
        print(warning, file=sys.stderr)
    paths = write_out(render_all(site), out_dir)
    print("wrote %d files to %s" % (len(paths), out_dir))
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("render", help="generate the agent configuration files into a folder")
    add_site_argument(parser)
    parser.add_argument("--out", default="out", help="output folder (default: %(default)s)")
    parser.set_defaults(func=_run)
