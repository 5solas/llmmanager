"""Backup creation, listing, and byte-exact restoration for install operations."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from llmmanager.errors import InstallError

INDEX_FILENAME = "index.json"
BACKUP_VERSION = 1
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_label(label: str) -> str:
    cleaned = _SAFE_LABEL_RE.sub("-", label.strip()).strip("-")
    return cleaned or "backup"


def _root_anchored_relpath(resolved_path: Path) -> str:
    """Build a relative posix path under ``files/`` preserving the full absolute path."""
    parts: List[str] = ["files"]
    if resolved_path.drive:
        drive_token = resolved_path.drive.rstrip(":").replace("\\", "_").replace("/", "_")
        drive_token = drive_token.strip("_") or "drive"
        parts.append(drive_token)
        remainder = resolved_path.parts[1:]
    else:
        remainder = resolved_path.parts[1:] if resolved_path.is_absolute() else resolved_path.parts
    for part in remainder:
        if part not in ("", "/", "\\"):
            parts.append(part)
    return "/".join(parts)


def _allocate_backup_dir(backups_root: Path, label: str, now: Optional[datetime] = None) -> Path:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    base_name = "%s-%s" % (stamp, _sanitize_label(label))
    backups_root.mkdir(parents=True, exist_ok=True)
    candidate = backups_root / base_name
    counter = 2
    while candidate.exists():
        candidate = backups_root / ("%s-%02d" % (base_name, counter))
        counter += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def create_backup(files: Sequence[Path], backups_root: Path, *, label: str) -> Path:
    """Copy existing files into a timestamped backup folder and record an index for restore."""
    now = datetime.now(timezone.utc)
    backup_dir = _allocate_backup_dir(Path(backups_root), label, now=now)
    entries: List[Dict[str, Any]] = []
    seen: set = set()

    for item in files:
        resolved = Path(item).resolve()
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)

        if resolved.is_file():
            relpath = _root_anchored_relpath(resolved)
            destination = backup_dir.joinpath(*relpath.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(resolved), str(destination))
            entries.append(
                {
                    "original": key,
                    "existed": True,
                    "backup_relpath": relpath,
                }
            )
        elif not resolved.exists():
            entries.append(
                {
                    "original": key,
                    "existed": False,
                    "backup_relpath": None,
                }
            )
        else:
            raise InstallError("cannot back up non-regular file: %s" % resolved)

    index_payload = {
        "version": BACKUP_VERSION,
        "label": label,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": entries,
    }
    index_bytes = (json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    (backup_dir / INDEX_FILENAME).write_bytes(index_bytes)
    return backup_dir


def list_backups(backups_root: Path) -> List[str]:
    """Return sorted backup directory names under ``backups_root``."""
    root = Path(backups_root)
    if not root.is_dir():
        return []
    names = [
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and (entry / INDEX_FILENAME).is_file()
    ]
    return sorted(names)


def restore_backup(backup_dir: Path) -> List[Path]:
    """Restore every backed-up file and delete files that did not exist before the backup."""
    directory = Path(backup_dir)
    index_path = directory / INDEX_FILENAME
    if not index_path.is_file():
        raise InstallError("backup not found: %s" % directory)

    try:
        data = json.loads(index_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InstallError("cannot read backup index %s: %s" % (index_path, exc))

    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise InstallError("invalid backup index: %s" % index_path)

    # Validate every backup copy before modifying any target file.
    validated: List[Dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or "original" not in entry or "existed" not in entry:
            raise InstallError("malformed entry in backup index %s" % index_path)
        if entry["existed"]:
            relpath = entry.get("backup_relpath")
            if not isinstance(relpath, str) or not relpath:
                raise InstallError("missing backup_relpath in %s" % index_path)
            source = directory.joinpath(*relpath.split("/"))
            if not source.is_file():
                raise InstallError("missing backup file: %s" % source)
        validated.append(entry)

    restored: List[Path] = []
    for entry in validated:
        original = Path(entry["original"])
        if entry["existed"]:
            source = directory.joinpath(*entry["backup_relpath"].split("/"))
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(source), str(original))
            restored.append(original)
        else:
            if original.is_file() or original.is_symlink():
                original.unlink()
                restored.append(original)

    return restored
