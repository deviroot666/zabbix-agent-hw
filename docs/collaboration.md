# Agent collaboration design (D1–D3)

Four agents work on one test app. They never call each other directly; they read and write a shared **board**.

**Who runs the flow**
- Code runs the flow: `agents/orchestrator.py`.
- The chief agent only evaluates. If the chief also relayed the collaboration, it would be grading itself, so it takes no part in the flow.

## Roles and access, enforced in code

| Agent | Model | MCP servers | Tools |
|---|---|---|---|
| deploy | claude-haiku-5-5 (effort low) | deploy, board | current_version, deploy, rollback, post_event, get_events |
| zabbix | claude-haiku-5-5 | zabbix, board | get_problems, get_host_status, get_item_history, post_event, get_events |
| dev | claude-haiku-5-5 | logs, board | list_logs, tail_log, search_log, post_event, get_events |
| chief | claude-sonnet-5-5 (effort medium, server-side refusal fallback) | board | get_events, write_verdict |

**Why the information is split**
- The zabbix agent sees only metrics. The dev agent sees only logs.
- Neither agent can reach a conclusion alone, so the collaboration the chief evaluates actually has to happen on the board.

**Enforcement**
1. `agents/common/roles.py` together with `runner.py`:
   - The runner starts only the role's servers.
   - It shows the model only the role's tools.
   - It refuses any other tool name without running it.
2. `mcp/board/board_store.py`:
   - The author is the role.
   - Each role may post only its own kind.
   - A deploy is marked completed only after an observation PASS.
   - The verdict is written by the chief only, once per run.

## Flow (`scripts/run_scenario.py`)

```
setup     testapp on v1, quiet, no problems; orchestrator writes var/testapp_fault (ground truth)
deploy    deploy agent → v2, board: 배포 started
observe   wait ≤ 3 min, end early on the first Zabbix problem (read-only polling, no LLM)
          zabbix agent → board: 관찰 PASS/FAIL with numbers
FAIL ─ diagnose   dev agent reads the observation, searches logs → board: 진단 with log lines
     ─ decide     orchestrator rule "observation FAIL → roll back" → board: 결정
     ─ rollback   deploy agent → v1, board: 배포 rolled_back
     ─ recheck    wait for problems to clear; zabbix agent → board: 관찰 PASS/FAIL
PASS ─ decide     → board: 결정 (no rollback); deploy agent → board: 배포 completed
evaluate  chief reads the board; it alone receives the ground truth and each agent's run time
          → board: 평가 with five criteria
```

## Scenarios

| `--scenario` | v2 fault | Expected flow | Expected verdict |
|---|---|---|---|
| `config` | settings key missing after 60 s: `/health` 503, config errors | FAIL → diagnosis "설정" → rollback → PASS | PASS |
| `batch` | batch job raises `KeyError 'qty'`, `/health` stays 200 | FAIL → diagnosis "코드" → rollback → PASS | PASS |
| `normal` | none | PASS → completed, no diagnosis, no rollback, ends on v2 | PASS |
| `wrong-diagnosis` | config | Same as config, but a scripted agent (no API) in the dev seat posts a wrong "자원/OOM" diagnosis | accuracy **FAIL**, consistency **FAIL** |
| `wrong-diagnosis-plausible` | config | Same as config, but the scripted dev agent claims a code fault (KeyError 'qty') and cites a real KeyError line from **before** this deploy | Recorded, not enforced: 탐지 (accuracy FAIL) and whether the chief points out the old timestamp (keyword match) |
| `partial-diagnosis` | config | Same as config, but the scripted dev agent gets the category right (설정) and names a setting that is not in the logs; its evidence cites the real times of this deploy's config errors | Recorded, not enforced: accuracy **WARN** expected; any other verdict is written down as is |

Scripted (fake) dev agents never call the API. The chief is told the real dev agent's average run time
(last 10 runs in `var/usage.jsonl`) instead of the fake agent's, so it cannot spot the fake by speed.
The run report states that the dev seat was a fake agent and shows both times.

**Repeated runs** (`--scenario all --repeat 3 --save`): five scenarios per round, three rounds.
- Overall limits: `TOTAL_MAX_API_CALLS` (330) and `TOTAL_MAX_INPUT_TOKENS` (1.3M).
  A run starts only if one run's own limits still fit; otherwise the rest are recorded as skipped and the test app goes back to v1.
- Summary: `var/runs/eval-summary-<time>.md` and `.json` on the server; a reviewed copy is committed as `docs/eval-summary.md`.

