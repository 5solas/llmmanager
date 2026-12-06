# llmmanager 사용 안내

이 문서는 `llmmanager`를 사내 PC나 서버에 처음 설치하고, 일상 업무와 야간 자동 실행에 쓰는 절차를 순서대로 정리합니다.

사내 모델 서버와 에이전트 환경은 외부에서 접속해 확인할 수 없으므로, 이 도구는 가짜 서버와 가짜 에이전트로만 검증했습니다. 설치 과정의 점검 명령을 반드시 직접 실행해 실제 환경을 확인하세요.

---

## 1. 처음 설치하기

### 1.1 uv로 실행 환경 만들기

llmmanager는 항상 uv 가상환경(체크아웃 폴더의 `.venv`)에서 실행됩니다. Python은 `.python-version`(3.14)을 보고 uv가 고르며, free-threaded 빌드(`python3.14t`)는 쓰지 않습니다. 제3자 패키지는 `httpx`, `starlette`, `uvicorn`만 씁니다(번역 프록시용이며, 프록시 밖의 명령은 이 패키지들을 불러오지 않습니다).

이 문서에서 `<호출>`은 uv로 llmmanager를 부르는 문자열입니다. `render`가 만드는 `out/INSTALL.md`와 에이전트용 파일에 사이트에 맞는 형태로 적힙니다.

```
uv run --project <도구 폴더> --frozen llmmanager
```

`<도구 폴더>`는 `llmmanager` 저장소(체크아웃) 최상위 폴더(`pyproject.toml`이 있는 곳)이며, uv가 PATH에 없으면 `uv` 대신 절대 경로가 들어갑니다. 도구 폴더에서는 `uv run --frozen llmmanager`로 줄여 쓸 수 있습니다. 어느 폴더에서 부르든 같은 가상환경이 쓰이므로, 에이전트가 프로젝트 폴더 안에서 `/llmm-verify`나 품질 전략 스킬을 실행해도 동작합니다.

**준비 절차**

1. uv가 설치되어 있고 0.9 이상인지 확인합니다(`uv --version`). 더 낮으면 `pyproject.toml`의 `required-version`이 거부합니다.
2. 도구 폴더에서 가상환경을 만듭니다.

   ```bash
   uv sync --frozen
   ```

   `--frozen`은 `uv.lock`을 그대로 씁니다. **`--no-editable`은 쓰지 마세요.** 복사 설치가 되면 도구 폴더와 `site.json` 탐색이 깨지고 명령이 치명 오류로 끝납니다.
3. `<호출> --version`이 버전을 출력하면 준비된 것입니다. 가상환경 밖에서 llmmanager를 직접 부르면 치명 오류로 끝나며 위 절차를 안내합니다.

**`uv_path`와 `invocation`**

- `site.json`의 `uv_path`는 uv의 절대 경로입니다. 생략하면 PATH에서 `uv`를 찾아 절대 경로로 적고, 못 찾으면 `uv`만 적고 `render`·`install`·`probe`가 경고합니다. cron, Hermes 게이트웨이, 작업 스케줄러, OpenCode의 `!` 셸은 PATH가 다를 수 있으므로 절대 경로가 안전합니다.
- 경로에 공백이 있으면(예: `C:/Program Files/uv/uv.exe`) 호출 문자열에서 큰따옴표로 감싸집니다. 그러나 OpenCode가 `!` 셸 줄을 Windows PowerShell로 실행하면 따옴표 친 경로를 명령으로 받아들이지 못해 `/llmm-verify`가 실패할 수 있습니다. 이때는 uv를 공백 없는 경로에 설치하거나 복사하고 `uv_path`를 그 경로로 바꾼 뒤 `render`를 다시 실행합니다. [사내 확인]
- `invocation`은 호출 문자열을 직접 정하는 고급 설정입니다. 기본값(`["{uv}", "run", "--project", "{tool_dir}", "--frozen", "llmmanager"]`)을 바꿀 일은 거의 없습니다. 바꾸면 사이트 지문이 달라지므로 `render`와 `install`을 다시 해야 합니다.

**오프라인 설치**

인터넷이 막힌 사내에서는 휠(wheel)을 미리 가져가야 합니다. 순수 Python 휠이어도 Windows에서만 필요한 `colorama`처럼 플랫폼 표지로 고르는 패키지가 있어서, 한 플랫폼에서 받은 묶음을 다른 OS에 그대로 쓸 수 없습니다. 인터넷이 되는 곳에서 두 플랫폼 모두를 받습니다.

```bash
uv run --frozen python scripts/make-offline-bundle.py --out bundle
```

`--dry-run`을 주면 실행할 명령만 출력합니다. 이 스크립트(`make-offline-bundle`)는 `uv export --frozen`으로 요구 목록을 뽑고, `--platform win_amd64`와 `--platform manylinux2014_x86_64`(`--aarch64`를 주면 aarch64도), `--python-version 3.14`, `--only-binary=:all:`로 `bundle/wheels/`에 휠을 받습니다. 프로젝트를 설치할 때 필요한 빌드 백엔드 `setuptools`도 함께 받습니다. 내려받기는 `uvx pip download`로 하므로 uv와 같은 곳에 `uvx`가 있어야 합니다.

사내에서는 **uv 캐시 방식을 기본**으로 씁니다. 네트워크를 끈 상태로 직접 시험한 뒤 쓰세요. [사내 확인]

- **uv 캐시(기본)**: 사내와 같은 OS·아키텍처의 인터넷 되는 PC에서 `UV_CACHE_DIR`을 정해 두고 `uv sync --frozen`으로 캐시를 채웁니다. 그 폴더를 통째로 가져가 사내에서 같은 `UV_CACHE_DIR`로 지정하고 `uv sync --frozen --offline`을 실행합니다.
- **휠 묶음(실험적, [사내 확인])**: `bundle/wheels/`를 가져가 `uv sync --frozen --offline --find-links bundle/wheels`를 시도해 볼 수 있습니다. 다만 `--frozen`은 잠금 파일에 적힌 레지스트리 주소를 쓰므로 `--find-links`가 무시될 가능성이 큽니다. 되는지 확인되기 전에는 이 방법에 의존하지 마세요.

uv 실행 파일과 Python 3.14도 사내에 없을 수 있습니다. uv 단일 실행 파일과 `uv python install 3.14`로 받은 uv 관리 Python 폴더를 함께 가져갑니다. 3.14가 없는데 오프라인이면 uv가 내려받으려다 실패하므로 `UV_PYTHON_DOWNLOADS=never`를 설정해 원인을 바로 보이게 합니다.

**uv 가상환경을 쓸 수 없을 때(되돌리기만)**

uv가 없거나 가상환경이 깨져도 설정을 되돌려야 하면 환경변수 `LLMM_ALLOW_NO_VENV=1`을 설정하고 `restore`를 실행합니다. 이 변수는 `restore`와 `--version`에만 통하며 다른 명령은 그대로 거부됩니다. 정확한 명령은 `out/INSTALL.md`의 "되돌리기" 절에 있습니다.

### 1.2 `site.json` 만들기

저장소 루트의 `site.example.json`을 `site.json`으로 복사합니다. `site.json`은 모든 설정 생성과 실행의 유일한 입력입니다.

```bash
# Linux / macOS
cp site.example.json site.json
```

```powershell
# Windows PowerShell
Copy-Item site.example.json site.json
```

`site.json`의 각 항목은 다음과 같습니다.

**`models.strong` / `models.fast`**

사내에서 쓰는 모델 두 개를 별칭 `strong`(강한 모델)과 `fast`(빠른 모델)에 배치합니다.

- `provider_id`: 프로바이더 식별자입니다. 영문자, 숫자, `-`, `_`만 쓸 수 있습니다. 두 모델이 같은 주소와 같은 키 환경변수를 쓰면 같은 값(예: `"corp"`)을, 주소나 키 환경변수가 다르면 서로 다른 값을 지정합니다.
- `base_url`: OpenAI 호환 API 주소입니다(보통 `/v1`로 끝납니다). 사내 모델 서버 안내 문서나 담당자에게 확인합니다.
- `api_key_env`: API 키 문자열 자체를 적지 않고, 키가 들어 있는 환경변수 이름만 적습니다(예: `"CORP_LLM_API_KEY"`). 키가 필요 없는 서버라면 `""`로 둡니다.
- `model_id`: 서버에 등록된 실제 모델 ID입니다. 정확히 모르면 임시 값을 넣고 다음 단계의 `probe`를 돌리면 서버의 `/models` 응답에 있는 ID 목록이 출력됩니다.
- `display_name`: 에이전트 화면에 표시할 이름입니다.
- `family`: `"nemotron"`, `"gemma"`, `"other"` 중 하나입니다. `"nemotron"`이고 `thinking`이 `"toggle"`이면 OpenCode에 `medium` 추론 변형이 함께 생성됩니다.
- `context` / `output`: 실제 컨텍스트 토큰 한도와 최대 출력 토큰 수입니다. `output`은 `context`보다 작아야 합니다. OpenCode는 미등록 모델의 컨텍스트를 200000으로 가정하므로 서버의 실제 `max_model_len`을 적어야 합니다.
- `image_input`: 모델이 이미지 입력을 받으면 `true`, 아니면 `false`입니다.
- `thinking`: `"toggle"`(`chat_template_kwargs.enable_thinking` 전환 지원), `"off"`(항상 `enable_thinking: false` 전송), `"none"`(추론 관련 필드를 보내지 않음) 중 하나입니다.
- `sampling`: 모델 요청 `body`에 넣을 샘플링 기본값입니다(예: `{"temperature": 1.0, "top_p": 0.95}`).

**`roles`**

역할별 모델 배치입니다. 기본값은 판단이 필요한 작업(`plan`, `execute`, `vision`, `delegate`)에 `strong`, 탐색·제목(`explore`, `title`)에 `fast`를 둡니다.

- `review`: 기본값 `"opposite"`는 실제 작업을 수행한 모델의 반대쪽 모델로 교차 리뷰합니다.
- `compaction`: 기본값 `"auto"`는 `fast`의 컨텍스트가 `strong` 이상이면 `fast`, 작으면 `strong`을 고릅니다(Hermes는 요약 모델 컨텍스트가 메인보다 작으면 압축이 실패합니다).

**`limits`**

