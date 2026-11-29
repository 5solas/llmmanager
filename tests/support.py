"""Helpers shared by tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Optional

from llmmanager.site import Site, site_from_dict

REPO_ROOT = Path(__file__).resolve().parent.parent


def example_site_dict() -> Dict[str, Any]:
    """The contents of site.example.json as a fresh dict."""
    text = (REPO_ROOT / "site.example.json").read_text(encoding="utf-8")
    return json.loads(text)


def make_site(overrides: Optional[Dict[str, Any]] = None) -> Site:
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
