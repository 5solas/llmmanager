"""Skills shared by the three agents and the project rules template (design 5.11, 5.12).

Each skill is written twice with the same content: into the common skills
folder (OpenCode reads ``~/.agents/skills``; Hermes reaches it through
``skills.external_dirs``) and into the OmO Native state folder.
"""

from __future__ import annotations

from typing import List

from llmmanager import assets
from llmmanager.contracts import AGENT_DOCS, AGENT_OMO, AGENT_SKILLS, KIND_DOC, KIND_OWNED, Artifact
from llmmanager.site import Site

SKILL_NAMES = (
    "llmm-stepwise",
    "llmm-split",
    "llmm-debug",
    "llmm-verify-before-done",
    "llmm-compete",
    "llmm-refine",
    "llmm-vote",
    "llmm-panel-review",
)

# The research file knows this folder only as the place `omo setup` imports skills into.
OMO_SKILLS_NOTE = (
    "`%s/`는 문서에 `omo setup`이 스킬을 가져다 두는 폴더로만 나오고, OmO Native가 이 폴더에서 스킬을 "
    "읽는다는 설명은 없습니다. 설치 후 OmO Native의 스킬 목록에 `llmm-` 스킬이 보이는지 확인합니다."
)


def build(site: Site) -> List[Artifact]:
    """The eight shared skills (one artifact per destination) and the AGENTS.md template."""
    values = {
        "fingerprint_line": site.fingerprint_line(),
        "queue_dir": site.queue_dir.replace("\\", "/").rstrip("/"),
    }
    skills_dir = site.paths["skills_dir"].rstrip("/\\")
    omo_skills_dir = site.paths["omo_dir"].rstrip("/\\") + "/agent/skills"
    omo_note = OMO_SKILLS_NOTE % omo_skills_dir

    artifacts: List[Artifact] = []
    for name in SKILL_NAMES:
        relname = "skills/%s/SKILL.md" % name
        content = assets.fill(assets.read_text(relname), **values)
        artifacts.append(
            Artifact(AGENT_SKILLS, relname, content, KIND_OWNED, dest="%s/%s/SKILL.md" % (skills_dir, name))
        )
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
    template = assets.fill(assets.read_text("templates/AGENTS.md"), **values)
    artifacts.append(Artifact(AGENT_DOCS, "templates/AGENTS.md", template, KIND_DOC))
    return artifacts
