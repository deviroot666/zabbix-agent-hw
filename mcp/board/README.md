# board MCP

The shared board (SPEC 6). Each scenario run has one file, `var/board/<run_id>.jsonl` (mode 600).
The agent runner starts the server with `BOARD_ROLE` and `BOARD_RUN_ID` set, so an agent cannot choose its role or its board file.

Record fields: `id, ts, author, kind, content, evidence[], result`. A verdict record also has `criteria`.

| tool | who | notes |
|---|---|---|
| `post_event(kind, content, evidence, result)` | deploy agent (`배포`), zabbix agent (`관찰`), dev agent (`진단`) | The author is the role. Each role may post only its own kind. `result`: 배포 started/completed/rolled_back/failed, 관찰 PASS/FAIL |
| `get_events(since_id, kind, author, limit)` | everyone | Time order. Default 50 records, max 200 |
| `write_verdict(verdict, criteria, summary)` | **chief only**, once per run | All five criteria, each with a verdict and a reason. The overall verdict must equal the worst criterion |

The server enforces these rules:
- No impersonation: the author is always the role.
- The chief cannot post events.
- A deploy `completed` record is refused unless there is an observation `PASS` after the latest `started` record (SPEC D2).
- `결정` (decision) records are written by the orchestrator in code, not through MCP.
- `content` is cut at 2,000 characters. `evidence` holds at most 10 items of 500 characters each.
- Everything is masked with `shared/masking.py`.
