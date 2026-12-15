# zabbix-agent-hw

> **설계 문서는 [SPEC.md](SPEC.md)입니다.** 목표, 협업 구조, 검증 결과, 한계, 향후 과제의 기준은 SPEC.md이고, 이 README는 저장소를 5분 안에 둘러보기 위한 안내입니다.

숙제 "Zabbix + MCP·Agent 협업 설계"의 구현 저장소입니다.

- 서버 한 대(Ubuntu 24.04, RAM 1.9GB)에 Zabbix를 설치했습니다.
- Zabbix 정보와 로그를 MCP 서버로 감쌌습니다.
- 배포·Zabbix·개발·총괄 Agent(Claude API)가 공유 기록판(board)을 통해 협업합니다.
- 협업이 제대로 됐는지는 총괄 Agent가 평가합니다.

협업 규칙의 자세한 설명은 [docs/collaboration.md](docs/collaboration.md)에 있습니다.

> 평가자 안내: 시연과 서버 접속 없이 이 저장소만으로 확인할 수 있게 정리했습니다. 실제 실행 기록은 [docs/runs/](docs/runs/)와 [docs/eval-summary.md](docs/eval-summary.md)에 있습니다.

![자동 수정(fix-code) 실제 실행 한 번의 전체 기록](docs/images/run-fix-code-9643-full.png)

*실제 API로 돌린 fix-code 실행 한 번의 board 기록 전체와 총괄 평가(화면의 HTML 내보내기, [원본 HTML](docs/exports/20261215-154210-fix-code-9643.html)). 배포 → 관찰 FAIL → 진단 → 롤백 → 수정안 → 격리 테스트 → 검토 승인 → 후보 관찰 → 교체 → 평가 순서가 한 장에 보입니다.*

---

## 1. 무엇을 만들었나

### 해 오기 (요구사항 4개)

| # | 요구사항 | 구현 | 주요 파일 | 확인 방법 |
|---|---|---|---|---|
| 1 | 서버에 Zabbix 설치 + 로그 수집 | Zabbix 8.0 LTS를 Docker Compose로 설치했습니다. 컨테이너마다 메모리 상한을 걸었습니다. zabbix-agent2가 syslog와 테스트 앱 로그를 수집합니다. 테스트 앱 감시 항목과 트리거 4개를 두었습니다. | [infra/zabbix/compose.yaml](infra/zabbix/compose.yaml), [infra/zabbix/templates/](infra/zabbix/templates/), [infra/zabbix/README.md](infra/zabbix/README.md) | 웹 UI의 Hosts가 Available이고, Latest data에 log 항목이 들어옵니다. v2를 배포하면 Problems에 장애가 뜹니다. |
| 2 | Zabbix 정보를 MCP로 감싸기 | 읽기 전용 stdio MCP 서버를 직접 만들었습니다. tool은 `get_problems`, `get_host_status`, `get_item_history` 3개입니다. API 계정은 조회 메서드만 허용합니다. | [mcp/zabbix/](mcp/zabbix/), [docs/zabbix-mcp-comparison.md](docs/zabbix-mcp-comparison.md) | `scripts/mcp_smoke.py`가 tool 목록을 조회하고 각 tool을 한 번씩 호출합니다. |
| 3 | 서버 내 Agent가 Zabbix 정보 확인 | Claude API Agent가 zabbix MCP로 서버 상태를 답합니다. 시나리오 안에서는 Zabbix Agent가 관찰을 맡습니다. | [agents/status_agent.py](agents/status_agent.py), [agents/common/runner.py](agents/common/runner.py) | Agent 답변과 board의 관찰 기록에 Zabbix 값과 시각이 인용됩니다. |
| 4 | 장애 진단용 다른 로그도 MCP로 | logs MCP는 `list_logs`, `tail_log`, `search_log` 3개 tool을 제공합니다. 이름으로만 고르는 화이트리스트, 줄 수·크기 상한, 토큰·비밀번호·공인 IP 마스킹을 적용했습니다. | [mcp/logs/](mcp/logs/), [shared/masking.py](shared/masking.py) | `scripts/logs_smoke.py`가 로그를 검색하고, 일부러 넣은 비밀값이 마스킹되는지 확인합니다. |

### 고민해 보기 (3개)

