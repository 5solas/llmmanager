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
from llmmanager.invocation import TOOL_DIR, invocation_text
from llmmanager.site import ALIAS_STRONG, DEFAULT_SITE_PATH, SITE_ENV, Site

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


def _before_use(site: Site) -> list[str]:
    """The step that makes the llmmanager invocation and the site file usable from a project folder."""
    llmm = invocation_text(site)
    return [
        "## 에이전트를 쓰기 전에: 프로젝트 폴더에서 실행되게 하기",
        "",
        "에이전트는 프로젝트 폴더 안에서 `%s ...`를 실행합니다." % llmm,
        "이 호출 문자열은 uv와 도구 폴더(llmmanager 저장소를 받은 최상위 폴더, `pyproject.toml`이 있는 곳)를 절대 경로로 부르므로 어느 폴더에서도 동작합니다.",
        "llmmanager는 항상 이 폴더의 uv 가상환경(`.venv`)에서 실행됩니다.",
        "",
        "- uv가 설치되어 있고 버전이 `pyproject.toml`의 `required-version`(0.9 이상) 이상인지 `uv --version`으로 확인합니다.",
        "- 도구 폴더에서 아래 명령을 한 번 실행해 가상환경을 만들어 둡니다. Python 3.14는 `.python-version`을 보고 uv가 고릅니다.",
        "",
        "```",
        "uv sync --frozen",
        "```",
        "",
        "- `--frozen`은 `uv.lock`을 그대로 씁니다. `--no-editable`은 쓰지 마세요. 복사 설치가 되면 도구 폴더와 사이트 파일을 찾지 못합니다.",
        "- uv가 위 호출 문자열의 경로에 있어야 합니다. 다른 곳에 있으면 사이트 파일의 `uv_path`에 uv의 전체 경로를 적고 `render`를 다시 실행합니다. "
        "경로에 공백이 있으면 큰따옴표로 감싸 실행되지만, OpenCode의 `!` 줄이 PowerShell로 실행되는 환경에서는 `/llmm-verify`가 실패할 수 있습니다. "
        "그때는 공백이 없는 경로에 uv를 두고 `uv_path`를 그 경로로 바꿉니다.",
        "- 인터넷이 막힌 사내에서는 3.14가 미리 설치되어 있어야 합니다. 없으면 uv가 내려받으려다 실패하므로 `UV_PYTHON_DOWNLOADS=never`를 설정해 "
        "원인을 바로 보고, 3.14나 uv 관리 Python을 함께 가져갑니다. 3.14가 있으면 `uv python pin 3.14`로 고정할 수도 있습니다.",
        "- 의존성 패키지(httpx, starlette, uvicorn)와 setuptools는 오프라인 설치용으로 미리 가져갑니다. 기본 방법은 uv 캐시입니다. "
        "사내와 같은 OS·아키텍처의 인터넷 되는 PC에서 `UV_CACHE_DIR`을 정해 `uv sync --frozen`으로 캐시를 채우고, "
        "그 폴더를 가져가 같은 `UV_CACHE_DIR`로 지정한 뒤 `uv sync --frozen --offline`을 실행합니다. [%s]"
        % _NEEDS_CHECK,
        "- 실험적 방법([%s]): `uv run --frozen python scripts/make-offline-bundle.py --out bundle`로 두 플랫폼 휠 묶음을 만들어 "
        "`--find-links`로 쓰는 방법입니다. `--frozen`은 잠금 파일의 레지스트리 주소를 쓰므로 `--find-links`가 무시될 수 있어 확인 전에는 의존하지 마세요. "
        "자세한 절차는 `docs/usage-ko.md`의 오프라인 설치를 보세요." % _NEEDS_CHECK,
        "",
        "### 확인과 사이트 파일 위치",
        "",
        "프로젝트 폴더에서 `%s --version`이 버전을 출력하면 준비된 것입니다." % llmm,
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


def _upgrade(site: Site) -> list[str]:
    llmm = invocation_text(site)
    return [
        "## 업그레이드",
        "",
        "새 버전을 받은 뒤에는 도구 폴더에서 아래 순서로 실행합니다.",
        "",
        "```",
        "git pull",
        "uv sync --frozen",
        "%s render" % llmm,
        "%s install" % llmm,
        "```",
        "",
        "- 생성 형식이나 호출 문자열이 바뀌면 사이트 지문이 달라지므로, `render`와 `install`을 다시 하지 않으면 `run`의 `preflight`가 멈춥니다.",
        "- 번역 프록시를 쓰고 있으면 `install` 뒤에 프록시를 다시 시작합니다.",
        "",
    ]


def _proxy_section(site: Site) -> list[str]:
    """The translation proxy guide; only written when the site enables it."""
    llmm = invocation_text(site)
    translation = site.translation
    host, port = translation["listen_host"], translation["listen_port"]
    lines = [
        "## 번역 프록시",
        "",
        "한국어로 입력한 대화형 요청을 영어로 번역해 모델에 보내고, 답이 영어면 한국어로 바로잡는 프록시입니다. "
        "생성된 OpenCode·Hermes·OmO 설정은 `%s:%s`의 프록시를 가리킵니다. 대화형 에이전트를 쓰기 전에 프록시를 띄워야 합니다."
        % (host, port),
        "하네스 경로(`run`, `plan`, 전략 명령)는 프록시를 쓰지 않고 영어로 동작합니다.",
        "",
        "### 띄우기와 확인",
        "",
        "```",
        "%s proxy --check" % llmm,
        "%s proxy" % llmm,
        "```",
        "",
        "- 첫 줄은 서버를 띄우지 않고 설정, upstream `/models`, 번역기 호출을 한 번 확인합니다. 먼저 실행하세요.",
        "- 둘째 줄은 전경에서 계속 돕니다. Ctrl+C로 끝납니다. 번역 실패와 상위 오류는 터미널에 한 줄씩 경고로 나옵니다.",
        "- 떠 있는 프록시 상태만 보려면 `%s proxy --health`를 실행합니다." % llmm,
        "- 프록시가 꺼져 있으면 대화형 에이전트의 요청이 연결 오류로 끝납니다. "
        "OpenCode는 기존 `corp` 프로바이더(직접 주소)가 그대로 있으므로 `/model`로 직접 strong 모델을 골라 쓸 수 있습니다.",
        "- `HTTP_PROXY`/`HTTPS_PROXY`가 설정된 환경에서는 에이전트를 띄우는 환경에 `NO_PROXY=127.0.0.1,localhost`를 "
        "설정하세요. 그러지 않으면 프록시로 가는 요청이 사내 HTTP 프록시로 새어 연결 오류가 납니다.",
        "- 계속 띄워 두는 방법은 아래 예시를 참고하세요. 별도 터미널에서 띄워 두는 방법이 가장 단순합니다. [%s]"
        % _NEEDS_CHECK,
        "",
        "Linux systemd 사용자 단위 예시(`~/.config/systemd/user/llmm-proxy.service`):",
        "",
        "```",
        "[Service]",
        "ExecStart=%s proxy" % llmm,
        "Restart=on-failure",
        "[Install]",
        "WantedBy=default.target",
        "```",
        "",
        "`ExecStart`의 uv는 절대 경로여야 합니다. PATH 탐색이 실패해 호출 문자열이 맨 `uv`로 적혀 있다면 `site.json`의 `uv_path`를 설정하고 `render`를 다시 실행하세요.",
        "",
        "`systemctl --user enable --now llmm-proxy`로 켭니다.",
        "Windows 작업 스케줄러에서는 로그온 때 `%s proxy`를 실행하는 작업을 만듭니다." % llmm,
        "",
        "### 사이트나 포트를 바꾼 뒤",
        "",
        "프록시는 시작할 때 `site.json`을 한 번만 읽습니다. 사이트 파일을 고친 뒤에는 아래 순서로 합니다. 포트를 바꿀 때도 같습니다.",
        "",
        "```",
        "%s render" % llmm,
        "%s install" % llmm,
        "(프록시 재시작)",
        "```",
        "",
        "여러 사용자가 쓰는 호스트에서는 사용자마다 다른 포트(`translation.listen_port`)를 고릅니다. "
        "같은 포트에 다른 사용자의 프록시가 떠 있으면 시작이 거부되고 그 사용자 이름이 출력됩니다.",
        "",
        "### 끄는 법",
        "",
        '`site.json`의 `translation.enabled`를 `false`로 바꾸고(`"enabled": false`) `render` → `install`을 실행합니다. 프록시도 종료합니다. '
        "이 절은 꺼진 상태에서는 만들어지지 않습니다.",
        "",
        "### 영어로 답을 받고 싶을 때",
        "",
        "메시지 맨 앞에 `!en `(끝의 공백 포함)을 붙이면 입력 번역은 그대로 하고, 그 턴의 한국어 답변 강제만 끕니다(영어 답 허용). "
        "입력창이 `!`로 시작하는 입력을 먼저 가로채지 않는지 사내에서 확인하세요. [%s]" % _NEEDS_CHECK,
        "",
        "입력 번역이 실패하면 원문이 그대로 전달됩니다. 이를 답변 맨 앞에 `[번역 실패: 원문 전달]`로 표시하려면 "
        "`translation.answer.failure_notice`를 `true`로 켭니다(기본 꺼짐). 터미널 경고는 이 값과 무관하게 항상 나옵니다.",
        "",
        "### 사내에서 확인할 것",
        "",
        "- 긴 한국어 답변의 교정(재작성)이 `translation.answer.timeout_s`(교정 전체 마감 시간)에 걸려 잘리면 이 값을 늘립니다. [%s]"
        % _NEEDS_CHECK,
        "- 에이전트가 도구 출력과 한국어 파일 내용을 한 텍스트 조각에 담아 보내면 그 파일 내용이 번역될 수 있습니다. "
        "각 에이전트의 메시지 모양을 프록시 로그로 확인하세요. [%s]" % _NEEDS_CHECK,
        "",
        "### 캐시",
        "",
        "번역 캐시는 원문과 번역문을 **평문으로** 저장합니다(상태 폴더의 프록시 캐시 파일). 민감한 내용이 들어갈 수 있으니 파일 권한에 유의하세요. "
        "잘못된 번역이 박혔을 때는 `proxy cache`로 지웁니다. 프록시가 떠 있어도 동작합니다.",
        "",
        "```",
        "%s proxy cache --stats" % llmm,
        '%s proxy cache --show "원문 또는 sha 앞자리"' % llmm,
        '%s proxy cache --forget "원문 또는 sha 앞자리"' % llmm,
        "%s proxy cache --clear" % llmm,
        "```",
        "",
        "### opencode-translate와 함께 쓰지 않기",
        "",
        "OpenCode의 opencode-translate 플러그인을 함께 켜면 같은 입력이 두 번 번역됩니다. 프록시를 쓰는 동안은 끄세요.",
        "",
        "### Hermes 예약 실행(`hermes cron`)",
        "",
    ]
    if translation["hermes_cron"] == "proxy":
        lines += [
            '이 사이트는 `translation.hermes_cron`이 `"proxy"`입니다. 예약 실행의 에이전트 턴도 프록시를 지나므로 **프록시가 항상 떠 있어야 합니다.** '
            "서비스로 등록하는 것을 권장합니다.",
            "",
            "- Linux: 위의 systemd 사용자 단위로 등록합니다. 로그아웃 뒤에도 돌려야 하면 `loginctl enable-linger <사용자>`를 한 번 실행합니다.",
            "- Windows: 작업 스케줄러에 로그온 때 `%s proxy`를 실행하는 작업을 등록합니다." % llmm,
            "- 예약 실행의 첫 단계가 프록시를 확인합니다: `%s proxy --health` (응답이 있고 지문이 사이트와 같으면 종료 코드 0)."
            % llmm,
            "- Hermes가 `127.0.0.1` 프록시를 로컬 엔드포인트로 분류하는지, 64K 컨텍스트 검사를 하는지는 사내에서 확인하세요. [%s]"
            % _NEEDS_CHECK,
        ]
    else:
        lines += [
            '이 사이트는 `translation.hermes_cron`이 `"direct"`입니다. 예약 실행은 프록시를 쓰지 않고 직접 주소 프로바이더로 영어로 동작하도록 '
            "cron 작업의 모델·프로바이더를 덮어씁니다.",
            "",
            "- 덮어쓰기가 사내 Hermes에서 동작하는지 확인하세요. [%s]" % _NEEDS_CHECK,
            '- 덮어쓰기가 안 되면 `translation.hermes_cron`을 `"proxy"`로 바꾸고 `render` → `install`을 한 뒤, 프록시를 서비스로 상주시킵니다.',
        ]
    lines.append("")
    return lines


# Ruling R1: the one command that may hold the old module form. It is for the case where the uv environment cannot be
# made, so it runs from the checkout folder with whatever Python 3.14 is on PATH, and needs LLMM_ALLOW_NO_VENV=1.
ROLLBACK_NO_VENV_COMMAND = "python -m llmmanager restore"


def _rollback(site: Site) -> list[str]:
    llmm = invocation_text(site)
    return [
        "## 되돌리기",
        "",
        "```",
        "%s restore" % llmm,
        "```",
        "",
        "- 가장 최근 설치 백업으로 되돌립니다. 설치가 새로 만든 파일은 지웁니다.",
        "- 되돌리기 전에 현재 파일을 `pre-restore` 백업으로 먼저 저장합니다. "
        "되돌리기 자체를 취소하려면 출력된 그 백업 이름을 `--backup`에 넘깁니다.",
        "- 백업 목록은 `%s restore --list`, 특정 백업은 `%s restore --backup NAME`으로 고릅니다." % (llmm, llmm),
        "",
        "### uv 가상환경을 쓸 수 없을 때",
        "",
        "uv가 없거나, 가상환경이 깨졌거나, 오프라인 동기화가 실패해도 에이전트 설정은 되돌릴 수 있어야 합니다. "
        "환경 변수 `LLMM_ALLOW_NO_VENV=1`을 설정하면 `restore`가 가상환경 밖에서도 돕니다. "
        "이 변수는 `restore`와 `--version`에만 통하고, 다른 명령은 그대로 거부됩니다. 값은 정확히 `1`이어야 합니다.",
        "",
        "bash:",
        "",
        "```",
        "export LLMM_ALLOW_NO_VENV=1",
        "```",
        "",
        "PowerShell:",
        "",
        "```",
        '$env:LLMM_ALLOW_NO_VENV = "1"',
        "```",
        "",
        "그다음 도구 폴더(`%s`)에서 Python 3.14 인터프리터로 실행합니다. 아래 명령의 `python`은 그 인터프리터 이름입니다(Linux에서는 보통 `python3`)."
        % TOOL_DIR.as_posix(),
        "",
        "```",
        ROLLBACK_NO_VENV_COMMAND,
        "```",
        "",
    ]


def build(site: Site, artifacts: Sequence[Artifact]) -> Artifact:
    """The INSTALL.md artifact describing ``artifacts``: where each goes, how to install, check and restore."""
    smoke = 'opencode run --agent %s --model %s "Reply with the single word OK."' % (
        AGENT_WORKER,
        site.opencode_model_ref(site.role_model("execute")),
    )
    llmm = invocation_text(site)
    checks = _site_checks(artifacts)
    proxy_smoke: list[str] = []
    proxy_notes: list[str] = []
    if site.translation_enabled():
        provider, _, alias = site.agent_endpoint(ALIAS_STRONG, "interactive")
        proxy_smoke = [
            'opencode run --agent build --model %s/%s "안녕하세요. 한 문장으로 인사해 주세요."' % (provider, alias)
        ]
        proxy_notes = [
            '- 프록시 줄: 프록시를 띄운 뒤(아래 "번역 프록시") 한국어 한 문장을 프록시 모델(`%s/%s`)로 보냅니다. '
            "한국어 답이 돌아오면 정상입니다." % (provider, alias)
        ]
    lines: list[str] = [
        "<!-- %s -->" % site.fingerprint_line(),
        "# llmmanager 설치 안내",
        "",
        "이 폴더의 파일은 `%s render`가 사이트 파일을 읽어 만든 것입니다." % llmm,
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
        "%s install --dry-run" % llmm,
        "%s install" % llmm,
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
    lines += _before_use(site)
    lines += [""]
    lines += _upgrade(site)
    lines += [
        "## 설치 후 확인",
        "",
        "설치한 에이전트에 해당하는 명령만 실행하면 됩니다.",
        "",
        "```",
        "hermes config check",
        "omo doctor --models",
        smoke,
        *proxy_smoke,
        "```",
        "",
        "- `hermes config check`: Hermes가 설정 파일을 오류 없이 읽는지 확인합니다.",
        "- `omo doctor --models`: OmO Native에 두 모델이 등록되어 있는지 확인합니다. "
        "이 도구는 OmO Native의 모델 등록 파일을 쓰지 않으므로, 먼저 `omo setup`으로 두 모델을 등록해야 합니다. "
        "방법은 `omo/SETUP.md`에 있습니다.",
        "- OpenCode 줄: OpenCode가 작업 에이전트와 사내 모델로 실제 응답을 받는지 확인합니다. `OK`가 돌아오면 정상입니다.",
        *proxy_notes,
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
    ]
    if site.translation_enabled():
        lines += _proxy_section(site)
    lines += _rollback(site)
    return Artifact(agent=AGENT_DOCS, relpath=RELPATH, content="\n".join(lines), kind=KIND_DOC)
