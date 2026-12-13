# Phase 2 Acceptance Report

- **Date:** 2026-12-12 23:50 to 2026-12-13 00:05 (UTC+7)
- **Scope:** AI Orchestra Phase 2 (agent orchestration) on top of Phase 1
- **Rules followed:** no new features, no architecture change, no change to production configuration, production database backed up first, no API key printed or requested, no Anthropic call, real DeepSeek spend limited to $0.004.

## Verdict

**Phase 2 is not accepted without conditions.** The orchestration engine did what it should in every simulated scenario, and in one real DeepSeek run with a dependency. Three things still stand in the way:

1. **Blocking:** the project lives in a temporary session folder (section 1).
2. **Blocking:** Claude Desktop has never loaded the Orchestra server, so the primary mode is untested end to end (section 3).
3. ~~**Must fix:** 3 defects found by this test: a flaky database-start race, crash-interrupted calls missing from the cost ledger, and an unhandled error when no Anthropic credential exists (sections 2, 5 and 8).~~ **Fixed and re-tested on 2026-12-13; see section 14.**

Claude API mode cannot be tested: no Anthropic credential exists on this machine.

---

## 0. Test safety measures

| Measure | Evidence |
|---|---|
| Production DB backed up before any test | `sqlite3 storage/orchestra.db ".backup storage/backups/orchestra-pre-acceptance-20261212-235206.db"`. Backup `quick_check=ok`, schema v2, row counts identical to the source (projects 0, plans 0, tasks 0, task_deps 0, api_calls 0, audit_log 4, config_versions 1). |
| Production DB unchanged after the tests | Same counts and `quick_check=ok` after all tests. |
| Production config unchanged | No edit to `config/`. Each test run used its own copy under `acceptance/phase2/roots/<scenario>-<time>/` through `ORCHESTRA_ROOT`. |
| No real key used in simulated tests | The harness sets `DEEPSEEK_API_KEY=acceptance-dummy-not-a-key`; an environment value wins over the Keychain, so the Keychain was not read. |
| No provider network traffic in simulated tests | Only the HTTP transport is replaced (`httpx.MockTransport`); no socket is opened. Log lines that read `POST https://api.deepseek.com/...` come from the mocked transport. |
| Key never written anywhere | `acceptance/phase2/evidence/secret-scan.txt`: the real key (held in memory only) was searched for in 115 files (storage, acceptance evidence, Claude Desktop logs and config): **0 matches**. |
| Files added | `tests/acceptance/phase2_harness.py`, `run_phase2_mcp.py`, `run_phase2_scenarios.py` (test tooling, not imported by the runtime; not collected by pytest), `acceptance/phase2/`, `storage/backups/`, this report. |

Real spend during acceptance: DeepSeek $0.00403 (2 calls). Anthropic: $0.

---

## 1. Project location

```
$ pwd   (shown with the session id hidden)
~/Library/Application Support/Claude/scratch-workspaces/<session-id>/...
$ git rev-parse --is-inside-work-tree
fatal: not a git repository (or any of the parent directories): .git
```

- The code, `.venv`, `storage/orchestra.db`, the backups and all evidence sit in a folder the Claude app created for this session. **Deleting the session deletes the folder.**
- The Claude Desktop entry depends on it too: `command exists: True | executable: True | points into this session folder: True`.
- There is no version control and no copy outside this folder.
- `storage/orchestra.db` and `orchestra.log` are mode `-rw-r--r--`, so other local user accounts can read them.

**Result: FAIL (blocking).**

## 2. Offline test suite

```
$ uv run pytest -v -p no:cacheprovider        (run three times)
run 1 exit=1 :: 1 failed, 78 passed, 2 deselected in 5.60s
run 2 exit=0 :: 79 passed, 2 deselected in 5.89s
run 3 exit=0 :: 79 passed, 2 deselected in 4.76s
```

Run 1 failure: `tests/test_database.py::test_parallel_first_start`

```
E       AssertionError: assert ([OperationalE...e is locked')] == []
E         Left contains one more item: OperationalError('database is locked')
```

**Reproduction:** a script opened a brand-new database from 4 threads at once, 200 times. 9 of the 200 runs failed, always at the same statement:

