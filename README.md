# AI Orchestra

A personal multi-agent research runtime for macOS. Claude Opus conducts. DeepSeek workers execute delegated tasks. A local Python runtime keeps every project, task, result, token count and cost in SQLite, independent of any chat history.

**Status: Phases 1–2 (core infrastructure, agent orchestration), Phase 3.1 (local document import and extraction), Phase 3.2 (local OCR), Phase 3.3 (local extraction of tables and charts), Phase 3.4 (charts that exist only as a picture), Phase 3.0 (approval for document text, and hard daily spend caps for every billable call), Phase 4 (evidence registry and quality gate), Phase 5 (cost tuning: DeepSeek's off-peak rate), Phase 6 (local dashboard, without a start at login) and Phase 7 (offline benchmarks of the local parts).** Working today: persistent storage, both provider adapters, the Claude Desktop MCP server, mode switching, Keychain secrets, health checks, plans with task dependencies, a parallel worker pool with retry and crash recovery, the api-mode conductor, the CLI, local import and text extraction for PDF, DOCX, XLSX and PPTX, local OCR for scanned PDF pages, JPEG and PNG, tables with rows and columns from PDFs and scans, chart values from Office files, chart values from a picture that you approve (a first measurement with four synthetic box plots; accuracy on real charts unverified), a local check of the evidence for every finding, a read-only status page in the browser, offline benchmarks, and 859 offline tests.

## Requirements

- macOS on Apple Silicon (tested on macOS 26, M3, 16 GB)
- [uv](https://docs.astral.sh/uv/) (`brew install uv`). It installs Python 3.12 into the project if needed.
- A DeepSeek API key. An Anthropic API key only for `api` mode.

## Install

```bash
cd <this folder>
uv sync                       # creates .venv and installs dependencies
uv run orchestra init         # creates storage/ and the database
```

Add `alias orchestra="uv run --project <this folder> orchestra"` to `~/.zshrc` to call it from anywhere.

## API keys (macOS Keychain)

Never paste keys into a chat or a config file. Store them in the Keychain:

```bash
uv run orchestra secrets set deepseek     # prompts with hidden input
uv run orchestra secrets set anthropic    # only needed for api mode
uv run orchestra secrets status
```

`security` asks for the key itself, so it never reaches the shell history or the process list. An environment variable (`DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`) takes precedence over the Keychain. In `api` mode with no Anthropic key stored, the Anthropic SDK falls back to an `ant auth login` profile.

## Modes

| Mode | Conductor | Billing |
|---|---|---|
| `desktop` (default) | Claude Desktop, through your Claude subscription. Claude calls this runtime's MCP tools. | DeepSeek per token. The runtime never calls the Anthropic API. |
| `api` | The runtime calls Claude Opus through the Anthropic API. | Anthropic and DeepSeek, both per token. |

```bash
uv run orchestra mode          # show
uv run orchestra mode api      # switch (comments in settings.yaml are kept)
ORCHESTRA_MODE=api uv run orchestra ...   # one command only
```

Only one conductor is active at a time. In `desktop` mode the Claude API adapter refuses to send requests. In `api` mode the MCP server refuses to delegate. Projects, tasks and history stay the same across a switch.

A Claude subscription does not include API credit: the two are billed separately.

## Connect Claude Desktop (desktop mode)

```bash
uv run orchestra mcp-config             # print the entry
uv run orchestra mcp-config --install   # add it to Claude Desktop's config (a timestamped backup is made first)
```

Then quit and reopen Claude Desktop. It starts `orchestra mcp` on demand. That process also runs the worker pool in the background, so queued tasks keep running between tool calls while Claude Desktop is open, and resume when it reopens. Server logs: `~/Library/Logs/Claude/mcp-server-ai-orchestra.log` and `storage/orchestra.log`.

MCP tools:

| Tool | What it does |
|---|---|
| `orchestra_status` | Health checks, mode, token and cost totals |
| `create_project`, `list_projects`, `list_plans` | Persistent projects and their plans |
| `submit_plan` | Queues up to 12 tasks with dependencies; returns at once |
| `get_plan` | Plan state and full results of finished tasks; waits up to 40 s for the plan to settle |
| `delegate_task` | One task: queues it and waits up to 40 s for the result |
| `cancel_plan` | Cancels tasks that have not started |
| `get_task` | Full record of one task |
| `get_evidence` | A task's findings, their evidence and where each piece comes from; read only |
| `import_document` | Imports one PDF, DOCX, XLSX, PPTX, JPEG or PNG from the inbox, by filename; returns file facts, never the text |
| `list_documents` | File facts and parser warnings for a project's documents; never the text |
| `preview_document` | Prepares one request to send document text to DeepSeek or Claude Desktop: destination, parts, size, fingerprint, cost. Sends nothing |
| `preview_picture` | Prepares one request to send a region of a PDF page, JPEG or PNG to DeepSeek, to read a chart. Sends nothing and returns no picture |
| `send_document` | Carries out a preview that the owner approved in Terminal, if nothing changed and the limits and the daily cap allow it |

Waits stop at 40 s so that tools return within 45 s, below the usual MCP client timeout; for longer work Claude calls `get_plan` again. The server has no shell or delete tools, and reads files only from the document inbox. Workers have no web or file access either: Claude must pass the source material a task needs as `context`.

Example prompt in Claude Desktop: *"Create an Orchestra project 'EV battery supply chain'. Plan three tasks: lithium refining capacity by country, cathode material price trends 2020–2025, and a supply-risk assessment that depends on the first two. Wait for the plan, then synthesise."*

## Health and inspection

```bash
uv run orchestra health            # offline checks (free)
uv run orchestra health --online   # also pings DeepSeek /models and, in api mode, the Anthropic Models API (free)
uv run orchestra projects
uv run orchestra plan PRJ-xxxxxxxx    # a project's plans
uv run orchestra plan PLAN-xxxxxxxx   # one plan's tasks, statuses, attempts and errors
uv run orchestra cancel PLAN-xxxxxxxx
uv run orchestra approve PRV-xxxxxxxx # read the exact text or see the exact picture of a preview, then approve or decline it
uv run orchestra review               # results that the quality gate holds
uv run orchestra review TASK-xxxxxxxx # one task's findings and evidence; for a held one, accept, retry or cancel
uv run orchestra work                 # run queued tasks from the terminal until none are left
uv run orchestra tasks PRJ-xxxxxxxx --status FAILED
uv run orchestra logs -n 30        # audit log and every cloud call
uv run orchestra dashboard         # a read-only status page on this Mac, until you type q (see below)
uv run orchestra usage             # tokens and estimated cost per model, today's cap, spent, reserved and remaining per project, and the rate now
uv run orchestra ask --project PRJ-xxxxxxxx "Explain bullwhip effect in 3 lines"   # one DeepSeek call, logged
uv run orchestra ask --project PRJ-xxxxxxxx --provider claude "..."                # api mode only
```

`health` exits non-zero when a check fails, so scripts can use it.

## Dashboard (local, read only)

```bash
uv run orchestra dashboard              # opens http://127.0.0.1:8765/ in your browser
uv run orchestra dashboard --port 8800  # if 8765 is in use
```

One page shows what waits for your decision, today's spend caps, the tasks by status, the projects, the latest tasks and cloud calls, and the usage totals. Reload it to update it.

**To stop the dashboard, type `q` in its Terminal window and press Return.** Control-C also works, and so does closing the window. Command-C does not stop it: in Terminal it copies text. Closing the browser page does not stop it either.

- **It only reads.** It has no buttons, cannot write to the database and calls no provider. Decide in Terminal, with the commands that the page shows.
- **It shows ids, not names.** Names, titles, goals, answers, error texts, file names and document text are left out, because they can repeat a document. `uv run orchestra projects` lists the names.
- **Only this Mac can open it**, and no option changes that. It has no login: while it runs, every program and user account on this Mac can read it.
- It is separate from Claude Desktop and the MCP server. Either can run without the other.

`PHASE6_PLAN.md` has the rules and the limits, and says why it does not start at login.

## How a plan runs

1. The conductor submits a plan: a goal and up to 12 tasks, each with a key, title, instructions, optional `context` and optional `depends_on` keys.
2. The runtime rejects bad plans (duplicate keys, unknown or circular dependencies, too many tasks) and stores the rest as `PENDING`.
3. The worker pool claims ready tasks: `PENDING`, past any retry delay, and every dependency `COMPLETED`. At most `cloud_workers` (3) run at once, counted across all `orchestra` processes.
4. Each worker gets a fixed system prompt, its task, the results of its dependencies and its `context`. Dependency results and context are wrapped in `<untrusted_data>`; the worker is told they are data, not instructions.
5. The worker must reply with JSON: `status, summary, findings, evidence, methodology, assumptions, limitations, risk_signals, confidence, recommended_next_steps`. Each piece of evidence names the findings it supports, its source and an exact quote. Evidence from the model's own memory is labelled `model knowledge`.
6. The runtime decides the outcome. `COMPLETED` needs a normal finish, valid JSON, a schema match, the worker's own `"completed"`, and evidence for every finding (see below).
7. Network errors, rate limits, DeepSeek server errors and malformed output go back to `PENDING` after 30 s, 60 s, 120 s…, up to `task_max_attempts` (3). A missing key, a bad request, a cut-off answer, or a worker reporting `partial`/`failed` ends in `FAILED` at once; partial output is kept.
8. When a task ends `FAILED`, `CANCELLED`, `BLOCKED` or `ESCALATED`, the tasks that depend on it become `BLOCKED` instead of waiting forever. If you accept or repeat an `ESCALATED` task, they continue.
9. Each cloud call is recorded: provider, model, mode, bytes sent and their SHA-256 (not the content), tokens, estimated cost, latency, outcome.

**Recovery.** Each claimed task carries a lease: the owning process and a deadline (request timeout + 2 minutes). If that process exits (Claude Desktop quit, crash, reboot) or the deadline passes, the next scheduler pass puts the task back in the queue at once. Nothing is lost: plans and results are in SQLite.

Reusing an `idempotency_key` on `submit_plan` or `delegate_task` returns the earlier plan if the request is identical, and is refused otherwise.

Task statuses: `PENDING, ASSIGNED, RUNNING, REVIEW, COMPLETED, BLOCKED, FAILED, ESCALATED, CANCELLED`. Allowed transitions are enforced in `orchestra/database.py`. `COMPLETED` and `CANCELLED` are final. A result waits in `REVIEW` while its evidence is checked, and in `ESCALATED` until you decide.

## Evidence and the quality gate

Before a task is `COMPLETED`, the runtime compares its findings with what the task was given. This runs on this Mac, calls no model and costs nothing. It is separate from the approval for document text.

| State of a finding | Meaning |
|---|---|
| `sourced` | Its quote is, word for word, in the document part or context that it names, or is a quote that an earlier task took from there |
| `unverified` | It rests on model knowledge, was read from a picture, or rests only on what an earlier task concluded |
| `unsupported` | It has no evidence, or the quote or its source could not be found |

- A result with an `unsupported` finding, or with no finding, becomes `ESCALATED`. Claude sees it with that label but cannot accept it. Run `uv run orchestra review TASK-xxxxxxxx` and type `accept`, `retry` (a new paid call) or `cancel`.
- Accepting does not change the labels.
- **`sourced` does not mean true.** It means that the quote exists. Whether the finding follows from it needs a reader.
- A finding of an earlier task is no source for a later one, also when it is right. `unverified` holds nothing: the task is still `COMPLETED`.
- A finding that something is missing from a document has no quote. It is held, or `unverified` if the worker names model knowledge as its source.
- For document evidence, the registry leads to the file, its SHA-256, the page, cell or region, and the OCR confidence and warnings.
- Results from before Phase 4 have no labels.

`PHASE4_PLAN.md` has the rules, the failure cases and the limits. `PHASE4.1_PLAN.md` explains why a finding is no source.

## Import documents (local only)

1. Put a PDF, DOCX, XLSX, PPTX, JPEG or PNG in `storage/documents/inbox/`.
2. In Claude Desktop, ask: *"Import report.pdf into project PRJ-xxxxxxxx."*

Local parsers extract the text with its source location (page, paragraph or table, sheet and cell, slide and shape) into SQLite. Importing sends nothing to Claude, DeepSeek or any other service. The inbox file stays where it is; a copy named by its SHA-256 goes to `storage/documents/originals/`.

- Spreadsheet formulas and the values Excel stored for them are kept separately. Nothing is calculated.
- Importing the same content twice into one project returns the first record.
- Encrypted, malformed, oversized and unsupported files are refused and leave no record. Limits are in `config/settings.yaml`.
- Parts that are not read (for example headers, or pictures in Office files) are listed as warnings.

**OCR.** Images, and PDF pages without digital text, are read by Apple Vision on this Mac, in Vietnamese and English. Each text region is stored with its position and a confidence from 0 to 1.

- Check numbers and names against the original. OCR can be wrong even at confidence 1.0. Low-confidence, very small and unreadable text carries a warning.
- **Pictures on a PDF page that also has digital text are not read.** The import warns how many such pages there are.
- Split scans of more than about 60 pages: extraction stops after 30 s and refuses the file.

**Tables and charts.** Tables in PDFs and scans are rebuilt from their lines and text positions, next to the plain text of the page. Charts in Word, Excel and PowerPoint files give their stored values.

- Check every rebuilt table against the original. In tests on clean pictures, about 1 number in 1,000 was wrong without any sign. In small print, OCR often reads a comma as a period.
- `[unreadable]` marks a cell whose text could not be read. An empty cell is empty in the original too, as far as the import can tell.
- The import lists the pages where a table was unclear, where a drawing was not read, and the pages that were not searched because it would take too long.
- **The import does not read charts in PDFs, scans and pictures.** Import the Excel or PowerPoint file instead where you have it. Otherwise see [Read a chart from a picture](#read-a-chart-from-a-picture).
- A document imported earlier does not change. To get its tables and charts, import it into another project.

See `PHASE3_PLAN.md` for what is built and what remains.

## Daily spend caps

Each project has two hard caps per day, set in `config/settings.yaml`. The day is this Mac's calendar day.

| Provider | Cap per project and day | Setting |
|---|---|---|
| DeepSeek | CNY 20.00 | `deepseek_project_day_limit_cny` |
| Anthropic API (api mode) | USD 10.00 | `anthropic_project_day_limit_usd` |

- **Every billable call counts:** ordinary tasks, document tasks, `ask`, retries and calls still running.
- Before a call is sent, the most it can cost is reserved. If that does not fit, nothing is sent and the task ends in `FAILED`. The real cost replaces the reservation when it is known.
- DeepSeek charges half outside its peak hours (01:00–04:00 and 06:00–10:00 UTC, Monday to Friday). The reservation is always at the full price. The recorded cost is halved only if the whole call, with five minutes before and after it, was outside those hours. No task waits for a cheaper hour.
- A call that was cut off, timed out or answered with an error keeps its reservation until midnight, because its cost is unknown. Nothing is reserved when the connection failed, the key is missing or the key was rejected.
- A call without an existing project is refused. For work that belongs to no project, create one project for it and use that.
- Costs are recorded in USD and converted at `usd_to_cny_rate` (6.82 CNY per USD). The rate is never fetched. A missing or invalid cap or rate refuses the calls.
- **Claude Desktop is a subscription.** It is not billed per call, so no cap counts or limits it. Text released to it is recorded as `non-metered`.
- `uv run orchestra usage` shows what is spent, reserved and left. Claude sees the same through `orchestra_status`.

The caps count estimates at list prices, not the providers' invoices. They are per project: a new project starts with its own allowance. `PHASE3_PLAN.md` section 3.0 and `PHASE5_PLAN.md` list the assumptions and limits.

## Send document text to a model

**Every send needs your approval and must fit both document limits** in `config/settings.yaml`, in USD: $2.00 per document task including its retries, and $10.00 per project and local calendar day for all document sends together. A DeepSeek send must also fit the daily DeepSeek cap above, which is lower (CNY 20 is about $2.93). Ordinary tasks do not count towards the document limits. Empty either limit to switch sending off. `PHASE3_PLAN.md` section 3.0 explains what the numbers allow.

1. Ask Claude for a preview: *"Preview pages 3 and 4 of DOC-xxxxxxxx for DeepSeek: summarise the payment terms."*
2. Read and approve it yourself in Terminal. Claude cannot do this step.

   ```bash
   uv run orchestra approve PRV-xxxxxxxx
   ```

   The command always shows the exact text first, one screen at a time (Enter goes on), then the destination, model, parts and cost. Only after the last screen does it show the code that approves. Type `no` at any prompt to decline or withdraw. It refuses to run if its input or output is not a terminal.
3. Ask Claude to send it.

- The approval covers that exact request. If the content, instructions, model, price, a limit, a cap or the exchange rate changes, it is refused and needs a new preview.
- The maximum cost must fit both limits before anything is sent. Every DeepSeek attempt and every release to Claude Desktop counts, at its real cost when known and otherwise at its maximum. For Claude Desktop the amount is the value of the text at API prices, not a charge.
- A DeepSeek answer can quote the document and returns to Claude Desktop. **Text approved for Claude Desktop is out of this program's control:** Claude can reuse it later in that conversation, in another one, or in a tool call. No limit or cap prevents that.

Priority for document work: 80% quality and speed, 20% cost. Tasks use the full worker model and answer length; savings come from sending only the parts a task needs.

### Read a chart from a picture

1. Ask Claude for a preview, and say where the chart is: *"Preview the chart in the lower half of page 3 of DOC-xxxxxxxx."* This works for PDF pages, JPEG and PNG. For a chart that is a picture in an Office file, export the page or slide as PDF first.
2. Run `uv run orchestra approve PRV-xxxxxxxx`. It opens the exact picture that would be sent. Check that it shows the chart and nothing else, then go on to the code.
3. Ask Claude to send it.

- Only that region goes to DeepSeek, with a fixed text: no file name and no other part of the page. The same limits and the same daily cap apply. One attempt can cost $0.08 at most.
- Each value is marked as `printed`, `estimated` or `unreadable`, and every finding is `unverified`. **Compare the values with the picture.** In a first measurement with four synthetic box plots, DeepSeek found 51 of 55 outliers in charts with one or two series, but only 15 of 36 in a chart with three. The accuracy on real charts is unverified.
- For a box plot, the result gives the median, the box, the whiskers and every outlier that the model reported. Count the marks in the picture: a model can miss some, or give them to the box beside it.
- `PHASE3_PLAN.md` section 3.4 has the rules, the cost assumptions and the limits.

## API mode: one command

```bash
uv run orchestra mode api
uv run orchestra run "Assess lithium supply risk for EU battery makers to 2030" --project PRJ-xxxxxxxx
```

Claude plans (structured JSON output), the worker pool runs the plan, then Claude writes a Markdown report from the results to `storage/outputs/PLAN-xxxxxxxx.md` (also stored in the database). Both Claude calls and every DeepSeek call are billed per token. Claude gets the state of every finding, but the report itself is not checked.

## Configuration

- `config/settings.yaml`: mode, data directory, timeouts, retries, worker pool size, attempts per task, tasks per plan, document size limits, daily spend caps and exchange rate, document limits, minimum free disk.
- `config/models.yaml`: conductor, worker and vision models, provider URLs, prices, DeepSeek's peak hours and off-peak rate.

Current defaults: conductor `claude-opus-5-5` at effort `high` with server-side refusal fallback on; worker `deepseek-v4-pro` with reasoning effort `high`; charts in pictures `deepseek-flash` with reasoning effort `high`. Prices and peak hours were checked on 2026-12-13 and are never fetched: check them again when a provider announces a change. `PHASE5_PLAN.md` lists the sources.

Every distinct configuration is stored once in the `config_versions` table.

## Data

Everything lives in `storage/` (set `data_dir` to move it):

- `storage/orchestra.db`: SQLite in WAL mode. Tables: `projects`, `plans`, `tasks`, `task_deps`, `api_calls`, `audit_log`, `config_versions`, `documents`, `document_units`, `document_previews`, `findings`, `evidence`, `finding_evidence`. Schema migrations are numbered and applied automatically, one process at a time.
- `storage/outputs/`: reports written in api mode.
- `storage/documents/`: `inbox/` for files to import, `originals/` for stored copies, `pictures/` for the chart pictures of previews. Extracted text is in the database.
- `storage/orchestra.log`: runtime log.

Back up by copying `storage/` while no `orchestra` process is writing.

## Tests

```bash
uv run pytest                 # 859 offline tests, no network, no cost
uv run pytest -m live         # real DeepSeek and Claude calls (a few cents); needs keys
```

Layout: unit tests in `tests/`, the real MCP server over stdio in `tests/integration/`, P0 security properties in `tests/security/`, paid calls in `tests/live/`.

## Benchmarks (offline)

```bash
uv run python -m benchmarks                   # about 2 minutes, stops by itself after 5
uv run python -m benchmarks --out result.json # also keep the result
uv run python -m benchmarks.chart_pictures    # what the answer format for chart pictures keeps
```

Measures how exactly and how fast this Mac reads text, scans, tables and stored chart values, and whether the evidence check holds false quotes. It makes its own files, works in a temporary folder, calls no provider and does not open your database.

`PHASE7_PLAN.md` says what each number means, what the results of 2026-12-14 were, and what they do not establish: they come from clean, made-up pages, so real documents can be worse, and they say nothing about the answers of DeepSeek or Claude. Compare two results only when both show the same `inputs_sha256`. The last command also writes its 30 generated charts and scores real answers to them; `PHASE3_PLAN.md` section 3.4 says how, and why its own result is not the accuracy of DeepSeek.

`uv run python -m benchmarks.delegation` guides a comparison of Claude Desktop with and without the DeepSeek workers on a small made-up task, with readings of the session meter in Settings > Usage, and scores it. A person makes both runs by hand in Claude Desktop, and the delegated run is paid. No run has been made yet. `DELEGATION_BENCHMARK.md` has the steps, and says what the comparison cannot measure.

## Project layout

```
config/                  settings.yaml, models.yaml
orchestra/
  cli.py                 the `orchestra` command
  config.py              load, validate, switch mode
  secrets.py             env var, then macOS Keychain
  database.py            SQLite schema, migrations, task state machine, atomic claiming
  health.py              health checks
  dashboard.py           read-only status page on the loopback address
  planner.py             plan validation (dependency graph), submit, wait, cancel
  orchestrator.py        worker pool: parallel runs, blocking, crash recovery
  conductor.py           api mode: Claude plans, workers run, Claude synthesises
  documents.py           document import: inbox, duplicates, storage
  gate.py                owner approval and limits for document text and pictures
  budget.py              hard daily spend caps per project and provider
  quality.py             evidence registry, check of every finding, the owner's decision on held results
  extraction.py          local parsers, run in a child process
  ocr.py                 local OCR with Apple Vision
  tables.py              rows and columns of tables in PDFs and scans
  charts.py              chart values from Office files
  agents/deepseek_worker.py      one worker: prompt, structured output, retry policy
  agents/chart_reader.py         question and answer check for a chart in a picture
  integrations/base.py           result type, cost estimate, call ledger
  integrations/claude_api.py     Anthropic API adapter (api mode only)
  integrations/deepseek_api.py   DeepSeek adapter
  integrations/claude_desktop_mcp.py   MCP server for Claude Desktop
benchmarks/              offline benchmark: made-up files, counts, recorded results
tests/
IMPLEMENTATION_LOG.md
```

The code is one `orchestra` package instead of top-level `core/`, `agents/`, and other folders: names like `core` collide with other installed packages, and data (`storage/`) stays apart from code. Modules from the original plan arrive in the phase that needs them.

If you move this folder, run `uv sync` again and then `orchestra mcp-config --install`, because the virtual environment and the Claude Desktop entry hold absolute paths.

In a folder synced by iCloud Drive (such as Documents with "Desktop & Documents Folders" on), keep the virtual environment out of iCloud. iCloud marks files inside dot-folders as hidden, and Python then skips the hidden `.pth` file that makes `orchestra` importable (`ModuleNotFoundError: No module named 'orchestra'`). iCloud skips any name ending in `.nosync`:

```bash
rm -rf .venv && UV_PROJECT_ENVIRONMENT=.venv.nosync uv sync && ln -s .venv.nosync .venv
```
