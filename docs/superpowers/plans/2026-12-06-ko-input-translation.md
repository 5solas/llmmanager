# 한국어 입력 번역 프록시와 한국어 답변 강제 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nemotron으로 가는 대화형 요청의 최신 한국어 사용자 메시지를 Gemma로 영어 번역하고, 답변은 3층(지시·판정·교정)으로 한국어를 강제하는 로컬 프록시를 추가한다. 동시에 llmmanager의 모든 호출을 uv 가상환경 호출 문자열 하나로 통일한다.

**Architecture:** `llmmanager proxy`가 띄우는 Starlette+uvicorn ASGI 프록시가 `alias`/`internal_alias` 모델 요청만 가공하고 나머지는 바이트 그대로 통과시킨다. 가공 로직은 네트워크 없는 순수 모듈(`hangul`, `mask`, `messages`, `answer`)과 I/O 모듈(`translator`, `cache`, `log`, `app`)로 나눈다. `render`는 켜졌을 때만 대화형 경로의 strong 주소를 프록시로 바꾼다.

**Tech Stack:** Python 3.14, uv(`uv.lock`), httpx, starlette, uvicorn(표준 추가 기능 없이), sqlite3, unittest(`IsolatedAsyncioTestCase`).

**Spec:** `docs/superpowers/specs/2026-12-06-ko-input-translation-design.md` (아래 "설계"). 이 계획은 설계의 절 번호(예: 설계 5.5.3)를 근거로 든다. 구현자는 맡은 작업의 해당 절을 반드시 읽는다. 계획에 없는 세부는 설계가 정한다.

## Global Constraints

- Python `>=3.14`(GIL 빌드). `requires-python = ">=3.14"` 유지.
- 제3자 의존성은 `httpx`, `starlette`, `uvicorn`만(설계 5.8.4). FastAPI·LiteLLM·aiohttp·`uvicorn[standard]`·httpx `http2` 금지. 프록시 외 명령은 제3자 패키지를 모듈 최상위에서 import하지 않는다(지연 import).
- llmmanager는 항상 uv 가상환경에서 실행한다. 생성물과 `llmmanager/` 소스(시험 제외)에 `python -m llmmanager`, `pip install -e`, `PYTHONPATH`가 없어야 한다. 예외는 INSTALL.md "되돌리기" 절 하나(설계 5.9).
- 기본 호출 형식: `["{uv}", "run", "--project", "{tool_dir}", "--frozen", "llmmanager"]`. `--directory`·`--no-sync`·`--no-editable` 금지.
- `translation.enabled: false`(또는 절 없음)이면 `render` 결과가 Task 1.A 병합 후 뜬 기준 파일과 바이트 단위로 같다.
- 손대지 않는 것: system 메시지(1층 덧붙임 제외), assistant·tool 메시지와 `tool_calls`, 이미지 파트, `reasoning`/`reasoning_content`, `tools`, `chat_template_kwargs`, 샘플링 키, 모르는 키(설계 2 반목표).
- 프록시는 루프백에만 바인딩. 인증 없음.
- 하네스 경로(`run`, `plan`, 전략 명령, `llmm-worker`/`llmm-reviewer`/`llmm-planner`)는 프록시를 쓰지 않고 영어로 쓴다.
- 사내 환경은 알 수 없다. 이 PC의 경로·uv 버전·PATH를 기본값이나 시험 기대값으로 쓰지 않는다.
- 저장소는 LF. 도구 코드에서 저장소 파일을 쓸 때 `Path.write_text`를 쓰지 않는다(Windows CRLF).
- 시험은 `unittest`. 비동기는 `unittest.IsolatedAsyncioTestCase`. 실제 모델·네트워크 금지(가짜 서버만).
- 명령(Task 0.1 이후):
  - 단일 시험: `uv run --frozen python -m unittest tests.<모듈> -v`
  - 게이트: `uv run --frozen python -m unittest discover -s tests -t .` → `OK`; `uv run --frozen ruff check .`; `uv run --frozen ruff format --check .`; `uv run --frozen ty check` → 모두 오류 0
  - Linux 게이트: WSL에 Linux uv가 있어야 한다(현재 없음, 설치는 사용자 승인 필요). 없으면 "WSL 게이트 미실행"으로 보고하고 맨 `python3`로 대신하지 않는다.
- 커밋 메시지 끝에 실행 하네스가 요구하는 attribution 줄을 붙인다.

## Review Focus

시험이 직접 다루지 않지만 사용자를 가장 먼저 괴롭힐 입력. 각 줄의 시험은 소유 작업에 들어 있다.

1. **SSE 프레이밍 변형** — 한 TCP 청크에 이벤트 여러 개, 이벤트가 청크 경계에서 잘림, `\r\n` 줄끝, `data:` 뒤 공백 없음. 기대: 이벤트 단위로 정확히 파싱하고 순서·바이트 유지. 소유: Task 3.A `test_sse_framing_variants`.
2. **`stream: true`인데 upstream이 SSE가 아닌 오류 JSON(4xx/5xx)을 돌려줌** — 기대: 상태 코드와 본문을 그대로 전달, 판정 시도 없음. 소유: Task 3.A `test_stream_request_upstream_json_error`.
3. **이상한 메시지 모양** — `content: null`, 빈 파트 목록, `input_audio`·`file` 같은 모르는 파트 타입, `name` 필드가 있는 user 메시지. 기대: 예외 없이 그 부분은 그대로. 소유: Task 2.A `test_odd_message_shapes_untouched`.
4. **아주 긴 한국어 붙여넣기(100KB)** — 기대: `chunk_chars`로 나눠 `parallel` 상한으로 번역, `input.timeout_s` 안에 끝나지 않으면 전체 원문 통과, 요청은 성공. 소유: Task 2.B `test_long_input_chunked_and_deadline`.
5. **두 에이전트가 같은 새 한국어 문장을 동시에 보냄** — 기대: 번역기 호출은 한 번(프로세스 안 single-flight), 두 요청 모두 같은 영어 바이트. 소유: Task 1.D `test_single_flight_same_key`와 Task 3.A `test_concurrent_same_text_one_translation`.

---

## Shared Contracts

모든 작업이 이 이름·시그니처를 그대로 쓴다. 바꾸려면 이 절을 먼저 고치고 영향받는 작업에 알린다.

### `llmmanager/invocation.py` (Task 0.2)

```python
TOOL_DIR: Path                      # 체크아웃 폴더(패키지의 부모). cli.TOOL_DIR는 이것을 다시 내보낸다.
DEFAULT_INVOCATION: tuple[str, ...] = ("{uv}", "run", "--project", "{tool_dir}", "--frozen", "llmmanager")
GENERATOR_VERSION: int = 2          # 생성 형식이 바뀌면 올린다
def find_uv(site: "Site | None") -> tuple[str, bool]          # (경로, 절대 경로를 찾았는가). site.uv_path 우선, 없으면 shutil.which("uv"), 못 찾으면 ("uv", False)
def invocation_argv(site: "Site | None" = None) -> list[str]
def invocation_text(site: "Site | None" = None) -> str        # 경로는 as_posix(), 공백·특수문자 인자는 큰따옴표
def uv_warning(site: "Site | None") -> str | None             # find_uv가 False면 한국어 경고 한 줄
```

### `llmmanager/site.py` 추가 (Task 0.3)

```python
DEFAULT_TRANSLATION: dict[str, Any]   # 설계 5.2의 JSON 그대로(중첩 upstream/input/answer 포함)
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
# Site 필드
translation: dict[str, Any]           # 기본값과 병합된 전체 절
invocation: list[str]                 # 최상위 "invocation" 키, 기본 list(DEFAULT_INVOCATION)
uv_path: str | None                   # 최상위 "uv_path" 키
# Site 메서드
def translation_enabled(self) -> bool
def proxy_base_url(self) -> str       # "http://127.0.0.1:8790/v1", IPv6는 "http://[::1]:8790/v1"
def agent_endpoint(self, alias: str, use: Literal["interactive", "internal", "direct"]) -> tuple[str, str, str]
    # (provider_id, base_url, model_id). 켜져 있고 alias == "strong"이고 use != "direct"일 때만 프록시 값
fingerprint  # property: sha256(정규화 raw + "\0" + invocation_text(self) + "\0" + str(GENERATOR_VERSION)) — invocation은 함수 안에서 import(순환 방지)
```

### `llmmanager/translate/common.py` (Task 0.3)