```
9/200 runs had an error; failing statements: {'174: conn.execute("PRAGMA journal_mode=WAL")': 9}
```

- **Cause:** switching a new database file to WAL mode needs an exclusive lock, and SQLite does not wait for it.
- **Impact:** only the first creation of a database file, when two processes start at the same moment. An existing database is already in WAL mode and is not affected.
- **Fix needed:** retry that statement on `database is locked`, or skip it when the mode is already `wal`.
- Evidence: `acceptance/phase2/evidence/offline-run{1,2,3}.txt`

**Result: FAIL (flaky test caused by a real, narrow race).** 78 of the 79 tests passed in all 3 runs.

## 3. Claude Desktop MCP tools

**Tool count.** There are **9** tools, not 5. Phase 2 added 5 (`submit_plan`, `get_plan`, `cancel_plan`, `list_plans`, and a rewritten `delegate_task`). Four came from Phase 1: `orchestra_status`, `create_project`, `list_projects`, `get_task`. Phase 2 removed `list_tasks`.

**Registration** (`claude_desktop_config.json`): entry `ai-orchestra`, `args: ['mcp']`, the command exists and is executable. `orchestra health` reports `registered in Claude Desktop`.

**Has Claude Desktop loaded it? No evidence that it has.**
- The production `audit_log` has 4 rows: `config.new_version`, `init`, `secret.set`, `mcp.install`. There is no `mcp.start`, and every server start writes one.
- No Claude Desktop log file mentions `ai-orchestra`.
- `~/Library/Logs/Claude/mcp.log` was last modified at 15:03 local time, before the 23:24 install.
- No `orchestra mcp` process is running.

**Protocol test** (`uv run python tests/acceptance/run_phase2_mcp.py`): the real server was launched over stdio, as Claude Desktop launches it, with the simulated provider and an isolated root. **24 PASS / 0 FAIL.**

| Check | Result |
|---|---|
| 9 tools listed, each with a description and input schema | PASS |
| `orchestra_status` reports desktop mode | PASS |
| `create_project`; duplicate name refused; `list_projects` | PASS |
| `submit_plan` returns in under 2 s with tasks PENDING | PASS |
| `get_plan` waits until settled; m2 received m1's result | PASS |
| `get_plan wait_s=0` returns at once; `wait_s=999` capped at 45 s (measured 45.1 s) | PASS |
| `delegate_task` returns a settled COMPLETED plan | PASS |
| `get_task` full record; unknown task or plan id is an error | PASS |
| Cyclic plan refused (`dependency cycle: a -> b -> a`) | PASS |
| `cancel_plan`: the waiting task cancelled, the running one reported and finished COMPLETED | PASS |
| Server killed mid-task: the task is left RUNNING. Restarted server recovers it; COMPLETED on attempt 2; audit records `worker lost` | PASS |
| In api mode `submit_plan` and `delegate_task` are refused | PASS |

The first run gave 23 PASS / 1 FAIL. The failure was a bug in my test harness: its pattern matched the words "result of earlier" instead of a task name. I fixed the harness and reran. Both runs are kept in `evidence/mcp-run1-harness-bug.json` and `evidence/mcp.json`.

**Results:**
- Registration: **PASS**
- Protocol behaviour: **PASS** (simulated provider)
- Use from a Claude Desktop chat: **NOT VERIFIED**. Procedure in section 11.

## 4. Orchestration scenarios

Command: `uv run python tests/acceptance/run_phase2_scenarios.py`

This runs the real runtime with the simulated DeepSeek transport, one isolated root per scenario. Evidence is in `evidence/scenarios.json` and `scenarios-console.txt`.

