# 변경 기록

## 0.1.0 (2026-11-30)

초기 릴리스입니다. Python 3.9 이상, 표준 라이브러리 전용으로 Windows와 Linux에서 동작합니다.

- **패키지 설치 및 사이트 파일 탐색**: `pyproject.toml`(`pip install -e .` 및 `llmmanager` 명령 제공), `--site` 생략 시 현재 폴더의 `site.json` → `LLMMANAGER_SITE` → 패키지 옆 `site.json` 순 자동 탐색.
- **사이트 파일 및 엔드포인트 점검 (`probe`)**: `site.json` 모델·역할·한도·경로 검증, `/models`·대화·구조화 도구 호출·추론 전환·이미지 입력 점검.
- **에이전트 설정 생성 (`render`)**: OpenCode 2(`opencode.jsonc`, 작업 규약, 에이전트 3종, 슬래시 명령 4종), Hermes(`config.yaml` 설정 목록, `llmmanager-run` 스킬, cron 예시, `SOUL` 추가문), OmO Native(`omo.jsonc`, `SETUP.md`), 공용 스킬 8종, 프로젝트 `AGENTS.md` 틀, `INSTALL.md` 생성.
- **안전 설치 및 복원 (`install`, `restore`)**: 설치 전 자동 백업, 전용 파일 교체 및 삭제, 공유 JSON/JSONC 키 병합, `hermes config set` 적용, `--dry-run`, `--only`, 설치 기록(`manifest.json`) 관리, `pre-restore` 안전 백업 및 복원.
- **대기열 실행 하네스 (`plan`, `run`, `verify`, `status`, `report`)**: Markdown 작업 파일 파싱·검증, `draft`/`ready`/`done`/`failed` 대기열 관리, 프로세스 트리 강제 종료 타임아웃, 기계 검사 및 반대 모델 교차 리뷰, 재시도, git 실행 브랜치(`llmmanager/<실행 ID>`)·커밋·패치 롤백·자동 exclude·`run.lock` 동시 실행 방지·강제 종료 후 `interrupted-<n>.patch` 복구 및 `original_refs`/`left_on_run_branch` 기록·잔류 `llmmanager/...` 브랜치 거부, 한국어 보고서 생성.
- **품질 향상 전략 (`single`, `refine`, `vote`, `panel`, `compete`)**: 작업 파일 전략 지정 및 독립 CLI 실행(유효한 작업 파일만 작업으로 처리, 미존재 작업 폴더 거부), 대응 스킬 제공.
- **피드백 묶음 (`feedback`)**: 버전·설정 요약·점검 결과·익명화된 실행 기록 수집 및 호스트·API 키·홈 경로 마스킹(실패 사유 문장과 실패 로그는 `--include-logs` 지정 시에만 포함, `--no-probe`로 모델 서버 점검 생략).
- **문서**: [README.md](README.md), [docs/usage-ko.md](docs/usage-ko.md).
