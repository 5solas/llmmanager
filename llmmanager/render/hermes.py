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
from llmmanager.invocation import invocation_text
from llmmanager.render.korean_rule import korean_rule_text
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

_CRON_DIRECT = """## 번역 프록시와 예약 실행 (`hermes_cron: "direct"`)

번역 프록시를 켠 사이트다. 예약 작업은 프록시를 거치지 않고 직접 주소의 모델을 쓴다. 프록시가 꺼져 있어도 밤 실행이 돈다.
입력은 번역되지 않는다. 예약 작업의 지시문은 위처럼 영어이므로 그대로 두고, 사용자에게 보내는 요약이 한국어가 되는 것은
SOUL 추가 문서의 한국어 규칙에 달려 있다.

등록할 때와 한 번만 실행할 때 모두 모델과 프로바이더를 직접 주소로 덮어쓴다(위의 모든 예시 명령에 붙어 있다). 프로바이더 `%(provider)s`는 `config.yaml`의 `providers`에 직접 주소로 정의되어 있다.

```
hermes cron create "0 22 * * 1-5" "Run the llmmanager queue and relay the report." --skill llmmanager-run --workdir /home/me/llmmanager%(override)s
```

- 프로바이더 `%(provider)s`: 주소 `%(base_url)s`, 키 환경 변수 `%(key_env)s`
- [현장 확인] `hermes cron`에 작업마다 프로바이더와 모델을 덮어쓰는 옵션이 있는지, 옵션 이름이 `--provider`, `--model`이 맞는지 문서로 확인하지 못했다.
  덮어쓸 수 없으면 이 방식은 쓸 수 없다. 사이트 파일의 `translation.hermes_cron`을 `"proxy"`로 바꾸고 `render`, `install`을 다시 한다."""

_CRON_PROXY = """## 번역 프록시와 예약 실행 (`hermes_cron: "proxy"`)

번역 프록시를 켠 사이트다. 예약 작업은 대화와 같은 주 모델(프록시의 대화 별칭)을 쓴다. 등록 명령에 모델 덮어쓰기를 붙이지 않는다.
대신 예약 시각에 프록시가 떠 있어야 한다. 프록시를 서비스로 계속 띄워 두는 방법은 `INSTALL.md`의 "번역 프록시" 절에 있다.

- `llmmanager-run` 스킬은 첫 단계로 `%(llmm)s proxy --health`를 돌린다. 실패하면 대기열을 돌리지 않고 프록시가 꺼져 있다고 보고한 뒤 멈춘다.
- 등록한 뒤 한 번 바로 돌려 보기 전에도 `%(llmm)s proxy --health`로 프록시가 떠 있는지 확인한다."""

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

    # With the translation proxy on, the main model is the proxy's conversation alias (design 5.6.2).
    _, main_url, main_model = site.agent_endpoint(ALIAS_STRONG, "interactive")
    settings = [
        HermesSetting("model.provider", "custom"),
        HermesSetting("model.default", main_model),
        HermesSetting("model.base_url", main_url),
        # `hermes model` writes this too; without it the first session ran differently from one where
        # the user had picked the model again by hand (company feedback, 2026-12-06).
        HermesSetting("model.api_mode", "chat_completions"),
    ]
    if strong.api_key_env:
        settings.append(HermesSetting("model.key_env", strong.api_key_env))
    settings.append(HermesSetting("model.context_length", strong.context))

    if site.translation_enabled():
        # The direct provider of the strong model stays defined: model.* now points at the proxy,
        # and a scheduled run with hermes_cron "direct" names this provider (design 5.6.2).
        provider = [("base_url", strong.base_url), ("model", strong.model_id)]
        if strong.api_key_env:
            provider.append(("key_env", strong.api_key_env))
        provider.append(("api_mode", "chat_completions"))
        for name, value in provider:
            key = "providers.%s.%s" % (strong.provider_id, name)
            settings.append(HermesSetting(key, value, verified=False, note=_PROVIDERS_NOTE))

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
        model_id, base_url = spec.model_id, spec.base_url
        if task == "compression" and site.translation_enabled():
            # Always set: without it Hermes summarises with the main model, i.e. through the
            # conversation alias. The internal alias is the strong model itself, so its context is the same.
            spec = strong
            _, base_url, model_id = site.agent_endpoint(ALIAS_STRONG, "internal")
        elif task == "compression" and spec.context < strong.context:
            # Hermes drops the middle of the conversation when the summary model is smaller.
            continue
        note = _AUXILIARY_KEY_NOTE % spec.api_key_env if spec.api_key_env else ""
        settings.append(HermesSetting("auxiliary.%s.model" % task, model_id))
        settings.append(HermesSetting("auxiliary.%s.base_url" % task, base_url, note=note))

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
        "# `%s install` applies each key with `hermes config set <key> <value>`." % invocation_text(site),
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


