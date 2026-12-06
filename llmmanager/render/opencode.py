"""OpenCode 2 files generated from the site file: config, protocol, agents, commands.

Only keys confirmed in the design appendix (section 7) or the research file
are emitted.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from llmmanager import assets
from llmmanager.brief import REVIEW_FORMAT
from llmmanager.contracts import (
    AGENT_OPENCODE,
    AGENT_PLANNER,
    AGENT_REVIEWER,
    AGENT_WORKER,
    KIND_JSON_MERGE,
    KIND_OWNED,
    Artifact,
)
from llmmanager.errors import SiteError
from llmmanager.invocation import invocation_text
from llmmanager.render.korean_rule import korean_rule_text
from llmmanager.site import ALIAS_STRONG, PROXY_MODEL_KEYS, THINKING_OFF, THINKING_TOGGLE, ModelSpec, Provider, Site

SCHEMA_URL = "https://opencode.ai/config.json"
PROVIDER_PACKAGE = "@opencode/ai/providers/openai-compatible"
DENIED_SHELL = ("git push *", "git reset --hard *", "git clean *", "rm -rf /*", "sudo *")
CHAT_AGENT = "llmm-chat"
COMMANDS = ("llmm-spec", "llmm-split", "llmm-verify", "llmm-review")

CONFIG_NOTE = "instructions 경로의 ~ 가 홈 폴더로 풀리는지 문서에 없다. 풀리지 않으면 절대 경로로 바꾼다."
VERIFY_NOTE = "검사가 실패해 `%s verify`가 0이 아닌 코드로 끝날 때도 그 출력이 프롬프트에 들어가는지는 문서에 없다."


# The site file's rule for provider ids, matched against the whole string. The id is written
# unquoted into agent frontmatter and used as a config key, so build() does not rely on the
# site file check alone.
_PROVIDER_ID = re.compile(r"[A-Za-z0-9_-]+")


def _check_provider_ids(site: Site) -> None:
    problems = [
        "models.%s.provider_id may only contain letters, digits, '-' and '_'" % spec.alias
        for provider in site.providers()
        for spec in provider.models
        if not _PROVIDER_ID.fullmatch(provider.id)
    ]
    if problems:
        raise SiteError(problems)


def _rule(action: str, resource: str, effect: str) -> dict[str, str]:
    return {"action": action, "resource": resource, "effect": effect}


def _shell_denies() -> list[dict[str, str]]:
    return [_rule("shell", pattern, "deny") for pattern in DENIED_SHELL]


def _under(base: str, name: str) -> str:
    return "%s/%s" % (base.rstrip("/\\"), name)


def _queue_dir(site: Site) -> str:
    return site.queue_dir.replace("\\", "/").rstrip("/")


def _draft_pattern(draft_dir: str) -> str:
    """Resource of the planner's edit rule: the draft folder, wherever its path starts.

    The harness expands a leading "~" and names the folder to the planner as an absolute
    path. The pattern therefore never holds the "~": its leading "*" stands for the home folder.
    """
    if draft_dir.startswith("~/"):
        return "*%s/*" % draft_dir[1:]
    return "*%s/*" % draft_dir.lstrip("./")


def _role_ref(
    site: Site, role: str, think: bool = False, use: Literal["interactive", "internal", "direct"] = "direct"
) -> str:
    """Model string of a role; ``think`` selects the thinking variant when the model has one.

    ``use`` routes the strong model through the translation proxy when it is on (site.opencode_model_ref).
    """
    alias = site.role_model(role)
    variant = "think" if think and site.model(alias).thinking == THINKING_TOGGLE else ""
    return site.opencode_model_ref(alias, variant, use)


def _reviewer_ref(site: Site) -> str:
    """Model string of the reviewer agent file: the model the harness has review the execute model's work.

    Interactive use (the protocol's reviewer call, ``/llmm-review``) runs the file model; only the
    harness overrides it per call. Reviewer calls never use a thinking variant.
    """
    return site.opencode_model_ref(site.role_model("review", worked_by=site.role_model("execute")))


def _variant(spec: ModelSpec, variant_id: str, **template_kwargs: bool) -> dict[str, Any]:
    # Sampling is repeated here: the docs do not say whether a variant body is merged into the model body.
    return {"id": variant_id, "body": dict(spec.sampling, chat_template_kwargs=template_kwargs)}


def _model(spec: ModelSpec) -> dict[str, Any]:
    body = dict(spec.sampling)
    if spec.thinking == THINKING_OFF:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    entry: dict[str, Any] = {
        "modelID": spec.model_id,
        "name": spec.display_name,
        "capabilities": {
            "tools": True,
            "input": ["text", "image"] if spec.image_input else ["text"],
            "output": ["text"],
        },
        "limit": {"context": spec.context, "output": spec.output},
        "body": body,
    }
    if spec.thinking == THINKING_TOGGLE:
        variants = [
            _variant(spec, "think", enable_thinking=True),
            _variant(spec, "fast", enable_thinking=False),
        ]
        if spec.family == "nemotron":
            variants.append(_variant(spec, "medium", enable_thinking=True, medium_effort=True))
        entry["variants"] = variants
    return entry


def _provider(provider: Provider) -> dict[str, Any]:
    settings = {"baseURL": provider.base_url}
    if provider.api_key_env:
        settings["apiKey"] = "{env:%s}" % provider.api_key_env
    return {
        "name": provider.id,
        "package": PROVIDER_PACKAGE,
        "settings": settings,
        "models": {spec.alias: _model(spec) for spec in provider.models},
    }


def _proxy_provider(site: Site) -> dict[str, Any]:
    """The translation proxy as a provider: the strong model under its two aliases (design 5.6.1)."""
    translation = site.translation
    strong = site.model(ALIAS_STRONG)
    settings = {"baseURL": site.proxy_base_url()}
    if strong.api_key_env:
        settings["apiKey"] = "{env:%s}" % strong.api_key_env
    return {
        "name": translation["provider_id"],
        "package": PROVIDER_PACKAGE,
        "settings": settings,
        "models": {
            key: dict(_model(strong), modelID=translation[name])
            for key, name in (
                (PROXY_MODEL_KEYS["interactive"], "alias"),
                (PROXY_MODEL_KEYS["internal"], "internal_alias"),
            )
        },
    }


def _config(site: Site) -> dict[str, Any]:
    providers = {provider.id: _provider(provider) for provider in site.providers()}
    if site.translation_enabled():
        providers[site.translation["provider_id"]] = _proxy_provider(site)
    return {
        "$schema": SCHEMA_URL,
        "model": site.opencode_model_ref(site.role_model("execute"), use="interactive"),
        "providers": providers,
        "agents": {
            "build": {"model": _role_ref(site, "execute", think=True, use="interactive")},
            "plan": {"model": _role_ref(site, "plan", think=True, use="interactive")},
            "explore": {"model": _role_ref(site, "explore")},
            "title": {"model": _role_ref(site, "title")},
            "compaction": {"model": _role_ref(site, "compaction", use="internal")},
        },
        "instructions": [_under(site.paths["opencode_dir"], "llmm-protocol.md")],
        # Explicit entry, so a skills folder outside the default locations is still discovered.
        "skills": [site.paths["skills_dir"]],
        "compaction": {"auto": True, "buffer": "20%"},
        "permissions": [_rule("external_directory", "*", "ask")] + _shell_denies(),
    }


def _config_text(site: Site, config: dict[str, Any]) -> str:
    header = [
        "// llmmanager: generated from the site file. To change it, edit the site file",
        "// and run `%s install` again." % invocation_text(site),
        "// " + site.fingerprint_line(),
    ]
    return "\n".join(header) + "\n" + json.dumps(config, indent=2, ensure_ascii=False) + "\n"


def _agent_text(
    site: Site,
    name: str,
    *,
    description: str,
    mode: str,
    model: str,
    rules: list[dict[str, str]],
    steps: int | None = None,
    **values: str,
) -> str:
    """One agent file: frontmatter in the verified V2 form, then the system prompt asset."""
    lines = [
        "---",
        "# " + site.fingerprint_line(),
        "description: " + description,
        "mode: " + mode,
        "model: " + model,
    ]
    if steps is not None:
        lines.append("steps: %d" % steps)
    lines.append("permissions:")
    for rule in rules:
        lines.append("  - action: " + rule["action"])
        lines.append("    resource: " + json.dumps(rule["resource"]))
        lines.append("    effect: " + rule["effect"])
    lines.append("---")
    body = assets.fill(assets.read_text("opencode/agents/%s.md" % name), **values)
    return "\n".join(lines) + "\n" + body.strip() + "\n"


def build(site: Site) -> list[Artifact]:
    """All OpenCode artifacts for this site. Raises :class:`SiteError` for a provider id it cannot write."""
    _check_provider_ids(site)
    llmm = invocation_text(site)
    opencode_dir = site.paths["opencode_dir"]
    queue = _queue_dir(site)
    draft_dir = queue + "/draft"
    task_format = assets.read_text("opencode/task-format.md").strip()
    steps = site.limit("agent_steps")

    def owned(relname: str, content: str, note: str = "") -> Artifact:
        return Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/" + relname,
            content=content,
            kind=KIND_OWNED,
            dest=_under(opencode_dir, relname),
            note=note,
        )

    config = _config(site)
    artifacts = [
        Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/opencode.jsonc",
            content=_config_text(site, config),
            kind=KIND_JSON_MERGE,
            dest=site.paths["opencode_config"],
            managed=config,
            note=CONFIG_NOTE,
        ),
        owned(
            "llmm-protocol.md",
            assets.fill(
                assets.read_text("opencode/llmm-protocol.md"), fingerprint_line=site.fingerprint_line(), llmm=llmm
            ),
        ),
        owned(
            "agents/%s.md" % AGENT_WORKER,
            _agent_text(
                site,
                AGENT_WORKER,
                description="Does one task step by step and runs its checks",
                mode="primary",
                model=_role_ref(site, "execute", think=True),
                steps=steps,
                rules=_shell_denies(),
                steps_text=str(steps),
            ),
        ),
        owned(
            "agents/%s.md" % AGENT_REVIEWER,
            _agent_text(
                site,
                AGENT_REVIEWER,
                description="Read-only reviewer that judges work against its criteria",
                mode="all",
                model=_reviewer_ref(site),
                rules=[_rule("edit", "*", "deny")],
                review_format=REVIEW_FORMAT,
            ),
        ),
        owned(
            "agents/%s.md" % AGENT_PLANNER,
            _agent_text(
                site,
                AGENT_PLANNER,
                description="Splits a request into task files in the queue draft folder",
                mode="primary",
                model=_role_ref(site, "plan", think=True),
                rules=[
                    _rule("shell", "*", "deny"),
                    _rule("edit", "*", "deny"),
                    _rule("edit", _draft_pattern(draft_dir), "allow"),
                ],
                draft_dir=draft_dir,
                task_format=task_format,
            ),
        ),
    ]
    rule = korean_rule_text(site)
    if rule:
        # Only an interactive agent reads the rule: the instructions file reaches the harness agents too.
        artifacts.append(
            owned(
                "agents/%s.md" % CHAT_AGENT,
                _agent_text(
                    site,
                    CHAT_AGENT,
                    description="Interactive agent that answers in Korean",
                    mode="primary",
                    model=_role_ref(site, "execute", think=True, use="interactive"),
                    rules=_shell_denies(),
                    korean_rule=rule,
                ),
            )
        )
    for name in COMMANDS:
        content = assets.fill(
            assets.read_text("opencode/commands/%s.md" % name),
            fingerprint_line=site.fingerprint_line(),
            llmm=llmm,
            draft_dir=draft_dir,
            ready_dir=queue + "/ready",
            task_format=task_format,
            review_format=REVIEW_FORMAT,
        )
        note = VERIFY_NOTE % llmm if name == "llmm-verify" else ""
        artifacts.append(owned("commands/%s.md" % name, content, note))
    return artifacts
