"""`llmmanager restore`: list backups or restore a pre-install backup."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from typing import TextIO

from llmmanager.cli import EXIT_OK, add_site_argument, site_from_args
from llmmanager.errors import InstallError
from llmmanager.install.backup import (
    backup_label,
    backup_originals,
    create_backup,
    list_backups,
    restore_backup,
)
from llmmanager.invocation import invocation_text
from llmmanager.site import Site

PRE_RESTORE_LABEL = "pre-restore"


def _validate_backup_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or cleaned in (".", ".."):
        raise InstallError("invalid backup name: %r" % (name,))
    return cleaned


def execute_restore(
    site: Site,
    *,
    list_only: bool = False,
    backup_name: str | None = None,
    env: Mapping[str, str] | None = None,
    out: TextIO | None = None,
) -> int:
    """List available backups or restore the named (or latest) backup, saving the current files first."""
    stream = sys.stdout if out is None else out
    backups_dir = site.path("state_dir", env).resolve() / "backups"
    available = list_backups(backups_dir)

    if list_only:
        if not available:
            stream.write("No backups found.\n")
        else:
            for name in available:
                stream.write("%s\n" % name)
        return EXIT_OK

    if backup_name is not None:
        chosen = _validate_backup_name(backup_name)
        if chosen not in available:
            raise InstallError("backup not found: %s" % chosen)
    else:
        if not available:
            raise InstallError("no backups found in %s" % backups_dir)
        # "Latest" skips the safety copies restore itself makes, so a second restore does not undo the first.
        candidates = [name for name in available if backup_label(backups_dir / name) != PRE_RESTORE_LABEL]
        if not candidates:
            raise InstallError(
                "only pre-restore backups found in %s; name the one to restore with --backup" % backups_dir
            )
        chosen = candidates[-1]

    target_dir = backups_dir / chosen
    originals = backup_originals(target_dir)
    safety_dir = create_backup(originals, backups_dir, label=PRE_RESTORE_LABEL) if originals else None
    if safety_dir is not None:
        stream.write("Saved the current files first: %s\n" % safety_dir)

    restored = restore_backup(target_dir)
    stream.write("Restored backup: %s (%d file(s))\n" % (chosen, len(restored)))
    for path in restored:
        stream.write("  - %s: %s\n" % ("restored" if path.exists() else "removed", path))
    if safety_dir is not None:
        stream.write("Undo this restore with: %s restore --backup %s\n" % (invocation_text(site), safety_dir.name))
    return EXIT_OK


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    return execute_restore(site, list_only=bool(args.list), backup_name=args.backup)


def register(subparsers) -> None:
    """Register the ``restore`` subcommand."""
    parser = subparsers.add_parser("restore", help="restore a pre-install backup")
    add_site_argument(parser)
    parser.add_argument(
        "--list",
        action="store_true",
        help="list available backups without restoring",
    )
    parser.add_argument(
        "--backup",
        default=None,
        help="backup folder name to restore (defaults to the latest install backup)",
    )
    parser.set_defaults(func=_run)