```python
Direction = Literal["ko-en", "en-ko"]
PROMPT_VERSION = "1"
OPT_OUT_MARKER = "!en "
NOTICE_TEXT = "[번역 실패: 원문 전달]\n\n"
HANGUL_RANGES: tuple[tuple[int, int], ...]   # 설계 5.5.1의 다섯 범위

@dataclass(frozen=True)
class TranslateResult:
    ok: bool
    text: str            # 성공이면 번역문, 실패면 원문
    reason: str = ""     # "timeout" | "http-<code>" | "connect" | "empty" | "placeholder" | "language" | "length" | "truncated" | "polarity" | "circuit-open" | "cancelled"
    ms: int = 0

@dataclass
class RequestRecord:     # 설계 5.10 필드 전부, 기본값 None/0/False. to_json(log_text: bool) -> str
    ts: str; rid: str; model: str; kind: str; stream: bool; path: str
    upstream_status: int | None = None; ms_total: int = 0
    korean_turn: bool = False; opt_out: bool = False
    input: str = "none"; input_share: float | None = None; input_chars: int = 0; translate_ms: int = 0
    input_parts_translated: int = 0; input_parts_skipped_payload: int = 0
    history_replaced: int = 0; history_uncached: int = 0
    answer: str | None = None; answer_share: float | None = None; hold_ms: int | None = None
    remedy: str = "off"; mid_switch: bool = False; keepalives: int = 0; error: str | None = None
    input_text: str | None = None; input_en: str | None = None; answer_text: str | None = None; answer_ko: str | None = None
    def to_json(self, log_text: bool) -> str   # log_text False면 *_text/*_en/*_ko 대신 길이와 sha256 앞 12자리

@dataclass(frozen=True)
class SseEvent:
    raw: bytes            # 클라이언트로 보낼 바이트(빈 줄 포함, 원본 그대로)
    data: dict | None     # JSON이면 파싱 결과, [DONE]·주석이면 None
    done: bool = False    # data: [DONE]
    comment: bool = False # ':'로 시작하는 주석 줄
def sse_event(data: dict) -> SseEvent           # 합성 이벤트: raw = b"data: " + json(ensure_ascii=False) + b"\n\n"
KEEPALIVE = SseEvent(raw=b": keep-alive\n\n", data=None, comment=True)
DONE = SseEvent(raw=b"data: [DONE]\n\n", data=None, done=True)
```

### 순수 모듈 (Task 1.C, 2.A, 2.C)

```python
# hangul.py
def is_hangul(ch: str) -> bool
def hangul_share(text: str, direction: Direction = "ko-en") -> tuple[float, int]   # (비율, 글자 수), 마스킹 대상 제거 후

# mask.py
PLACEHOLDER = "⟦{}⟧"
@dataclass(frozen=True)
class Masked:
    text: str
    spans: tuple[str, ...]
def mask(text: str, direction: Direction) -> Masked
def unmask(text: str, masked: Masked) -> str | None        # 자리표시자가 정확히 한 번씩 있어야 함, 아니면 None
def strip_masked(text: str, direction: Direction) -> str   # 마스킹 대상을 지운 텍스트(hangul_share가 씀)
def split_chunks(masked_text: str, chunk_chars: int) -> list[str]   # 자리표시자 밖의 빈 줄에서만 자름. "".join이 아니라 원래 구분자를 보존해 이어 붙이면 원문

# messages.py
@dataclass(frozen=True)
class Segment:
    msg_index: int
    part_index: int | None   # 문자열 content면 None
    start: int               # 그 텍스트 안의 문자 위치
    end: int
    text: str
    latest: bool             # 마지막 메시지가 user이고 그 메시지의 구간인가
@dataclass
class SegmentPlan:
    segments: list[Segment]
    korean_turn: bool        # 마지막 role=user 메시지에 구간이 하나라도 있음
    parts_skipped_payload: int
def strip_opt_out(body: dict) -> tuple[dict, bool]                 # 모든 user 메시지에서 맨 앞 "!en " 제거, (새 body, 마지막 user에 있었나)
def plan_segments(body: dict, min_share: float) -> SegmentPlan
def apply_translations(body: dict, plan: SegmentPlan, translations: Mapping[str, str]) -> dict  # 매핑에 없는 구간은 원문
def inject_instruction(body: dict, text: str) -> dict
def is_structured_request(body: dict) -> bool                      # response_format, guided_*, structured_outputs, 강제 tool_choice
def last_message_is_user(body: dict) -> bool
PAYLOAD_MARKERS: tuple[str, ...]                                   # "<file", "</file>", "Called the Read tool", "<system-reminder>"

# answer.py
Label = str   # "korean" | "english" | "none-few-letters" | "tool" | "markup-leak" | "not-judged:structured" | "not-judged:not-korean-turn" | "not-judged:opt-out" | "not-judged:n>1"
def judge_text(text: str, answer: dict) -> tuple[Label, float, int]   # 끝까지 모인 텍스트 판정(마크업·구조화·few-letters 포함)
def mid_switch(text: str, answer: dict) -> bool
class AnswerJudge:
    def __init__(self, answer: dict, *, notice: bool, now: float) -> None
    def feed(self, ev: SseEvent, now: float) -> list[SseEvent]       # 지금 보낼 이벤트
    def tick(self, now: float) -> list[SseEvent]                     # hold_max_s / hold_extend_s 경과 확인
    @property
    def wants_remedy(self) -> bool                                   # buffer 상태에서 끝 청크/[DONE]까지 받음
    def remedy_text(self) -> str                                     # 보관한 영어 전체(끝 청크 content 포함)
    def finish_remedy(self, corrected: str | None) -> list[SseEvent] # None이면 보관 원본 그대로
    def is_holding(self) -> bool                                     # hold 또는 buffer
    label: Label | None; share: float | None; hold_ms: int | None; mid_switch: bool; english_preface_tool_turn: bool
```

### I/O 모듈 (Task 1.D, 2.B, 3.A)

```python
# cache.py
def cache_key(direction: Direction, model_id: str, text: str) -> str      # sha256(PROMPT_VERSION \0 model_id \0 direction \0 text)
class TranslationCache:
    def __init__(self, path: Path | None) -> None                          # None 또는 열기 실패 → 메모리
    async def get_many(self, keys: list[str]) -> dict[str, str]
    async def put(self, key: str, direction: Direction, source: str, target: str) -> None
    async def once(self, key: str, make: Callable[[], Awaitable[TranslateResult]]) -> TranslateResult  # 프로세스 안 single-flight, 성공만 put은 호출자가
    def stats(self) -> dict[str, int]                                       # {"rows", "bytes"}
    def find(self, text_or_sha: str) -> list[tuple[str, str, str]]          # (key, source, target)
    def forget(self, text_or_sha: str) -> int
    def clear(self) -> int
    memory_fallback: bool

# log.py
class ProxyLog:
    def __init__(self, folder: Path, log_text: bool, warn_stream: TextIO) -> None
    def write(self, rec: RequestRecord) -> None        # <folder>/proxy-YYYYMMDD.jsonl 한 줄
    def warn(self, message: str) -> None               # "HH:MM:SS <message>" 한 줄 + counts 반영 안 함
    counts: Counter[str]                               # requests, input_failed, breaker_open, remedy_failed, upstream_errors
def read_records(folder: Path, days: int = 7, now: datetime | None = None) -> list[dict]
def summarize(records: list[dict], cache_stats: dict[str, int] | None) -> str     # feedback "== translation proxy ==" 본문(설계 5.9 목록)

# translator.py
class Translator:
    def __init__(self, spec: ModelSpec, translation: dict, client: httpx.AsyncClient, api_key: str | None) -> None
    async def translate(self, text: str, direction: Direction, deadline: float) -> TranslateResult   # deadline = time.monotonic() 기준 절대 시각
    async def translate_many(self, texts: list[str], direction: Direction, deadline: float) -> dict[str, TranslateResult]
    def breaker_open(self, now: float) -> bool
    on_failure: Callable[[str], None] | None          # app이 터미널 경고를 연결
def strip_thought(text: str) -> str
def polarity_ok(source: str, result: str) -> bool
SYSTEM_PROMPTS: dict[Direction, str]

# app.py
HEALTH_PATH = "/llmm/health"
def create_app(site: Site, *, cache: TranslationCache, log: ProxyLog,
               translator: Translator | None = None, client: httpx.AsyncClient | None = None,
               user: str | None = None) -> "starlette.applications.Starlette"

# check.py (Task 3.B)
def check_translator(site: Site, timeout: float = 30.0) -> list[str]   # probe·proxy --check 공용, 사람이 읽을 줄 목록
def check_running_proxy(site: Site, timeout: float = 5.0) -> tuple[bool | None, list[str]]   # None = 꺼짐
def health(site: Site, timeout: float = 5.0) -> tuple[bool, str]       # proxy --health
```

### render 쪽 (Task 2.D)

```python
# render/korean_rule.py
def harness_tokens() -> tuple[str, ...]          # verdict/taskfile/brief/llmm-spec 상수에서 모음
def korean_rule_text(site: Site) -> str          # enabled·rule_in_files·answer.enforce가 아니면 ""
# site.py
def opencode_model_ref(self, alias: str, variant: str = "", use: Literal["interactive", "internal", "direct"] = "direct") -> str   # 기존 시그니처(site.py:206)에 use만 추가
```

자산 자리표시자: `{{llmm}}` = `invocation_text(site)`, `{{korean_rule}}` = `korean_rule_text(site)`(빈 문자열이면 그 줄을 지움, Task 2.D에서 `assets.fill`에 `drop_empty_lines` 처리 추가).

---

## Execution Waves

