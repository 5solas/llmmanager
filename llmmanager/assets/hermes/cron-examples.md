# Hermes 야간 실행 예시

llmmanager 대기열을 Hermes가 밤마다 돌리게 하는 방법이다.
Hermes는 `llmmanager-run` 스킬에 따라 `python -m llmmanager run`과 `python -m llmmanager report`만 실행하고,
보고서를 요약해 전달한다. 작업 파일을 고치거나 직접 재시도하지 않는다.
준비된 작업이 없거나 실행이 시작되지 못한 날에는 보고서를 요약하지 않고 그 사실만 전한다. 이전 실행의 결과를 그날 결과로 전하지 않는다.

## 준비

- `python -m llmmanager install`로 스킬을 설치한다. 설치 위치: `{{skill_dest}}`
- `--workdir`에 적는 폴더는 프로젝트 저장소가 아니라 대기열이 있는 폴더다. `python -m llmmanager run`은 사이트 파일의 `queue_dir`과 `runs_dir`(기본값 `queue`, `runs`)이 상대 경로이면 명령을 시작한 폴더 기준으로 찾는다. 도구 폴더(llmmanager 저장소를 받은 폴더)나 대기열 전용 폴더를 쓴다. 아래 예시의 `/home/me/llmmanager`는 도구 폴더다.
- 고칠 프로젝트의 폴더는 작업 파일마다 `workdir:` 줄에 절대 경로로 적는다. 대기열 폴더와 같을 필요가 없다.
- Hermes가 실행하는 `python`이 llmmanager를 불러올 수 있어야 한다. 도구 폴더에서 `pip install -e .`를 실행하거나 `PYTHONPATH`에 도구 폴더를 넣는다. 방법과 사이트 파일을 찾는 순서는 `INSTALL.md`의 "에이전트를 쓰기 전에" 절에 있다.
- 대기열 폴더에서 `python -m llmmanager run`이 손으로 먼저 한 번 돌아가는지 확인한다.
- Hermes 게이트웨이가 실행 중이어야 한다. 게이트웨이가 60초마다 일정을 확인하므로, 꺼져 있으면 예약한 작업이 돌지 않는다.

## 예약 등록

평일 22시에 대기열을 실행한다.

```
hermes cron create "0 22 * * 1-5" "Run the llmmanager queue and relay the report." --skill llmmanager-run --workdir /home/me/llmmanager
```

- 첫 번째 인자는 일정, 두 번째 인자는 Hermes에게 주는 지시문이다. 지시문은 영어로 짧게 쓴다.
- `--skill llmmanager-run`: 이 스킬을 불러 그 절차대로 실행하게 한다.
- `--workdir <대기열 폴더의 절대 경로>`: 명령이 그 폴더에서 실행된다. 이미 있는 폴더의 절대 경로여야 하며, 아니면 등록이 거부된다.
  지정하지 않으면 예약 작업은 어느 저장소에도 속하지 않은 채로 돌아 대기열 폴더에서 시작되지 않으므로 꼭 지정한다.
- 이름을 붙이려면 `--name "llmmanager nightly"`를, 시간대를 정하려면 `--timezone Asia/Seoul`을 덧붙인다.

## 확인과 관리

```
hermes cron list
hermes cron status
hermes cron run <작업 ID 또는 이름>
hermes cron runs <작업 ID> --limit 20
hermes cron pause <작업 ID 또는 이름>
hermes cron resume <작업 ID 또는 이름>
hermes cron remove <작업 ID 또는 이름>
```

등록한 뒤 `hermes cron run`으로 한 번 바로 돌려 보고, 보고서 요약이 전달되는지 확인한다.

## 예약 없이 한 번만 실행

대기열 폴더로 이동한 뒤 한 번만 실행한다. 최종 답변 텍스트만 출력된다.

```
cd /home/me/llmmanager
hermes -z "Use the llmmanager-run skill. Run the llmmanager queue in this folder and relay the report."
```

`hermes -z`가 지시문에 적힌 스킬을 불러오는지는 문서로 확인하지 못했다. 사내에서 한 번 실행해 확인한다.
