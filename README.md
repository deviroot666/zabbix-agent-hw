# zabbix-agent-hw

Zabbix + MCP·Agent 협업 설계 숙제. 설계는 [SPEC.md](SPEC.md), 작업 규칙은 [CLAUDE.md](CLAUDE.md) 참고.

## 폴더 구조
- `infra/zabbix/` — Zabbix 서버·웹·DB·agent2 Docker Compose 설정과 로그 수집 설정 (G1)
- `mcp/zabbix/` — Zabbix API를 읽기 전용으로 감싼 MCP 서버: get_problems, get_host_status, get_item_history (G2)
- `mcp/logs/` — 화이트리스트 경로·컨테이너 로그 검색 MCP 서버, 민감정보 마스킹 (G4)
- `mcp/deploy/` — 테스트 앱 전용 배포·롤백 MCP 서버
- `mcp/board/` — Agent 간 공유 기록판 MCP 서버: post_event, get_events, write_verdict
- `testapp/` — 시나리오용 테스트 HTTP 앱 (/health 제공, v1 정상·v2 결함)
- `scripts/` — 서버 백업·중지, 설치, 점검용 보조 스크립트
- `docs/` — 협업 설계, 시연 기록, 한계 등 문서
- `agents/` — 서버에서 도는 Python 오케스트레이터와 배포·Zabbix·개발·총괄 Agent(Claude API)