- `max_attempts`: 작업당 최대 시도 횟수(기본 `3`).
- `attempt_order`: 시도별 모델 순서(기본 `["strong", "strong", "fast"]`).
- `execute_timeout_s`, `review_timeout_s`, `check_timeout_s`, `plan_timeout_s`: 단계별 제한 시간(초).
- `agent_steps`: OpenCode 작업 에이전트(`llmm-worker`)의 스텝 상한(기본 `60`).
- `concurrency`: 한 작업 안에서 후보·표본·패널 리뷰어를 동시에 실행하는 상한이자 OmO/Hermes 동시 실행 설정값(기본 `2`). 대기열의 작업 사이는 항상 하나씩 순서대로 실행합니다.
- `hermes_max_turns`, `hermes_delegation_max_iterations`: Hermes 턴·위임 반복 상한.

**`engines.opencode`**

하네스가 OpenCode를 무인 호출할 때 쓰는 명령 틀(`command`), 지시서 전달 방식(`prompt_mode`: `"file-reference"` 또는 `"inline"`), 출력 형식(`output`: `"json-lines"` 또는 `"text"`)입니다. 사내 OpenCode 버전의 CLI 플래그가 다르면 이 항목만 수정합니다.

**`paths`, `omo`, `queue_dir`, `runs_dir`**

- `paths`: 각 에이전트 설정 폴더와 상태 저장 폴더(`~/.llmmanager`) 경로입니다. `~` 경로를 다른 곳으로 돌리려면 환경변수 `LLMMANAGER_HOME`을 설정합니다.
- `omo.refs`: OmO Native에 등록된 `provider/model` 이름이 기본값(`<provider_id>/<model_id>`)과 다를 때 덮어쓰는 맵입니다.
- `queue_dir`, `runs_dir`: 대기열 폴더(기본 `"queue"`)와 실행 기록 폴더(기본 `"runs"`).

**`uv_path`, `invocation`**

1.1절을 보세요. `uv_path`(uv의 절대 경로, 생략하면 PATH에서 찾음)와 `invocation`(호출 문자열 틀, 기본값 유지)은 최상위 키입니다. 둘 다 사이트 지문에 들어가므로 바꾸면 `render`와 `install`을 다시 해야 합니다.

**`translation`**

한국어 입력 번역 프록시 설정입니다. 절이 없으면 꺼져 있으며(`enabled: false`) 그 경우 생성물은 이 기능이 없는 때와 같습니다. 켜는 절차는 1.9절에 있고, 키는 아래와 같습니다. 모르는 키는 거부됩니다.

| 키 | 뜻 |
|---|---|
| `enabled` | 켜면 `render`가 프록시 경로를 만듭니다 |
| `listen_host`, `listen_port` | 프록시가 듣는 주소(기본 `127.0.0.1:8790`). 루프백이 아니면 거부합니다(인증이 없음). 여러 사용자가 쓰는 Linux 호스트에서는 사용자마다 다른 포트를 고릅니다 |
| `provider_id` | 생성 설정에서 프록시를 가리키는 프로바이더 이름(기본 `llmm-ko`). `models.*.provider_id`와 달라야 합니다 |
| `alias`, `internal_alias` | 대화 별칭(기본 `nemotron-ko`: 입력 번역, 답변 강제)과 내부 별칭(기본 `nemotron-en`: 압축 요약처럼 기록 전체를 읽는 요청, 입력 처리만) |
| `translator` | 번역에 쓸 모델 별칭 `strong`/`fast`(기본 `fast`) |
| `rule_in_files` | 한국어 답변 규칙을 에이전트 규칙 파일에도 넣을지(기본 `true`) |
| `hermes_cron` | Hermes 예약 실행의 경로. `"direct"`(기본, 프록시를 쓰지 않음) 또는 `"proxy"`(프록시를 서비스로 상주시킴) |
| `upstream.*` | 모델 서버 연결·읽기 제한 시간과 SSE keep-alive 간격(`connect_timeout_s`, `read_timeout_s`, `keepalive_s`) |
| `input.*` | 입력 번역: `min_hangul_share`(번역할 한글 비율 하한), `timeout_s`, `temperature`, `chunk_chars`, `parallel`, `polarity_check`, `breaker_failures`/`breaker_s`(차단기) |
| `answer.*` | 답변 강제: `enforce`, `instruction`, `hold_*`, `min_letters`, `min_hangul_share`, `remedy`(`translate`/`rewrite`/`none`), `timeout_s`, `failure_notice`(입력 번역 실패 표시, 기본 꺼짐) |
| `log_text` | 로그에 원문·번역문을 넣을지(기본은 길이와 해시만). 캐시는 이 값과 무관하게 원문을 저장합니다 |

### 1.3 사내 모델 서버 점검 (`probe`)

API 키가 필요하다면 먼저 환경변수에 설정한 뒤 `probe`를 실행합니다.

```bash
<호출> probe
```

옵션은 다음과 같습니다.

```bash
<호출> probe --site site.json --timeout 60
<호출> probe --json
```

`probe`는 두 모델에 대해 순서대로 `models`, `chat`, `tools`, `thinking`, `image` 다섯 항목을 점검합니다. 하나가 실패해도 나머지를 끝까지 실행하며, 실패가 하나라도 있으면 종료 코드 `1`을 반환합니다.

- `models`에서 모델 ID 불일치가 나오면 출력된 서버 모델 목록을 보고 `site.json`의 `model_id`를 고칩니다.
- `context`가 서버의 `max_model_len`보다 크다는 경고가 나오면 `site.json`의 `context`를 서버 값 이하로 낮춥니다.
- `tools`가 실패하면 서버에 구조화된 도구 호출 파싱 옵션이 꺼져 있는 것입니다. 서버 담당자에게 vLLM 도구 호출 파서 옵션을 요청해야 합니다.

`uv`를 절대 경로로 찾지 못하면 `probe`가 경고합니다(1.1절). `translation.enabled`이면 `probe`가 추가로 다음을 합니다.

- **번역기 확인**: `translator` 모델에 짧은 한국어 문장을 번역시켜 성공 여부, 시간, `finish_reason`을 표시합니다.
- **프록시 확인**(프록시가 떠 있을 때만): `/llmm/health`의 지문·사용자가 이 사이트·현재 사용자와 같은지(다르면 다른 사이트나 다른 사용자의 프록시라는 경고), `/v1/models`의 두 별칭, 대화 별칭으로 보낸 짧은 한국어 요청에 한국어 답이 오는지. 프록시가 꺼져 있으면 "프록시 꺼짐"으로 표시하고 실패로 세지 않습니다.

### 1.4 설정 파일 생성 (`render`)

```bash
<호출> render
```

기본으로 `out/` 폴더에 세 에이전트 설정, 공용 스킬, 프로젝트용 `out/templates/AGENTS.md`, 그리고 안내 문서 `out/INSTALL.md`, `out/omo/SETUP.md`, `out/hermes/cron-examples.md`, `out/hermes/NOTES.md`(제한 시간과 도구 묶음처럼 직접 조정할 항목), `out/hermes/SOUL-addendum.md`(Hermes에 덧붙일 작업 규약)를 생성합니다. 다른 폴더로 내보내려면 `--out DIR`을 붙입니다.

`render`는 홈 폴더를 건드리지 않습니다. 생성된 `out/INSTALL.md`를 먼저 읽어 어떤 파일이 어디에 설치되는지와 "사내 확인 필요" 항목을 확인하세요.

### 1.5 설정 설치 (`install`)

먼저 `--dry-run`으로 아무것도 쓰지 않은 채 바뀔 파일과 키를 확인합니다.

```bash
<호출> install --dry-run
```

내용에 문제가 없으면 실제 설치를 실행합니다.

```bash
<호출> install
```

특정 대상만 설치하려면 `--only`에 쉼표로 골라 적습니다.

```bash
<호출> install --only opencode,skills
```

사용 가능한 대상은 `opencode`, `hermes`, `omo`, `skills`입니다. 설정 폴더가 존재하지 않는 에이전트(미설치 에이전트)는 자동으로 건너뜁니다. 모든 대상이 건너뛰어져 설치된 항목이 하나도 없으면 종료 코드 `1`로 끝납니다. `install`은 건드리는 파일을 먼저 `~/.llmmanager/backups/`에 백업합니다.

### 1.6 OmO Native 모델 등록 (`omo setup`)

`llmmanager`는 `~/.omo/agent/models.json`을 생성하지 않습니다. 이 파일의 키 이름이 공식 문서에 없기 때문입니다.

OmO Native를 사용한다면 OpenCode 설정을 먼저 설치한 뒤 `omo setup`으로 두 모델을 등록합니다.

```bash
omo setup --dry-run
omo setup
```

`omo setup`이 OpenCode 2 설정을 읽지 못하거나 가져올 항목이 없으면, `omo setup`이 출력하는 설정 예시 또는 `out/omo/SETUP.md`를 보고 `~/.omo/agent/models.json`을 작성한 뒤 OmO 안에서 `/login <프로바이더>`로 키를 등록합니다.

등록된 `provider/model` 이름이 `out/omo/SETUP.md`에 적힌 이름과 다르면 `site.json`의 `omo.refs`에 등록된 이름을 적고 `<호출> install`을 다시 실행합니다.

### 1.7 설치 후 확인 명령

설치한 에이전트에 해당하는 명령만 실행합니다.

```bash
hermes config check
omo doctor --models
opencode run --agent llmm-worker --model corp/strong "Reply with the single word OK."
```

`translation.enabled`이면 `out/INSTALL.md`에 프록시 모델로 한국어 한 문장을 보내는 줄도 들어 있습니다(프록시를 띄운 뒤 실행). 마지막 줄의 `corp/strong` 부분은 `site.json`에서 정한 `<provider_id>/strong`으로 맞춥니다(정확한 명령은 `out/INSTALL.md`에 자동으로 채워져 있습니다). `OK`가 돌아오면 OpenCode와 사내 모델 연결이 정상입니다.

### 1.8 명령을 실행하는 폴더와 `site.json` 탐색

1.1절을 마쳤다면 어느 폴더에서나 `<호출> ...`을 실행할 수 있습니다. 이때 사이트 파일과 대기열·실행 기록 위치는 다음 규칙을 따릅니다.

- **사이트 파일(`site.json`)**: `--site F`를 주면 그 파일을 씁니다. 주지 않으면 다음 순서로 자동 탐색합니다.
  1. 현재 폴더의 `site.json`
  2. 환경변수 `LLMMANAGER_SITE`에 지정한 파일
  3. `llmmanager` 패키지 옆의 `site.json`(도구 폴더)

  따라서 체크아웃 폴더에 `site.json`을 두면 프로젝트 폴더에서 실행할 때도 `--site`를 붙일 필요가 없습니다. `site.json`을 프로젝트 저장소 안으로 복사해 두지는 마세요(추적되지 않은 파일이 되어 `run`이 그 저장소의 작업을 건너뛰게 됩니다).

