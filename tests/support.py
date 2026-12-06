"""Helpers shared by tests."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from llmmanager.site import Site, site_from_dict

REPO_ROOT = Path(__file__).resolve().parent.parent


def example_site_dict() -> dict[str, Any]:
    """The contents of site.example.json as a fresh dict."""
    text = (REPO_ROOT / "site.example.json").read_text(encoding="utf-8")
    return json.loads(text)


def make_site(overrides: dict[str, Any] | None = None) -> Site:
    """A valid Site built from the example file, with shallow per-section overrides.

    ``overrides`` maps a top-level key to a value; dict values are merged one
    level deep, e.g. ``{"limits": {"max_attempts": 2}}`` or
    ``{"models": {"fast": {"context": 262144}}}``.
    """
    data = example_site_dict()
    for key, value in (overrides or {}).items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            merged = copy.deepcopy(data[key])
            for inner_key, inner_value in value.items():
                if isinstance(inner_value, dict) and isinstance(merged.get(inner_key), dict):
                    merged[inner_key] = dict(merged[inner_key], **inner_value)
                else:
                    merged[inner_key] = inner_value
            data[key] = merged
        else:
            data[key] = value
    return site_from_dict(data)


RENDER_BASELINE_DIR = REPO_ROOT / "tests" / "data" / "render_baseline"


def normalize_render(site: Site, text: str) -> str:
    """A rendered file with the machine-dependent parts masked: the invocation, the tool folder and the fingerprint."""
    from llmmanager.invocation import TOOL_DIR, invocation_text

    text = text.replace(invocation_text(site), "<LLMM>")
    text = text.replace(TOOL_DIR.as_posix(), "<TOOL_DIR>")
    return re.sub(r"(llmmanager-fingerprint:) [0-9a-f]+", r"\1 <FP>", text)


def render_normalized(site: Site) -> dict[str, str]:
    """relpath -> normalized content of everything ``render_all`` produces for ``site``."""
    from llmmanager.render import render_all

    return {a.relpath: normalize_render(site, a.content.replace("\r\n", "\n")) for a in render_all(site)}


def write_render_baseline() -> list[str]:
    """Store the render of the example site (no translation section) under tests/data/render_baseline.

    Run only when the generated format changes on purpose: the baseline is what a disabled
    translation section must reproduce byte for byte.
    """
    written = []
    for relpath, content in render_normalized(make_site()).items():
        path = RENDER_BASELINE_DIR.joinpath(*relpath.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written.append(relpath)
    return written
