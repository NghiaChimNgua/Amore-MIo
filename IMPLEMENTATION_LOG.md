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

Built on an uncommitted draft (`orchestra/documents.py`, migration 4, two MCP tools, dependencies, `PHASE3_PLAN.md`). Awaiting review.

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
- Not run: live provider tests, and the acceptance and recovery harnesses. `run_phase2_mcp.py` now expects 11 tools; that edit is untested.

### Note for deployment

The next start of the MCP server or any `orchestra` command in this folder migrates the production database to v4. Back it up and finish the review first.

## 2026-12-13 — Phase 3.2: local OCR

Awaiting review. No schema change: migration 4 is deployed and its tables already hold confidence, warnings and metadata.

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
