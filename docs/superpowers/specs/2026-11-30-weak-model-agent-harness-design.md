# 저지능 사내 모델용 에이전트 설정 + 범용 하네스 설계

작성일: 2026-11-30 · 상태: 승인됨 (2026-11-30)

## 1. 의도

사내에서 쓸 수 있는 모델은 Nemotron 3.5 Super VL과 Gemma 4 26B(Thinking 비활성) 두 개뿐이다.
토큰은 무제한이지만 지능이 부족하다. 에이전트는 Hermes, OpenCode 2, OmO Native 세 개를 쓴다.

원하는 것은 두 가지다.

1. 세 에이전트를 이 두 모델에 맞게 최적화한, 사내에서 그대로 쓸 수 있는 설정.
2. 작업 종류가 다양하므로, 코드에 한정되지 않는 범용 방법론을 구현한 하네스.

방법론의 핵심은 "토큰으로 지능을 산다"이다. 작업을 작게 쪼개고, 매번 새 세션으로 실행하고,
완료 여부를 모델의 말이 아니라 기계 검사와 다른 모델의 리뷰로 판정하고, 실패하면 정해진 횟수만 다시 시킨다.

## 2. 목표 / 비목표 / 반목표

**목표**

- 사이트 정보 파일 하나(엔드포인트, 모델 ID, 컨텍스트 한도)만 채우면 세 에이전트의 설정 파일이 모두 생성된다.
- 사내 서버의 실제 값(모델 ID, 컨텍스트 한도, 도구 호출 동작)을 점검하는 명령이 있다.
- 코드, 문서, 분석 등 종류와 무관하게 작업을 파일로 정의하고 무인으로 실행·검증·재시도·보고할 수 있다.
- Windows와 Linux 양쪽에서 추가 설치 없이 돈다.

**비목표 (1차 버전)**

- 여러 설정 조합의 성적을 자동 비교하는 명령. 결과를 기계가 읽을 수 있게 남기는 데까지만 한다.
- OmO Native를 하네스가 직접 호출하는 것. 문서화된 무인 실행 명령이 없다.
- 웹 UI.

**반목표 (동작해도 실패로 보는 것)**

- 검증 없이 "완료"로 표시되는 작업이 하나라도 생기는 것.
- 모델이 무한 반복하며 밤새 도는 것.
- 사용자의 저장소에서 사용자가 만든 변경을 지우는 것.
- 확인되지 않은 설정 키를 확인된 것처럼 넣는 것.

## 3. 제약과 확인된 사실

조사일은 2026-11-30이다. 아래는 공식 문서에서 확인한 내용이며, "미확인"은 문서에서 찾지 못한 것이다.

### 모델

| | Nemotron 3.5 Super VL | Gemma 4 26B A4B |
|---|---|---|
| 규모 | 120B, 12B 활성 | 25.2B, 3.8B 활성 |
| 컨텍스트 | 최대 1M (배포 설정에 따라 더 작음) | 256K |
| 입력 | 텍스트, 이미지, 영상. 서버 예시는 요청당 이미지 1장 | 텍스트, 이미지 |
| 권장 샘플링 | temperature 1.0, top_p 0.95 | temperature 1.0, top_p 0.95, top_k 64 |
| 추론 전환 | `chat_template_kwargs.enable_thinking`, 중간 단계는 `medium_effort` 추가 | 사내 정책상 꺼짐 |
| vLLM 도구 호출 | `--enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser nemotron_v3` | `--enable-auto-tool-choice --tool-call-parser gemma4` |
| 공개 성적 | SWE-bench Verified 71.10, Terminal-Bench 2.1 60.67 | LiveCodeBench v6 77.1%, Tau2 68.2% |

- Gemma 4는 이전 턴의 사고 내용을 대화 기록에 남기지 말라고 문서가 명시한다.
- 사내 서버의 실제 모델 ID, 컨텍스트 한도, 엔드포인트 주소, 두 모델이 같은 주소인지 여부는 알 수 없다.

### OpenCode 2

- 설정은 `opencode.jsonc`, 키는 `providers`, `agents`, `permissions`, `compaction`이다.
- OpenAI 호환 서버는 `package: "@opencode/ai/providers/openai-compatible"`와 `settings.baseURL`로 정의한다.
- 모델마다 `modelID`, `capabilities`(tools, input, output, reasoning), `limit`(context, output), `body`, `variants`를 둔다.
- 미등록 모델은 컨텍스트 200000으로 가정되므로 실제 값을 반드시 적어야 한다.
- 에이전트의 `request` 블록은 아직 요청에 반영되지 않는다. temperature 등은 모델 또는 변형(variant)의 `body`에 둔다.
- 에이전트 필드: `description`, `mode`, `model`, `system`, `permissions`, `steps`, `hidden`, `disabled`.
- 내장 에이전트: `build`, `plan`, `general`, `explore`와 숨김 에이전트 `compaction`, `title`, `summary`.
- 권한은 `{action, resource, effect}` 규칙의 목록이고 마지막에 일치한 규칙이 이긴다.
- 무인 실행: `opencode run`에 `--model`, `--agent`, `--format json`, `--file`, `--session`, `--continue`, `--auto`가 있다.
- 종료 코드 동작은 미확인이다.