| Wave | 작업 | 담당 | 파일(겹치지 않음) |
|---|---|---|---|
| 0 | 0.1 의존성·uv, 0.2 invocation, 0.3 site·common | Claude (순서대로) | `pyproject.toml`, `uv.lock`, `.python-version`, `llmmanager/invocation.py`, `llmmanager/cli.py`(TOOL_DIR 한 줄), `llmmanager/site.py`, `site.example.json`, `llmmanager/translate/{__init__,common}.py`, `tests/test_invocation.py`, `tests/test_site.py`, `tests/test_translate_common.py` |
| 1 | 1.A uv 문자열 교체 | Claude | `llmmanager/assets/**`(`{{llmm}}`), `llmmanager/render/*.py`, `llmmanager/preflight.py`, `llmmanager/install/__init__.py`, `llmmanager/commands/{restore,render,install,probe}.py`, `tests/test_render_*.py`, `tests/test_preflight.py`, `tests/test_legacy_invocation.py` |
| 1 | 1.B 가상환경 검사·자식 환경 | Claude | `llmmanager/cli.py`, `llmmanager/proc.py`, `tests/test_cli.py`, `tests/test_proc.py` |
| 1 | 1.C 한글·마스킹 | agy | `llmmanager/translate/{hangul,mask}.py`, `tests/test_translate_text.py` |
| 1 | 1.D 캐시·로그·가짜 서버 | agy | `llmmanager/translate/{cache,log}.py`, `tests/fakes/fake_openai_server.py`, `tests/test_translate_store.py`, `tests/test_fake_server_stream.py` |
| 2 | 2.A 메시지 | agy | `llmmanager/translate/messages.py`, `tests/test_translate_messages.py` |
| 2 | 2.B 번역기 | agy | `llmmanager/translate/translator.py`, `tests/test_translate_translator.py` |
| 2 | 2.C 답변 판정 | agy | `llmmanager/translate/answer.py`, `tests/test_translate_answer.py` |
| 2 | 2.D render 연결 | Claude | `llmmanager/render/*.py`, `llmmanager/render/korean_rule.py`, `llmmanager/assets/{__init__.py,hermes/**,omo/**,opencode/agents/**,templates/AGENTS.md}`, `llmmanager/site.py`(`opencode_model_ref`만), `llmmanager/install/jsonmerge.py`, `llmmanager/commands/install.py`, `tests/support.py`, `tests/data/render_baseline/**`, `tests/test_render_translation.py` |
| 3 | 3.A 프록시 앱 | agy | `llmmanager/translate/app.py`, `tests/test_translate_app.py` |
| 3 | 3.B proxy 명령·probe·feedback | Claude | `llmmanager/commands/{proxy,probe,feedback}.py`, `llmmanager/translate/check.py`, `llmmanager/{probe,feedback}.py`, `tests/test_proxy_command.py`, `tests/test_probe.py`, `tests/test_feedback.py` |
| 3 | 3.C 문서·오프라인 묶음 | Claude | `llmmanager/render/installdoc.py`, `README.md`, `docs/usage-ko.md`, `CHANGELOG.md`, `scripts/make-offline-bundle.py`, `tests/test_installdoc.py` |

진행 방법:

- 같은 wave의 작업은 동시에 한다. 각 작업은 직전 wave가 병합된 브랜치에서 갈라진 자기 worktree에서 한다. agy 작업은 Orca 작업자(agent `antigravity`, model `gemini-4-neon-high`)에게 이 계획의 Global Constraints, Shared Contracts, 해당 작업 절만 준다. Claude 작업은 subagent-driven-development로 한다.
- 병합 전 교차 검토: agy 작업은 Claude 검토자가, Claude의 1.B·2.D·3.B는 agy가 검토한다. 검토자는 지적만 하고 고치지 않는다.
- 병합 순서와 게이트: 각 병합 뒤 게이트 전체. wave 1은 1.C → 1.D → 1.B → 1.A. **1.A 병합 직후** 2.D의 기준 파일을 뜬다(2.D 1단계). wave 2는 2.A·2.B·2.C → 2.D. wave 3은 3.A → 3.B → 3.C.
- 2.D와 1.A는 같은 render 파일을 고치므로 다른 wave다. 3.C와 1.A는 `installdoc.py`를 함께 고치므로 3.C는 1.A 위에서 한다.

---

## Wave 0

### Task 0.1: 의존성, uv 잠금, Python 고정

**Files:**
- Modify: `pyproject.toml` (`[project] dependencies`, 새 `[tool.uv]`)
- Create: `.python-version`
- Add: `uv.lock` (작업 트리에 이미 추적되지 않은 채 있음 — 지우고 다시 만든다)

**Interfaces:** Produces: `uv run --frozen ...`가 동작하는 잠금된 환경.

- [ ] **Step 1:** `dependencies = ["httpx>=0.28", "starlette>=0.47", "uvicorn>=0.35"]`(하한은 `uv lock` 시점의 최신 안정판 이하로 맞춘다). `[tool.uv] required-version = ">=0.9"` — 실제 값은 이 PC의 uv(0.13.9)가 아니라 `uv.lock` 형식과 `--project` 동작을 확인한 가장 낮은 버전으로 정하고 근거를 커밋 메시지에 적는다.
- [ ] **Step 2:** `.python-version` 내용 `3.14\n`.
- [ ] **Step 3:** `rm uv.lock && uv lock` → 새 `uv.lock`. `uv sync --frozen` 성공.
- [ ] **Step 4:** 확인: `uv run --frozen python -c "import httpx, starlette, uvicorn, sys; print(sys.version_info[:2])"` → `(3, 14)`. `uv pip list`에 `uvloop`, `httptools`, `pydantic`이 없음.
- [ ] **Step 5:** 게이트(기존 시험 1275개 통과).
- [ ] **Step 6:** Commit `pyproject.toml .python-version uv.lock` — "Add proxy dependencies and pin uv environment".

### Task 0.2: 호출 문자열 모듈과 지문

**Files:**
- Create: `llmmanager/invocation.py`, `tests/test_invocation.py`
- Modify: `llmmanager/cli.py:27` (`TOOL_DIR = invocation.TOOL_DIR`로 다시 내보냄), `llmmanager/site.py:242-245` (`fingerprint`)

**Interfaces:** Produces: Shared Contracts의 `invocation.py` 전부, 바뀐 `Site.fingerprint`. 이 작업에서 `Site`에 `invocation: list[str]`(기본 `list(DEFAULT_INVOCATION)`)과 `uv_path: str | None = None` 필드를 먼저 추가한다. site.json에서 읽고 검증하는 것은 Task 0.3.

- [ ] **Step 1: 실패하는 시험** — `tests/test_invocation.py`:
  - `test_default_argv_fills_uv_and_tool_dir`: `which`를 `/opt/uv/bin/uv`로 패치 → `invocation_argv()[0] == "/opt/uv/bin/uv"`, `[1:5] == ["run", "--project", TOOL_DIR.as_posix(), "--frozen"]`, 마지막 `"llmmanager"`.
  - `test_uv_path_from_site_wins`: `site.uv_path = "C:/tools/uv.exe"` → 첫 인자 그 값, `find_uv(site) == ("C:/tools/uv.exe", True)`.
  - `test_missing_uv_falls_back_with_warning`: `which` → None → 첫 인자 `"uv"`, `uv_warning(None)`이 `"uv"`를 포함한 문자열.
  - `test_text_quotes_spaces_and_uses_forward_slashes`: tool_dir `C:\My Tools\llmm` → 텍스트에 `"C:/My Tools/llmm"`(큰따옴표 포함), 역슬래시 없음.
  - `test_custom_invocation_from_site`: `site.invocation = ["{uv}", "run", "--project", "{tool_dir}", "llmmanager"]` → 그대로 채워짐.
  - `test_fingerprint_changes_with_invocation_and_generator`: 같은 site 두 번 → 같은 값; `uv_path`만 바꾸면 다름; `GENERATOR_VERSION` 패치하면 다름.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_invocation -v` → FAIL(ImportError).
- [ ] **Step 3: 구현** Shared Contracts 시그니처대로. 텍스트 인용은 `"` 감싸기만(내부 `"`는 없다고 가정하고 있으면 `ValueError`). `site.fingerprint`는 함수 안에서 `from llmmanager.invocation import invocation_text, GENERATOR_VERSION`.
- [ ] **Step 4:** 같은 명령 → PASS. 게이트. 지문 기대값을 하드코딩한 기존 시험이 깨지면 기대값 계산을 새 공식으로 바꾼다(값 자체를 복사해 넣지 않는다).
- [ ] **Step 5:** Commit — "Add invocation string module and include it in the site fingerprint".

### Task 0.3: `translation` 절과 공통 타입

**Files:**
- Modify: `llmmanager/site.py` (`DEFAULT_TRANSLATION`을 `DEFAULT_PATHS`(:90) 옆에, `site_from_dict`(:316-428)에 파싱·검증, `Site` 접근자), `site.example.json`(꺼진 절, 설계 5.2 값 그대로)
- Create: `llmmanager/translate/__init__.py`(빈 독스트링), `llmmanager/translate/common.py`, `tests/test_translate_common.py`
- Test: `tests/test_site.py`(클래스 `TranslationSectionTest` 추가)

**Interfaces:** Produces: Shared Contracts의 `site.py` 추가분과 `common.py` 전부.

- [ ] **Step 1: 실패하는 시험** — `TranslationSectionTest`:
  - `test_absent_section_is_disabled_defaults`: 절 없음 → `translation_enabled() is False`, `site.translation["answer"]["hold_chars"] == 200`, `["upstream"]["read_timeout_s"] == 600`, `["hermes_cron"] == "direct"`.
  - `test_nested_merge_keeps_defaults`: `{"enabled": true, "answer": {"remedy": "rewrite"}}` → `answer.hold_chars == 200`, `answer.remedy == "rewrite"`.
  - `test_proxy_base_url`: 기본 → `"http://127.0.0.1:8790/v1"`; `listen_host: "::1"` → `"http://[::1]:8790/v1"`.
  - `test_agent_endpoint`: 켜짐 → `agent_endpoint("strong", "interactive") == ("llmm-ko", "http://127.0.0.1:8790/v1", "nemotron-ko")`, `"internal"` → `"nemotron-en"`, `"direct"` → `("corp", <strong.base_url>, <strong.model_id>)`, `agent_endpoint("fast", "interactive")`는 직접 값; 꺼짐 → 항상 직접 값.
  - `test_rejects_bad_values`(subTest 표): 루프백 아닌 `listen_host`, 포트 0·70000, `min_hangul_share` 1.5, `parallel` 0, `remedy: "x"`, `translator: "weak"`, `hermes_cron: "cron"`, `provider_id`가 strong과 같음, `alias == strong.model_id`, `alias == internal_alias`, `answer` 안의 모르는 키, `read_timeout_s: -1` → 각각 `SiteError`이고 메시지에 키 이름. `read_timeout_s: 0`은 허용.
  - `test_invocation_and_uv_path_keys`: `"invocation": ["{uv}", "run", "--project", "{tool_dir}", "llmmanager"]`, `"uv_path": "/x/uv"` 파싱; `invocation`이 문자열 목록이 아니거나 `"llmmanager"`를 포함하지 않으면 `SiteError`.
  - `test_example_site_loads`: `site.example.json`이 로드되고 꺼져 있음.
- `tests/test_translate_common.py`:
  - `test_record_hides_text_unless_log_text`: `RequestRecord(... input_text="안녕")` → `to_json(False)`에 `"안녕"` 없음, `input_text_len == 2`와 `input_text_sha`(12자) 있음; `to_json(True)`에 `"안녕"` 있음.
  - `test_sse_event_bytes`: `sse_event({"a": "한"}).raw == 'data: {"a": "한"}\n\n'.encode()`; `KEEPALIVE.raw == b": keep-alive\n\n"`; `DONE.done is True`.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_site tests.test_translate_common -v` → FAIL.
