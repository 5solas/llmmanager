"""Skills shared by the three agents and the project rules template (design 5.11, 5.12).

Each skill is written into the common skills folder (OpenCode reads
``~/.agents/skills``; Hermes reaches it through ``skills.external_dirs``).
OmO Native also reads ``~/.agents/skills``: a second copy in its state folder made
it warn about duplicate skills at every start. So the OmO copy is written only
when the site moves the common folder somewhere OmO does not read. Copies an
earlier install left in the OmO folder are deleted by ``install`` as no longer
generated files.
"""

from __future__ import annotations

import os

from llmmanager import assets
from llmmanager.contracts import AGENT_DOCS, AGENT_OMO, AGENT_SKILLS, KIND_DOC, KIND_OWNED, Artifact
from llmmanager.invocation import invocation_text
from llmmanager.render.korean_rule import korean_rule_text
from llmmanager.site import Site

SKILL_NAMES = (
    "llmm-draft",
    "llmm-stepwise",
    "llmm-split",
    "llmm-debug",
    "llmm-verify-before-done",
    "llmm-compete",
    "llmm-refine",
    "llmm-vote",
    "llmm-panel-review",
)

# User-level skill folders OmO reads (features.md list; the duplicate-skill warning
# reported from the company confirmed ~/.agents/skills for OmO Native).
OMO_READ_DIRS = ("~/.agents/skills", "~/.config/opencode/skills")

# The research file knows this folder only as the place `omo setup` imports skills into.
OMO_SKILLS_NOTE = (
    "공용 스킬 폴더 `%s`는 OmO Native가 읽는 위치가 아니어서 스킬을 `%s/`에도 복사합니다. "
    "이 폴더를 OmO Native가 읽는다는 설명은 문서에 없습니다. 설치 후 OmO Native의 스킬 목록에 "
    "`llmm-` 스킬이 보이는지 확인합니다."
)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.expanduser(path.replace("\\", "/").rstrip("/")))


def omo_reads(skills_dir: str) -> bool:
    """True when OmO Native already finds skills in ``skills_dir``, so a copy would be a duplicate."""
    return _norm(skills_dir) in {_norm(folder) for folder in OMO_READ_DIRS}


def build(site: Site) -> list[Artifact]:
    """The shared skills (one artifact per destination) and the AGENTS.md template."""
    values = {
        "fingerprint_line": site.fingerprint_line(),
        "llmm": invocation_text(site),
        "queue_dir": site.queue_dir.replace("\\", "/").rstrip("/"),
    }
    skills_dir = site.paths["skills_dir"].rstrip("/\\")
    omo_skills_dir = site.paths["omo_dir"].rstrip("/\\") + "/agent/skills"
    omo_copy = not omo_reads(skills_dir)
    omo_note = OMO_SKILLS_NOTE % (skills_dir, omo_skills_dir)

    artifacts: list[Artifact] = []
    for name in SKILL_NAMES:
        relname = "skills/%s/SKILL.md" % name
        content = assets.fill(assets.read_text(relname), **values)
        artifacts.append(
            Artifact(AGENT_SKILLS, relname, content, KIND_OWNED, dest="%s/%s/SKILL.md" % (skills_dir, name))
        )
        if not omo_copy:
            continue
        artifacts.append(
            Artifact(
                AGENT_OMO,
                "omo/" + relname,
                content,
                KIND_OWNED,
                dest="%s/%s/SKILL.md" % (omo_skills_dir, name),
                note=omo_note,
            )
        )
    # Only the project rules template carries the Korean rule; the skills have no such placeholder.
    template = assets.fill(assets.read_text("templates/AGENTS.md"), **values, korean_rule=korean_rule_text(site))
    artifacts.append(Artifact(AGENT_DOCS, "templates/AGENTS.md", template, KIND_DOC))
    return artifacts