### Hermes

- 설정은 `~/.hermes/config.yaml`. 에이전트 사용에는 컨텍스트 64,000 토큰 이상이 필요하다.
- 여러 엔드포인트는 최상위 `providers:` 맵에 이름을 붙여 정의한다. 필드명이 문서 간에 다르게 적혀 있어 `hermes config check`로 확인해야 한다.
- `auxiliary:` 아래에 보조 작업(vision, web_extract, compression, session_search, title_generation 등)별 모델을 둔다.
- 요약 모델의 컨텍스트는 메인 모델보다 작으면 안 된다. 작으면 요약이 실패하고 중간 대화가 버려진다.
- 컨텍스트가 512K 미만인 모델은 압축 임계값이 0.75로 고정된다.
- temperature 설정 키와 출력 토큰 상한 키는 없다. 서버 쪽 기본값이 적용된다.
- `agent.max_turns`의 기본값은 문서 간에 다르다(500 또는 무제한). 명시적으로 지정한다.
- `delegation:`에 하위 에이전트용 모델과 `max_iterations`가 있다.
- 예약 실행: `hermes cron create "<일정>" "<지시>" --skill <이름> --workdir <경로>`. 게이트웨이가 떠 있어야 한다.
- 기본 포함된 opencode 스킬의 내용은 가져오지 못했다.

### OmO Native

- 설정은 `~/.omo/omo.jsonc`와 프로젝트의 `.omo/omo.jsonc`.
- 사용자 정의 프로바이더는 `~/.omo/agent/models.json`에 선언하지만 키 이름이 문서에 없다. `omo setup`으로 등록해야 한다.
- 내장 에이전트는 `explore`, `librarian`, `plan-consultant`, `plan-reviewer`와 리뷰어 3종이다.
- 내장 카테고리는 `architect`, `visual-engineering`, `ultrabrain`, `deep-low`, `deep-high`, `artistry`, `quick`,
  `unspecified-low`, `unspecified-high`, `writing`이다.
- 기본 모델 체인이 전부 Claude, GPT, Gemini 등이라, 재정의하지 않으면 모든 카테고리와 에이전트를 쓸 수 없다.
- 재정의는 `agents.<이름>.model` 또는 `models`(순서 있는 체인), `categories.<이름>.model` 또는 `models`로 한다.
- 문서는 지원 목록 밖의 모델을 메인 에이전트로 쓰는 것을 지원하지 않는다고 적는다. 전용 프롬프트 없이 일반 프롬프트로 돈다.
- 동시 실행은 `task.default_concurrency`. 확인은 `omo doctor --models`.
- 무인 실행 명령은 문서에 없다.

### 환경

- 이 저장소가 있는 PC와 사내 환경은 전혀 다르다. 이 PC의 정보로 추정하지 않는다.
- 사내 모델과 에이전트에 접속할 수 없으므로, 여기서는 가짜 에이전트 명령과 가짜 서버로만 검증한다.

## 4. 접근 방식

| 방식 | 내용 | 얻는 것 | 잃는 것 |
|---|---|---|---|
| A. 설정 묶음 + 지침서 | 설정 파일과 AGENTS.md·스킬만 제공하고 사람이 운용 | 가장 단순 | 방법론 준수를 약한 모델의 지침 이행에 맡김. 기계 판정 없음 |
| **B. 결정적 실행기 + 설정 생성기 (선택)** | Python 실행기가 작업을 하나씩 OpenCode에 넘기고 검사·리뷰·재시도. 사이트 파일 하나에서 세 설정 생성 | 판정과 흐름 제어가 코드에 있어 모델 지능에 덜 의존 | 작업 파일을 써야 하고 코드가 생김 |
| C. Hermes 안에서 전부 | Hermes 스킬과 위임 기능으로 Hermes가 총괄 | 추가 코드 없음 | 약한 모델이 총괄 자리에 앉아 오류가 층마다 누적 |

**B를 선택한다.** 사용자가 방식 결정을 맡겼고, 이것은 작성자의 판단이다.
약한 모델에서 가장 믿기 어려운 부분이 "다 됐는지 판단"과 "다음에 뭘 할지 결정"인데, B만 이 둘을 모델 밖으로 뺀다.
A의 산출물(AGENTS.md, 에이전트 프롬프트, 스킬)은 B의 생성물에 포함된다.

## 5. 설계

### 5.1 구성

Python 표준 라이브러리만 쓰는 패키지 `llmmanager`. Python 3.9 이상. 실행은 `python -m llmmanager <명령>`.

| 명령 | 하는 일 |
|---|---|
| `probe` | 사이트 파일의 엔드포인트를 점검하고 실제 값을 출력 |
| `render` | 사이트 파일에서 세 에이전트의 설정과 설치 안내를 생성 |
| `plan` | 큰 요청을 작업 파일 여러 개로 쪼개 대기열에 초안으로 저장 |
| `run` | 대기열의 작업을 실행·검증·재시도 |
| `status` / `report` | 실행 상태 조회, 결과 보고서 생성 |

### 5.2 사이트 파일 (`site.json`)

유일한 입력이다. 예시 파일 `site.example.json`을 함께 제공한다.