- [ ] **Step 3: 구현** 기존 `_merged`·문제 목록 방식(설계 5.2 마지막 문단). 중첩 절도 `_merged`. 제3자 import 없음.
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add translation site section and shared proxy types".

---

## Wave 1

### Task 1.A: 모든 호출 문자열을 `{{llmm}}`로 (Claude)

설계 5.7.2의 표가 대상 목록이다. 줄 번호는 설계 작성 시점 기준이므로 먼저 grep으로 다시 센다.

**Files:**
- Modify: 설계 5.7.2 표의 자산 13개와 `render/{opencode,hermes,omo,installdoc}.py`, `preflight.py`, `install/__init__.py`, `commands/restore.py`
- Modify tests: `tests/test_render_shared.py`, `test_render_all.py`, `test_render_hermes.py`, `test_render_omo.py`, `test_render_opencode.py`, `test_preflight.py` (옛 문자열 단언 → `invocation_text(site)`)
- Create: `tests/test_legacy_invocation.py`

**Interfaces:** Consumes: `invocation_text`, `uv_warning`(0.2). Produces: 모든 자산 `fill` 호출이 `llmm=` 값을 받는다(2.D·3.C가 같은 방식을 쓴다).

- [ ] **Step 1:** `grep -rn "python -m llmmanager\|pip install -e\|PYTHONPATH" llmmanager tests` 결과를 작업 메모로 남긴다(README·usage-ko는 3.C 몫).
- [ ] **Step 2: 실패하는 시험** `tests/test_legacy_invocation.py`:
  - `test_rendered_output_has_no_legacy_strings`: `tests.support.make_site()`로 `render` 결과 전체(모든 Artifact 내용)에 `python -m llmmanager`, `pip install -e`, `PYTHONPATH` 없음. INSTALL.md는 "되돌리기" 절(제목 `## 되돌리기`부터 다음 `## `까지)을 빼고 검사.
  - `test_package_source_has_no_legacy_strings`: `llmmanager/` 아래 `.py`·`.md`(assets 포함)를 읽어 같은 검사. 허용 목록 없음.
  - `test_rendered_output_contains_invocation`: Hermes `llmmanager-run/SKILL.md`, OpenCode `llmm-verify.md`, OmO `SETUP.md`에 `invocation_text(site)`가 들어 있음.
- [ ] **Step 3:** `uv run --frozen python -m unittest tests.test_legacy_invocation -v` → FAIL.
- [ ] **Step 4: 구현** 자산은 `{{llmm}}`로 바꾸고 각 렌더러의 `assets.fill(..., llmm=invocation_text(site))`. Python 문자열은 `invocation_text(site)`(site가 없는 `preflight`·`install`·`restore` 경로는 `invocation_text(None)`). `cron-examples.md:13` 문장은 설계 5.7.2 표의 새 문장으로. `installdoc.py`의 `pip install -e .`·`PYTHONPATH` 절(:94-118)은 "uv sync --frozen" 안내로 최소 교체만 하고 본격 재작성은 3.C. `render`·`install`·`probe` 출력에 `uv_warning(site)`가 있으면 한 줄 출력.
- [ ] **Step 5:** 기존 render 시험의 기대 문자열을 `invocation_text(site)`로 바꾼다(값 복사 금지).
- [ ] **Step 6:** → PASS. 게이트.
- [ ] **Step 7:** Commit — "Render every llmmanager call through the uv invocation string".

### Task 1.B: 가상환경 검사와 자식 프로세스 환경 (Claude)

설계 5.7.3, 5.7.5.

**Files:**
- Modify: `llmmanager/cli.py` (`venv_problem` 추가, `main()`에서 `python_problem` 다음 호출, `python_problem` 안내 문장 uv 기준), `llmmanager/proc.py:265-280`
- Test: `tests/test_cli.py`(클래스 `VenvProblemTest` 끝에 추가), `tests/test_proc.py`(클래스 `ChildEnvTest`)

**Interfaces:**
- Produces:
  ```python
  # cli.py
  def venv_problem(command: str | None, *, prefix: str, base_prefix: str, env: Mapping[str, str],
                   tool_dir: Path, requires: tuple[str, ...], has_module: Callable[[str], bool]) -> tuple[str, bool] | None
      # (메시지, 치명?) — 치명이면 main이 종료 코드 2
  # 각 명령 모듈은 선택적으로 REQUIRES: tuple[str, ...]를 두고, register()에서 parser.set_defaults(requires=REQUIRES)
  # proc.py
  def child_env(base: Mapping[str, str], *, prefix: str) -> dict[str, str]
  ```
- Consumes: `invocation_text`(오류 문장).

