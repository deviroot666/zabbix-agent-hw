# SPEC: Zabbix + MCP·Agent 협업 설계

작성일 2026-12-14 / 마감 2026-12-18(금) / 상태: v0.5 (G1~G4 완료, Agent별 MCP 분리, 시나리오 4종, board 규칙 확정)
표기: [가정] = 사용자가 확정하지 않은 값. 구현 중 바꿀 수 있음.

## 1. 배경
숙제 원문 "Zabbix + MCP·Agent 협업 설계".
- 해 오기: (1) 발급받은 서버에 Zabbix 설치 + 로그 수집 (2) Zabbix 정보를 MCP로 감싸기 (3) 서버 내 Agent가 Zabbix 정보 확인 (4) 장애 진단용 다른 로그도 MCP로 접근 가능하게
- 고민해 보기: (D1) 장애 시 개발 Agent ↔ Zabbix Agent 협업 (D2) 배포 시 정상 배포 확인, 배포 Agent ↔ Zabbix Agent 협업 (D3) 둘이 제대로 협업하는지 판단하는 총괄 Agent 설계

## 2. 문제
장애·배포 때 모니터링과 로그 확인을 사람이 직접 한다. Agent 여러 개가 이를 나눠 맡으려면 (a) 정보에 접근하는 통로(MCP), (b) 협업 규칙, (c) 협업이 제대로 됐는지 평가하는 주체가 필요하다.

## 3. 목표
| ID | 목표 | 검증 방법 |
|---|---|---|
| G1 | 서버에 Zabbix 설치, 로그 수집 | 웹 UI 로그인, Hosts에서 Available, Latest data에 log 항목 최신값 |
| G1-b | Zabbix가 테스트 앱 장애를 탐지 | `/health` 감시 항목, 에러 로그 감시 항목, trigger(장애 판정 규칙) 설정. v2 배포 시 Problems에 장애 표시 |
| G2 | Zabbix 정보를 MCP(zabbix)로 제공 | tool 목록 조회 + 각 tool 1회 호출 성공 |
| G3 | 서버 내 Agent가 zabbix MCP로 상태 확인 | Agent 실행 결과에 Zabbix 데이터 인용 |
| G4 | 로그를 MCP(logs)로 제공 | tool 호출로 로그 검색 성공, 민감정보 마스킹 확인 |
| D1~D3 | 협업 설계(6절) | 시나리오 1회 end-to-end 시연 |

## 4. 환경 (확정)
- 서버 1대: Ubuntu 24.04, 2코어, RAM 약 1.9GB, swap 1.9GB, Docker·compose 설치됨
- 기존 서비스(ProjectHub, paap-hub 등)는 백업 후 중지(삭제 안 함). ssh, docker, tailscaled, Tencent 관리 에이전트는 유지
- 내 PC는 Claude Code로 서버에 접속하는 조종용. Tailscale은 쓰지 않음
- 외부 공개 포트는 Zabbix 웹 UI(8080) 하나만. 10050·10051은 도커 내부 네트워크에서만 사용
- 8080은 평가 직전까지 127.0.0.1에만 열어 두고 SSH 터널로 접속한다. 평가 때 외부에 열고, 끝나면 닫는다
- 확정된 구성: Zabbix 8.0.0 LTS(Docker Compose), PostgreSQL 18, 메모리 상한 postgres 384m / server 384m / web 256m / agent2 128m
- 계정: Admin(본인), viewer(시연용 읽기 전용), mcp-reader(API 전용, 역할 API read-only: 조회 메서드 5개만 허용)
- 진행 상태(12/15): G1, G2, G3 완료
- 웹 UI 접속 대상: 본인, 멘토, 강사. 본인은 Admin(비밀번호 변경), 멘토·강사는 읽기 전용 계정. Lighthouse 방화벽에서 허용 IP를 제한할 수 있으면 제한하고, 평가가 끝나면 8080을 닫는다

## 5. 시나리오: 나쁜 배포 → 탐지 → 진단 → 협업 평가 → 롤백
1. 배포 Agent가 테스트 앱 v2(일부러 결함 포함)를 배포하고 board에 "배포 시작(버전, 시각)"을 기록
2. 오케스트레이터가 최대 3분 동안 Zabbix 문제 발생 여부만 지켜보다가(문제가 생기면 즉시 종료) Zabbix Agent를 부른다. Zabbix Agent가 헬스, 에러 로그 수를 확인해 PASS/FAIL과 수치를 board에 기록. 판정은 Agent가 한다
3. FAIL이면 오케스트레이터(Python 코드)가 개발 Agent를 호출
4. 개발 Agent가 logs·zabbix MCP로 원인을 진단해 근거와 함께 board에 기록
5. 오케스트레이터가 규칙에 따라 롤백 결정(관찰 FAIL이면 롤백), 배포 Agent가 v1로 복구
6. Zabbix Agent가 복구 후 정상 여부를 재확인
7. 총괄 Agent가 board 기록 전체를 읽고 협업을 평가(6절 D3)해 최종 보고