- 모델 두 개 각각: 별칭(`strong`, `fast`), 엔드포인트 주소, API 키를 담은 환경변수 이름, 서버의 모델 ID,
  컨텍스트 한도, 출력 한도, 이미지 입력 여부, 추론 전환 가능 여부.
- 역할 배치: 아래 5.4의 표가 기본값이며 역할별로 바꿀 수 있다.
- 한도: 작업당 최대 시도 횟수(기본 3), 단계별 제한 시간, 에이전트 스텝 상한, 동시 실행 수.
  동시 실행 수는 생성되는 설정(OmO의 `task.default_concurrency`, Hermes의 하위 에이전트 동시 수)에만 쓰인다.
  실행기 자체는 작업을 엄격히 하나씩 순서대로 돌린다.
- 엔진 명령 틀: OpenCode 호출 명령줄을 인자 목록으로 둔다. 사내 버전의 플래그가 다르면 여기만 고친다.
- 설치된 OpenCode 설정 파일의 경로(기본 `~/.config/opencode/opencode.jsonc`). 5.7의 사전 점검에 쓴다.

API 키는 파일에 직접 쓰지 않고 환경변수 이름만 적는다.

### 5.3 `probe`

모델마다 차례로 점검하고 결과를 표로 출력한다. 실패해도 나머지 점검은 계속한다.

1. `/models` 응답에서 모델 ID 목록과, 있으면 `max_model_len`을 읽는다.
2. 짧은 대화 요청이 성공하는지 본다.
3. 도구 정의를 넣은 요청에서 구조화된 도구 호출이 돌아오는지 본다. 본문 텍스트로 새어 나오면 실패로 표시한다.
4. 추론 전환 가능 모델은 `enable_thinking`을 켜고 끈 응답의 차이를 본다.
5. 이미지 입력 가능 모델은 작은 내장 이미지로 요청해 본다.

사이트 파일의 값과 서버 값이 다르면 어느 값을 고쳐야 하는지 출력한다. 사이트 파일을 자동으로 고치지는 않는다.

### 5.4 역할 배치 (기본값)

원칙: 토큰이 무료이므로 판단이 들어가는 일은 전부 강한 모델(Nemotron)에 준다.
빠른 모델(Gemma)은 요약류 작업과, 작성자와 다른 눈으로 보는 교차 리뷰에 쓴다.

| 역할 | 기본 모델 | 이유 |
|---|---|---|
| 계획, 실행, 디버깅 | strong (추론 켬) | 공개 성적과 규모가 더 높음 |
| 교차 리뷰 | 실행한 모델과 다른 쪽 | 같은 모델은 같은 실수를 놓침 |
| 재시도 3회차 | fast | 같은 모델이 두 번 실패하면 다른 모델로 새로 시도 |
| 코드 탐색, 제목 생성 | fast | 판단보다 읽기와 요약 |
| 대화 압축 | fast의 컨텍스트가 strong 이상이면 fast, 아니면 strong | Hermes의 요약 모델 규칙 |
| 이미지 해석 | strong | 문서 이미지 성적이 높음. 요청당 1장 제한에 유의 |
| Hermes 하위 에이전트 | strong | 하위 작업도 실질적인 실행임 |

샘플링은 두 모델 모두 공급사 권장값을 기본으로 둔다. 낮추는 것은 사내 평가로 비교한 뒤에 한다.

### 5.5 `render`가 만드는 것

출력 폴더(기본 `out/`)에 만든다. `render`는 사용자 홈에 쓰지 않으며, 실제 반영은 5.13의 `install`이 한다.

**OpenCode** (`out/opencode/`)

- `opencode.jsonc`: 프로바이더와 두 모델(실제 한도, capabilities, 권장 샘플링을 모델 `body`에),
  Nemotron의 추론 변형(켬, 중간, 끔), Gemma의 `enable_thinking: false`,
  내장 에이전트 재배치(`build`·`plan` → strong, `explore`·`title` → fast, `compaction` → 5.4 규칙),
  압축 설정, 전역 권한(프로젝트 밖 접근은 묻기, `git push`와 파괴적 명령은 거부).
- `agents/worker.md`: 작업 지시서 하나를 수행하는 실행 에이전트. 스텝 상한 있음.
- `agents/reviewer.md`: 읽기 전용 리뷰 에이전트. 편집 거부. 정해진 형식의 판정문으로 끝낸다.
- `agents/planner.md`: 요청을 작업 파일로 쪼개는 에이전트. 대기열 폴더에만 쓸 수 있다.
- `AGENTS.md` 틀: 프로젝트 규칙, 빌드·테스트 명령, 약한 모델용 행동 규칙을 채우는 양식.

**Hermes** (`out/hermes/`)

- `config.yaml`: `model`(strong, 컨텍스트 명시), `providers`(두 엔드포인트), `auxiliary`(작업별 모델, 주소 명시),
  `compression`, `delegation`(모델, 반복 상한), `agent.max_turns`(명시), 제한 시간, 도구 묶음 축소.
  필드명이 문서 간에 다른 부분은 주석으로 표시한다.
- `skills/llmmanager-run/SKILL.md`: "실행기를 한 줄 명령으로 돌리고 보고서를 요약해 전달하라"는 절차.
  Hermes는 지시문을 새로 쓰지 않고 명령 실행과 요약만 한다.
