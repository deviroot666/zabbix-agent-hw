# mcp/zabbix

Zabbix 정보를 읽기 전용으로 제공하는 MCP 서버 (G2). MCP 공식 Python SDK 2.x(MCPServer), stdio 방식.

## 실행
MCP 클라이언트(Agent, `scripts/mcp_smoke.py`)가 자식 프로세스로 띄운다.
```bash
.venv/bin/python mcp/zabbix/server.py      # 환경변수 ZABBIX_URL, ZABBIX_API_TOKEN 필요
.venv/bin/python -m pytest mcp/zabbix/tests -q
.venv/bin/python scripts/mcp_smoke.py       # tool 목록 + 각 1회 호출
.venv/bin/python scripts/check_api_denied.py  # 허용 목록 밖 조회 메서드 거부 확인
```

## 안전장치
- Zabbix 역할 `API read-only`: API Allow list = `problem.get, trigger.get, host.get, item.get, history.get`
- 코드에서도 같은 다섯 메서드만 호출 (`zabbix_api.ALLOWED_METHODS`)
- 요청 타임아웃: 연결 3초, 전체 10초(`ZABBIX_TIMEOUT_S`). 응답 2MB 상한
- 반환 값의 `password=`, `token=`, `Bearer ...`, `sk-ant-...` 마스킹, 값 하나 1000자 상한
- 오류 메시지에 토큰을 넣지 않음

## Tools
| tool | 입력 | 출력(JSON) |
|---|---|---|
| `get_problems` | `severity_min` 0~5 (기본 0), `host` (선택), `limit` 기본 20·최대 100 | `{count, limit, problems:[{eventid, name, severity, since, host, acknowledged}]}` |
| `get_host_status` | `host` (기본 `Zabbix server`) | `{host, monitored, in_maintenance, agent_passive, agent_active, interfaces:[{type, address, port, available, error}], open_problems}` |
| `get_item_history` | `host`, `key`(정확한 키 또는 유일한 일부), `time_from`/`time_till` ISO8601 (기본 최근 60분, 최대 24시간), `limit` 기본 50·최대 500 | `{item:{itemid, name, key, value_type, units}, from, till, count, limit, truncated, values:[{clock, value}]}` |

시각은 `DISPLAY_TZ`(기본 Asia/Seoul) 기준 ISO8601. 잘못된 입력·권한 없음·타임아웃은 MCP tool 오류(`is_error`)로 돌려준다.
