# llmmanager

사내에서 자체 호스팅하는 약한 모델 두 개(`strong`, `fast`)와 에이전트 세 종(Hermes, OpenCode 2, OmO Native)을 함께 쓰기 위한 설정 생성기이자 범용 작업 실행 하네스입니다.

하나의 사이트 파일(`site.json`)에서 세 에이전트의 설정·프롬프트·명령·스킬을 생성하고 재설치할 수 있습니다. 작업 실행 시에는 "토큰으로 품질을 산다"는 원칙에 따라 작업을 작게 쪼개고, 매번 새 세션으로 실행한 뒤, 모델의 완료 선언이 아니라 기계 검사와 반대 모델의 교차 리뷰로 통과 여부를 판정합니다.

## 요구 사항

- [uv](https://docs.astral.sh/uv/) 0.9 이상. llmmanager는 항상 uv 가상환경(`.venv`)에서 실행됩니다. 제3자 패키지는 `httpx`, `starlette`, `uvicorn`만 씁니다(번역 프록시용).
  - Python 3.14 이상, free-threaded가 아닌 표준(GIL) 빌드. `.python-version`을 보고 uv가 고르므로 따로 맞출 것은 없지만, 오프라인 사내에는 3.14가 미리 있어야 합니다.
  - 3.14보다 낮으면 명령이 오류로 끝나고, free-threaded 빌드면 경고를 냅니다.
- Windows 또는 Linux
- 사내 OpenAI 호환 모델 서버(예: vLLM) 및 사용할 에이전트(OpenCode 2, Hermes, OmO Native 중 설치된 것)

## 빠른 시작

아래에서 `<호출>`은 uv로 llmmanager를 부르는 문자열이며, `render`가 만드는 `out/INSTALL.md`에 사이트에 맞는 절대 경로 형태로 적힙니다.
체크아웃 폴더(`pyproject.toml`이 있는 곳)에서는 `uv run --frozen llmmanager`로 줄여 쓸 수 있고, 다른 폴더에서는 `uv run --project /path/to/llmmanager --frozen llmmanager`처럼 도구 폴더를 가리킵니다.

```bash
uv sync --frozen
cp site.example.json site.json
# site.json에 사내 서버 주소, 모델 ID, 컨텍스트 한도, API 키 환경변수 이름을 적습니다.
uv run --frozen llmmanager probe
uv run --frozen llmmanager render
uv run --frozen llmmanager install --dry-run
uv run --frozen llmmanager install
# OmO Native를 쓴다면 omo setup으로 모델을 먼저 등록하고 omo doctor --models로 확인합니다.
# 작업 파일(.md)을 queue/ready/에 넣은 뒤 실행합니다.
uv run --frozen llmmanager run
uv run --frozen llmmanager report
```

Windows PowerShell에서는 `cp` 대신 `Copy-Item site.example.json site.json`을 사용합니다.

`uv sync --frozen`은 `uv.lock`대로 가상환경을 만듭니다. `--no-editable`은 쓰지 마세요(도구 폴더를 찾지 못합니다). 인터넷이 막힌 사내에서는 [오프라인 설치](docs/usage-ko.md)(`scripts/make-offline-bundle.py`로 만든 묶음 또는 uv 캐시)를 씁니다. `<호출> --version`이 버전을 출력하면 준비된 것입니다.

`--site`를 생략하면 현재 폴더의 `site.json`, `LLMMANAGER_SITE` 환경변수에 적은 파일, `llmmanager` 패키지 옆(체크아웃 폴더)의 `site.json` 순으로 찾으므로 프로젝트 폴더에서도 `--site` 없이 실행할 수 있습니다. `queue/`와 `runs/`는 명령을 실행한 폴더 아래에 만들어지며, 대기열 작업 파일에는 작업할 프로젝트 폴더를 `workdir:`에 절대 경로로 적는 것을 권장합니다.

## 업그레이드

```bash
git pull
uv sync --frozen
uv run --frozen llmmanager render
uv run --frozen llmmanager install
```

생성 형식과 호출 문자열이 바뀌면 사이트 지문이 달라지므로 `render`와 `install`을 다시 해야 합니다(안 하면 `run`의 `preflight`가 멈춥니다). 번역 프록시를 쓴다면 `install` 뒤에 프록시를 다시 시작합니다.

## 명령 목록

| 명령 | 하는 일 |
|---|---|
| `<호출> probe [--site F] [--timeout N] [--json]` | `site.json`의 모델 엔드포인트(모델 ID, 컨텍스트, 도구 호출, 추론 전환, 이미지)를 점검합니다. |
| `<호출> render [--site F] [--out DIR]` | 세 에이전트의 설정, 프롬프트, 스킬, `INSTALL.md`를 출력 폴더(기본 `out/`)에 생성합니다. |
| `<호출> install [--site F] [--dry-run] [--only opencode,hermes,omo,skills]` | 기존 설정을 백업한 뒤 생성된 설정을 홈 폴더에 안전하게 설치·병합합니다. |
| `<호출> restore [--site F] [--list] [--backup NAME]` | 설치 전 백업으로 설정 파일을 되돌립니다. |
| `<호출> plan REQUEST.md [--site F] [--workdir DIR]` | 요청 문서를 작업 파일 초안으로 분할해 `queue/draft/`에 저장합니다. |
| `<호출> run [--site F] [--only ID ...] [--base REF] [--skip-preflight] [--stop-on-failure]` | `queue/ready/`의 작업을 순서대로 실행·검사·교차 리뷰·재시도하고 보고서를 만듭니다. |
| `<호출> verify TASK.md [--site F] [--workdir DIR]` | 에이전트 실행 없이 작업 파일의 산출물(`Deliverables`)과 검사 명령(`Checks`)만 확인합니다. |
| `<호출> status [--site F] [--run ID]` | 최근 또는 지정한 실행의 상태와 통과·실패 건수를 출력합니다. |
| `<호출> report [--site F] [--run ID]` | 최근 또는 지정한 실행의 한국어 결과 보고서(`report.md`)를 출력합니다. |
| `<호출> feedback [--site F] [--run ID] [--out FILE] [--include-logs] [--no-probe]` | 호스트와 키를 가린 개선용 피드백 묶음을 만듭니다(`--include-logs`로 실패 로그 포함, `--no-probe`로 서버 점검 생략). |
| `<호출> compete TASK.md [--site F] [--workdir DIR] [--candidates N] [--pick model\|human]` | 후보 N개를 병렬로 만들어 검사 통과 후보끼리 비교한 뒤 하나를 고릅니다. |
| `<호출> refine TASK.md [--site F] [--workdir DIR] [--rounds N]` | 초안 작성, 반대 모델 결함 지적, 수정을 최대 N회 반복합니다. |
| `<호출> vote TASK.md [--site F] [--workdir DIR] [--samples N]` | 짧은 답이 필요한 질문을 독립 세션 N번에 물어 과반 일치 여부를 판정합니다. |
| `<호출> panel TASK.md [--site F] [--workdir DIR]` | 여러 관점의 리뷰어를 동시에 돌려 완료 전 검토 결과를 모읍니다. |
| `<호출> proxy [--site F] [--host H] [--port N] [--check \| --health]` | 한국어 입력을 영어로 번역해 모델에 보내고 답을 한국어로 맞추는 로컬 프록시를 띄웁니다(`translation.enabled`일 때). `--check`는 설정·upstream·번역기를 점검하고, `--health`는 떠 있는 프록시 상태만 확인합니다. |
| `<호출> proxy cache [--site F] (--stats \| --show X \| --forget X \| --clear)` | 프록시의 번역 캐시를 조회·삭제합니다. |
| `<호출> version` | 현재 `llmmanager` 버전을 출력합니다. |

## 한국어 입력 번역 프록시 (선택)

모델이 영어 입력에 더 강하면 사이트 파일의 `translation.enabled`를 `true`로 켭니다. 대화형 에이전트(OpenCode, Hermes, OmO Native)의 요청이 로컬 프록시(`<호출> proxy`)를 지나면서 한국어 입력은 영어로 번역되고, 답이 영어이면 한국어로 바로잡힙니다. `render`와 `install` 뒤에 프록시를 띄워야 하며, `<호출> proxy --check`로 먼저 점검합니다. 하네스 경로(`run`, `plan`, 전략 명령)는 프록시를 쓰지 않습니다. 설정 키와 운영 방법은 [docs/usage-ko.md](docs/usage-ko.md)의 번역 프록시 절과 생성된 `INSTALL.md`를 보세요.

## 알려진 한계

- 이 도구는 사내 실서버와 실에이전트 없이 로컬 가짜 서버·가짜 에이전트로만 검증했습니다. 설치 후 반드시 `probe`와 각 에이전트의 확인 명령을 실행해야 합니다.
- OmO Native는 무인 실행 명령과 `models.json` 형식이 공식 문서에 없어, 하네스가 직접 호출하지 않으며 `models.json`도 생성하지 않습니다.
- 일부 Hermes 설정 키는 공식 문서에서 확정하지 못해 `out/INSTALL.md`의 "사내 확인 필요" 목록에 표시했습니다.
- 대화형 사용 시 작업 규약은 프롬프트 권고이므로 약한 모델이 어길 수 있습니다. 기계 검사와 교차 리뷰를 강제하려면 대기열(`run`)이나 `verify`를 사용하세요.

## 문서

- [전체 사용 안내 (docs/usage-ko.md)](docs/usage-ko.md): 처음 설치부터 재설치, 대화형·대기열 사용, 전략, Hermes 야간 실행, 피드백, 문제 해결까지
- [설계 문서](docs/superpowers/specs/2026-11-30-weak-model-agent-harness-design.md): 설계 의도와 구조
- [변경 기록 (CHANGELOG.md)](CHANGELOG.md): 버전별 변경 사항

## 개발

llmmanager를 고칠 때는 uv 가상환경에서 ruff와 ty 검사를 기본으로 통과시킵니다. 설정은 `pyproject.toml`에 있습니다.

```bash
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen ty check
uv run --frozen python -m unittest discover -s tests -t .
```

네 명령 모두 종료 코드 0이어야 커밋합니다.
