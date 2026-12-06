<!-- llmmanager-fingerprint: <FP> -->
# llmmanager 설치 안내

이 폴더의 파일은 `<LLMM> render`가 사이트 파일을 읽어 만든 것입니다.
`render`는 이 폴더에만 씁니다. 홈 폴더의 실제 설정은 아래 설치를 해야 바뀝니다.
사이트 파일을 고쳤다면 `render`를 다시 실행한 뒤 설치하세요.

## 파일과 설치 위치

| 파일 | 설치 위치 | 처리 방식 | 확인 상태 |
|---|---|---|---|
| `opencode/opencode.jsonc` | `~/.config/opencode/opencode.jsonc` | 공유 JSON 파일: 관리하는 키만 병합 | 사내 확인 필요 |
| `opencode/llmm-protocol.md` | `~/.config/opencode/llmm-protocol.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/agents/llmm-worker.md` | `~/.config/opencode/agents/llmm-worker.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/agents/llmm-reviewer.md` | `~/.config/opencode/agents/llmm-reviewer.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/agents/llmm-planner.md` | `~/.config/opencode/agents/llmm-planner.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/commands/llmm-spec.md` | `~/.config/opencode/commands/llmm-spec.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/commands/llmm-split.md` | `~/.config/opencode/commands/llmm-split.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `opencode/commands/llmm-verify.md` | `~/.config/opencode/commands/llmm-verify.md` | 전용 파일: 통째로 교체 | 사내 확인 필요 |
| `opencode/commands/llmm-review.md` | `~/.config/opencode/commands/llmm-review.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `hermes/config.yaml` | `~/.hermes/config.yaml` | Hermes 공유 설정: `hermes config set`으로 키마다 적용 | 사내 확인 필요 |
| `hermes/skills/llmmanager-run/SKILL.md` | `~/.hermes/skills/llmmanager/llmmanager-run/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `hermes/cron-examples.md` | - | 안내 문서: 설치하지 않음 | 사내 확인 필요 |
| `hermes/SOUL-addendum.md` | - | 안내 문서: 설치하지 않음 | 문서로 확인됨 |
| `hermes/NOTES.md` | - | 안내 문서: 설치하지 않음 | 사내 확인 필요 |
| `omo/omo.jsonc` | `~/.omo/omo.jsonc` | 공유 JSON 파일: 관리하는 키만 병합 | 사내 확인 필요 |
| `omo/SETUP.md` | - | 안내 문서: 설치하지 않음 | 문서로 확인됨 |
| `skills/llmm-draft/SKILL.md` | `~/.agents/skills/llmm-draft/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-stepwise/SKILL.md` | `~/.agents/skills/llmm-stepwise/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-split/SKILL.md` | `~/.agents/skills/llmm-split/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-debug/SKILL.md` | `~/.agents/skills/llmm-debug/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-verify-before-done/SKILL.md` | `~/.agents/skills/llmm-verify-before-done/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-compete/SKILL.md` | `~/.agents/skills/llmm-compete/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-refine/SKILL.md` | `~/.agents/skills/llmm-refine/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-vote/SKILL.md` | `~/.agents/skills/llmm-vote/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `skills/llmm-panel-review/SKILL.md` | `~/.agents/skills/llmm-panel-review/SKILL.md` | 전용 파일: 통째로 교체 | 문서로 확인됨 |
| `templates/AGENTS.md` | - | 안내 문서: 설치하지 않음 | 문서로 확인됨 |

## 권장 방법: install 명령

```
<LLMM> install --dry-run
<LLMM> install
```

- 첫 줄은 아무것도 쓰지 않고, 바뀔 파일과 키만 보여 줍니다. 내용을 확인한 뒤 둘째 줄을 실행하세요.
- `install`은 건드리는 파일을 먼저 백업합니다. 기존 설정이 있어도 되고, 여러 번 실행해도 결과가 같습니다.
- 공유 파일에서는 이 도구가 관리하는 키만 바꾸고, 사용자가 넣은 나머지 키는 그대로 둡니다.
- 일부만 설치하려면 `--only opencode,hermes,omo,skills`에서 필요한 것만 쉼표로 이어 적습니다.
- 설치되어 있지 않은 에이전트는 건너뜁니다.

## 수동 방법

`install`을 쓸 수 없을 때만 사용합니다. 먼저 기존 파일을 직접 백업하고, 위 표의 처리 방식에 따라 옮깁니다.

- 전용 파일: 표의 설치 위치에 그대로 복사합니다. 같은 이름의 파일이 있으면 덮어씁니다.
- 공유 JSON 파일: 설치 위치에 파일이 없으면 그대로 복사합니다. 있으면 생성된 파일의 키를 기존 파일에 옮겨 적고, 나머지 키는 두세요.
- Hermes 공유 설정: 생성된 YAML의 항목을 기존 `config.yaml`에 손으로 옮기거나, 키마다 `hermes config set <키> <값>`을 실행합니다.
- 안내 문서: 복사하지 않습니다. 읽고 그 안의 절차를 따르세요.

