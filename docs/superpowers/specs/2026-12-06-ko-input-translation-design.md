# 한국어 입력 번역 프록시와 한국어 답변 강제 설계

작성일: 2026-12-06 · 상태: 검토 대기 (초안 3판: 남은 사용자 질문 네 개의 답 반영, 사용자 승인 대기, 구현 전)

관련 문서:

- 기존 설계: `docs/superpowers/specs/2026-11-30-weak-model-agent-harness-design.md` (이 문서는 그 위에 얹는다)
- 조사 보고서: `D:/work/llmmanager/reports/에이전트 한영 번역 중계 가능성.md` (아래 "보고서")
- 조사 노트: `D:/work/llmmanager/research_notes/에이전트 한영 번역 중계 가능성/` 의
  `proxy_and_evidence.md`, `opencode2.md`, `omo_native.md`, `hermes.md` (아래 "노트")
- 확인된 형식: `docs/research/2026-11-30-verified-formats.md` (아래 "VF")

표기: **[문서]** 공식 문서에 있음, **[소스]** 조사자가 소스 코드에서 확인, **[추정]** 추론, **[현장 확인]** 사내 환경에서 확인해야 함,
**[설계자 판단]** 사용자가 정하지 않았고 리뷰 후 설계자가 정한 것(만드는 사람이 근거를 갖고 바꿀 수 있음),
**[사용자 결정 Qn]** 2판에서 사용자에게 물었고 2026-12-06에 사용자가 답한 것(아래 목록). 번호 없는 "사용자 결정"·"사용자 결정 2"·"사용자 결정 5" 같은 기존 표기는 그 전에 정한 것이다. 남은 사용자 질문은 없다.

2026-12-06 사용자 결정 Q1–Q4 (2판의 질문 Q1–Q4에 대한 답):

- **Q1. Hermes 예약 실행:** 직접 주소 방식과 프록시 방식을 둘 다 만들고 `translation.hermes_cron`(`"direct"` | `"proxy"`)으로 고른다(5.2, 5.6.2).
  기본값 `"direct"`는 [설계자 판단]이다(사용자는 "설정으로 고름"을 정했고 기본값은 정하지 않았다).
- **Q2. 영어 답변 해제:** 최신 사용자 메시지 맨 앞의 `!en `가 그 턴의 1·2·3층을 끈다. 표지는 떼고 전달하며, 나머지에 한국어가 있으면 입력 번역은 평소대로 한다.
  키워드 감지는 하지 않는다(5.5, 5.8).
- **Q3. 가상환경 예외:** `LLMM_ALLOW_NO_VENV=1`일 때만 `restore`와 `--version`이 가상환경 밖에서 돈다. 그 밖에는 항상 uv 가상환경을 요구한다(5.7.3, 5.9).
- **Q4. 답변 안 번역 실패 표시:** `answer.failure_notice` 설정을 두고 기본은 끔. 터미널 경고와 `/llmm/health` 카운트는 항상 한다(5.2, 5.5.5).

## 1. 의도와 이유

사내 주 모델 Nemotron 3.5 Super VL의 NVIDIA 모델 카드는 "Constrained to English-language inputs",
"Multi-lingual parity is not currently claimed or guaranteed"라고 적는다 [문서, 요약 fetch로 읽음 — 원문 재확인 필요].
사용자는 한국어로 지시한다. 한국어 지시를 그대로 넣으면 부정·범위 표현("X는 고치지 마")을 놓치는 것 같은 조용한 실패가 생길 수 있다(보고서:43, 노트 P:207).

그래서 두 가지를 한다.

1. **입력만 번역한다.** Nemotron에 보내는 요청에서 가장 최근의 한국어 사용자 메시지를 Gemma 4 26B(사고 끔)로 영어로 번역한다.
2. **답변은 번역하지 않고 한국어로 쓰게 강제한다.** 지시 주입(1층), 최종 답변 판정(2층), 영어로 판정된 경우에만 교정(3층).

전달 방식은 llmmanager가 띄우는 OpenAI 호환 로컬 프록시 하나다. `render`가 세 에이전트 설정에서 Nemotron의 주소를
프록시로 바꿔 적으므로 에이전트 코드는 고치지 않는다.

이 작업에 맞춰 "표준 라이브러리만 사용" 원칙을 풀고 제3자 패키지를 허용한다. 대신 llmmanager는 항상 uv가 관리하는
가상환경에서 실행하고, 모든 에이전트 설정과 문서의 호출 문자열을 사이트 설정에서 생성한 하나의 문자열로 바꾼다.

**기존 설계에서 대체되는 것(명시):** 기존 설계의 목표 "Windows와 Linux 양쪽에서 추가 설치 없이 돈다"와
5.1의 "표준 라이브러리만 사용"은 이 문서로 대체된다. 새 전제는 "uv와 잠금 파일(`uv.lock`)대로 맞춘 가상환경이 있으면
Windows와 Linux 양쪽에서 돈다"이다. 오프라인 현장 설치 절차(5.8.4)가 이 전제를 받친다.

## 2. 목표 / 비목표 / 반목표

**목표**

- `site.json`에서 `translation.enabled`를 켜고 `render`·`install` 후 `llmmanager proxy`를 띄우면, 세 에이전트의
  대화형 Nemotron 요청이 프록시를 거친다.
- 한국어 사용자 메시지가 영어로 번역되어 Nemotron에 들어간다. 같은 문장은 다시 번역하지 않고 캐시에서 같은 바이트로 넣는다.
- 사용자의 한국어 턴에 대한 Nemotron의 최종 답변은 한국어로 사용자에게 보인다. 정상일 때는 답변 앞부분
  `hold_chars`(200자)가 모이거나 `hold_max_s`(2초)가 지날 때까지 멈췄다가 평소처럼 스트리밍된다.
  실제 지연(약 0.5초로 예상)은 [추정]이며 로그의 `hold_ms`로 잰다.
- 번역기 실패·시간 초과 때 요청이 실패하지 않는다. 원문을 그대로 보낸다. 대신 실패는 프록시 터미널과 `/llmm/health`에 항상 보인다(5.5.5).
  답변 안의 실패 표시는 `answer.failure_notice`로 켤 수 있고 기본은 끔이다(사용자 결정 Q4).
- 사용자가 메시지 맨 앞에 `!en `를 붙이면 그 턴은 한국어 답변 강제(1·2·3층)를 하지 않는다. 표지는 떼고 전달하고 입력 번역은 평소대로 한다(사용자 결정 Q2, 5.5).
- Hermes 예약 실행은 `translation.hermes_cron`으로 직접 주소(`direct`, 기본) 또는 프록시(`proxy`)를 고른다(사용자 결정 Q1, 5.6.2).
- 판정·교정·실패 기록이 로그와 `feedback` 묶음에 남는다.
- llmmanager의 모든 호출이 `<uv 절대 경로> run --project <체크아웃> --frozen llmmanager ...` 형태의 생성된 한 문자열로 통일된다.
- 끄면(`enabled: false`) 생성 결과가 **uv 호출 통일(5.12의 1단계) 이후의 결과**와 바이트 단위로 같다.
  이 기능 이전 결과와는 호출 문자열과 그에 딸린 문서 문장만 다르다(5.7). 기준 파일은 1단계를 병합한 뒤에 뜬다.

**비목표 (1차 버전)**

- Nemotron 답변의 상시 번역(출력 번역). 영어로 판정된 최종 답변만 교정한다.
- 한국어로 시작해 중간에 영어로 바뀌는 답변의 실시간 교정. 완료 후 판정해서 기록만 한다.
- 에이전트별 플러그인(opencode-translate, senpi 확장, Hermes 미들웨어).
- 프록시의 OS 서비스 등록 자동화(systemd, 작업 스케줄러). 문서로 방법만 안내한다(`hermes_cron: "proxy"`일 때는 INSTALL.md에 등록 절차를 적는다, 5.6.2).
- 영어 답변 요청의 키워드 감지("영어로 답해" 같은 문장 인식). 해제는 `!en ` 표지로만 한다(사용자 결정 Q2).
- 하네스(`run`, `plan`, 전략 명령)의 에이전트 실행을 프록시에 태우는 것. 하네스 지시서는 영어이므로 필요 없다(5.6).
- 프록시 인증과 원격 바인딩. 루프백에만 바인딩한다(`allow_remote`는 1차에서 뺐다, [설계자 판단]).
- 캐시·로그 자동 정리. 캐시는 수동 명령으로 보고 지운다(5.5.4).

**반목표 (동작해도 실패로 보는 것)**

- 시스템 프롬프트(덧붙이는 지시문 제외), 도구 결과, `tool_calls`, 이미지, 추론(`reasoning`/`reasoning_content`) 중 하나라도 바뀌는 것.
- 사용자 메시지에 실린 파일 내용(`@file` 첨부, `!` 셸 주입 출력, 스킬 본문 등)이 번역되는 것(5.5.6).
- 같은 사용자 메시지가 요청마다 다른 영어로 들어가 vLLM 접두사 캐시가 깨지는 것. 한 턴의 도구 루프 중간에 같은 메시지가
  한국어에서 영어로(또는 반대로) 바뀌는 것도 포함한다(5.5).
- 번역기 장애 때문에 에이전트 요청이 실패하거나, 도구 루프 단계마다 번역기 시간 초과를 기다리는 것.
- 하네스가 파싱하는 토큰과 값이 한국어로 바뀌는 것: `DONE`, `BLOCKED:`, `VERDICT: PASS|FAIL`, `REASONS:`, `ANSWER:`,
  `WINNER: <글자>`, `ASSUMPTION:`, 검증 줄의 `PASS`/`FAIL`, 작업 파일의 `#`/`##` 제목(5.6.4).
- 도구 호출 턴을 버퍼링해서 도구 실행이 늦어지는 것.
- 구조화 출력(`response_format`, JSON 스키마)이나 파일에 쓸 내용, 커밋 메시지가 한국어로 바뀌는 것(5.8.1, 5.8.2).
- 프록시가 상위 연결 시간 초과·클라이언트 유휴 시간 초과를 일으켜 요청이 끊기는 것(5.4).
- 이 PC의 환경(경로, OS, 네트워크, uv 버전, PATH)을 사내 환경으로 가정하는 것.

## 3. 제약과 확인된 사실

사내 환경은 알 수 없다. Windows일 수도 Linux일 수도 있고, 인터넷이 막혀 있을 수 있다. 아래 어떤 것도 이 PC에서 확인한 값으로
사내 값을 대신하지 않는다. 끝에서 끝까지(에이전트 → 프록시 → vLLM) 시험한 것은 없다(보고서:3, :58-67).

### vLLM 요청·응답 형식

- 추가 파라미터는 원시 HTTP에서 JSON 본문 최상위에 둔다. `extra_body`는 Python 클라이언트의 전달 방식일 뿐이다 [문서] VF:343-361.
- `chat_template_kwargs`는 `dict[str, Any] | None` [문서] VF:363-374. 프록시는 이것과 샘플링 키를 손대지 않고 전달해야 한다.
- 추론 필드는 `message.reasoning`(스트림은 `delta.reasoning` [추정]). 예전 이름은 `reasoning_content` [문서] VF:415-426.
  노트 일부는 아직 `reasoning_content`로 적는다(P:41, :74, :117). **두 이름 모두 그대로 통과시킨다.**
- 도구 호출: `choices[0].message.tool_calls[].function.{name, arguments}`, `arguments`는 JSON 문자열 [문서] VF:508-519.
  완전한 원시 JSON 예시는 없다 [현장 확인].
- `finish_reason: "tool_calls"`는 vLLM 문서에 언급이 없다 [현장 확인] VF:521-526. **도구 턴 판정에 `finish_reason` 값을 쓰지 않는다.**
  `tool_calls` 델타가 하나라도 나오면 도구 턴이다 [추정] P:116. (`finish_reason`이 null이 아닌 청크를 "끝 청크"로 분류하는 데는 쓴다, 5.8.2.)
- 도구 호출 파싱이 실패하면 마크업이 `content`로 샐 수 있다 [문서] VF:528-539. 추론 파서가 꺼져 있거나 실패하면 `<think>` 류 텍스트도
  `content`로 올 수 있다 [추정]. 2층은 이것을 영어 답변으로 오판하지 않아야 한다(5.8.2).
- 클라이언트가 `stream_options.include_usage`를 보내면 마지막에 `choices: []`이고 `usage`만 있는 청크가 온다 [추정: OpenAI 호환 관례,
  AI SDK가 보냄]. vLLM은 스트림 중간에 오류 객체를 `data:` 이벤트로 보낼 수 있다 [추정]. 둘 다 5.8.2에서 다룬다.
- 이미지 파트: 사용자 메시지 `content` 목록 안의 `{"type":"image_url","image_url":{"url":...}}` [문서] VF:469-493.
- `/v1/models`의 JSON 모양과 `max_model_len` 포함 여부는 문서에 없다 [현장 확인] VF:336-341.
- 긴 컨텍스트(64K 토큰 이상)에서 첫 SSE 바이트까지 수십 초가 걸릴 수 있고, 대기열 때문에 청크 사이가 길게 비기도 한다 [추정].
  httpx의 기본 시간 초과(연결·읽기·쓰기·풀 모두 5초)로는 이런 요청이 끊긴다. 5.4에서 상위 시간 초과를 정한다.

### Nemotron 3.5 Super VL

- 추론 전환은 `chat_template_kwargs`의 `enable_thinking`, 중간 단계는 `medium_effort` 추가 [문서] VF:389-400.
- 추론과 답변이 `max_tokens`를 나눠 쓴다 [문서] VF:394.
- "한국어로 답하라"는 지시를 얼마나 잘 따르는지는 자료가 없다 [현장 확인] P:244. 2·3층이 필요한 이유다.

### Gemma 4 26B A4B (번역기)

- vLLM에서 사고는 기본 꺼짐. `chat_template_kwargs: {"enable_thinking": false}`로 명시할 수 있다 [문서] VF:435-446.
- 사고를 꺼도 답 앞에 빈 사고 블록 `<|channel>thought\n<channel|>`가 붙는다는 기록이 있다(보고서:31, P:92).
  VF:448-453은 카드를 직접 읽지 못해 미확인으로 둔다. 구분자 모양은 VF:453에서 확인. **항상 방어적으로 제거한다.**
  vLLM의 gemma4 추론 파서가 이것을 이미 `reasoning`으로 옮기는지는 [현장 확인].
- 한영 번역 벤치마크는 없다 [문서] P:214. 번역 품질은 사내에서 평가한다.

### 에이전트 (프록시에 관계된 것만)

- **OpenCode 2:** `providers.<id>.settings.baseURL`(`/v1` 포함), `models.<키>.modelID` [문서] OC:42, OC:134.
  요청 종류(`primary`/`compaction`/`title`/`generate`)는 플러그인 훅 페이로드에 보인다 [소스] OC:135. HTTP 요청에 종류나 세션을 알리는
  헤더가 실리는지는 확인하지 않았다(OC:41은 세션 헤더를 언급) [추정, 현장 확인].
  opencode-translate가 `parentID`가 있는 세션(하위 에이전트)을 건너뛰는 것은 플러그인 쪽 기능이며(OC:154), 프록시는 이것을 볼 수 없다 [추정].
  자체 모델이 없는 내장 하위 에이전트(예: task 도구로 부르는 `general`)는 부른 주 에이전트의 모델을 물려받는다 [추정].
  스트리밍을 쓴다 [추정: opencode-translate README(OC:96)가 스트리밍을 전제함, OpenCode 문서로는 미확인].
  openai-compatible 패키지가 HTTP를 쓰는지(WebSocket 아님)는 [현장 확인] OC:108.
  `@file` 첨부와 명령의 `` !`…` `` 셸 주입 출력은 사용자 메시지의 텍스트 파트로 들어간다 [추정, 현장 확인: 정확한 감싸기 모양].
- **OmO Native:** 사용자 정의 프로바이더를 `~/.omo/agent/models.json`의 `baseUrl` + `"api": "openai-completions"`로 등록한다는 것은
  senpi의 models.md에 있는 내용이다 [문서: senpi, OmO 미확인] O:126. VF Q3a는 OmO Native 문서에 models.json 키 이름이 없다고 하고,
  O:121은 OmO가 `npm` 패키지(`@ai-sdk/openai-compatible`)로 프로토콜을 고른다고 한다. `omo setup`은 OpenCode의 `provider.<id>`(V1 모양)를
  가져오는데 llmmanager는 V2 `providers`를 쓴다(VF Q3b, SETUP.md에 이미 미확인으로 적음). 키는 `/login`으로 auth.json에 들어간다.
  `baseUrl`에 환경변수 참조 불가 [문서]. llmmanager는 models.json을 만들지 않는다(`omo setup`이나 사람이 등록).
  대화형 세션은 `~/.omo/agent/settings.json`의 `defaultProvider`/`defaultModel`(또는 `/model`)에서 시작하고,
  `[native].model_profile`은 headless·desktop 세션이 쓰는 고정값이다 [문서] VF Q3c.
  `task(category=...)` 작업자는 새 세션 [문서] O:148. ulw 등 자동 계속 메시지는 `sendMessage`/`sendUserMessage`로 보내는 숨은 메시지이며
  역할과 언어는 확인되지 않았다 [추정] O:151.