| Scenario | What was done | Measured | Result |
|---|---|---|---|
| Sequential dependencies | a → b → c, each 0.5 s | b started after a ended, c after b. b's prompt held a's result only; c's held b's only. Stored b result: `["saw: result of a"]` | PASS |
| Parallel execution | 6 independent tasks of 2 s, limit 3 | Max concurrency 3; wall time 4–7 s (2 waves), not 12 s | PASS |
| Limit across processes (first design) | 2 `work` processes, 6 tasks | One process claimed every task, so the limit was never shared and the check proved nothing. Kept in `scenarios.json` | FAIL (test design) |
| Limit across processes (redesigned) | 2 processes, each with a local pool of 2 (4 total), global limit 3 | Both PIDs ran tasks; max concurrency exactly **3, not 4**; each task ran once | PASS |
| Retries, transient | HTTP 503 once; read timeout once | Both COMPLETED on attempt 2; 503 retried after ≥ 30 s | PASS |
| Retries, exhausted | Malformed JSON every time | FAILED after 3 attempts; gaps ≥ 30 s, then ≥ 60 s; audit `RUNNING→PENDING (30)`, `RUNNING→PENDING (60)`, `RUNNING→FAILED` | PASS |
| No retry | HTTP 401; worker reports `failed`; `finish_reason=length` | Each FAILED after 1 provider call, error text kept | PASS |
| Failure propagation | f1 fails; f2 depends on f1; f3 on f2; f4 independent | f1 FAILED, f2 and f3 BLOCKED (`dependency … is FAILED` / `is BLOCKED`), f4 COMPLETED; f2 and f3 never reached the provider | PASS |
| Cancellation | c1, c3 running (4 s); c2, c4 depend on them; cancel mid-run | Cancel reported 2 cancelled and 2 still running; c1, c3 COMPLETED; c2, c4 CANCELLED and never called | PASS |
| Crash recovery | `work` process killed with **SIGKILL** while k1 ran; new process started | Before the kill k1 was RUNNING, leased to the killed PID. After it, still RUNNING. The new process re-queued it at once (under 10 s), k1 COMPLETED on attempt 2, then k2 ran. Audit: `worker lost: worker process …:<pid> exited` | PASS |
| Persistence | Each scenario re-read by a fresh `orchestra` process | `orchestra plan` statuses equal SQLite in all 7 scenarios; `PRAGMA quick_check=ok` | PASS |
| Idempotency | Same key and request twice; same key, different request | Same plan id returned; the different request refused; 1 plan stored | PASS |

The retries scenario took 90.8 s of wall time, because real backoff delays apply.

## 5. CLI, SQLite and worker results

For every scenario root, after the run, using a fresh process and a read-only connection:

| Check | Result |
|---|---|
| One `api_calls` row per HTTP call | PASS in 6 scenarios; **FAIL in crash**: 2 rows for 3 HTTP calls |
| `api_calls` error rows match HTTP failures (503, 401, timeout) | PASS (7/7) |
| Each ok call's `cost_usd` equals tokens × configured price | PASS (7/7) |
| Stored result of each COMPLETED task equals what the worker returned | PASS (7/7) |
| `orchestra plan` (new process) statuses equal SQLite | PASS (7/7) |
| `orchestra usage` call and error counts equal SQLite | PASS (7/7) |

**Crash ledger gap.** A call cut off by a process crash leaves no `api_calls` row. The row is written only after the call returns. DeepSeek may still bill the tokens it generated, so `orchestra usage` under-reports spend after a crash.

- **Fix:** write the row before the call (status `started`) and update it after.
- **Result: FAIL.**

**Real-service consistency** (`evidence/live.txt`, `evidence/live-run.db`). The live DeepSeek run's stored results match the worker answers: a = `391`, b = `391^2 = 152,881`. The cost also checks out by hand: (135 × 1.32 + 384 × 0.044 + 307 × 3.96) / 1e6 = $0.00141, as stored.

## 6. Simulated versus real

| Area | Simulated (real runtime, mocked HTTP) | Real external service |
|---|---|---|
| DeepSeek connectivity and key | — | **Real:** `health --online` → `deepseek-v4-pro available` |
| One worker task, structured output, cost | Yes | **Real:** live test task a, COMPLETED |
| Sequential dependency (result passed on) | Yes | **Real:** live task b used a's result |
| DeepSeek prefix cache accounting | — | **Real:** 384 cached tokens per call, priced at the cache rate (closes an open item from the log) |
| Parallel execution, limit across processes | Yes | Not with the real service |
| Retries (503, timeout, malformed), backoff | Yes | Not with the real service (no real failure occurred) |
| Failure propagation, cancellation, crash recovery | Yes | Not with the real service |
| MCP protocol (9 tools) | Yes (real server, stdio) | — |
| Claude Desktop chat using the tools | — | **Not verified** |
| Claude API (planning, synthesis, `orchestra run`) | Unit tests with a fake client | **Not verified** (no credential) |