- [ ] **Step 1: 실패하는 시험** `VenvProblemTest`:
  - `test_outside_venv_is_fatal`: `prefix == base_prefix`, command `"run"` → 치명, 메시지에 `uv sync --frozen`과 `invocation_text()`와 `LLMM_ALLOW_NO_VENV=1`·`restore`.
  - `test_allow_env_only_for_restore_and_version`(subTest): `("restore", "1")`, `("version", "1")` → None; `("restore", "")`, `("restore", "0")`, `("restore", "true")`, `("run", "1")`, `("proxy", "1")` → 치명. (`--version` 플래그로 들어오면 command는 `"version"`으로 정규화.)
  - `test_missing_required_package`: venv 안, command `"proxy"`, `requires=("httpx",)`, `has_module` → False → 치명, 메시지에 `httpx`.
  - `test_other_commands_skip_package_check`: `requires=()` → None(has_module이 불리면 실패하도록 Mock).
  - `test_other_venv_warns_only`: `prefix`가 `tool_dir/.venv`가 아니고 `UV_PROJECT_ENVIRONMENT`도 아님 → `(메시지, False)`.
  - `test_missing_pyproject_is_fatal`: `tool_dir`에 `pyproject.toml` 없음 → 치명, 메시지에 `--no-editable`.
  - `ChildEnvTest.test_strips_uv_venv`: base `{"VIRTUAL_ENV": P, "VIRTUAL_ENV_PROMPT": "x", "PATH": f"{P}/bin{os.pathsep}/usr/bin{os.pathsep}/opt/bin", "PYTHONPATH": "/keep"}`, prefix `P` → `VIRTUAL_ENV`·`VIRTUAL_ENV_PROMPT` 없음, `PATH == "/usr/bin" + sep + "/opt/bin"`, `PYTHONPATH == "/keep"`. Windows 모양(`Scripts`)도 subTest.
  - `test_keeps_foreign_virtual_env`: `VIRTUAL_ENV != prefix` → 그대로.
  - `test_child_python_is_not_llmmanager_venv`: venv 안에서 실행 중일 때만(아니면 skip) `proc`의 실제 실행 경로로 `python -c "import sys; print(sys.prefix)"` → `sys.prefix`와 다름.
  - `test_uv_project_keeps_cwd`: `shutil.which("uv")`가 없으면 skip. 임시 폴더를 cwd로 `uv run --project <TOOL_DIR> --frozen llmmanager --version` → 종료 0, 그리고 같은 방식으로 `python -c "import os; print(os.getcwd())"`가 임시 폴더를 출력(설계 5.7.1).
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_cli tests.test_proc -v` → FAIL.
- [ ] **Step 3: 구현** 시그니처대로 순수 함수. `--version`은 argparse가 파싱 중에 끝내므로 `main()`은 **파싱 전에** argv에서 명령을 정한다(첫 비옵션 토큰, `--version`이 있으면 `"version"`, 아무것도 없으면 None)하고 가상환경·예외 검사를 한다. 패키지 검사는 파싱 후 `args.requires`(없으면 `()`)로 같은 함수를 다시 부른다(`prefix` 등은 `sys.prefix`, `sys.base_prefix`, `os.environ`, `TOOL_DIR`, `importlib.util.find_spec`). `proc.py:274`의 `merged`를 `child_env(os.environ, prefix=sys.prefix)`로 만든 뒤 기존 덮어쓰기를 적용.
- [ ] **Step 4:** → PASS. 게이트. 가상환경 밖에서 시험을 돌리는 기존 시험이 있으면 `main()` 호출에 `venv_problem` 패치를 한다.
- [ ] **Step 5:** Commit — "Require the uv venv and keep it out of child processes".

### Task 1.C: 한글 비율과 마스킹 (agy)

설계 5.5.1(비율 계산 부분), 5.5.2.

**Files:**
- Create: `llmmanager/translate/hangul.py`, `llmmanager/translate/mask.py`, `tests/test_translate_text.py`

**Interfaces:** Consumes: `common.Direction`, `HANGUL_RANGES`. Produces: Shared Contracts의 `hangul.py`, `mask.py`. 제3자 import 없음.

- [ ] **Step 1: 실패하는 시험** `tests/test_translate_text.py`:
  - `HangulShareTest`: `"버그를 고쳐 주세요"` → share 1.0, letters 8; `"fix the bug"` → (0.0, 9); `"README 고쳐"` → share 2/8; `"```py\nx=1\n```"` → (0.0, 0); `"https://a.b/c 경로 /usr/lib 고쳐"` → URL·경로 제외 후 share 1.0; `""` → (0.0, 0).
  - `MaskTest` — 각 항목은 `unmask(m.text, m) == 원문` 왕복과 `m.spans`에 대상이 들어갔는지:
    - 펜스(닫힘), 펜스(안 닫힘 → 끝까지), `~~~` 펜스, 펜스 안 빈 줄 유지
    - 인라인 코드 `` `a b` ``
    - URL, POSIX 경로 `/a/b`, `~/x`, `./y`, Windows 경로 `C:\a\b`
    - 확장자 파일 이름 `보고서.md`(마스킹)와 문장 끝 `끝.`(마스킹 안 함)
    - 인용 `"…"`, `'…'`(단어 안 `don't`는 아님), `“…”`, `‘…’`, `「…」`, `『…』`
    - 줄 시작 `/llmm-spec`
    - `en-ko`만: 4칸 들여쓴 코드, `@@ ` diff 덩어리, `Traceback`/`ERROR`/타임스탬프 줄, `<think>…</think>`, `<tool_call>…</tool_call>`, `<|channel>…<channel|>` — 같은 텍스트를 `ko-en`으로 마스킹하면 이 대상은 spans에 없음
    - `"ulw 로 해 줘"`의 `ulw`는 마스킹 안 함
  - `test_unmask_detects_missing_and_duplicate`: 자리표시자 하나 지움 → None; 하나 두 번 → None.
  - `test_split_chunks_respects_placeholders`: 빈 줄이 든 펜스가 있는 5000자 텍스트를 `chunk_chars=1000`으로 → 각 조각에 자리표시자가 온전히 하나씩만 걸쳐 있지 않고, 조각을 원래 구분자로 이으면 입력과 같음.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_text -v` → FAIL.
- [ ] **Step 3: 구현** 정규식 판별(설계 7: 정확한 정규식은 구현자 판단, 위 시험이 기준). 자리표시자 `⟦n⟧`, n은 0부터.
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add Hangul share and placeholder masking for translation".

### Task 1.D: 캐시, 로그, 스트리밍 가짜 서버 (agy)

설계 5.5.4, 5.10, 5.9 feedback 요약 내용, 5.11 가짜 서버 확장.

**Files:**
- Create: `llmmanager/translate/cache.py`, `llmmanager/translate/log.py`, `tests/test_translate_store.py`, `tests/test_fake_server_stream.py`
- Modify: `tests/fakes/fake_openai_server.py` (기존 생성자 인자·동작 유지, 새 옵션은 키워드 인자 기본값으로)

**Interfaces:** Consumes: `common.*`. Produces: Shared Contracts의 `cache.py`, `log.py`, 그리고 가짜 서버 옵션:
```python
FakeOpenAIServer(..., chat_stream: list[dict] | Callable[[dict], list[dict]] | None = None,
                 first_chunk_delay: float = 0.0, chunk_delay: float = 0.0,
                 responder: Callable[[dict], dict | list[dict]] | None = None,   # model별 응답(번역기 흉내 포함)
                 gzip: bool = False, drop_after: int | None = None,            # n번째 청크 뒤 연결 끊기
                 error_event_after: int | None = None, status: int = 200)
server.requests        # 기존: 받은 본문
server.request_headers # 새: 받은 헤더 dict 목록
server.stream_closed   # 새: threading.Event, 클라이언트가 끊어 서버 쪽 쓰기가 실패했을 때 set
```

- [ ] **Step 1: 실패하는 시험** `tests/test_translate_store.py`:
  - `CacheTest(IsolatedAsyncioTestCase)`:
    - `test_put_get_roundtrip_and_restart`: 임시 파일에 put → 새 인스턴스로 `get_many`가 같은 값.
    - `test_key_changes_with_prompt_version_model_direction`: `cache_key` 세 입력 중 하나만 달라도 다름; `PROMPT_VERSION` 패치 → 다름.
    - `test_single_flight_same_key`: 같은 키로 `once`를 동시에 10번, `make`는 0.05초 걸리는 AsyncMock → `make` 호출 1번, 10개 결과 같음.
    - `test_two_connections_wal`: 두 인스턴스가 같은 파일에 번갈아 put/get → 오류 없음(`busy_timeout`).
    - `test_find_forget_clear`: 원문으로 `find` → 1행, sha 앞 8자리로도 찾음, `forget` → 1, `clear` → 남은 행 수, `stats()["rows"] == 0`.
    - `test_unopenable_path_falls_back_to_memory`: 디렉터리를 파일 경로로 줌 → `memory_fallback is True`, put/get 동작.
  - `LogTest`:
    - `test_writes_daily_jsonl`: `write(RequestRecord(...))` → `proxy-YYYYMMDD.jsonl` 한 줄, JSON 파싱됨, 원문 없음.
    - `test_warn_line_format`: `warn("입력 번역 실패(timeout) — 원문 전달")` → 스트림에 `^\d\d:\d\d:\d\d 입력 번역 실패` 한 줄.
    - `test_read_records_window`: 8일 전 파일과 오늘 파일 → `days=7`이면 오늘 것만.
    - `test_summarize_counts`: 기록 몇 개(korean/english/tool, cached/translated/failed:polarity, remedy translated/failed) → 요약 문자열에 각 개수, 캐시 적중률, `hold_ms` 중앙값, `cache_stats`의 행 수가 들어 있음.
- `tests/test_fake_server_stream.py`: `chat_stream` 청크가 `data: …\n\n` + `data: [DONE]`으로 나감; `first_chunk_delay`; `gzip`이면 `Content-Encoding: gzip`; `drop_after=2`면 두 청크 뒤 끊김; `error_event_after`; `responder`가 model별로 다른 응답; `request_headers` 기록. 기존 가짜 서버 시험이 그대로 통과.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_store tests.test_fake_server_stream -v` → FAIL.
- [ ] **Step 3: 구현** 캐시는 `sqlite3` + `asyncio.to_thread`, `journal_mode=WAL`, `busy_timeout=5000`, 표 `translations(key PRIMARY KEY, direction, source, target, created, used)`. single-flight는 `dict[str, asyncio.Future]`.
- [ ] **Step 4:** → PASS. 게이트(기존 시험 포함).
- [ ] **Step 5:** Commit — "Add translation cache, proxy log and streaming fake server".

---

## Wave 2

### Task 2.A: 메시지 처리 (agy)

설계 5.5(0~4단계와 "건드리지 않는 것"), 5.5.1 구간 분할, 5.5.6, 5.5.7, 5.8 적용 조건·구조화 요청, 5.8.1.

**Files:**
- Create: `llmmanager/translate/messages.py`, `tests/test_translate_messages.py`

**Interfaces:** Consumes: `hangul_share`, `mask`/`strip_masked`, `common.OPT_OUT_MARKER`. Produces: Shared Contracts의 `messages.py`. 순수 함수, 입력 `body`를 바꾸지 않고 새 dict를 돌려준다(얕은 복사 후 바뀐 메시지만 새로).