- **Hermes:** `model: {provider: custom, base_url, ...}` [문서] H:80. `auxiliary.<작업>.base_url`이 있으면 그 주소로 간다 [문서/소스] H:72-73.
  주소를 정하지 않은 보조 작업(provider auto)은 주 모델로 떨어질 수 있다 [추정].
  스트리밍과 비스트리밍 요청을 모두 보낸다 [추정] H:73. 미들웨어가 프로바이더 시도마다 돈다는 것(H:45)으로 보아
  도구 루프마다 같은 메시지를 다시 보낸다 [추정].
  Hermes는 컨텍스트 64K 미만인 **로컬** 엔드포인트를 시작할 때 거부한다 [문서] H:194. 지금은 `model.base_url`이 원격 vLLM이지만
  프록시로 바꾸면 `127.0.0.1`이 되어 Hermes가 로컬로 분류하고 이 검사(와 로컬 서버 탐지)를 새로 할 가능성이 높다 [추정].
  프록시가 64K 이상을 보여야 한다는 것(H:199)과 `/v1/models`로 길이를 탐지한다는 것(H:203)도 [추정]이다. 로컬 판정 방법과
  `model.context_length`를 탐지보다 우선하는지는 [현장 확인].
- 세 에이전트 모두 저장된 한국어 사용자 턴을 매 요청 다시 보낸다 [추정] OC:139, P:98. 캐시가 필수다.
- 제목·압축·하위 에이전트 요청을 프록시가 확실히 구별할 표지는 확인되지 않았다 [현장 확인] P:131, 보고서:66.
- 클라이언트 쪽 슬래시 명령·스킬은 요청 전에 펼쳐진다. 예: `/llmm-spec 한국어 요청`은 약 1,000자의 영어 틀 안에 한국어 `$ARGUMENTS`가
  들어간 사용자 메시지 하나가 된다(`assets/opencode/commands/llmm-spec.md`) [소스: 이 저장소]. OmO 키워드 감지(IntentGate)도 클라이언트에서
  먼저 일어난다 [추정 O:108].
- 각 에이전트의 스트림 유휴 시간 초과 값은 모른다 [현장 확인].

### 코드베이스 현황 (이 작업이 건드리는 곳)

- 모델 정의: `llmmanager/site.py` `ModelSpec`(:116-134), `_parse_model`(:300-313). `provider_id` 기본값 `"corp"`.
  두 모델이 같은 `provider_id`인데 `base_url`이 다르면 `SiteError`(:343-350). 지문은 `site.raw`의 정규화 JSON 해시(:242-245).
- OpenCode: `llmmanager/render/opencode.py` `_provider`(:130-139, `settings.baseURL`), `_config`(:142-159),
  에이전트 머리말의 `model:`(`build` :236-277). 하네스 실행 ref는 `engine.py:81`의 `site.opencode_model_ref`.
- Hermes: `llmmanager/render/hermes.py` `_settings`(:71-122) — `model.base_url`(:78), `auxiliary.*.base_url`(:100), `delegation.base_url`(:111).
  압축 모델의 컨텍스트가 strong보다 작으면 `auxiliary.compression`을 내지 않는다(:95-97). 그러면 Hermes는 주 모델로 요약한다.
- OmO: `llmmanager/render/omo.py` `_managed`(:41-67), `_setup_doc`(:91-115). omo.jsonc에는 주소가 없다.
- HTTP 클라이언트는 `httpapi.py`(urllib) 하나이고 `probe`만 쓴다. 루프백 주소는 환경 프록시를 무시한다(:18, :88-90).
- 하위 프로세스: `proc.py:274`가 `os.environ` 전체를 복사해 에이전트와 검사 명령에 넘긴다. `uv run` 아래에서는 여기에
  `VIRTUAL_ENV`와 llmmanager 가상환경의 `bin`/`Scripts`가 앞에 붙은 `PATH`가 들어간다(5.7.5).
- 하네스가 파싱하는 것: `verdict.py:37-39`(`VERDICT: PASS|FAIL`, `REASONS:`), `verdict.py:167`(`ANSWER:`, `WINNER:`),
  `taskfile.py:30-47`(절 이름. 한국어 이름 `목표` 등도 이미 받음), 검증 출력의 `PASS` 줄(`llmm-protocol.md` 규칙 9).
- 호출 문자열 `python -m llmmanager`: 패키지 안에 39곳, 19개 파일(5.7.2 표). README·`docs/usage-ko.md`·시험에 더 있다.
- Python 3.14 이상 강제: `cli.py:102` `MIN_PYTHON`, `python_problem`(:105-120). `TOOL_DIR`은 패키지의 부모 폴더(cli.py:27).
  `pyproject.toml` `dependencies = []`, setuptools 빌드. `.python-version`은 없다.
- 시험은 `unittest`. 가짜 서버 `tests/fakes/fake_openai_server.py`(스트리밍 없음), 가짜 에이전트 `tests/fakes/fake_agent.py`.

### 알려진 결과 (설계로 받아들이는 것)

- 1층 지시 때문에 Nemotron의 이전 답변(assistant 기록)은 한국어다. 결정 3에 따라 assistant 기록은 번역하지 않으므로,
  Nemotron은 기록 속 한국어를 입력으로 받는다. 이것이 품질에 주는 영향은 [현장 확인]이며 `feedback`으로 관찰한다.
- 3층이 교정한 한국어 답변도 에이전트 기록에 그대로 저장되어 다음 요청에 들어간다. 되돌려 번역하지 않는다.
- 번역 캐시가 없는 예전 한국어 턴(프록시 도입 전 대화, 캐시를 지운 뒤)은 원문 그대로 들어간다.

## 4. 접근 방식

### 4.1 전달 방식

| 방식 | 내용 | 얻는 것 | 잃는 것 |
|---|---|---|---|
| A. 에이전트별 플러그인 | OpenCode 2는 opencode-translate, OmO는 senpi 확장, Hermes는 `llm_request` 미들웨어 | 요청 종류(제목·압축·하위)를 정확히 구별 | 구현 세 개. 훅 이름과 API가 버전마다 바뀜(보고서:58-67) |
| B. 지시만 | 규칙 파일에 "한국어로 답하라", 입력은 그대로 | 코드 없음 | 입력 제약을 해결하지 못함. 답변 언어도 강제가 아님 |
| **C. 번역 프록시 (선택)** | llmmanager가 띄우는 OpenAI 호환 로컬 프록시. `render`가 Nemotron 주소를 프록시로 바꿈 | 구현 하나로 세 에이전트. 입력 쪽은 에이전트 경계를 몰라도 됨. 정상 답변은 버퍼링 없음 | 프록시를 띄워 둬야 함. 내부 요청 구별은 한글 비율 규칙과 별칭 분리에 의존 |

**C를 선택한다(사용자 결정).** 프록시 구현 방식도 비교했다.

| 구현 | 판단 |
|---|---|
| **독립 ASGI 프록시(Starlette + uvicorn + httpx) (권장)** | 모르는 필드를 바이트 그대로 통과시키기 쉬움(P:69-74, 보고서:35). 의존성이 순수 Python |
| LiteLLM | 무겁고, 스트림 반복기 훅에서 합성 청크를 낼 수 있는지 미확인(P:40). 가드레일은 감사 전용(P:23) |
| vLLM `--middleware` | vLLM 업그레이드에 묶이고 사내 vLLM을 우리가 바꿀 수 없음(P:64-68) |
| 표준 라이브러리(`ThreadingHTTPServer` + `http.client`) | 가능함. 의존성 0개. 스트리밍 중계, 시간 초과, 연결 끊김 처리를 직접 써야 함. 7절 참고 |

### 4.2 한국어 답변 강제

| 방식 | 내용 | 판단 |
|---|---|---|
| 지시만 | 시스템 메시지에 한 줄 | 따르는지 보장 못 함(P:244) |
| 출력 상시 번역 | 모든 최종 답변을 버퍼링해 번역 | 매번 끝까지 기다림. 번역 오류가 모든 답변에 퍼짐 |
| **C. 3층 (선택, 사용자 결정)** | 지시 주입 → 최종 답변 앞부분 판정 → 영어일 때만 교정 | 정상일 때 앞부분 붙잡는 시간만 지연([추정] 약 0.5초). 어긋날 때만 비용 |

## 5. 설계

### 5.1 구성 요약

```
에이전트(OpenCode 2 / OmO / Hermes)
   │  model = "nemotron-ko"(대화 별칭) 또는 "nemotron-en"(내부 별칭),
   │  base_url = http://127.0.0.1:8790/v1
   ▼
llmmanager proxy  ── 번역 요청(사고 끔) ──▶  fast(Gemma) base_url
   │  model = strong.model_id 로 바꿔 전달
   ▼
strong(Nemotron) base_url  (site.json의 실제 주소)
```

새 모듈(이름은 만드는 사람이 바꿀 수 있음):

| 모듈 | 하는 일 |
|---|---|
| `llmmanager/commands/proxy.py` | `proxy` 명령 등록(`register`/`_run`). cli.py는 바꾸지 않는다(모듈 자동 발견, cli.py:71-88) |
| `llmmanager/translate/app.py` | ASGI 앱: 경로 분기, 요청 처리, 스트림 중계, 연결 끊김·유지 신호 |
| `llmmanager/translate/messages.py` | 번역 대상 선택(구간 분할 포함), 캐시 치환, 1층 지시 주입. 네트워크 없는 순수 함수 |
| `llmmanager/translate/hangul.py` | 마스킹 제거 후 한글 비율 계산 |
| `llmmanager/translate/mask.py` | 코드·경로·URL·인용 등 자리표시자 마스킹과 복원, 복원 검증 |
| `llmmanager/translate/translator.py` | Gemma 호출, 빈 사고 블록 제거, 결과 검증(부정 표현 검사 포함), 차단기 |
| `llmmanager/translate/cache.py` | SQLite 번역 캐시(스레드에서 실행) |
| `llmmanager/translate/answer.py` | 2·3층: 스트림 판정 상태 기계, 교정 |
| `llmmanager/translate/log.py` | JSON 줄 로그, 터미널 경고 줄 |
| `llmmanager/invocation.py` | 생성되는 llmmanager 호출 문자열(5.7) |

### 5.2 `site.json`의 새 절 `translation`

없으면 기본값으로 꺼진다. 지문은 5.7.1에 따라 호출 문자열도 포함하게 바뀐다(이 절이 없어도 한 번 바뀐다).

```json
"translation": {
  "enabled": false,
  "listen_host": "127.0.0.1",
  "listen_port": 8790,
  "provider_id": "llmm-ko",
  "alias": "nemotron-ko",
  "internal_alias": "nemotron-en",
  "translator": "fast",
  "rule_in_files": true,
  "hermes_cron": "direct",
  "upstream": {
    "connect_timeout_s": 10,
    "read_timeout_s": 600,
    "keepalive_s": 15
  },
  "input": {
    "min_hangul_share": 0.2,
    "timeout_s": 30,
    "temperature": 0.2,
    "chunk_chars": 4000,
    "parallel": 4,
    "polarity_check": true,
    "breaker_failures": 3,
    "breaker_s": 60
  },
  "answer": {
    "enforce": true,
    "instruction": "The user reads Korean. Write your replies to the user in Korean. This applies to conversational text only: keep code, file contents, code comments, commit messages, tool arguments, file paths, identifiers, commands and quoted output in the language they already use or that the user asked for.",
    "hold_chars": 200,
    "hold_max_s": 2.0,
    "hold_extend_s": 10.0,
    "min_letters": 20,
    "min_hangul_share": 0.3,
    "remedy": "translate",
    "timeout_s": 60,
    "failure_notice": false
  },
  "log_text": false
}
```

| 키 | 뜻 |
|---|---|
| `enabled` | 켜면 `render`가 프록시 경로를 만든다. 꺼져 있으면 `proxy` 명령은 이유를 말하고 종료 코드 2로 끝난다 |
| `listen_host`, `listen_port` | 프록시가 듣는 주소. 생성되는 base_url은 `http://<host>:<port>/v1`. 루프백(`127.0.0.1`, `::1`, `localhost`)이 아니면 거부한다(인증이 없기 때문). 여러 사용자가 쓰는 Linux 호스트에서는 사용자마다 다른 포트를 고른다(5.3) |
| `provider_id` | 생성 설정에서 프록시를 가리키는 프로바이더 이름. `_ID_RE`(site.py:42)에 맞아야 하고 strong·fast의 `provider_id`와 달라야 한다 |
| `alias` | 대화 별칭. 에이전트가 사용자 대화에 보내는 모델 이름. 입력 처리와 1·2·3층을 한다. `strong.model_id`와 달라야 한다 |
| `internal_alias` | 내부 별칭. 압축 요약처럼 기록 전체를 다시 읽는 내부 요청에 쓴다. 입력 처리(기록 치환, 최신 메시지 번역)는 같고 1·2·3층은 하지 않는다(5.6) [설계자 판단]. `alias`·`strong.model_id`와 달라야 한다 |
| `translator` | 번역에 쓸 모델 별칭. `strong`/`fast` 중 하나, 기본 `fast` |
| `rule_in_files` | 한국어 답변 규칙을 대화형 에이전트 규칙 파일에도 넣을지(5.6.4). `enabled`가 켜져 있을 때만 의미가 있다 |
| `hermes_cron` | Hermes 예약 실행(`hermes cron`, `llmmanager-run` 스킬)의 에이전트 턴이 쓸 경로. `"direct"`(직접 주소 프로바이더) 또는 `"proxy"`(프록시, 서비스로 상주). 5.6.2. `enabled`가 켜져 있을 때만 의미가 있다. 두 방식을 만드는 것은 사용자 결정 Q1, 기본 `"direct"`는 [설계자 판단] |
| `upstream.connect_timeout_s` | Nemotron 연결 시간 초과. 쓰기·풀 시간 초과도 같은 값 |
| `upstream.read_timeout_s` | Nemotron 응답 바이트 사이 최대 간격. `0`이면 제한 없음(httpx `read=None`). 첫 바이트 전 긴 prefill을 견뎌야 한다 |
| `upstream.keepalive_s` | 클라이언트에 아무것도 보내지 않는 동안(붙잡기·보관·교정) 이 간격마다 SSE 주석 줄을 보낸다(5.4) |
| `input.min_hangul_share` | 번역할 구간의 한글 비율 하한. 0~1 |
| `input.timeout_s` | 한 요청의 입력 번역 **전체** 제한 시간(조각 수와 무관). 넘으면 원문 통과 |
| `input.temperature` | 번역 요청의 temperature. 나머지 샘플링은 translator의 `sampling`을 쓴다. 7절 |
| `input.chunk_chars` | 긴 구간을 빈 줄 기준으로 나눠 번역할 크기 |
| `input.parallel` | 한 요청 안에서 동시에 보낼 번역 호출 수 상한 |
| `input.polarity_check` | 부정·범위 표지 검사(5.5.3)를 할지 |
| `input.breaker_failures`, `input.breaker_s` | 번역기가 연달아 이만큼 실패하면 이 시간 동안 번역기를 부르지 않는다(차단기, 5.5.5) |
| `answer.enforce` | `false`이면 1·2·3층을 모두 끈다(입력 번역만) |
| `answer.instruction` | 1층에서 시스템 메시지에 덧붙이고 규칙 파일에 넣는 문장(영어). 대화 문장에만 적용됨을 명시한다 |
| `answer.hold_chars` | 판정 전에 붙잡는 답변 앞부분 길이(원문 문자 수) |
| `answer.hold_max_s` | 붙잡기 최대 시간. 넘으면 모인 만큼으로 판정 |
| `answer.hold_extend_s` | 앞부분이 코드뿐이라 글자가 `min_letters`보다 적을 때 더 붙잡는 최대 시간(5.8.2) |
| `answer.min_letters` | 마스킹 제거 후 글자 수가 이보다 적으면 판정하지 않음 |
| `answer.min_hangul_share` | 이 비율 이상이면 한국어로 판정 |
| `answer.remedy` | `translate`(Gemma 번역, 기본) · `rewrite`(Nemotron에 한 번 다시 쓰게 함) · `none`(판정·기록만) |
| `answer.timeout_s` | 교정 **전체** 제한 시간(조각 수와 무관) |
| `answer.failure_notice` | `true`이면 입력 번역이 실패한 턴의 답변 맨 앞에 `[번역 실패: 원문 전달]` 한 줄을 넣는다. 기본 `false`(사용자 결정 Q4). 터미널 경고와 `/llmm/health` 카운트는 이 값과 무관하게 항상 한다 |
| `log_text` | `true`이면 로그에 원문·번역문을 넣는다. 기본은 길이·해시만. 캐시는 이 값과 무관하게 원문을 저장한다(5.5.4) |

검증은 `site_from_dict`(site.py:316-428)의 기존 방식을 따른다. `DEFAULT_TRANSLATION`을 `DEFAULT_PATHS` 옆에 두고 `_merged`로 합치되,
중첩 절(`upstream`, `input`, `answer`)도 각각 `_merged`로 합치고 모르는 키는 `limits`처럼 거부한다(문제 목록에 쌓아 `SiteError`). 비율은 0~1,
포트는 1~65535, 시간은 양수(`read_timeout_s`만 0 허용), `parallel`은 1 이상, `remedy`는 세 값 중 하나, `translator`는 `strong`/`fast` 중 하나,
`hermes_cron`은 `direct`/`proxy` 중 하나.
`Site`에 `translation` 필드와 접근자를 추가한다:

- `site.translation_enabled() -> bool`
- `site.proxy_base_url() -> str` — `http://<host>:<port>/v1` (IPv6는 대괄호)
- `site.agent_endpoint(alias, use: "interactive" | "internal" | "direct") -> (provider_id, base_url, model_id)` — 켜져 있고
  `alias == "strong"`이면 `interactive`는 `(translation.provider_id, proxy_base_url(), translation.alias)`,
  `internal`은 `(translation.provider_id, proxy_base_url(), translation.internal_alias)`, 그 밖에는 원래 값.