- **대기열과 실행 기록**: `queue/`와 `runs/`는 명령을 실행한 현재 폴더 아래에서 찾고 만듭니다(`site.json`의 `queue_dir`과 `runs_dir`을 절대 경로로 적으면 어디서 실행하든 한곳에 모입니다). `--out` 없이 만든 `feedback` 파일도 현재 폴더에 생깁니다.
- **작업 폴더**: 작업 파일 프런트매터의 `workdir:`(절대 경로 권장)나 `plan`·`verify`·전략 명령의 `--workdir`로 지정합니다. 둘 다 없으면 명령을 실행한 현재 폴더가 작업 폴더가 됩니다. 상대 경로 `workdir:`도 현재 폴더 기준으로 풉니다.
- **git 자동 제외**: `run`과 전략 명령은 작업 저장소의 `.git/info/exclude`에 `queue/`, `runs/`와 명령에 넘긴 작업 파일을 자동으로 추가하므로, 프로젝트 폴더 안에서 실행해도 작업 트리를 더럽히지 않습니다.

Hermes 예약 실행은 옵션 없이 `<호출> run`만 실행합니다. 평소 `queue/`를 두는 체크아웃 폴더에서 돌리는 것이 가장 단순합니다(6장).

### 1.9 번역 프록시 켜기 (선택)

사내 모델이 영어 입력에서 더 안정적이라면 한국어 입력을 프록시가 영어로 번역해 모델에 보냅니다. 답이 영어이면 한국어로 바로잡습니다. 대화형 에이전트(OpenCode, Hermes, OmO Native)만 지나가며, 하네스 경로(`run`, `plan`, 전략 명령, `llmm-worker`/`llmm-reviewer`/`llmm-planner`)는 프록시를 쓰지 않고 영어로 동작합니다.

1. `site.json`에 `"translation": {"enabled": true}`를 넣습니다(나머지는 기본값, 1.2절).
2. 점검: `<호출> proxy --check`. 서버를 띄우지 않고 설정, 모델 서버 `/models`, 번역기 한 번 호출을 확인합니다.
3. `<호출> render`, `<호출> install`.
4. 프록시를 띄웁니다: `<호출> proxy`. 전경에서 계속 도는 명령이며 Ctrl+C로 끝납니다(종료 코드 0). 시작할 때 듣는 주소, 모델 서버 호스트, 번역기 모델, 캐시 파일, 로그 폴더, 사이트 지문을 출력합니다. 번역 실패·차단기 열림·교정 실패·상위 오류는 터미널에 한 줄씩 경고로 나옵니다. `--host`/`--port`로 사이트 값을 덮어쓸 수 있지만, 생성된 설정과 어긋나면 경고합니다.
5. 프록시가 꺼져 있으면 대화형 에이전트의 요청이 연결 오류가 납니다. OpenCode에서는 기존 직접 주소 프로바이더(`corp`)가 그대로 있으므로 `/model`로 직접 strong을 골라 쓸 수 있습니다.

**운영**

- 프록시는 시작할 때 `site.json`을 한 번만 읽습니다. 사이트를 고친 뒤에는 `render` → `install` → 프록시 재시작 순서로 합니다. 포트를 바꿀 때도 같습니다. 끌 때는 `enabled: false` → `render` → `install`.
- `<호출> proxy --health`는 떠 있는 프록시의 `/llmm/health`만 확인합니다(응답이 있고 지문이 사이트와 같으면 종료 코드 0).
- 포트가 이미 쓰이면 종료 코드 1로 끝나며, 그 포트에서 응답하는 프록시의 사용자와 지문을 알려 줍니다. 여러 사용자가 쓰는 호스트에서는 사용자마다 `translation.listen_port`를 다르게 정합니다.
- 계속 띄워 두는 방법(별도 터미널, Linux systemd 사용자 단위, Windows 작업 스케줄러)의 예시는 `out/INSTALL.md`의 "번역 프록시" 절에 있습니다. 사내 환경에서 되는지는 확인이 필요합니다.
- Hermes 예약 실행은 `translation.hermes_cron`으로 정합니다. `"direct"`(기본)는 cron 작업이 직접 주소 프로바이더를 쓰도록 덮어쓰고, 덮어쓰기가 사내 Hermes에서 안 되면 `"proxy"`로 바꿉니다. `"proxy"`이면 예약 실행이 프록시에 의존하므로 서비스로 상주시키고 `<호출> proxy --health`로 확인합니다.
- **영어로 답 받기**: 메시지 맨 앞에 `!en `(끝의 공백 포함)을 붙이면 입력 번역은 그대로 하고, 그 턴의 한국어 답변 강제만 끕니다(영어 답 허용). 입력창이 `!`로 시작하는 입력을 먼저 가로채는 에이전트라면 사내에서 확인이 필요합니다.
- **번역 실패 표시**: 입력 번역이 실패하면 원문이 그대로 전달됩니다. `translation.answer.failure_notice`를 `true`로 하면 그 턴의 답변 맨 앞에 `[번역 실패: 원문 전달]`을 넣습니다(기본 꺼짐). 터미널 경고는 이 값과 무관하게 항상 나옵니다.
- **캐시**: 번역 캐시(상태 폴더의 `translation-cache.sqlite3` 파일, `proxy/` 로그 폴더와 별개)는 **원문과 번역문을 평문으로** 저장합니다. 민감한 내용이 들어갈 수 있으니 파일 권한을 확인하세요. 잘못된 번역이 박혔을 때는 지웁니다. 프록시가 떠 있어도 동작합니다.

  ```bash
  <호출> proxy cache --stats
  <호출> proxy cache --show "원문 또는 sha 앞자리"
  <호출> proxy cache --forget "원문 또는 sha 앞자리"
  <호출> proxy cache --clear
  ```

- **opencode-translate와 함께 쓰지 마세요.** 같은 입력이 두 번 번역됩니다.
- 로그는 상태 폴더의 `proxy/proxy-YYYYMMDD.jsonl`에 요청마다 한 줄씩 남으며, 기본으로 원문 없이 길이와 해시만 담습니다(`log_text`).

---

## 2. 재설치, 업그레이드, 되돌리기

### 2.1 새 버전 받아서 재설치하기

저장소에서 `llmmanager`의 새 버전을 받은 뒤에는 기존 `site.json`을 그대로 두고 도구 폴더에서 아래 순서로 실행합니다.

```bash
git pull
uv sync --frozen
<호출> render
<호출> install --dry-run
<호출> install
```

생성 형식과 호출 문자열이 바뀌는 버전이면 사이트 지문이 달라지므로 `render`와 `install`을 다시 해야 합니다(안 하면 `run`의 `preflight`가 멈춥니다). 번역 프록시를 쓰고 있다면 `install` 뒤에 프록시를 다시 시작합니다.

`install`은 멱등(idempotent)하게 동작합니다. 같은 상태로 두 번 실행해도 파일 내용은 변하지 않으며 두 번째 실행에서는 변경 없음으로 표시됩니다.

### 2.2 유지되는 것과 교체되는 것

`install`은 설치 기록(`~/.llmmanager/manifest.json`)을 바탕으로 파일 종류에 따라 다르게 처리합니다.

- **전용 파일** (`llmm-protocol.md`, `agents/llmm-*.md`, `commands/llmm-*.md`, 공용 스킬 `SKILL.md`, Hermes `llmmanager-run/SKILL.md`): 통째로 교체합니다. 새 버전에서 빠진 전용 파일은 설치 기록에 있는 것만 삭제합니다. 사용자가 전용 파일을 직접 수정했다면 백업한 뒤 교체하고, 어떤 파일이 덮어쓰였는지 결과에 알립니다. 설치 기록에 없는 사용자 파일은 삭제하지 않습니다.
- **공유 JSON/JSONC 파일** (`opencode.jsonc`, `omo.jsonc`): 기존 파일을 읽어 `llmmanager`가 관리하는 키만 병합하고, 사용자가 직접 넣은 키와 목록 항목은 유지합니다. 단, 다시 쓰는 과정에서 기존 파일의 주석은 사라지며 백업에 남습니다. 기존 JSON 파일이 문법 오류로 파싱되지 않으면 덮어쓰지 않고 건너뜁니다.
- **Hermes `config.yaml`**: 관리 키마다 `hermes config set <키> <값>`을 실행해 기존 설정을 유지한 채 반영합니다. `hermes` 명령이 없거나 특정 키가 거부되면 그 키만 건너뛰고 `out/hermes/config.yaml`을 참고해 수동 반영하도록 안내합니다.
- **작업 데이터**: `queue/`와 `runs/` 폴더는 재설치로 건드리지 않습니다.

### 2.3 백업으로 되돌리기 (`restore`)

`install`이 파일을 바꾸기 전에 만든 백업 목록을 봅니다.

```bash
<호출> restore --list
```

가장 최근 **설치 백업**으로 되돌립니다. 복원하기 전에 현재 파일들을 `pre-restore` 백업으로 먼저 저장한 뒤, 설치 전 상태의 파일을 복원하고 그 설치가 새로 만든 파일은 지웁니다.

```bash
<호출> restore
```

uv 가상환경을 만들 수 없는 상태에서도 되돌려야 하면 환경변수 `LLMM_ALLOW_NO_VENV=1`을 설정하고 `restore`를 실행합니다(`restore`와 `--version`에만 통합니다. 명령은 `out/INSTALL.md`의 "되돌리기" 절).

특정 백업을 지정해 되돌릴 수도 있습니다(복원 자체를 취소하려면 `restore`가 출력한 `pre-restore` 백업 이름을 `--backup`에 넘깁니다).

```bash
<호출> restore --backup <백업_폴더_이름>
```

---

## 3. 일상적인 대화형 사용

대화형 세션에서는 코드가 아니라 프롬프트와 스킬이 작업 절차를 이끕니다. **약한 모델은 대화형 규약을 무시할 수 있습니다.** 대화형에서 실제로 강제되는 것은 권한 규칙(`git push`, `git reset --hard`, `git clean`, `rm -rf /*`, `sudo *` 거부 등)과 스텝 상한뿐입니다. 확실한 기계 검증이 필요한 작업은 4장의 대기열(`run`)이나 `verify`를 사용하세요.