## 에이전트를 쓰기 전에: 프로젝트 폴더에서 실행되게 하기

에이전트는 프로젝트 폴더 안에서 `<LLMM> ...`를 실행합니다.
이 호출 문자열은 uv와 도구 폴더(llmmanager 저장소를 받은 최상위 폴더, `pyproject.toml`이 있는 곳)를 절대 경로로 부르므로 어느 폴더에서도 동작합니다.
llmmanager는 항상 이 폴더의 uv 가상환경(`.venv`)에서 실행됩니다.

- uv가 설치되어 있고 버전이 `pyproject.toml`의 `required-version`(0.9 이상) 이상인지 `uv --version`으로 확인합니다.
- 도구 폴더에서 아래 명령을 한 번 실행해 가상환경을 만들어 둡니다. Python 3.14는 `.python-version`을 보고 uv가 고릅니다.

```
uv sync --frozen
```

- `--frozen`은 `uv.lock`을 그대로 씁니다. `--no-editable`은 쓰지 마세요. 복사 설치가 되면 도구 폴더와 사이트 파일을 찾지 못합니다.
- uv가 위 호출 문자열의 경로에 있어야 합니다. 다른 곳에 있으면 사이트 파일의 `uv_path`에 uv의 전체 경로를 적고 `render`를 다시 실행합니다. 경로에 공백이 있으면 큰따옴표로 감싸 실행되지만, OpenCode의 `!` 줄이 PowerShell로 실행되는 환경에서는 `/llmm-verify`가 실패할 수 있습니다. 그때는 공백이 없는 경로에 uv를 두고 `uv_path`를 그 경로로 바꿉니다.
- 인터넷이 막힌 사내에서는 3.14가 미리 설치되어 있어야 합니다. 없으면 uv가 내려받으려다 실패하므로 `UV_PYTHON_DOWNLOADS=never`를 설정해 원인을 바로 보고, 3.14나 uv 관리 Python을 함께 가져갑니다. 3.14가 있으면 `uv python pin 3.14`로 고정할 수도 있습니다.
- 의존성 패키지(httpx, starlette, uvicorn)와 setuptools는 오프라인 설치용으로 미리 가져갑니다. 기본 방법은 uv 캐시입니다. 사내와 같은 OS·아키텍처의 인터넷 되는 PC에서 `UV_CACHE_DIR`을 정해 `uv sync --frozen`으로 캐시를 채우고, 그 폴더를 가져가 같은 `UV_CACHE_DIR`로 지정한 뒤 `uv sync --frozen --offline`을 실행합니다. [사내 확인 필요]
- 실험적 방법([사내 확인 필요]): `uv run --frozen python scripts/make-offline-bundle.py --out bundle`로 두 플랫폼 휠 묶음을 만들어 `--find-links`로 쓰는 방법입니다. `--frozen`은 잠금 파일의 레지스트리 주소를 쓰므로 `--find-links`가 무시될 수 있어 확인 전에는 의존하지 마세요. 자세한 절차는 `docs/usage-ko.md`의 오프라인 설치를 보세요.

### 확인과 사이트 파일 위치

프로젝트 폴더에서 `<LLMM> --version`이 버전을 출력하면 준비된 것입니다.

사이트 파일은 아래 순서로 찾고, 처음 해당하는 것을 씁니다.

1. `--site F`를 주면 그 파일
2. 현재 폴더의 `site.json`
3. 환경 변수 `LLMMANAGER_SITE`에 적은 파일
4. 도구 폴더(llmmanager 패키지가 있는 폴더)의 `site.json`

사이트 파일을 도구 폴더에 두었다면 위 두 방법 모두 4번으로 찾으므로 더 할 일이 없습니다.
다른 곳에 두었다면 `LLMMANAGER_SITE`에 그 파일의 절대 경로를 넣습니다.

## 업그레이드

새 버전을 받은 뒤에는 도구 폴더에서 아래 순서로 실행합니다.

```
git pull
uv sync --frozen
<LLMM> render
<LLMM> install
```

- 생성 형식이나 호출 문자열이 바뀌면 사이트 지문이 달라지므로, `render`와 `install`을 다시 하지 않으면 `run`의 `preflight`가 멈춥니다.
- 번역 프록시를 쓰고 있으면 `install` 뒤에 프록시를 다시 시작합니다.

## 설치 후 확인

설치한 에이전트에 해당하는 명령만 실행하면 됩니다.

```
hermes config check
omo doctor --models
opencode run --agent llmm-worker --model corp/strong "Reply with the single word OK."
```

- `hermes config check`: Hermes가 설정 파일을 오류 없이 읽는지 확인합니다.
- `omo doctor --models`: OmO Native에 두 모델이 등록되어 있는지 확인합니다. 이 도구는 OmO Native의 모델 등록 파일을 쓰지 않으므로, 먼저 `omo setup`으로 두 모델을 등록해야 합니다. 방법은 `omo/SETUP.md`에 있습니다.
- OpenCode 줄: OpenCode가 작업 에이전트와 사내 모델로 실제 응답을 받는지 확인합니다. `OK`가 돌아오면 정상입니다.