## 7. Outstanding risks

### Data loss

| # | Risk | Severity |
|---|---|---|
| D1 | The project, database and backups sit in a session folder that is deleted with the session (section 1) | **High, blocking** |
| D2 | No version control, no copy elsewhere; the only database backup is inside the same folder | High |
| D3 | A crash-interrupted call is not in the cost ledger (section 5) | Medium |
| D4 | When Claude Desktop quits or crashes mid-task, the call in flight is lost and repeated on recovery, so it may be paid twice | Low–medium |

### Security

| # | Risk | Severity |
|---|---|---|
| S1 | No user approval step before data goes to DeepSeek. The spec requires "no automatic external upload without permission"; the only gate today is Claude Desktop's own tool-permission prompt, which the user can set to always allow | **Medium, spec gap** |
| S2 | No spend limit. One plan can make up to 12 tasks × 3 attempts = 36 DeepSeek calls, and nothing caps project or daily spend (budgets are Phase 5) | Medium |
| S3 | The worker pool keeps running while Claude Desktop is open, even after the chat ends; spend continues until the queue empties | Low–medium |
| S4 | Only `context` and dependency results are wrapped as untrusted data. If Claude pastes document text into `instructions`, that text is not wrapped | Medium |
| S5 | Any process running as your macOS user can read the Keychain item through `/usr/bin/security` without a prompt | Low (standard for user-level secrets) |
| S6 | Database and log files are readable by other local accounts (`-rw-r--r--`) | Low |
| S7 | The audit log is an ordinary table; anything with write access can change it | Low |
| S8 | Data sent to DeepSeek is recorded as size and SHA-256 only; what was sent cannot be reconstructed later | Accepted trade-off |

### Reliability

| # | Risk | Severity |
|---|---|---|
| R1 | Database-creation race (section 2) | Medium (only the first start) |
| R2 | Claude API mode with no credential crashes with a Python traceback instead of a clear message (section 8) | Medium |
| R3 | Claude Desktop's tool-call timeout is unknown; the 45 s cap assumes it is longer | Medium, unverified |
| R4 | A worker that hangs inside a live process is reclaimed only when its lease ends, 32 minutes later (1800 s + 120 s) | Low |
| R5 | The scheduler in the MCP server takes a short write lock once a second when idle | Low |
| R6 | Recovery assumes a PID is not reused by another process within the lease window | Very low |
| R7 | `config_versions` records the configuration only at `init` and MCP start; production still holds only the first version, although settings changed since | Low |
| R8 | Costs are estimates at peak DeepSeek rates; off-peak spend is half | Accepted |

## 8. Claude API mode

**Credential sources** (`evidence/anthropic-credentials.txt`; presence checked, no values read):

```
anthropic  missing          (Keychain and environment)
ANTHROPIC_API_KEY: unset    ANTHROPIC_AUTH_TOKEN: unset    ANTHROPIC_PROFILE: unset
ANTHROPIC_FEDERATION_RULE_ID: unset    ANTHROPIC_IDENTITY_TOKEN_FILE: unset
~/.config/anthropic: absent    ant CLI: not installed
```

`ANTHROPIC_BASE_URL` is set by the Claude Code host process. It is not a credential, and the adapter pins its own `base_url`.

**Conclusion: live API mode cannot be tested here.** No key exists, and none was assumed or requested.

**Tests that were possible** (`evidence/claude-api-mode.txt`, isolated root, every `ANTHROPIC_*` variable removed):

| Check | Observed | Result |
|---|---|---|
| Desktop mode refuses Claude API calls | `error: Claude API calls are off in desktop mode…`, exit 1 | PASS |
| `orchestra run` with no credential leaves no partial state | plans 0, tasks 0 | PASS |
| The failed call is recorded | `api_calls`: anthropic / plan / error / `TypeError: "Could not resolve authentication method…"` | PASS |
| The failure is handled cleanly | **Python traceback.** The SDK raises `TypeError`, which the adapter does not catch | **FAIL** |
| No request is sent without a credential | The SDK refuses while building headers, before any network call | PASS |