- [ ] **Step 1: 실패하는 시험** `tests/test_translate_messages.py` — 기준 대화 픽스처 하나(system, user 한국어, assistant+tool_calls, tool, user 한국어 최신)를 두고:
  - `test_latest_user_segments_marked_latest`: 마지막이 user → 최신 메시지 구간만 `latest=True`, 예전 user 구간은 `latest=False`, `korean_turn is True`.
  - `test_tool_tail_has_no_latest`: 마지막이 `tool` → 모든 구간 `latest=False`, `korean_turn`은 마지막 user 기준으로 True.
  - `test_mixed_template_only_korean_segment`: `assets/opencode/commands/llmm-spec.md` 본문의 `$ARGUMENTS`를 `"로그인 버그 고쳐 줘"`로 바꾼 user 메시지 → 구간 하나, 텍스트가 정확히 그 한국어 줄; `apply_translations` 결과에서 틀의 나머지 바이트가 원문과 같음.
  - `test_fence_with_blank_lines_not_split`: 한국어 문단 + 빈 줄 든 펜스 + 한국어 문단 → 펜스는 구간에 포함 안 되고 바이트 그대로.
  - `test_shapes_preserved`: 문자열 content는 문자열, 파트 목록은 같은 길이·순서, `image_url` 파트 동일 객체 값.
  - `test_untouched_fields`(subTest): system, assistant `tool_calls`, tool 메시지, `reasoning`, `reasoning_content`, 모르는 최상위 키, `tools`, `chat_template_kwargs`가 `apply_translations` 전후 같음.
  - `test_payload_parts_skipped`: `<file path=…>` 표지 파트, 줄 번호 3줄 이상 파트 → 구간 없음, `parts_skipped_payload == 2`.
  - `test_cached_history_replaced_uncached_kept`: 예전 user 구간 중 매핑에 있는 것만 영어, 없는 것은 원문.
  - `test_same_input_same_bytes`: 같은 body·매핑 두 번 → `json.dumps(..., ensure_ascii=False)`가 같음.
  - `test_odd_message_shapes_untouched` (Review Focus 3): `content: None`, `[]`, `{"type": "input_audio", ...}`, `{"type": "file", ...}`, `name` 필드 → 예외 없음, 그대로.
  - `OptOutTest`: 설계 5.11의 `!en ` 항목 전부(문자열·파트, 표지만 떼기, `!en `+한국어 → 구간 있음·opt_out True, `!en `+영어 → 구간 없음, 표지 아닌 다섯 경우 그대로, 예전 턴 표지 떼되 opt_out False, 세 요청 바이트 동일, 뗀 텍스트로 만든 구간 텍스트가 표지 유무와 무관하게 같음).
  - `InjectTest`: 문자열 system 끝에 `"\n\n"+text`; 파트 목록 system에 텍스트 파트 추가; system 없음 → 맨 앞 삽입; 이미 같은 문장이 있으면 그대로.
  - `test_is_structured_request`(subTest): `response_format` json_object/json_schema, `guided_json`, `guided_regex`, `guided_choice`, `guided_grammar`, `structured_outputs`, `tool_choice: "required"`, `tool_choice: {"type": "function", ...}` → True; `tool_choice: "auto"`, 없음 → False.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_messages -v` → FAIL.
- [ ] **Step 3: 구현** 구간 분할은 설계 5.5.1 1~6(줄 단위 하강 조건 포함). 구간 텍스트는 `strip_opt_out` 이후의 텍스트로 만든다.
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add request message planning for input translation".

### Task 2.B: 번역기 (agy)

설계 5.5.3, 5.5.5(차단기·실패 이유).

**Files:**
- Create: `llmmanager/translate/translator.py`, `tests/test_translate_translator.py`

**Interfaces:** Consumes: `mask`, `unmask`, `split_chunks`, `hangul_share`, `TranslateResult`, `ModelSpec`(translator 모델), 가짜 서버 `responder`. Produces: Shared Contracts의 `translator.py`. httpx는 이 모듈 안에서만 import.

- [ ] **Step 1: 실패하는 시험** (`IsolatedAsyncioTestCase`, 가짜 서버를 번역기로):
  - `test_request_body`: 서버가 받은 본문 `model == spec.model_id`, `stream is False`, `chat_template_kwargs == {"enable_thinking": False}`, `temperature == 0.2`, `max_tokens == spec.output`, system이 `SYSTEM_PROMPTS["ko-en"]`, user가 마스킹된 텍스트; `api_key`가 있으면 `Authorization: Bearer k`, 없으면 헤더 없음.
  - `test_strips_empty_thought_block`: 응답 `"<|channel>thought\n<channel|>Fix the bug."` → `text == "Fix the bug."`.
  - `test_restores_placeholders`: 원문 `` "`a.py` 고쳐" `` → 번역기 흉내가 자리표시자를 유지 → 결과에 `` `a.py` ``.
  - `test_validation_failures`(subTest, 각 `ok False`와 `reason`): 빈 응답 `empty`; 자리표시자 누락 `placeholder`; `ko-en`인데 결과가 한국어 `language`; 결과 길이 1/4 미만 `length`; `finish_reason: "length"` `truncated`; HTTP 500 `http-500`; 연결 거부 `connect`.
  - `test_language_check_ignores_masked_quotes`: 원문 `'"저장" 버튼 라벨을 바꿔'` → 결과 `'Change the "저장" button label'` → ok.
  - `test_polarity`(subTest): `("X는 고치지 마", "Fix X")` → `polarity`; `("X는 고치지 마", "Do not fix X")` → ok; `("Y만 바꿔", "Change Y")` → `polarity`; `("Y만 바꿔", "Change only Y")` → ok; `("만들어 줘", "Make it")` → ok(표지 아님); `polarity_check: False`면 검사 안 함.
  - `test_long_input_chunked_and_deadline` (Review Focus 4): 100KB 한국어(빈 줄 문단) → 조각 수 = 서버 호출 수, 동시 호출 최대치 ≤ `parallel`; 서버 지연으로 마감 초과 → `ok False`, `reason == "timeout"`, 남은 호출 취소(서버가 받은 요청 수 < 조각 수), 걸린 시간 < `timeout_s + 1`.
  - `test_breaker`: `breaker_failures=3` 연속 실패 → 다음 호출은 서버에 안 가고 `circuit-open`; `breaker_s` 경과(시계 패치) → 다시 서버 호출; 성공하면 카운트 초기화. `on_failure`가 이유와 함께 불림.
  - `test_en_ko_masks_markup`: `en-ko`에서 `<think>` 블록·diff 줄이 번역기에 자리표시자로 감.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_translator -v` → FAIL.
- [ ] **Step 3: 구현** 순서는 설계 5.5.2 굵은 글씨(마스킹 → 조각 → 조각별 번역 → 잇기 → 한 번에 복원 → 검증). 동시성은 `asyncio.Semaphore(parallel)` + `asyncio.wait_for`/`timeout_at`. `SYSTEM_PROMPTS` 문구는 설계 5.5.3 요구 다섯 가지를 담는다(정확한 문구는 구현자, `PROMPT_VERSION`과 함께).
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add Gemma translator with validation and circuit breaker".

### Task 2.C: 답변 판정 상태 기계 (agy)

설계 5.8.2 전부, 5.8.3의 `translate` 교정 이벤트 순서, 5.5.5 `failure_notice`.

**Files:**
- Create: `llmmanager/translate/answer.py`, `tests/test_translate_answer.py`

**Interfaces:** Consumes: `hangul_share`, `SseEvent`, `sse_event`, `KEEPALIVE`, `DONE`, `NOTICE_TEXT`. Produces: Shared Contracts의 `answer.py`. 네트워크·시계 없음(`now`를 인자로 받음). `rewrite` 교정은 3.A가 `judge_text`와 이 기계를 재사용해 만든다.

