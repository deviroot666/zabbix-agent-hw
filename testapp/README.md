# Test app (SPEC 13)

A small HTTP server that uses only the Python standard library. It is the only target of
write actions (deploy and rollback).

| | |
|---|---|
| Images | `testapp:v1` (normal) and `testapp:v2` (faulty), built from one Dockerfile: `scripts/build-testapp.sh` |
| Container | `testapp`. Memory limit 64m, read-only root, uid 10001 |
| Network | `apps` only, with no published port. zabbix-server joins `apps` to call `/health` |
| Endpoints | `/health` and `/api/orders` on port 8000 |
| Log | `/var/log/testapp/app.log` on the host. Format: `<time +09:00> <LEVEL> <component> <message>`. Rotation 5 MB × 3 |
| Batch job | Runs every 10 s and logs `batch ok ...` or `batch failed ...` |

## v2 faults

Only the orchestrator chooses the fault, by writing `var/testapp_fault`. The fault is never logged or recorded in the deploy history.

| `var/testapp_fault` | Symptom | Zabbix |
|---|---|---|
| `config` (default) | Looks fine for 60 s. Then `/health` and `/api/orders` return 503, and every request logs `ERROR ... config missing ORDERS_BACKEND_URL` | health failing (High) and error log surge (Average) |
| `batch` | `/health` stays 200. Every batch run logs `ERROR ... batch failed ... KeyError: 'qty'` | error log surge (Average) only |
| `none` | no fault: v2 behaves like a good release (normal-deploy scenario) | none |

## Deploy

```
scripts/testapp-deploy current
scripts/testapp-deploy deploy v1|v2      # only v1 and v2 are accepted
scripts/testapp-deploy rollback          # back to the previous successful version (v1 if none recorded)
scripts/testapp-deploy history
```

- Each deploy or rollback appends one line to `var/deploy_history.jsonl`.
- The line has the fields `ts, action, from, to, result, health_status`.
- The logs MCP can read this file under the name `deploy`.
- The script records only that the container started. Zabbix decides whether the release is healthy.