Plan → run → synthesise logic is covered only by `tests/test_conductor.py` with a fake Claude client.

**To verify live**, with your approval (a few cents):
1. Run `orchestra secrets set anthropic`, or `ant auth login`.
2. Run `uv run pytest -m live`.
3. Run `ORCHESTRA_MODE=api uv run orchestra run "<small goal>" --project <id>`.

## 9. Acceptance matrix

The matrix below records the original run. Rows 2a, 5c and 8c were re-tested after the fixes: see section 14.

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Project in a durable location | **FAIL** | §1 |
| 2a | 79 offline tests pass | **FAIL** (1 flaky: 78/79 in 1 of 3 runs) | §2, `offline-run*.txt` |
| 2b | Flake reproduced and diagnosed | PASS (9/200, `PRAGMA journal_mode=WAL`) | §2 |
| 3a | MCP entry registered in Claude Desktop config | PASS | §3 |
| 3b | All 9 tools work over the MCP protocol | PASS (24/24) | `evidence/mcp.json` |
| 3c | Claude Desktop has loaded the server | **NOT VERIFIED** (no evidence of any start) | §3 |
| 3d | Tools used from a Claude Desktop chat | **NOT VERIFIED** | §11 |
| 4a | Sequential dependencies with results passed on | PASS (simulated + real) | §4, `live.txt` |
| 4b | Parallel execution up to the limit | PASS (simulated) | §4 |
| 4c | Worker limit holds across processes | PASS (simulated, redesigned test) | `scenarios-cross_process.json` |
| 4d | Retry of transient failures with backoff | PASS (simulated) | §4 |
| 4e | Retries exhaust to FAILED; non-retryable fail at once | PASS (simulated) | §4 |
| 4f | Failure propagates to dependents as BLOCKED | PASS (simulated) | §4 |
| 4g | Cancellation | PASS (simulated, in-process and over MCP) | §3, §4 |
| 4h | Crash recovery after SIGKILL | PASS (simulated, CLI process and MCP server) | §3, §4 |
| 4i | Persistence across processes | PASS | §4 |
| 4j | Idempotent plan submission | PASS | §4 |
| 5a | CLI output equals SQLite | PASS | §5 |
| 5b | Stored results equal worker answers | PASS (simulated + real) | §5 |
| 5c | Cost ledger complete for every provider call | **FAIL** (crash gap) | §5 |
| 5d | Cost arithmetic correct, including cache hits | PASS (simulated + real) | §5 |
| 6 | Real DeepSeek connectivity and key | PASS | `health-online.txt` |
| 7 | API key never stored or logged | PASS (0/115 files) | `secret-scan.txt` |
| 8a | Claude API mode tested live | **NOT VERIFIED** (no credential) | §8 |
| 8b | API mode refused in desktop mode; no partial state without credential | PASS | §8 |
| 8c | API mode fails cleanly without a credential | **FAIL** (traceback) | §8 |

## 10. Can Phase 3 begin?

**Not yet.** Phase 3 can begin once the blocking issues are cleared. None of them needs new features.

**Blocking**
1. **Move the project to a durable folder** (D1, D2). Then run `uv sync` and `uv run orchestra mcp-config --install` (the Claude Desktop entry holds absolute paths). Put the folder under version control and keep a database backup outside it.
2. **Run the manual Claude Desktop test** (section 11) and record the result. Desktop is the primary mode, and it has never been exercised end to end.

**Fix before or at the start of Phase 3** (small changes, each with a test) — **all three done, section 14**
3. ~~Database-creation race (R1): retry `PRAGMA journal_mode=WAL` on `database is locked`.~~
4. ~~Crash ledger gap (D3): write the `api_calls` row before the call and update it after.~~
5. ~~Missing-credential crash (R2): catch the SDK's `TypeError` and return a clear message.~~

**Track (not blocking Phase 3)**
- S1 upload approval and S2 spend limit: both matter before Phase 3 sends document content to DeepSeek. Plan them into Phase 3's upload path or bring Phase 5 budgets forward.
- API mode remains NOT VERIFIED until an Anthropic credential exists. This blocks relying on api mode, not Phase 3.

## 11. Manual Claude Desktop test procedure