### 3.1 생성된 작업 규약

OpenCode에는 `~/.config/opencode/llmm-protocol.md`가 설치되고 `opencode.jsonc`의 `instructions`에 등록됩니다. 이 규약은 에이전트에게 다음 순서를 요구합니다.

1. 파일을 고치기 전에 3~5줄의 짧은 계획을 먼저 적습니다.
2. 한 번에 한 단계씩만 수정합니다.
3. 수정할 때마다 테스트·빌드·린트 같은 검사 명령을 실행하고 전체 출력을 읽습니다.
4. 같은 문제를 고치다 두 번 연속 실패하면 멈추고 시도한 내용과 정확한 오류를 보고합니다.
5. 검사 출력을 보여 주지 않고 완료라고 말하지 않습니다.
6. 완료 선언 전에 읽기 전용 `llmm-reviewer` 하위 에이전트를 호출해 검토받습니다.

프로젝트별 빌드·테스트 명령과 금지 사항을 고정하려면 `out/templates/AGENTS.md`를 프로젝트 루트에 `AGENTS.md`로 복사하고 `<fill in ...>` 부분을 채워 넣습니다. Hermes에는 `out/hermes/SOUL-addendum.md` 내용을 `~/.hermes/SOUL.md` 끝에 덧붙여 같은 규약을 적용할 수 있습니다.

### 3.2 OpenCode 슬래시 명령

OpenCode 대화형 세션에서 다음 네 가지 명령을 쓸 수 있습니다.

- `/llmm-spec <요청>`: 코드를 바로 고치지 않고 요청을 목표·비목표·산출물·검사 명령·완료 기준 5개 항목의 짧은 명세로 정리한 뒤 사용자 확인을 기다립니다.
- `/llmm-split <명세 파일>`: `llmm-planner` 에이전트가 명세를 읽어 작업 파일 초안 여러 개를 `queue/draft/`에 만듭니다. 작업 자체는 수행하지 않습니다.
- `/llmm-verify <작업 파일>`: `<호출> verify`를 실행해 결과를 프롬프트에 넣고, 실패한 검사 항목을 하나씩 설명하고 수정하게 합니다.
- `/llmm-review <작업 파일 또는 설명>`: 읽기 전용 `llmm-reviewer` 하위 에이전트를 실행해 완료 기준별 근거(파일·줄 번호)와 `VERDICT: PASS|FAIL` 판정을 받습니다.

`/llmm-verify`는 세션을 연 폴더에서 `<호출> verify`를 실행합니다. 호출 문자열이 uv와 도구 폴더를 절대 경로로 부르므로 어느 폴더에서 연 세션이든 동작합니다. 1.1절의 `uv sync --frozen`을 하지 않았거나 uv를 찾지 못하면 uv 오류가 프롬프트에 들어갑니다(9장).

### 3.3 공용 스킬 9종

`install`은 9개 스킬을 `~/.agents/skills/`에 설치합니다. OpenCode와 OmO Native는 이 폴더를 직접 읽고, Hermes는 `skills.external_dirs`로 읽습니다.
OmO Native 폴더(`~/.omo/agent/skills/`)에는 복사하지 않습니다. 두 곳에 같은 스킬이 있으면 OmO Native가 시작할 때마다 중복 경고를 띄우기 때문입니다. 이전 버전이 그 폴더에 설치한 `llmm-*` 스킬은 `install`을 다시 실행하면 지워집니다(직접 고친 파일도 지워지며, 설치 백업에 남습니다).
`site.json`의 `paths.skills_dir`를 OmO Native가 읽지 않는 폴더로 바꾼 경우에만 OmO Native 폴더에도 복사합니다.
`omo setup`으로 전역 스킬을 OmO Native 폴더에 가져오면 같은 경고가 다시 납니다. 스킬 가져오기는 건너뜁니다.

**작업 절차 스킬**

- `llmm-draft`: 작업 전에 요청 문서(`request.md`)를 사용자와 함께 씁니다. 먼저 관련 파일을 읽고, 무엇을 만들지나 어떻게 확인할지를 바꾸는 빈 곳만 한 번에 하나씩 묻습니다. 요구사항, 범위 밖, 결과물, 확인 명령, 검토 기준, 가정을 적고 사용자 승인을 받은 뒤 `plan` 명령으로 넘깁니다.
- `llmm-stepwise`: 여러 단계가 필요한 작업에서 계획을 글로 쓰고 한 단계씩 확인하며 진행할 때 씁니다.
- `llmm-split`: 한 세션에 끝내기 큰 요청을 대기열용 작은 작업 파일로 쪼갤 때 씁니다.
- `llmm-debug`: 테스트나 명령이 실패했을 때 원인을 재현하고 가설을 하나씩 검증하며 고칠 때 씁니다(2회 실패 시 중단).
- `llmm-verify-before-done`: 완료나 수정 완료를 선언하기 직전에 최신 검사 출력과 리뷰 판정을 확인하도록 할 때 씁니다.

**품질 전략 스킬** (각 스킬은 먼저 `llmmanager` CLI 실행법을 안내하고, 도구를 쓸 수 없을 때의 수동 절차를 함께 담고 있습니다)

- `llmm-compete`: 설계 선택지가 여럿이거나 중요한 작업에서 후보 여러 개를 병렬로 만들어 비교할 때 씁니다.
- `llmm-refine`: 문서, 분석, 테스트가 없는 코드를 반대 모델의 결함 지적을 받아 여러 번 다듬을 때 씁니다.
- `llmm-vote`: 원인 분석이나 분류처럼 답이 짧은 질문의 확신도를 높이고 싶을 때 씁니다.
- `llmm-panel-review`: 완료 전에 정확성·경계 조건·단순성 등 여러 관점으로 동시 리뷰를 받을 때 씁니다.

품질 전략 스킬은 프로젝트 폴더에서 `<호출> <전략> TASK.md`를 실행하라고 안내합니다. 1.1절대로 `uv sync --frozen`을 마치고 체크아웃 폴더에 `site.json`을 두면 프로젝트 폴더에서도 `--site` 없이 바로 동작합니다. git 저장소에서 `refine`과 `compete`의 결과가 어디에 남는지는 5장 첫머리를 보세요.

---

## 4. 대기열(Queue)로 무인 실행하기

대기열 실행기(`run`)는 흐름 제어와 완료 판정을 모델 밖의 Python 코드로 빼냅니다.

### 4.1 작업 파일 형식

작업 하나가 Markdown 파일 하나입니다.

```markdown
---
id: 003-add-retry
workdir: /absolute/path/to/repo
depends: 002-http-client
---
# HTTP 클라이언트에 재시도 추가

## Goal
src/http/client.py의 요청 실패 시 최대 3회까지 지수 백오프로 재시도한다.
재시도 횟수와 초기 대기 시간은 설정 객체에서 읽는다.

## Context
먼저 src/http/client.py와 tests/test_http.py를 읽는다.
기존 공개 함수의 인자 이름과 반환 타입은 바꾸지 않는다.

## Deliverables
- src/http/retry.py

## Checks
python -m unittest tests.test_http -v
ruff check src/http

## Criteria
- 재시도 횟수와 대기 시간이 설정으로 바뀐다
- 기존 공개 함수의 서명이 바뀌지 않았다
```

형식 규칙은 다음과 같습니다.

- 프런트매터(`---` 사이): `id`, `workdir`, `depends`, `strategy`와 전략 옵션(`candidates`, `rounds`, `samples`, `pick`, `lenses`, `review_only`)을 적을 수 있습니다. `id`를 생략하면 파일 이름(확장자 제외)을 씁니다. `depends`는 `a, b` 또는 `[a, b]` 형식을 받습니다.
- `workdir`: 작업할 폴더입니다. 생략하면 `run`을 실행한 폴더에서 작업하고, 상대 경로는 `run`을 실행한 폴더를 기준으로 풉니다. 절대 경로로 적는 것을 권장합니다(1.8절).
- 본문 제목(`## `): 대소문자를 가리지 않으며 한국어 제목(`목표`, `맥락`, `산출물`, `검사`, `완료 기준`)도 인식합니다.
- 검증 기준: `Goal`은 필수입니다. `Deliverables`, `Checks`, `Criteria` 중 최소 하나가 있어야 하며, `Checks`가 없으면 `Criteria`가 필수입니다(문서·분석 작업은 `Deliverables` + `Criteria`로 정의합니다).
- `Checks`: 한 줄에 명령 하나를 적습니다. 파이프(`|`)나 연결(`&&`) 없이 단일 명령으로 적는 것을 권장합니다. 모든 명령이 종료 코드 `0`으로 끝나야 통과합니다.
- `Deliverables`: 나열된 파일이 존재하고 크기가 0바이트보다 커야 통과합니다.

### 4.2 대기열 폴더 구조

대기열 폴더(기본 `queue/`) 아래 네 폴더로 상태를 관리합니다.

- `queue/draft/`: `plan`이나 `/llmm-split`이 만든 초안이 놓이는 곳입니다. `run`은 이 폴더를 실행하지 않습니다.
- `queue/ready/`: 사람이 검토해 승인한 작업 파일만 옮겨 두는 곳입니다. `run`의 실행 대상입니다.
- `queue/done/`: 통과한 작업 파일이 자동으로 이동합니다.
- `queue/failed/`: 최대 시도 횟수를 넘겨 실패했거나 오류가 난 작업 파일이 자동으로 이동합니다. 사람이 문제를 고쳐 `queue/ready/`로 되돌리기 전에는 다시 실행하지 않습니다.

`depends`에 적힌 선행 작업이 `queue/done/`에 없고 이번 실행에서도 아직 통과하지 않았으면, 해당 작업은 건너뜀(`skipped`)으로 기록되고 `queue/ready/`에 그대로 남습니다.

### 4.3 초안 생성과 승인 (`plan`)

큰 요청을 Markdown 파일(`request.md`)로 작성한 뒤 `plan`을 실행합니다.

```bash
<호출> plan request.md --workdir /absolute/path/to/repo
```

`llmm-planner` 에이전트가 `queue/draft/`에 작업 파일 초안들을 작성하고, `plan`이 각 파일의 형식을 검사해 유효한 파일과 오류가 있는 파일을 나눠 출력합니다.

초안을 직접 읽고 목표·검사 명령·완료 기준이 맞는지 확인·수정한 뒤, 실행할 파일만 `queue/ready/`로 옮깁니다.