## 사내 확인 필요

아래 항목은 공개 문서만으로 확정하지 못했습니다. 사내 환경에서 실제로 동작하는지 확인하세요.
항목마다 해당하는 파일을 바로 아래에 적었습니다.

- instructions 경로의 ~ 가 홈 폴더로 풀리는지 문서에 없다. 풀리지 않으면 절대 경로로 바꾼다.
  - `opencode/opencode.jsonc`
- 검사가 실패해 `<LLMM> verify`가 0이 아닌 코드로 끝날 때도 그 출력이 프롬프트에 들어가는지는 문서에 없다.
  - `opencode/commands/llmm-verify.md`
- api_key는 쓰지 않습니다. 키는 환경 변수 CORP_LLM_API_KEY에서 와야 합니다. Hermes가 읽지 못하면 해당 auxiliary.<작업>.api_key를 직접 설정하세요.
  - `hermes/config.yaml`의 키 `auxiliary.vision.base_url`, `auxiliary.web_extract.base_url`, `auxiliary.session_search.base_url`, `auxiliary.title_generation.base_url`, `auxiliary.compression.base_url`
- 키 이름을 문서 요약으로만 확인했습니다. `hermes config check`로 확인하세요.
  - `hermes/config.yaml`의 키 `delegation.model`, `delegation.base_url`, `delegation.max_iterations`, `delegation.max_concurrent_children`
- `hermes config set`으로 목록 값을 넣을 수 있는지 확인하지 못했습니다. 거부되면 config.yaml에 직접 추가하세요.
  - `hermes/config.yaml`의 키 `skills.external_dirs`
- `hermes -z` 형식은 CLI 문서에서 읽었지만 다시 확인하지 못했고, 지시문에 적힌 스킬을 불러오는지도 확인하지 못했습니다. 사내에서 한 번 실행해 확인하세요.
  - `hermes/cron-examples.md`
- 타임아웃 키 이름과 도구 묶음 이름은 문서로 확인하지 못해 생성하지 않습니다. 조정하려면 이 문서를 보고 사내에서 직접 확인하세요.
  - `hermes/NOTES.md`
- 모델 참조(`corp/gemma-4-26b`, `corp/nemotron-3.5-super-vl`)는 `omo setup`으로 등록된 이름과 같아야 합니다. `omo doctor --models`로 확인하고, 다르면 사이트 파일의 `omo.refs`를 고칩니다. `model_profile`은 최상위 키로 넣었습니다. 문서에는 최상위 키로 나오지만 스키마에서 직접 확인하지 못했으니, 이 위치로 적용되는지 `omo doctor --models`로 확인합니다. `omo setup`은 같은 값을 `[native]` 아래에 쓴다고 문서에 적혀 있으니, 적용되지 않으면 그쪽을 확인합니다. `reasoning` 값 "high"는 문서의 범위(off~max) 안의 값으로 넣었고 스키마의 허용 목록은 확인하지 못했습니다. 기존 `omo.jsonc`의 에이전트·카테고리 항목에 예전에 넣은 `model` 키가 설치 후에도 남아 있으면 직접 지웁니다. `model`과 `models`가 함께 있을 때 어느 쪽이 쓰이는지 문서에 없습니다.
  - `omo/omo.jsonc`

## 되돌리기

```
<LLMM> restore
```

- 가장 최근 설치 백업으로 되돌립니다. 설치가 새로 만든 파일은 지웁니다.
- 되돌리기 전에 현재 파일을 `pre-restore` 백업으로 먼저 저장합니다. 되돌리기 자체를 취소하려면 출력된 그 백업 이름을 `--backup`에 넘깁니다.
- 백업 목록은 `<LLMM> restore --list`, 특정 백업은 `<LLMM> restore --backup NAME`으로 고릅니다.

### uv 가상환경을 쓸 수 없을 때

uv가 없거나, 가상환경이 깨졌거나, 오프라인 동기화가 실패해도 에이전트 설정은 되돌릴 수 있어야 합니다. 환경 변수 `LLMM_ALLOW_NO_VENV=1`을 설정하면 `restore`가 가상환경 밖에서도 돕니다. 이 변수는 `restore`와 `--version`에만 통하고, 다른 명령은 그대로 거부됩니다. 값은 정확히 `1`이어야 합니다.

bash:

```
export LLMM_ALLOW_NO_VENV=1
```

PowerShell:

```
$env:LLMM_ALLOW_NO_VENV = "1"
```

그다음 도구 폴더(`D:/work/llmmanager/.claude/worktrees/ko-input-translation`)에서 Python 3.14 인터프리터로 실행합니다. 아래 명령의 `python`은 그 인터프리터 이름입니다(Linux에서는 보통 `python3`).

```
python -m llmmanager restore
```
