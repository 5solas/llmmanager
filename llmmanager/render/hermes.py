"""Hermes artifacts: the settings for `hermes config set`, the run skill and three documents."""

from __future__ import annotations

import json
import re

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

# Notes are printed in the Korean INSTALL.md: only what the user must verify or do on site.
_PROVIDERS_NOTE = "필드 이름이 Hermes 문서 페이지마다 다르게 적혀 있습니다. `hermes config check`로 확인하세요."
_DELEGATION_NOTE = "키 이름을 문서 요약으로만 확인했습니다. `hermes config check`로 확인하세요."
_EXTERNAL_DIRS_NOTE = (
    "`hermes config set`으로 목록 값을 넣을 수 있는지 확인하지 못했습니다. 거부되면 config.yaml에 직접 추가하세요."
)
# One text per environment variable, so INSTALL.md lists it once with the keys it applies to.
_AUXILIARY_KEY_NOTE = (
    "api_key는 쓰지 않습니다. 키는 환경 변수 %s에서 와야 합니다. "
    "Hermes가 읽지 못하면 해당 auxiliary.<작업>.api_key를 직접 설정하세요."
)
_NO_COMPRESSION_NOTE = (
    "auxiliary.compression은 쓰지 않았습니다. compaction 역할의 모델이 주 모델보다 컨텍스트가 작아 "
    "Hermes 요약이 실패하기 때문입니다. 사이트 파일의 roles.compaction을 auto로 바꾸고 다시 생성하세요."
)
_CRON_NOTE = (
    "`hermes -z` 형식은 CLI 문서에서 읽었지만 다시 확인하지 못했고, 지시문에 적힌 스킬을 불러오는지도 "
    "확인하지 못했습니다. 사내에서 한 번 실행해 확인하세요."
)
_NOTES_NOTE = (
    "타임아웃 키 이름과 도구 묶음 이름은 문서로 확인하지 못해 생성하지 않습니다. "
    "조정하려면 이 문서를 보고 사내에서 직접 확인하세요."
)

_PLAIN_YAML_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
# Plain words a YAML reader turns into a boolean or null instead of a string.
_YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))


def _join(base: str, *parts: str) -> str:
    return "/".join((base.rstrip("/\\"),) + parts)


def _yaml_key(name: str) -> str:
    """A mapping key as YAML: quoted when YAML would not read it as a string (a provider id like 123 or true)."""
    if _PLAIN_YAML_KEY.match(name) and name.lower() not in _YAML_WORDS:
        return name
    # A JSON string is a one-line YAML double-quoted string, whatever the name holds.
    return json.dumps(name)


def _settings(site: Site) -> list[HermesSetting]:
    strong = site.model(ALIAS_STRONG)
    fast = site.model(ALIAS_FAST)

    settings = [
        HermesSetting("model.provider", "custom"),
        HermesSetting("model.default", strong.model_id),
        HermesSetting("model.base_url", strong.base_url),
        # `hermes model` writes this too; without it the first session ran differently from one where
        # the user had picked the model again by hand (company feedback, 2026-12-06).
        HermesSetting("model.api_mode", "chat_completions"),
    ]
    if strong.api_key_env:
        settings.append(HermesSetting("model.key_env", strong.api_key_env))
    settings.append(HermesSetting("model.context_length", strong.context))

    if fast.provider_id != strong.provider_id:
        provider = [("base_url", fast.base_url)]
        if fast.api_key_env:
            provider.append(("key_env", fast.api_key_env))
        provider.append(("api_mode", "chat_completions"))
        for name, value in provider:
            key = "providers.%s.%s" % (fast.provider_id, name)
            settings.append(HermesSetting(key, value, verified=False, note=_PROVIDERS_NOTE))

    for task, role in AUXILIARY_ROLES:
        spec = site.model(site.role_model(role))
        if task == "compression" and spec.context < strong.context:
            # Hermes drops the middle of the conversation when the summary model is smaller.
            continue
        note = _AUXILIARY_KEY_NOTE % spec.api_key_env if spec.api_key_env else ""
        settings.append(HermesSetting("auxiliary.%s.model" % task, spec.model_id))
        settings.append(HermesSetting("auxiliary.%s.base_url" % task, spec.base_url, note=note))

    settings += [
        HermesSetting("compression.enabled", True),
        HermesSetting("compression.threshold", 0.75),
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
        HermesSetting("skills.external_dirs", [site.paths["skills_dir"]], verified=False, note=_EXTERNAL_DIRS_NOTE),
    ]
    return settings


def _yaml(site: Site, settings: list[HermesSetting], dest: str) -> str:
    """The settings as nested YAML. Settings that share a parent must be adjacent."""
    lines = [
        "# " + site.fingerprint_line(),
        "# Hermes settings generated by llmmanager. Do not edit this file: change the site file and render again.",
        "# `python -m llmmanager install` applies each key with `hermes config set <key> <value>`.",
        "# To merge by hand, copy the keys below into %s and keep your other keys." % dest,
        "# UNVERIFIED marks a key name or value form that is not confirmed from the Hermes docs.",
        "# After merging run: hermes config check",
    ]
    open_parents: list[str] = []
    for setting in settings:
        parts = setting.key.split(".")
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


def _config_note(settings: list[HermesSetting]) -> str:
    """What the settings themselves cannot say: a setting that was left out."""
    if any(setting.key == "auxiliary.compression.model" for setting in settings):
        return ""
    return _NO_COMPRESSION_NOTE


def build(site: Site) -> list[Artifact]:
    """The Hermes artifacts for this site: settings, the run skill and the cron, SOUL and tuning documents."""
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
            note=_CRON_NOTE,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/SOUL-addendum.md",
            content=assets.read_text("hermes/SOUL-addendum.md"),
            kind=KIND_DOC,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/NOTES.md",
            content=assets.fill(assets.read_text("hermes/NOTES.md"), config_dest=config_dest),
            kind=KIND_DOC,
            note=_NOTES_NOTE,
        ),
    ]