def _cron_proxy(site: Site) -> bool:
    """True when scheduled runs go through the translation proxy (``hermes_cron: "proxy"``)."""
    return site.translation_enabled() and site.translation["hermes_cron"] == "proxy"


def _skill_text(site: Site, llmm: str) -> str:
    text = assets.fill(assets.read_text("hermes/%s/SKILL.md" % SKILL_NAME), version=__version__, llmm=llmm)
    if not _cron_proxy(site):
        return text
    # The proxy must be up before the run starts: a new first step, so the other steps move down by one.
    head, steps, rules = re.split(r"(?m)^(?=## Steps$|## Rules$)", text)
    body = steps.split("\n", 1)[1].lstrip("\n")
    body = re.sub(r"(?m)^(\d+)\. ", lambda m: "%d. " % (int(m.group(1)) + 1), body)
    body = re.sub(r"\bstep (\d+)\b", lambda m: "step %d" % (int(m.group(1)) + 1), body)
    first = (
        "1. Run exactly this command: `%s proxy --health`. If it fails, do not run the queue. "
        "Tell the user in Korean that the translation proxy is not running, and stop."
    ) % llmm
    return head + "## Steps\n\n" + first + "\n" + body + rules


def _cron_override(site: Site) -> str:
    """The option text that sends one `hermes` command to the direct provider; "" unless ``hermes_cron`` is "direct"."""
    if not site.translation_enabled() or _cron_proxy(site):
        return ""
    strong = site.model(ALIAS_STRONG)
    return " --provider %s --model %s" % (strong.provider_id, strong.model_id)


def _cron_route(site: Site, llmm: str) -> str:
    """The cron-examples section on which model path a scheduled run takes; "" when the proxy is off."""
    if not site.translation_enabled():
        return ""
    if _cron_proxy(site):
        return _CRON_PROXY % {"llmm": llmm}
    strong = site.model(ALIAS_STRONG)
    return _CRON_DIRECT % {
        "override": _cron_override(site),
        "provider": strong.provider_id,
        "model": strong.model_id,
        "base_url": strong.base_url,
        "key_env": strong.api_key_env or "(없음)",
    }


def build(site: Site) -> list[Artifact]:
    """The Hermes artifacts for this site: settings, the run skill and the cron, SOUL and tuning documents."""
    llmm = invocation_text(site)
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
            content=_skill_text(site, llmm),
            kind=KIND_OWNED,
            dest=skill_dest,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/cron-examples.md",
            content=assets.fill(
                assets.read_text("hermes/cron-examples.md"),
                skill_dest=skill_dest,
                llmm=llmm,
                cron_route=_cron_route(site, llmm),
                cron_override=_cron_override(site),
            ),
            kind=KIND_DOC,
            note=_CRON_NOTE,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/SOUL-addendum.md",
            content=assets.fill(assets.read_text("hermes/SOUL-addendum.md"), korean_rule=korean_rule_text(site)),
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