- `cron-examples.md`: 야간 실행을 등록하는 `hermes cron create` 예시.

**OmO Native** (`out/omo/`)

- `omo.jsonc`: 세션 기본 모델 고정, 내장 에이전트 4종과 카테고리 10종 전부를 두 모델의 체인으로 재정의,
  동시 실행 수.
- 프로바이더 등록은 `omo setup`으로 하라는 안내. `models.json`은 생성하지 않는다(키 이름 미확인).

**공통** (`out/INSTALL.md`)

- 파일별 복사 위치, 복사 후 확인 명령(`hermes config check`, `omo doctor --models`, `opencode run` 시험 호출),
  각 항목이 문서로 확인된 것인지 사내에서 확인해야 하는 것인지 표시.

### 5.6 작업 파일

작업 하나가 Markdown 파일 하나다. 사람과 약한 모델 모두 쓰기 쉬운 형식으로 한다.

```markdown
---
id: 003-add-retry
workdir: /path/to/repo
depends: 002-http-client
---
# HTTP 클라이언트에 재시도 추가

## Goal
무엇을 만들거나 바꿔야 하는지.

## Context
읽어야 할 파일, 지켜야 할 제약.

## Deliverables
- src/http/retry.py

## Checks
pytest tests/http -q
ruff check src/http

## Criteria
- 재시도 횟수와 대기 시간이 설정으로 바뀐다
- 기존 공개 함수의 서명이 바뀌지 않았다
```

- `Checks`: 한 줄이 명령 하나. 전부 종료 코드 0이어야 통과.
  작업 폴더를 현재 위치로 하여 그 운영체제의 기본 셸로 실행한다. 작업 파일은 실행될 환경의 문법으로 쓴다.
  `planner` 프롬프트는 파이프나 연결 없이 단일 명령만 쓰도록 지시한다.
- `Deliverables`: 나열된 파일이 존재하고 비어 있지 않아야 통과.
- `Criteria`: 리뷰 에이전트가 항목별로 판정.
- 세 가지 중 하나 이상이 있어야 유효한 작업이다. `Checks`가 없으면 `Criteria`가 필수다.
- 코드가 아닌 작업(문서, 분석)은 `Deliverables`와 `Criteria`로 판정한다.

### 5.7 `run`의 흐름

작업 하나에 대해:

1. **실행.** 작업 지시서(목표, 맥락, 산출물, 검사 명령, 행동 규칙)를 파일로 쓰고, 새 세션으로 `worker`를 호출한다.
2. **기계 검사.** `Deliverables`와 `Checks`를 실행기가 직접 확인한다. 에이전트의 완료 선언은 보지 않는다.
3. **교차 리뷰.** `Criteria`가 있으면 실행한 모델과 다른 모델로 `reviewer`를 호출한다.
   마지막 줄이 `VERDICT: PASS` 또는 `VERDICT: FAIL`이어야 하며, 형식이 깨지면 한 번 다시 시키고 그래도 깨지면 FAIL이다.
4. **재시도.** 2 또는 3이 실패하면 실패 출력(검사 로그의 끝부분, 리뷰 지적)을 지시서에 붙여 새 세션으로 다시 실행한다.
   시도 순서의 기본값은 strong → strong → fast. 최대 시도 횟수를 넘으면 실패로 확정한다.
   - 같은 모델의 재시도는 이전 시도가 남긴 상태 위에서 "고쳐라"로 시킨다.
   - 모델이 바뀌는 시도는 git 저장소라면 이전 시도의 변경을 패치로 저장하고 마지막 커밋으로 되돌린 뒤 "처음부터 하라"로 시킨다.
     git 저장소가 아니면 되돌릴 수 없으므로 남은 상태 위에서 "고쳐라"로 시킨다.
5. **확정.** 통과하면 작업 파일을 `queue/done/`으로, 실패로 확정되면 `queue/failed/`로 옮긴다.
   실패한 작업은 사람이 `queue/ready/`로 되돌려 놓기 전에는 다시 실행하지 않는다.
   `depends`가 `queue/done/`에 있으면 충족, 이번 실행에서 실패했거나 어디에도 없으면 그 작업은 건너뜀으로 기록하고 `ready/`에 남긴다.

실행 전 사전 점검:

- `render`는 생성 파일마다 사이트 파일의 지문(해시)을 주석으로 넣는다.
- `run`은 설치된 OpenCode 설정 파일에 현재 사이트 파일의 지문이 있는지 확인한다. 없거나 다르면 실행하지 않고,
  `install`을 다시 돌리라고 안내한다.

안전장치:

- 단계마다 제한 시간이 있고, 넘으면 프로세스 트리를 종료하고 그 시도를 실패로 본다.
- 실행 상태는 실행 폴더에 저장되어, 중단 후 같은 명령으로 이어서 돌릴 수 있다.
- 작업 폴더가 git 저장소일 때: 시작 시 작업 트리가 깨끗해야 하고(아니면 그 폴더의 작업을 실행하지 않는다),
  현재 체크아웃된 지점에서 실행 전용 브랜치 `llmmanager/<실행 ID>`를 만들어 그 안에서만 작업한다.
  `--base <브랜치>`로 시작 지점을 바꿀 수 있다. 통과한 작업마다 커밋한다.
  실패로 확정된 작업의 변경은 실행 폴더에 패치 파일로 저장한 뒤 마지막 커밋으로 되돌린다.
  실행이 끝나면 원래 브랜치로 돌아온다. 원래 브랜치에는 커밋하지 않고, 병합도 원격 내보내기도 하지 않는다.
  병합은 사람이 보고서를 보고 한다. 병합되지 않은 이전 실행 브랜치가 있으면 시작할 때 경고로 알린다.