### 역할
| Agent | 책임 | 사용 MCP | 권한 |
|---|---|---|---|
| 배포 | 테스트 앱 배포·롤백 실행 | deploy, board | 쓰기(오케스트레이터 규칙에 따라 롤백) |
| Zabbix | 상태 관찰, 정상/이상 판정 (원인은 말하지 않음) | zabbix, board | 읽기 |
| 개발 | board의 관찰 기록과 로그로 원인 진단 | logs, board | 읽기 |
| 총괄 | 협업 평가만 (흐름 진행과 롤백 결정은 하지 않음) | board(읽기), 평가 기록 | 평가 |

## 6. 협업 설계 (고민 3개에 대한 답)
공통 구조: 하위 Agent는 서로 직접 부르지 않고 board(공유 기록판)에 사건·근거·결론을 쓰고 읽는다. 흐름 진행은 코드(오케스트레이터)가 맡고, 총괄 Agent는 진행에 관여하지 않는 평가자다. 이유: 자기가 중계한 협업을 자기가 채점하면 평가가 객관적이지 않다.
구현: 서버에서 도는 Python 오케스트레이터가 시나리오 순서대로 각 Agent를 호출한다. 각 Agent는 Claude API를 쓰는 LLM 루프이며, 역할별로 허용된 MCP 서버에만 연결한다(권한 분리는 코드에서 강제).
정보를 나눈 이유: Zabbix Agent는 지표만, 개발 Agent는 로그만 볼 수 있다. 한 Agent가 혼자서는 결론을 낼 수 없어서 서로의 board 기록을 읽어야 하고, 그래야 총괄이 평가할 협업이 실제로 생긴다. 접근 제한은 코드로 강제한다(Agent 실행기가 허용된 MCP만 띄우고, board 서버가 역할별 기록 종류를 검사).
board 기록 형식: `id, 시각, 작성자, 종류(배포/관찰/진단/결정/평가), 내용, 근거(로그 줄·지표 값), 결과(선택: PASS/FAIL, started/completed/rolled_back)`
board 규칙: 작성자는 역할로 고정(다른 Agent 사칭 불가). 관찰 PASS 기록이 없으면 "배포 완료" 기록을 거부한다. 평가 기록은 총괄만, 실행당 1회. 롤백 결정은 오케스트레이터가 '결정'으로 남긴다

- **D1 장애 시:** Zabbix Agent가 이상 사건과 증거를 board에 게시 → 개발 Agent가 이를 읽고 logs로 교차 확인해 가설과 결론을 게시. 규칙: 모든 결론에 시각과 로그·지표 근거를 붙인다.
- **D2 배포 시:** 배포 Agent의 "배포 시작" 기록이 Zabbix Agent의 관찰 시작 신호. Zabbix Agent는 관찰 시간 종료 시 PASS/FAIL과 수치를 기록. 배포 Agent는 PASS 확인 전에는 "배포 완료"로 처리하지 않는다.
- **D3 총괄의 협업 평가:** 평가 항목은 아래와 같고 판정은 PASS / WARN / FAIL이다.
  - 정확성: 진단이 실제로 심은 결함과 일치하는가 (정답은 오케스트레이터만 알고, Agent에게는 숨긴다)
  - 일관성: 개발 Agent 진단과 Zabbix Agent 관찰이 서로 모순되지 않는가
  - 근거성: 결론마다 로그·지표 근거가 있는가
  - 완전성: 필수 기록(배포 시작, 관찰 결과, 진단)이 빠지지 않았는가
  - 신속성: 각 Agent의 응답 시간이 2분 이내인가 (설계상 기다리는 관찰 시간은 제외)
  - 평가 결과는 board에 기록하고 시연·발표의 근거로 쓴다

## 7. MCP 서버 (4개, stdio 방식)
| MCP | tool | 비고 |
|---|---|---|
| zabbix | `get_problems`, `get_host_status`, `get_item_history` | Zabbix API 읽기 전용 사용자 토큰 |
| logs | `list_logs`, `tail_log`, `search_log` | 파일만 읽음(docker 소켓 미사용). 이름으로만 지정하는 화이트리스트(syslog, testapp, deploy 기록), 줄 수·크기 상한, 토큰·비밀번호·공인 IP 마스킹 |
| deploy | `current_version`, `deploy(version)`, `rollback()` | 테스트 앱만 대상, 허용 버전(v1·v2)만 실행 |
| board | `post_event`, `get_events`, `write_verdict` | 공유 기록판. 실행마다 JSONL 파일 하나. 역할별 권한을 서버가 강제 |

## 8. 범위 밖
- 실제 서비스(ProjectHub 등) 배포·장애 주입
- 자동 트리거(Zabbix 웹훅 → 자동 실행), 알림 연동
- 서버 장애 시 Zabbix 자체 생존(같은 서버에 설치하므로 한계로 명시)
- HTTPS·도메인 적용

