# Implementation log

## 2026-12-12 — Phase 1: core infrastructure

### Environment (verified on the machine)

- macOS 26.0 (25A354), arm64, 16 GB RAM, 235 GB free of 460 GB.
- Python: `python3` on PATH is pyenv 3.10.14. Project uses Homebrew 3.12.14 (pinned in `.python-version`).
- uv 0.12.18, git 2.50.1, sqlite 3.50.2, Xcode with Swift 6.2.3, Tesseract (Homebrew).
- No earlier AI Orchestra code was found in ~/Downloads, ~/Desktop, ~/Documents. Built from scratch.
- Claude Desktop is installed; its config had no MCP servers.

### Dependencies

anthropic 2.20.0, mcp 2.3.0, httpx 0.29.0, pyyaml 6.0.4; pytest 9.2 for development. Locked in `uv.lock`.

### Built

- SQLite store with numbered migrations, WAL mode, task state machine, audit log, call ledger, config versions.
- Keychain secrets through `/usr/bin/security` (no extra dependency). The key is typed into `security`'s own prompt.
- Anthropic adapter: streaming, `claude-opus-5-5`, effort `high`, server-side refusal fallback, typed error handling, explicit base URL. Refuses to run in desktop mode.
- DeepSeek adapter: plain HTTPS to `/chat/completions`, JSON mode, cache-hit and reasoning token accounting.
- DeepSeek worker: fixed system prompt, `<untrusted_data>` wrapper that cannot be closed from inside, schema validation, runtime-decided final status, idempotency key.
- MCP server (6 tools) for Claude Desktop. All tools return JSON text.
- Health checks (python, mode, database integrity, disk, memory pressure, keys, MCP registration, optional free online pings).
- CLI: init, health, mode, secrets, mcp, mcp-config, ask, projects, tasks, logs, usage.

### Decisions

- Package `orchestra/` instead of top-level `core/`, `agents/`, … : avoids name clashes, keeps data (`storage/`) apart from code.
- Only Phase 1 modules exist. Planned modules (task planner, risk engine, evidence registry, …) are created in their phase, not as empty stubs.
- DeepSeek through httpx, not the OpenAI SDK: one less dependency.
- The mode guard lives in the adapters and the MCP tool, so one conductor is active at a time without a lock service.
- Costs use DeepSeek peak rates (upper bound). Exact off-peak pricing is a Phase 5 item.
- No launchd service yet: Claude Desktop starts the MCP server on demand. launchd arrives with the dashboard (Phase 6).

### API findings during the build

- Anthropic Python SDK is at 2.x (API version 2026-10-21): `temperature`/`top_p`/`top_k` are rejected; a client holds one credential.
- MCP Python SDK 2.x renamed `FastMCP` to `MCPServer`. A tool returning `list` sends structured content with an empty text block, so every tool returns a JSON object as text, which is what Claude Desktop reads.
- DeepSeek models on 2026-12-12: `deepseek-v4-pro` and `deepseek-flash` (1M context). `thinking` is on by default; `reasoning_effort` accepts none/low/high/max.

### Tests

- `uv run pytest`: 49 passed (unit, MCP stdio integration, security).
- First run: 3 failures, all fixed. Cost was rounded to 6 decimals (lost precision on small calls, now unrounded); MCP results came back without text content (fixed as above).
- `uv run pytest -m live` (after the DeepSeek key was stored in the Keychain): DeepSeek test passed, Claude test skipped (no Anthropic key, not needed in desktop mode). The real worker run: `deepseek-v4-pro`, finish `stop`, 448 input / 333 output (143 reasoning) tokens, about $0.0019 at peak rates, 3.6 s, task COMPLETED with the correct answer. The reply's model name matched the price list, so the cost was recorded.
- `orchestra health --online`: all checks OK except the Claude Desktop MCP entry (not installed yet).
- **The Anthropic API is not yet verified with a real call.**
- Not yet verified inside Claude Desktop (MCP entry not installed).

### Open items before Phase 2