- git 저장소가 아닌 작업 폴더에서는 되돌리지 않고, 실패가 나면 그 폴더의 남은 작업을 멈춘다.

### 5.8 `plan`

요청 문서를 `planner`에 넘겨 작업 파일 초안들을 `queue/draft/`에 만든다. 실행기는 초안을 실행하지 않는다.
사람이 읽고 `queue/ready/`로 옮긴 것만 `run`의 대상이 된다. 형식이 맞지 않는 초안은 오류와 함께 표시한다.

### 5.9 결과물

실행 폴더 `runs/<실행 ID>/`에 다음을 남긴다.

- 작업·시도별 지시서, 에이전트 출력, 검사 로그, 리뷰 판정문.
- `results.jsonl`: 작업당 한 줄(상태, 시도 횟수, 시도별 모델, 소요 시간). 설정 조합 비교에 쓸 수 있다.
- `report.md`: 통과·실패·건너뜀 요약과 실패 원인. Hermes가 읽어 전달하는 대상이다.

### 5.10 운용 그림

```
사람 ── 명세·작업 파일 검토 ──┐
                              ▼
OpenCode(대화형) ── plan ──▶ queue/draft ──(사람 승인)──▶ queue/ready
                                                              │
Hermes cron ──▶ llmmanager run ──▶ OpenCode 무인 실행 ──▶ 검사 ──▶ 교차 리뷰
                      │                                              │
                      └────────── report.md ◀──── 재시도/확정 ◀──────┘
                              │
Hermes ── 요약·전달 ──▶ 사람

OmO Native: 명세가 확정된 큰 작업을 사람이 직접 걸어 둘 때 대화형으로 사용 (하네스 밖)
```

### 5.11 대화형 사용에 녹이는 것

실행기를 거치지 않고 에이전트를 직접 쓸 때도 방법론이 적용되도록 `render`가 아래를 함께 만든다.
대화형에서는 흐름을 코드가 아니라 프롬프트가 이끌므로, 지켜지는 정도는 실행기보다 낮다. 강제되는 것은 권한과 한도뿐이다.

| 층 | 내용 | 강제 여부 |
|---|---|---|
| 정적 설정 | 모델 배치, 실제 컨텍스트 한도, 권장 샘플링, 압축, 스텝 상한, 권한, 도구 축소 | 강제 |
| 기본 에이전트 프롬프트 | `build`·`plan`의 작업 규약: 먼저 3~5줄 계획, 한 번에 한 단계, 변경 후 검사 명령 실행, 검사 출력 없이 완료 선언 금지, 두 번 실패하면 멈추고 보고 | 권고 |
| 리뷰 하위 에이전트 | 반대 모델에 고정된 읽기 전용 `reviewer`. `build`가 완료 선언 전에 호출하도록 규약에 명시 | 권고 |
| 명령 | `/spec`(요청을 명세로), `/split`(작업 파일로 분할), `/verify`(작업 파일의 검사를 실행기로 실행), `/review`(반대 모델 리뷰) | 사람이 호출 |
| 공용 스킬 | 디버깅 절차, 작업 분할 절차, 완료 전 검증 절차를 `SKILL.md`로. 세 에이전트가 같은 폴더를 읽도록 안내 | 권고 |
| 프로젝트 규칙 | `AGENTS.md` 틀: 빌드·테스트 명령, 금지 사항, 도구 인자 이름 | 권고 |

- 실행기에 `verify <작업 파일>` 명령을 둔다. 실행 없이 그 작업의 `Deliverables`와 `Checks`만 확인하고 결과를 출력한다.
  대화형에서 사람이나 에이전트가 "정말 됐는지"를 기계로 확인하는 통로다.
- OpenCode의 명령 파일 형식과 세 에이전트의 스킬 폴더 위치는 구현 전에 문서에서 다시 확인한다.
  확인되지 않는 것은 만들지 않고 `INSTALL.md`에 적는다.
- Hermes와 OmO Native에는 같은 규약을 각자의 지침 파일(`SOUL.md`·`AGENTS.md`, 스킬)로 넣는다.
  OmO Native의 내장 프롬프트는 바꾸지 않는다.

### 5.12 전략: 토큰을 써서 품질을 올리는 방식들

사용자가 요청한 것: 토큰이 여유로우니 병렬로 진행한 뒤 양쪽의 장단점을 비교하는 방식, 추론이 약하니
여러 번 반복해서 작업하게 하는 방식을 스킬로 만들어 쓸 수 있게 한다.

전략은 실행기에 구현하고, 스킬은 "언제 어떤 전략을 어떤 명령으로 부르는가"를 가르치는 얇은 층으로 둔다.
병렬 실행과 비교의 흐름 제어를 약한 모델에게 맡기지 않기 위해서다.

