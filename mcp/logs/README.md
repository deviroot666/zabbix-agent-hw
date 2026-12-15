# logs MCP (G4)

stdio MCP server, read-only. It reads files only and never uses the docker socket.

| tool | input | output |
|---|---|---|
| `list_logs` | none | allowed logs, with file size, modified time, rotated file, readable |
| `tail_log` | `name`, `lines` (default 50, max 500) | the last lines |
| `search_log` | `name`, `query` (plain text, 1..100 chars, case-insensitive), `level` (ERROR/WARNING/WARN/INFO/CRITICAL), `max_matches` (default 50, max 200, most recent kept), `include_rotated` | matching lines with the file name |

## Allowed logs (fixed in `logfiles.py`, chosen by name, never by path)

| name | file | note |
|---|---|---|
| `syslog` | `/var/log/syslog`, `.1` | server time is +08:00 |
| `testapp` | `/var/log/testapp/app.log`, `.1` | +09:00 |
| `deploy` | `<repo>/var/deploy_history.jsonl` | lets an agent line up deploy times with error start times |

`auth.log` and the other files are not on the list.

## Limits

- The path must be canonical (realpath equals the listed path), and links are refused.
- Only the last 2 MB of a file is scanned.
- Each line is cut at 2,000 characters.
- An answer is at most 64 KB; the oldest lines are dropped first and `truncated` is set.
- No regex input, so no regex can blow up the search time.
- Masking (`shared/masking.py`, shared with the zabbix MCP) covers:
  - password, token, secret and api_key values
  - Bearer tokens, `sk-ant-` keys, JWTs, AWS access keys
  - private key blocks and credentials inside URLs
  - public IPv4 addresses (private, loopback and link-local addresses are kept)

## Permissions

The server runs as the agent's user (ubuntu). It needs that user in the `adm` group, because:
- `/var/log/syslog` is `root:adm 640`
- `/var/log/testapp` is `10001:adm 2750`, and its files are 640

## Check

```
.venv/bin/python -m pytest -q mcp/logs/tests shared/tests
.venv/bin/python scripts/logs_smoke.py --expect-match "batch failed" --expect-masked demo123
```
