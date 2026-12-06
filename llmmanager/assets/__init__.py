"""Text assets shipped with the package (prompts, skills, templates).

Assets live in this directory tree and are addressed by posix-style names
relative to it, for example ``"opencode/agents/worker.md"``.
"""

from __future__ import annotations

from pathlib import Path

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


def list_names(prefix: str = "") -> list[str]:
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
    """Replace ``{{name}}`` placeholders. Unknown placeholders are left as they are.

    A placeholder that stands alone on its line and has an empty value takes its line away,
    together with one neighbouring blank line, so the surrounding text reads as if it was never there.
    """
    for key, value in values.items():
        if str(value) == "":
            template = _drop_empty_line(template, "{{%s}}" % key)
        template = template.replace("{{%s}}" % key, str(value))
    return template


def _drop_empty_line(text: str, placeholder: str) -> str:
    lines = text.split("\n")
    index = 0
    while index < len(lines):
        if lines[index].strip() != placeholder:
            index += 1
            continue
        before_blank = index == 0 or lines[index - 1].strip() == ""
        after = lines[index + 1] if index + 1 < len(lines) else None
        del lines[index]
        if before_blank and after is not None and after.strip() == "":
            del lines[index]  # the blank line that followed it
        elif before_blank and index > 0 and (after is None or after == ""):
            # At the end of the text: the blank line before it goes too.
            del lines[index - 1]
            index -= 1
    return "\n".join(lines)