| 전략 | 동작 | 맞는 작업 |
|---|---|---|
| `single` (기본) | 5.7의 흐름 그대로 | 통과 기준이 명확한 일반 작업 |
| `compete` | 후보 N개를 서로 다른 작업 공간에서 동시에 만든다. 후보마다 모델 또는 접근 지시를 다르게 준다. 각 후보에 기계 검사를 돌리고, 통과한 후보들에 대해 작성자를 가린 채 장단점 비교서를 쓰게 한 뒤 하나를 고른다 | 설계 선택지가 여럿인 작업, 중요한 작업 |
| `refine` | 초안 → 반대 모델의 결함 지적 → 수정을 K회 또는 막는 결함이 없어질 때까지 반복 | 문서, 분석, 테스트가 없는 코드 |
| `vote` | 같은 질문을 독립된 세션에서 N번(두 모델에 나눠) 답하게 하고 답을 대조한다. 일치하면 채택, 갈리면 근거를 붙여 사람에게 넘긴다 | 원인 분석, 분류, 판단처럼 답이 짧은 질문 |
| `panel` | 관점이 다른 리뷰어 여럿(정확성, 경계 조건, 단순성 등)을 동시에 돌리고 지적을 합친다 | 완료 전 검토 |

- 작업 파일 머리말에 `strategy:`와 그 인자(`candidates`, `rounds`, `samples`)를 적으면 `run`이 그 전략으로 실행한다.
- 대화형에서 바로 쓰도록 `compete`, `refine`, `vote`, `panel`을 독립 명령으로도 둔다.
  입력은 요청 문서나 작업 파일, 출력은 결과물과 비교서(`comparison.md`)다.
- `compete`의 작업 공간: git 저장소면 후보마다 `git worktree`, 아니면 후보마다 별도 출력 폴더.
  채택된 후보만 실행 브랜치에 반영하고 나머지 worktree는 패치로 저장한 뒤 제거한다.
- 판정 순서: 기계 검사가 먼저다. 비교와 선택은 검사를 통과한 후보들 사이에서만 한다.
  통과한 후보가 하나면 그것을 채택하고, 없으면 실패다.
- 선택은 기본적으로 판정 모델이 하고, `--pick human`이면 비교서만 만들고 멈춘다.
- 동시 실행 수는 사이트 파일의 값을 따른다(기본 2). 이 값이 서버에 동시에 가는 요청 수의 상한이다.
  5.2의 "실행기는 엄격히 하나씩"은 작업 사이의 순서를 말하며, 한 작업 안의 후보·표본·리뷰어는 동시에 돈다.

스킬(`out/skills/`, 세 에이전트 공용 `SKILL.md`):

| 스킬 | 가르치는 것 |
|---|---|
| `compete` | 선택지가 갈리는 작업에서 병렬 경쟁을 걸고 비교서를 읽는 법 |
| `refine` | 초안을 반대 모델 지적으로 여러 번 다듬는 법 |
| `vote` | 판단 질문을 여러 번 물어 일치 여부로 확신도를 정하는 법 |
| `panel-review` | 완료 전 여러 관점의 리뷰를 받는 법 |
| `stepwise` | 추론이 약한 모델용 절차: 계획을 글로 쓰고, 한 단계씩 실행하고, 단계마다 확인하고, 끝에 새 세션으로 요청과 대조 |
| `split`, `debug`, `verify-before-done` | 작업 분할, 디버깅, 완료 전 검증 절차 |

- 각 스킬은 실행기 명령을 부르는 방법을 먼저 적고, 실행기를 쓸 수 없을 때의 순수 프롬프트 절차를 뒤에 적는다.
- Hermes의 위임 기능과 OmO Native의 병렬 작업 기능으로 같은 전략을 흉내 낼 수 있으나, 흐름 제어가 모델에 있어
  덜 믿을 만하다. 스킬에는 대안으로만 적는다.

한계: 이 전략들은 우연한 실수를 줄여 주지만 두 모델 모두가 못 하는 일을 하게 만들지는 못한다.
판정 모델도 약하므로 기계 검사가 있는 작업에서 효과가 가장 확실하다.

### 5.13 설치와 재설치

사용자가 요청한 것: 사내에서 쓰면서 피드백을 주어 계속 개선할 것이므로, 이전 설정이 있어도 설치가 되어야 한다.
운용 흐름은 "사내 사용 → 피드백 → 여기서 개선 → 저장소에서 새 버전 받기 → 재설치"의 반복이다.

`install` 명령을 둔다. `render`의 결과를 각 에이전트의 설정 위치에 반영한다. 처음 설치, 다른 설정이 이미 있는 상태의 설치,
이 도구의 이전 버전 위에 하는 재설치가 모두 같은 명령이고, 몇 번을 돌려도 결과가 같다.

파일을 두 종류로 나눠 다룬다.

| 종류 | 예 | 처리 |
|---|---|---|
| 전용 파일 | 생성한 에이전트 파일, 명령 파일, 스킬 폴더 | 통째로 교체. 새 버전에서 빠진 파일은 삭제 |
| 공유 파일 | `opencode.jsonc`, `omo.jsonc`, Hermes `config.yaml` | 이 도구가 관리하는 키만 바꾸고 나머지는 그대로 둠 |