## 9. 기술 스택 [가정]
Zabbix 최신 LTS(Docker Compose), zabbix-agent2, Python(Agent 오케스트레이터, MCP 서버 모두 MCP Python SDK), Claude API(총괄은 상위 모델, 나머지는 작은 모델 — 단가는 공식 문서로 확인), 테스트 앱은 작은 HTTP 서버 컨테이너(`/health` 제공, v1 정상·v2 결함). 개발 중 조종은 내 PC의 Claude Code.

## 10. 일정 [가정]
| 요일 | 작업 |
|---|---|
| 월 | 기존 서비스 백업·중지, Zabbix 설치, agent2 로그 수집(G1) |
| 화 | zabbix MCP, 서버 내 Agent 연결(G2, G3) |
| 수 | logs MCP(G4), 테스트 앱 v1·v2, deploy MCP |
| 목 | board MCP, Agent 4개(Python + API) 루프, 시나리오 리허설 |
| 금 | SPEC 확정, 데모 준비 |

시간이 모자라면 board와 자동 롤백부터 줄인다. 필수 항목은 G1~G4, D1~D3.

## 11. 리스크
| 리스크 | 대응 |
|---|---|
| 서버 메모리(1.9GB) 부족 | 컨테이너별 메모리 상한, 설치 전후 `free -m` 비교, 기존 서비스 중지 |
| 웹 UI(8080) 공개 | 기본 계정 즉시 변경, 멘토·강사는 읽기 전용 계정, 허용 IP 제한, 평가 후 포트 닫기, HTTP 평문 한계 인지 |
| agent2 컨테이너가 호스트 로그를 못 봄 | 호스트 `/var/log`와 테스트 앱 로그를 읽기 전용으로 마운트 |
| deploy 쓰기 권한 | 테스트 앱 한정, 허용 버전만, 오케스트레이터 규칙으로만 실행 |
| 로그의 민감정보 | logs MCP에서 마스킹, 경로 화이트리스트 |
| Zabbix가 자기 서버를 감시 | 시나리오는 테스트 앱 컨테이너만 망가뜨림. 한계로 문서에 명시 |
| 마감(금) 일정 | 10절 우선순위 적용. Agent 루프가 목요일까지 안 되면 Claude Code로 수동 시연 |
| API 비용 폭주(무한 루프) | Agent당 호출 횟수 상한, 실행마다 토큰·비용 로그, Console 지출 한도 확인 |
| API 키 유출 | 이 프로젝트 전용 키, 서버 `.env`(권한 600)에만 보관, git·채팅 금지 |

## 12. 미확정 항목
- 역할별 모델과 1회 시연 비용(첫 실행 후 측정)
- 고민 1·2의 "Zabbix Agent" 해석: 현재는 Zabbix 정보를 MCP로 다루는 LLM Agent로 해석. zabbix-agent2(수집 프로그램)를 뜻한다면 협업 설계를 다시 정리
- 협업 평가 임계값(관찰 시간 3분, 단계당 2분)은 시연하며 조정

## 13. 테스트 앱과 탐지 구성 (v0.4 확정)
- 테스트 앱: 작은 HTTP 서버 컨테이너(메모리 상한 64m, 포트는 외부에 열지 않음). 로그는 서버의 `/var/log/testapp/app.log`에 남겨 agent2와 logs MCP가 함께 읽는다
- v2 결함 2종: (1) 설정 누락으로 `/health`가 503을 반환하고 에러 로그가 남음 (2) `/health`는 200이지만 주기 작업이 실패해 에러 로그만 쌓임. 어떤 결함을 심었는지는 오케스트레이터만 안다
- 시나리오 4종: config 결함, batch 결함, 결함 없는 정상 배포(v2가 PASS로 끝나고 롤백하지 않음), 그리고 평가 검증용(개발 Agent 자리에 일부러 틀린 진단을 넣어 총괄이 FAIL을 주는지 확인)
- 리허설 실측(12/15): 탐지까지 61~128초, 롤백 후 해소까지 19~105초. 관찰 시간 3분은 유지
- 모델: 배포·Zabbix·개발 Agent는 claude-haiku-5-5, 총괄은 claude-sonnet-5-5. Agent별 호출 상한과 시나리오 전체 상한(30회)을 둔다
- Zabbix 감시: 별도 호스트 `testapp`(호스트 그룹 Zabbix servers). health 상태 코드, 에러 로그 줄과 개수, 시작 횟수 항목과 trigger 4개. 설정은 가져오기용 YAML로 저장소에 둔다
- 네트워크: 도커 네트워크 `apps`에 testapp과 zabbix-server만 연결한다(testapp은 DB에 닿지 않음)
- 배포: 허용 버전(v1, v2)만 받는 스크립트. 배포·롤백마다 기록 파일에 한 줄을 남긴다

## 14. 공식 MCP와의 관계
Zabbix 8.0에는 공식 MCP 서버(HTTP 방식, 읽기·쓰기 도구 포함)가 있다. 이 숙제는 직접 감싸 보는 것이 목적이므로 stdio 방식의 읽기 전용 tool 3개를 직접 만들었다. 차이는 `docs/zabbix-mcp-comparison.md`에 정리한다.
