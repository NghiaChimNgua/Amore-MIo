# Phase 6 plan: local dashboard

The earlier documents name Phase 6 but do not specify it. `README.md` says "dashboard", `IMPLEMENTATION_LOG.md` says that launchd "arrives with the dashboard", and `orchestra/database.py` was written so that a dashboard in another process can read the database. This file is the specification.

**Status: built, merged (pull request #7) and in use since 2026-12-14.** Tests use isolated folders and made-up data. The page was opened once on the production data and showed the expected projects, tasks and calls.

## Goal

One page in the browser that answers four questions without typing a command for each:

1. Does something wait for my decision?
2. What is running, and what failed?
3. How much of today's spend caps is left?
4. What was sent to a cloud provider lately, and what did it cost?

The page only reads. Every decision stays in Terminal, where it is today.

## Owner's policy

80% output quality and speed, 20% cost. Nothing here changes a model, its effort, the number of workers, the retries, a cap, the exchange rate, a document limit, the approval gate or a price. The dashboard makes no provider call, so it costs nothing.

## Scope

In scope:

- `orchestra dashboard`, a command that serves one page on `http://127.0.0.1:8765/`. Started in Terminal, it also opens the page in the default browser.
- A simple way to stop it: type `q` in its Terminal window and press Return. Control-C also works. Command-C is not used, because it copies text in Terminal.
- A store that cannot write (`ReadOnlyStore` in `orchestra/database.py`), with the queries the command line already uses.

Not in scope:

- Any button, form or address that changes something.
- A schema change, a new setting or a new dependency.
- Names, titles, goals, answers and document text, also behind a switch (see "For the owner").
- Filters, a page per project, charts and automatic reloading.
- A start at login through launchd (see below).
- Benchmarks (Phase 7).

## What the page shows

| Section | Content | Source |
|---|---|---|
| Waiting for you | Held results and document previews without a decision, each with the Terminal command that decides it | `tasks`, `document_previews` |
| Daily spend caps | Cap, spent, reserved and left for each project with a billable call today | `budget.overview` |
| Tasks by status | Number of tasks in each status | `tasks` |
| Projects | The newest 50: number of plans, documents and tasks | `projects` and counts |
| Latest tasks | The 50 that changed last: status, attempts, and how many findings are sourced, unverified and unsupported. A dash means that no finding was checked, for example before Phase 4 | `tasks`, `findings` |
| Latest cloud calls | The last 20: provider, model, purpose, status, tokens, cost, duration | `api_calls` |
| Usage since the start | Totals per model | `Store.usage_summary` |

The page also shows the mode, the schema version and the time at which it was read.

It does not show names, descriptions, goals, titles, task keys, instructions, context, answers, findings, quotes, reports, error texts, file names, file paths, document text, hashes, request numbers, computer names, process numbers or audit details. These can repeat a document, hold text that a model or a provider wrote, or describe this Mac. The queries name their columns, so these fields are not loaded for the page. The only message from the program itself is a wrong cap or exchange rate, which is a fixed text.

## Security rules

| Risk | Rule |
|---|---|
| Another computer opens the page | The server listens on `127.0.0.1` only. The address is fixed in the code. There is no option or setting for it |
| A website that is open in the browser reads the page under a name that it points to this Mac (DNS rebinding) | A request whose `Host` is not `127.0.0.1` or `localhost` with the right port gets 403 |
| A website puts the page in a frame, or uses it as a resource | `frame-ancestors 'none'` and `Cross-Origin-Resource-Policy: same-origin` |
| The page changes data | The connection is opened with SQLite's `mode=ro`, so SQLite refuses every write. Only `GET /` is answered |
| The dashboard upgrades the database of a running server | `ReadOnlyStore` never creates or upgrades a database. It refuses one with another schema version |
| Stored text runs as HTML or as a script | Every value is escaped. The page has no script, and its Content-Security-Policy allows none |
| An error message shows a path or a stored value | The page shows a fixed text. The details go to the Terminal window |
| Keys | The dashboard does not read the Keychain or the key variables, and it does not run the health checks, which do |
| The browser keeps a copy | `Cache-Control: no-store` |

## Failure cases

| Case | Result |
|---|---|
| No database yet | The command stops with a message. Nothing is created |
| The database has another schema version | The command stops with a message. Nothing is upgraded |
| The port is in use, for example because the dashboard already runs | The command stops, and names the address to open and `--port` |
| The browser does not open | The server runs, and the address is in the Terminal window |
| Something other than `q` is typed | The server goes on, and the command repeats how to stop it |
| The command runs without a keyboard, for example from a script | It does not wait for `q`. Control-C or ending the process stops it |
| The database or a configuration file becomes unreadable later | 503 with a fixed text. The next reload tries again |
| A cap or the exchange rate is invalid | The page shows the same message as `orchestra usage` in that row |
| Claude Desktop or the MCP server stops | The page goes on, because it reads the database file |

## launchd

**Not included.** The project says only that launchd "arrives with the dashboard". It does not say what should start, when, or how it is stopped and removed. A safe version needs these decisions and tests first:

1. **What starts.** Only the dashboard. Claude Desktop starts the MCP server and its worker pool, and that must stay so.
2. **The entry.** Its name, the absolute path of the virtual environment, what happens after the folder is moved, and where output goes without paths or stored text in it.
3. **The life cycle.** Install, start at login, stop, restart after a crash with a limit, and remove, with the state before it restored.
4. **The test.** `launchctl` works on the real login session of this Mac, not on an isolated folder. A full test includes a logout or a restart.

Point 4 cannot be tested here without changing the Mac that runs the production servers. The page is also useful without it: it only has to run while someone looks at it. This is a separate follow-up.

## Assumptions

1. "Raw untrusted text" includes project names, plan goals and task titles. Claude or a document can be their source, and `orchestra/cli.py` already treats them as untrusted. The page therefore shows ids such as `TASK-1a2b3c4d`, which is also what the Terminal commands take.
2. One person uses this Mac. The page has no login (see the limits).
3. One page is enough for the present number of projects and tasks.
4. Reloading by hand is enough. A page that reloads itself would also move while it is being read.
5. Times are shown in this Mac's time zone, like the day of the spend caps.
6. Port 8765 is free on most Macs. `--port` changes it.

## Acceptance criteria

- [x] The page shows held results, waiting previews, caps, task counts, projects, latest tasks, latest calls and usage from the existing tables.
- [x] The server listens on the loopback address only, and no option changes that.
- [x] A request with another `Host`, another path or another method gets no data.
- [x] No text from the fields listed above reaches the page.
- [x] The dashboard cannot write to the database, and creates and upgrades none.
- [x] The command changes no file of the project. SQLite's own `-wal` and `-shm` files are the exception (see the limits).
- [x] No provider call, no Keychain access, no script, and nothing loaded from another address.
- [x] An error shows no path and no stored text.
- [x] No schema change, no new dependency, and the MCP tools stay the same.
- [x] The page is readable on a narrow window, in light and dark mode, and without colour.

## Known limits

- **There is no login.** Every program and every user account on this Mac can open the page while it runs. It shows ids, states, times, models and costs, no content. Stop it with `q` and Return when you do not need it.
- The page is a picture of one moment. The sections are read one after another, so a task that changes in between can appear in two states.
- A preview can be out of date, for example after a price change. The page does not check this, because the check reads the document text. `orchestra approve` says so.
- While nothing else has the database open, reading it can leave SQLite's helper files (`orchestra.db-wal`, empty, and `orchestra.db-shm`) next to it. They hold no changes. The next program that writes removes them.
- Costs are the same estimates as in `orchestra usage`, not the provider's bill.
- Started in the background of a Terminal window with `&`, the command is suspended by the shell, because it waits for `q`. Give it no keyboard in that case: `uv run orchestra dashboard < /dev/null &`.

## For the owner

**Should the page show names and titles?** Ids are hard to recognise, and `orchestra projects` has to translate them. Names could be shown as plain text, shortened and escaped, when you start the page with an extra option. They are left out because they can repeat words from a document, and because the page has no login.