### 4.4 실행, 검사, 상태, 보고서

대기열을 실행합니다.

```bash
<호출> run
```

자주 쓰는 옵션입니다.

```bash
<호출> run --only 002-http-client 003-add-retry
<호출> run --base main
<호출> run --stop-on-failure
<호출> run --skip-preflight
```

`run`은 시작할 때 설치된 `opencode.jsonc`의 사이트 지문이 현재 `site.json`과 일치하는지 사전 점검합니다. 일치하지 않으면 `install`을 다시 돌리라고 안내하며 멈춥니다(`--skip-preflight`로 건너뛸 수 있습니다).

각 작업은 다음 순서로 진행됩니다.

1. 작업 지시서를 파일로 쓰고 새 세션의 `llmm-worker`로 실행합니다.
2. 실행기가 직접 `Deliverables`와 `Checks`를 검사합니다. 에이전트의 완료 선언은 믿지 않습니다.
3. 검사가 통과하고 `Criteria`가 있으면, 작업한 모델의 반대쪽 모델로 `llmm-reviewer`를 호출해 교차 리뷰합니다.
4. 검사나 리뷰가 실패하면 실패 로그 끝부분과 리뷰 지적을 지시서에 붙여 새 세션으로 재시도합니다. 같은 모델 재시도는 기존 변경 위에서 수정(`fix`)하게 하고, 모델이 바뀌는 시도(예: 3회차 `fast`)는 git 저장소라면 이전 변경을 패치로 저장하고 되돌린 뒤 처음부터(`fresh`) 다시 시킵니다.

실행 중이나 완료 후에는 다음 명령으로 확인합니다.

```bash
<호출> verify queue/ready/003-add-retry.md --workdir /absolute/path/to/repo
<호출> status
<호출> report
```

특정 실행의 상태나 보고서를 보려면 `--run <실행_ID>`를 붙입니다. 보고서는 `runs/<실행_ID>/report.md`에도 한국어 Markdown으로 저장됩니다.

**`run` 종료 코드**

- `0`: `queue/ready/`에 실행할 작업이 없거나, 실패·오류 없이 1개 이상의 작업이 통과한 경우.
- `1`: 실패(`failed`) 또는 오류(`error`) 작업이 하나라도 있거나, 통과한 작업이 하나도 없고 1개 이상의 작업이 건너뛰어진(`skipped`) 경우.
- `2`: 설정·인자·환경 오류(`site.json` 오류, 사전 점검 실패, 다른 `run`이 이미 실행 중인 경우 등).

### 4.5 Git 안전 규칙

작업 폴더가 git 저장소일 때 `run`은 저장소 루트(`toplevel`) 단위로 다음 규칙을 지킵니다. 독립 명령 `refine`과 `compete`도 같은 규칙을 따릅니다(5장 첫머리).

- 실행 전에 `queue/`와 `runs/` 경로를 `.git/info/exclude`에 자동으로 추가합니다. 그래서 대기열 파일이나 실행 로그가 작업 트리를 더럽히지 않고 커밋·패치에도 섞이지 않습니다.
- 시작 시 작업 트리가 깨끗해야 합니다. 커밋되지 않은 변경이나 추적되지 않은 파일이 남아 있으면 그 저장소의 작업은 전부 건너뛰고 아무것도 건드리지 않습니다.
- 저장소가 이전 강제 종료 실행이 남긴 `llmmanager/...` 브랜치에 머물러 있는 상태에서 새 실행을 시작하면, 그 브랜치 이름을 알리며 거부합니다. 작업 저장소에서 원래 브랜치로 먼저 돌아간(`git checkout <원래 브랜치>`) 뒤 다시 실행하세요(같은 폴더에서 끊긴 대기열 실행을 재개하는 경우는 4.6절대로 자동 복구됩니다).
- 현재 커밋(또는 `--base REF`)에서 전용 실행 브랜치 `llmmanager/<실행_ID>`를 만들어 그 브랜치에서만 작업합니다.
- 통과한 작업마다 실행 브랜치에 커밋합니다.
- 실패로 확정된 작업은 변경 내용을 `runs/<실행_ID>/tasks/<작업_ID>/failed.patch`로 저장한 뒤 마지막 커밋으로 되돌립니다.
- 실행이 끝나면 원래 브랜치로 돌아옵니다. 원래 브랜치에는 커밋하지 않으며, 자동 병합이나 `git push`도 하지 않습니다.
- 병합은 사람이 `report.md`의 "병합할 브랜치" 목록과 `git diff`를 검토한 뒤 직접 수행합니다.

git 저장소가 아닌 일반 폴더에서는 되돌릴 수 없으므로, 한 작업이 실패하면 같은 폴더를 쓰는 나머지 작업은 안전을 위해 건너뜁니다.

### 4.6 중단 후 이어서 실행

실행 상태는 `runs/<실행_ID>/state.json`에 기록됩니다. `state.json`에는 실행 중인 저장소의 원래 브랜치·커밋(`original_refs`)과, 롤백이나 원래 브랜치 복귀에 실패해 실행 브랜치에 남겨 둔 저장소 목록(`left_on_run_branch`)이 들어갑니다.

- **동시 실행 방지**: 이미 다른 `run`이 같은 `runs/` 폴더에서 작업 중일 때 두 번째 `run`을 시작하면 실행에 합류하지 않고 오류(종료 코드 `2`)로 거부합니다. OS 파일 락(`runs/run.lock`)을 쓰므로 프로세스가 강제 종료되면 락은 자동으로 풀려 다음 재개를 막지 않습니다.
- **`Ctrl+C` 중단**: `Ctrl+C`로 실행을 중단하면 진행 중이던 변경을 `runs/<실행_ID>/tasks/<작업_ID>/interrupted.patch`로 저장하고 되돌린 뒤 원래 브랜치로 복귀합니다(되돌리기 자체가 실패하면 원래 브랜치를 오염시키지 않기 위해 실행 브랜치에 머무르며 `left_on_run_branch`에 기록합니다).
- **이어서 실행**: 같은 `<호출> run` 명령을 다시 실행하면 중단된 실행을 감지해 `queue/ready/`에 남은 작업부터 이어서 진행합니다.

**프로세스가 강제 종료된 경우**

위의 즉시 정리는 `llmmanager` 프로세스가 살아서 `Ctrl+C`를 직접 처리할 때만 실행됩니다. 터미널 창을 닫았거나, `taskkill /F`·`kill -9`·작업 관리자나 스케줄러(Hermes 예약 포함)가 프로세스를 강제로 끝냈거나, PC가 꺼진 경우에는 작업 저장소가 실행 브랜치 `llmmanager/<실행_ID>`에 체크아웃된 채 하다 만 변경과 함께 남습니다.

대기열 실행(`run`)은 이 상태에서도 **같은 폴더에서 `<호출> run`을 다시 실행하면 스스로 복구합니다.**

- 끊긴 작업이 남긴 변경을 `runs/<실행_ID>/interrupted-<번호>.patch`로 저장한 뒤 버리고 경고를 출력합니다.
- `queue/ready/`에 남은 작업(끊긴 작업 포함)을 같은 실행 브랜치에서 이어서 실행합니다. 강제 종료 전에 통과한 작업의 커밋은 그 브랜치에 그대로 있습니다.
- 끝나면 `state.json`의 `original_refs`를 바탕으로 실행 전에 있던 원래 브랜치로 저장소를 되돌립니다(남은 작업이 없는 저장소도 함께 되돌립니다).

이전 강제 종료 실행이 남긴 `llmmanager/...` 브랜치에 저장소가 머물러 있는 상태에서 독립 명령(`refine`, `compete`)이나 다른 새 실행을 시작하면, 그 브랜치 이름을 알리며 거부합니다. 이 경우에는 다시 실행하기 **전에** 아래 순서로 직접 복구합니다.

1. 작업 저장소에서 `git status`와 `git branch --show-current`로 현재 브랜치와 남은 변경을 확인합니다.
2. 남은 변경이 필요하면 따로 보관하고(예: `git stash -u`), 필요 없으면 버립니다(예: `git reset --hard` 후 `git clean -fd`. 되돌릴 수 없으므로 `git status`로 먼저 확인합니다).
3. `git checkout <원래 브랜치>`로 실행 전에 있던 브랜치로 돌아갑니다.
4. 명령을 다시 실행합니다.

---

## 5. 품질 전략 5종 (`single`, `refine`, `vote`, `panel`, `compete`)

각 전략은 작업 파일 프런트매터에 `strategy:`로 지정해 대기열(`run`)에서 돌리거나, 독립 명령으로 바로 실행할 수 있습니다. 독립 명령의 결과 폴더는 `<runs_dir>/adhoc/<실행_ID>/` 아래에 만들어지며, 명령이 끝날 때 결과 파일 경로를 출력합니다.

전략은 우연한 실수를 줄여 주지만 두 모델 모두가 해결하지 못하는 문제를 풀지는 못합니다. 기계 검사(`Checks`)가 함께 있을 때 효과가 가장 확실합니다.

**독립 명령의 입력 파일과 작업 폴더 규칙**

- **작업 파일과 일반 요청 파일 구분**: `compete`, `refine`, `vote`, `panel`의 `TASK.md` 인자는 유효한 작업 파일일 때만 작업 파일로 실행합니다. 프런트매터(`---`)나 작업 섹션 제목(`## Goal`/`## 목표`, `## Deliverables`/`## 산출물`, `## Checks`/`## 검사`, `## Criteria`/`## 완료 기준`)이 들어 있는데 형식 오류가 있는 파일은 일반 요청으로 돌리지 않고 오류(종료 코드 `2`)로 보고합니다. 그런 표지가 없는 일반 텍스트 파일만 요청 문장으로 감싸서 실행합니다.
- **존재하지 않는 작업 폴더 거부**: `--workdir`이나 작업 파일의 `workdir:`로 지정한 폴더가 존재하지 않으면 실행하지 않고 오류(종료 코드 `2`)로 끝납니다.

**독립 명령의 결과가 남는 곳**