- **백업:** 건드리는 모든 파일을 먼저 날짜가 붙은 백업 폴더에 복사한다. `restore` 명령으로 가장 최근 백업 또는 지정한 백업으로 되돌린다.
- **설치 기록:** 무엇을 어디에 썼는지(전용 파일 목록과 해시, 공유 파일에서 관리하는 키 목록)를 기록 파일에 남긴다.
  재설치와 삭제는 이 기록에 있는 것만 대상으로 한다. 기록에 없는 사용자 파일은 지우지 않는다.
- **전용 파일을 사용자가 고친 경우:** 해시가 기록과 다르면 백업한 뒤 교체하고, 어떤 파일이 그랬는지 결과에 알린다.
- **공유 파일의 JSON류:** 기존 파일을 읽어 관리 키만 교체한다. 같은 키에 사용자의 다른 값이 있으면 이 도구의 값이 이기고,
  바뀐 키를 결과에 나열한다. 목록형 값(권한 규칙)은 이전에 이 도구가 넣은 항목을 빼고 새 항목을 넣는다.
  다시 쓰는 과정에서 기존 파일의 주석은 사라지며 백업에 남는다.
- **Hermes `config.yaml`:** 표준 라이브러리로 YAML을 안전하게 고칠 수 없으므로, Hermes가 제공하는
  `hermes config set <키> <값>`을 관리 키마다 실행한다. 끝나면 `hermes config check`를 돌린다.
  `hermes` 명령이 없거나 어떤 키가 거부되면 그 키를 건너뛰고 결과에 수동 반영 방법을 적는다.
- **OmO Native 프로바이더 등록**은 여전히 `omo setup`으로 사람이 한다. `install`은 등록 여부를 `omo doctor --models`로 확인만 한다.
- **미리 보기:** `install --dry-run`은 아무것도 쓰지 않고 바뀔 파일과 키를 보여 준다.
- **대상 선택:** `--only opencode|hermes|omo|skills`로 일부만 설치할 수 있다. 설치되지 않은 에이전트는 건너뛴다.
- **호환:** 사이트 파일에는 형식 버전을 둔다. 새 버전의 도구는 이전 형식의 사이트 파일을 기본값을 채워 읽는다.
  대기열과 실행 폴더는 재설치로 건드리지 않는다.
- 도구 자체에 버전 번호와 변경 기록(`CHANGELOG.md`)을 둔다.

**피드백 묶음:** `feedback` 명령은 개선에 필요한 정보를 한 텍스트 파일로 모은다. 도구 버전, 에이전트 버전,
`probe` 결과, 설정 확인 명령의 출력, 최근 실행의 `results.jsonl` 요약과 실패한 시도의 로그 끝부분이다.
주소의 호스트 이름과 키는 가린다. 작업 내용과 코드는 기본적으로 넣지 않으며, 사용자가 읽고 가져갈 부분을 고른다.

### 5.14 만드는 순서

각 단계가 끝나면 그것만으로 쓸 수 있다.

1. `probe`, `render`, `install`, `restore`: 세 에이전트 설정, 에이전트 프롬프트, 명령, 스킬.
2. 실행기 핵심: 작업 파일, `run`, `verify`, `plan`, 보고서, git 안전장치.
3. 전략: `refine`, `vote`, `panel`, `compete` 순서. `feedback`은 2단계에 넣는다.

## 6. 검증 방법

- 단위 시험: 작업 파일 파싱, 판정문 파싱, 재시도 순서, 의존 건너뛰기, 사이트 파일 검증, 설정 생성 결과의 구조.
- 통합 시험: 가짜 에이전트 명령(지시에 따라 성공·실패·시간 초과·형식 깨짐을 흉내 내는 스크립트)과
  로컬 가짜 OpenAI 호환 서버로 `probe`와 `run` 전체 흐름을 돌린다.
- git 안전장치: 임시 저장소에서 통과 커밋, 실패 되돌리기, 패치 저장, 원래 브랜치 불변을 확인한다.
- 생성된 설정이 실제 에이전트에서 받아들여지는지는 여기서 확인할 수 없다. `INSTALL.md`의 확인 명령으로 사내에서 한다.

## 7. 부록: 확인된 설정 키와 출처

생성기는 아래에 있는 키만 쓴다. 여기에 없는 키가 필요하면 출처 문서를 다시 읽어 확인하고, 확인되지 않으면
넣지 않고 `INSTALL.md`에 "사내 확인 필요"로 적는다.

**OpenCode 2** — 출처: `opencode.ai/v2/config.md`, `agents.md`, `providers.md`, `models.md`, `permissions.md`,
`migrate-v1.md`, `opencode.ai/v2/docs/cli/commands/`, `opencode.ai/docs/compaction/`

- 최상위: `$schema`(`https://opencode.ai/config.json`), `model`, `default_agent`, `providers`, `agents`, `permissions`,
  `compaction`, `instructions`. 문자열 안에서 `{env:VAR}` 치환.
