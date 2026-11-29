"""Apply Hermes settings through ``hermes config set``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, List, Sequence

from llmmanager.contracts import HermesSetting, ProcResult, RunCommand


@dataclass
class SetResult:
    """Outcome of a single ``hermes config set`` call."""

    key: str
    ok: bool
    message: str = ""


def format_value(value: Any) -> str:
    """Format a Hermes setting value for ``hermes config set``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return "null"
    return str(value)


def is_available(run: RunCommand, hermes_cmd: str = "hermes") -> bool:
    """Return True when the ``hermes`` CLI is installed and responds to ``--version``."""
    result = run([hermes_cmd, "--version"], timeout=15)
    return bool(result.ok)


def apply_settings(
    settings: Sequence[HermesSetting],
    run: RunCommand,
    *,
    hermes_cmd: str = "hermes",
) -> List[SetResult]:
    """Run ``hermes config set <key> <value>`` for each setting without stopping on refusal."""
    outcomes: List[SetResult] = []
    for setting in settings:
        argv = [hermes_cmd, "config", "set", setting.key, format_value(setting.value)]
        result = run(argv, timeout=30)
        if result.ok:
            outcomes.append(SetResult(key=setting.key, ok=True, message=result.stdout.strip()))
        else:
            if result.error:
                reason = result.error
            elif result.timed_out:
                reason = "timed out"
            else:
                reason = result.stderr.strip() or result.stdout.strip() or ("exit code %s" % result.returncode)
            outcomes.append(SetResult(key=setting.key, ok=False, message=reason))
    return outcomes


def run_config_check(run: RunCommand, *, hermes_cmd: str = "hermes") -> ProcResult:
    """Run ``hermes config check`` and return its process result."""
    return run([hermes_cmd, "config", "check"], timeout=30)