- **git 저장소에서 `refine`, `compete`**: 독립 명령도 4.5절의 규칙을 그대로 따릅니다. 작업 트리가 깨끗해야 하며, 아니면 `skipped (work folder has uncommitted changes)`로 끝납니다(종료 코드 `1`). 명령에 넘긴 작업 파일(`TASK.md`)은 `queue/`, `runs/`와 함께 `.git/info/exclude`에 자동으로 들어가므로 저장소 안에 두어도 됩니다. 결과는 실행 브랜치 `llmmanager/<실행_ID>`에 커밋되고 작업 폴더는 원래 브랜치로 돌아옵니다. 그래서 `status: passed`가 나와도 작업 폴더에는 결과 파일이 보이지 않습니다. 명령이 출력하는 `branch: llmmanager/<실행_ID>` 줄이 결과가 있는 브랜치입니다. 독립 명령은 `report.md` 파일을 만들지 않지만, 출력의 `run: <실행_ID>` 줄에 있는 ID로 `<호출> report --run <실행_ID>`(또는 `status --run`, `feedback --run`)를 실행하면 병합할 브랜치를 포함한 보고서를 볼 수 있습니다. `git diff`로 검토한 뒤 직접 병합하세요.
- **`vote`, `panel`**: 독립 `panel`은 검토만 하고, 독립 `vote`도 일반 질문이면 답만 모읍니다. 이때는 브랜치를 만들거나 커밋하지 않으며, 커밋되지 않은 변경이 있어도 실행됩니다. 다만 `vote`에 `Deliverables`가 있는 작업 파일을 주면 채택된 답을 그 파일로 쓰므로 `refine`과 같은 규칙(깨끗한 작업 트리, 실행 브랜치에 커밋)을 따릅니다.
- **git 저장소가 아닌 폴더**: `refine`은 그 폴더의 파일을 직접 고칩니다. `compete`의 후보는 작업 폴더의 사본이 아니라 빈 폴더(`cand-<글자>/work`)에서 시작하며, 채택된 후보의 파일이 작업 폴더로 복사되어 같은 이름의 기존 파일을 덮어씁니다. 되돌릴 수 없으니 중요한 폴더는 먼저 백업하거나 git 저장소로 만드세요.

### 5.1 `single` (기본)

4장에서 설명한 기본 전략(실행 → 기계 검사 → 교차 리뷰 → 재시도)입니다. 통과 기준이 명확한 일반 코드·작업에 씁니다. 작업 파일에 `strategy:`를 적지 않으면 `single`이 적용됩니다.

### 5.2 `refine`

초안을 작성하고, 검사 후 반대 모델이 막는 결함을 지적(`critique-N.md`)하면 그 지적을 반영해 수정하는 과정을 최대 `rounds`회(기본 `3`) 반복합니다. 문서, 분석, 테스트가 없는 코드에 적합합니다.

작업 파일 프런트매터 설정:

```yaml
---
id: 010-migration-guide
strategy: refine
rounds: 3
---
```

독립 명령 실행:

```bash
<호출> refine TASK.md --workdir /path/to/repo --rounds 3
```

### 5.3 `vote`

같은 질문을 서로 볼 수 없는 독립 읽기 전용 세션 `samples`번(기본 `3`, `strong`과 `fast` 교대)에 물어 각자의 근거와 한 줄 답(`ANSWER: ...`)을 모읍니다. 전체 표본의 과반이 같은 답을 내면 통과하고, 합의가 없으면 실패(`합의 없음`)로 기록해 사람이 판단하도록 `answer.md`에 모든 답과 근거를 남깁니다. 원인 분석, 분류, 예/아니오 판단처럼 답이 짧은 질문에 씁니다.

작업 파일 프런트매터 설정:

```yaml
---
id: 011-timeout-cause
strategy: vote
samples: 3
---
```

독립 명령 실행:

```bash
<호출> vote TASK.md --workdir /path/to/repo --samples 3
```

### 5.4 `panel`

서로 다른 관점(기본 `correctness, edge-cases, simplicity`, `lenses` 옵션으로 변경 가능)을 맡은 리뷰어 여러 명을 동시에 실행해 `panel.md`에 결과를 합칩니다. 모든 관점이 `PASS`해야 통과합니다. 완료 전 집중 검토에 씁니다.

작업 파일 프런트매터 설정(작업 후 패널 리뷰):

```yaml
---
id: 012-auth-change
strategy: panel
lenses: correctness, edge-cases, simplicity
---
```

수정 없이 현재 작업 폴더를 검사·패널 리뷰만 하려면 프런트매터에 `review_only: 1`을 추가하거나 독립 명령을 실행합니다(독립 `panel` 명령은 `review_only=1`로 동작합니다).

```bash
<호출> panel TASK.md --workdir /path/to/repo
```

### 5.5 `compete`

후보 `candidates`개(기본 `2`)를 서로 다른 작업 공간(git 저장소면 `git worktree`, 아니면 별도 임시 폴더)에서 서로 다른 접근 지시와 교대 모델로 동시에 만듭니다. 먼저 기계 검사를 통과한 후보만 남기고, 통과 후보가 2개 이상이면 작성자 모델 이름을 가린 채 장단점 비교서(`comparison.md`)를 작성해 1개를 채택합니다. 설계 선택지가 여럿이거나 중요한 작업에 씁니다.

작업 파일 프런트매터 설정:

```yaml
---
id: 013-retry-design
strategy: compete
candidates: 2
pick: model
---
```

독립 명령 실행:

```bash
<호출> compete TASK.md --workdir /path/to/repo --candidates 2 --pick model
```

판정 모델이 아니라 사람이 직접 고르고 싶으면 `--pick human`(작업 파일에서는 `pick: human`)을 줍니다. 사람의 선택은 **통과한 후보(검사를 통과하고 실제 변경을 만든 후보)가 2개 이상일 때만** 적용됩니다.

- **통과한 후보가 2개 이상**: 아무것도 적용하지 않고 `comparison.md`(판정 모델의 추천 포함)와 후보별 결과물만 남깁니다. 결과물은 git 저장소면 `comparison.md`와 같은 폴더의 `cand-<글자>.patch` 파일, 일반 폴더면 `cand-<글자>/work` 폴더이고, 경로는 `comparison.md`의 후보 표에 적혀 있습니다. 고른 후보를 직접 반영합니다(패치는 저장소 루트에서 `git apply <패치 파일>`). 이 상태는 선택을 기다리는 것이지만 결과는 **실패**로 보고됩니다. 명령은 `failed (awaiting human pick)`을 출력하고 종료 코드 `1`로 끝나며, 대기열(`run`)에서는 작업 파일이 `queue/failed/`로 이동하고 이 작업을 `depends`로 기다리는 작업은 건너뜁니다.
- **통과한 후보가 정확히 1개**: 고를 것이 없으므로 `--pick human`이어도 그 후보를 자동으로 채택합니다. git 저장소에서는 실행 브랜치에 커밋되고, 일반 폴더에서는 후보의 파일이 작업 폴더로 복사되어 같은 이름의 기존 파일을 덮어씁니다.
- **통과한 후보가 없음**: `--pick` 값과 관계없이 아무것도 적용하지 않고 실패로 끝납니다.

---

## 6. Hermes로 야간 자동 실행하기

Hermes에 설치된 `llmmanager-run` 스킬은 `<호출> run`과 `<호출> report`만 실행하고 보고서를 요약해 전달합니다. Hermes가 작업 파일을 직접 고치거나 수동 재시도를 하지 않도록 제한합니다.

### 6.1 사전 조건

1. `<호출> install`로 `llmmanager-run` 스킬을 설치합니다.
2. 평소 `run`을 실행하는 폴더(체크아웃 폴더 등 `queue/`가 있는 폴더)에서 `<호출> run`이 손으로 한 번 정상 실행되는지 확인합니다.
3. **Hermes 게이트웨이가 실행 중이어야 합니다.** 게이트웨이가 60초마다 스케줄을 확인하므로 꺼져 있으면 예약 작업이 실행되지 않습니다.

### 6.2 예약 등록 및 관리

평일 밤 22시에 실행하도록 등록하는 예시입니다. `--workdir`에는 이미 존재하는 폴더의 절대 경로를 적어야 합니다.

```bash
hermes cron create "0 22 * * 1-5" "Run the llmmanager queue and relay the report." --skill llmmanager-run --workdir /absolute/path/to/llmmanager --name "llmmanager nightly" --timezone Asia/Seoul
```

여기서 `--workdir`는 작업할 프로젝트 저장소가 아니라 **평소 `<호출> run`을 실행하는 폴더**(`queue/`가 있는 곳)입니다. `llmmanager-run` 스킬은 옵션 없이 그 폴더에서 `<호출> run`만 실행합니다. 프로젝트 저장소를 적으면 도구 폴더의 대기열이 아니라 그 저장소 아래의 `queue/`를 실행합니다(호출 문자열이 도구 폴더를 가리키므로 실행은 되지만 그 저장소 폴더에 `queue/`와 `runs/`가 생깁니다). 작업할 프로젝트 저장소는 각 작업 파일의 `workdir:`에 적습니다.

예약 실행이 제한 시간이나 재부팅으로 강제 종료되어도 다음 예약 실행이 4.6절대로 스스로 복구하고 남은 작업을 이어서 실행합니다.

등록한 예약은 다음 명령으로 확인·시험·관리합니다.

```bash
hermes cron list
hermes cron status
hermes cron run "llmmanager nightly"
hermes cron runs "llmmanager nightly" --limit 20
hermes cron pause "llmmanager nightly"
hermes cron resume "llmmanager nightly"
hermes cron remove "llmmanager nightly"
```

예약 없이 한 번만 바로 돌려 보려면 같은 폴더(도구 폴더)로 이동한 뒤 `hermes -z`를 쓸 수 있습니다(단, `hermes -z`가 지시문에 적힌 스킬을 불러오는지는 사내 확인이 필요합니다). 자세한 예시는 `out/hermes/cron-examples.md`에 있습니다.

---

## 7. 피드백 루프 (`feedback`)

사내에서 쓰면서 겪은 문제를 정리해 도구 개선에 반영할 때 `feedback` 명령으로 텍스트 묶음을 만듭니다.

```bash
<호출> feedback --out feedback.txt
```

특정 실행을 지정하려면 `--run <실행_ID>`를 붙입니다. 실패 사유의 문장과 실패한 작업의 검사·오류 로그 끝부분까지 포함하려면 `--include-logs`를 명시적으로 추가합니다.

```bash
<호출> feedback --run 20261130-220000 --out feedback.txt --include-logs
```

`--out`을 생략하면 현재 폴더에 `feedback-<실행_ID>.txt`로 저장하고(실행 기록이 없으면 `feedback-norun.txt`), 저장한 파일 경로를 출력합니다.

