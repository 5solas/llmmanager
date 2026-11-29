"""The check before a run: was the installed OpenCode config generated from this site file?"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional

from llmmanager.site import FINGERPRINT_MARKER

_FINGERPRINT_RE = re.compile(re.escape(FINGERPRINT_MARKER) + r"\s*([0-9a-f]+)")


@dataclass
class PreflightResult:
    """Whether a run may start, with one line saying why."""

    ok: bool
    message: str


def check_installed(site, env: Optional[Mapping[str, str]] = None) -> PreflightResult:
    """Compare the fingerprint stamped into the installed OpenCode config with the site file's."""
    path = site.path("opencode_config", env)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return PreflightResult(False, "OpenCode config not found: %s; run: python -m llmmanager install" % path)
    except OSError as exc:
        return PreflightResult(False, "cannot read OpenCode config %s: %s" % (path, exc))
    installed = _FINGERPRINT_RE.findall(text)
    if not installed:
        return PreflightResult(
            False,
            "OpenCode config was not installed by llmmanager: %s; run: python -m llmmanager install" % path,
        )
    if site.fingerprint not in installed:
        return PreflightResult(
            False,
            "site file changed since the last install; run install again: python -m llmmanager install",
        )
    return PreflightResult(True, "installed OpenCode config matches the site file")
