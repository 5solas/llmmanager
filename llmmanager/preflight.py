"""The check before a run: was the installed OpenCode config generated from this site file?"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from llmmanager.invocation import invocation_text
from llmmanager.site import FINGERPRINT_MARKER

# The marker and the whole token after it on the same line (empty when there is none).
_FINGERPRINT_RE = re.compile(re.escape(FINGERPRINT_MARKER) + r"[ \t]*(\S*)")


@dataclass
class PreflightResult:
    """Whether a run may start, with one line saying why."""

    ok: bool
    message: str


def check_installed(site, env: Mapping[str, str] | None = None) -> PreflightResult:
    """Compare the fingerprint stamped into the installed OpenCode config with the site file's."""
    path = site.path("opencode_config", env)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return PreflightResult(False, "OpenCode config not found: %s; run: %s install" % (path, invocation_text(site)))
    except OSError as exc:
        return PreflightResult(False, "cannot read OpenCode config %s: %s" % (path, exc))
    # Only the first marker counts: it is the header that install writes. A later one
    # can be an old comment and must not make a stale file look current.
    found = _FINGERPRINT_RE.search(text)
    if found is None or not found.group(1):
        return PreflightResult(
            False,
            "OpenCode config was not installed by llmmanager: %s; run: %s install" % (path, invocation_text(site)),
        )
    if found.group(1) != site.fingerprint:
        return PreflightResult(
            False,
            "site file changed since the last install; run install again: %s install" % invocation_text(site),
        )
    return PreflightResult(True, "installed OpenCode config matches the site file")
