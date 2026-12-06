# 변경 기록

## 미출시

- **업그레이드 후 재생성 필요**: 호출 문자열이 uv 기준으로 바뀌어 사이트 지문이 달라졌습니다. 새 버전을 받은 뒤 `uv sync --frozen`, `render`, `install`을 다시 실행하세요. 하지 않으면 `run`의 `preflight`가 낡은 설치 파일이라며 멈춥니다. 번역 프록시를 쓴다면 `install` 뒤에 프록시를 다시 시작합니다.
- **uv 가상환경 실행으로 통일**: 생성되는 모든 파일(OpenCode 명령, Hermes 스킬, OmO `SETUP.md`, 작업 규약, 공용 스킬)이 `uv run --project <도구 폴더> --frozen llmmanager` 호출을 씁니다. `pip install -e .`와 `PYTHONPATH` 안내를 없앴습니다. 사이트 파일에 `uv_path`와 `invocation`이 생겼습니다. `uv.lock`과 `.python-version`(3.14)을 커밋하고 `required-version = ">=0.9"`를 적었습니다. 이 도구는 이제 `httpx`, `starlette`, `uvicorn`을 제3자 의존성으로 가지며(번역 프록시용), "표준 라이브러리 전용"이 아닙니다.
- **한국어 입력 번역 프록시(선택)**: 사이트 파일의 `translation` 절(기본 꺼짐)과 `proxy`, `proxy cache` 명령. 대화형 에이전트의 한국어 입력을 영어로 번역해 모델에 보내고 영어 답을 한국어로 바로잡습니다. 메시지 맨 앞의 `!en `으로 그 턴만 영어 답을 받을 수 있고, `probe`와 `feedback`이 프록시 상태를 보여 줍니다. 하네스 경로(`run`, `plan`, 전략 명령)는 프록시를 쓰지 않습니다.
- **INSTALL.md 개편**: "사용 전 준비"를 uv 기준으로(최소 uv 버전, `uv sync --frozen`, `--no-editable` 금지, 오프라인 절차), "업그레이드" 절, 프록시를 켠 사이트의 "번역 프록시" 절, "되돌리기"의 `LLMM_ALLOW_NO_VENV=1` 안내를 추가했습니다.
- **가상환경 밖 복구**: `LLMM_ALLOW_NO_VENV=1`을 설정하면 `restore`와 `--version`만 uv 가상환경 밖에서도 실행됩니다.
- **오프라인 묶음 스크립트**: `scripts/make-offline-bundle.py`가 Windows와 Linux용 휠과 `setuptools`를 한 폴더에 받습니다(`--dry-run`으로 명령만 확인).
- **Hermes 첫 연결 실패 대응**: Hermes 설정에 `model.api_mode: chat_completions`를 추가했습니다(`hermes model`이 쓰는 값). `probe`에 `reasoning_replay` 점검을 추가해 서버가 이전 답의 추론 필드(`reasoning`, `reasoning_content`, 둘 다)를 받는지 확인합니다.
- **Python 3.14 이상 필요**: `requires-python`을 3.14로 올렸습니다. 3.14 미만에서는 명령이 오류로 끝나고, free-threaded 빌드에서는 경고합니다.
- **ruff·ty 기본 적용**: `pyproject.toml`에 ruff(줄 길이 120, pyupgrade·bugbear·import 정렬)와 ty 설정을 넣고 저장소 전체가 두 검사를 통과하게 했습니다. 예외를 바꿔 다시 던질 때 원래 예외를 연결합니다.
- **`llmm-draft` 스킬 추가**: 작업 전에 요청 문서를 사용자와 함께 씁니다. 빈 곳은 한 번에 하나씩 묻고, 승인 후 `plan`으로 넘깁니다. OpenCode `/llmm-spec`도 빈 곳을 먼저 묻습니다.
- **OmO Native 스킬 중복 경고 해소**: 공용 스킬을 `~/.omo/agent/skills/`에 더 이상 복사하지 않습니다. 이전 버전의 사본은 재설치 때 지워집니다.
- **Git Bash/MSYS chdir 오류 수정**: 에이전트를 띄울 때 `PWD`를 작업 폴더의 네이티브 경로로 바꾸고 `OLDPWD`를 지웁니다.
- **`AGENTS.md` 틀 규칙 추가**: Python은 3.14 이상 GIL 빌드(free-threaded 제외), ruff·ty 검사 기본, 하위 에이전트는 약 8개 병렬. `llmm-split`은 서로 다른 파일을 바꾸는 작업을 병렬로 돌 수 있게 `depends` 없이 둡니다.

## 0.1.0 (2026-11-30)

초기 릴리스입니다. (당시) Python 3.9 이상, 표준 라이브러리 전용으로 Windows와 Linux에서 동작합니다.

- **패키지 설치 및 사이트 파일 탐색**: `pyproject.toml`(`pip install -e .` 및 `llmmanager` 명령 제공), `--site` 생략 시 현재 폴더의 `site.json` → `LLMMANAGER_SITE` → 패키지 옆 `site.json` 순 자동 탐색.
- **사이트 파일 및 엔드포인트 점검 (`probe`)**: `site.json` 모델·역할·한도·경로 검증, `/models`·대화·구조화 도구 호출·추론 전환·이미지 입력 점검.
- **에이전트 설정 생성 (`render`)**: OpenCode 2(`opencode.jsonc`, 작업 규약, 에이전트 3종, 슬래시 명령 4종), Hermes(`config.yaml` 설정 목록, `llmmanager-run` 스킬, cron 예시, `SOUL` 추가문), OmO Native(`omo.jsonc`, `SETUP.md`), 공용 스킬 8종, 프로젝트 `AGENTS.md` 틀, `INSTALL.md` 생성.
- **안전 설치 및 복원 (`install`, `restore`)**: 설치 전 자동 백업, 전용 파일 교체 및 삭제, 공유 JSON/JSONC 키 병합, `hermes config set` 적용, `--dry-run`, `--only`, 설치 기록(`manifest.json`) 관리, `pre-restore` 안전 백업 및 복원.
- **대기열 실행 하네스 (`plan`, `run`, `verify`, `status`, `report`)**: Markdown 작업 파일 파싱·검증, `draft`/`ready`/`done`/`failed` 대기열 관리, 프로세스 트리 강제 종료 타임아웃, 기계 검사 및 반대 모델 교차 리뷰, 재시도, git 실행 브랜치(`llmmanager/<실행 ID>`)·커밋·패치 롤백·자동 exclude·`run.lock` 동시 실행 방지·강제 종료 후 `interrupted-<n>.patch` 복구 및 `original_refs`/`left_on_run_branch` 기록·잔류 `llmmanager/...` 브랜치 거부, 한국어 보고서 생성.
- **품질 향상 전략 (`single`, `refine`, `vote`, `panel`, `compete`)**: 작업 파일 전략 지정 및 독립 CLI 실행(유효한 작업 파일만 작업으로 처리, 미존재 작업 폴더 거부), 대응 스킬 제공.
- **피드백 묶음 (`feedback`)**: 버전·설정 요약·점검 결과·익명화된 실행 기록 수집 및 호스트·API 키·홈 경로 마스킹(실패 사유 문장과 실패 로그는 `--include-logs` 지정 시에만 포함, `--no-probe`로 모델 서버 점검 생략).
- **문서**: [README.md](README.md), [docs/usage-ko.md](docs/usage-ko.md).
