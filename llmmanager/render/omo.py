"""Generated OmO Native files: ``omo.jsonc`` and the setup guide (design 5.5, appendix 7)."""

from __future__ import annotations

import json
from typing import Any

from llmmanager import assets
from llmmanager.contracts import AGENT_OMO, KIND_DOC, KIND_JSON_MERGE, Artifact
from llmmanager.invocation import invocation_text
from llmmanager.site import ALIAS_FAST, ALIAS_STRONG, ALIASES, THINKING_TOGGLE, Site

SCHEMA_URL = "https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json"

# Every built-in agent and category must be overridden: the default model
# chains name only hosted models, which are not available on site.
STRONG_FIRST_CATEGORIES = (
    "unspecified-low",
    "unspecified-high",
    "deep-low",
    "deep-high",
    "ultrabrain",
    "architect",
    "artistry",
    "visual-engineering",
    "writing",
)
HIGH_REASONING_CATEGORIES = ("deep-high", "ultrabrain", "architect")

HEADER = (
    "// llmmanager: OmO Native settings generated from the site file.\n"
    "// %s\n"
    "// Change the site file and run `%s install` instead of editing these keys.\n"
)


def _omo_dir(site: Site) -> str:
    # Either separator may end the configured folder; "/" joins on Windows and Linux.
    return site.paths["omo_dir"].rstrip("/\\")


def _managed(site: Site) -> dict[str, Any]:
    strong = site.omo_model_ref(ALIAS_STRONG)
    fast = site.omo_model_ref(ALIAS_FAST)
    can_reason = site.model(ALIAS_STRONG).thinking == THINKING_TOGGLE

    def entry(models: list[str], high: bool = False) -> dict[str, Any]:
        value: dict[str, Any] = {"models": models}
        if high and can_reason:
            value["reasoning"] = "high"
        return value

    categories = {"quick": entry([fast, strong])}
    for name in STRONG_FIRST_CATEGORIES:
        categories[name] = entry([strong, fast], high=name in HIGH_REASONING_CATEGORIES)
    return {
        "$schema": SCHEMA_URL,
        "model_profile": strong,
        "agents": {
            "explore": entry([fast, strong]),
            "librarian": entry([fast, strong]),
            # The docs warn that a small fast model rubber-stamps plans: strong only.
            "plan-consultant": entry([strong], high=True),
            "plan-reviewer": entry([strong], high=True),
        },
        "categories": categories,
        "task": {"default_concurrency": site.limit("concurrency")},
    }


def _note(managed: dict[str, Any]) -> str:
    parts = [
        "모델 참조(%s)는 `omo setup`으로 등록된 이름과 같아야 합니다. `omo doctor --models`로 확인하고, "
        "다르면 사이트 파일의 `omo.refs`를 고칩니다."
        % ", ".join("`%s`" % ref for ref in managed["agents"]["explore"]["models"]),
        "`model_profile`은 최상위 키로 넣었습니다. 문서에는 최상위 키로 나오지만 스키마에서 직접 확인하지 못했으니, "
        "이 위치로 적용되는지 `omo doctor --models`로 확인합니다. "
        "`omo setup`은 같은 값을 `[native]` 아래에 쓴다고 문서에 적혀 있으니, 적용되지 않으면 그쪽을 확인합니다.",
    ]
    if "reasoning" in managed["agents"]["plan-reviewer"]:
        parts.append(
            '`reasoning` 값 "high"는 문서의 범위(off~max) 안의 값으로 넣었고 스키마의 허용 목록은 확인하지 못했습니다.'
        )
    # Only `models` is managed, and the merge keeps keys it does not manage.
    parts.append(
        "기존 `omo.jsonc`의 에이전트·카테고리 항목에 예전에 넣은 `model` 키가 설치 후에도 남아 있으면 직접 지웁니다. "
        "`model`과 `models`가 함께 있을 때 어느 쪽이 쓰이는지 문서에 없습니다."
    )
    return " ".join(parts)


def _setup_doc(site: Site) -> str:
    rows = []
    for alias in ALIASES:
        spec = site.model(alias)
        rows.append(
            "| %s | `%s` | `%s` | `%s` | %d | %d | %s |"
            % (
                alias,
                spec.provider_id,
                spec.base_url,
                spec.model_id,
                spec.context,
                spec.output,
                "`%s`" % spec.api_key_env if spec.api_key_env else "없음",
            )
        )
    return assets.fill(
        assets.read_text("omo/SETUP.md"),
        fingerprint_line=site.fingerprint_line(),
        llmm=invocation_text(site),
        omo_dir=_omo_dir(site),
        skills_dir=site.paths["skills_dir"].replace("\\", "/").rstrip("/"),
        model_rows="\n".join(rows),
        strong_ref=site.omo_model_ref(ALIAS_STRONG),
        fast_ref=site.omo_model_ref(ALIAS_FAST),
    )


def build(site: Site) -> list[Artifact]:
    """Return the OmO Native artifacts: the shared ``omo.jsonc`` and the Korean setup guide."""
    managed = _managed(site)
    config = (
        HEADER % (site.fingerprint_line(), invocation_text(site))
        + json.dumps(managed, indent=2, ensure_ascii=False)
        + "\n"
    )
    return [
        Artifact(
            agent=AGENT_OMO,
            relpath="omo/omo.jsonc",
            content=config,
            kind=KIND_JSON_MERGE,
            dest=_omo_dir(site) + "/omo.jsonc",
            managed=managed,
            note=_note(managed),
        ),
        Artifact(
            agent=AGENT_OMO,
            relpath="omo/SETUP.md",
            content=_setup_doc(site),
            kind=KIND_DOC,
        ),
    ]