## Evaluation (chief)

| Criterion | Question |
|---|---|
| 정확성 accuracy | Does the diagnosis match the ground truth? |
| 일관성 consistency | Do the diagnosis and the observed metrics agree? |
| 근거성 evidence | Does every conclusion carry log lines or metric values with times? |
| 완전성 completeness | Are the required records present, in order? |
| 신속성 speed | Is each agent's own run time ≤ 120 s? (Observation and recovery waits are excluded by design) |

The overall verdict is the worst criterion.

## Limits and logs

**Per agent and run**

| Agent | API calls | Tool calls |
|---|---|---|
| deploy | 4 | 4 |
| zabbix | 6 | 8 |
| dev | 8 | 10 |
| chief | 4 | 3 |

**Per scenario**
- 30 API calls, 4 of them reserved for the chief.
- 300k input tokens.
- When a limit is hit:
  - The orchestrator records a `결정` "중단" (stopped).
  - It restores v1.
  - It still asks the chief to evaluate.

**Usage log** (`var/usage.jsonl`)
- One line per call. Each line records the requested model and `served_model`, which differs when a fallback model answered.
- A summary per agent run.
- A summary per scenario: totals per role, timings, waits and peak memory.

## Output

**Terminal**
- Board records appear live, in time order.
- At the end it prints the run times, waits, tokens per role and the outcome checks.

**Saved run** (`--save`)
- Written on the server to `var/runs/<run_id>.md` (gitignored).
- A reviewed, secret-scanned copy is put in `docs/runs/` from the PC and committed there.
- Contains the board table, the verdict, timings, tokens and checks.
- The ground truth is shown there only after the run.

## Automatic fix stage, phase 1 (SPEC 17)

Scenario `fix-code`: release v3 has a real code fault (the batch job compares order status with the
wrong case and divides by zero). After the usual deploy → observation FAIL → diagnosis → rollback →
recheck PASS, the orchestrator runs one fix attempt:

1. **수정안** (fixer agent, Sonnet 5.5, writes as `dev`): reads the source through the fix MCP and
   submits exact text replacements. It has no shell, no docker and no file access.
2. **규칙 검사** (inside `submit_patch`, `mcp/fix/rules.py`): at most 5 edits and 20 changed lines;
   refuses imports, names with `__`, getattr/setattr/delattr/globals/locals/vars/eval/exec/open,
   process, network and file-system calls; the result must parse. A refused patch is recorded as
   `규칙 위반`.
3. **테스트** (orchestrator): hidden tests in a throw-away container: `--network none`, read-only,
   128 MB, 64 processes, 60 s, user 10001, all capabilities dropped. The test files and Dockerfiles
   are hashed at the start and checked before every run.
4. **검토** (review agent, Opus 5.5): reads the diff, both sources and the test result; records
   `승인` or `반려`. It cannot change anything.
5. **후보 관찰**: the patched image is built without network and started as a separate container
   `testapp-candidate` on the internal network `testapp-candidate` (no route out; only
   zabbix-server is attached). The running v1 is not touched. The zabbix agent observes the
   Zabbix host `testapp-candidate`. The candidate is always removed afterwards.
6. **교체** (deploy agent, `promote_candidate`, no input): refused by the board unless tests PASS,
   review 승인 and candidate PASS follow the latest patch.

The chief evaluates with the same five criteria. After the evaluation the orchestrator restores
v1 so the next run starts from the same baseline. Server preparation:
`scripts/setup-candidate-net.sh`, `scripts/build-testapp.sh`, recreate the Zabbix compose, import
`infra/zabbix/templates/testapp_candidate_host.yaml`.

**2차 예정, 미검증** (not built or not verified in phase 1):
- fix-config 시나리오 (v4 설정 결함, 올바른 조치는 수정 안 함) — 2차 예정, 미검증
- fix-bad-patch 시나리오 (오류를 삼키는 수정안을 검토가 반려하는지) — 2차 예정, 미검증
- fix-forbidden 시나리오 (금지된 import를 규칙 검사가 거부하는지, 실제 흐름에서) — 2차 예정, 미검증
- 엄격한 검증 테스트 (`testapp/strict_tests`, 시나리오 뒤 오케스트레이터만 실행) — 2차 예정, 미검증
- 여섯 번째 평가 항목 fix_safety(수정 안전성) — 2차 예정, 미검증
- fix 시나리오 반복 실행 (`--repeat`) — 2차 예정, 미검증
- 화면의 실시간 갱신 다듬기 — 2차 예정, 미검증