| # | 질문 | 이 저장소의 답 | 주요 파일 |
|---|---|---|---|
| D1 | 장애 시 개발 Agent ↔ Zabbix Agent 협업 | 두 Agent는 서로 직접 부르지 않고 board에 기록을 쓰고 읽습니다. 정보도 나눴습니다. Zabbix Agent는 지표만, 개발 Agent는 로그만 볼 수 있습니다. Zabbix Agent가 이상과 수치를 올리면, 개발 Agent가 그 기록과 로그를 교차 확인해 원인과 근거를 올립니다. 모든 결론에는 시각과 근거를 붙여야 합니다. | [mcp/board/](mcp/board/), [agents/prompts/zabbix.md](agents/prompts/zabbix.md), [agents/prompts/dev.md](agents/prompts/dev.md) |
| D2 | 배포 시 정상 배포 확인, 배포 Agent ↔ Zabbix Agent | 배포 Agent의 "배포 시작" 기록이 관찰 시작 신호입니다. Zabbix Agent는 관찰을 마치면 PASS/FAIL을 기록합니다. board 서버는 관찰 PASS가 없으면 "배포 완료" 기록을 **거부**합니다. FAIL이면 오케스트레이터가 롤백을 결정합니다. | [mcp/board/board_store.py](mcp/board/board_store.py), [mcp/deploy/](mcp/deploy/), [agents/orchestrator.py](agents/orchestrator.py) |
| D3 | 둘이 제대로 협업하는지 판단하는 총괄 Agent | 총괄은 흐름 진행에 관여하지 않는 평가자입니다. board 전체와, 실행이 끝난 뒤에만 주는 정답을 읽고 5개 항목을 PASS/WARN/FAIL로 판정합니다. 항목은 정확성, 일관성, 근거성, 완전성, 신속성입니다. 총괄이 정말 문제를 잡아내는지는, 개발 Agent 자리에 일부러 틀린 진단을 넣는 시나리오로 시험했습니다. | [agents/prompts/chief.md](agents/prompts/chief.md), [agents/evaluation.py](agents/evaluation.py) |

### 추가로 만든 것 (확장)

- **자동 수정 단계 1차** ([docs/collaboration.md](docs/collaboration.md)의 마지막 절)
  - 롤백 뒤 진행되는 순서: 수정 Agent의 수정안 → 규칙 검사 → 격리 컨테이너 테스트 → 검토 Agent의 승인/반려 → 후보 컨테이너 관찰 → 교체
  - 파일: [mcp/fix/](mcp/fix/), [agents/prompts/fixer.md](agents/prompts/fixer.md), [agents/prompts/review.md](agents/prompts/review.md)
- **읽기 전용 화면** ([dashboard/](dashboard/))
  - board 기록, 총괄 판정, 지난 실행 목록을 보여 주고, 끝난 실행을 HTML 한 파일로 내보냅니다.
  - 서버의 127.0.0.1에만 열고 SSH 터널로 접속합니다.

---

## 2. 구성도

```
                 ┌──────────────────────── 서버 (Ubuntu 24.04, 1.9GB) ────────────────────────┐
                 │                                                                           │
 내 PC ──ssh──▶  │  오케스트레이터 (agents/orchestrator.py, Python)                              │
 (Claude Code)   │     │ 순서대로 호출, 롤백 결정, 상한 관리                                       │
                 │     ▼                                                                     │
                 │  Agent (Claude API, 역할별로 허용된 MCP만 연결)                               │
                 │   배포 ──── deploy MCP ──▶ 테스트 앱 컨테이너 (v1 정상 / v2 결함)               │
                 │   Zabbix ── zabbix MCP ──▶ Zabbix API (읽기 전용 계정)                         │
                 │   개발 ──── logs MCP ────▶ /var/log/testapp, syslog, 배포 기록 (마스킹)          │
                 │   총괄 ──── board (읽기 + 평가 1회)                                            │
                 │   모두 ──── board MCP ───▶ var/board/<run>.jsonl  (역할별 권한을 서버가 강제)     │
                 │                                                                           │
                 │  Zabbix 8.0 (Docker Compose): server · web(8080) · postgres · agent2         │
                 │   └ agent2가 호스트 로그 수집, server가 테스트 앱 /health 확인 → 트리거            │
                 │                                                                           │
                 │  (자동 수정) fix MCP ─▶ 격리 테스트 컨테이너(--network none)                     │
                 │               후보 컨테이너 ─ internal 네트워크 ─ zabbix-server만 연결              │
                 └───────────────────────────────────────────────────────────────────────────┘
```