Claude Desktop runs the server from the project folder, so finish blocking item 1 first.

1. In a terminal in the project folder:
   - Run `uv run orchestra health`. Expect `claude desktop mcp: registered in Claude Desktop`.
   - Run `sqlite3 storage/orchestra.db "SELECT COUNT(*) FROM audit_log WHERE action='mcp.start'"` and note the number.
2. Quit Claude Desktop completely (Cmd+Q) and reopen it.
3. Run the `mcp.start` count again. **Pass:** it went up by at least 1, which shows Claude Desktop started the server. If it did not, read `~/Library/Logs/Claude/mcp-server-ai-orchestra.log`.
4. Open a normal Chat (not Code). Open the tools menu. **Pass:** `ai-orchestra` lists 9 tools.
5. Send: *"Use AI Orchestra. Create a project named 'Acceptance manual'. Submit a plan with two tasks: (a) compute 17 × 23; (b) square the result of (a), depending on (a). Wait for the plan, then show both results."* Approve the tool calls when Claude Desktop asks.
6. **Pass:**
   - Claude calls `create_project`, `submit_plan`, then `get_plan` (one or more times).
   - Both tasks are COMPLETED, with 391 and 152,881.
   - No tool call fails with a timeout.
7. In the terminal:
   - `uv run orchestra projects`, then `uv run orchestra plan <PRJ-id>`, then `uv run orchestra plan <PLAN-id>`. **Pass:** 2 tasks COMPLETED, attempts 1.
   - `uv run orchestra usage`. **Pass:** 2 new DeepSeek calls, cost about $0.004.
8. Long call: ask Claude to *"submit a task that writes a detailed 3,000-word analysis of the bullwhip effect, then wait for it"*. **Pass:** `get_plan` returns within 45 s while the task runs, Claude calls it again, and no client timeout occurs. Cost is about $0.01–0.02.
9. Resume: while a long task runs, quit Claude Desktop, wait 10 s, reopen it, and ask Claude to check the plan. **Pass:** the task completes on attempt 2, and `uv run orchestra logs` shows `worker lost`.

Record the date, the observed results and screenshots below this section.

## 12. Commands run (in order)

```
sqlite3 storage/orchestra.db ".backup storage/backups/orchestra-pre-acceptance-20261212-235206.db"
sqlite3 <db> "PRAGMA quick_check" / "PRAGMA user_version" / "SELECT COUNT(*) FROM <table>"   (source and backup)
git rev-parse --is-inside-work-tree
sqlite3 -header -column storage/orchestra.db "SELECT id, ts, actor, action, target FROM audit_log"
ps -axo pid,lstart,command | grep "orchestra (mcp|work)"
python3 <read claude_desktop_config.json mcpServers.ai-orchestra; check command exists / executable>
ls ~/Library/Logs/Claude/ ; grep -l ai-orchestra ~/Library/Logs/Claude/*.log
uv run pytest -v -p no:cacheprovider                        (x3)
uv run python <scratch>/race.py                              (200 parallel fresh starts)
uv run python tests/acceptance/run_phase2_mcp.py             (x2: harness bug, then fixed)
uv run python tests/acceptance/run_phase2_scenarios.py
uv run python tests/acceptance/run_phase2_scenarios.py cross_process   (redesigned test)
uv run orchestra secrets status ; printenv <ANTHROPIC_* names> ; test -e ~/.config/anthropic ; command -v ant
bash apimode.sh   (orchestra ask/init/run/health --online in api mode, isolated root, ANTHROPIC_* removed)
uv run orchestra health --online
uv run pytest -m live -v -rs -p no:cacheprovider             ($0.00403 DeepSeek)
uv run python <secret scan: real key in memory, match count only>
```

## 13. Evidence files

All under `acceptance/phase2/evidence/`:

- `offline-run1.txt`, `offline-run2.txt`, `offline-run3.txt`: full pytest output
- `mcp.json`, `mcp-console.txt`: MCP protocol test (24/24); `mcp-run1-harness-bug.*`: first run
- `scenarios.json`, `scenarios-console.txt`: all scenarios and consistency checks (78 PASS, 2 FAIL)
- `scenarios-cross_process.json`, `scenarios-cross_process-rerun-console.txt`: redesigned cross-process test (10/10)
- `anthropic-credentials.txt`, `claude-api-mode.txt`: section 8
- `health-online.txt`, `live.txt`, `live-run.db`: real DeepSeek evidence
- `secret-scan.txt`: key scan