`feedback`은 기본으로 `probe`와 같은 점검 요청을 두 모델 서버에 보내 그 결과를 묶음에 넣습니다. 서버가 응답하지 않으면 요청마다 30초씩 기다리므로 몇 분이 걸릴 수 있습니다. 모델 서버에 접속하지 않고 묶음만 만들려면 `--no-probe`를 붙입니다.

```bash
<호출> feedback --no-probe --out feedback.txt
```

**포함되는 내용**

- `llmmanager`, Python, OS, 설치된 에이전트 버전
- URL과 키를 뺀 `site.json` 요약(모델 ID, 컨텍스트·출력 한도, 추론 모드, 역할, 한도, 엔진 명령 틀)
- `probe` 결과(`--no-probe`를 주면 `(not collected)`로 표시). 묶음의 `== config checks ==` 칸은 이 버전에서 수집하지 않으므로 항상 `(not collected)`입니다.
- 지정한(또는 최근) 실행의 상태 집계와 작업 ID를 `task-1`, `task-2` 등으로 익명화한 `results.jsonl` 요약(상태, 전략, 시도별 모델·소요 시간·실패 종류). 실패 종류는 `check failed: command`, `review failed`, `agent timed out`처럼 정해진 표현으로만 적으며, 검사 명령이나 리뷰어가 쓴 문장은 들어가지 않습니다.

- 번역 프록시를 쓰는 사이트라면 `== translation proxy ==` 절(최근 7일): 별칭별 요청 수, 한국어 턴 비율, 번역 수·캐시 적중률·실패 수와 이유별 개수, 번역 시간 중앙값, 번역한 구간 수와 건너뛴 파일 파트 수, 답변 판정 분포, 붙잡기 시간, 교정 성공·실패, 중간 전환 수, 캐시 행 수와 파일 크기. `--include-logs`를 주면 로그의 오류 줄 끝부분이 더해집니다. 프록시 로그에 원문·번역문(`log_text`)이 있어도 묶음에는 넣지 않습니다.

**`--include-logs`를 줄 때만 포함되는 내용**

작업 내용이 섞일 수 있어 **기본으로 제외**하는 항목입니다.

- 시도마다 실패 사유의 첫 줄. 검사가 실패한 시도는 작업 파일에 적은 검사 항목(`Checks`의 명령줄 전체 또는 `Deliverables`의 파일 경로, 예: `check failed: command ...`)이, 리뷰가 실패한 시도는 리뷰어가 쓴 문장(예: `review failed: ...`)이 그대로 들어갑니다. 리뷰어 문장에는 파일 이름·줄 번호·코드 조각이 인용될 수 있습니다.
- 실패한 작업의 로그 끝부분(`checks.txt`, `stderr.log`). 검사 명령과 그 출력이 들어 있습니다.

**제외되거나 가려지는 내용**

- 작업 제목, 작업 본문, 프로젝트 소스 파일은 넣지 않습니다. 다만 `--include-logs`를 주면 위 두 항목을 통해 검사 명령, 검사 출력, 코드를 인용한 리뷰어 문장이 들어가므로, 그렇게 만든 묶음에는 작업 내용과 코드의 일부가 있다고 보고 읽어야 합니다.
- 서버 호스트 주소는 `<host>`, API 키 값과 `Authorization`/`Bearer` 토큰은 `<key>`, 사용자 홈 폴더 경로는 `~`로 가립니다.

**전달 전 주의:** 생성된 파일을 반드시 직접 열어 사내 반출 금지 정보가 남아 있지 않은지 확인하고, 필요한 부분만 남긴 뒤 전달하세요. 개선된 새 버전을 받으면 2.1절대로 `<호출> install`을 다시 실행하면 됩니다.

---

## 8. 사내에서 직접 확인해야 하는 항목

공개 문서만으로 확정할 수 없었던 항목입니다. `<호출> render`를 실행하면 현재 `site.json` 기준으로 확인해야 할 정확한 목록이 `out/INSTALL.md`의 "사내 확인 필요" 절에 정리됩니다.

**uv와 실행 환경**

- 사내 uv의 유무와 버전, uv가 cron·Hermes 게이트웨이·작업 스케줄러·OpenCode `!` 셸의 PATH에 있는지(절대 경로로 쓰더라도 그 경로가 같은지).
- `uv run --project`가 작업 폴더를 유지하는지, `--frozen`이 맞는 가상환경에서 네트워크 없이 도는지, 오프라인 설치 절차(휠 묶음·캐시)가 되는지, Python 3.14가 있는지.
- 체크아웃 폴더가 쓰기 가능한지(`.venv` 생성).
- OpenCode의 `!` 셸 주입이 Windows에서 쓰는 셸과 따옴표 처리. uv 경로에 공백이 있고 `!` 줄이 PowerShell로 실행되면 `/llmm-verify`가 실패할 수 있습니다. 그때는 `uv_path`를 공백 없는 경로로 바꾸세요(또는 uv를 그 경로에 설치).

**번역 프록시 (켠 경우)**

- `/v1/models`의 모양과 `max_model_len` 포함 여부, Hermes가 `127.0.0.1` 프록시를 로컬 엔드포인트로 분류하는지(64K 컨텍스트 검사)와 `model.context_length`를 우선하는지.
- Hermes에 cron 작업마다 모델·프로바이더를 덮어쓰는 문서화된 방법이 있는지. 없으면 `hermes_cron: "direct"`는 쓸 수 없으니 `"proxy"`로 바꿉니다. `"proxy"`일 때 systemd 사용자 단위·작업 스케줄러로 프록시를 상주시키는 절차가 되는지.
- 각 에이전트 입력창이 `!`로 시작하는 메시지를 먼저 가로채지 않고 `!en ` 그대로 사용자 메시지로 보내는지.
- OpenCode가 키 없는 프로바이더를 받아들이는지, 내장 하위 에이전트가 주 모델을 물려받는지, 각 에이전트의 스트림 유휴 시간 초과와 SSE 주석 줄(keep-alive) 처리.
- Nemotron이 지시만으로 한국어로 답하는 비율, 교정 빈도와 번역 품질, 부정 표지 검사의 오탐 비율(프록시 로그와 `feedback`으로 관찰).
- 긴 한국어 교정(재작성)이 `translation.answer.timeout_s`(교정 전체 마감 시간)에 걸려 잘리는지. 잘리면 이 값을 늘립니다.
- 에이전트가 도구 출력과 한국어 파일 내용을 한 텍스트 조각에 담아 보내면 그 파일 내용이 번역될 수 있습니다. 각 에이전트가 보내는 메시지 모양을 프록시 로그로 확인합니다.
- 사내 HTTP 프록시 환경변수가 모델 서버 호출에 끼어드는지, 모델 서버 앞에 이름 기반 역프록시·게이트웨이가 있는지, 프록시를 띄울 호스트가 여러 사용자가 쓰는 Linux 서버인지(포트 충돌).

**OmO Native**

- `~/.omo/agent/models.json`의 스키마가 공개 문서에 없어 자동 생성하지 않습니다. `omo setup`으로 등록하거나 수동 작성해야 합니다.
- `omo setup`이 OpenCode 2 형식의 `opencode.jsonc`를 정상적으로 읽는지 확인이 필요합니다.
- `omo.jsonc` 최상위의 `model_profile`과 `reasoning: "high"`가 실제 OmO Native에서 적용되는지 `omo doctor --models`로 확인하세요.
- `~/.agents/skills/`에 설치된 `llmm-*` 스킬이 OmO Native 스킬 목록에 한 번씩만 표시되고 중복 경고가 없는지 확인하세요.
- OmO Native의 무인 실행 명령은 문서에 없으므로 `llmmanager run`은 OpenCode만 호출합니다.

**OpenCode 2**

- `opencode run --format json`의 이벤트 JSON 구조와 종료 코드 동작은 공개 문서에 예시가 없습니다. `opencode run` 시험 호출이 실패하거나 출력 추출이 어긋나면 `site.json`의 `engines.opencode`에서 `command`나 `output`을 `"text"`로 조정합니다.
- `opencode.jsonc`의 `instructions` 경로에서 `~`가 홈 폴더로 풀리지 않으면 절대 경로로 바꿔야 합니다.
- `/llmm-verify`에서 `<호출> verify`가 종료 코드 `1`로 실패했을 때도 출력이 프롬프트에 그대로 주입되는지 확인이 필요합니다.

**Hermes**

- `delegation.*`, 두 번째 프로바이더의 `providers.<id>.*`, 리스트 값 `skills.external_dirs`는 `hermes config set`에서 키 이름이나 리스트 형식이 거부될 수 있습니다. `hermes config check`로 확인하고, 거부된 키는 `out/hermes/config.yaml`을 참고해 `~/.hermes/config.yaml`에 직접 넣습니다.
- `auxiliary.<task>.api_key`는 파일에 쓰지 않습니다. 환경변수가 보조 모델에 전달되지 않으면 해당 키를 수동으로 설정해야 합니다.
- Hermes의 메인 타임아웃과 도구 축소(`agent.disabled_toolsets`)는 자동 생성하지 않으므로 필요 시 사내에서 직접 조정합니다.
- `hermes -z` 단발 실행이 지시문에 적힌 스킬을 불러오는지 확인이 필요합니다.

---

## 9. 문제 해결

**Hermes가 `duplicate field reasoning_content`(HTTP 400)로 실패할 때**

예: `litellm.BadRequestError: ... Failed to deserialize the JSON body into the target type: duplicate field reasoning_content`

Hermes가 앞선 답의 추론 내용을 다음 요청에 다시 실어 보낼 때, 한 메시지에 `reasoning`과 `reasoning_content`를 함께 넣으면 일부 서버(LiteLLM 뒤의 추론 모델)가 같은 필드가 두 번 왔다고 거절합니다. 오류 위치가 수만 글자 뒤(`column 58391` 등)라면 대화 기록 안의 이전 답에서 난 것입니다.

1. 서버가 어떤 형식을 받는지 확인합니다. `<호출> probe`의 `reasoning_replay` 항목이 받는 필드와 거절하는 조합을 알려 줍니다.
2. 임시 조치: Hermes에서 모델을 다시 고르거나(`/model`) 새 세션을 시작합니다.
3. 원인 확인용 자료: 모델을 다시 고르기 전과 후의 `hermes config get model` 출력, 그리고 `HERMES_DUMP_REQUESTS=1`로 실행했을 때 실패한 요청의 assistant 메시지 하나를 `feedback` 묶음과 함께 보내 주세요. 어느 설정이 차이를 만드는지 확인해 설치 설정에 반영합니다.