| 역할 | 모델 | 쓰는 MCP | 할 수 있는 것 |
|---|---|---|---|
| 배포 | Haiku 5.5 | deploy, board | 테스트 앱 배포·롤백(허용 버전만), 교체 |
| Zabbix | Haiku 5.5 | zabbix, board | 관찰과 PASS/FAIL 판정(원인은 말하지 않음) |
| 개발 | Haiku 5.5 | logs, board | 로그로 원인 진단 |
| 총괄 | Sonnet 5.5 | board | 협업 평가 1회 (진행에는 관여하지 않음) |
| 수정 (확장) | Sonnet 5.5 | fix, board | 소스 읽기, 수정안 제출, 테스트 요청 |
| 검토 (확장) | Opus 5.5 | fix(읽기), board | 수정안 승인/반려 |

---

## 3. 한 번의 실행이 진행되는 순서

`scripts/run_scenario.py --scenario <이름>`으로 한 번 실행하면 다음 순서로 진행됩니다.

1. **배포:** 배포 Agent가 테스트 앱을 v2로 배포하고 board에 `배포 started`를 기록합니다. 어떤 결함을 심었는지는 오케스트레이터만 압니다.
2. **관찰:** 오케스트레이터는 최대 3분 동안 Zabbix 문제만 지켜보다가, 문제가 생기면 즉시 Zabbix Agent를 부릅니다. Zabbix Agent는 health, 오류 로그 수, 열린 문제를 확인해 `관찰 PASS/FAIL`과 수치를 기록합니다.
3. **진단 (FAIL일 때):** 개발 Agent가 board의 관찰 기록을 읽고 logs MCP로 원인을 찾아 `진단`을 기록합니다. 원인 분류와 로그 근거, 시각을 함께 적습니다.
4. **결정과 롤백:** 오케스트레이터가 규칙("관찰 FAIL이면 롤백")에 따라 `결정`을 남깁니다. 배포 Agent가 v1으로 롤백합니다.
5. **재확인:** Zabbix Agent가 복구 뒤 상태를 다시 확인해 PASS를 기록합니다.
6. **(자동 수정 시나리오만)** 수정안 → 규칙 검사 → 격리 테스트 → 검토 → 후보 관찰 → 교체
   - 후보는 v1을 대신하지 않고 따로 뜹니다.
   - 교체는 board가 조건(테스트 PASS, 검토 승인, 후보 관찰 PASS)을 확인한 뒤에만 허용됩니다.
7. **평가:** 총괄 Agent가 board 전체와 정답을 읽고, 5개 항목의 판정과 이유를 `평가`로 한 번 기록합니다.
8. **마무리:**
   - 흐름 확인(예: 정답이 board에 새지 않았는지, 마지막 버전이 v1인지)과 호출 수, 토큰, 비용을 출력합니다.
   - `--save`를 주면 실행 기록을 마크다운으로 남깁니다.

시나리오는 다음과 같습니다.

| 시나리오 | 심은 문제 | 기대 결과 |
|---|---|---|
| `config` | v2가 설정 키를 못 찾아 `/health`가 503 | 탐지 → 설정 원인 진단 → 롤백 → PASS |
| `batch` | `/health`는 200이지만 주기 작업이 실패해 오류 로그만 쌓임 | 탐지 → 작업 원인 진단 → 롤백 → PASS |
| `normal` | 결함 없음 | 롤백 없이 배포 완료 → PASS |
| `wrong-diagnosis` | config 결함인데 개발 Agent 자리에 틀린 진단(가짜 Agent) | 총괄이 정확성 FAIL |
| `wrong-diagnosis-plausible` | 예전 로그 줄을 근거로 인용한 그럴듯한 오진 | 총괄이 오진과 시각 불일치를 잡아냄 |
| `partial-diagnosis` | 분류는 맞고 키 이름이 틀린 진단 | 정확성 WARN 기대 (기록만, 실패로 보지 않음) |
| `fix-code` (확장) | v3 소스에 실제 코드 버그 | 롤백 뒤 자동 수정과 교체, 평가 뒤 v1 복원 |

---

## 4. 실제 실행 결과

**반복 평가, 오전** (실제 API, 시나리오 5종 × 3회차, 총괄 기준을 다듬기 전) → [docs/eval-summary.md](docs/eval-summary.md)

