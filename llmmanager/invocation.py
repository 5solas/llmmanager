"""How generated files tell a user (or an agent) to run llmmanager.

llmmanager always runs inside its uv environment, so every generated command
is ``uv run --project <checkout> --frozen llmmanager ...``. This module builds
that prefix; ``site.json`` may override the template (``invocation``) and the
uv location (``uv_path``).
"""

from __future__ import annotations

import functools
import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from llmmanager.site import Site

# The folder that holds the ``llmmanager`` package: the checkout, where the user keeps site.json.
TOOL_DIR = Path(__file__).resolve().parent.parent

DEFAULT_INVOCATION: tuple[str, ...] = ("{uv}", "run", "--project", "{tool_dir}", "--frozen", "llmmanager")

# Raise this when the generated format changes, so the site fingerprint changes too.
GENERATOR_VERSION: int = 2


def find_uv(site: Site | None) -> tuple[str, bool]:
    """(uv command, whether an absolute location was found).

    ``site.uv_path`` wins; then the ``UV`` variable ``uv run`` sets to its own executable; then PATH.
    The lookup is cached per process on those inputs, since a render asks many times.
    """
    return _lookup_uv(getattr(site, "uv_path", None), os.environ.get("UV"), os.environ.get("PATH"))


@functools.lru_cache(maxsize=16)
def _lookup_uv(configured: str | None, uv_env: str | None, path_env: str | None) -> tuple[str, bool]:
    if configured:
        return configured, True
    if uv_env and os.path.isfile(uv_env):
        return Path(uv_env).as_posix(), True
    found = shutil.which("uv")
    if found:
        return Path(found).as_posix(), True
    return "uv", False


def _reset_uv_cache() -> None:
    """Forget cached uv lookups (tests that fake ``shutil.which`` call this)."""
    _lookup_uv.cache_clear()


def fingerprint_material(site: Site | None) -> str:
    """What the site fingerprint hashes about invocation: the template as configured, never a PATH lookup.

    A fingerprint must not change when the same site is read from a shell whose PATH lacks uv
    (systemd, Task Scheduler, cron), so the uv location enters only as configured.
    """
    template = getattr(site, "invocation", None) or list(DEFAULT_INVOCATION)
    uv_path = getattr(site, "uv_path", None) or "{uv}"
    return json.dumps([list(template), TOOL_DIR.as_posix(), uv_path, GENERATOR_VERSION], ensure_ascii=False)


def invocation_argv(site: Site | None = None) -> list[str]:
    template = getattr(site, "invocation", None) or list(DEFAULT_INVOCATION)
    uv, _ = find_uv(site)
    values = {"uv": uv, "tool_dir": TOOL_DIR.as_posix()}
    return [_fill(part, values) for part in template]


def _fill(part: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        part = part.replace("{%s}" % name, value)
    return part


def _quote(arg: str) -> str:
    if '"' in arg:
        raise ValueError("invocation argument contains a double quote: %r" % (arg,))
    if arg and not any(ch.isspace() or ch in "&|;<>()$`!*?[]{}'^%~#" for ch in arg):
        return arg
    return '"%s"' % arg


def invocation_text(site: Site | None = None) -> str:
    return " ".join(_quote(arg) for arg in invocation_argv(site))


def uv_warning(site: Site | None) -> str | None:
    _, found = find_uv(site)
    if found:
        return None
    return "uv 경로를 찾지 못해 PATH의 'uv'를 그대로 씁니다. site.json의 uv_path에 uv 전체 경로를 적으세요."
