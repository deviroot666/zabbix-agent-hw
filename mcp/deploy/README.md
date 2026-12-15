# deploy MCP

A stdio MCP server, started only for the deploy agent. It holds the project's only write tools, and they act only on the test app.

| tool | input | output |
|---|---|---|
| `current_version` | none | `{version, status, last_action}` |
| `deploy` | `version` ("v1" or "v2" only) | the deploy record `{ts, action, from, to, result, health_status}` |
| `rollback` | none | the record for going back to the previous successfully started version |

- It wraps `testapp/deploy.py`.
  - The target is fixed: the compose project `testapp`.
  - Commands run without a shell.
  - Each call appends one line to `var/deploy_history.jsonl`.
- No tool takes a v2 fault argument. The fault comes from `var/testapp_fault`, which only the orchestrator writes.
- `result: started` means only that the container is running. Zabbix decides whether the release is healthy (SPEC D2).