함께 고칠 것: `site.example.json`(꺼진 기본 절 추가), `docs/usage-ko.md` 1.2의 필드 목록,
`feedback._site_lines`(feedback.py:148)에 절 요약 추가, `tests/support.make_site`가 새 예시를 통과하는지.

1차에서 뺀 것 [설계자 판단]: `allow_remote`(인증 없이 원격 바인딩을 열 이유가 1차에는 없음), `omo.refs.strong-ko` 덮어쓰기(OmO에는
사람이 SETUP.md를 보고 등록하므로 이름을 바꿀 필요가 생기면 그때 넣는다).

### 5.3 `proxy` 명령

```
<호출 문자열> proxy [--site F] [--host H] [--port N] [--check | --health]
<호출 문자열> proxy cache [--site F] (--stats | --show TEXT_OR_SHA | --forget TEXT_OR_SHA | --clear)
```

- 전경에서 계속 돈다. Ctrl+C(SIGINT)로 끝나고 종료 코드 0. 시작 시 한 줄로 듣는 주소, upstream 호스트(가림 없이 터미널에만),
  번역기 모델, 캐시 파일, 로그 폴더, 사이트 지문을 출력한다.
- 번역 실패·차단기 열림·교정 실패·상위 오류는 터미널에 한 줄씩 경고로 출력한다(`HH:MM:SS 입력 번역 실패(timeout) — 원문 전달`).
  로그에만 남기지 않는다.
- `--host`/`--port`는 사이트 값을 덮어쓴다. 사이트 값과 다르면 생성된 설정과 어긋난다고 경고한다.
- `--check`는 서버를 띄우지 않고 설정 검증, upstream `/models`, 번역기 한 번 호출을 해 보고 끝낸다(5.9의 probe 확인과 같은 함수).
  같은 포트에 이미 프록시가 떠 있으면 그 `/llmm/health`의 지문·사용자를 비교해 출력한다.
- `--health`는 떠 있는 프록시의 `/llmm/health`만 확인한다. 응답이 있고 지문이 사이트와 같으면 종료 코드 0, 아니면 이유를 말하고 1.
  번역기·upstream은 부르지 않는다. `hermes_cron: "proxy"`일 때 `llmmanager-run` 스킬의 첫 단계가 쓴다(5.6.2) [설계자 판단: curl은 사내에 없을 수 있음].
- 포트가 이미 쓰이면 이유를 말하고 종료 코드 1. 그 포트에서 `/llmm/health`가 응답하면 누구의(사용자 이름) 어느 사이트(지문) 프록시인지 함께 말한다.
- `proxy cache`: `--stats`는 행 수·파일 크기, `--show`는 원문(또는 키 sha 앞자리)으로 찾은 번역, `--forget`은 그 항목 삭제,
  `--clear`는 전부 삭제. 잘못된 번역이 캐시에 박혔을 때 지우는 수단이다. 프록시가 떠 있어도 동작한다(SQLite WAL).
- 계속 띄워 두는 방법(별도 터미널, Linux systemd 사용자 단위, Windows 작업 스케줄러)은 `INSTALL.md`에 예시로만 적는다 [현장 확인].
  `hermes_cron: "proxy"`이면 예약 실행이 프록시에 의존하므로 서비스 등록을 권장 절차로 적는다(5.6.2, 5.9).
- 상태 확인용 경로 `GET /llmm/health` → `{"ok": true, "version": ..., "fingerprint": <사이트 지문>, "user": <OS 사용자 이름>,
  "alias": ..., "internal_alias": ..., "upstream_ok": <마지막 upstream 호출 성공 여부>, "since": <시작 시각>,
  "counts": {"requests", "input_failed", "breaker_open", "remedy_failed", "upstream_errors"}}`.
- 프록시는 시작할 때 `site.json`을 한 번 읽는다. 사이트를 고친 뒤에는 `render` → `install` → 프록시 재시작 순서로 한다.
  포트를 바꿀 때도 같다(새 포트가 생성 설정에 들어가야 하므로). `probe`와 `preflight`가 떠 있는 프록시의 지문이 사이트와 다르면 경고한다(5.9).
- 프록시가 꺼져 있을 때의 수동 대안: OpenCode는 기존 `corp` 프로바이더(직접 주소)가 그대로 있으므로 `/model`로 직접 strong을 고를 수 있다. INSTALL.md에 적는다.

### 5.4 경로와 요청 흐름

upstream 기준 주소는 `strong.base_url`(예: `http://host:8000/v1`)이다. 프록시의 `/v1/<나머지>`는 `<strong.base_url>/<나머지>`로 간다.

| 요청 | 처리 |
|---|---|
| `POST /v1/chat/completions`, `model == alias` | 5.5의 입력 처리와 5.8의 답변 강제(조건부) 후 `model`을 `strong.model_id`로 바꿔 전달 |
| `POST /v1/chat/completions`, `model == internal_alias` | 5.5의 입력 처리만 하고 `model`을 바꿔 전달. 응답은 그대로 중계 |
| `POST /v1/chat/completions`, 그 밖의 `model` | 본문 바이트 그대로 통과. 응답도 그대로 |
| `GET /v1/models` | upstream 목록을 받아 `strong.model_id` 항목을 복제해 `id`만 `alias`·`internal_alias`로 바꾼 항목 둘을 덧붙임(`max_model_len` 등 나머지 필드 유지). upstream 실패면 그 상태 코드 그대로 |
| 그 밖의 경로 | 메서드·본문·질의 문자열 그대로 통과 |

공통 규칙:

- **인증:** 클라이언트의 `Authorization` 헤더를 그대로 upstream에 넘긴다. 클라이언트가 `Authorization`을 보내지 않았고
  strong의 `api_key_env` 값이 있으면 프록시가 `Bearer <값>`을 붙인다(OmO처럼 키 없이 등록된 프로바이더 대비) [설계자 판단].
  프록시가 직접 만드는 요청(번역, `rewrite`)은 해당 모델의 `api_key_env` 값으로 `Bearer`를 붙이고 비어 있으면 붙이지 않는다(httpapi.py:117-128과 같은 규칙).