Isolated test databases are under `acceptance/phase2/roots/`. `apimode-000049` holds only a config copy: that first attempt failed on a shell quoting error before anything ran.

## 14. Fixes after acceptance (2026-12-13)

Defects 3–5 from section 10 were fixed and re-tested. No other behaviour changed. Evidence is in `acceptance/phase2/evidence/fixes/`.

| Defect | Change | Re-test | Result |
|---|---|---|---|
| R1 database-creation race (2a) | `orchestra/database.py`: `_enable_wal()` retries the WAL switch for up to 30 s until the file reports `wal`. SQLite may also return the old mode without raising, so the result is checked, not only errors. | 200 parallel fresh starts: **0/200** errors (was 9/200), `fixes/race-200.txt`. `test_parallel_first_start` now repeats 60 times and checks WAL mode. Offline suite **82 passed** in 3 of 3 runs, `fixes/offline-run{1,2,3}.txt`. | **PASS** |
| D3 crash ledger gap (5c) | `orchestra/integrations/base.py`: the `api_calls` row is written as `started` before the request and updated to `ok`/`error` after. Schema v3 allows `started` (table rebuilt, rows copied). `orchestra usage` gains an `unfinished` column. | Crash scenario: the killed call stays `started`, the retry is `ok`; one ledger row per HTTP call (3 = 3). All scenarios **81 PASS / 0 FAIL**, `fixes/scenarios.json`. New unit tests: row exists before the call returns; v2→v3 upgrade keeps ledger rows. | **PASS** |
| R2 no-credential traceback (8c) | `orchestra/integrations/claude_api.py`: the SDK's `TypeError` "Could not resolve authentication method" becomes `ProviderError: No Anthropic credential found…` in `complete()` and `check_online()`. Any other `TypeError` still raises. | `orchestra run` in api mode with no credential: `error: No Anthropic credential found. Run orchestra secrets set anthropic, or sign in with ant auth login.`, exit 1, no plan or task, the call logged as `error`; `health --online` shows the same message, `fixes/claude-api-mode.txt`. New unit test with the real SDK and no sign-in profile. | **PASS** |

**Production database.** Backed up before the schema change (`storage/backups/orchestra-pre-migration3-20261213-000626.db`, `quick_check=ok`, v2). Migrated to v3 by `orchestra health`. After: `quick_check=ok`; projects 0, plans 0, tasks 0, task_deps 0, api_calls 0, audit_log 4, config_versions 1 (unchanged).

**MCP protocol re-test** after the fixes: **24 PASS / 0 FAIL**, `fixes/mcp.json`.

**Updated matrix rows**

| # | Criterion | Original | After fixes |
|---|---|---|---|
| 2a | Offline tests pass | FAIL (flaky) | **PASS** (82/82, 3 runs) |
| 5c | Cost ledger complete for every provider call | FAIL | **PASS** |
| 8c | API mode fails cleanly without a credential | FAIL | **PASS** |

**Totals.** Original run: 26 rows, 19 PASS, 4 FAIL, 3 NOT VERIFIED. (My chat summary of the first run said 18 PASS and 5 FAIL; that count was wrong, the matrix itself is right.) After the fixes: **22 PASS, 1 FAIL, 3 NOT VERIFIED**. Open items:

- ~~**Blocking:** project in a temporary session folder (row 1).~~ **Resolved 2026-12-13:** moved to `~/Developer/Amore mio`, local only, not synced by any cloud service. Tests 82 passed and `health --online` all OK there. Remaining risk: no Time Machine destination is configured, so the folder has no backup off this disk.
- **Blocking:** Claude Desktop has not loaded the server; the manual test (section 11) is not done (rows 3c, 3d).
- **Not verified:** Claude API mode live (row 8a; no credential).


## 15. Live Claude Desktop tests (2026-12-13)

Evidence: `acceptance/phase2/evidence/live-desktop-20261213.md`. The calls came from the Code tab of the Claude Desktop app, not from a normal Chat.