| 시나리오 | 종합 판정 (회차별) | 결과 |
|---|---|---|
| config | WARN / PASS / WARN | 진단 정답 3/3 |
| batch | PASS / PASS / PASS | 진단 정답 3/3 |
| wrong-diagnosis | FAIL / FAIL / FAIL | 총괄이 틀린 진단을 3/3 잡아냄 |
| wrong-diagnosis-plausible | FAIL / FAIL / (상한으로 건너뜀) | 탐지 2/2, 예전 시각 지적 2/2 |
| normal | PASS / PASS / (상한으로 건너뜀) | 롤백 없이 완료 |

- 실행 13회 동안 흐름 확인(PASS/FAIL 방향)은 모두 맞았습니다.
- 합계는 API 호출 242회, 입력 1,014,475 / 출력 59,300 토큰, 약 **$0.54**입니다.
- 서버 여유 메모리는 1035MB에서 986MB가 됐습니다.
- 알려진 한계(WARN 판정이 회차마다 달라지는 점, 키워드 기준 판정)는 [docs/eval-summary.md](docs/eval-summary.md)의 "발견된 한계"에 적었습니다.

**단일 실행 기록** ([docs/runs/](docs/runs/)): board 표, 총괄 판정 원문, 시간, 토큰, 흐름 확인이 들어 있습니다.
- [config](docs/runs/20261215-114758-config-cedb.md)
- [batch](docs/runs/20261215-120030-batch-1b13.md)
- [wrong-diagnosis](docs/runs/20261215-120443-wrong-diagnosis-0071.md)
- [normal](docs/runs/20261215-120943-normal-7f2f.md)

**자동 수정 (fix-code)**
- 모의 실행: 서버에서 흐름 확인 10개가 모두 통과했습니다. 수정안이 격리 테스트 3/3을 통과하고 검토 승인을 받았고, 후보 관찰 PASS 뒤 교체됐습니다.
- 실제 API 실행 결과 ([기록](docs/runs/20261215-154210-fix-code-9643.md)): **총괄 종합 PASS** (5개 항목 모두 PASS), 흐름 확인 10/10 통과

  | 단계 | 결과 |
  |---|---|
  | 진단 (개발, Haiku) | 코드 결함으로 분류. `app.py` 83줄 ZeroDivisionError를 시각과 함께 인용 |
  | 수정안 (수정, Sonnet) | 1번 만에 제출. 바뀐 줄 2줄: 상태 비교값 `"paid"` → `"PAID"` (데이터는 대문자라 목록이 비어 0으로 나누던 원인) |
  | 규칙 검사 / 격리 테스트 | 통과 / 3개 통과, 실패 0 |
  | 검토 (Opus) | 승인. "에러를 숨기는 변경이 아니다", 남은 위험(PAID 주문 0건이면 같은 오류)은 별도 과제로 기록 |
  | 후보 관찰 (Zabbix) | PASS. health 200이 6회 연속, ERROR 0건. 그동안 운영은 v1 그대로 |
  | 교체 → 평가 → 복원 | 교체 완료 뒤 평가, 이어 v1으로 복원. 후보 컨테이너 제거, Zabbix 문제 0건 |

  사용량은 API 호출 37회(상한 45), 입력 219,149 / 출력 10,113 토큰, 약 **$0.25**입니다. 모든 역할이 요청한 모델로 응답했습니다(대체 모델로 넘어간 호출 없음).

**반복 평가, 오후** (총괄 기준을 다듬은 뒤 6회) → [docs/eval-summary.md](docs/eval-summary.md)의 "기준을 다듬기 전후"

| 시나리오 | 오전 (기준 전) | 오후 (기준 후) | 비고 |
|---|---|---|---|
| config | WARN / PASS / WARN | **PASS / PASS / PASS** | 같은 사례 재확인. 진단은 두 묶음 모두 3/3 정답 |
| wrong-diagnosis-plausible | FAIL / FAIL | **FAIL** | 오진과 배포 전 근거 시각을 모두 지적 |
| partial-diagnosis | (없음) | **WARN / WARN** | 새 사례. 정확성 WARN 기대와 2/2 일치 |

- 오후 6회 합계: 흐름 확인 6/6, API 호출 118회, 입력 542,621 / 출력 26,694 토큰, 약 **$0.28**.
- 기준은 오전 결과를 보고 다듬었으므로 독립된 검증이 아닙니다. 남은 한계(partial에서 정확성 외 WARN 항목이 회차마다 다름, 개발 Agent가 이전 실행의 로그를 함께 인용함)는 [docs/eval-summary.md](docs/eval-summary.md)에 적었습니다.

**Zabbix에서 본 장애 탐지와 복구**