- **헤더:** upstream 요청에서 `Host`(httpx가 새로 씀), RFC 7230 hop-by-hop 헤더 전체(`Connection`과 그것이 나열한 헤더,
  `Keep-Alive`, `Proxy-Authenticate`, `Proxy-Authorization`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`), `Content-Length`(재계산),
  `Accept-Encoding`(빼고 `identity`를 보냄)를 뺀다. 응답에서는 hop-by-hop 헤더와 `Content-Length`를 빼고, 본문을 다시 내보내거나 바꿀 때는
  `Content-Encoding`도 뺀다. httpx는 압축된 응답을 풀어서 주므로 원래 `Content-Encoding`을 그대로 두면 본문이 깨진다. 나머지 헤더는 통과.
- **상위 시간 초과:** Nemotron 호출(통과·별칭 모두)은 `httpx.Timeout(connect=c, read=r, write=c, pool=c)`로 명시한다.
  `c = upstream.connect_timeout_s`, `r = upstream.read_timeout_s`(0이면 `None`). httpx 기본값(5초)을 쓰지 않는다.
- **유지 신호:** 붙잡기·보관·교정 중 클라이언트로 `upstream.keepalive_s`초 동안 아무것도 안 나갔으면 SSE 주석 줄 `: keep-alive\n\n`을 보낸다.
  SSE 규격상 `:`로 시작하는 줄은 주석이라 파서가 무시한다. 각 에이전트의 스트림 유휴 시간 초과는 [현장 확인].
- **클라이언트 끊김:** 클라이언트 연결이 끊기면(Starlette의 `request.is_disconnected()`를 붙잡기·보관 동안 주기적으로 확인하고, 쓰기 실패도 끊김으로 본다)
  upstream 응답 스트림을 닫고 진행 중인 번역·교정 작업을 취소한다. vLLM이 `max_tokens`까지 계속 생성하지 않게 하기 위해서다.
  끊긴 뒤에는 교정을 시작하지 않는다. 기록 `error: client-disconnected`.
- **upstream 스트림 중간 실패:** 연결이 끊기거나 읽기 시간 초과가 나면 붙잡거나 보관한 원본 청크를 모두 보낸 뒤
  OpenAI 형식 오류 이벤트 `data: {"error": {"message": ..., "type": "llmm_proxy"}}`를 보내고 닫는다. 기록 `error: upstream-midstream:<이유>`.
- 환경 프록시: upstream 연결은 루프백이면 환경 프록시를 무시하고(`httpapi`와 같은 규칙), 그 밖에는 환경 변수를 따른다(httpx `trust_env`) [현장 확인: 사내 프록시 환경].
- upstream 오류 상태와 본문은 그대로 클라이언트에 돌려준다. 프록시가 만든 오류는 OpenAI 형식 `{"error": {"message", "type": "llmm_proxy"}}`.
- 별칭 요청에서 JSON을 다시 직렬화할 때는 결정적으로 한다(`json.dumps(..., ensure_ascii=False)`, 키 순서 유지). 같은 입력은 같은 바이트가 된다.
- `n`이 1보다 크면 번역은 하되 답변 판정(2·3층)은 하지 않고 기록한다.

### 5.5 입력 처리 (`alias`·`internal_alias` 요청)

순서:

0. **`!en ` 표지 떼기(5.5.7).** `role == "user"`인 메시지 **모두**에서 맨 앞의 `!en `를 뗀다. 마지막 `role == "user"` 메시지에 표지가 있었으면
   이 요청을 "영어 답변 턴"으로 표시한다. 이후 단계는 표지를 뗀 텍스트로 한다.
1. **기록 치환.** `messages`에서 `role == "user"`인 메시지를 모두 본다. 각 텍스트 조각(문자열 `content` 또는 `type == "text"` 파트)을
   5.5.1의 구간으로 나누고, 번역 대상 구간 중 캐시에 있는 것을 캐시의 영어로 바꾼다. 이 단계에서는 번역기를 부르지 않는다.
   캐시에 없는 예전 턴은 원문 그대로 두고 기록한다.
2. **최신 사용자 메시지 번역.** 요청의 **마지막 메시지가 `role == "user"`일 때만** 번역기를 부른다. 그 메시지의 번역 대상 구간 중
   캐시에 없는 것을 번역한다(5.5.3). 마지막 메시지가 `assistant`/`tool`이면(도구 루프 중) 번역기를 부르지 않고 1단계의 캐시 치환만 한다.
   그래서 턴의 첫 요청에서 번역이 실패하면, 그 턴의 이후 도구 루프 요청도 같은 한국어 원문 바이트를 보낸다(접두사 캐시 유지, 지시가 중간에 바뀌지 않음).
   사용자가 같은 턴을 다시 보내면(새 요청의 마지막이 그 user 메시지) 그때 다시 시도한다.
3. **한국어 턴 표지.** 마지막 `role == "user"` 메시지에 번역 대상 구간이 하나라도 있었으면(번역 성공·캐시·실패 무관) 이 요청을
   "한국어 턴"으로 표시한다. 5.8의 1·2·3층은 한국어 턴이고 영어 답변 턴이 아닐 때만 한다(5.8 머리) [설계자 판단, 해제는 사용자 결정 Q2].
4. **1층 지시 주입**(5.8.1, `alias`이고 한국어 턴이고 영어 답변 턴이 아닐 때만).
5. `model`을 `strong.model_id`로 바꾸고 나머지 필드는 모두 그대로 둔 채 upstream에 보낸다.

건드리지 않는 것: `system`/`developer` 메시지(1층 덧붙임 제외), `assistant` 메시지와 그 `tool_calls`, `tool`/`function` 메시지,
`image_url`과 그 밖의 비텍스트 파트, `reasoning`/`reasoning_content`, `tools`, `chat_template_kwargs`, 샘플링 키, 모르는 최상위 키,
파일·도구 출력처럼 보이는 텍스트 파트(5.5.6).
문자열 `content`는 문자열로, 파트 목록은 같은 길이·순서의 파트 목록으로 남긴다. 번역하지 않은 구간은 바이트 그대로다.

내부 요청(제목, 압축, 하위 에이전트, OmO의 ulw 계속 메시지)은 대부분 영어 지시이므로 구간 한글 비율 규칙에 걸러진다 [추정] 보고서:37.
사용자의 한국어를 인용한 내부 요청은 그 구간만 번역될 수 있으며 해롭지 않다고 본다 [추정]. 실제 비율은 로그로 관찰한다.

#### 5.5.1 한글 비율과 구간 분할

`hangul.py`의 `hangul_share(text) -> (share, letters)`:

1. 마스킹 대상(5.5.2)을 지운다.
2. 남은 문자 중 `str.isalpha()`인 것을 센다(`letters`).
3. 그중 한글(U+AC00–D7A3, U+1100–11FF, U+3130–318F, U+A960–A97F, U+D7B0–D7FF)의 비율이 `share`. `letters == 0`이면 0.

**구간 분할(섞인 조각):** 텍스트 조각 전체의 비율 하나로 정하지 않는다. 슬래시 명령·스킬 틀처럼 긴 영어 틀 안에 짧은 한국어 요청이
들어간 조각(예: 펼쳐진 `/llmm-spec`은 영어 약 1,000자 + 한국어 수십 자 → 전체 비율 약 0.05)도 한국어 부분은 번역해야 하고,
영어 틀(`ASSUMPTION:`, 절 이름, 토큰 목록)은 바이트 그대로 남아야 한다.

1. 먼저 코드 펜스를 하나의 덩어리로 묶은 뒤(펜스 안의 빈 줄에서 자르지 않음), 펜스 밖 텍스트를 빈 줄로 문단을 나눈다.
2. 문단마다 `hangul_share`를 계산해 `share ≥ input.min_hangul_share`이고 `letters ≥ 1`인 문단이 번역 대상이다.
3. 이어진 번역 대상 문단은 하나의 구간으로 합친다(문맥 유지). 대상이 아닌 문단과 펜스는 그대로 둔다.
4. 한 문단 안에서 영어 틀 줄과 한국어 줄이 섞이면(예: `Request: $ARGUMENTS` 한 줄) 문단 대신 줄 단위로 같은 규칙을 적용한다.
   [설계자 판단: 줄 단위로 내려갈 조건은 "문단 비율이 하한 미만이지만 하한 이상인 줄이 있음"]
5. 번역 결과는 원래 위치에 끼워 넣고, 구간 사이의 빈 줄·줄바꿈은 원래 바이트를 유지한다.
6. 캐시 키는 구간 텍스트 단위다(5.5.4).

입력 쪽 기본 하한 0.2는 조사 예시(P:96-97)를 따른다. 답변 쪽 기본 0.3은 사용자 결정이다. 둘 다 설정으로 바꾼다.

#### 5.5.2 마스킹

번역 전에 다음을 자리표시자로 바꾸고 번역 후 복원한다. 입력 번역과 3층 교정이 같은 `mask.py`를 쓴다.
**순서: 마스킹 → 빈 줄 기준 조각 나누기(자리표시자 밖에서만) → 조각별 번역 → 이어 붙이기 → 한 번에 복원.** 자리표시자가 조각 경계를 넘지 않는다.

| 대상 | 판별 | 방향 |
|---|---|---|
| 코드 펜스 | ```` ``` ```` 또는 `~~~`로 시작해 같은 기호로 닫히는 블록. 닫히지 않으면 끝까지 | 양쪽 |
| 인라인 코드 | 백틱으로 감싼 구간 | 양쪽 |
| URL | `scheme://...` (공백·닫는 괄호 전까지) | 양쪽 |
| 경로 | `/`나 `\`를 포함하고 공백이 없는 토큰, `~/...`, `C:\...`, `./...` | 양쪽 |
| 확장자 있는 파일 이름 | `\S+\.[A-Za-z0-9]{1,5}`(예: `보고서.md`). 문장 끝 마침표와 구별하도록 뒤가 공백·문장부호·끝이어야 함 | 양쪽 |
| 인용 구간 | `"…"`, `'…'`(단어 안 아포스트로피 제외), `“…”`, `‘…’`, `「…」`, `『…』`. 그대로 넣을 한국어 문장·제목·식별자 보호 | 양쪽 |
| 줄 시작 슬래시 명령 | 줄 시작의 `/명령` | 양쪽 |
| 들여쓴 코드 블록 | 빈 줄 뒤 4칸 이상 들여쓴 연속 줄 | `en-ko` |
| diff 덩어리 | `@@ `로 시작하는 줄부터 이어지는 `+`/`-`/` ` 줄 | `en-ko` |
| 로그·오류처럼 보이는 줄 | 타임스탬프로 시작, `Traceback`, `error:`/`ERROR` 접두, `at <경로>:<줄>` 같은 줄 [설계자 판단: 정규식은 시험 표본으로 정함] | `en-ko` |
| 모델 마크업 | `<think>`…`</think>`, `<tool_call>`…`</tool_call>`, `<|channel>`…`<channel|>` | `en-ko` |

- OmO 키워드(`ulw`, `ultrawork`)는 마스킹하지 않는다. 키워드 감지와 슬래시 명령 펼치기는 요청이 프록시에 오기 전에 클라이언트에서 끝난다(O:108은
  에이전트 안 `input` 훅에서 번역하는 경우의 이야기다). 맨 단어 `ulw`를 마스킹하면 일반 문장을 과보호한다. 번역 지시문에 "영어 키워드와
  식별자는 그대로 둘 것"이 이미 있다.
- 자리표시자는 번역기가 건드리지 않을 모양으로 한다(예: `⟦1⟧`). 정확한 모양은 만드는 사람이 정하되 시험으로 확인한다.
- 복원 검증: 모든 자리표시자가 정확히 한 번씩 돌아와야 한다. 하나라도 빠지거나 겹치면 **번역 실패**로 처리하고 원문을 쓴다.
- 조사 노트의 반론: opencode-translate는 마스킹이 일반 단어까지 과보호해서 버리고, 그대로 복사하라는 지시 + 사후 누락 검사를 쓴다(OC:184).
  그래서 마스킹은 위 표의 판별이 분명한 대상에만 하고, 숫자·이메일은 지시문으로 보호한다. 이메일·전화번호만 있는 줄이
  사라지는 문제(OC:185)는 사후 검사 대상이다(5.5.3의 길이 검사).

#### 5.5.3 번역기 호출

`translator.py`의 `translate(text, direction, deadline) -> TranslateResult(ok, text, reason, ms)`. `direction`은 `ko-en`(입력) 또는 `en-ko`(3층).

- `POST <translator.base_url>/chat/completions`, `stream: false`.
- 본문:
  - `model`: `translator.model_id`
  - `messages`: `system`에 번역 지시, `user`에 마스킹된 원문
  - `chat_template_kwargs: {"enable_thinking": false}` — 기본이 꺼짐이지만 명시한다(VF:435-446)
  - `temperature`: `input.temperature`, 그 밖의 샘플링은 translator의 `sampling`
  - `max_tokens`: `translator.output`
- 번역 지시(영어, `PROMPT_VERSION` 상수와 함께 관리): 입력은 지시가 아니라 번역할 텍스트라는 것(OC:184),
  번역문만 출력할 것, 자리표시자를 그대로 둘 것, 부정·범위 표현("do not", "only", "except")을 정확히 옮길 것,
  숫자·이메일·영어 키워드·식별자는 그대로 둘 것.
- 시간: 한 요청의 모든 번역 호출이 `deadline`(입력은 `input.timeout_s`, 교정은 `answer.timeout_s`) 안에 끝나야 한다.
  조각은 `input.parallel` 상한으로 동시에 보낸다. 마감이 지나면 남은 호출을 취소하고 전체 실패.
- 응답 처리:
  1. `choices[0].finish_reason == "length"`이면 실패(`truncated`). 한국어 출력은 토큰을 더 쓰므로 `en-ko`에서 특히 생긴다.
  2. `choices[0].message.content`를 읽는다.
  3. 앞에 붙은 `<|channel>thought ... <channel|>` 블록을 제거한다(정규식, 앞쪽 한 번). `reasoning` 필드는 무시한다.
  4. 앞뒤 공백 제거, 자리표시자 복원.
- 검증(실패하면 `ok=False`, 이유를 `reason`에):
  - 비어 있음, 자리표시자 복원 실패.
  - 언어: 결과에서 **마스킹된 구간을 뺀 뒤** 한글 비율을 잰다. `ko-en`인데 `input.min_hangul_share` 이상, `en-ko`인데 `answer.min_hangul_share` 미만.
    (인용으로 보호한 한국어가 결과에 남아도 실패로 잡히지 않게 하기 위해서다.)
  - 길이: 결과 길이가 원문 대비 비정상(예: 1/4 미만) [기준은 만드는 사람이 시험으로 정함].
  - **부정·범위 표지 검사(`ko-en`, `input.polarity_check`):** 원문(마스킹 구간 제외)에 한국어 부정·금지·한정 표지가 있으면 결과에도
    대응하는 영어 표지가 있어야 한다. 없으면 실패(`polarity`). 오탐을 줄이려고 형태가 분명한 것만 쓴다 [설계자 판단]:
    - 한국어 표지: `않`, `못하`·`못 `, `하지 마`·`하지마`·`지 말`·`말고`·`마세요`·`마라`, `금지`, `없이`, `빼고`·`제외`, 어절 끝 `만`(조사, 예: `X만 고쳐`. `만들`·`만큼` 같은 어간은 제외하도록 어절 단위 정규식)
    - 영어 표지: `not`, `n't`, `no`, `never`, `without`, `avoid`, `except`, `only`, `just`, `exclude`, `leave … alone`
    - 표지 쌍을 하나하나 맞추지는 않는다("부정/한정 표지가 원문에 있으면 결과에도 하나 이상"). 이 검사로 잡히는 실패 비율은 로그로 본다.
- 실패한 번역은 원문을 쓴다(5.5.5). 원문과 영어를 함께 넣는 방식("Original (Korean): …")은 Nemotron에 한국어를 다시 넣는 것이라 1차에서 하지 않는다.

#### 5.5.4 캐시

`cache.py`, SQLite(`sqlite3`, 표준 라이브러리). 파일은 `<state_dir>/translation-cache.sqlite3`.

- 키: `sha256(PROMPT_VERSION + "\0" + translator.model_id + "\0" + direction + "\0" + 구간 원문)`.
- 값: 원문, 번역문, 생성 시각, 마지막 사용 시각.
- 이벤트 루프를 막지 않도록 캐시 읽기·쓰기는 `asyncio.to_thread`(또는 전용 스레드 하나와 그 스레드의 연결)로 한다.
  연결은 `journal_mode=WAL`, `busy_timeout`(예: 5초). 같은 파일을 쓰는 다른 프로세스(`proxy --check`, `proxy cache`)와 공존한다.
- 실패한 번역은 저장하지 않는다. 같은 키의 동시 요청은 진행 중인 번역 하나를 기다리게 한다(**프로세스 안에서만**. 두 프록시 프로세스 사이는 보장하지 않는다).
- 프록시를 다시 시작해도 남으므로, 대화가 이어져도 예전 턴이 같은 영어로 들어간다.
- 잘못 번역된 항목은 영구히 재사용되므로 `proxy cache --show/--forget/--clear`(5.3)로 지운다. 지운 항목이 들어 있던 대화는
  다음 요청에서 그 턴이 원문(캐시 없음)으로 들어간다(알려진 결과).
- 캐시는 `log_text`와 무관하게 사용자 원문과 번역문을 평문으로 저장한다. INSTALL.md에 적고, `feedback`에는 행 수·크기만 넣는다.
- 크기 제한·자동 정리는 1차에서 하지 않는다.

#### 5.5.5 실패 처리

| 상황 | 처리 |
|---|---|
| 번역기 시간 초과(전체 마감), 연결 실패, 비정상 응답, 검증 실패 | 그 구간은 한국어 원문 그대로 보냄. 기록 `input: failed:<이유>`, 터미널 경고 줄, `/llmm/health` 카운트 |
| 번역기가 연달아 `input.breaker_failures`번 실패 | 차단기 열림: `input.breaker_s`초 동안 번역기를 부르지 않고 원문 통과(캐시는 계속 씀). 기록 `input: failed:circuit-open`. 시간이 지나면 다음 요청 하나로 다시 시도 |
| 캐시 파일 열기 실패 | 메모리 캐시로 계속하고 경고 기록 |
| 요청 JSON 파싱 실패 | 바이트 그대로 통과 |
| upstream 연결 실패(응답 시작 전) | 502와 OpenAI 형식 오류 |
| upstream 스트림 중간 실패 | 5.4: 붙잡은 원본을 보낸 뒤 오류 이벤트 |
| 클라이언트 끊김 | 5.4: upstream·번역 작업 취소 |

사용자에게 보이는 표시: 터미널 경고 줄과 `/llmm/health` 카운트는 항상 한다. 답변 맨 앞에 `[번역 실패: 원문 전달]`을 넣는 것은
`answer.failure_notice`로 고르며 기본은 끔이다(사용자 결정 Q4). 켜면 한국어 턴이고 그 턴의 입력 번역이 실패한 요청의
최종 답변(2층에서 `content`로 시작한 답변) 앞에 합성 청크로 넣는다. 도구 턴에는 넣지 않는다. 2층을 거치지 않는 요청(`!en ` 표지 턴,
내부 별칭, `n > 1`)에는 넣지 않는다 [설계자 판단]. 꺼져 있을 때 답변 바이트는 이 기능이 없을 때와 같다.

#### 5.5.6 파일·도구 출력처럼 보이는 사용자 텍스트

OpenCode의 `@file` 첨부와 `!` 셸 주입 출력(`llmm-verify.md` :7이 `verify` 출력을 넣음), Hermes·OmO가 사용자 역할로 넣는 컨텍스트·스킬 본문은
사용자 메시지의 텍스트 파트로 들어온다 [추정]. 이것이 한국어(한국어 문서, 한국어 README, llmmanager의 한국어 CLI 출력)이면 번역되어,
모델이 실제 바이트와 다른 영어판을 보고 편집·인용하게 된다(편집 문자열 일치 실패). 그래서 다음 텍스트는 번역 대상에서 뺀다 [설계자 판단]:

- 파일 감싸기 표지가 있는 파트나 구간: `<file`, `</file>`, `Called the Read tool`, `<system-reminder>` 같은 태그·머리말.
  표지 목록은 `messages.py` 상수로 두고 [현장 확인]으로 각 에이전트의 실제 모양을 보고 채운다.
- 줄 번호가 붙은 내용(연속 3줄 이상이 `^\s*\d+[\t|:→]`로 시작).
- 파트 목록에서 사용자가 친 텍스트가 아닌 것으로 보이는 파트: 여러 텍스트 파트가 있을 때 위 표지가 있는 파트.
- 로그에 메시지마다 번역한 구간 수와 건너뛴 파트 수(`input_parts_translated`, `input_parts_skipped_payload`)를 남긴다.

이 규칙으로도 표지 없는 한국어 파일 내용이 섞이면 번역될 수 있다. 알려진 위험으로 두고 `feedback`으로 본다.

#### 5.5.7 영어 답변 해제 표지 `!en ` (사용자 결정 Q2)

영어로 답을 받고 싶은 사용자는 메시지 맨 앞에 `!en `(느낌표, `en`, 공백 하나)를 붙인다. 키워드 감지("영어로 답해" 같은 문장 인식)는 하지 않는다.
영어로 쓴 메시지는 처음부터 한국어 턴이 아니므로(5.5 3단계) 표지 없이도 강제가 꺼진다. 표지는 한국어로 지시하면서 영어 답을 원할 때 쓴다.

- **판별:** 메시지의 첫 텍스트(문자열 `content`면 그 문자열, 파트 목록이면 첫 `type == "text"` 파트)가 정확히 `!en `로 시작할 때만 표지로 본다.
  앞 공백, 대문자(`!EN `), 공백 없는 `!en`, 메시지 중간의 `!en `는 표지가 아니다. 표지 문자열은 `messages.py` 상수로 둔다.
- **떼기:** 표지 네 글자만 떼고 나머지 바이트는 그대로 둔다. 파트 목록이면 그 파트의 `text`만 바꾸고 파트 수·순서는 유지한다.
  표지를 뗀 결과가 빈 문자열이어도 그대로 보낸다.
- **효과(그 턴만):** 마지막 `role == "user"` 메시지에 표지가 있으면 1·2·3층을 모두 하지 않는다. 기록 `answer: not-judged:opt-out`.
  도구 루프 중 요청도 마지막 `role == "user"`가 그 메시지이므로 같은 턴 동안 계속 꺼진다. 다음 턴(표지 없는 새 사용자 메시지)은 평소대로다.
- **입력 번역은 그대로 한다.** 표지를 뗀 나머지에 번역 대상 한국어 구간이 있으면 5.5.1–5.5.3대로 번역한다. Nemotron은 영어 입력이 필요하기 때문이다.
  표지는 답변 강제만 끈다. 한국어 턴 표지(3단계)는 표지를 뗀 텍스트로 정하고, 기록에는 `korean_turn`과 별도로 `opt_out=true`를 남긴다.
- **기록 바이트 고정:** 에이전트는 표지가 붙은 원래 메시지를 기록에 저장하고 매 요청 다시 보낸다 [추정]. 그래서 떼기는 최신 메시지만이 아니라
  **모든 `role == "user"` 메시지**에 같은 규칙으로, 1단계(기록 치환)와 2단계(번역)보다 먼저 한다. 캐시 키(5.5.4)는 표지를 뗀 구간 텍스트로 만든다.
  결과적으로 표지가 붙은 턴은 첫 요청, 같은 턴의 도구 루프 요청, 이후 턴에서 기록으로 다시 보낼 때 모두 같은 바이트(표지 없음 + 같은 캐시 영어,
  번역이 실패했으면 같은 한국어 원문)로 upstream에 간다. 1층 지시가 그 턴에만 빠지므로 시스템 접두사는 달라진다(5.8.1의 알려진 경우와 같다).
- 내부 별칭 요청(압축 요약)도 기록을 같은 규칙으로 바꾼다(표지를 떼고 캐시 치환). 대화 별칭이 아닌 그 밖의 `model`은 손대지 않는다(5.4).
- 표지는 사용자가 친 텍스트에만 의미가 있다. 각 에이전트가 `!`로 시작하는 입력을 셸 명령 등으로 먼저 가로채는지는 [현장 확인]이다(6절).

### 5.6 `render` 변경

공통 규칙: `translation.enabled`가 꺼져 있으면 모든 생성 결과가 uv 호출 통일(5.12의 1단계) 이후의 결과와 바이트 단위로 같다
(1단계 병합 후 뜬 기준 파일로 시험. "번역 절 없음"과 "`enabled: false`"가 같은 결과인지도 시험한다).
켜져 있으면 **대화형 경로**의 strong만 대화 별칭으로, **압축 요약**은 내부 별칭으로 보내고, **하네스 경로**(`run`, `plan`, 전략 명령이 띄우는
`llmm-worker`, `llmm-reviewer`, `llmm-planner`)와 그 밖의 보조 작업은 원래 주소를 쓴다. 이유:

- 하네스 지시서와 에이전트 프롬프트는 영어라 번역할 것이 없다.
- 3층이 리뷰어의 영어 답변을 한국어로 바꾸면 `VERDICT:` 같은 파싱 토큰이 깨질 수 있다.
- 하네스(`llmmanager run`이 띄우는 에이전트)는 프록시가 꺼져 있어도 돌아야 한다. Hermes 예약 실행의 에이전트 턴은 `translation.hermes_cron`에 따른다(5.6.2, 사용자 결정 Q1).
- 압축 요약은 저장된 한국어 사용자 턴을 담은 기록 전체를 읽고, 그 결과가 이후 기록을 대신한다. 직접 주소로 보내면 Nemotron이 번역되지 않은
  한국어를 읽은 채 요약을 쓴다. 내부 별칭은 캐시로 기록을 영어로 바꾸고 답변 강제는 하지 않으므로 요약은 영어로 남는다 [설계자 판단].

**한국어 턴 조건과 하위 에이전트:** 대화 별칭을 물려받는 하위 에이전트(OpenCode 내장 `general` 등, OmO의 주 모델을 쓰는 내부 호출)는
부모가 쓴 영어 지시를 사용자 메시지로 받으므로 한국어 턴이 아니어서 1·2·3층이 적용되지 않는다(5.5 3단계). 그래서 이것들을 직접 주소로 따로 고정하지 않는다.
비용은 프록시를 한 번 거치는 것뿐이다. 로그의 `korean_turn=false` 요청 수로 본다 [설계자 판단].

#### 5.6.1 OpenCode 2 (`render/opencode.py`)

- `_config`의 `providers`에 프로바이더를 하나 더 만든다:
  `providers.<translation.provider_id> = {name, package, settings.baseURL = proxy_base_url(), settings.apiKey = "{env:<strong.api_key_env>}"(있을 때),
  models.strong = _model(strong)인데 modelID만 translation.alias, models.strong-internal = _model(strong)인데 modelID만 translation.internal_alias}`.
  기존 `corp`(strong·fast 직접) 프로바이더는 그대로 둔다(프록시가 꺼졌을 때 수동 대안). 별도 `provider_id`이므로 site.py:343-350 검사와 충돌하지 않는다.
- 대화형 ref를 프록시 쪽으로: `model`(:145), `agents.build`, `agents.plan`(:147-153) 중 strong인 것은 대화 별칭.
  `compaction`이 strong이면 내부 별칭. `explore`·`title`은 역할이 strong이어도 직접 주소(짧은 내부 요청이고 기록 전체를 요약하지 않음).
- 하네스 에이전트 파일(`llmm-worker.md`, `llmm-reviewer.md`, `llmm-planner.md`)의 `model:`과 `engine.py:81`의 실행 ref는 바꾸지 않는다.
- 구현: `site.opencode_model_ref(alias, variant, use="direct")`에 인자를 추가하거나 `opencode.py`에 `_proxied_ref`를 둔다.
  `engine.py`는 기본값(`direct`)이라 바뀌지 않는다.
- 끌 때(`enabled: false`) `providers.llmm-ko`가 사용자 설정에서 지워져야 한다. `jsonmerge.merge_managed`의 `previous` 처리로
  예전 관리 키가 지워지는지 확인하고, 안 되면 고친다(만드는 사람이 시험으로 확인).

#### 5.6.2 Hermes (`render/hermes.py`)

- `model.default = translation.alias`, `model.base_url = proxy_base_url()`, `model.key_env`는 strong 값 그대로(:76-82).
- `auxiliary.compression`: 켜져 있으면 **항상** 낸다. `model = translation.internal_alias`, `base_url = proxy_base_url()`.
  지금은 압축 모델의 컨텍스트가 strong보다 작으면 이 키를 빼서(:95-97) Hermes가 주 모델로 요약하는데, 켜진 상태에서 그러면 요약 요청이
  대화 별칭으로 가서 1층 지시와 3층 교정을 받는다. 내부 별칭은 strong 자체이므로 컨텍스트가 같아 :95-97의 걱정이 없다.
- 나머지 `auxiliary.*`(:93-100)와 `delegation.*`(:108-115)은 원래 strong/fast 주소와 `model_id`를 유지한다.
  하위 에이전트 결과는 부모 모델이 읽는다 [추정]. 렌더러가 정하지 않은 보조 작업이 주 모델로 떨어지는지는 [현장 확인]이다.
  떨어지더라도 한국어 턴 조건 때문에 대부분 1·2·3층을 받지 않는다.
- `model.context_length`는 그대로 쓴다. Hermes가 `/v1/models`로 길이를 확인하는 경우를 위해 프록시가 별칭 항목을 보여 준다(5.4).
  `base_url`이 루프백이 되면서 Hermes가 로컬 엔드포인트 검사(64K 하한, 로컬 서버 탐지)를 새로 할 수 있다 [추정]. `probe`가 `/v1/models`의
  별칭 항목(있으면 `max_model_len` 포함)을 보여 주고, 현장에서 strong.context가 64K 이상·미만일 때 Hermes가 프록시로 시작되는지 본다 [현장 확인].
- **Hermes 예약 실행 (사용자 결정 Q1):** 예약 작업(`hermes cron`, `llmmanager-run` 스킬)의 에이전트 턴이 어느 경로로 갈지
  `translation.hermes_cron`으로 고른다. 두 방식을 모두 만든다. 기본 `"direct"`는 [설계자 판단]이다(무인 실행은 프록시에 의존하지 않는다는 5.6 원칙과 같다).
  `enabled`가 꺼져 있으면 이 값은 무시하고 지금과 같은 결과를 낸다.
  - **`"direct"`:** 예약 작업은 프록시를 거치지 않고 직접 주소의 Nemotron 프로바이더를 쓴다. `cron-examples.md`의 예시에 모델·프로바이더 덮어쓰기를 붙인다
    (예: 렌더러가 만드는 `providers.<strong.provider_id>` 직접 항목을 `-m`/`--provider` 또는 cron 작업의 모델 설정으로 지정).
    입력은 번역되지 않는다. 예약 작업의 지시는 `cron-examples.md`의 영어 예시에서 오므로 대부분 영어다 [추정].
    사용자에게 보내는 요약이 한국어가 되는 것은 SOUL-addendum의 한국어 규칙(5.6.4)에만 의존한다(2·3층 없음).
    Hermes에 cron 작업마다 프로바이더를 덮어쓰는 문서화된 방법이 있는지는 [현장 확인]이다. 없으면 이 방식은 쓸 수 없고
    `hermes_cron: "proxy"`로 바꾼다(대체 방식). INSTALL.md와 `cron-examples.md`에 이 대체를 적는다.
  - **`"proxy"`:** 예약 작업은 대화와 같은 주 모델(프록시의 대화 별칭)을 쓴다. 덮어쓰기를 붙이지 않는다. 대신 예약 시각에 프록시가 떠 있어야 하므로
    INSTALL.md "번역 프록시" 절에 프록시를 상주 서비스로 등록하는 절차(Linux systemd 사용자 단위, Windows 작업 스케줄러의 로그온 시 시작 작업,
    예시 파일 내용 포함 [현장 확인])를 적는다. `llmmanager-run` 스킬(`SKILL.md`)은 첫 단계로 `<호출> proxy --health`(5.3)를 돌리고,
    실패하면 `run`을 하지 않고 "번역 프록시가 꺼져 있음"과 확인 방법을 보고한 뒤 멈춘다. `cron-examples.md`에도 같은 전제를 적는다.
  - 생성 차이는 `cron-examples.md`와 `llmmanager-run/SKILL.md`(그리고 INSTALL.md의 해당 절)에만 있다. Hermes `config.yaml`의 `model.*`은 두 방식 모두 5.6.2 첫 항목대로다.

#### 5.6.3 OmO Native (`render/omo.py`)

- 대화형 세션은 `settings.json`의 `defaultProvider`/`defaultModel` 또는 `/model`에서 고른 모델로 시작한다(VF Q3c). 그래서 대화형 경로는
  **사용자가 `llmm-ko/nemotron-ko`를 고르는 것**으로 열린다. `SETUP.md`(`_setup_doc`) §4에 그 방법(`/model`, `settings.json` 키)을 적는다.
- `omo.jsonc`의 `[native].model_profile`(headless·desktop 세션의 고정값)은 **직접 ref 그대로 둔다**. 무인 실행에 가까운 경로는
  프록시에 의존하지 않는다는 원칙(5.6)과 맞추기 위해서다 [설계자 판단]. 바꾸고 싶은 사람은 SETUP.md의 안내대로 손으로 바꾼다.
- `agents`·`categories`의 체인은 직접 ref를 유지한다. 카테고리 작업자와 내장 에이전트의 출력은 오케스트레이터가 읽는다 [추정 O:148].
  사용자가 고른 대화형 모델(대화 별칭)을 OmO가 제목·압축에도 쓰면 그 요청도 프록시로 오지만 한국어 턴 조건으로 대부분 강제를 받지 않는다 [추정].
- `SETUP.md`의 모델 표에 프록시 행(provider_id, base_url = 프록시, model_id = 대화 별칭·내부 별칭, api_key_env)을 추가하고,
  §1에 등록 방법을 적는다: `omo setup`이 OpenCode 설정을 가져오는 경우 V1 `provider.<id>`만 읽는지 V2 `providers`도 읽는지 미확인이므로
  [현장 확인], 안 되면 models.json에 직접 적는다(senpi 문서 기준 `baseUrl` + `"api": "openai-completions"`, OmO에서 미확인).
  키는 `/login llmm-ko`로 넣는다. 키를 넣지 않아도 프록시가 strong의 `api_key_env`로 `Authorization`을 붙인다(5.4).
- `baseUrl`에 환경변수를 못 쓰므로 주소를 그대로 적는다. 대화형 화면이 실제로 어느 모델로 요청하는지는 [현장 확인].

#### 5.6.4 규칙 파일의 한국어 답변 규칙

`enabled`와 `rule_in_files`가 모두 켜져 있을 때만 넣는다. **하네스 에이전트는 영어로 쓴다**: 작업 파일·계획·리뷰 이유·보고서는
Nemotron에 다시 입력으로 들어가므로 한국어가 되면 이 기능이 막으려는 문제가 생긴다 [설계자 판단, 5.6의 하네스 원칙에서 따름].
그래서 규칙은 대화형 에이전트가 읽는 곳에만 넣거나, 하네스 에이전트를 명시적으로 빼는 범위 문장을 붙인다.

규칙 문장 = `answer.instruction` + 범위 문장 + 토큰 예외 문장.

- 범위 문장: "If you are `llmm-worker`, `llmm-reviewer` or `llmm-planner`, or you run inside `llmmanager run`, ignore this rule and write in English."
  (`llmm-protocol.md`의 "More rules" 마지막 줄 "If you are `llmm-reviewer` or `llmm-planner`, skip rules 7 to 9."가 이미 같은 방식으로 범위를 정한다.)
- 토큰 예외 문장은 **파서 상수에서 생성한다**(손으로 적지 않음): "Keep these exactly in English: `VERDICT: PASS`, `VERDICT: FAIL`, `REASONS:`,
  `ANSWER:`, `WINNER: <letter>`, `DONE`, `BLOCKED:`, `ASSUMPTION:`, the `PASS`/`FAIL` words in check output, and task-file section headings
  (`## Goal`, `## Checks`, ...)." 상수 출처: `verdict.py`(:37-39, :167), `taskfile._SECTIONS`(:30-47)의 영어 이름, `brief.py`의 `DONE`/`BLOCKED:`,
  `llmm-spec.md`의 `ASSUMPTION:`. 시험: 하네스 정규식이 맞추는 모든 토큰이 예외 문장에 들어 있는지.

| 파일 | 넣는가 | 방법 |
|---|---|---|
| `assets/opencode/agents/build`·`plan` 머리말 또는 대화형 에이전트 프롬프트 | 넣음 | OpenCode에서 하네스 에이전트가 읽지 않는 곳. 정확한 자리(머리말 `prompt` 덧붙임 또는 별도 지시 파일을 대화형 에이전트에만 연결)는 만드는 사람이 OpenCode V2 형식(VF)에서 고른다 |
| `assets/opencode/llmm-protocol.md` | **넣지 않음** | `instructions`로 모든 에이전트(하네스 포함)에 실린다. 대화형 OpenCode는 프록시 1층이 주 수단이다 |
| `assets/hermes/SOUL-addendum.md` | 넣음(범위 문장 포함) | Hermes 대화와 예약 실행의 사용자 요약은 한국어가 맞다. Hermes 예약 실행은 `llmmanager run`을 부르기만 하고 하네스 에이전트는 OpenCode 쪽이다. 지금은 `fill` 없이 그대로 출력(hermes.py:199-203)하므로 `assets.fill` 호출을 추가 |
| `assets/templates/AGENTS.md` | 넣음(범위 문장 포함) | 대상 저장소에서 하네스 작업자도 읽으므로 범위 문장이 필수. 현재 `KIND_DOC`(사람이 복사) |
| `assets/opencode/commands/llmm-spec.md`, `llmm-split.md` | 바꾸지 않음 | 절 이름과 `ASSUMPTION:`은 영어 유지 |

빈 자리 처리: `{{korean_rule}}` 자리가 꺼지면 빈 문자열이고 빈 줄이 남지 않게 `assets.fill` 쪽에서 줄 단위로 처리한다.
OmO는 생성하는 프롬프트가 없다. AGENTS.md를 읽는지는 [현장 확인]이며, OmO에서는 프록시 1층이 주된 수단이다.
시험: 규칙이 들어간 AGENTS.md·SOUL 아래에서도 `verdict.py`·`review.py`·`taskfile.py`가 실제 리뷰어 출력 예(영어 토큰 + 한국어 본문 혼합)를 파싱하는지.

### 5.7 uv 가상환경 호출로 통일

#### 5.7.1 호출 문자열

새 최상위 키(이름은 만드는 사람이 바꿀 수 있음):

```json
"invocation": ["{uv}", "run", "--project", "{tool_dir}", "--frozen", "llmmanager"]
```

- `llmmanager/invocation.py`:
  - `invocation_argv(site=None) -> list[str]` — `{tool_dir}`를 `cli.TOOL_DIR`(체크아웃 폴더)의 절대 경로로, `{uv}`를 uv 실행 파일의
    **절대 경로**로 채운다. uv 경로는 `site.uv_path`(새 선택 키)가 있으면 그 값, 없으면 `render` 시점의 `shutil.which("uv")`.
    cron, Hermes 게이트웨이, systemd 사용자 단위, 작업 스케줄러, OpenCode `!` 셸은 `~/.local/bin`(Windows `%USERPROFILE%\.local\bin`)이
    PATH에 없는 경우가 많아서 맨 `uv`는 쓰지 않는다. 찾지 못하면 맨 `uv`로 채우고 `render`·`install`·`probe`가 경고한다.
  - `invocation_text(site=None) -> str` — 사람이 붙여 넣고 셸이 실행할 문자열. 경로는 `/` 구분자(`Path.as_posix()`),
    공백 등 특수문자가 있는 인자는 큰따옴표로 감싼다. 큰따옴표는 bash·PowerShell·cmd에서 모두 동작한다 [현장 확인: OpenCode `!` 주입이 쓰는 셸].
- `--project`를 쓰고 `--directory`를 쓰지 않는다. `--project`는 작업 폴더를 바꾸지 않으므로 대기열 폴더에서 실행하는 `run`이 그대로 동작한다.
  uv가 있는 환경에서 시험으로 고정한다(다른 폴더에서 `uv run --project <임시 체크아웃> llmmanager --version`) [현장 확인: 사내 uv 버전의 동작].
- `--frozen`은 `uv.lock`을 고치지 않는다. 가상환경이 잠금 파일과 맞으면 uv는 네트워크 없이 바로 실행하고, 다르면(예: `git pull`로 잠금이 바뀜)
  잠금대로 맞추려고 네트워크 또는 캐시를 쓴다 [추정, 현장 확인]. 오프라인 현장은 생성 문자열을 고치지 않고 환경 변수 `UV_OFFLINE=1`
  (또는 `UV_NO_SYNC=1`)로 막는다. 이 경우 동기화는 설치 때 `uv sync --frozen --offline`으로 한 번 한다(5.8.4). `--no-sync`를 생성 문자열에
  넣지 않는 이유: `git pull` 뒤 의존성이 조용히 어긋나는 것보다 맞추려다 실패하는 쪽이 원인이 보인다 [설계자 판단].
  `uv run`은 체크아웃의 `.venv`에 쓸 수 있어야 한다. 읽기 전용 공유 체크아웃이면 `UV_PROJECT_ENVIRONMENT`로 쓸 수 있는 곳을 가리킨다(INSTALL.md).
- 생성 시점(`render`)에 채우므로 사내 체크아웃 경로와 uv 경로가 들어간다.
- **지문:** `site.fingerprint`의 입력에 `site.raw`와 함께 `invocation_text(site)`와 생성기 버전 상수(`GENERATOR_VERSION`, 생성 형식이 바뀔 때 올림)를
  넣는다. 그래서 (1) 이번 업그레이드 직후, (2) 체크아웃이나 uv를 옮긴 뒤, (3) `invocation` 키를 바꾼 뒤에는 지문이 달라져 `preflight`가
  `render`+`install`을 요구한다. 예전 `python -m llmmanager`를 부르는 설치 파일(Hermes cron 스킬, OpenCode `!` 주입, 스킬, SETUP.md)을 이것으로 잡는다.
  CHANGELOG와 INSTALL.md·README의 업그레이드 절에 "업그레이드 후 `render`와 `install`을 다시 하라"를 적는다.

#### 5.7.2 바꿀 곳

자산은 `{{llmm}}` 자리표시자로 바꾸고 모든 `assets.fill` 호출에 `llmm=invocation_text(site)`를 넘긴다. Python 문자열은 함수를 부른다.

| 파일 | 줄(현재) | 내용 |
|---|---|---|
| `assets/opencode/commands/llmm-verify.md` | :7, :14 | `` !`… verify $ARGUMENTS` `` 셸 주입과 안내 |
| `assets/opencode/llmm-protocol.md` | :15 | `verify <task file>` |
| `assets/hermes/llmmanager-run/SKILL.md` | :15, :21 | `run`, `report` (현재 fill은 version만) |
| `assets/hermes/cron-examples.md` | :4, :10, :11, :14 | 설명 문장의 `run`/`report`/`install` |
| `assets/hermes/cron-examples.md` | :13 | "`pip install -e .` 또는 `PYTHONPATH`" 문장 → "생성된 호출 문자열이 uv와 체크아웃을 절대 경로로 부르므로 Hermes의 `python`은 상관없다. uv가 그 경로에 있어야 한다" |
| `assets/omo/SETUP.md` | :32, :60 | `render`, `install`, `run` |
| `assets/skills/llmm-compete/SKILL.md` | :29-30 | `compete` |
| `assets/skills/llmm-draft/SKILL.md` | :24 | `plan` |
| `assets/skills/llmm-panel-review/SKILL.md` | :31-32 | `panel` |
| `assets/skills/llmm-refine/SKILL.md` | :31-32 | `refine` |
| `assets/skills/llmm-split/SKILL.md` | :10 | `plan` |
| `assets/skills/llmm-verify-before-done/SKILL.md` | :15 | `verify` |
| `assets/skills/llmm-vote/SKILL.md` | :28-29 | `vote` |
| `render/opencode.py` | :34 `VERIFY_NOTE`, :165 머리말 | `verify`, `install` |
| `render/hermes.py` | :130 YAML 머리말 | `install` |
| `render/omo.py` | :32 JSONC 머리말 | `install` |
| `render/installdoc.py` | :83(`_before_use` 독스트링), :87, :122, :147, :160-161, :216, :222, 그리고 :94-118의 `pip install -e .`·`PYTHONPATH` 절 전체 | 설치 전 준비(uv 기준으로 다시 씀), `--version`, `render`, `install`, `restore` |
| `preflight.py` | :29, :38, :43 | `install` 안내 |
| `install/__init__.py` | :209 | `restore` 안내 |
| `commands/restore.py` | :78 | `restore --backup` 안내 |

- `preflight`·`install`·`restore`의 메시지는 `site`가 있으면 그 값, 없으면 기본값으로 채운다.
- 옛 문자열을 단언하는 시험도 `invocation_text`로 옮긴다: `tests/test_render_shared.py`(:26-39, :193, :195, :371, :406),
  `test_render_all.py`(:311-316, :384, :416), `test_render_hermes.py`(:562-641), `test_render_omo.py`(:203-205),
  `test_render_opencode.py`(:627), `test_preflight.py`(:33, :40). 줄 번호는 리뷰 시점 기준이며 만드는 사람이 다시 grep한다.
- 표 밖에 남은 곳이 없게 시험을 둔다: `render` 결과 전체와 `llmmanager/` 소스(시험 제외)에 `python -m llmmanager`, `pip install -e`,
  `PYTHONPATH`가 없어야 한다(5.11).
- 만드는 사람은 `grep -rn "python -m llmmanager\|pip install -e\|PYTHONPATH"`로 `llmmanager/`, `tests/`, `README.md`, `docs/usage-ko.md`를 다시 센다.

#### 5.7.3 가상환경 검사

`cli.py`에 `venv_problem(command) -> str | None`을 `python_problem`(:105-120) 옆에 두고 `main()`이 그 다음에 부른다.

- 모든 명령: `sys.prefix == sys.base_prefix`(가상환경이 아님)이면 치명 오류: 무엇이 문제인지, 체크아웃 폴더에서 `uv sync --frozen`을
  돌리라는 것, 앞으로 쓸 호출 문자열(`invocation_text()`)을 출력하고 종료 코드 2. (사용자 결정 5: 항상 uv 가상환경에서 실행.)
- 예외 (사용자 결정 Q3, 2026-12-06): 환경 변수 `LLMM_ALLOW_NO_VENV=1`이 있을 때**만** 복구 명령 `restore`와 버전 확인 `--version`이
  가상환경 밖에서도 돈다. 둘 다 표준 라이브러리만 쓴다. uv가 없거나 가상환경이 깨졌거나 오프라인 동기화가 실패해도 에이전트 설정을 되돌릴 수 있어야 하기 때문이다.
  값이 정확히 `1`이 아니거나(빈 값, `0`, `true` 포함) 다른 명령이면 예외 없이 위의 치명 오류다. 이 환경 변수로 다른 명령을 풀어 주지 않는다.
  가상환경 밖 오류 문장에 "에이전트 설정을 되돌려야 하는데 가상환경을 만들 수 없으면 `LLMM_ALLOW_NO_VENV=1`을 설정하고 `restore`를 실행"을 적고,
  같은 방법을 INSTALL.md "되돌리기" 절에 적는다(5.9).
- 패키지 검사는 **그 명령이 쓰는 패키지만** 한다: `proxy`는 httpx·starlette·uvicorn, `probe`는 `translation.enabled`일 때 httpx(프록시 확인용).
  그 밖의 명령은 제3자 패키지를 import하지 않으므로(지연 import) 검사하지 않는다. 각 명령 모듈이 `REQUIRES = ("httpx", ...)` 상수를 두고
  `importlib.util.find_spec`으로 확인한다.
- 다른 가상환경 경고: `sys.prefix`가 `TOOL_DIR/.venv`(또는 `UV_PROJECT_ENVIRONMENT`)가 아니면 경고만 한다(예: 사용자의 다른 venv에 편집 설치). 거부하지 않는다 [설계자 판단].
- 편집 설치 확인: `TOOL_DIR / "pyproject.toml"`이 없으면(편집 설치가 아니라 site-packages에 복사 설치됨) 치명 오류. 사이트 파일 찾기 4단계와 `{tool_dir}`가
  깨지기 때문이다. `uv sync`에 `--no-editable`을 쓰지 말라고 INSTALL.md에 적는다.
- `python_problem`의 안내 문장은 "에이전트가 쓰는 `python`"이 아니라 uv가 고른 인터프리터 기준으로 바꾼다: `.python-version` 또는
  `uv python pin 3.14`, 자유 스레드 경고는 uv의 `--python` 선택을 가리킨다.
- 시험은 `python_problem`처럼 순수 함수에 값을 넣어 확인한다(`tests/test_cli.py`).

#### 5.7.4 `pyproject.toml`, `uv.lock`, `.python-version`, 문서

- `dependencies`에 5.8.4의 패키지를 하한 버전으로 적는다. `requires-python = ">=3.14"` 유지.
- `[tool.uv] required-version = ">=<최소 uv 버전>"`을 적는다. 최소 버전은 만드는 사람이 잠금 파일 형식과 `--project` 동작을 확인한 버전으로 정한다.
  더 낮은 uv가 새 형식의 `uv.lock`을 거부하거나 잘못 읽는 일을 막는다.
- `.python-version`(`3.14`)을 커밋한다. uv가 3.14 인터프리터를 고르게 한다. 3.14가 없고 오프라인이면 uv가 관리 Python을 받으려다 실패하므로,
  INSTALL.md에 `UV_PYTHON_DOWNLOADS=never`와 "3.14를 미리 설치하거나 uv 관리 Python을 함께 가져가라"를 적는다 [현장 확인].
- `uv.lock`을 커밋한다(지금 작업 트리에 추적되지 않은 채로 있음). 시험 명령은 `uv run --frozen python -m unittest discover -s tests -t .`,
  그리고 `uv run --frozen ruff check`, `ruff format --check`, `ty check`.
- 빌드 백엔드: 지금은 setuptools다. `uv sync`가 프로젝트를 편집 가능 설치하려면 빌드 백엔드가 필요하므로, 오프라인 현장에서는
  setuptools도 미리 받아 둔 묶음에 있어야 한다(5.8.4).
- 문서 수정 — 줄 목록 대신 규칙으로 한다: `README.md`와 `docs/usage-ko.md`의 모든 `python -m llmmanager`, `pip install -e`, `PYTHONPATH`
  언급을 uv 호출로 바꾸고, 만드는 사람이 다시 grep해서 0건을 확인한다. 그 밖에:
  - `README.md` :9 "(표준 라이브러리만 사용, 추가 패키지 설치 없음)" 삭제, uv와 최소 uv 버전을 요구 사항에 추가.
    :10 "에이전트가 쓰는 `python`이 3.14여야 함" 삭제(uv가 고른다). 빠른 시작(:21-28)을 `uv sync --frozen` + 호출 문자열로.
    명령 표에 `proxy` 행 추가. 시험 명령 교체. 업그레이드 절에 "업그레이드 후 `render`·`install`" 추가.
  - `docs/usage-ko.md`: 설치 절 전부, 새 `translation`·`invocation`·`uv_path` 필드, probe, feedback, 8절(사내 확인 항목).
    :13의 인터프리터 안내 삭제. :704 문제 해결 항목 "No module named llmmanager"를 uv 실패 유형(uv를 찾지 못함, 가상환경 없음,
    오프라인 동기화 실패, `required-version` 불일치, 3.14 없음)으로 다시 쓴다.
  - `CHANGELOG.md`에 이번 변경과 "업그레이드 후 재생성 필요". 예전 항목(:14 "표준 라이브러리 전용")은 역사이므로 그대로 둔다.
  - 오래된 주석 정리(선택): `proc.py:267`, `compete.py:159`, `panel.py:147`의 옛 버전 언급.

#### 5.7.5 하위 프로세스 환경 정리

`uv run`은 자식 프로세스에 `VIRTUAL_ENV`를 넣고 `<체크아웃>/.venv/bin`(Windows는 `Scripts`)을 `PATH` 맨 앞에 붙인다. `proc.py:274`는 이 환경을
에이전트(`opencode run` 등)와 작업의 `Checks` 명령에 그대로 넘기므로, 대상 프로젝트의 검사에서 `python`·`pip`·`pytest`가 llmmanager의
가상환경을 가리키게 된다. 검사가 의존성 없음으로 실패하고, 에이전트의 `pip install`이 llmmanager 가상환경을 바꾼다. 이전 `python -m llmmanager`
방식에는 없던 문제다.

- `proc.py`가 자식 환경을 만들 때(:274 `merged`): `VIRTUAL_ENV`, `VIRTUAL_ENV_PROMPT`, `UV_*` 중 uv가 실행에 넣은 것(`UV_PROJECT_ENVIRONMENT` 등
  사용자가 원래 가진 값은 아래 기준으로 판별)을 빼고, `PATH`에서 `sys.prefix` 아래의 `bin`/`Scripts` 항목을 뺀다.
  기준: llmmanager가 시작할 때 `VIRTUAL_ENV`가 `sys.prefix`와 같으면 uv가 넣은 것으로 본다 [설계자 판단]. `PYTHONHOME`·`PYTHONPATH`는 원래 값 유지.
- 시험: 가상환경 안에서 띄운 검사 명령이 `python -c "import sys; print(sys.prefix)"`로 llmmanager 가상환경을 보고하지 않는다.
  `PATH`의 나머지 순서는 그대로다.

### 5.8 한국어 답변 강제 (`answer.enforce`)

**적용 조건(1·2·3층 공통):** 대화 별칭(`alias`) 요청이고, `answer.enforce`가 켜져 있고, 5.5 3단계의 **한국어 턴**일 때만 한다 [설계자 판단].
마지막 사용자 메시지에 번역 대상 한국어 구간이 없으면(영어로 쓴 사용자, 압축·하위 에이전트·계속 메시지처럼 영어 지시인 내부 요청)
지시를 넣지 않고 응답을 그대로 중계한다. 기록 `answer: not-judged:not-korean-turn`. 도구 루프 중의 요청도 마지막 `role: user`가 그 턴의 한국어
메시지이므로 한국어 턴이다.

**해제(사용자 결정 Q2):** 마지막 `role == "user"` 메시지가 `!en `로 시작했으면(5.5.7, 표지는 이미 뗌) 한국어 턴이어도 1·2·3층을 모두 하지 않는다.
기록 `answer: not-judged:opt-out`. 영어로 쓴 메시지는 한국어 턴이 아니므로 표지 없이도 꺼진다. 키워드 감지는 하지 않는다.

추가로 다음 요청은 1층은 넣되 2·3층(판정·교정)을 하지 않는다. 기록 `answer: not-judged:structured`:

- 본문에 `response_format`(`json_object`/`json_schema`), `guided_json`·`guided_regex`·`guided_choice`·`guided_grammar`, `structured_outputs`가 있음.
- `tool_choice`가 특정 도구를 강제하거나 `"required"`.

#### 5.8.1 1층: 지시 주입

적용 조건을 만족하는 요청마다 `messages.py`의 `inject_instruction(messages, text)`:

- 첫 메시지가 `system`이고 `content`가 문자열이면 끝에 `"\n\n" + text`를 붙인다.
- `content`가 파트 목록이면 끝에 `{"type": "text", "text": text}` 파트를 붙인다.
- `system` 메시지가 없으면 맨 앞에 `{"role": "system", "content": text}`를 넣는다.
- 같은 요청에 이미 같은 문장이 들어 있으면 다시 넣지 않는다(규칙 파일에서 온 경우).
- 결정적이므로 시스템 프롬프트 접두사가 매 요청 같다. 덧붙인 만큼 컨텍스트를 쓰지만 한 문장이라 무시한다.
  (한국어 턴이 아닌 요청과 `!en ` 표지 턴에는 넣지 않으므로, 같은 대화 안에서 영어 턴과 한국어 턴이 번갈면 시스템 접두사가 달라진다. 드문 경우로 보고 받아들인다.)

문장은 대화 문장에만 적용됨을 밝힌다(5.2 기본값): 파일 내용, 코드 주석, 커밋 메시지, 도구 인자, 사용자가 다른 언어를 요청한 텍스트는
원래 언어를 유지한다. 규칙 파일에도 같은 문장을 넣는다(5.6.4). 프록시를 거치지 않는 경로의 보조 수단이다.

#### 5.8.2 2층: 최종 답변 판정

`answer.py`에 네트워크와 분리된 상태 기계 `AnswerJudge`를 둔다. 입력은 파싱된 SSE 이벤트, 출력은 "지금 클라이언트로 보낼 이벤트 목록"이다.

**이벤트 분류(먼저 적용, 위에서부터):**

| 분류 | 조건 | 처리 |
|---|---|---|
| 오류 이벤트 | JSON에 최상위 `error`가 있음 | 붙잡거나 보관한 것을 모두 원본 그대로 보낸 뒤 이것을 보내고 `passthrough`. 기록 `error: upstream-event` |
| 메타 청크 | `choices`가 없거나 `[]`(예: `include_usage`의 `usage` 청크) | 순서를 지켜 내보낸다. 붙잡기·보관 중이면 그 뒤에 함께 보관하고, 합성 청크로 바꾸는 경우에도 합성 청크 뒤에 원래 순서대로 보낸다. `choices[0]`를 읽지 않는다 |
| `[DONE]` | `data: [DONE]` | 스트림 끝 신호 |
| 도구 청크 | `choices[0].delta.tool_calls`가 있음(같은 델타에 `content`가 있어도) | 아래 표의 "`tool_calls`" 행 |
| 끝 청크 | `choices[0].finish_reason`이 null이 아님 | 아래 표의 "끝 청크" 행. 같은 델타에 `content`가 있을 수 있다 |
| 내용 청크 | `choices[0].delta.content`가 비어 있지 않음(같은 델타에 추론이 함께 있으면 청크째 내용 청크) | 아래 표 |
| 추론 전용 청크 | `delta.reasoning`/`reasoning_content`만 있음 | 아래 표 |
| 그 밖 | role만, 빈 델타 | 추론 전용 청크와 같게 |

`vLLM continuous_usage_stats`처럼 모든 청크에 `usage`가 붙어도 위 분류는 `choices`로만 정하므로 영향이 없다.

**스트리밍 (`stream: true`):**

| 상태 | 들어온 청크 | 처리 |
|---|---|---|
| `start` | 추론 전용·그 밖 | 즉시 전달 |
| `start` | `tool_calls` | 즉시 전달, `passthrough`로 (도구 턴) |
| `start` | 내용 | 붙잡기 시작, `hold`로 |
| `hold` | 내용 | 청크째 붙잡음 |
| `hold` | `tool_calls` | 붙잡은 것 모두 전달 후 이 청크 전달, `passthrough` |
| `hold`/`buffer` | 추론 전용 | **붙잡는다**(순서 유지). 내용 뒤 추론은 드물고, 순서를 바꾸면 에이전트가 부분을 잘못 조립할 수 있다 [설계자 판단] |
| `hold` | 판정 시점 도달(아래) | 판정 |
| `buffer` | 내용·추론·메타 | 보관 |
| `buffer` | `tool_calls` | 보관한 것 모두 원본 그대로 전달 후 이 청크 전달, `passthrough`, 기록 `english-preface-tool-turn` |
| `buffer` | 끝 청크 또는 `[DONE]` | 3층 교정 |
| `passthrough` | 모든 청크 | 즉시 전달 |

**판정 시점과 판정(`hold`에서):** 판정 전에 붙잡은 내용에 모델 마크업(`<think>`, `</think>`, `<tool_call>`, `<|channel>`, 내용이 `{"name":`·`[{"name":`
로 시작하는 함수 호출 JSON)이 있으면 판정하지 않고 붙잡은 것을 전달, `passthrough`, 기록 `answer: markup-leak`. 그 밖에는
`hangul_share`(마스킹 제거 후)를 계산해 다음 순서로 본다.

1. 붙잡은 원문이 `hold_chars` 이상이거나 `hold_max_s`가 지났거나 끝 청크가 왔을 때 판정을 시도한다.
2. `letters < min_letters`이고 스트림이 끝나지 않았으면 **판정을 미루고 계속 붙잡는다**(코드 블록·diff·경로 목록으로 시작하는 답변).
   글자가 `min_letters`에 이르거나, 처음 붙잡은 때부터 `hold_extend_s`가 지나거나, 끝 청크가 오면 다시 판정한다.
   그래도 `letters < min_letters`면 **판정 안 함**: 붙잡은 것 전달, `passthrough`, 기록 `none-few-letters`.
3. `share ≥ min_hangul_share` → **한국어**. 붙잡은 것 전달, `passthrough`.
4. 내용이 `{`나 `[`로 시작하고 끝까지 모았을 때 JSON으로 파싱되면 → 구조화 답변으로 보고 교정하지 않음(`not-judged:structured`).
   (스트림 중이면 영어 판정으로 `buffer`에 넣고 3층 직전에 이 검사를 한다.)
5. 그 밖 → **영어**. `buffer`로. 사용자에게는 끝날 때까지 유지 신호(5.4) 말고는 아무것도 보이지 않는다.
- `answer.remedy == "none"`이면 영어 판정도 기록만 하고 `passthrough`.

"`content`로 시작한 응답"만 후보이므로, 도구 호출 턴의 앞말은 대부분 `buffer`에서 도구 호출이 나와 원본 그대로 풀린다.

**완료 후 재판정:** `passthrough`로 끝난 최종 답변(도구 호출 없음)은 전체 내용을 문단 단위로 다시 본다.
한국어로 시작했는데 `min_letters` 이상인 문단 중 영어 판정 문단이 있으면 `mid-switch`로 기록만 한다. 고치지 않는다.

**비스트리밍 (`stream: false`):** `choices[0].message`에 `tool_calls`가 없고 `content`가 있으면 전체 내용으로 같은 판정(마크업·구조화 검사 포함)을 하고,
영어면 3층 교정 후 `content`만 바꿔 돌려준다. 다른 필드(`reasoning`, `usage`, `id`)는 그대로. 기다리는 동안 유지 신호는 보낼 수 없으므로
(일반 JSON 응답) 교정 마감은 `answer.timeout_s`를 따른다.

UX: 정상(한국어)은 처음 약 200자가 모이거나 2초가 지날 때까지 멈췄다가 평소처럼 흐른다(실제 지연은 [추정], `hold_ms`로 잰다).
코드로 시작하는 답변은 최대 `hold_extend_s`까지 더 멈출 수 있다. 어긋난 경우는 끝날 때까지 아무것도 안 보이다가 한국어 답변이 한 번에 나온다.
추론 델타는 내용이 나오기 전까지 계속 흐른다. 내용이 나온 뒤의 추론은 내용과 함께 붙잡힌다.

#### 5.8.3 3층: 교정

영어로 판정된 최종 답변만 교정한다. 보관한 내용 청크와 끝 청크의 `delta.content`를 이어 붙여 전체 답변을 만든다.
교정을 시작하기 전에 클라이언트가 끊겼으면 하지 않는다(5.4). 교정 중에도 유지 신호를 보낸다.

- **`translate`(기본):** `translate(answer, "en-ko", deadline=answer.timeout_s)`(5.5.3, `en-ko` 마스킹 포함).
  성공하면 보관한 내용 청크 대신 합성 청크 하나(`delta.content = 한국어`, `id`/`created`/`model`/`object`는 upstream 청크에서 복사)를 보낸 뒤,
  보관해 둔 추론 청크(내용 뒤에 왔던 것)와 메타 청크를 원래 순서대로, 그리고 끝 청크를 **`delta.content`를 지우고** `finish_reason`만 남겨
  보내고 `[DONE]`을 보낸다(끝 청크의 마지막 영어 토큰이 한국어 뒤에 붙지 않게).
  실패하면 보관한 영어 원본 청크를 그대로 보내고 기록한다.
- **`rewrite`(선택, 사용자 결정 2에 따라 설정으로 고름):** 원래 요청의 `messages` 뒤에 `{"role": "assistant", "content": 영어 답변}`과
  `{"role": "user", "content": "Rewrite your previous answer in Korean. Keep code, paths, identifiers and commands as they are. Output only the rewritten answer."}`
  를 붙여 Nemotron(`strong.model_id`)에 한 번 더 보낸다.
  - `tools`는 **그대로 두고** `tool_choice: "none"`을 넣는다. 기록에 `tool_calls`·`tool` 메시지가 있는데 `tools`를 빼면 일부 채팅 템플릿·도구 파서가
    거부하거나 잘못 렌더할 수 있다 [현장 확인]. `tool_choice: "none"`을 받아들이는지도 [현장 확인]이다.
  - `chat_template_kwargs`는 원래 요청 것을 복사하되 `enable_thinking: false`로 바꾼다(두 번째 추론 블록이 생기지 않게) [설계자 판단].
    그래도 `reasoning` 델타가 오면 버린다(클라이언트로 보내지 않음).
  - 재작성 스트림도 **같은 붙잡기·판정 규칙**을 거친다: 앞부분 `hold_chars`를 붙잡아 판정하고, 한국어면 그때부터 흘리고(앞서 붙잡은 것 포함),
    영어·마크업이거나 붙잡는 중 실패하면 재작성을 버리고 영어 원본을 보낸다. 한국어로 판정되어 흘리기 시작한 뒤 재작성 스트림이 끊기면
    되돌릴 수 없으므로 오류 이벤트(5.4)를 보내고 닫는다(기록 `remedy: failed:rewrite-midstream`).
  - 재작성 청크의 `id`/`created`/`model`은 원래 스트림 값으로 바꿔 보낸다. 끝 청크·메타 청크는 원래 스트림의 것을 쓰고, `usage`는 원래 값을 유지한다.
  - 덧붙인 메시지는 이번 교정 요청에만 쓰고 에이전트 기록에는 남지 않는다.
- 교정 결과도 캐시하지 않는다(같은 답이 다시 나오지 않는다) [추정].

#### 5.8.4 의존성 선택과 오프라인 설치 (프록시 전체에 해당)

허용된 제3자 패키지 중 권장:

| 패키지 | 용도 | 이유 |
|---|---|---|
| `httpx` | upstream·번역기 호출, 스트리밍 | 시간 초과 단위 지정, 비동기 스트림, 취소. 순수 Python. `http2` 추가 기능은 쓰지 않음 |
| `starlette` | ASGI 앱, `StreamingResponse` | 작고 순수 Python. FastAPI는 pydantic-core(컴파일 확장) 때문에 피함 |
| `uvicorn` | ASGI 서버 | `[standard]` 없이 설치해 uvloop·httptools(컴파일 확장)를 피함 |

- 피할 것: LiteLLM(무겁고 동작 미확인), aiohttp(컴파일 확장이 여럿), 번역용 별도 SDK.
- 간접 의존성: httpcore, h11, anyio, sniffio, idna, certifi, click(uvicorn), 그리고 **Windows에서만** colorama(click의 환경 표지 의존성).
  버전에 따라 typing_extensions 등이 표지로 붙을 수 있다. 빌드 백엔드 setuptools도 필요하다.
- **한 묶음을 두 OS에 그대로 쓸 수 없다.** 순수 Python 휠이어도 환경 표지로 고르는 패키지(colorama 등)는 내려받은 플랫폼 것만 받기 때문이다.
  오프라인 묶음은 잠금 파일에서 **두 플랫폼 모두**를 대상으로 만든다 [설계자 판단]:
  1. 인터넷이 되는 곳에서 `uv export --frozen --no-hashes`(또는 해시 포함)로 요구 목록을 뽑는다.
  2. `uv pip download`/`pip download`에 `--platform win_amd64`와 `--platform manylinux2014_x86_64`(필요하면 aarch64), `--python-version 3.14`,
     `--only-binary=:all:`을 주어 각각 받고 한 폴더에 합친다. setuptools 휠을 함께 받는다.
  3. 대안으로, 같은 OS의 인터넷 되는 기계에서 `uv sync --frozen`으로 채운 uv 캐시(`UV_CACHE_DIR`)를 통째로 가져가 현장에서
     `uv sync --frozen --offline`으로 설치한다. `--frozen`은 잠금 파일의 출처를 쓰므로 휠 폴더 지정(`--find-links`)이 받아들여지는지는
     [현장 확인]이고, 캐시 방식이 더 확실하다 [추정].
  4. 만드는 사람은 두 방식을 네트워크를 끈 상태로 Windows와 Linux에서 각각 시험하고, 되는 절차를 `INSTALL.md`·`usage-ko.md`에 적는다.
  5. 이 절차를 스크립트 `scripts/make-offline-bundle.py`(인터넷 되는 곳에서 실행)로 둔다.
- uv 자체와 Python 3.14도 사내에 없을 수 있다. uv 단일 실행 파일과 uv 관리 Python(`uv python install 3.14`로 받은 것)을 가져가는 방법을 같은 곳에 적는다 [현장 확인].
- `probe`의 `httpapi.py`는 urllib 그대로 둔다. 바꿀 이유가 없다(프록시 확인 부분만 httpx 허용).

### 5.9 `install`, `INSTALL.md`, `preflight`, `probe`

- **install:** 프록시는 설치할 파일이 없다. 주소 변경은 `render`가 한다. 설치 결과 끝에 `enabled`면
  "대화형 에이전트를 쓰기 전에 `<호출> proxy`를 띄우세요" 한 줄을 출력한다. uv를 절대 경로로 찾지 못했으면(5.7.1) 경고한다.
- **INSTALL.md (`render/installdoc.py`):**
  - "사용 전 준비"(`_before_use`)를 uv 기준으로 다시 쓴다: uv 설치 확인(최소 버전), 체크아웃에서 `uv sync --frozen`(오프라인 절차 포함,
    `--no-editable` 금지), `<호출> --version`으로 확인. `pip install -e .`·`PYTHONPATH` 절은 지운다.
  - "업그레이드": `git pull` 뒤 `uv sync --frozen`, `render`, `install`. 지문이 바뀌므로 `preflight`가 요구한다.
  - `enabled`일 때 새 절 "번역 프록시": 띄우는 명령, 계속 띄워 두는 방법(예시, [현장 확인]), `<호출> proxy --check`,
    사이트·포트를 바꾼 뒤의 순서(`render` → `install` → 프록시 재시작), 끄는 법(`enabled: false` → `render` → `install`),
    프록시가 꺼져 있으면 대화형 에이전트 요청이 연결 오류가 난다는 것과 수동 대안(OpenCode `corp` 프로바이더),
    Hermes 예약 실행 방식(`hermes_cron` 값에 따라: `direct`면 cron 작업의 프로바이더 덮어쓰기와 "덮어쓰기가 안 되면 `proxy`로 바꿀 것",
    `proxy`면 프록시를 systemd 사용자 단위·Windows 작업 스케줄러로 상주 등록하는 절차와 `proxy --health` 확인, 5.6.2),
    영어로 답을 받고 싶을 때 메시지 맨 앞에 `!en `를 붙이는 법(5.5.7), `answer.failure_notice`로 답변 앞 실패 표시를 켜는 법(기본 끔),
    여러 사용자가 쓰는 호스트에서는 사용자마다 다른 포트를 고를 것,
    캐시가 원문을 평문으로 저장한다는 것과 `proxy cache` 명령, opencode-translate를 함께 켜면 두 번 번역되니 함께 쓰지 말 것(보고서:51).
  - "되돌리기"에 가상환경을 쓸 수 없을 때 `LLMM_ALLOW_NO_VENV=1`을 설정하고 `restore`를 돌리는 방법(사용자 결정 Q3, 5.7.3). 이 변수는
    `restore`와 `--version`에만 통한다는 것과 셸별 설정 예(bash `export LLMM_ALLOW_NO_VENV=1`, PowerShell `$env:LLMM_ALLOW_NO_VENV = "1"`)를 적는다.
    가상환경 밖에서 llmmanager를 부르는 정확한 명령은 만드는 사람이 정한다. 그 명령에 옛 문자열이 들어가면 5.7.2·5.11의
    "`python -m llmmanager` 없음" 시험에서 이 절만 예외로 둔다 [설계자 판단].
  - "사내 확인 필요"에 이 문서의 [현장 확인] 중 에이전트별 항목을 넣는다.
  - 설치 후 확인의 OpenCode 연기 시험(:138-141)에 프록시 ref로 한국어 한 문장을 보내는 예를 추가한다.
- **preflight:** `run`은 하네스 경로라 프록시가 필요 없다. 지문 검사는 그대로이며, 지문에 호출 문자열과 생성기 버전이 들어가므로(5.7.1)
  업그레이드·체크아웃 이동 뒤의 낡은 설치 파일을 잡는다. 메시지의 호출 문자열을 바꾼다. 프록시 지문 비교는 하지 않는다(하네스는 프록시와 무관).
- **probe:** 지금처럼 upstream을 직접 점검한다(서버 능력 확인이 목적). uv를 절대 경로로 찾지 못했으면 경고한다. `enabled`면 다음을 추가한다:
  1. 번역기 확인: `translator` 모델에 짧은 한국어 문장을 `enable_thinking: false`로 번역시켜 성공·시간·빈 사고 블록 유무·`finish_reason`을 표시.
  2. 프록시 확인(떠 있을 때만): `/llmm/health`의 지문·사용자가 이 사이트·현재 사용자와 같은지(다르면 경고: 다른 사이트나 다른 사용자의 프록시),
     `/v1/models`의 두 별칭 항목과 그 내용(`max_model_len`이 있으면 64K 이상인지 — Hermes 조건 [추정]),
     대화 별칭으로 짧은 한국어 요청을 보내 한국어 답이 오는지. 떠 있지 않으면 "프록시 꺼짐"으로 표시하고 실패로 세지 않는다.
- **feedback (`feedback.py`):**
  - `build_feedback`에 `proxy_summary`(문자열) 인자를 추가하고 probe 다음에 "== translation proxy ==" 절을 둔다.
    `commands/feedback.py`가 `<state_dir>/proxy/` 로그를 읽어 만든다.
  - 요약 내용(최근 7일 기본): 요청 수(별칭별), 한국어 턴 비율, 번역 수·캐시 적중률·실패 수와 이유별 개수(`polarity`, `truncated`, `circuit-open` 포함),
    번역 시간 중앙값, 번역한 구간 수·건너뛴 파일 파트 수, 답변 판정 분포
    (korean / english / none-few-letters / tool / markup-leak / not-judged:*), `hold_ms` 중앙값·상위값, 교정 성공·실패,
    `mid-switch` 수, `english-preface-tool-turn` 수, 클라이언트 끊김·상위 중간 실패 수, 캐시 행 수와 파일 크기.
  - 오류 줄 끝부분은 `--include-logs`일 때만. 로그에 텍스트가 있으면(`log_text`) 역시 `--include-logs`일 때만 넣는다.
  - 전체에 `redact()`(:129-145)를 그대로 적용한다. 프록시 주소는 URL 권한부 가림에 걸린다.
  - `_NOTE`(:23-37)와 `usage-ko.md` 7절의 "포함되는 내용"에 이 절을 적는다.

### 5.10 기록 (`log.py`)

`<state_dir>/proxy/proxy-YYYYMMDD.jsonl`, 요청당 한 줄. 필드:

`ts`, `rid`(프록시가 만든 id), `model`(요청의 model), `kind`(`alias` / `internal` / `pass`), `stream`, `path`, `upstream_status`, `ms_total`,
`korean_turn`, `opt_out`(`!en ` 표지 턴), `input`(`none` / `cached` / `translated` / `skipped-low-hangul` / `failed:<이유>`), `input_share`, `input_chars`, `translate_ms`,
`input_parts_translated`, `input_parts_skipped_payload`, `history_replaced`, `history_uncached`,
`answer`(`korean` / `english` / `none-few-letters` / `tool` / `markup-leak` / `not-judged:<이유>`), `answer_share`, `hold_ms`,
`remedy`(`translated` / `rewritten` / `failed:<이유>` / `off`), `mid_switch`, `keepalives`, `error`.

`log_text`가 켜져 있을 때만 `input_text`, `input_en`, `answer_text`, `answer_ko`를 넣는다. 기본은 길이와 sha256 앞 12자리.
로그 파일 정리는 1차에서 하지 않는다.

### 5.11 시험

모두 `unittest`, 가짜 서버로 한다. 실제 모델은 쓰지 않는다.

**가짜 서버 확장 (`tests/fakes/fake_openai_server.py`):**

- 스트리밍 응답: `chat_stream=[청크 dict, ...]` 생성자 옵션. 각 청크를 `data: <json>\n\n`로, 끝에 `data: [DONE]`. 청크 사이 지연, 첫 청크 전 지연 옵션.
- 요청 `model`별로 다른 응답(Nemotron 역과 Gemma 역을 한 서버로, 또는 서버 두 개).
- 번역기 흉내: 정해진 매핑 또는 규칙(예: 입력 앞에 `EN:`), 빈 사고 블록을 앞에 붙이는 옵션, 지연(시간 초과), 500, 자리표시자 누락,
  `finish_reason: "length"`, 부정 표지 누락, n번째 호출부터 성공.
- gzip 압축 응답 옵션, 스트림 중간 연결 끊기 옵션, 중간 오류 이벤트 옵션, `choices: []` usage 청크 옵션.
- 받은 요청 본문과 헤더를 그대로 기록(이미 `.requests`가 있음). 클라이언트가 끊었을 때 서버 쪽 스트림이 닫혔는지 기록.

**순수 함수 단위 시험:**

- `hangul_share`: 한국어 문장, 영어 문장, 섞인 문장, 코드만, URL·경로가 많은 한국어, 빈 문자열.
- 구간 분할: 실제 펼쳐진 `llmm-spec` 틀 + 짧은 한국어 인자 → 한국어 부분만 번역 대상이고 틀은 바이트 그대로. 펜스 안 빈 줄에서 자르지 않음.
- `mask`: 펜스(닫힘·안 닫힘), 인라인 코드, URL, Windows·POSIX 경로, 확장자 파일 이름(`보고서.md`), 인용(한국어 문장, 여러 따옴표 종류),
  `/명령`, `en-ko`의 들여쓴 코드·diff·로그 줄·모델 마크업 → 복원 왕복이 원문과 같음, 자리표시자 누락·중복 검출.
  `ulw`는 마스킹하지 않음. 마스킹 → 조각 나누기 순서(펜스에 빈 줄이 있는 긴 메시지).
- `messages`: 마지막 메시지가 user일 때만 번역 요청 목록이 생김, 꼬리가 `tool`/`assistant`면 캐시만 씀,
  문자열·파트 목록 모양 유지, 이미지 파트 불변, `system`/`tool`/`assistant.tool_calls`/`reasoning`/모르는 키 불변,
  파일 표지·줄 번호 파트 건너뜀, 예전 턴 캐시 치환, 캐시 없는 예전 턴은 원문 유지, 한국어 턴 표지,
  1층 주입 세 경우(문자열·파트·system 없음)와 중복 방지, 한국어 턴 아님 → 주입 없음, 같은 입력 두 번 → 같은 바이트.
- `!en ` 표지(5.5.7): 문자열 `content`와 파트 목록(첫 텍스트 파트) 모두에서 표지만 떼고 나머지 바이트·파트 수 유지;
  `!en ` + 한국어 → 표지 뗀 한국어가 번역 대상이고 영어 답변 턴(1층 주입 없음); `!en ` + 영어 → 번역 없음, 주입 없음;
  표지 아닌 것(` !en `, `!EN `, `!en`만, 공백 없는 `!enX`, 중간의 `!en `)은 그대로 두고 평소 처리;
  표지가 최신 메시지가 아니라 예전 턴에 있을 때 → 그 턴도 표지를 떼고 캐시 치환되지만 이번 요청은 영어 답변 턴이 아님;
  같은 대화를 표지 턴 → 도구 루프 요청(꼬리 `tool`) → 다음 턴 순서로 보낼 때 그 user 메시지가 세 요청 모두 같은 바이트(표지 없음);
  캐시 키가 표지를 뗀 텍스트로 만들어져 표지 유무와 관계없이 같은 항목에 적중.
- `translator`: 빈 사고 블록 제거, 검증 실패 사례들(빈 결과, 자리표시자, 언어 비율, 마스킹 구간 제외 후 비율, 길이, `length`),
  부정·한정 표지 검사(`X는 고치지 마`, `Y만 바꿔`, `만들어 줘`는 표지 아님), 전체 마감 초과 시 남은 호출 취소, 차단기 열림·닫힘.
- `cache`: 저장·조회, 실패 미저장, 재시작 후 유지(임시 폴더), `PROMPT_VERSION` 바뀌면 적중 안 함, 다른 연결과 동시 접근(WAL), `forget`/`clear`.
- `AnswerJudge`(이벤트 목록을 넣고 내보낸 목록 확인):
  - 한국어 답변 → 붙잡았다가 순서·내용 그대로 전부 내보냄
  - 영어 답변 → 끝까지 보관 후 번역 청크 + 원본 끝 청크(`delta.content` 지워짐) + `[DONE]`
  - 끝 청크에 마지막 내용 토큰이 함께 있는 영어 답변 → 그 토큰이 교정문에 포함되고 끝 청크 뒤에 붙지 않음
  - `choices: []` usage 청크 → `IndexError` 없이 순서대로 통과, 합성 청크 뒤에 유지
  - 모든 청크에 `usage`가 붙은 스트림
  - 중간 오류 이벤트 → 붙잡은 것 내보낸 뒤 오류 이벤트
  - 추론 델타 다음 한국어 내용 → 추론은 즉시 전달
  - 내용 뒤에 온 추론 → 붙잡혀 순서 유지
  - 한 델타에 `content`와 `tool_calls` → 도구 청크로 처리
  - 처음부터 `tool_calls` → 즉시 통과
  - 영어 앞말 다음 `tool_calls` → 보관분 원본 그대로 + 통과, 기록 `english-preface-tool-turn`
  - 코드만 있는 답변 → `none-few-letters`
  - 300자 펜스 블록 뒤 영어 문단 → 판정을 미뤘다가 영어 판정
  - `<think>`·`<tool_call>` 마크업이 섞인 내용 → `markup-leak`, 통과
  - JSON으로 시작하는 답변, `response_format` 요청 → 교정 안 함
  - 한국어 턴이 아닌 요청 → 주입·판정 없음
  - `!en ` 표지 턴(한국어 본문)의 영어 답변 → 붙잡기·교정 없이 그대로 통과, 기록 `not-judged:opt-out`
  - `failure_notice` 켬 + 입력 번역 실패 → 최종 답변 앞에 표시 청크; 끔(기본) → 답변 바이트 그대로; 도구 턴·`!en ` 턴에는 켜도 넣지 않음
  - 200자 전에 스트림 끝 → 모인 만큼 판정
  - 한국어로 시작해 영어로 바뀜 → 그대로 통과, `mid-switch` 기록
  - `hold_max_s`·`hold_extend_s` 초과
  - 교정 실패 → 영어 원본
  - `remedy` 세 값, `rewrite`가 영어로 시작 → 원본, `rewrite`가 흘리기 시작한 뒤 끊김 → 오류 이벤트
  - 비스트리밍 경로

**통합 시험 (가짜 upstream + 실제 프록시, 임시 포트):**

- 프록시를 스레드의 uvicorn 서버로 띄우거나 httpx의 ASGI 전송으로 앱을 직접 부른다. 스트리밍 경로와 끊김 경로는 실제 소켓으로 최소 한 번 시험한다.
- 별칭이 아닌 요청과 그 밖의 경로가 바이트 그대로 통과(요청·응답 본문 비교, 헤더 `Authorization` 전달, `Host`·`Accept-Encoding` 제거).
- 클라이언트가 `Authorization` 없이 보내면 strong의 키가 붙음.
- gzip으로 응답하는 upstream → 클라이언트가 올바른 본문을 받음(`Content-Encoding` 불일치 없음).
- 첫 청크 전 6초 넘게 기다리는 upstream → 요청 성공(httpx 기본 5초에 걸리지 않음).
- 보관 상태에서 유지 신호 줄이 나가고, 가짜 클라이언트의 SSE 파서가 깨지지 않음.
- 클라이언트가 스트림 중간에 끊음 → upstream 스트림이 닫히고 번역기 작업이 취소됨.
- upstream이 붙잡기·보관 중에 끊김 → 원본 청크 + 오류 이벤트.
- `/v1/models`에 두 별칭 항목이 복제되는지. `/llmm/health`에 지문·사용자·카운트.
- 번역기 시간 초과·500 → upstream이 한국어 원문을 받고 클라이언트 요청은 성공, 터미널 경고 줄.
- 번역기가 요청 1에서 실패하고 이후에는 성공 → 같은 턴의 도구 루프 요청 2(꼬리가 `tool`)가 요청 1과 같은 한국어 바이트를 보내고 번역기를 부르지 않음.
- 차단기: 연속 실패 후 정해진 시간 동안 번역기 호출이 없음.
- 같은 대화를 3턴 이어 보낼 때 upstream이 받은 이전 user 턴이 바이트 단위로 같고 번역기 호출은 턴당 한 번.
- 내부 별칭 요청 → 기록 치환은 되고 지시 주입·판정은 없음. 기록에 `!en ` 표지 턴이 있으면 표지를 뗀 바이트가 대화 별칭 요청 때와 같음.
- `!en ` + 한국어 턴: upstream이 번역된 영어(표지 없음)를 받고, system 메시지에 1층 문장이 없고, 영어 답변이 그대로 클라이언트에 감.
- `/llmm/health`의 `input_failed` 카운트와 터미널 경고 줄은 `failure_notice` 값과 무관하게 나옴.
- `proxy --health`: 떠 있는 프록시(지문 같음) → 0, 꺼져 있음·지문 다름 → 1.
- `rewrite` 경로에서 upstream이 두 번째 요청을 `tools` 유지 + `tool_choice: "none"` + `enable_thinking: false`로 받는지, 청크 `id`가 원래 값인지.
- 로그 줄의 필드와 `feedback` 요약 절.

**render 시험:**

- `enabled: false` → 모든 생성 결과가 1단계(uv 호출 통일) 병합 후 뜬 기준 파일과 같다. "번역 절 없음"과 같다.
- `enabled: true` → OpenCode `providers.llmm-ko`의 두 모델, 대화형 ref(build·plan·기본 model)는 대화 별칭, `compaction`은 내부 별칭,
  `explore`·`title`·하네스 에이전트 머리말과 `engine.build_command`의 ref는 직접 주소;
  Hermes `model.*`는 대화 별칭, `auxiliary.compression`은 압축 모델 컨텍스트와 무관하게 내부 별칭, 나머지 `auxiliary.*`·`delegation.*`는 직접;
  OmO `model_profile`은 직접 그대로이고 SETUP.md 표에 프록시 행과 `/model` 안내;
  `llmm-protocol.md`에는 한국어 규칙이 없음, 대화형 에이전트 자리·SOUL·AGENTS.md에는 규칙 + 범위 문장 + 토큰 예외;
  `rule_in_files: false`면 규칙 없음.
- Hermes 예약 실행 두 방식(사용자 결정 Q1): `hermes_cron: "direct"`(그리고 키 생략 = 기본) → `cron-examples.md`의 예시에 직접 주소 프로바이더 덮어쓰기가 있고
  프록시 주소·대화 별칭이 없으며, `llmmanager-run/SKILL.md`에 `proxy --health` 단계가 없음;
  `hermes_cron: "proxy"` → 덮어쓰기 없음, `SKILL.md` 첫 단계가 `<호출> proxy --health`이고 실패 시 멈추는 문장, INSTALL.md에 상주 서비스 등록 절(systemd·작업 스케줄러);
  두 방식 모두 Hermes `config.yaml`은 같음; `enabled: false`면 `hermes_cron` 값과 무관하게 기준 파일과 같음.
- INSTALL.md "되돌리기"에 `LLMM_ALLOW_NO_VENV=1` 안내가 있음.
- 토큰 예외 문장이 파서 상수에서 만들어지고, `verdict.py`·`taskfile.py`·`brief.py`의 토큰이 모두 들어 있는지.
- site 검증: `provider_id` 충돌, `alias`·`internal_alias`가 `strong.model_id`와 같거나 서로 같음, 루프백 아닌 주소, 범위 밖 비율, 모르는 키(중첩 절 포함),
  `hermes_cron`이 `direct`/`proxy` 밖의 값.

**호출 문자열 시험:**

- `render` 결과 전체와 `llmmanager/` 소스(시험 폴더 제외)에 `python -m llmmanager`, `pip install -e`, `PYTHONPATH`가 없다.
- `invocation_text`: 공백 있는 경로 인용, Windows 경로가 `/`로 바뀜, `{tool_dir}`·`{uv}` 채움(uv 절대 경로, `uv_path` 우선, 못 찾으면 맨 `uv` + 경고), 사용자 정의 `invocation`.
- 지문이 호출 문자열·생성기 버전에 따라 바뀌고, 같은 입력이면 같다.
- `venv_problem`: 가상환경 아님, `restore`/`--version` + `LLMM_ALLOW_NO_VENV=1` → 허용, 같은 명령에 변수 없음·`0`·`true` → 거부,
  다른 명령(`run`, `proxy` 등) + `LLMM_ALLOW_NO_VENV=1` → 거부, 오류 문장에 `LLMM_ALLOW_NO_VENV=1`과 `restore` 안내가 있음, `proxy`의 패키지 없음, 다른 명령은 패키지 검사 없음,
  다른 venv 경고, `TOOL_DIR`에 `pyproject.toml` 없음.
- `proc.py` 환경 정리: 자식의 `sys.prefix`가 llmmanager 가상환경이 아님, `VIRTUAL_ENV` 없음, `PATH` 나머지 순서 유지.
- uv가 있는 환경에서만(없으면 건너뜀): 다른 폴더에서 `uv run --project <임시 체크아웃> llmmanager --version`이 작업 폴더를 유지.
- `tests/test_cli.py`의 파서 시험이 `proxy`와 `proxy cache` 명령 등록을 포함.

시험할 수 없는 것: 실제 에이전트가 프록시 주소·별칭을 받아들이는지, Gemma의 실제 번역 품질, Nemotron의 지시 이행률, 에이전트의 유휴 시간 초과.
`INSTALL.md`의 확인 절차와 `feedback` 묶음으로 사내에서 본다.

### 5.12 만드는 순서

병렬로 나눌 수 있게 묶었다. 1과 2는 서로 독립이다.

1. **uv 호출 통일** (5.7): `invocation.py`, 지문 변경, 자산 `{{llmm}}`, Python 메시지, `venv_problem`, `proc.py` 환경 정리,
   `pyproject.toml`(`required-version`), `.python-version`, `uv.lock`, 문서, 옛 문자열 시험 이동. 이것만으로 배포할 수 있다.
   **병합 후 `render` 결과를 기준 파일로 떠서** 3·4단계의 "꺼짐 = 동일" 시험에 쓴다.
2. **프록시 핵심** (5.4, 5.5): `site.py`의 `translation` 절, 순수 함수 모듈(`hangul`, `mask`, `messages`, `cache`, `translator`),
   가짜 서버 확장, `proxy` 명령과 통과·입력 번역(`!en ` 표지 떼기 포함, 5.5.7), 헤더·시간 초과·끊김·유지 신호. 이 단계까지는 출력 쪽 손대지 않음(완전 통과).
3. **답변 강제** (5.8): 적용 조건(`!en ` 해제 포함), 1층 주입, `AnswerJudge`, 3층 교정 두 방식, `failure_notice`.
4. **render 연결** (5.6): 세 에이전트 주소 바꾸기, 규칙 파일, Hermes 예약 실행 두 방식(`hermes_cron`).
5. **주변** (5.9, 5.10): probe 추가 확인, `proxy cache`, feedback 절, INSTALL.md, usage-ko.md, CHANGELOG, 오프라인 묶음 스크립트.

2의 순수 함수 모듈들은 서로 독립이라 나눠 만들 수 있다. 3과 4는 2의 `site.py` 변경 뒤에 병렬로 할 수 있다.

## 6. 현장 확인 목록 (사내에서 볼 것)

- Nemotron 모델 카드의 영어 입력 제약 문구 원문.
- Gemma가 사고를 꺼도 빈 사고 블록을 내는지, vLLM 파서가 그것을 `reasoning`으로 옮기는지.
- 스트림 델타의 추론 필드 이름(`reasoning` / `reasoning_content`), 도구 호출 델타의 실제 모양, `finish_reason` 값,
  끝 청크에 내용 토큰이 함께 오는지, `include_usage` 청크 모양, 중간 오류 이벤트 모양.
- `/v1/models`의 모양과 `max_model_len` 포함 여부. Hermes가 이것으로 컨텍스트를 확인하는지.
- Hermes가 `127.0.0.1` 프록시를 로컬 엔드포인트로 분류하는지, 그때 64K 검사와 로컬 서버 탐지를 하는지, `model.context_length`를 우선하는지
  (strong.context 64K 이상·미만 각각으로 Hermes를 프록시에 붙여 시작해 본다).
- Hermes에서 주소를 정하지 않은 보조 작업이 주 모델로 떨어지는지.
- Hermes에 cron 작업마다 모델·프로바이더를 덮어쓰는 문서화된 방법(`-m`/`--provider`, cron 모델 설정)이 있는지. 없으면 `hermes_cron: "direct"`는 쓸 수 없고
  `"proxy"`로 바꾼다(5.6.2). `"proxy"`일 때 systemd 사용자 단위·Windows 작업 스케줄러로 프록시를 상주시키는 절차가 사내 환경에서 되는지.
- 각 에이전트 입력창이 `!`로 시작하는 메시지를 셸 명령 등으로 먼저 가로채지 않고 `!en ` 그대로 사용자 메시지로 보내는지(5.5.7).
- OpenCode openai-compatible 패키지가 HTTP 스트리밍을 쓰는지, 키 없는 프로바이더를 받아들이는지, 내장 하위 에이전트가 주 모델을 물려받는지.
- OpenCode·OmO·Hermes가 HTTP 요청에 세션·요청 종류를 알리는 헤더를 보내는지(있으면 한글 비율·한국어 턴 추정을 대신할 수 있음).
- 각 에이전트가 `@file` 첨부, 셸 주입 출력, 스킬 본문, 주입 컨텍스트를 사용자 메시지에 어떤 모양(태그·머리말)으로 넣는지.
- 각 에이전트의 스트림 유휴 시간 초과와 SSE 주석 줄 처리.
- OmO 대화형 화면이 어느 모델 ref로 요청하는지, `omo setup`이 V2 `providers`를 읽는지, models.json 키 이름, `/login` 없이 키가 붙는지,
  AGENTS.md를 읽는지, 대화형 모델을 제목·압축에도 쓰는지.
- 제목·압축·하위 에이전트 요청이 한국어 턴 조건으로 실제 걸러지는 비율(로그로 관찰).
- Nemotron이 1층 지시만으로 한국어로 답하는 비율, 3층 교정 빈도와 번역 품질, 부정 표지 검사의 오탐 비율.
- `rewrite`에서 vLLM·채팅 템플릿이 `tools` + `tool_choice: "none"`을 받아들이는지.
- 사내 uv 유무와 버전, uv가 cron·Hermes 게이트웨이·작업 스케줄러·OpenCode `!` 셸의 PATH에 있는지(절대 경로로 쓰더라도 그 경로가 같은지),
  `uv run --project`가 작업 폴더를 유지하는지, `--frozen`이 맞는 가상환경에서 네트워크 없이 도는지, 오프라인 설치 절차(휠 묶음·캐시), Python 3.14 유무.
- 체크아웃 폴더가 쓰기 가능한지(`.venv` 생성).
- OpenCode `!` 셸 주입이 Windows에서 쓰는 셸과 따옴표 처리.
- 사내 HTTP 프록시 환경 변수가 upstream 호출에 끼어드는지, upstream 앞에 이름 기반 역프록시·게이트웨이가 있는지(압축·`Host` 처리).
- 프록시를 띄울 호스트가 여러 사용자가 함께 쓰는 Linux 서버인지(포트 충돌, 다른 사용자의 프록시에 붙는 문제).

## 7. 만드는 사람에게 맡기는 것 (남은 결정)

사용자에게 남은 질문은 없다. 2판의 질문 Q1–Q4는 2026-12-06 사용자 결정 Q1–Q4(머리의 목록)로 닫혔다:
Hermes 예약 실행 두 방식과 `hermes_cron` 설정(기본 `direct`는 [설계자 판단]), `!en ` 해제 표지, `LLMM_ALLOW_NO_VENV=1` 예외, `failure_notice` 기본 끔.
아래는 만드는 사람이 정할 세부다.

- 모듈 이름과 분할, ASGI 앱 내부 구조. 표준 라이브러리 서버로 만들지(의존성 0개) 5.8.4의 패키지로 만들지.
  패키지를 쓰면 5.8.4의 목록 안에서 고르고 이유를 CHANGELOG에 적는다. 표준 라이브러리로 만들어도 5.4의 시간 초과·끊김·유지 신호 규칙은 같다.
- 자리표시자의 정확한 모양과 경로·파일 이름·인용·로그 줄 판별 정규식. 시험으로 Gemma 흉내가 아니라 실제 문장 표본에 대해 확인한다.
- 구간 분할에서 줄 단위로 내려가는 조건의 세부.
- 파일·도구 출력 표지 목록(현장 모양을 보고 채움).
- 번역 지시문의 정확한 문구와 `PROMPT_VERSION` 관리.
- 번역 `temperature` 기본값(0.2는 제안). 공급사 권장 1.0과 다르므로 사내 평가 후 바꿀 수 있다.
- 번역 결과 길이 이상 판정 기준, 부정·한정 표지 목록의 세부(오탐을 시험 표본으로 줄임).
- `invocation` 키의 이름과 위치(최상위 또는 `engines` 아래), `uv_path` 키 이름, `GENERATOR_VERSION` 관리.
- 최소 uv 버전.
- 캐시·로그 정리 정책(1차에는 없음).
- `upstream.read_timeout_s`·`keepalive_s`·`hold_extend_s` 기본값(사내 관찰 후 조정).
- `hermes_cron: "direct"`에서 cron 작업에 붙이는 덮어쓰기의 정확한 모양(현장 확인 결과에 맞춤), `"proxy"`의 상주 서비스 예시 파일 내용.
- `LLMM_ALLOW_NO_VENV=1`로 가상환경 밖에서 llmmanager를 부르는 정확한 명령(5.9).
