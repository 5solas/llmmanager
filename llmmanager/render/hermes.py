"""Hermes artifacts: the settings for `hermes config set`, the run skill and two documents."""

from __future__ import annotations

import json
import re
from typing import List

from llmmanager import __version__, assets
from llmmanager.contracts import (
    AGENT_HERMES,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_OWNED,
    Artifact,
    HermesSetting,
)
from llmmanager.site import ALIAS_FAST, ALIAS_STRONG, Site

SKILL_NAME = "llmmanager-run"

# Hermes auxiliary task -> the site role whose model serves it.
AUXILIARY_ROLES = (
    ("vision", "vision"),
    ("web_extract", "explore"),
    ("session_search", "explore"),
    ("title_generation", "title"),
    ("compression", "compaction"),
)

_PROVIDERS_NOTE = "Field names differ between Hermes docs pages; check with `hermes config check`."
_ESCAPED_ID_NOTE = (
    "The provider id is written with backslash escapes in this key (a literal dot as `\\.`); that form was "
    "read from a docs summary only. If Hermes creates a different key, add the provider to config.yaml by hand."
)
_DELEGATION_NOTE = "Key name read from a docs summary only; check with `hermes config check`."
_THRESHOLD_NOTE = "Hermes floors models under 512K context at 0.75."
_EXTERNAL_DIRS_NOTE = (
    "List values through `hermes config set` are not confirmed; if it is refused add it to config.yaml by hand."
)


_KEY_SEGMENT = re.compile(r"(?:[^.\\]|\\.)+", re.DOTALL)
_ESCAPED_CHAR = re.compile(r"\\(.)", re.DOTALL)
_PLAIN_YAML_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
# Plain words a YAML reader turns into a boolean or null instead of a string.
_YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))


def _join(base: str, *parts: str) -> str:
    return "/".join((base.rstrip("/\\"),) + parts)


def _key_segment(name: str) -> str:
    """A free-form name as one segment of a dotted setting key: a literal dot or backslash is escaped."""
    return name.replace("\\", "\\\\").replace(".", "\\.")


def _key_path(key: str) -> List[str]:
    """The segments of a dotted setting key, with the escapes of `_key_segment` removed."""
    return [_ESCAPED_CHAR.sub(r"\1", segment) for segment in _KEY_SEGMENT.findall(key)]


def _yaml_key(name: str) -> str:
    """A mapping key as YAML: a plain word as it is, anything else as a double-quoted string."""
    if _PLAIN_YAML_KEY.match(name) and name.lower() not in _YAML_WORDS:
        return name
    return json.dumps(name, ensure_ascii=False)


def _settings(site: Site) -> List[HermesSetting]:
    strong = site.model(ALIAS_STRONG)
    fast = site.model(ALIAS_FAST)

    settings = [
        HermesSetting("model.provider", "custom"),
        HermesSetting("model.default", strong.model_id),
        HermesSetting("model.base_url", strong.base_url),
    ]
    if strong.api_key_env:
        settings.append(HermesSetting("model.key_env", strong.api_key_env))
    settings.append(HermesSetting("model.context_length", strong.context))

    if fast.provider_id != strong.provider_id:
        provider = [("base_url", fast.base_url)]
        if fast.api_key_env:
            provider.append(("key_env", fast.api_key_env))
        provider.append(("api_mode", "chat_completions"))
        segment = _key_segment(fast.provider_id)
        note = _PROVIDERS_NOTE
        if segment != fast.provider_id:
            note += " " + _ESCAPED_ID_NOTE
        for name, value in provider:
            key = "providers.%s.%s" % (segment, name)
            settings.append(HermesSetting(key, value, verified=False, note=note))

    for task, role in AUXILIARY_ROLES:
        spec = site.model(site.role_model(role))
        if task == "compression" and spec.context < strong.context:
            # Hermes drops the middle of the conversation when the summary model is smaller.
            continue
        note = ""
        if spec.api_key_env:
            note = (
                "api_key is not written. The key must come from the environment variable %s; "
                "if Hermes does not pick it up, set auxiliary.%s.api_key by hand." % (spec.api_key_env, task)
            )
        settings.append(HermesSetting("auxiliary.%s.model" % task, spec.model_id))
        settings.append(HermesSetting("auxiliary.%s.base_url" % task, spec.base_url, note=note))

    settings += [
        HermesSetting("compression.enabled", True),
        HermesSetting("compression.threshold", 0.75, note=_THRESHOLD_NOTE),
        HermesSetting("compression.protect_last_n", 20),
    ]

    delegate = site.model(site.role_model("delegate"))
    for name, value in (
        ("model", delegate.model_id),
        ("base_url", delegate.base_url),
        ("max_iterations", site.limit("hermes_delegation_max_iterations")),
        ("max_concurrent_children", site.limit("concurrency")),
    ):
        settings.append(HermesSetting("delegation.%s" % name, value, verified=False, note=_DELEGATION_NOTE))

    settings += [
        HermesSetting("agent.max_turns", site.limit("hermes_max_turns")),
        HermesSetting("agent.tool_use_enforcement", True),
        HermesSetting(
            "skills.external_dirs", [site.paths["skills_dir"]], verified=False, note=_EXTERNAL_DIRS_NOTE
        ),
    ]
    return settings


