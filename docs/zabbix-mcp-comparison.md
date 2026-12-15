# Zabbix 8.0 공식 MCP 서버 vs 이 저장소의 mcp/zabbix

확인일 2026-12-15. 출처: Zabbix 8.0 문서
- https://www.zabbix.com/documentation/8.0/en/manual/concepts/mcp_server
- https://www.zabbix.com/documentation/8.0/en/manual/concepts/mcp_server/tools

| 항목 | 공식 `zabbix_mcp_server` (8.0) | 이 저장소 `mcp/zabbix` |
|---|---|---|
| 형태 | 별도 프로세스·패키지(`zabbix-mcp-server`), 설정 파일 `/etc/zabbix/zabbix_mcp_server.conf`. 문서에 도커 이미지 언급 없음 | Python 스크립트 하나, Agent가 필요할 때 자식 프로세스로 실행 |
| 전송 방식 | Streamable HTTP (`https://<host>:<ListenPort>/mcp`), 상시 실행 서비스 | stdio (SPEC 7절), 열리는 포트 없음 |
| 인증 | 클라이언트가 Zabbix API 토큰을 Bearer로 보내면 그대로 전달 | 서버 `.env`의 읽기 전용 사용자(mcp-reader) 토큰. Agent의 Claude API 키는 MCP 프로세스에 넘기지 않음 |
| tool 수 | 읽기 12개 + 쓰기 10개 (문제 확인·닫기·심각도 변경·억제, 유지보수 생성·수정·삭제) | 읽기 3개 (`get_problems`, `get_host_status`, `get_item_history`) |
| 쓰기 | 지원. elicitation 지원 클라이언트에서 사용자 승인 필요. 미지원 클라이언트는 바로 적용되므로 제한 권장 | 없음. 코드와 Zabbix 역할 Allow list 양쪽에서 조회 메서드만 허용 |
| 민감 데이터 | `item_get`, `history_get` 등은 기본 거부(허용 규칙으로 켬) | history 값에서 비밀번호·토큰 패턴 마스킹, 값 길이·개수 상한 |
| 이력 조회 범위 | `history_get` 최대 7일 | 최대 24시간, 기본 60분, 최대 500건 |
| 요청 제한 | 문서상 rate limiting 없음 | 요청별 타임아웃(3s 연결/10s 전체), 응답 2MB 상한. Agent 쪽에서 호출 횟수 상한 |
| 출력 형태 | Zabbix API 객체 위주 + 리소스 URI(`zabbix://host/<id>` 등) | Agent가 읽기 쉽게 요약한 JSON (심각도 이름, ISO 시각, 가용성 문자열) |

## 직접 만든 이유
- 숙제 요구사항(MCP로 감싸기)과 SPEC의 stdio·읽기 전용 설계를 그대로 구현하기 위해
- 공식 서버는 별도 패키지·상시 HTTP 서비스가 필요하고 쓰기 도구가 포함되어, 메모리 1.9GB 서버와 "Agent는 읽기만" 규칙에 맞추려면 추가 설정이 필요함
- 공식 서버를 쓸 경우: `DenyToolRegexp`로 쓰기 도구를 막고, 같은 읽기 전용 토큰을 쓰는 구성이 대안