- 프로바이더: `name`, `package`, `settings`(`baseURL`, `apiKey`, `timeout`, `headerTimeout`, `chunkTimeout`), `headers`, `body`, `models`.
- 모델: `modelID`, `name`, `capabilities`(`tools`, `input`, `output`, `reasoning`), `limit`(`context`, `input`, `output`),
  `body`, `variants`(배열, 항목은 `id`, `settings`, `headers`, `body`), `compatibility`(`reasoningField` 등).
- 변형 선택은 모델 문자열 뒤에 `#변형ID`. `opencode run --model provider/model#variant`로 지정한다.
- 에이전트 Markdown 파일: 위치는 `~/.config/opencode/agents/<이름>.md` 또는 `.opencode/agents/<이름>.md`,
  머리말은 JSON 항목과 같은 필드, 본문이 `system`.
- `mode` 값: `primary`, `subagent`, `all`. `steps`의 마지막 스텝에서는 도구가 빠지고 모델이 요약한다.
- 권한 `action`: `read`, `edit`, `glob`, `grep`, `shell`, `subagent`, `skill`, `question`, `webfetch`, `websearch`,
  `external_directory`. `effect`: `allow`, `ask`, `deny`. `*`는 `/`를 포함한 임의 문자열. 전역 규칙 뒤에 에이전트 규칙이 붙는다.
- `compaction`: `auto`(기본 true), `background`(true), `keep.tokens`(15000), `buffer`("15%").
- `--auto`는 명시적으로 거부되지 않은 권한 요청을 자동 승인한다.
- `--format json`은 줄 단위 JSON을 낸다. 실제 출력 표본은 없으므로, 판정문 추출은 사이트 파일에서 고칠 수 있는
  방식으로 만들고 가짜 에이전트로 시험한다.

**Hermes** — 출처: `github.com/NousResearch/hermes-agent`의 `cli-config.yaml.example`,
`website/docs/user-guide/configuration.md`, `hermes-agent.nousresearch.com/docs/integrations/providers`,
`/docs/developer-guide/context-compression-and-caching`, `/docs/user-guide/features/cron`

- `model`: `default`, `provider`(`custom`), `base_url`, `api_key` 또는 `key_env`, `context_length`, `streaming`.
- `providers.<이름>`: `base_url`, `key_env`, `api_mode`(`chat_completions`), `models`(모델별 `context_length`),
  `extra_body`, `request_timeout_seconds`, `stale_timeout_seconds`. 전환은 `custom:<이름>:<모델>`.
- `auxiliary.<작업>`: `provider`, `model`, `base_url`, `api_key`, `timeout`. `base_url`이 `provider`보다 우선한다.
  작업 이름: `vision`, `web_extract`, `compression`, `session_search`, `title_generation`, `background_review`.
- `compression`: `enabled`, `threshold`, `target_ratio`, `protect_last_n`, `protect_first_n`.
- `delegation`: `model`, `provider`, `base_url`, `max_iterations`, `max_concurrent_children`, `max_spawn_depth`.
  이 절의 키는 요약으로만 확인했으므로 생성 파일에 "사내 확인 필요" 주석을 단다.
- `agent`: `max_turns`, `reasoning_effort`, `tool_use_enforcement`, `disabled_toolsets`.
- 도구 묶음 이름: `web`, `terminal`, `file`, `todo`, `skills`, `tts`, `cronjob`, `vision`, `image`, `browser`, `memory`, `search`.
- 확인 명령: `hermes config check`.

**OmO Native** — 출처: `github.com/code-yeongyu/oh-my-openagent`(dev)의 `docs/reference/omo-json.md`,
`docs/reference/configuration.md`, `docs/guide/installation.md`, `docs/guide/agent-model-matching.md`, `docs/reference/cli.md`

- `$schema`: `https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json`.
- 최상위: `model_profile`(`provider/model` 고정 가능. 대화형 화면에서는 무시되고 `~/.omo/agent/settings.json`의
  `defaultProvider`·`defaultModel` 또는 `--model`을 쓴다), `agents`, `categories`, `models`, `task`, `exclude_models`.
- 에이전트·카테고리 항목: `model`, `models`(문자열 또는 `model`·`reasoning`·`temperature`·`top_p`·`maxTokens`를 가진 객체의 체인),
  `reasoning`(`off`~`max`, `auto`), `temperature`, `disable`.
- `task`: `default_concurrency`, `provider_concurrency`, `model_concurrency`, `max_depth`.

**모델** — 출처: `huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16`,
`vllm.ai/blog/2026-10-15-nemotron-3-5-super-vl-vllm`, `recipes.vllm.ai/Google/gemma-4-26B-A4B-it`,
`ai.google.dev/gemma/docs/core/model_card_4`, `ai.google.dev/gemma/docs/capabilities/function-calling`

## 8. 만드는 사람에게 맡기는 것

- 모듈 분할과 내부 자료 구조.
- 작업 파일 머리말의 정확한 문법(단순한 `키: 값` 범위 안에서).
- 지시서와 에이전트 프롬프트의 문구. 단, 짧고 명령형이며 한 번에 한 가지를 시키는 문체로 쓴다.
- OpenCode 출력(JSON 줄)에서 무엇을 로그로 뽑을지.
- 프로세스 트리 종료의 운영체제별 구현.
- 사이트 파일의 필드 이름.
