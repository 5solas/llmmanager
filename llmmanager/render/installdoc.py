"""INSTALL.md: the Korean guide written next to the generated files."""

from __future__ import annotations

from typing import Dict, List, Sequence

from llmmanager.contracts import (
    AGENT_DOCS,
    AGENT_WORKER,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_JSON_MERGE,
    KIND_OWNED,
    Artifact,
    HermesSetting,
)
from llmmanager.site import Site

RELPATH = "INSTALL.md"

_KIND_WORDS = {
    KIND_OWNED: "전용 파일: 통째로 교체",
    KIND_JSON_MERGE: "공유 JSON 파일: 관리하는 키만 병합",
    KIND_HERMES_SET: "Hermes 공유 설정: `hermes config set`으로 키마다 적용",
    KIND_DOC: "안내 문서: 설치하지 않음",
}

_NEEDS_CHECK = "사내 확인 필요"
_VERIFIED = "문서로 확인됨"
_UNVERIFIED_KEY = "키 이름을 문서로 확인하지 못했습니다. `hermes config check`로 확인하세요."


def _to_check(artifact: Artifact) -> List[HermesSetting]:
    """Hermes settings to check on site: an unconfirmed key name, or a note (an empty note means verified)."""
    if artifact.kind != KIND_HERMES_SET:
        return []
    return [setting for setting in artifact.managed or [] if not setting.verified or setting.note.strip()]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _table(artifacts: Sequence[Artifact]) -> List[str]:
    lines = ["| 파일 | 설치 위치 | 처리 방식 | 확인 상태 |", "|---|---|---|---|"]
    for artifact in artifacts:
        installed = artifact.kind != KIND_DOC and artifact.dest
        lines.append(
            "| `%s` | %s | %s | %s |"
            % (
                artifact.relpath,
                "`%s`" % artifact.dest if installed else "-",
                _KIND_WORDS.get(artifact.kind, artifact.kind),
                _NEEDS_CHECK if artifact.note.strip() or _to_check(artifact) else _VERIFIED,
            )
        )
    return lines


def _site_checks(artifacts: Sequence[Artifact]) -> List[str]:
    """One list item per distinct note, each followed by the files (and Hermes keys) it applies to."""
    # note -> file -> the Hermes keys the note is about (none when it is about the whole file)
    notes: Dict[str, Dict[str, List[str]]] = {}
    for artifact in artifacts:
        note = _one_line(artifact.note)
        if note:
            notes.setdefault(note, {}).setdefault(artifact.relpath, [])
        for setting in _to_check(artifact):
            note = _one_line(setting.note) or _UNVERIFIED_KEY
            notes.setdefault(note, {}).setdefault(artifact.relpath, []).append(setting.key)
    lines: List[str] = []
    for note, files in notes.items():
        lines.append("- %s" % note)
        for relpath, keys in files.items():
            where = "`%s`" % relpath
            if keys:
                where += "의 키 " + ", ".join("`%s`" % key for key in keys)
            lines.append("  - %s" % where)
    return lines


def build(site: Site, artifacts: Sequence[Artifact]) -> Artifact:
    """The INSTALL.md artifact describing ``artifacts``: where each goes, how to install, check and restore."""
    smoke = 'opencode run --agent %s --model %s "Reply with the single word OK."' % (
        AGENT_WORKER,
        site.opencode_model_ref(site.role_model("execute")),
    )
    checks = _site_checks(artifacts)
    lines: List[str] = [
        "<!-- %s -->" % site.fingerprint_line(),
        "# llmmanager 설치 안내",
        "",
        "이 폴더의 파일은 `python -m llmmanager render`가 사이트 파일을 읽어 만든 것입니다.",
        "`render`는 이 폴더에만 씁니다. 홈 폴더의 실제 설정은 아래 설치를 해야 바뀝니다.",
        "사이트 파일을 고쳤다면 `render`를 다시 실행한 뒤 설치하세요.",
        "",
        "## 파일과 설치 위치",
        "",
    ]
    lines += _table(artifacts)
    lines += [
        "",
        "## 권장 방법: install 명령",
        "",
        "```",
        "python -m llmmanager install --dry-run",
        "python -m llmmanager install",
        "```",
        "",
        "- 첫 줄은 아무것도 쓰지 않고, 바뀔 파일과 키만 보여 줍니다. 내용을 확인한 뒤 둘째 줄을 실행하세요.",
        "- `install`은 건드리는 파일을 먼저 백업합니다. 기존 설정이 있어도 되고, 여러 번 실행해도 결과가 같습니다.",
        "- 공유 파일에서는 이 도구가 관리하는 키만 바꾸고, 사용자가 넣은 나머지 키는 그대로 둡니다.",
        "- 일부만 설치하려면 `--only opencode,hermes,omo,skills`에서 필요한 것만 쉼표로 이어 적습니다.",
        "- 설치되어 있지 않은 에이전트는 건너뜁니다.",
        "",
        "## 수동 방법",
        "",
        "`install`을 쓸 수 없을 때만 사용합니다. 먼저 기존 파일을 직접 백업하고, 위 표의 처리 방식에 따라 옮깁니다.",
        "",
        "- 전용 파일: 표의 설치 위치에 그대로 복사합니다. 같은 이름의 파일이 있으면 덮어씁니다.",
        "- 공유 JSON 파일: 설치 위치에 파일이 없으면 그대로 복사합니다. 있으면 생성된 파일의 키를 기존 파일에 옮겨 적고, 나머지 키는 두세요.",
        "- Hermes 공유 설정: 생성된 YAML의 항목을 기존 `config.yaml`에 손으로 옮기거나, 키마다 `hermes config set <키> <값>`을 실행합니다.",
        "- 안내 문서: 복사하지 않습니다. 읽고 그 안의 절차를 따르세요.",
        "",
        "## 설치 후 확인",
        "",
        "설치한 에이전트에 해당하는 명령만 실행하면 됩니다.",
        "",
        "```",
        "hermes config check",
        "omo doctor --models",
        smoke,
        "```",
        "",
        "- `hermes config check`: Hermes가 설정 파일을 오류 없이 읽는지 확인합니다.",
        "- `omo doctor --models`: OmO Native에 두 모델이 등록되어 있는지 확인합니다.",
        "- 마지막 줄: OpenCode가 작업 에이전트와 사내 모델로 실제 응답을 받는지 확인합니다. `OK`가 돌아오면 정상입니다.",
        "",
        "## %s" % _NEEDS_CHECK,
        "",
    ]
    if checks:
        lines += [
            "아래 항목은 공개 문서만으로 확정하지 못했습니다. 사내 환경에서 실제로 동작하는지 확인하세요.",
            "항목마다 해당하는 파일을 바로 아래에 적었습니다.",
            "",
        ]
        lines += checks
    else:
        lines.append("확인할 항목이 없습니다.")
    lines += [
        "",
        "## 되돌리기",
        "",
        "```",
        "python -m llmmanager restore",
        "```",
        "",
        "- 가장 최근 백업으로 되돌립니다. 설치가 새로 만든 파일은 지웁니다.",
        "- 백업 목록은 `python -m llmmanager restore --list`, 특정 백업은 `python -m llmmanager restore --backup NAME`으로 고릅니다.",
        "",
    ]
    return Artifact(agent=AGENT_DOCS, relpath=RELPATH, content="\n".join(lines), kind=KIND_DOC)