**Git Bash/MSYS에서 `opencode run`이나 `omo run`이 작업 폴더로 이동하지 못할 때 (chdir 오류)**

Git Bash가 넘긴 `PWD` 환경 변수(`/d/work/...` 같은 MSYS 경로, 또는 실행을 시작한 폴더)를 에이전트가 작업 폴더로 쓰려다 실패한 것입니다. `llmmanager`가 띄우는 에이전트에는 `PWD`를 실제 작업 폴더의 Windows 경로로 바꿔 넘기므로 이 문제가 생기지 않습니다. Git Bash에서 직접 실행할 때는 `PWD`를 Windows 경로로 바꿔 실행하거나 PowerShell에서 실행합니다.

```bash
PWD="$(pwd -W)" opencode run "..."
```

**`probe`에서 `tools` 항목이 실패할 때**

서버가 구조화된 `tool_calls` 대신 일반 텍스트로 도구 호출을 돌려주고 있습니다. 서버 측에 자동 도구 호출 파서 옵션을 켜야 합니다(vLLM 예시: `--enable-auto-tool-choice --tool-call-parser ...`).

**`probe`에서 `models` 실패 또는 `context` 경고가 나올 때**

`probe` 출력에 표시된 실제 모델 ID와 `max_model_len`을 `site.json`에 반영한 뒤 `<호출> install`을 다시 실행합니다.

**`run` 시작 시 `site file changed since the last install` 또는 `OpenCode config not found`가 나올 때**

`site.json`을 고친 뒤 `install`을 다시 하지 않았거나 `opencode.jsonc`가 아직 설치되지 않았습니다.

```bash
<호출> install
```

를 실행한 뒤 `run`을 다시 돌립니다. 임시로 점검만 건너뛰려면 `--skip-preflight`를 씁니다.

**`<호출>`이 uv 오류로 실패할 때**

- *uv를 찾지 못함*(`command not found`, `No such file`): 호출 문자열의 uv 경로가 이 환경에 없습니다. 사이트 파일의 `uv_path`에 uv의 절대 경로를 적고 `render`와 `install`을 다시 실행합니다. `render`/`probe`가 uv를 절대 경로로 찾지 못했다고 경고했다면 이 경우입니다.
- *가상환경 없음*(치명 오류로 "uv 가상환경에서 실행하세요"): 도구 폴더에서 `uv sync --frozen`을 실행합니다. 에이전트용 파일에 적힌 호출 문자열대로 부르면 이런 일이 없으며, `python -m ...`으로 직접 부르면 이 오류가 납니다.
- *오프라인 동기화 실패*(`uv sync --frozen`이 패키지를 받지 못함): 1.1절의 오프라인 설치(uv 캐시 또는 휠 묶음)를 쓰고 `--offline`을 붙입니다. 이때도 `restore`는 `LLMM_ALLOW_NO_VENV=1`로 돌 수 있습니다.
- *`required-version` 불일치*(`Required uv version ...`): uv가 0.9보다 낮습니다. uv를 올립니다.
- *Python 3.14 없음*(오프라인에서 uv가 Python을 받으려다 실패): 3.14를 설치하거나 uv 관리 Python을 가져오고 `UV_PYTHON_DOWNLOADS=never`를 설정해 원인을 바로 봅니다.
- *경로에 공백이 있고 OpenCode의 `/llmm-verify`가 실패*: OpenCode가 `!` 줄을 PowerShell로 실행하면 따옴표 친 uv 경로가 명령으로 인식되지 않을 수 있습니다. `uv_path`를 공백 없는 경로로 바꾸세요.

**`site file not found: site.json`으로 실패할 때**

현재 폴더, `LLMMANAGER_SITE`, 도구 폴더 어디에도 사이트 파일이 없다는 뜻입니다(메시지에 찾아본 경로가 나옵니다). 체크아웃 폴더에 `site.json`을 만들거나 `LLMMANAGER_SITE`·`--site F`로 지정합니다. `site.json`을 프로젝트 저장소 안으로 복사하지는 마세요.

**프록시를 쓸 때 연결 오류가 나거나 번역이 안 될 때**

- `HTTP_PROXY`/`HTTPS_PROXY`가 설정된 환경에서는 에이전트의 `127.0.0.1` 요청이 사내 HTTP 프록시로 새어 연결 오류가 날 수 있습니다. 에이전트를 띄우는 환경에 `NO_PROXY=127.0.0.1,localhost`를 설정합니다.
- 에이전트가 연결 오류로 실패하면 프록시가 꺼져 있는 것입니다. `<호출> proxy --health`로 확인하고 `<호출> proxy`로 띄웁니다. 급하면 OpenCode에서 직접 주소 프로바이더(`corp`)의 모델을 고릅니다.
- 시작 시 포트가 이미 쓰인다는 오류(종료 코드 1)는 같은 포트에서 다른 프록시가 돌고 있다는 뜻입니다. 메시지의 사용자·지문을 보고, 여러 사용자가 쓰는 호스트라면 `translation.listen_port`를 사용자마다 다르게 합니다.
- 사이트를 고쳤는데 반영이 안 되면 `render` → `install` → 프록시 재시작을 했는지 확인합니다. `probe`가 지문이 다르다고 경고합니다.
- 터미널에 `입력 번역 실패(...) — 원문 전달` 경고가 반복되면 `<호출> proxy --check`로 번역기와 모델 서버를 확인합니다. 차단기가 열려 있으면 `input.breaker_s` 동안 번역을 시도하지 않고 원문을 통과시킵니다.
- 잘못된 번역이 계속 나오면 `<호출> proxy cache --show`로 찾아 `--forget`으로 지웁니다.
- 긴 한국어 답변의 교정이 중간에 잘리면 `translation.answer.timeout_s`(교정 전체 마감 시간)를 늘립니다.
- 에이전트가 읽은 한국어 파일 내용이 영어로 바뀌어 모델에 갔다면, 그 에이전트가 도구 출력과 파일 내용을 한 텍스트 조각에 담아 보내는 것입니다. 프록시 로그로 메시지 모양을 확인합니다.

**`run`이 저장소의 모든 작업을 건너뛰고 종료 코드 `1`로 끝날 때 (`work folder has uncommitted changes` 또는 `llmmanager/...` 브랜치 거부)**

통과한 작업 없이 1개 이상이 건너뛰어지면 `run`은 종료 코드 `1`로 끝납니다. 작업 저장소에서 `git status`와 `git branch --show-current`를 실행해 원인을 가립니다.

- 현재 브랜치가 이전 강제 종료 실행이 남긴 `llmmanager/...` 브랜치여서 거부되었다면 4.6절의 복구 절차대로 남은 변경을 확인·정리하고 `git checkout <원래 브랜치>`로 돌아간 뒤 다시 실행합니다(끊긴 대기열 실행은 처음 실행한 폴더에서 `run`을 다시 실행하면 스스로 복구합니다).
- 추적되지 않은 `site.json`이 저장소 안에 있으면 커밋하지 말고 지웁니다. 체크아웃 폴더의 `site.json`을 자동으로 찾습니다(1.8절).
- 그 밖의 경우에는 변경을 커밋하거나 정리한 뒤 다시 실행합니다.

**`run` 시작 시 `another run is in progress` 오류가 나올 때**

같은 `runs/` 폴더에서 이미 다른 `run` 프로세스가 실행 중입니다(종료 코드 `2`). 먼저 시작한 실행이 끝날 때까지 기다린 뒤 다시 실행하세요.

**전략 명령(`compete`, `refine`, `vote`, `panel`)이 종료 코드 `2`로 바로 실패할 때**

- 지정한 작업 폴더(`--workdir` 또는 `workdir:`)가 존재하지 않으면 거부됩니다. 경로 오타를 확인하세요.
- 입력 파일에 프런트매터(`---`)나 `## Goal`/`## Checks` 같은 작업 섹션이 있는데 형식 오류가 있으면 일반 요청으로 감싸지 않고 오류를 출력합니다. 메시지에 나열된 형식 문제를 고친 뒤 다시 실행하세요.

**`install`이 `opencode.jsonc`나 `omo.jsonc`를 건너뛸 때**

기존 파일에 JSON/JSONC 문법 오류가 있어 덮어쓰지 않고 보호한 것입니다. 해당 파일의 문법을 고치거나 직접 백업한 뒤 삭제하고 `<호출> install`을 다시 실행합니다.

**`install`이 특정 에이전트를 통째로 건너뛸 때**

해당 에이전트의 설정 폴더(`~/.config/opencode`, `~/.hermes`, `~/.omo`)가 아직 없어 미설치로 판단한 것입니다. 그 에이전트를 한 번 실행해 초기 설정 폴더를 만들거나 폴더를 생성한 뒤 `install`을 다시 실행합니다.

**`command not found: opencode` 등 실행 파일을 찾지 못할 때**

해당 에이전트 CLI가 `PATH`에 있는지 터미널에서 직접 확인합니다. Windows에서 npm으로 설치한 `.cmd`/`.bat` 래퍼는 `llmmanager`가 `PATH`에서 자동으로 찾지만, `PATH`에 없는 위치에 설치되어 있다면 `site.json`의 `engines.opencode.command` 첫 항목에 실행 파일의 전체 경로를 적습니다.

**작업 파일이 실행되지 않거나 형식 오류가 날 때**

`run` 또는 `plan`이 출력하는 오류 메시지에 파일 이름과 누락된 항목이 모두 나열됩니다. `## Goal`이 비어 있지 않은지, `Checks`가 없으면 `Criteria`가 있는지, 프런트매터에 오타 키가 없는지 고친 뒤 `queue/ready/`에 둡니다.

**검사 명령이 멈추고 `timed out`으로 실패할 때**

검사 명령이 사용자 입력을 기다리거나 서버를 띄운 채 종료되지 않으면 제한 시간(`check_timeout_s`) 후 프로세스 트리가 강제 종료되고 실패 처리됩니다. 반드시 스스로 종료되는 단일 명령으로 바꾸고, 원래 오래 걸리는 테스트라면 `site.json`의 `limits.check_timeout_s`를 늘립니다.

**설치 후 에이전트가 이상하게 동작할 때**

```bash
<호출> restore
```

로 직전 백업 상태로 되돌린 뒤 `<호출> feedback --out feedback.txt`로 상태를 모아 원인을 확인합니다.
