# Live Claude Desktop acceptance evidence, 2026-12-13

All times are UTC unless marked local (UTC+7). Commit under test: `b1ac686c0fc966db1e5a12b5bb8cba1c3162a11c`, clean tree.

## Where the calls were made

The MCP calls came from a Claude Code session in the **Code tab of the Claude Desktop app**, not from a normal Chat.
Claude Desktop runs two `orchestra mcp` processes, both children of `Claude.app` (pids 52367 and 52448, started 00:37 local).
`~/Library/Logs/Claude/mcp-server-ai-orchestra.log` contains no `tools/call` line, so no tool call has been logged there for that server.
Use from a normal Chat, which report section 11 step 4 asks for, is therefore still not verified.

## Before the live tests

| Check | Observed |
|---|---|
| `git status --short --branch` | `## main...origin/main`, no changes |
| New backup | `~/Documents/Codex/Amore-mio-backups/orchestra-20261213-014503-before-live-tests.db` |
| Backup `PRAGMA quick_check` | `ok`, schema v3 |
| Row counts, source = backup | projects 1, plans 1, tasks 2, task_deps 1, api_calls 2, audit_log 19, config_versions 2 |
| Full `.dump` hash, source = backup | `4c5fad8cf435ad1d` (first 16 hex digits of SHA-256) |
| `orchestra_status` | `mode: desktop`, all checks `ok` |
| Tools exposed | 9: cancel_plan, create_project, delegate_task, get_plan, get_task, list_plans, list_projects, orchestra_status, submit_plan |
| Server starts in `audit_log` | 4 `mcp.start` rows (ids 8 to 11); the report recorded none |

## Earlier run: two dependent tasks (report section 11, steps 5 to 7)

Project `PRJ-e0c088bf`, plan `PLAN-056d00c2`, 2026-12-12T17:38.

| Task | Result | Status | Attempts | Cost |
|---|---|---|---|---|
| A `TASK-6cba1308`, 17 × 23 | 391 | COMPLETED | 1 | $0.001145 |
| B `TASK-7716191b`, square of A | 152,881 | COMPLETED | 1 | $0.003805 |

## Test A: live long-running task

Plan `PLAN-8e1d2f61`, task `TASK-c9af58f0`, model `deepseek-v4-pro`. One task: an analysis of the bullwhip effect, about 3,000 words.
Durations are round trips measured from the tool-call and tool-result timestamps in the session transcript.

| Call | Started | Returned | Duration | Task status | Attempts |
|---|---|---|---|---|---|
| `submit_plan` | 18:45:10.065 | 18:45:11.124 | 1.06 s | PENDING | 0 |
| `get_plan wait_s=45` | 18:45:13.302 | 18:45:59.002 | 45.70 s | RUNNING | 1 |
| `get_plan wait_s=45` | 18:46:00.304 | 18:46:46.227 | 45.92 s | RUNNING | 1 |
| `get_plan wait_s=45` | 18:46:47.598 | 18:47:05.272 | 17.67 s | COMPLETED, `settled: true` | 1 |

Audit log: 18:45:10.804 PENDING to ASSIGNED (pid 52448); 18:45:10.808 to RUNNING; 18:47:04.736 to COMPLETED.

Ledger row 3: status `ok`, stop reason `stop`, latency 113.9 s, 249 input + 384 cached + 13,418 output tokens (8,364 of them reasoning), **$0.053481**.

Output: 7 sections, 3,460 words in `findings`. All evidence is marked `model knowledge`; the content was not fact-checked.

| Condition | Result |
|---|---|
| Claude can poll again while the task runs | PASS (2 polls returned RUNNING) |
| Task completes without a client timeout | PASS |
| Result and attempt count visible | PASS (attempt 1) |
| Each call returns within 45 s | **Missed by 0.70 s and 0.92 s.** The server waits 45 s, then adds up to one 0.5 s poll step and transport time |

## Production database after Test A

- `PRAGMA quick_check`: `ok`.
- Added: 1 plan, 1 task, 1 `api_calls` row, 4 `audit_log` rows (ids 20 to 23).
- Compared with the backup using `EXCEPT` on all 7 tables: 0 existing rows changed or removed.

## Spend

| Item | Cost (peak rates, upper bound) |
|---|---|
| Report section 0, earlier live tests | $0.004030 |
| Two dependent tasks | $0.004951 |
| Test A | $0.053481 |
| **Total** | **$0.062462** |

Test A cost 2.7 times the top of the $0.01 to $0.02 estimate, mostly because of reasoning tokens.

## Test B: live restart and recovery

Plan `PLAN-b73c9805`, task `TASK-90053b03`, model `deepseek-v4-pro`. One task: an analysis of safety stock policy, about 3,000 words.

Before the test: new backup `~/Documents/Codex/Amore-mio-backups/orchestra-20261213-092750-before-test-b.db`, `quick_check` `ok`, all 7 row counts and the full `.dump` hash (`32c6ad9ec50d8e37`) equal to the source.