- [ ] **Step 1: 실패하는 시험** — 도우미 `chunks(*deltas, finish=None)`로 `SseEvent` 목록을 만들고 `feed`/`tick` 출력의 `raw`를 이어 비교:
  - 설계 5.11 `AnswerJudge` 목록의 각 줄을 시험 하나로(이름: `test_korean_passthrough_in_order`, `test_english_buffered_then_corrected`, `test_finish_chunk_content_folded_into_correction`, `test_usage_only_chunk_ordering`, `test_usage_on_every_chunk`, `test_midstream_error_event`, `test_reasoning_before_content_flows`, `test_reasoning_after_content_held_in_order`, `test_content_and_tool_calls_same_delta`, `test_tool_calls_first_passthrough`, `test_english_preface_then_tool_calls`, `test_code_only_answer_few_letters`, `test_fence_then_english_deferred`, `test_markup_leak_passthrough`, `test_json_answer_not_corrected`, `test_failure_notice_on_off`, `test_stream_ends_before_hold_chars`, `test_mid_switch_recorded`, `test_hold_max_and_extend`, `test_remedy_failed_returns_original`, `test_remedy_none_records_only`).
  - 핵심 기대값:
    - 한국어: 출력 바이트 = 입력 바이트(`[DONE]` 포함), `label == "korean"`, `hold_ms`가 첫 내용 청크부터 판정까지.
    - 영어 교정: `finish_remedy("한국어 답")` 출력 = `[합성 청크(delta.content="한국어 답", id/created/model/object는 첫 upstream 청크 값), 보관된 추론·메타 청크(원래 순서), 끝 청크(delta.content 제거, finish_reason 유지), DONE]`.
    - `finish_remedy(None)` 출력 = 보관한 원본 그대로.
    - 영어 앞말 + `tool_calls`: 보관분 원본 + 도구 청크, `label == "tool"`, 기록용 플래그 `english_preface_tool_turn is True`.
    - `notice=True`이고 내용으로 시작: 첫 출력이 `delta.content == NOTICE_TEXT`인 합성 청크; 도구 턴이면 없음.
  - `JudgeTextTest`: 한국어/영어/코드만/마크업/JSON 문자열에 대한 `judge_text` 라벨; `mid_switch("한국어 문단…\n\nEnglish paragraph that is long enough…", answer)` → True.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_answer -v` → FAIL.
- [ ] **Step 3: 구현** 상태 `start/hold/buffer/passthrough`, 분류 순서는 설계 5.8.2 이벤트 분류표(위에서부터). 시간은 `now` 인자만 쓴다.
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add streaming answer judge for Korean enforcement".

### Task 2.D: render 연결과 한국어 규칙 (Claude)

설계 5.6 전부, 5.6.4, 5.9의 install 한 줄. **선행: 1.A 병합 직후 기준 파일을 먼저 뜬다.**

**Files:**
- Create: `llmmanager/render/korean_rule.py`, `tests/data/render_baseline/**`, `tests/test_render_translation.py`
- Modify: `llmmanager/render/{opencode,hermes,omo,shared}.py`, `llmmanager/assets/__init__.py`(`fill`의 빈 자리 줄 지우기), `llmmanager/assets/hermes/{SOUL-addendum.md,cron-examples.md,llmmanager-run/SKILL.md}`, `llmmanager/assets/omo/SETUP.md`, `llmmanager/assets/opencode/agents/*`(대화형 에이전트만), `llmmanager/assets/templates/AGENTS.md`, `llmmanager/site.py`(`opencode_model_ref`에 `use` 인자), `llmmanager/install/jsonmerge.py`(필요할 때만), `llmmanager/commands/install.py`(끝 안내 한 줄), 필요하면 `verdict.py`/`taskfile.py`/`brief.py`에 공개 상수 추가(동작 변경 없음)

**Interfaces:** Consumes: `site.agent_endpoint`, `site.proxy_base_url`, `invocation_text`. Produces: `korean_rule.harness_tokens`, `korean_rule_text`, `opencode_model_ref(..., use=)`, `assets.fill`의 빈 줄 처리.

- [ ] **Step 1: 기준 파일** — 1.A가 병합된 상태에서 `tests.support.make_site()`(번역 절 없음)로 `render`한 모든 Artifact를 `tests/data/render_baseline/<relpath>`에 LF로 저장하는 스크립트를 시험 도우미로 두고(`tests/support.py`에 `write_render_baseline()`), 한 번 실행해 커밋한다. 이후 기준을 다시 뜨는 것은 생성 형식을 의도적으로 바꿀 때만.
- [ ] **Step 2: 실패하는 시험** `tests/test_render_translation.py`:
  - `test_disabled_matches_baseline`: 절 없음, `enabled: false`, `enabled: false` + `hermes_cron: "proxy"` 세 경우 모두 기준 파일과 바이트 동일.
  - `OpenCodeTest`: 켜짐 → `providers.llmm-ko.settings.baseURL == "http://127.0.0.1:8790/v1"`, 모델 두 개의 `modelID`가 `nemotron-ko`/`nemotron-en`; 기본 `model`·`agents.build`·`agents.plan` ref는 `llmm-ko/...`(strong일 때), `compaction`은 내부 별칭; `explore`·`title`·`llmm-worker`/`llmm-reviewer`/`llmm-planner` 머리말과 `engine.build_command`의 ref는 직접(`corp/...`); `corp` 프로바이더 남음.
  - `test_opencode_disable_removes_managed_provider`: 켜서 설치 → 끄고 다시 설치(`jsonmerge.merge_managed`에 이전 관리 키 전달) → 결과 설정에 `providers.llmm-ko` 없음.
  - `HermesTest`: `model.default == "nemotron-ko"`, `model.base_url == proxy`; `auxiliary.compression.model == "nemotron-en"`·`base_url == proxy`이고 압축 모델 컨텍스트가 strong보다 작아도 존재; 나머지 `auxiliary.*`·`delegation.*`는 직접 주소.
  - `HermesCronTest`: `"direct"`(와 생략) → `cron-examples.md`에 직접 프로바이더 덮어쓰기가 있고 `8790`·`nemotron-ko` 없음, `SKILL.md`에 `proxy --health` 없음; `"proxy"` → 덮어쓰기 없음, `SKILL.md` 첫 단계가 `<invocation> proxy --health`이고 실패 시 멈추는 문장; 두 경우 `config.yaml` 동일.
  - `OmoTest`: `omo.jsonc` 변화 없음(`model_profile` 직접), `SETUP.md` 모델 표에 프록시 행(`llmm-ko`, 프록시 주소, 두 별칭)과 `/model` 안내.
  - `KoreanRuleTest`: `llmm-protocol.md`에 `answer.instruction` 없음; 대화형 OpenCode 에이전트, `SOUL-addendum.md`, `AGENTS.md`에 instruction + 범위 문장(`llmm-worker`, `llmm-reviewer`, `llmm-planner`, `llmmanager run`) + 토큰 예외 문장; `rule_in_files: false` 또는 `answer.enforce: false` → 규칙 없음, 빈 줄 잔여 없음.
  - `test_harness_tokens_cover_parsers`: `harness_tokens()`에 `VERDICT: PASS`, `VERDICT: FAIL`, `REASONS:`, `ANSWER:`, `WINNER:`, `DONE`, `BLOCKED:`, `ASSUMPTION:`, `PASS`, `FAIL`, 그리고 `taskfile`의 영어 절 이름 전부. 상수 출처를 바꾸면(패치) 결과도 바뀜.
  - `test_parsers_accept_mixed_reviewer_output`: `"검토 결과입니다.\nVERDICT: PASS\nREASONS:\n- 문제 없음"`을 `verdict.py`가 PASS로 파싱.
  - `test_install_prints_proxy_hint`: 켜짐 → install 출력 끝에 `proxy`를 띄우라는 한 줄과 `invocation_text`.
- [ ] **Step 3:** `uv run --frozen python -m unittest tests.test_render_translation -v` → FAIL.
- [ ] **Step 4: 구현** 렌더러별로 `site.agent_endpoint`/`opencode_model_ref(use=)`를 쓴다. Hermes `direct` 덮어쓰기의 정확한 모양은 설계 5.6.2대로 예시 수준(현장 확인 표시 포함). OpenCode 대화형 에이전트의 규칙 자리(설계 5.6.4 표 첫 행)는 구현자가 OpenCode V2 형식(VF)에서 고르고 이유를 커밋 메시지에 적는다.
- [ ] **Step 5:** → PASS. 게이트(기존 render 시험 전부 포함).
- [ ] **Step 6:** Commit — "Route interactive agents through the translation proxy when enabled".

---

## Wave 3

### Task 3.A: 프록시 ASGI 앱 (agy)

설계 5.3(health 응답), 5.4 전부, 5.5 흐름, 5.5.5, 5.8(적용 조건, 비스트리밍, `rewrite`), 5.8.3, 5.10. 통합 시험은 설계 5.11 "통합 시험" 목록.

**Files:**
- Create: `llmmanager/translate/app.py`, `tests/test_translate_app.py`

**Interfaces:** Consumes: 2.A·2.B·2.C·1.D 전부, `Site`. Produces: `create_app`, `HEALTH_PATH`, SSE 파서 `parse_sse(chunks: AsyncIterator[bytes]) -> AsyncIterator[SseEvent]`(이 모듈 안).

- [ ] **Step 1: 실패하는 시험** `tests/test_translate_app.py` — 가짜 upstream(Nemotron 역)과 가짜 번역기(Gemma 역)를 띄우고, 앱은 `httpx.ASGITransport`로 부르되 스트리밍·끊김 시험은 스레드의 uvicorn 서버와 실제 소켓으로 한다(`UvicornThread` 도우미, 임시 포트):
  - 설계 5.11 통합 시험 목록의 각 줄을 시험 하나로(이름: `test_passthrough_other_models_and_paths`, `test_auth_forwarded_and_added`, `test_gzip_upstream`, `test_slow_first_chunk_over_5s`, `test_keepalive_during_buffer`, `test_client_disconnect_cancels`, `test_upstream_drop_during_hold`, `test_models_lists_aliases`, `test_health_payload`, `test_translator_failure_fails_open`, `test_tool_loop_reuses_failed_bytes`, `test_breaker_skips_translator`, `test_three_turns_stable_bytes`, `test_internal_alias_no_enforcement`, `test_opt_out_turn`, `test_health_counts_independent_of_notice`, `test_rewrite_request_shape`, `test_log_line_fields`).
  - `test_sse_framing_variants` (Review Focus 1): upstream이 한 청크에 이벤트 3개, 청크 경계에서 잘린 이벤트, `\r\n` 줄끝, `data:{...}`(공백 없음)를 보냄 → 클라이언트가 받은 이벤트 수·내용이 같고 한국어 판정 경로에서 바이트 동일.
  - `test_stream_request_upstream_json_error` (Review Focus 2): `stream: true`, upstream 429 JSON → 클라이언트가 429와 같은 본문, 기록 `upstream_status == 429`, 판정 없음.
  - `test_concurrent_same_text_one_translation` (Review Focus 5): 같은 새 한국어 메시지 두 요청 동시 → 번역기 요청 1건, upstream 두 요청의 user 바이트 동일.
  - `test_nonstreaming_english_corrected`: `stream: false` 영어 답 → `content`만 한국어, `id`·`usage` 그대로.
  - `test_n_greater_than_one_not_judged`: `n: 2` → 번역은 함, 답은 그대로, 기록 `not-judged:n>1`.
  - `test_headers_stripped`: upstream이 받은 헤더에 `Host`가 upstream 호스트, `Accept-Encoding: identity`, hop-by-hop 없음.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_translate_app -v` → FAIL.
- [ ] **Step 3: 구현** 경로 분기는 설계 5.4 표. upstream `httpx.AsyncClient`는 `Timeout(connect=c, read=r or None, write=c, pool=c)`, 루프백이면 `trust_env=False`. 유지 신호는 `answer.is_holding()` 동안 `keepalive_s` 간격. 끊김은 붙잡기·보관 중 주기적 `request.is_disconnected()` + 쓰기 실패. `rewrite`는 설계 5.8.3 굵은 항목대로 두 번째 upstream 스트림을 열고 `AnswerJudge`(새 인스턴스, `notice=False`)로 앞부분 판정. 경고 줄은 `log.warn`, 카운트는 `log.counts`.
- [ ] **Step 4:** → PASS. 게이트. 시험 전체 시간이 60초를 넘으면 지연 값을 줄인다(5초 초과 시험 하나만 예외).
- [ ] **Step 5:** Commit — "Add translating proxy ASGI app".

### Task 3.B: `proxy` 명령, probe, feedback (Claude)

설계 5.3, 5.9(probe, feedback), 5.7.3(`REQUIRES`).

**Files:**
- Create: `llmmanager/commands/proxy.py`, `llmmanager/translate/check.py`, `tests/test_proxy_command.py`
- Modify: `llmmanager/commands/probe.py`, `llmmanager/probe.py`, `llmmanager/commands/feedback.py`, `llmmanager/feedback.py`(`build_feedback`에 `proxy_summary: str = ""`, `_NOTE`, `_site_lines`), `tests/test_probe.py`, `tests/test_feedback.py`

**Interfaces:** Consumes: `create_app`(지연 import), `TranslationCache`, `ProxyLog`, `read_records`, `summarize`, `Translator`, `venv_problem`의 `requires` 규약. Produces: Shared Contracts의 `check.py`, CLI `proxy [--site F] [--host H] [--port N] [--check | --health]`, `proxy cache [--site F] (--stats | --show X | --forget X | --clear)`.

- [ ] **Step 1: 실패하는 시험** `tests/test_proxy_command.py`:
  - `test_parser_registers_proxy_and_cache`: `build_parser()`가 두 형태를 받음; `proxy`의 `requires == ("httpx", "starlette", "uvicorn")`, `proxy cache`는 `()`.
  - `test_disabled_exits_2`: `enabled: false` → 종료 코드 2, 이유 문장.
  - `test_port_in_use`: 포트를 미리 잡음 → 1; 그 포트가 `/llmm/health`에 응답하면 메시지에 사용자·지문.
  - `test_host_port_override_warns`: `--port` 다름 → 생성 설정과 어긋난다는 경고.
  - `test_startup_line`: `uvicorn.run`을 패치 → 출력에 듣는 주소, 번역기 모델, 캐시 파일, 로그 폴더, 지문.
  - `test_health`: 지문 같은 가짜 health 서버 → 0; 다름 → 1; 없음 → 1.
  - `test_check_runs_translator_once`: 가짜 번역기·upstream → 출력에 성공·시간·빈 사고 블록 유무·`finish_reason`, 종료 0; 번역기 500 → 1.
  - `test_cache_subcommands`: 임시 캐시에 두 행 → `--stats` 행 수, `--show <원문>`, `--forget <sha 앞자리>` → 1, `--clear` → 0행.
  - `test_probe_translation_section`(`tests/test_probe.py`): 켜짐 + 프록시 꺼짐 → "프록시 꺼짐" 줄, 실패로 세지 않음; 켜짐 + 가짜 프록시(지문 다름) → 경고; `/v1/models`에 두 별칭, `max_model_len < 65536`이면 Hermes 경고; `uv_warning`이 있으면 출력.
  - `test_feedback_proxy_section`(`tests/test_feedback.py`): 로그 폴더에 기록 → 묶음에 `== translation proxy ==`와 요약; 기본은 원문 없음; `--include-logs`일 때만 오류 줄 끝부분; 프록시 주소가 `redact()`로 가려짐.
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_proxy_command tests.test_probe tests.test_feedback -v` → FAIL.
- [ ] **Step 3: 구현** `commands/proxy.py`는 `register`/`_run`(cli 자동 발견). 서버는 `uvicorn.run(app, host, port, log_level="warning")`, SIGINT → 0. `check.py`는 httpx를 함수 안에서 import(probe는 꺼져 있으면 httpx 없이 동작).
- [ ] **Step 4:** → PASS. 게이트.
- [ ] **Step 5:** Commit — "Add proxy command, translation probe and feedback section".

### Task 3.C: INSTALL.md, README, usage-ko, CHANGELOG, 오프라인 묶음 (Claude)

설계 5.7.4 문서 규칙, 5.8.4, 5.9 INSTALL.md 항목 전부.

**Files:**
- Modify: `llmmanager/render/installdoc.py`, `README.md`, `docs/usage-ko.md`, `CHANGELOG.md`
- Create: `scripts/make-offline-bundle.py`, `tests/test_installdoc.py`(없으면 생성, 있으면 클래스 추가)

**Interfaces:** Consumes: `invocation_text`, `site.translation`, `hermes_cron`. Produces: 문서만.

- [ ] **Step 1: 실패하는 시험** `tests/test_installdoc.py`:
  - `test_before_use_is_uv_based`: "사용 전 준비"에 `uv sync --frozen`, `--no-editable`을 쓰지 말라는 문장, `<invocation> --version`; `pip install -e`·`PYTHONPATH` 없음.
  - `test_upgrade_section`: `git pull`, `uv sync --frozen`, `render`, `install` 순서.
  - `test_proxy_section_only_when_enabled`: 꺼짐 → "번역 프록시" 절 없음; 켜짐 → 띄우는 명령, `proxy --check`, 재시작 순서, 끄는 법, `corp` 수동 대안, `!en `, `failure_notice`, 사용자별 포트, 캐시 평문 저장과 `proxy cache`, opencode-translate 함께 쓰지 말 것.
  - `test_hermes_cron_modes`: `direct` → 덮어쓰기 안내와 "안 되면 `proxy`로"; `proxy` → systemd 사용자 단위·작업 스케줄러 등록 절과 `proxy --health`.
  - `test_rollback_mentions_allow_no_venv`: "되돌리기"에 `LLMM_ALLOW_NO_VENV=1`, bash `export` 예와 PowerShell `$env:` 예, "restore와 --version에만" 문장.
  - `test_offline_bundle_script_dry_run`: `scripts/make-offline-bundle.py --dry-run --out <tmp>` → 출력에 `uv export --frozen`, `--platform win_amd64`, `--platform manylinux2014_x86_64`, `--python-version 3.14`, `--only-binary=:all:`, `setuptools` 명령이 나오고 네트워크를 쓰지 않음(subprocess 패치).
  - `test_docs_have_no_legacy_strings`: `README.md`, `docs/usage-ko.md`에 `python -m llmmanager`, `pip install -e`, `PYTHONPATH`, "표준 라이브러리만" 없음(`CHANGELOG.md`는 검사 안 함).
- [ ] **Step 2:** `uv run --frozen python -m unittest tests.test_installdoc -v` → FAIL.
- [ ] **Step 3: 구현** 설계 5.7.4 목록(README :9·:10·빠른 시작·명령 표 `proxy` 행·시험 명령·업그레이드 절, usage-ko 설치 절·새 필드·probe·feedback·8절·:704 문제 해결 재작성, CHANGELOG 새 항목과 "업그레이드 후 재생성 필요"). "되돌리기"의 가상환경 밖 명령은 구현자가 정하고, 옛 문자열이 들어가면 1.A 시험의 예외 범위(그 절)에만 둔다.
- [ ] **Step 4:** → PASS. 게이트. `render`로 INSTALL.md를 실제로 뽑아 사람 눈으로 한 번 읽는다.
- [ ] **Step 5:** Commit — "Document uv install, offline bundle and translation proxy".

---

## 완료 조건

- 게이트 전체 통과(Windows). Linux 게이트는 WSL에 uv가 있을 때 통과, 없으면 미실행으로 보고.
- `grep -rn "python -m llmmanager\|pip install -e\|PYTHONPATH" llmmanager README.md docs/usage-ko.md` → INSTALL.md 되돌리기 절 원천 외 0건.
- 설계 6절(현장 확인)은 코드로 해결하지 않는다. INSTALL.md "사내 확인 필요"에 에이전트별 항목이 들어갔는지만 확인한다.