def _yaml(site: Site, settings: List[HermesSetting], dest: str) -> str:
    """The settings as nested YAML. Settings that share a parent must be adjacent."""
    lines = [
        "# " + site.fingerprint_line(),
        "# Hermes settings generated by llmmanager. Do not edit this file: change the site file and render again.",
        "# `python -m llmmanager install` applies each key with `hermes config set <key> <value>`.",
        "# To merge by hand, copy the keys below into %s and keep your other keys." % dest,
        "# UNVERIFIED marks a key name or value form that is not confirmed from the Hermes docs.",
        "# After merging run: hermes config check",
    ]
    open_parents: List[str] = []
    for setting in settings:
        parts = _key_path(setting.key)
        parents, leaf = parts[:-1], _yaml_key(parts[-1])
        shared = 0
        while shared < min(len(open_parents), len(parents)) and open_parents[shared] == parents[shared]:
            shared += 1
        for depth in range(shared, len(parents)):
            if depth == 0:
                lines.append("")
            lines.append("  " * depth + _yaml_key(parents[depth]) + ":")
        open_parents = parents

        indent = "  " * len(parents)
        if not setting.verified:
            lines.append("%s# UNVERIFIED: %s" % (indent, setting.note))
        elif setting.note:
            lines.append("%s# %s" % (indent, setting.note))
        if isinstance(setting.value, list):
            lines.append("%s%s:" % (indent, leaf))
            lines += ["%s  - %s" % (indent, json.dumps(item, ensure_ascii=False)) for item in setting.value]
        else:
            lines.append("%s%s: %s" % (indent, leaf, json.dumps(setting.value, ensure_ascii=False)))
    return "\n".join(lines) + "\n"


def _config_note(settings: List[HermesSetting]) -> str:
    parts = [
        "auxiliary.<task>.api_key is not written: keys must come from the environment variables named in the "
        "site file, or be set by hand.",
        "Timeouts and toolset reduction (agent.disabled_toolsets) are not generated; set them on site if needed.",
    ]
    if not any(setting.key == "auxiliary.compression.model" for setting in settings):
        parts.append(
            "auxiliary.compression is not written: the compaction role points to a model with a smaller "
            "context than the main model, which makes Hermes summaries fail."
        )
    return " ".join(parts)


def build(site: Site) -> List[Artifact]:
    """The Hermes artifacts for this site: settings, the run skill, cron examples and the SOUL addendum."""
    hermes_dir = site.paths["hermes_dir"]
    config_dest = _join(hermes_dir, "config.yaml")
    skill_dest = _join(hermes_dir, "skills", "llmmanager", SKILL_NAME, "SKILL.md")
    settings = _settings(site)
    return [
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/config.yaml",
            content=_yaml(site, settings, config_dest),
            kind=KIND_HERMES_SET,
            dest=config_dest,
            managed=settings,
            note=_config_note(settings),
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/skills/%s/SKILL.md" % SKILL_NAME,
            content=assets.fill(assets.read_text("hermes/%s/SKILL.md" % SKILL_NAME), version=__version__),
            kind=KIND_OWNED,
            dest=skill_dest,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/cron-examples.md",
            content=assets.fill(assets.read_text("hermes/cron-examples.md"), skill_dest=skill_dest),
            kind=KIND_DOC,
            note=(
                "The one-shot form `hermes -z` was read from the CLI reference but not re-checked; "
                "whether it loads a skill named in the prompt must be verified on site."
            ),
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/SOUL-addendum.md",
            content=assets.read_text("hermes/SOUL-addendum.md"),
            kind=KIND_DOC,
        ),
    ]
