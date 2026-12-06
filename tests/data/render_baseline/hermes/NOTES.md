# Hermes 수동 조정 메모

llmmanager는 문서로 확인한 Hermes 설정만 생성한다.
타임아웃과 도구 묶음 축소는 키 이름이나 값 이름을 확인하지 못해 생성하지 않는다. 필요하면 `~/.hermes/config.yaml`에서 직접 조정한다.
고친 뒤에는 `hermes config check`를 실행해 Hermes가 그 키를 받아들이는지 확인한다.

## 타임아웃

사내 모델은 응답이 느릴 수 있다. 요청이 중간에 끊기면 타임아웃을 늘린다.

- 주 모델(`model` 절)의 타임아웃 키 이름은 확인하지 못했다.
- 문서에는 `providers.<이름>.request_timeout_seconds`, `providers.<이름>.stale_timeout_seconds`, `auxiliary.<작업>.timeout`이 적혀 있다.
  이 키들이 주 모델에도 적용되는지는 확인하지 못했다.

## 도구 묶음 줄이기

도구가 많으면 약한 모델이 잘못된 도구를 고르기 쉽다. 쓰지 않는 도구 묶음은 끈다.

- `hermes tools`로 도구 묶음을 확인하고 필요 없는 것을 끈다.
- 설정 키는 `agent.disabled_toolsets`다. 도구 묶음 이름은 확인하지 못했으므로 `hermes tools`가 보여 주는 이름을 그대로 쓴다.
- 야간 실행은 명령 실행, 파일 읽기, 스킬, 예약 기능을 쓴다. 이 기능의 도구 묶음은 끄지 않는다.

## 압축 임계값

`compression.threshold`는 0.75로 생성한다.
Hermes는 컨텍스트가 512K 미만인 모델의 압축 임계값을 0.75로 고정하므로, 이 값은 조정 대상이 아니다.