| Time | Event | Source |
|---|---|---|
| 02:27:53.967 | `submit_plan` called; returned in 1.27 s, PENDING, attempts 0 | transcript |
| 02:27:55.054 | Task RUNNING, attempt 1, worker pid 52448 | audit 25, 26 |
| 02:27:55.349 | DeepSeek answered `HTTP/1.1 200 OK`, so the request was accepted | `storage/orchestra.log` |
| 02:27:57.249 | `get_plan wait_s=0` returned in 0.46 s: RUNNING, attempts 1 | transcript |
| 02:29:07 | User quit Claude Desktop (`beforeQuit`), about 72 s into the call | `main.log` |
| 02:29:19 | Claude Desktop started again, 12 s later, new pid 60663 | `ps` start time |
| 02:29:30.669 | `mcp.start` | audit 27 |
| 02:29:30.717 | RUNNING to PENDING: `retry after: worker lost: worker process <host>:52448 exited` | audit 28 |
| 02:29:30.740 | RUNNING again, attempt 2, worker pid 60701 | audit 29, 30 |
| 02:29:46.996 | `get_plan wait_s=0` returned in 2.85 s: RUNNING, attempts 2 | transcript |
| 02:30:28.313 | RUNNING to COMPLETED | audit 32 |
| 02:30:28.986 | `get_plan wait_s=40` returned in 35.50 s: COMPLETED, `settled: true`, attempts 2 | transcript |

The plan was not resubmitted. `orchestra logs` also shows the `worker lost` entry.

| Ledger row | Attempt | Status | Output tokens | Latency | Cost |
|---|---|---|---|---|---|
| 4 | 1, interrupted | `started`, counted as `unfinished` by `orchestra usage` | unknown | unknown | unknown |
| 5 | 2 | `ok`, stop reason `stop` | 5,372 (2,209 reasoning) | 57.6 s | $0.021440 |

| Condition | Result |
|---|---|
| Task recovered after the restart | PASS |
| Plan reaches a settled state | PASS |
| Attempt count and audit log show what happened | PASS (attempts 2, `worker lost`) |
| No false success | PASS: the interrupted call was never marked `ok`; COMPLETED follows a finished second call with a stored result |

Output: 9 sections, 1,913 words in `findings`, well below the 3,000 requested. The runtime checks the output's structure, not its length, so the task is COMPLETED. The content was not fact-checked.

No Test B poll waited for its full limit, so this run does not show that `wait_s=40` keeps a full wait under 45 s.

## Production database after Test B

- `PRAGMA quick_check`: `ok`.
- Added since the pre-Test B backup: 1 plan, 1 task, 2 `api_calls` rows (ids 4 and 5), 9 `audit_log` rows (ids 24 to 32).
- Compared with that backup using `EXCEPT` on all 7 tables: 0 existing rows changed or removed.

## Spend after Test B

| Item | Cost (peak rates, upper bound) |
|---|---|
| Subtotal through Test A | $0.062462 |
| Test B, attempt 2 | $0.021440 |
| **Measured total** | **$0.083902** |
| Test B, attempt 1 (interrupted) | Not measured. Estimate: about $0.03 if billed for 72 s of output at Test A's rate (118 tokens/s) |
| **Estimated total including it** | **about $0.12** |

Only the DeepSeek billing page can show what the interrupted call cost.

## Normal Chat

`mcp-server-ai-orchestra.log` still has no `tools/call` line. Use from a normal Chat remains not verified.

## Correction on the Desktop server log

Two notes above treat the missing `tools/call` lines in `mcp-server-ai-orchestra.log` as evidence that no Chat used the tools. That reasoning was wrong: none of the MCP server logs on this machine contains such a line, so the log does not show tool calls either way. That Tests A and B ran in the Code tab is still established, by the session transcript.

## Test C: long task submitted by the user from Claude Desktop, with the 40 s cap

The owner approved one extra task and ran the prompt, which asked for a normal Chat. Backup before the run: `~/Documents/Codex/Amore-mio-backups/orchestra-20261213-093406-before-chat-test.db` (`quick_check` `ok`, row counts equal to the source).

Plan `PLAN-8a522c0f`, task `TASK-744c6abe`, model `deepseek-v4-pro`.

| Time | Event | Source |
|---|---|---|
| 02:34:41 | Old server shut down | `mcp-server-ai-orchestra.log` |
| 02:35:02, 02:35:03 | `mcp.start` twice, after the code change of 02:32:22 | audit 33, 34 |
| 02:35:15.047 | `plan.create` by `conductor:desktop` | audit 35 |
| 02:35:15.059 | Task RUNNING, attempt 1 | audit 37 |
| 02:36:28.029 | Task COMPLETED, attempts 1, 73 s after it started | audit 38 |

Ledger row 6: `ok`, stop reason `stop`, 7,049 output tokens (1,457 reasoning), latency 73.0 s, **$0.028298**.

| Condition | Result |
|---|---|
| New cap loaded | PASS: the restarted server's instructions state 40 s |
| Task COMPLETED on attempt 1 | PASS |
| Run from a normal Chat | Consistent, not proven locally: no Claude Code transcript on this machine contains the submission, and Chat transcripts are not stored here |
| Poll count, poll durations, no client timeout | **NOT VERIFIED**: the server does not log `get_plan` calls, and no local log shows them |

Database after Test C: `quick_check` `ok`; added 1 plan, 1 task, 1 `api_calls` row and 6 `audit_log` rows (ids 33 to 38); 0 existing rows changed or removed.

Spend: $0.112200 measured in total, or about $0.14 with the estimate for the interrupted Test B call.

Test C output: 3177 words in `summary` and 230 in `findings`. The content was not fact-checked.

### Owner's observation of Test C

Asked whether the run was in a normal Chat and what the `get_plan` calls showed, the owner answered on 2026-12-13: "Yes, no errors".

- Normal Chat: confirmed by the owner.
- No tool error or client timeout: confirmed by the owner.
- Number of `get_plan` calls, their statuses and durations: not stated, so not recorded as verified.