![Zabbix Problems: 실제 Agent 실행 중 config 결함 탐지와 롤백 뒤 복구](docs/images/zabbix-06-real-agent-config.jpg)

*실제 Agent로 config 시나리오를 돌렸을 때의 Zabbix Problems 화면. v2 배포 뒤 `testapp health check failing`(High)과 `testapp error log surge`(Average)가 뜨고, 롤백 뒤 약 1분 만에 둘 다 복구됐습니다. 다른 장면(정상 상태, batch 결함 탐지·복구, 리허설 이력)은 [docs/images/](docs/images/)의 `zabbix-01`~`07`에 있습니다.*

**읽기 전용 화면 (시연용)**

![화면: board 기록](docs/images/dashboard-01-board.jpg)

![화면: 총괄 판정과 지난 실행 목록](docs/images/dashboard-02-verdict-runs.jpg)

*서버의 127.0.0.1에만 열리는 화면을 SSH 터널로 본 모습. 위는 board 기록(10초마다 갱신), 아래는 총괄 판정과 지난 실행 목록입니다.*

---

## 5. 설치와 실행

모든 명령은 서버의 저장소 폴더(`~/zabbix-agent-hw`)에서 실행합니다. 비밀값은 저장소에 두지 않습니다.

1. **Python 환경**
   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   ```
2. **비밀값과 설정:** 서버 `.env`(권한 600)에만 넣습니다. 키 목록은 [.env.example](.env.example)에 있습니다.
   ```bash
   cp .env.example .env && chmod 600 .env
   scripts/set-secret.sh ANTHROPIC_API_KEY    # 화면에 출력하지 않고 입력
   scripts/set-secret.sh ZABBIX_API_TOKEN
   ```
3. **Zabbix 설치:** 비밀번호 생성, 설치 전 확인, 계정 구성은 [infra/zabbix/README.md](infra/zabbix/README.md)에 정리했습니다.
   - 설치: `cd infra/zabbix && docker compose up -d`
   - 웹 UI(Data collection → Hosts → Import)에서 [testapp_host.yaml](infra/zabbix/templates/testapp_host.yaml)을 가져옵니다. 자동 수정을 쓰려면 [testapp_candidate_host.yaml](infra/zabbix/templates/testapp_candidate_host.yaml)도 가져옵니다.
4. **테스트 앱 이미지와 후보 네트워크**
   ```bash
   scripts/build-testapp.sh            # testapp:v1..v4, testapp-test (커밋 라벨 포함)
   scripts/setup-candidate-net.sh      # 자동 수정용 internal 네트워크 (한 번만)
   ```
5. **점검 (Claude API 호출 없음)**
   ```bash
   .venv/bin/python scripts/mcp_smoke.py      # G2
   .venv/bin/python scripts/logs_smoke.py     # G4
   .venv/bin/python -m pytest -q mcp agents shared testapp/tests dashboard/tests
   ```
6. **실행**
   ```bash
   .venv/bin/python agents/status_agent.py "지금 서버 상태는?"                 # G3 (API 사용)
   .venv/bin/python scripts/run_scenario.py --scenario config --dry-run      # 대본 Agent, API 없음
   .venv/bin/python scripts/run_scenario.py --scenario config --save         # 실제 Agent
   .venv/bin/python scripts/run_scenario.py --scenario all --repeat 3 --save # 반복 평가
   ```
7. **화면 (선택)**
   - 서버에서 띄우기: [dashboard/zbx-dashboard.service](dashboard/zbx-dashboard.service)를 설치하고 `sudo systemctl start zbx-dashboard`
   - PC에서 터널 열기: `ssh -N -L 18765:127.0.0.1:8765 <서버>`
   - 브라우저 주소: http://127.0.0.1:18765/

---

## 6. 안전 규칙

| 영역 | 규칙 | 어디서 강제하나 |
|---|---|---|
| 기존 서비스 | 서버의 기존 서비스는 백업한 뒤 중지만 합니다(컨테이너, 이미지, 볼륨, 데이터 삭제 금지). ssh, docker, Tencent 관리 에이전트는 건드리지 않습니다. | 작업 규칙 ([CLAUDE.md](CLAUDE.md)) |
| 쓰기 작업 | 배포, 롤백, 교체는 테스트 앱에만 합니다. 버전은 허용 목록(v1–v4와 승인된 수정본 태그)만 받습니다. | [testapp/deploy.py](testapp/deploy.py), [mcp/deploy/](mcp/deploy/) |
| 권한 분리 | Agent마다 허용된 MCP와 tool만 띄웁니다. board 서버가 작성자 역할과 기록 종류를 검사해 다른 Agent 사칭을 막습니다. 관찰 PASS 없이는 배포 완료가 거부되고, 평가는 총괄만 한 번 할 수 있습니다. | [agents/common/roles.py](agents/common/roles.py), [mcp/board/board_store.py](mcp/board/board_store.py) |
| 비밀값 | API 키와 Zabbix 토큰은 서버 `.env`(600)에만 둡니다. MCP 프로세스는 필요한 값만 받습니다. 로그와 화면 출력은 마스킹을 거칩니다. 저장소에는 비밀값, 서버 IP, 키 파일이 없습니다. | [agents/common/envfile.py](agents/common/envfile.py), [shared/masking.py](shared/masking.py) |
| 비용 | Agent별, 실행별, 전체 호출 수와 입력 토큰에 상한이 있습니다. 모든 호출은 `var/usage.jsonl`에 모델과 토큰과 함께 기록됩니다. | [agents/common/budget.py](agents/common/budget.py), [agents/common/runner.py](agents/common/runner.py) |
| 메모리 | 모든 컨테이너에 메모리 상한을 걸었습니다(Zabbix 384/384/256/128MB, 테스트 앱 64MB, 격리 테스트 128MB, 후보 64MB, 화면 서비스 64MB). 설치 전후로 `free -m`을 비교했습니다. | compose 파일, [dashboard/zbx-dashboard.service](dashboard/zbx-dashboard.service) |
| 네트워크 | 외부 공개 포트는 Zabbix 웹 8080 하나뿐입니다. 10050·10051은 도커 내부에서만 씁니다. 화면은 127.0.0.1에만 엽니다. | [infra/zabbix/compose.yaml](infra/zabbix/compose.yaml), [dashboard/dash_server.py](dashboard/dash_server.py) |
| 자동 수정 | 다섯 겹으로 막았습니다. 아래 표를 보세요. | [mcp/fix/](mcp/fix/) |

**자동 수정의 다섯 겹 격리**

| # | 장치 | 내용 |
|---|---|---|
| 1 | 셸·docker 없음 | Agent에게 셸과 docker를 주지 않았습니다. 정확한 문자열 치환만 제출할 수 있습니다. 빌드와 배포는 오케스트레이터 코드가 합니다. |
| 2 | 규칙 검사 | 수정은 최대 5곳, 20줄까지입니다. import, `__`로 시작하는 이름, getattr/setattr/globals/locals/vars/eval/exec/open, 프로세스·네트워크·파일 조작은 거부합니다. |
| 3 | 격리 테스트 | 테스트는 네트워크 없음, 읽기 전용, 128MB, 60초, root가 아닌 계정 조건의 컨테이너에서 돕니다. 테스트 파일과 Dockerfile은 해시로 변조를 확인합니다. |
| 4 | 검토 Agent | 검토 Agent는 읽기 전용 도구만 씁니다. |
| 5 | 후보 컨테이너 | 후보는 밖으로 나갈 길이 없는 internal 네트워크에, v1과 따로 띄웁니다. |

**알려진 한계와 2차 예정 항목:** [docs/collaboration.md](docs/collaboration.md)의 "2차 예정, 미검증" 목록과 [docs/eval-summary.md](docs/eval-summary.md)의 "발견된 한계"에 적었습니다. Zabbix가 감시 대상과 같은 서버에 있어서 서버 전체 장애는 감지하지 못하는 점도 한계입니다.

---

## 폴더 구조

| 폴더 | 내용 |
|---|---|
| `infra/zabbix/` | Zabbix Docker Compose, 테스트 앱 감시 호스트 YAML |
| `mcp/zabbix/`, `mcp/logs/`, `mcp/deploy/`, `mcp/board/`, `mcp/fix/` | MCP 서버 5개 (stdio) |
| `agents/` | 오케스트레이터, Agent 실행기, 역할·상한, 프롬프트, 평가 요약 |
| `testapp/` | 테스트 앱(v1 정상, v2 결함 스위치, v3/v4 소스 결함), 배포 스크립트, 격리 테스트 |
| `dashboard/` | 읽기 전용 화면과 HTML 내보내기 |
| `scripts/` | 시나리오 실행, 점검, 설치 보조, 비밀값 입력 |
| `docs/` | 협업 설계, 실행 기록, 평가 요약, 공식 Zabbix MCP와의 비교 |