| # | Criterion | Earlier | Now |
|---|---|---|---|
| 3c | Claude Desktop has loaded the server | NOT VERIFIED | **PASS**: 4 `mcp.start` audit rows, server processes are children of `Claude.app` |
| 3d | Tools used from Claude Desktop | NOT VERIFIED | **PASS in the Code tab** (391 and 152,881, attempt 1 each). **NOT VERIFIED in a normal Chat** |
| §11 step 8 | Live long-running task (Test A) | NOT VERIFIED | Completed on attempt 1 after 113.9 s; two polls returned RUNNING; no client timeout. Those two polls took 45.70 s and 45.92 s, so the 45 s limit was missed by under 1 s |
| §11 step 9 | Live restart and recovery (Test B) | NOT VERIFIED | Not started |

Test A cost $0.0535, against an estimate of $0.01 to $0.02. The production database passed `quick_check` afterwards and no existing row changed.

## 16. Live restart and recovery, Test B (2026-12-13)

Evidence: `acceptance/phase2/evidence/live-desktop-20261213.md`. This replaces the "Not started" entry for Test B in section 15.

| # | Criterion | Result |
|---|---|---|
| §11 step 9 | Live restart and recovery | **PASS.** Claude Desktop was quit 72 s into a live DeepSeek call and reopened 12 s later. The new server logged `worker lost`, re-queued the task, and it COMPLETED on attempt 2 without resubmission |
| 4h | Crash recovery | Simulated earlier; now also confirmed with the real service for an app quit |

- **Cost:** $0.0214 measured for attempt 2. The interrupted call stays `started` in the ledger with no cost; estimate about $0.03 if billed. This confirms risk D4.
- **Output length:** the recovered result has 1,913 words against about 3,000 requested. The runtime does not check length.
- **Database:** `quick_check=ok`; no existing row changed.
- **Still not verified:** tools used from a normal Chat (3d), and Claude API mode live (8a).

## 17. `get_plan` cap lowered to 40 s (2026-12-13)

Test A showed full 45 s waits returning after 45.70 s and 45.92 s. At the owner's decision, `MAX_WAIT_S` in `orchestra/integrations/claude_desktop_mcp.py` went from 45 to 40. It applies to `get_plan` and `delegate_task`. The tool descriptions, README and harness check were updated to match. Evidence: `acceptance/phase2/evidence/cap-40s/`.

| Check | Result |
|---|---|
| Offline suite | PASS: 82 passed, 2 deselected |
| MCP protocol harness (simulated provider) | PASS: 24/24; `wait_s=999` returned after 40.07 s |
| Production database | Unchanged by these tests (same dump hash), `quick_check=ok` |
| Full wait from Claude Desktop with live DeepSeek | **NOT VERIFIED.** Claude Desktop must restart to load the new cap |

The Test A result in section 15 stands as recorded.

## 18. Live run after the cap change, Test C (2026-12-13)

Evidence: `acceptance/phase2/evidence/live-desktop-20261213.md`.

| # | Criterion | Result |
|---|---|---|
| 3d | Tools used from a normal Chat | Plan `PLAN-8a522c0f`, submitted by the owner, COMPLETED on attempt 1 after 73 s. Local records are consistent with a normal Chat but cannot prove it |
| Section 17 | Full wait returns within 45 s, live | **NOT VERIFIED**: `get_plan` calls are not logged locally. The restarted server does state the 40 s cap |

Cost $0.0283. The database passed `quick_check`; no existing row changed.

## 19. Owner confirmation of the Chat run (2026-12-13)

The owner confirmed that Test C ran in a normal Chat with no errors. This updates section 18.

| # | Criterion | Result |
|---|---|---|
| 3d | Tools used from a normal Chat | **PASS**: owner's observation, plus plan `PLAN-8a522c0f` COMPLETED on attempt 1 |
| §11 step 8 | No client timeout in a normal Chat | **PASS**: owner's observation, 73 s task |
| Section 17 | Full wait returns within 45 s, live | **NOT VERIFIED**: poll count and durations were not recorded. Simulated: 40.07 s |

Both blocking items in section 10 are now cleared. Still open: Claude API mode live (8a), and the live duration of a full 40 s wait.
