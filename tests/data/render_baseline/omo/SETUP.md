<!-- llmmanager-fingerprint: <FP> -->
# OmO Native 준비 절차

`omo.jsonc`를 설치하기 전에 사내 모델 두 개를 OmO Native에 먼저 등록해야 합니다.
llmmanager는 `~/.omo/agent/models.json`을 만들지 않습니다. 이 파일의 키 이름이 공식 문서에 없기 때문입니다.

## 1. 모델 등록

아래 두 모델을 등록합니다.

| 별칭 | 프로바이더 | 서버 주소 | 서버의 모델 ID | 컨텍스트 | 출력 | 키 환경변수 |
|---|---|---|---|---|---|---|
| strong | `corp` | `http://CHANGE-ME:8000/v1` | `nemotron-3.5-super-vl` | 131072 | 16384 | `CORP_LLM_API_KEY` |
| fast | `corp` | `http://CHANGE-ME:8000/v1` | `gemma-4-26b` | 131072 | 8192 | `CORP_LLM_API_KEY` |

둘 중 한 가지 방법을 씁니다.

- 권장: `omo setup`을 실행합니다. 기존 OpenCode 설정에서 프로바이더를 찾아 요약을 보여 주고, 한 번 물은 뒤 가져옵니다.
  `omo setup --dry-run`으로 무엇을 가져올지 먼저 볼 수 있습니다.
  가져올 것이 없으면 직접 붙여 넣을 설정 예시를 출력하므로 그 안내를 따릅니다.
  `omo setup`이 OpenCode 2 형식의 설정을 읽는지는 문서로 확인하지 못했습니다.
- 수동: `~/.omo/agent/models.json`에 프로바이더와 서버 주소, 모델, 컨텍스트·출력 한도를 적고, OmO 안에서 `/login <프로바이더>`로 키를 등록합니다.
  키 이름은 `omo setup`이 출력하는 예시나 사내에 이미 있는 `models.json`을 따릅니다.

## 2. 참조 이름 맞추기

생성된 `omo.jsonc`는 두 모델을 아래 `provider/model` 이름으로 가리킵니다.

- strong: `corp/nemotron-3.5-super-vl`
- fast: `corp/gemma-4-26b`

이 이름은 1번에서 등록된 이름과 글자 하나까지 같아야 합니다.
다르면 사이트 파일(`site.json`)의 `omo.refs`에 등록된 이름을 적고 `<LLMM> render`와 `<LLMM> install`을 다시 실행합니다.

```json
"omo": { "refs": { "strong": "등록된-프로바이더/등록된-모델", "fast": "등록된-프로바이더/등록된-모델" } }
```

## 3. 확인

```
omo doctor --models
```

두 모델이 2번의 이름으로 나오는지 확인합니다.

기존 `omo.jsonc`에서 llmmanager가 관리하는 에이전트나 카테고리(5번 참고) 항목에 `model` 키가 이미 있었다면, `install`은 그 키를 지우지 않고 llmmanager가 쓰는 `models` 체인 옆에 그대로 둡니다.
둘이 함께 있을 때 어느 쪽이 쓰이는지는 문서에 없습니다. 설치한 뒤 예전 `model` 키를 직접 지우고 `omo doctor --models`로 다시 확인합니다.

## 4. 대화형 기본 모델

`omo.jsonc`의 `model_profile`은 대화형 화면에서는 적용되지 않습니다.
대화형 세션의 시작 모델은 OmO 안에서 `/model`로 고르거나, `~/.omo/agent/settings.json`의 `defaultProvider` / `defaultModel`로 정합니다.
`settings.json`의 전체 형식은 문서에 없으므로 `/model`을 권장합니다.

## 5. 알아 둘 점

- OmO의 기본 모델 체인은 전부 외부 모델입니다. 그래서 `omo.jsonc`가 내장 에이전트 4종과 카테고리 10종을 모두 위 두 모델로 재정의합니다.
- OmO 문서는 지원 목록 밖의 모델을 메인 에이전트로 쓰는 것을 지원하지 않는다고 적습니다. 사내 모델은 전용 프롬프트 없이 일반 프롬프트로 동작합니다.
- llmmanager의 `llmm-*` 스킬은 `~/.agents/skills/`에 설치됩니다. 이 폴더가 `~/.agents/skills`이면 OmO Native가 직접 읽습니다. `omo setup`이 전역 스킬을 `~/.omo/agent/skills/`로 가져오겠다고 하면 건너뜁니다. 두 곳에 같은 스킬이 있으면 시작할 때마다 중복 경고가 납니다.
- OmO Native의 무인 실행 명령은 문서에 없습니다. `<LLMM> run`은 OpenCode로 작업을 실행합니다.
