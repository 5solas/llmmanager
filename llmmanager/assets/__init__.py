"""Text assets shipped with the package (prompts, skills, templates).

Assets live in this directory tree and are addressed by posix-style names
relative to it, for example ``"opencode/agents/worker.md"``.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent


def asset_path(name: str) -> Path:
    path = (ROOT / name).resolve()
    if ROOT not in path.parents and path != ROOT:
        raise ValueError("asset name escapes the assets directory: %r" % (name,))
    return path


def read_text(name: str) -> str:
    """Return an asset's text. Raises FileNotFoundError when it does not exist."""
    return asset_path(name).read_text(encoding="utf-8")


def exists(name: str) -> bool:
    return asset_path(name).is_file()


def list_names(prefix: str = "") -> List[str]:
    """All asset files under ``prefix`` (posix names, sorted), excluding Python files."""
    base = asset_path(prefix) if prefix else ROOT
    if not base.exists():
        return []
    names = []
    for path in base.rglob("*"):
        if path.is_file() and path.suffix != ".py" and "__pycache__" not in path.parts:
            names.append(path.relative_to(ROOT).as_posix())
    return sorted(names)


def fill(template: str, **values: str) -> str:
    """Replace ``{{name}}`` placeholders. Unknown placeholders are left as they are."""
    for key, value in values.items():
        template = template.replace("{{%s}}" % key, str(value))
    return template
