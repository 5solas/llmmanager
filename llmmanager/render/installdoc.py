"""INSTALL.md: the Korean guide written next to the generated files."""

from __future__ import annotations

from collections.abc import Sequence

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
from llmmanager.site import DEFAULT_SITE_PATH, SITE_ENV, Site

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


def _to_check(artifact: Artifact) -> list[HermesSetting]:
    """Hermes settings to check on site: an unconfirmed key name, or a note (an empty note means verified)."""
    if artifact.kind != KIND_HERMES_SET:
        return []
    return [setting for setting in artifact.managed or [] if not setting.verified or setting.note.strip()]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _table(artifacts: Sequence[Artifact]) -> list[str]:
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


def _site_checks(artifacts: Sequence[Artifact]) -> list[str]:
    """One list item per distinct note, each followed by the files (and Hermes keys) it applies to."""
    # note -> file -> the Hermes keys the note is about (none when it is about the whole file)
    notes: dict[str, dict[str, list[str]]] = {}
    for artifact in artifacts:
        note = _one_line(artifact.note)
        if note:
            notes.setdefault(note, {}).setdefault(artifact.relpath, [])
        for setting in _to_check(artifact):
            note = _one_line(setting.note) or _UNVERIFIED_KEY
            notes.setdefault(note, {}).setdefault(artifact.relpath, []).append(setting.key)
    lines: list[str] = []
    for note, files in notes.items():
        lines.append("- %s" % note)
        for relpath, keys in files.items():
            where = "`%s`" % relpath
            if keys:
                where += "의 키 " + ", ".join("`%s`" % key for key in keys)
            lines.append("  - %s" % where)
    return lines


def _before_use() -> list[str]:
    """The step that makes ``python -m llmmanager`` and the site file usable from a project folder."""
    return [
        "## 에이전트를 쓰기 전에: 프로젝트 폴더에서 실행되게 하기",
        "",
        "에이전트는 프로젝트 폴더 안에서 `python -m llmmanager ...`를 실행합니다.",
        "그래서 도구 폴더(llmmanager 저장소를 받은 최상위 폴더, `pyproject.toml`이 있는 곳) 밖에서도 이 명령이 동작해야 합니다.",
        "아래 두 방법 중 하나를 한 번 해 둡니다.",
        "",
        "### 권장: 도구 폴더에서 설치",
        "",
        "```",
        "pip install -e .",
        "```",
        "",
        "- `setuptools`가 필요합니다. 인터넷이나 사내 패키지 저장소에 연결되지 않으면 pip이 `setuptools`를 받지 못해 실패할 수 있습니다. 그러면 아래 대안을 씁니다.",
        "- `-e`를 빼지 않습니다. 빼면 패키지가 다른 곳에 복사되어 도구 폴더의 `%s`을 찾지 못합니다."
        % DEFAULT_SITE_PATH,
        "",
        "### 대안: PYTHONPATH를 영구히 설정",
        "",
        "환경 변수 `PYTHONPATH`에 도구 폴더의 절대 경로를 넣습니다. 아래 경로는 예시이니 실제 경로로 바꿉니다.",
        "",
        "Windows:",
        "",
        "```",
        'setx PYTHONPATH "C:\\work\\llmmanager"',
        "```",
        "",
        "Linux: `~/.bashrc` 같은 셸 프로필 파일에 아래 한 줄을 추가합니다.",
        "",
        "```",
        'export PYTHONPATH="/home/me/llmmanager"',
        "```",
        "",
        "- 새로 연 터미널부터 적용됩니다. 실행 중인 에이전트와 Hermes 게이트웨이는 새 터미널에서 다시 시작합니다.",
        "- `PYTHONPATH`에 이미 다른 값이 있으면 그 값을 지우지 말고 뒤에 덧붙입니다(Windows는 `;`, Linux는 `:`로 구분).",
        "",
        "### 확인과 사이트 파일 위치",
        "",
        "프로젝트 폴더에서 `python -m llmmanager --version`이 버전을 출력하면 준비된 것입니다.",
        "",
        "사이트 파일은 아래 순서로 찾고, 처음 해당하는 것을 씁니다.",
        "",
        "1. `--site F`를 주면 그 파일",
        "2. 현재 폴더의 `%s`" % DEFAULT_SITE_PATH,
        "3. 환경 변수 `%s`에 적은 파일" % SITE_ENV,
        "4. 도구 폴더(llmmanager 패키지가 있는 폴더)의 `%s`" % DEFAULT_SITE_PATH,
        "",
        "사이트 파일을 도구 폴더에 두었다면 위 두 방법 모두 4번으로 찾으므로 더 할 일이 없습니다.",
        "다른 곳에 두었다면 `%s`에 그 파일의 절대 경로를 넣습니다." % SITE_ENV,
    ]


def build(site: Site, artifacts: Sequence[Artifact]) -> Artifact:
    """The INSTALL.md artifact describing ``artifacts``: where each goes, how to install, check and restore."""
    smoke = 'opencode run --agent %s --model %s "Reply with the single word OK."' % (
        AGENT_WORKER,
        site.opencode_model_ref(site.role_model("execute")),
    )
    checks = _site_checks(artifacts)
    lines: list[str] = [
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
    ]
    lines += _before_use()
    lines += [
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
        "- `omo doctor --models`: OmO Native에 두 모델이 등록되어 있는지 확인합니다. "
        "이 도구는 OmO Native의 모델 등록 파일을 쓰지 않으므로, 먼저 `omo setup`으로 두 모델을 등록해야 합니다. "
        "방법은 `omo/SETUP.md`에 있습니다.",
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
        "- 가장 최근 설치 백업으로 되돌립니다. 설치가 새로 만든 파일은 지웁니다.",
        "- 되돌리기 전에 현재 파일을 `pre-restore` 백업으로 먼저 저장합니다. "
        "되돌리기 자체를 취소하려면 출력된 그 백업 이름을 `--backup`에 넘깁니다.",
        "- 백업 목록은 `python -m llmmanager restore --list`, 특정 백업은 `python -m llmmanager restore --backup NAME`으로 고릅니다.",
        "",
    ]
    return Artifact(agent=AGENT_DOCS, relpath=RELPATH, content="\n".join(lines), kind=KIND_DOC)