1. Done: DeepSeek key stored, online health and live test pass.
2. MCP entry installed (backup of Claude Desktop's config kept; only the new entry changed). Still to test: `delegate_task` from a Claude Desktop chat after a restart.
3. Confirm DeepSeek's `prompt_cache_hit_tokens` location on a response with a cache hit (the first live call had none; the parser handles both places).
4. Done: review findings 1–4 fixed (see below).

## 2026-12-12 — Review fixes

- An idempotency key reused for a different project or different instructions is now refused, instead of returning the other task's result.
- A served model name missing from the price list (Claude fallback, versioned DeepSeek name) is priced as the requested model, so cost is never silently blank.
- The worker no longer caps output at 32K tokens; DeepSeek's default applies (64K with thinking). Set `max_tokens` in `models.yaml` to cap it.
- The `</untrusted_data>` escape now ignores case and spacing.
- The MCP stdio integration test read the real Keychain once the DeepSeek key existed and made one real, tiny DeepSeek call. It now uses a dummy key and an unreachable address, so it stays offline and free.
- Tests: 53 passed. Not changed: review findings 5 (migration race) and 6 (unused `provider:` field).

## 2026-12-12 — Second review fixes

- An idempotency key now has to match every input of the earlier task (project, title, instructions, context). Before, the same instructions with a different document returned the old document's result.
- `request_timeout_s` raised from 600 to 1800 seconds. DeepSeek sends a whole answer at once, and a 64K-token answer takes about 12 minutes at the measured ~90 tokens per second.
- Prices added for `claude-opus-5` and `claude-opus-4-8`, models the Claude refusal fallback may use, so their calls are not priced at the cheaper Opus 5.5 rate.
- Tests: 53 passed.

## 2026-12-12 — Phase 2: agent orchestration

### Built

- Schema v2: `plans`, `task_deps`; tasks gain `plan_id`, `task_key`, `not_before` (retry delay), `lease_owner`, `lease_until`. Existing v1 data is kept.
- Migrations now take the write lock before reading the schema version, so two processes starting together cannot apply the same migration twice (review finding 5 from the first review).
- `planner.py`: plan validation with `graphlib` (unique keys, known dependencies, no cycles, at most 12 tasks), idempotent submit, view, bounded wait, cancel.
- `orchestrator.py`: worker pool (3 threads). Claiming is one `BEGIN IMMEDIATE` transaction that counts held tasks, so the limit holds across processes. Each pass also blocks tasks whose dependencies gave up and recovers tasks whose owner process died or whose lease expired.
- Worker: receives dependency results as untrusted data; retry policy (30 s, 60 s, 120 s … up to 3 attempts) for network errors, 429/5xx, malformed output and DeepSeek-side interruptions; no retry for missing key, 4xx, cut-off answers or a worker reporting `partial`/`failed`. Evidence from memory is labelled `model knowledge`.
- State machine: automatic retries go from ASSIGNED/RUNNING straight to PENDING, so a task resting in FAILED has always given up. This closes a window where dependents could be blocked by a failure that was about to be retried.
- MCP server 0.2.0: `submit_plan`, `get_plan` (waits at most 45 s), `delegate_task` (one-task plan + wait), `cancel_plan`, `list_plans`; `list_tasks` replaced by `list_plans`. The server runs the worker pool in a background thread.
- API mode: `orchestra run "goal" --project ID` (Claude plans with structured JSON output, workers run, Claude writes `storage/outputs/PLAN-….md`).
- CLI: `work`, `run`, `plan`, `cancel`.

### Decisions

- Tool calls never block longer than 45 s. Claude Desktop's tool timeout is not documented; long work continues in the background and Claude polls `get_plan`.
- Workers do not spawn their own subtasks yet. Decomposition is done by the conductor through plans. A worker can still reason in steps within one call. Self-spawned subtasks need a join step and depth limits; deferred until a real task shows the need.
- No per-task timeout setting: one task is one DeepSeek call, bounded by `request_timeout_s`; the lease (timeout + 2 min) catches workers that vanish.
- The api-mode report has no quality gate yet (Phase 4).

### Tests

- `uv run pytest`: 79 passed (planner, orchestrator, conductor, worker retries, v1→v2 upgrade, parallel first start, MCP stdio, security).
- One test first took 30 s because recovered tasks waited for the retry delay; recovered tasks now re-queue without delay (the provider did not fail, our process did).
- `uv run pytest -m live`: two-task DeepSeek plan passed. Task a: "391" (518 in / 235 out tokens, $0.0016, 2.9 s). Task b received a's result and answered 152,881 (619 in / 649 out, $0.0034, 7.2 s). Claude API test skipped (no key).
- Real database migrated to v2.
- Not verified: the new tools inside Claude Desktop (needs a restart); `orchestra run` against the real Anthropic API (no key).

## 2026-12-13 — Phase 2 acceptance and fixes

The acceptance test (`PHASE2_ACCEPTANCE_REPORT.md`) found three defects. All three are fixed.

### Fixed

- **Database-creation race.** When several processes created a new database at once, about 1 start in 20 failed with `database is locked` at `PRAGMA journal_mode=WAL`. On a new file SQLite needs an exclusive lock for this switch and does not wait for it; it may also return the old mode instead of raising. `migrate()` now retries the switch for up to 30 s until the file reports `wal`. Stress test: 0 of 200 runs failed (was 9 of 200).
- **Crash gap in the cost ledger.** A call cut off by a crash left no `api_calls` row, because the row was written after the call. `logged_call` now writes the row as `started` before sending and updates it to `ok` or `error` afterwards. A row left as `started` means the call never finished: its cost is unknown. `orchestra usage` shows these in a new `unfinished` column.
- **Schema v3.** The `status` CHECK constraint now allows `started`. SQLite cannot change a CHECK in place, so the table is rebuilt and its rows copied. The production database was backed up first (`storage/backups/orchestra-pre-migration3-20261213-000626.db`), then migrated; all row counts unchanged, `quick_check` ok.
- **No Anthropic credential.** The SDK raises `TypeError` (not an API error) when it finds no credential, and the CLI showed a traceback. `complete()` and `check_online()` now turn exactly that error into `ProviderError: No Anthropic credential found. Run orchestra secrets set anthropic, or sign in with ant auth login.` Other `TypeError`s still raise.

### Tests

- New: v2→v3 upgrade keeps ledger rows; a call is in the ledger before it returns; real SDK with no key and no sign-in profile gives the clear error; the parallel-first-start test now repeats 60 times and checks the file is in WAL mode.
- `uv run pytest`: 82 passed, three runs in a row.
- Acceptance reruns: scenarios 81/81 (new check: the killed call stays `started`, the retry is `ok`); MCP protocol 24/24; api mode without a credential exits with the clear message and leaves no plan or task.

### Still open (from the acceptance report)

- The project lives in a temporary session folder (blocking).
- Claude Desktop has never loaded the server; the manual test in the report, section 11, is not done (blocking).
- Claude API mode is not verified live (no credential).

## 2026-12-13 — Project moved to ~/Documents/Amore mio

- The project left the temporary session folder (acceptance blocking item 1). The app copied the files; the database arrived intact (schema v3, `quick_check` ok, row counts unchanged) with both backups.
- `~/Documents` is synced by iCloud Drive. iCloud set the macOS hidden flag on files inside `.venv`, and Python 3.12 skips hidden `.pth` files, so `orchestra` stopped importing (`ModuleNotFoundError`). Fix: the environment now lives in `.venv.nosync` (iCloud skips `.nosync` names) with a `.venv` link to it. README explains this.
- Claude Desktop entry re-registered to the new folder (config backup `claude_desktop_config.json.bak-20261213-002759`; only that entry changed).
- After the move: `uv run pytest` 82 passed; `orchestra health --online` all OK.
- Open: `storage/orchestra.db` is now synced by iCloud. iCloud may upload the database and its WAL file at different moments, and "Optimize Mac Storage" can evict it to the cloud.

## 2026-12-13 — Project moved to ~/Developer/Amore mio (local only)

- Moved out of iCloud-synced `~/Documents` to `~/Developer/Amore mio`, which no cloud service syncs. Contents verified identical (208 files) before the iCloud copy went to the Trash; database schema v3, `quick_check` ok.
- Plain `.venv` again (the `.nosync` workaround is not needed outside iCloud). Claude Desktop entry re-registered (config backup `claude_desktop_config.json.bak-20261213-003216`).
- After the move: `uv run pytest` 82 passed; `orchestra health --online` all OK.
- Risk: Time Machine has no destination configured, so nothing backs up this folder. `storage/backups` sits on the same disk.


## 2026-12-13 — get_plan cap 45 s → 40 s

- Live polls from Claude Desktop with `wait_s=45` returned after 45.70 s and 45.92 s, over the 45 s acceptance limit. `MAX_WAIT_S` is now 40, which leaves room for polling and transport. `delegate_task` uses the same cap.
- `uv run pytest`: 82 passed. MCP protocol harness: 24/24; a capped wait returned after 40.07 s (simulated provider).
- Claude Desktop must restart to load the change. Not yet verified live.

## 2026-12-13 — Phase 3.1: local document intake and extraction

Built on an uncommitted draft (`orchestra/documents.py`, migration 4, two MCP tools, dependencies, `PHASE3_PLAN.md`). Reviewed and committed as `4505496`.

### Changed from the draft

- Parsers moved to `orchestra/extraction.py` and run in a child process: 30 s limit, empty environment, stdout kept away from the MCP stream. An import fits the 45 s tool-call limit from the Phase 2 report.
- The file is copied first, and the copy is hashed and parsed, so the stored original always matches its SHA-256.
- Error messages are fixed text. Parser errors can quote the document, and tool errors reach Claude Desktop.
- Migration 4 gained `metadata` and `warnings`, and units have integer ids that keep reading order. It was edited in place because no real database had reached v4.
- XLSX: a formula is recognised by its cell type, not by a leading `=`; array formulas keep their text and range; a wrong declared sheet size no longer cuts off cells; a date openpyxl cannot convert is reported instead of stored as `#VALUE!`.
- PPTX groups and speaker notes are read. Merged table cells appear once. Unread parts are reported as warnings.
- Office archives: encrypted and old binary files are told apart, every part's checksum is verified, XML document type declarations are refused.
- Dependencies: pypdf 6.21.4, python-docx 1.2.0, openpyxl 3.1.5, python-pptx 1.0.2, locked in `uv.lock`.

### Checks (commands and results)

Every test ran with `ORCHESTRA_ROOT` set outside the project, so none could open the production database. Its dump hash was the same before and after the work, at schema v3.

- `uv run pytest -q -p no:cacheprovider tests/test_documents.py`: 45 passed.
- `uv run pytest -q -p no:cacheprovider`: 127 passed, 2 deselected (live tests).
- `uv lock --check`: lock file up to date.
- Migration 3 to 4 on a copy of the production backup: schema v4, `quick_check` ok, all existing rows identical in 7 tables.
- Real `orchestra mcp` server over stdio in an isolated root, provider address unreachable: 11 tools; a 200,000-cell workbook imported in 3.1 s; duplicate and path refusal correct; 0 provider calls.
- 60 files named `.pdf` from macOS and Homebrew: 55 read (976 pages, slowest 3.5 s); the 5 refused files are gzip data, not PDFs.
- Not run: live provider tests, and the acceptance and recovery harnesses. `run_phase2_mcp.py` now expects 11 tools; that edit was tested later, in 3.2.

### Note for deployment

Done: the production database has been at v4 since 10:56 local time on 2026-12-13. It was backed up first and no existing row was lost.

## 2026-12-13 — Phase 3.2: local OCR

Reviewed and committed as `39555e9`. No schema change: migration 4 is deployed and its tables already hold confidence, warnings and metadata.

### Built

- `orchestra/ocr.py`: Apple Vision text recognition through pyobjc, on this Mac only. It draws PDF pages with Quartz at 300 dpi and returns text, confidence and bounding box per region.
- `orchestra/extraction.py`: JPEG and PNG support; PDF pages without digital text go to OCR; warnings for uncertain regions, unreadable pages and unread pictures.
- `orchestra/documents.py`: stores the confidence of each unit. Import rules, limits, duplicate detection and MCP responses are unchanged.
- Dependencies: pyobjc-framework-Vision and pyobjc-framework-Quartz 13.1 (new), Pillow 13.0.0 (already installed through python-pptx, now declared).

### Decisions

- Apple Vision instead of Tesseract: nothing to install, and it supports Vietnamese (`vi-VT`) on this macOS.
- Language correction is off. On the same 120 lines it made 12 errors at 33 px against 6 without it, and it replaces words.
- Pillow decodes each image before OCR, because Apple's decoder accepts truncated files and returns a partly grey picture.
- Vision reports only 0.3, 0.5 or 1.0. Below 0.6 a region is marked. Text under 14 px is marked as well, because at that size Vision misread digits at confidence 1.0. For scans in a PDF, the height counts in the scan's own pixels.
- Scans are read one page at a time: four threads gave no useful gain.

### Checks (commands and results)

Every test ran with `ORCHESTRA_ROOT` set outside the project. No development command opened the production database, and its file hash was the same before and after.

- `uv run pytest -q -p no:cacheprovider tests/test_documents.py tests/test_ocr.py`: 74 passed (29 new).
- `uv run pytest -q -p no:cacheprovider`: 156 passed, 2 deselected (live tests).
- `uv lock --check`: lock file up to date.
- OCR under `sandbox-exec` with `(deny network*)` and an empty environment: correct Vietnamese text. This is also a test.
- Synthetic lines with wrong digits, of 120 per font size: 61 at 8 px, 37 at 9 px, 9 at 10 px, 0 at 11, 12, 14, 16 and 33 px. Lines with any error: 29 at 12 px, 20 at 14 px, 11 at 16 px, 6 at 33 px.
- Dense synthetic A4 scans: 1 page 0.7 s, 20 pages 7.7 s, 60 pages 25.4 s (peak 891 MB). Through the real MCP server in an isolated root: 60 pages in 22.9 s, 0 provider calls.
- PDF with one 60,000 × 60,000 pixel picture: 27.0 s, peak 263 MB; the 30 s limit is what stops larger ones.
- The same 60 system files named `.pdf` as in 3.1, network denied: 55 read, 976 pages, 12 of them sent to OCR; the same 5 refused.
- `sandbox-exec -f isolated.sb .venv/bin/python tests/acceptance/run_phase2_mcp.py`: 24 PASS, 0 FAIL; 11 tools listed, capped wait 40.04 s. The macOS sandbox denied all access to `storage/` and all outside connections, checked before the run. The script uses its own root under `acceptance/phase2/roots/` and a simulated provider; its last part simulates a server restart there. This also tests the tool-count edit made in 3.1. The tracked `evidence/mcp.json` was kept as it was.
- Not run: live provider tests, live recovery tests, and the scenario harness `run_phase2_scenarios.py`.

### Live smoke import (2026-12-13, metadata only)

After Claude Desktop restarted, the owner asked for one PNG to be imported into the production project through `import_document`.

- Document `DOC-a98b46b4`: 196 OCR regions stored, **33 of them flagged for review** (low confidence, very small or unreadable text).
- No import error. No task was delegated and no document text was returned or read.
- This shows that the live path works. It does not measure accuracy: the recognised text has not been compared with the original.

### Note for deployment

The running MCP server starts `extraction.py` from this folder for each import, but keeps the old `documents.py` in memory. Until Claude Desktop restarts, it refuses images and would store scanned PDF pages without their confidence. The restart does not change the schema. Claude Desktop was restarted at 11:28 local time, before the smoke import.

## 2026-12-13 — Phase 3.0: approval and spend gate

Reviewed and committed as `11fbe04`. The recommended limits were $1.00 per document task and $5.00 per project and day. **The owner set twice that on 2026-12-13: $2.00 and $10.00** in `config/settings.yaml`. The limits and the gate have been in force since Claude Desktop restarted that day; every send still needs the owner's approval. `PHASE3_PLAN.md` section 3.0 has the owner's 80/20 policy, the basis for these numbers and the known limits.

### Built

- `orchestra/gate.py`: preview, owner approval, and the check before every send.
- `orchestra approve PRV-...`: the owner's review in Terminal. No MCP tool can approve.
- MCP tools `preview_document` and `send_document` (13 tools now).
- Migration 5: one new table, `document_previews`. Needed because an approval must survive restarts and be used up in the same transaction that records the call. Migration 4 is unchanged.
- `logged_call` and `Store.log_call` take a check that can refuse a call before it is recorded or sent.

### Changes to existing behaviour

- The ledger's `sent_bytes` and `sent_sha256` for DeepSeek now cover the whole request body (messages, model and settings) in real UTF-8. Vietnamese text was counted at up to three times its size before. Older rows keep their old values.
- The "unexpected DeepSeek response shape" error no longer quotes the response.
- For document tasks, provider error texts and the summary of a blocked worker stay out of the error fields, because those are copied to the audit log.

### Decisions

- A document task stores no document text in its `context`, because `get_task` returns that field over MCP. The worker rebuilds the request from the preview.
- The approval code is the start of a hash over the whole request, its price and the limits, so it fits only the request that was shown.
- The answer limit is stated in the request (64,000 tokens, DeepSeek's default with thinking). Without it, the cost has no upper bound.
- The Terminal view shows control and hidden characters by number, for example `<U+202E>`, and marks every row of document text, so document text cannot forge what the owner reads.

### Checks before the Codex review (commands and results)

Built and tested in a separate copy with its own environment, because a server start in this folder would apply an unfinished migration to production. DeepSeek was a mock and all documents were synthetic.

- `python -m pytest -q -p no:cacheprovider tests/test_gate.py`: 68 passed. Every refusal is checked for zero provider requests and no ledger row.
- `python -m pytest -q -p no:cacheprovider`: 224 passed, 2 deselected (live tests).
- Seventeen protections were disabled one at a time, and a test failed each time. At first the test for two simultaneous sends did not notice a missing write lock; it now does.
- Full flow through a real MCP server and a real terminal, in a sandbox that denies the network and the production `storage/`: refused before approval, sent after it, fingerprints equal, no document text in the audit log.
- `tests/acceptance/run_phase2_mcp.py` in the copy, same sandbox: 24 PASS, 0 FAIL, 13 tools.
- The v4 code opened the upgraded test database, read it and wrote to it.
- Not run: live provider tests, live recovery tests and `run_phase2_scenarios.py`.

### Changes after the Codex review

1. **Reading the exact text is now part of every approval.** Before, `orchestra approve` could approve without showing it, because `--text` was optional. The option is gone. The command shows the whole outgoing text one screen at a time, then the preview facts, and only then the approval code. Typing the code at an earlier prompt approves nothing. The command also refuses when its output is not a terminal; before, it checked only the input.
2. **The day limit now covers document sends only.** Before, ordinary tasks used up the limit but were not stopped by it. Now `document_project_day_limit_usd` counts every DeepSeek attempt and every release to Claude Desktop of the project on the local calendar day, at the recorded cost or else at the reserved maximum. Ordinary tasks neither count nor are stopped. The check and the reservation are still one transaction.

The limits stay at $2.00 and $10.00. Migration 5, the approval binding, the fingerprints and the refusal rules did not change.

Checks (synthetic documents, mock DeepSeek, `ORCHESTRA_ROOT` outside the project):

- `uv run pytest -q -p no:cacheprovider tests/test_gate.py`: 84 passed.
- `uv run pytest -q -p no:cacheprovider`: 240 passed, 2 deselected (live tests).
- `uv lock --check` and `git diff --check`: exit 0.
- In the separate copy, 18 protections were disabled one at a time, and a test failed each time. They include: text not shown, only the first screen shown, code shown early, output redirected, ordinary tasks counted, failed sends not counted, UTC day instead of local day, and no write lock.
- In the same copy, in a sandbox that denies the network and the production `storage/`: a real MCP server and a real terminal. Piped input, redirected output and no terminal were each refused with exit 1. The approval showed the text over several screens before the code, the send worked after it, the Claude Desktop fingerprint matched, and the audit log held no document text.
- `tests/acceptance/run_phase2_mcp.py`, same copy and sandbox: 24 PASS, 0 FAIL, 13 tools.
- Not run: live provider tests, live recovery tests and `run_phase2_scenarios.py`.

### Hard daily caps per project and provider

Reviewed and committed as `11fbe04`. The owner asked for separate caps on every billable call: **CNY 20 per project and day for DeepSeek, USD 10 per project and day for the Anthropic API**, with costs converted at **6.82 CNY per USD**. The rate was 6.70 at first; the owner approved 6.82 the same day, because DeepSeek's price lists in yuan and dollars are 6.818 apart. Settings: `deepseek_project_day_limit_cny`, `anthropic_project_day_limit_usd`, `usd_to_cny_rate`. Both document limits stay ($2.00 and $10.00).

Built:

- `orchestra/budget.py`: caps, conversion, the maximum of a call, and the check. `logged_call` runs the check in the transaction that records the call, so it covers every DeepSeek and Anthropic call.
- Migration 6: `api_calls.reserved_usd` (the maximum, held until the real cost is known) and `api_calls.billing` (`metered` or `non-metered`). Migrations 1 to 5 are unchanged.
- `orchestra usage`, `orchestra_status`, `orchestra health` and the document preview show the caps. Refusals are in the audit log as `budget.refused`.

Changes to existing behaviour:

- A billable call without an existing project is refused. `orchestra ask` now needs `--project`.
- Every DeepSeek request states its answer limit: 64,000 tokens, or 128,000 at effort `max`. These are DeepSeek's defaults, so answers do not get shorter.
- Claude calls: the SDK's own retries are off, because they would bypass the cap and the ledger. `complete()` retries as often as before (`max_retries`), and each attempt is checked and recorded. The waits are fixed (2 s, 4 s) and do not follow the `retry-after` header.
- The recorded cost of a Claude call now includes an attempt that was declined before a fallback model answered. Before, only the last attempt was counted. A final refusal now has its cost recorded too.
- The ledger fingerprint of a Claude call now covers all request settings, as for DeepSeek.
- An answer without token counts is recorded with an unknown cost instead of 0.
- Changing a cap or the rate invalidates open document approvals.

Decisions:

- An error answer keeps its reservation, also a 429 or 503. DeepSeek's documentation says that it bills the input of a request rejected by its safety review (HTTP 400), and no statement was found that other errors are free. The exceptions are certain: nothing was sent, or the key was rejected.
- Calls recorded before migration 6 without a cost count at their maximum on the day they were made.
- The exchange rate must be from 5 to 10, so that a reversed rate (0.149) or a lost decimal point cannot switch the cap off.

Checks (synthetic data, mock providers, `ORCHESTRA_ROOT` outside the project):

- `uv run pytest -q -p no:cacheprovider tests/test_budget.py tests/test_gate.py`: 167 passed (80 and 87).
- `uv run pytest -q -p no:cacheprovider`: 323 passed, 2 deselected (live tests).
- `uv lock --check` and `git diff --check`: exit 0.
- In the separate copy, 26 protections were disabled one at a time, and a test failed each time.
- In the same copy, in a sandbox that denies the network and the production `storage/`: the real MCP server and Terminal flow worked as before; `tests/acceptance/run_phase2_mcp.py`: 24 PASS, 0 FAIL; `tests/acceptance/run_phase2_scenarios.py`: 81 PASS, 0 FAIL.
- The v4 code opened a v6 test database, read it and wrote to it.
- Not run: live provider tests and live recovery tests.

### Note for deployment

The next start of the MCP server or any `orchestra` command in this folder migrates the production database from v4 to v6. Back it up first. **Until Claude Desktop restarts, its running servers use the old code and enforce no cap.**

Done: Claude Desktop was restarted on 2026-12-13. The production database is at v6, every earlier row is unchanged, and the gate and the caps are active.

## 2026-12-13 — Phase 3.3: tables and charts (local)

Reviewed and committed as `f85b1e6`, with the review fixes `0bcd73f` (one time budget for tables in scans) and `8f701e8` (its test), described at the end of this entry. No schema change, and no change to `gate.py`, `budget.py`, the settings or the MCP server. The owner asked for local extraction only, so sending a picture to a cloud vision model is not built.

### Built

- `orchestra/charts.py`: values, names, axes and categories of charts in DOCX, XLSX and PPTX, from the copy that Office stores in the chart.
- `orchestra/tables.py`: tables on digital PDF pages and in OCR results, from ruled lines, text positions, or both.
- `orchestra/extraction.py`: merged cells, nested Word tables, named Excel tables, chart sheets, the new warnings, and the time limit for the table search. Existing units keep their locators and form. New ones are `table` and `table_structure`; chart units now hold the values.
- `orchestra/ocr.py`: returns word positions and the grids of ruled tables along with the regions, and erases the lines of tables before OCR. Photos are drawn upright before OCR.
- Dependency: `pdfplumber` 0.11.11 (MIT), with `pdfminer.six`, `pypdfium2` and `charset-normalizer`. The OSV database listed no vulnerability for these versions.

### Fixed

- **OCR imports failed at random.** Objects of Apple Vision are released on a macOS thread. When that happened while Python was shutting down, macOS killed the child after it had done its work, and the import was refused with "The parser stopped unexpectedly". The bug came with 3.2. On the public files below, 9 to 19 of 412 runs of the old code failed this way. The child now writes its result and exits at once: 0 of 1,000 runs of five affected files failed, against 4 of 300 before.

### Decisions

- pdfplumber instead of PyMuPDF (AGPL licence) and Camelot (needs OpenCV, and does not read scans).
- One method for text positions serves both PDFs and OCR, so a scan needs no second dependency.
- Real files showed errors that generated ones did not, all fixed: boxes behind lines of text counted as a grid (91 false tables in one licence text); a grid without lines between some columns put five values into one cell; edges in dark screenshots were erased as lines, which damaged the text around them in 19 of 338 pictures; and a grid of icons without any text made the import fail. Now only lines that form a table are erased, and an error in the table search never stops an import.
- An instruction to cite locations was tried in `gate.py` and removed. The worker already has to return a location for each claim, and a changed request text would have made every preview of the running server out of date until Claude Desktop restarts.

### Checks (commands and results)

All work was done in a separate clone with `ORCHESTRA_ROOT` outside the project, with generated files and public sample files. Production data was not opened.

- `uv run pytest -q -p no:cacheprovider tests/test_charts.py tests/test_tables.py tests/test_ocr.py tests/test_documents.py`: 144 passed.
- `uv run pytest -q -p no:cacheprovider`: 393 passed, 2 deselected (live tests). 70 tests are new.
- The same suite in a sandbox that denies the network and the production `storage/`: 391 passed. The other 2 start a sandbox of their own, which macOS does not allow inside another one.
- `uv lock --check` and `git diff --check`: exit 0.
- In a separate copy, 45 protections were disabled one at a time. The first rounds found 11 without a test. Tests were added, and a test now fails for each one. The cap on chart points was checked on its own: without it, the test with a chart that claims four billion points did not end and was stopped by hand.
- 412 public PDFs from macOS and Homebrew (1,770 pages), old code against new: no file newly refused, the text of every page and all OCR regions unchanged, 90 tables in 19 files, 72 of them in one manual. Only the first rows of four tables were checked by eye: they were right, apart from a centred heading placed in one column, and one of the four was a table of contents.
- 400 public pictures from the same places: no picture newly refused; the text differs in 4 of the 338 that were read, and one of the 4 holds a table.
- Extreme pictures (graph paper, a 24 by 60 cell sheet, hatching, bricks, noise, black): at most 2.3 s. The old code read nothing on the sheet; the new one finds all its rows and columns and all digits, but in 178 of 1,440 numbers a period instead of the comma. Such a table now carries a warning.
- Accuracy on generated tables: see `PHASE3_PLAN.md`, section 3.3.
- Time, old against new: 40 dense scanned pages 20.6 s and 21.1 s; 40 scanned pages with one table each 6.9 s and 8.3 s; 600 digital text pages 1.9 s and 15.4 s, of which 187 were searched. When the Mac was busy, the first one took 34 s and 35 s, so it was refused with both versions. A workbook with 190,000 cells: 4.5 s and 4.0 s.
- Not run: live provider tests, live recovery tests, and the scripts in `tests/acceptance/`, because the server and the worker did not change. Real scans and real business documents were not measured.

### Note for deployment

`uv sync` was run in this folder before the code was changed, because a scan with a ruled table needs the new package. Do the same in any other copy. The running MCP server starts `extraction.py` from this folder for each import, so the change takes effect at the next import without a restart of Claude Desktop. Documents imported earlier do not change.

### Fix after the review: one time budget for tables in scans

Each scanned page had limits of its own: 2 s to find its grids and 3 s to rebuild its tables. The second one also applied to pages read after the 15 s for tables had passed. Several slow pages could therefore use up the 30 s of the import, and the text already read was lost. With four scanned pages and a simulated slow table step, that step took 12.0 s.

- `tables.Budget` now holds the remaining time, and all table work on scanned pages draws on it: finding lines and grids, and rebuilding tables. It allows 5 s for all scanned pages together and ends in any case 15 s after the start of the PDF. The limits for a single page stay as upper bounds.
- When it is used up, the remaining scans are read without any table work. Their regions and page text are stored as usual.
- The search on digital pages keeps the same end at 15 s. It does not draw on the 5 s, because it runs last, when all text is there.
- The warnings now name the pages left out, also for digital pages. A scan whose grid took too long, such as graph paper, is now reported too.

Checks:

- New test with four scanned pages, a digital page and a simulated slow table step: passed.
- Old behaviour, shown once by hand: a draft of this test ran against the code of `f85b1e6` with `raising=False`, because that code has no `SCANS_TABLES_S`. The slow step was called on all four pages and stopped after 3.0 s each, 12.0 s in all, so the draft failed on the time spent. The committed test cannot show this: on `f85b1e6` it stops at the missing setting, before any page is read.
- Follow-up to the test: it could pass without any call of the slow step. It now requires exactly one call, which uses up the budget, and checks the OCR text and page text of the pages read after it.
- `uv run pytest -q -p no:cacheprovider`: 394 passed, 2 deselected (live tests), run once.
- Not repeated: the comparison with public files, the accuracy and timing measurements, and the test with protections disabled.

## 2026-12-13 — Evidence of the Phase 2 live acceptance sanitized

In `acceptance/phase2/evidence/cap-40s/` and `live-desktop-20261213.md`, personal machine details were replaced with placeholders: `<project>` for the absolute path of this folder and `<host>` for the local host name, as in the other evidence files that use them, and `<backups>` for the backup folder outside the project. Nothing else in these files changed: results, times, process numbers and file names are as recorded. The earlier versions remain in the Git history.

## 2026-12-13 — Phase 4: Evidence Registry and quality gate

Reviewed, merged into `main` as `7052ad1` (pull request #2) and in use since 2026-12-13; see the deployment below. Built on the branch `phase4-evidence-quality-gate-20261213`, which starts at `5c47f20`. `PHASE4_PLAN.md` is the specification; none existed before. No change to the spend caps, the document limits, the settings, the models or the approval rules.

### Built

- Migration 7: `findings`, `evidence` and `finding_evidence`. It only adds tables; migrations 1 to 6 are unchanged.
- `orchestra/quality.py`: compares each quote with its source, records findings and evidence in the transaction that changes the status, and carries out the owner's decision.
- Worker: evidence names the findings it supports. Malformed evidence is retried like other malformed output. A complete answer is stored in `REVIEW` before it is checked.
- `RUNNING -> COMPLETED` is no longer allowed. `REVIEW` leads only to `COMPLETED` or `ESCALATED`.
- Worker pool: finishes interrupted checks without a new call, blocks tasks that depend on a held result, and releases them after the owner's decision.
- `orchestra review` in Terminal, `get_evidence` over MCP (read only), and `finding_states` in `get_plan` and in the input of the api-mode report.
- `gate.py` gained a function that lists the document units of a request. The exact request, its fingerprint and all checks before a send are built as before.

### Decisions

- The check uses no model. Comparing quotes is exact, free and repeatable. Whether a finding follows from its quote stays with the reader.
- A held result is not repeated automatically, because a new attempt costs money.
- Model knowledge passes with a label. Holding it would stop most ordinary tasks, since workers have no web access.
- Only the owner accepts a held result, in Terminal, like the approval for document text.

### Found and fixed while testing

Each has a test that failed before the fix.

- Extra fields in a worker's evidence (`unit_id`, `source_task_id`) were recorded as if the check had found them.
- A locked database during the check of the last attempt turned a paid answer into `FAILED`.
- A result that could not be checked stopped the whole worker pool.
- Half a surrogate pair (a cut-off emoji) in an answer could not be stored. It now counts as malformed output.
- A quote could leave out the minus sign of a number.
- A line break in a finding could imitate a line of the review screen.
- Found in review after the first commit: the list of held results (`orchestra review` without an ID) printed titles and errors unescaped. The shared table function now escapes control and hidden characters and joins lines, so `projects`, `plan`, `tasks`, `logs` and `usage` are covered too.

### Checks (commands and results)

Every test ran in a separate copy of the repository, with `ORCHESTRA_ROOT` outside the project, synthetic documents and a mock provider.

- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_quality.py tests/test_worker.py tests/test_database.py tests/test_orchestrator.py tests/test_conductor.py tests/test_planner.py tests/security tests/integration`: 95 passed.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider`, run once: 431 passed, 1 failed, 2 deselected (live tests). The failure was `tests/test_tables.py`, which expected the old wording of the worker prompt. The expected text was corrected and that file run again: 54 passed. The whole suite was not run again at that point.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_quality.py::test_the_review_list_cannot_be_forged`, after the fix of the review list: 1 passed. It failed before the fix. Nothing else was run for that fix.
- Final run of the whole offline suite, once, on commit `053f547`: `.venv/bin/python -B -m pytest -v -p no:cacheprovider`: 433 passed, 0 failed, 2 deselected (live tests), in 51 seconds. It used a mock provider, so it does not show how real DeepSeek answers fare at the gate.
- Upgrade from v6: a database with rows in every table went to v7. Every row and table definition was the same afterwards, `quick_check` and `foreign_key_check` were clean, and a plan that was half done went on.
- The simulated answers of the acceptance harness were adapted and match the new format.
- Not run: live provider tests, recovery and acceptance harnesses, public files, mutation and stress tests.

### Note for deployment

The first start of the MCP server or any `orchestra` command with this code migrates the production database from v6 to v7. Back it up first, and then restart Claude Desktop, because a server that still runs the old code completes tasks without the check. Document previews that wait for approval become out of date, because the worker prompt changed; create them again.

### Deployment (2026-12-13)

- Before: 5 tasks, all `COMPLETED`, and no document preview waiting for approval.
- Backup with SQLite's backup function: `storage/backups/orchestra-pre-migration7-20261213-202450.db`. Its content was the same as production when it was made and again right before the upgrade. It is on the same disk as the database.
- The upgrade was first done on a copy of the backup.
- The project folder was switched to `main` at `7052ad1`, and `orchestra health` then upgraded production from v6 to v7. All 318 lines of the v6 dump were still there afterwards; only the three new tables were added. `integrity_check` and `foreign_key_check` were clean.
- The owner restarted Claude Desktop. Both old servers were gone, the new ones offered `get_evidence`, and all 9 health checks were OK over MCP.

### First real answer (2026-12-13)

One paid DeepSeek task, sent through the live MCP server with a short made-up text as `context`. It asked for three facts from the text and one general fact that the text does not explain.

- `COMPLETED` on the first attempt, through `REVIEW`. Finding states: `sourced`, `sourced`, `sourced`, `unverified`, as expected.
- All three quotes were in the text character for character, including a minus sign and Vietnamese accents. The fourth finding named model knowledge as its source.
- 831 input and 1,533 output tokens, 16.6 s, about $0.0072.
- A search of the audit log for three phrases of the text found none.
- Not shown by this test: documents, scans, evidence from earlier tasks, a held result and the owner's decision on it, and how often harder material is held.

## 2026-12-13 — Phase 5: cost tuning

Merged into `main` as `a7a7bbc` (pull request #4) and in use since 2026-12-13; see the deployment below. Built on the branch `phase5-cost-tuning-20261213`, which starts at `d7e9558`. `PHASE5_PLAN.md` is the specification; none existed before. No change to the caps, the document limits, the exchange rate, the models, effort, answer length, workers, retries, the approval rules or the schema.

### Built

- `budget.share`: the part of the list price that a finished DeepSeek call costs. It is half only if the whole call, with a margin of five minutes, was outside the documented peak hours.
- `logged_call` applies it to the recorded cost. The reservation before the call is unchanged, at the full peak price.
- The peak hours and the share are in `config/models.yaml` (`off_peak`). A malformed rule is refused when the configuration is loaded.
- `orchestra usage` prints the peak hours and the rate at that moment.

### Prices

Checked on 2026-12-13 on the providers' own pages, listed in `PHASE5_PLAN.md`. No price in `config/models.yaml` changed. DeepSeek does not document which moment of a call sets its rate, and its pages disagree about the price of `deepseek-v4-pro`; in both cases the higher cost counts.

### Found and fixed while testing

- Contradictory token counts from DeepSeek (more cached tokens than prompt tokens) gave a negative number of uncached tokens, and so too low a cost. The higher uncached count is now used, and never less than zero.
- A `deepseek-v4-pro` call whose reply named `deepseek-flash` would have counted at the much lower Flash prices, although DeepSeek's pages disagree about that rate. The dearer of the requested and the answering model now counts.
- The expected costs in the tests and in the acceptance harness would have depended on the hour of the run. Both now use a fixed time in peak hours.

### Checks (commands and results)

Every test ran in a separate copy of the repository, with `ORCHESTRA_ROOT` outside the project, isolated databases and mock providers. No provider was called.

- The new tests were run before the code existed: 42 failed, 107 passed (`tests/test_budget.py`, `tests/test_config.py`, `tests/test_providers.py`). The test for an answer from another model was written later and also failed before its fix.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_budget.py tests/test_config.py tests/test_providers.py tests/test_gate.py`: 239 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider`, the whole offline suite, run once: 488 passed, 0 failed, 2 deselected (live tests), in 53 seconds. Only documentation changed after this run.
- `orchestra/database.py` and `config/settings.yaml` are unchanged, so there is no migration to test.
- The acceptance harness was only imported, not run. Also not run: live, public-corpus, mutation and stress tests.
- Not checked: the recorded costs against DeepSeek's own billing.

### Note for deployment

There is no migration. Claude Desktop has to be restarted to load the new code. The off-peak rate then applies to new calls; recorded costs stay. Document previews that wait for approval stay valid, because the maximum cost does not change.

### Deployment (2026-12-13)

- Before: 6 tasks, all `COMPLETED`, no call running and no document preview waiting for approval.
- Backup with SQLite's backup function: `storage/backups/orchestra-pre-phase5-20261213-213505.db`. Its content was the same as production. It is on the same disk as the database.
- The project folder went from `d7e9558` to `main` at `a7a7bbc`. The dependencies did not change and the schema stayed at v7.
- The owner restarted Claude Desktop. Both old servers were gone, the new ones started after the code update, and all 9 health checks were OK over MCP. Every row of the backup was still there; the start added one configuration version and three audit entries.

### First real call (2026-12-13)

One paid DeepSeek task, sent through the live MCP server with a short made-up text as `context`, on a Sunday at 14:45 UTC, so outside peak hours.

- 756 uncached input, 0 cached input and 810 output tokens, 9.1 s. Recorded cost $0.002103, which is half of $0.004206 at the peak price. Both figures were calculated again from the stored tokens, outside the runtime.
- The reservation was $0.2587, the maximum at the full peak price.
- The task was `COMPLETED` on the first attempt, with both findings `sourced`.
- Not shown by this call: a call in or across peak hours, or cached input. The charge was checked afterwards, see below.

### Check against DeepSeek's bill (2026-12-13)

The owner signed in to DeepSeek's usage page, and it was read without a provider call. It shows requests, tokens and charges per hour, not per call.

- The hour of the real call above holds exactly one request: `deepseek-v4-pro`, 756 uncached, 0 cached and 810 output tokens, the same as in the ledger. This is a strong match, although the page does not identify the call. The charge was CNY 0.014337, exactly the off-peak price of V4-Pro in yuan. The ledger's $0.002103 is CNY 0.014341 at 6.82, which is 0.03% more.
- At V4.1-Flash prices it would have been CNY 0.0040, and at the full V4-Pro price CNY 0.0287. So the Flash prices from DeepSeek's news of 2026-09-10 were not applied.
- In every hour with usage that day, until about 22:00 local time, the charge is exactly the off-peak price of V4-Pro for the tokens on the page, cached tokens included.
- Not shown: charges in peak hours, since that day was a Sunday, and which model answered behind the name `deepseek-v4-pro`.

What the page cannot attribute:

- **Verified total and remainder.** The hour from 09:00 to 10:00 local time was charged CNY 0.267 for three requests. The ledger has two completed calls in that hour, and their tokens cost CNY 0.170 at the off-peak price. The arithmetic remainder is CNY 0.097.
- **Interrupted call: cost unknown.** The call that was interrupted during the Phase 2 acceptance test started in that hour. With it, the ledger also has three calls in that hour, but equal numbers do not prove that they are the same three requests. The remainder may or may not be its cost. The call keeps its reservation of CNY 1.76, which is more than the charge for the whole hour.
- **Requests outside the ledger.** On the same day, the same API key had requests that are not in the production ledger. Their origin has not been identified. A matching key and hour are therefore not enough to assign a charge to a call. The daily caps do not count such requests.

## 2026-12-14 — Phase 6: local dashboard

Merged into `main` as `da21215` (pull request #7) and in use since 2026-12-14; see the deployment below. Built on the branch `phase6-dashboard-20261214`, which starts at `c7e8976`. `PHASE6_PLAN.md` is the specification; none existed before. No change to the models, effort, workers, retries, caps, exchange rate, document limits, approval rules, prices, settings, dependencies, schema or MCP tools.

### Built

- `orchestra dashboard` serves one read-only page on `127.0.0.1` until Ctrl-C: decisions that wait for the owner, spend caps, tasks by status, projects, latest tasks, latest cloud calls and usage.
- `ReadOnlyStore` in `orchestra/database.py`: the existing queries on connections that SQLite does not let write. It refuses a missing database and another schema version, and changes neither.
- The page has ids, states, counts, times, models and costs only. It has no names, no text from a model or a document, no form and no script.
- A request under another host name, for another path or with another method gets no data.

### Decisions

- Python's own `http.server`, so no new dependency. One page without parameters, so there is no input to check.
- The normal `Store` upgrades a database when it opens one, the health checks read the Keychain, and every other command opens `storage/orchestra.log`. The dashboard uses none of the three.
- **launchd is not included.** The line about it in Phase 1 is the only one in the project. It does not say what starts, when, or how it is removed, and its life cycle cannot be tested apart from the login session that runs the production servers. `PHASE6_PLAN.md` lists what a follow-up needs.

### Found and fixed while testing

- Tasks without checked findings, for example from before Phase 4, showed 0 sourced, 0 unverified and 0 unsupported. They now show a dash.

### Checks (commands and results)

Every test ran in a separate copy of the repository, with `ORCHESTRA_ROOT` outside the project, temporary databases and made-up data. No provider was called. Nothing read or changed the production database, and Claude Desktop was not restarted.

- The new tests were run against an empty page and a store that can write: 40 failed, 9 passed. The 9 check things that an empty page also fulfils, for example that `POST` is refused.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_dashboard.py tests/test_database.py tests/test_health_cli.py tests/test_budget.py tests/test_quality.py tests/security tests/integration`: 214 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, run once with a limit of 10 minutes for all its processes: 537 passed, 0 failed, 2 deselected (live tests), in 58 seconds. Only documentation changed after this run.
- Seven safety rules were each broken once in a throwaway copy: the read-only connection, escaping, the host check, the loopback address, the fixed error text, the missing names and the missing log file. A test failed each time.
- The real command ran on a folder with made-up data. It listened on `127.0.0.1` only, a connection to this Mac's network address was refused, and Ctrl-C ended it without an error. The page was looked at in a wide and a narrow window, in light and dark mode.
- Ten seconds of pages while another process wrote: 1,275 pages and 8,131 writes without an error; the slowest page took 93 ms.
- Not run: live, acceptance and recovery tests. Not tested: a start at login, other browsers than the one in the Claude app, and the page on the production database.

### Note for deployment

There is no migration and no new dependency. The dashboard is a separate command, so it works after the project folder is updated; Claude Desktop does not need a restart for it.

### Deployment and first use (2026-12-14)

- The project folder went from `c7e8976` to `main` at `da21215`. The database file did not change, and Claude Desktop and its servers kept running.
- The page was opened on the production data. It showed the expected projects, tasks and calls, a dash for the tasks from before Phase 4, and nothing that waits for the owner.
- The owner reported that the command "did not work", although the server ran and the page answered. The likely reason, which was not confirmed: the command printed the address, did not open it, and then waited.

### The command opens the page and stops with q (2026-12-14)

Built on the branch `phase6-open-browser-20261214`.

- `orchestra dashboard` opens the page in the default browser with macOS's own `open`. It does so only when its output is a terminal, so tests and scripts open no window.
- Typing `q` and Return in its Terminal window stops the dashboard, with exit code 0. Control-C still works, with exit code 130. Anything else that is typed only repeats the instruction. Without a keyboard, for example in a script, the command does not wait for `q`.
- The main thread reads the keyboard and a second thread runs the server, because Python's `shutdown()` must not be called from the thread that serves. Control-C also arrives in the main thread, so both ways to stop end in the same place.
- If the port is in use, the command asks whether the dashboard already runs and names the address.

Checks, all on temporary roots with made-up data:

- The tests for both changes failed before the code existed (3 for the browser, 7 for `q`) and pass with it. Two of them use the real command in its own process: one with a terminal as its keyboard, on which `q` and Return are typed.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_dashboard.py tests/test_health_cli.py tests/test_database.py tests/security tests/integration`: 82 passed.
- The whole offline suite, run once with a limit of 10 minutes: 546 passed, 0 failed, 2 deselected (live tests), in 59 seconds. After this run only documentation and one code comment changed.
- Real browser: `uv run orchestra dashboard --port 8790` in a zsh on its own terminal. macOS opened the printed address in Safari, the default browser, and the page showed all its sections. A wrong word repeated the instruction, and `q` stopped the server. The keys came from a test program, not from a person at the keyboard.
- The recorded file, database and network actions of these runs named only the temporary root and the loopback address. The temporary database did not change.

## 2026-12-14 — Phase 7: offline benchmarks

Built on the branch `phase7-benchmarks-20261214`, which starts at `f67b7c1`. `PHASE7_PLAN.md` is the specification; none existed before. No change to `orchestra/`, `config/`, the schema, the MCP tools or the dependencies.

### Built

- `python -m benchmarks` makes 31 files from a fixed seed, runs each through the real import three times in a temporary folder, and compares what comes back with what is known to be in them. It also gives the evidence check made-up answers with known faults.
- `benchmarks/fixtures.py` makes the files, `benchmarks/scores.py` counts, `benchmarks/__main__.py` runs and shows. `benchmarks/results/2026-12-14.json` is the first recorded result.

### Decisions

- Counts with their totals, no combined score and no pass marks. Nobody has decided which numbers are good enough.
- A scan is the picture of a digital page drawn by the same code, so the known content is the same for both.
- The benchmark sets its data folder itself. `data_dir` in `config/settings.yaml` can be an absolute path, and then a copy of the settings would have led to the production database.
- What the pipeline cannot do is tried on every run and listed as unsupported, with a note on whether the import reports the gap. If one of them starts to work, the list says so.
- Only made-up files, no public ones. The public files of Phase 3.3 have no known content to compare with.

### Found

The results are in `PHASE7_PLAN.md`. Not fixed here:

- Vietnamese accents are the weak point of the OCR: 33 of 160 lines with an error, 25 of them without a warning.
- A scanned table lost a minus sign without a mark (`-4.5` became `4.5`).
- The evidence check holds a genuine quote when its minus sign is typographic (`−`).
- A chart in a PNG file is not read, and the import does not say so.

### Found and fixed while testing

- With empty document limits in `config/settings.yaml`, which is how the owner switches sending off, the evidence suite stopped with an error, although it sends nothing. The benchmark now uses its own limits, in memory only. A test proves that it then works, calls no provider and leaves the settings as they are, and that the real gate still refuses.

### Checks (commands and results)

Everything ran in a separate copy of the repository with made-up data. No provider was called. The production database was not opened.

- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_benchmarks.py tests/test_documents.py tests/test_tables.py tests/test_ocr.py tests/test_charts.py tests/test_quality.py tests/test_gate.py tests/security tests/integration`: 296 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite with a limit of 10 minutes for all its processes: 571 passed, 0 failed, 2 deselected (live tests), in 94 seconds. Only documentation changed after this run. An earlier full run, before the fix below, had 570 passed.
- The complete benchmark was run again after the last code change, with every network operation denied: everything except the times is the same as in the recorded result.
- Every wrong line and nearly every wrong cell was listed and compared by eye with the known content. All were errors of the pipeline, not of the counting.
- With the benchmark's own data folder switched off in memory, the test for it failed, as it should.
- Not run: live, acceptance, recovery, mutation and stress tests, and public files.

## 2026-12-14 — Phase 4.1: a finding is no source

Built on the branch `phase4.1-finding-no-source-20261214`, which starts at the design of Phase 4.1 (`ff203f7`). Option B of `PHASE4.1_PLAN.md`. No change to the schema, the settings, the worker's prompt, the approval gate, the caps or the dependencies.

### Built

- `orchestra/quality.py`: a quote from an earlier task is `sourced` only if that task took it from its own sources. A quote of a finding is `unverified` and does not hold the task. Before, a wrong finding with a genuine quote became a source for the tasks after it.
- The texts that explain `unverified` to Claude, in both modes, name the new case.

### Decisions

- The existing state `unverified` is used, so there is no migration and no record is rewritten.
- Records from before can hold a quote of a finding as `sourced`. The check follows each quote back to the task that took it from a source, so such a record does not pass on. It stays as it is and readable.
- The first version of this read a task again for every path that leads to it: 3.3 seconds for a plan of 12 tasks that all depend on each other. It now reads each task once per check: 0.02 seconds.
- The worker is not told to repeat quotes instead of findings. How often answers lose the label because of that is not known.

### Checks (commands and results)

Everything ran in a separate copy of the repository with made-up data. No provider was called. The production database was not opened.

- Two of the four new tests failed before the change, for the expected reason. The other two describe what must stay: a verified quote passes on, and a quote that is not in the earlier result is held. One older test expected the old rule and was replaced by them.
- Each of the three parts of the change was undone in memory. Every time at least one test failed.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_quality.py tests/test_conductor.py tests/test_database.py tests/test_gate.py tests/test_budget.py tests/test_dashboard.py tests/test_worker.py tests/test_orchestrator.py tests/test_benchmarks.py tests/security tests/integration`: 367 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, once, with a limit of 10 minutes: 574 passed, 0 failed, 2 deselected (live tests), in 155 seconds. Only documentation changed after this run.
- The code of `36ca080` wrote a temporary database at schema 7, and the new code read it: every row of the registry was identical, and a quote of a finding that the old code had recorded as `sourced` did not pass on.
- Not run: live, acceptance, recovery, mutation and stress tests, and document imports outside the test suite.

### Deployed

- PR #11 merged into `main` as `f00b523`. The project folder is clean on `main` at the same commit.
- Claude Desktop was restarted. `storage/orchestra.log` records the two MCP servers starting at 06:23:02 and 06:23:05 on 2026-12-14, after the project folder update.
- No migration was needed; the change does not alter the schema. No task or provider call was used as a live smoke test. The new rule is covered by the offline suite above.

## 2026-12-14 — Phase 3.4: charts that exist only as a picture

Merged into `main` as `e61110d` (pull request #13) and in use since 2026-12-14; see the live smoke test below. Built on the branch `phase3.4-chart-pictures-20261214`, which starts at `main` (`7a61693`). No change to the schema, the spend settings, the dependencies, the worker's prompt or the import.

### Built

- `preview_picture` (MCP) and `gate.preview_picture`: draw one region of a PDF page, JPEG or PNG on this Mac, store it as a PNG file and prepare one request with it. Nothing is sent.
- `orchestra approve` opens the stored picture before it shows the code. `send_document` did not change.
- `orchestra/agents/chart_reader.py`: the fixed text that goes along, the check of the answer, and its conversion to an ordinary worker result.
- `config/models.yaml`: the role `vision` with `deepseek-flash`. Without it the feature is off.

### Decisions

- DeepSeek's vision model, because it uses the endpoint, key, daily cap and document limits that exist. `PHASE3_PLAN.md` section 3.4 lists the official pages and why two other routes do not fit.
- The picture is drawn once, before the approval. The gate reads that file again for every check and every attempt, so the approved bytes are the bytes that are sent.
- The reservation counts a picture as 2,048 tokens, twice DeepSeek's documented maximum. All other bytes still count as one token each. The amounts for text requests are the same as before.
- Findings from a picture are always `unverified` and never become a part of the document.
- No migration: the existing column for the selected parts holds the region.

### Checks (commands and results)

Everything ran in a separate copy of the repository with generated pictures and a mock provider. No provider was called. The production database was not opened.

- The tests were written first. They failed because the feature did not exist. Three gaps found in a later review got their tests before their fix: the side limit of DeepSeek, a missing original, and message parts of another provider. One more test describes what already held: a swapped picture is not even opened.
- Eleven safety parts were undone one at a time. Every time at least one test failed.
- The whole route ran once on a generated Vietnamese chart with every network operation denied. The picture was looked at: it holds the chart and not the text above it.
- `7a61693` wrote a temporary database with two approved text previews. The new code read both as still approved. The old code refused a picture preview of the new code and created no task and no call.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_chart_pictures.py tests/test_gate.py tests/test_budget.py tests/test_ocr.py tests/test_documents.py tests/test_quality.py tests/test_conductor.py tests/test_database.py tests/test_worker.py tests/test_dashboard.py tests/test_benchmarks.py tests/security tests/integration`: 552 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, once, with a limit of 10 minutes: 691 passed, 0 failed, 2 deselected (live tests), in 199 seconds. Only documentation changed after this run.
- Not run: live, acceptance, recovery, mutation and stress tests. **No real picture was sent, so it is not known how well the model reads charts, or that DeepSeek accepts the request as its pages describe it.** The macOS program that shows the picture was replaced by a stand-in in the tests.

### Live smoke test (after the merge)

The checks above describe the state before PR #13 was merged into `main` as `e61110d`.

- One approved picture was sent to `deepseek-flash` on 2026-12-14. The call completed on its first attempt, without a retry.
- It used 1,011 input tokens and 6,207 output tokens. The recorded cost is $0.0078 (CNY 0.0529).
- This shows that DeepSeek accepts the request as it is built, and that the answer passes the check of its form.
- A visual comparison with the picture found the estimated medians broadly close, but the answer omitted most visible outliers.
- **The accuracy stays unverified.** This was one call and no measurement. It is not an accuracy pass.

## 2026-12-14 — Phase 3.4: a benchmark for chart pictures, and a place for outliers

Merged into `main` as `5627aaa` (pull request #15) and active since 2026-12-14; see the deployment below. Built on the branch `phase3.4-chart-accuracy-20261214`, which starts at `main` (`1a8844a`). No change to the approval gate, the limits, the caps, the settings, the database schema, the MCP tools or the dependencies.

### Measured first

- `benchmarks/chart_pictures.py` draws 30 charts with known values and scores answers to them. Commit `e3e6e92` holds it without any change to the product.
- Baseline, with a reader that makes no mistake: names, categories, printed and estimated values are all kept. Of the 12 box plots, 0 of 186 outliers and 0 of 312 box ends and whisker ends are kept. The answer had one number for each point and no field for anything else.
- The live smoke test fits this: the medians were there and most outliers were not.

### Built

- `orchestra/agents/chart_reader.py`: each point of a box plot has a `box` with both box ends, both whisker ends and the outliers. The fixed text explains how to read them. The finding shows them, and every box plot result says how many outliers the model reported and asks for a count of the marks.
- A box that is left out is shown as not reported. It does not cause another paid call. A box in the wrong form does, like any other malformed answer.
- With the same 30 charts the format now keeps 186 of 186 outliers and 312 of 312 box ends and whisker ends. Nothing else changed.

### Decisions

- Only the answer format was changed, because that is what the baseline shows. Whether the model reads outliers correctly is a different question and is still open.
- No rule compares the numbers of a box with each other. A wrong order could have been shown as a warning, but no measurement says that it happens.
- The maximum cost of one attempt rose from $0.0784 to $0.0786, because the fixed text is 825 bytes longer. A picture request approved before this change and not sent yet needs a new preview.

### Checks (commands and results)

Everything ran in a separate copy of the repository with generated pictures and a mock provider. No provider was called. The production database was not opened.

- `.venv/bin/python -B -m benchmarks.chart_pictures`, with every network operation denied: the results above. The baseline was produced again from its commit and was identical.
- The tests of the scoring and of the new format were written first and failed. Ten parts were then undone one at a time. Nine were caught at once; for the tenth, one reported mark that covers two true ones, a test was added.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_chart_pictures.py tests/test_chart_benchmark.py`: 159 passed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, with a limit of 10 minutes: 733 passed, 0 failed, 2 deselected (live tests), in 156 seconds. Only documentation changed after this run. An earlier full run had the same result; after it only the made-up subject of some charts was changed.
- Not run: live, acceptance, recovery, mutation and stress tests. **The accuracy of DeepSeek was not measured, before or after.** That needs real calls, which only the owner can approve.

### Deployed

- PR #15 merged into `main` as `5627aaa`. The project folder was fast-forwarded to that commit at 10:25:08 on 2026-12-14 and was clean.
- Claude Desktop was restarted. Its two MCP server processes started at 10:29:36 and 10:29:39, and `storage/orchestra.log` records both servers starting at 10:29:39. No older server was left running.
- Both run the program in the `.venv` of the project folder, which takes its code from that folder. It imports `orchestra/agents/chart_reader.py` when it starts. Python wrote the compiled file of that module at 10:29:38, during the start. It is identical to the source at `5627aaa`, compiled again for the comparison.
- The evidence is the start times and the files. The server reports a fixed version number (0.2.0) and no commit, and the MCP tools look the same before and after this change, so the list of tools alone cannot show it.
- No migration was needed. No picture was previewed, and no provider was called. **No real call has tested the new box plot format, so the accuracy of DeepSeek is still unmeasured.**

## 2026-12-14 — Phase 3.4: the box plot format measured with DeepSeek

Built on the branch `phase3.4-boxplot-accuracy-20261214`, which starts at `main` (`be363b9`). Only the benchmark, its tests and documentation changed. No change to the product code, the fixed text, the approval gate, the limits, the caps, the settings, the database schema or the dependencies.

### Built

- `benchmarks/chart_pictures.py --small`: four synthetic box plots with 34 boxes and 91 outliers, with one to three series, printed and unprinted medians, and English and Vietnamese labels. Every number is on a whole percent of the axis. The 30 charts and their result did not change (`e376accfefec`).
- A table that counts, for each part of a box, exact numbers, omissions and the size of the error apart. An outlier counts as exact, close, omitted, misread or invented.

### Measured

- `PHASE3_PLAN.md` section 3.4 has the results. In short: 80 of 170 medians, box ends and whisker ends exact and 160 within 2% of the axis; 66 of 91 outliers found. With one or two series 51 of 55 were found, with three series 15 of 36.
- Nothing was fixed. One call for each picture does not show why three series are harder.

### The calls

- The owner approved every picture in Terminal. Four calls to `deepseek-flash`, each completed on its first attempt, outside peak hours.
- They used 3,380 input tokens without the cached ones and 59,333 answer tokens. The recorded cost is $0.0361 (CNY 0.246) in total. The longest answer, for three series, had 32,178 tokens.
- The requests were made in a separate storage folder with the same settings, because the production database was not to be changed. The daily cap of production therefore did not count them.

### Checks (commands and results)

- The tests were written first and failed. Nine parts of the new scoring were then broken one at a time, and the tests noticed every one. One test takes a picture the whole way from the import to its score with a mock provider.
- All 352 known positions that were checked have a drawn mark in the pictures.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, once, with a limit of 10 minutes: 739 passed, 0 failed, 2 deselected (live tests), in 109 seconds. Only documentation changed after this run.
- Not run: acceptance, recovery, mutation and stress tests.

## 2026-12-14 — Delegation benchmark for Claude Desktop, built offline

Built on the branch `claude-desktop-benchmark-20261214`, which starts at `main` (`16b1a6b`). Only a benchmark, its tests and documentation were added. No change to `orchestra/`, the prompts, the settings, the caps, the database schema or the dependencies. **No run in Claude Desktop was made, no provider was called, and there is no result.**

### Built

- `benchmarks/cold_store.py`: four made-up sources, the question, the answer form and a key with 22 checks.
- `benchmarks/delegation.py`: the two prompts, a guide for one run by hand in Claude Desktop, and the scorer. It reads the database of the server without writing to it.
- `DELEGATION_BENCHMARK.md`: the steps, the conditions for accepting the workflow, and what cannot be measured.
- `tests/delegation_stub.py`: the real MCP server with simulated DeepSeek answers, for the tests.

### Decided

- Both runs are made by hand. An earlier draft, which was never committed, used the `claude` command and an Anthropic API key. It was dropped, because another program than Claude Desktop is not the workflow that this project is for.
- The tokens and the cost of Claude are shown as "not itemized". Claude Desktop runs on a subscription, and Orchestra does not see its tokens.

### Added after the first review

- The prompt of the delegated run now describes the intended workflow: Claude reads and analyzes all the sources, decides on the split, delegates suitable parts, reviews the results and assembles the answer.
- The guide asks for the used percentage and the reset of the 5-hour session in Settings > Usage before and after each run, and saves them with the time. The report shows the change as the displayed quota-use change, not as tokens or a cost.
- Two runs make a pair. A pair is marked as contaminated when its readings are not from one session, do not follow from each other, or when Claude was used for something else. The guide stops before a paid run when the pair is spoiled already. One valid pair is labelled as a pilot.

### Found on the way

- The evidence check compares a quote with the text that Claude sent to the worker, not with the original. A number that Claude copies wrongly can therefore become `sourced`. The benchmark counts this. Nothing was changed.
- `tests/acceptance/run_phase2_mcp.py` expects 14 tools, but the server has 15 since Phase 3.4. It was read, not run, and not changed.

### Checks (commands and results)

- The tests of the guide and the scorer were written first and failed. Then 28 parts were broken one at a time. Four breaks were not noticed: the mark for a run in which no worker finished, the mark for runs with different texts, the choice of the last answer in a reply, and one sentence of the question. Tests for these were added, and then all four were noticed.
- The same was done for the meter, the pairs and the guide after the review: tests first, then 32 breaks, and all of them were noticed.
- `.venv/bin/python -B -m pytest -v -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, with a limit of 10 minutes: 804 passed for the first version. After the review, once: 859 passed, 0 failed, 2 deselected (live tests), in 185 seconds. Only this line changed after the run.
- Not run: anything in Claude Desktop, and the acceptance, recovery and stress tests.

## 2026-12-15 — The MCP acceptance script expects 15 tools

Built on the branch `acceptance-tool-count-20261215`, which starts at `main` (`26ae55a`). Only `tests/acceptance/run_phase2_mcp.py` and this log changed. No change to `orchestra/`, the settings, the caps, the database schema or the dependencies.

### Changed

- The script expected the 14 tools from before Phase 3.4. It now also expects `preview_picture`, so 15 in all. The previous entry noted the gap.

### Checks (commands and results)

- `sandbox-exec -f isolated.sb .venv/bin/python -B tests/acceptance/run_phase2_mcp.py` in a separate clone, with a profile that denies outgoing connections and all access to the production `storage/`: 24 PASS, 0 FAIL, 15 tools listed. The script used its own root under `acceptance/phase2/roots/` and the simulated provider. The hash of the production database was the same before and after. The tracked `evidence/mcp.json` that the run rewrote was restored.
- `.venv/bin/python -B -m pytest -q -p no:cacheprovider -o faulthandler_timeout=120`, the whole offline suite, once: 859 passed, 0 failed, 2 deselected (live tests), in 245 seconds. Only this log changed after the run.
- Not run: `run_phase2_scenarios.py`, and the recovery, mutation and stress tests.
