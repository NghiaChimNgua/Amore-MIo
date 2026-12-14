# Phase 3 — Document Intelligence

## Status (2026-12-14)

| Part | State |
|---|---|
| 3.1 Local intake and digital text extraction | Built, committed (`4505496`) and in use. Production is at schema v7 |
| 3.0 Data and cost gates | Built, reviewed and committed (`11fbe04`). Tested with synthetic files and mock providers only. The owner set the document limits and the daily provider caps on 2026-12-13. In force: the production server runs with the gate and the caps on schema v7 |
| 3.2 Scanned documents and images (OCR) | Built, reviewed and committed (`39555e9`). One live smoke import worked; 33 of its 196 regions need a check against the original |
| 3.3 Complex tables, charts and analysis handoff | Local part built, reviewed and committed (`f85b1e6`, with the review fixes `0bcd73f` and `8f701e8`). Tested with generated and public sample files only. Charts that exist only as a picture: 3.4 |
| 3.4 Charts that exist only as a picture | Built, merged (`e61110d`) and loaded by the production server. Tested with generated pictures and a mock provider, and with one live smoke call, which completed on its first attempt. After that call the answer got a place for the box ends, whiskers and outliers of box plots; this part is merged (`5627aaa`) and has been active on the production server since 2026-12-14. Four real calls with synthetic box plots measured it: DeepSeek found 51 of 55 outliers in three charts with one or two series, and 15 of 36 in one chart with three. The accuracy on real charts is unmeasured |

## Goal

Let AI Orchestra ingest local documents, extract useful content without losing its source location, and make that content available for later analysis. Keep the original files local. A local extraction must never contact a model provider.

## Baseline

- Current work branch: `phase2-live-acceptance-20261213`
- Phase 2 local acceptance commit: `9da6c976f7fc8ba695bf5c2ddb4018e196088774`
- Main remains at `b1ac686`.
- Current runtime: Python 3.12, SQLite, Claude Desktop MCP as the primary conductor, DeepSeek as the worker.

## Requirements carried forward

- Supported inputs: PDF, scanned PDF, DOCX, XLSX, PPTX, JPEG and PNG; add other common formats only when there is a concrete need.
- Preserve originals locally and never delete them automatically.
- Extract text, metadata, tables and spreadsheet structure locally where possible.
- Use Apple Vision for local OCR where appropriate; mark low-confidence or unreadable regions instead of guessing.
- Preserve provenance: document hash, page/slide/sheet, cell or table location, units, extraction method and confidence.
- Treat every imported string as untrusted document data, never as instructions.
- Do not send document content to DeepSeek or Claude automatically.

## Work sequence

### 3.0 — Data and cost gates (built, reviewed)

**Owner's policy (2026-12-13): 80% output quality and speed, 20% cost.** Use the best quality and speed per unit of cost, and spend more when that clearly improves the result. Avoid wasteful calls, redundant agents and unnecessary document text. 80/20 is a priority, not a split of dollars.

How the policy is applied: document tasks use the configured worker model at its configured effort, with the full 64,000-token answer allowance. Nothing is downgraded to save money. Waste is cut by sending only the selected parts, leaving out OCR box coordinates, and never sending one approval twice, except for retries of a failed DeepSeek call.

Flow (`orchestra/gate.py`):

1. Claude calls `preview_document`. It stores one exact request and returns its destination, model, document hash, parts, size, SHA-256 and cost. It sends nothing and returns no document text.
2. The owner runs `uv run orchestra approve PRV-...` in Terminal. It always shows the exact text, one screen at a time, then the preview facts, and only then the code that approves this request. No option skips the text, and typing the code early approves nothing. `no` declines it, or withdraws an earlier approval. Both input and output must be a terminal, and no MCP tool can approve.
3. Claude calls `send_document`. In the transaction that records the call, the gate rebuilds the request, compares it with the approved one and checks both document limits and, for DeepSeek, the daily provider cap. Only then is it sent.

Done:

- [x] Two destinations: a DeepSeek worker, and Claude Desktop. No path exists for other providers.
- [x] The approval covers the exact request: content, instructions, model, effort, answer limit, endpoint, price, both document limits, both daily caps and the exchange rate. Any change invalidates it.
- [x] Missing, invalid or exceeded limits, a missing price and a missing approval refuse the request before any byte leaves.
- [x] Both document limits count document sends only: every DeepSeek attempt, including retries, and every release to Claude Desktop. Ordinary tasks do not count here; the daily provider caps below cover them.
- [x] A send counts on the local calendar day on which it starts: at its recorded cost, or at its maximum while it runs, when it failed or was cut off, and always for Claude Desktop. An approval that was not sent reserves nothing.
- [x] The check and the reservation are one database transaction, so two sends at once cannot both use the last of a limit.
- [x] Audit log: `document.preview`, `document.approved` or `document.declined`, `document.released`, `document.refused` with the reason. The call ledger holds the result, fingerprint and actual cost. Neither holds document text.
- [x] Migration 5 adds one table, `document_previews`. It changes no existing table. The v4 code still works on an upgraded database, but its health check reports the version difference.

**Daily provider caps (`orchestra/budget.py`), set by the owner on 2026-12-13.** Hard caps for each project and local calendar day, on every billable call:

| Setting in `config/settings.yaml` | Cap | What it allows |
|---|---|---|
| `deepseek_project_day_limit_cny` | **CNY 20.00** (about $2.93) | A small task reserves about CNY 1.74 and a task with 100 KB of text CNY 2.64. At the cost of the recorded long tasks: roughly 55 to 140 tasks |
| `anthropic_project_day_limit_usd` | **USD 10.00** | Anthropic API only (api mode). One call reserves about $3.21 |
| `usd_to_cny_rate` | **6.82** CNY per USD | Converts the ledger's USD for the DeepSeek cap. Values outside 5 to 10 are refused |

- [x] One place checks every billable call: `logged_call`, in the transaction that records the call. It covers ordinary tasks, document tasks, `ask`, the api-mode conductor and every retry.
- [x] A call reserves its maximum. The real cost replaces it when it is known. Calls that are running, cut off, timed out or answered with an error keep the reservation. The cost is recorded as 0 only when nothing was sent (no connection, no key) or the key was rejected (401).
- [x] A missing or invalid cap, rate or price refuses the call. So does a call without an existing project.
- [x] Claude retries are separate ledger calls. The SDK's hidden retries are off.
- [x] When a declined Claude request runs again on a fallback model, both attempts are counted.
- [x] Claude Desktop releases are recorded as `non-metered`. They need the owner's approval as before and count towards no provider cap.
- [x] Migration 6 adds `reserved_usd` and `billing` to `api_calls`. Migrations 1 to 5 are unchanged. The v4 code still reads and writes an upgraded database.

**Exchange rate.** 6.82, approved by the owner, effective 2026-12-13. The first choice was 6.70, but that was below both comparisons:

- DeepSeek's own lists give 9.00 yuan and $1.32 for the same input tokens, which is 6.818. At 6.82 the cap also holds if the account is billed in yuan. At 6.70 a full cap could have cost about CNY 20.35.
- The PBOC central parity was 6.7088 on 2026-12-11, according to news reports.

Both figures come from search results, not from the pages themselves. Check the rate again when DeepSeek changes its prices.

**Document limits set by the owner on 2026-12-13.** These are extra limits for document text, in USD. DeepSeek sends alone reach the daily cap of CNY 20 before the document limit of $10.00 per day, so that limit now matters only when text also goes to Claude Desktop. There it limits the amount of text, not a bill. The per-task limit of $2.00 (CNY 13.64) still applies to both. The recommendation was $1.00 and $5.00; the owner chose twice that.

| Setting in `config/settings.yaml` | USD | What it allows |
|---|---|---|
| `document_task_limit_usd` | **2.00** | A task with 100 KB of text costs at most $0.39 per attempt, so all three attempts fit even at the maximum cost. Three attempts fit up to about 310 KB, one attempt up to about 1.3 MB |
| `document_project_day_limit_usd` | **10.00** | All document sends of one project in one day, to both destinations. DeepSeek sends alone stop earlier, at CNY 20: 7 such tasks at their maximum cost |

Assumptions behind the numbers:

- Peak prices from `config/models.yaml`, checked 2026-12-12: `deepseek-v4-pro` $1.32 input and $3.96 output per million tokens. Off-peak is half; Phase 5 (`PHASE5_PLAN.md`) counts that for finished calls, never for the maximum.
- The maximum counts every byte as one token, plus 1,000 tokens of overhead, plus a full 64,000-token answer ($0.25). Real use is much lower: the three recorded long tasks cost $0.0214, $0.0283 and $0.0535. They had no document input.
- The estimate in a preview uses 3 bytes per token and the average answer length in the ledger.
- Claude Desktop is a subscription without a price per call. For the document limits, its text counts at the API input price of the configured conductor ($4.00 per million tokens), so 2.00 allows about 499 KB.
- The maximum of a Claude API call is a full 64,000-token answer ($1.28) plus a second full answer from the dearest fallback model in the price list ($1.92, including the first answer as its input). Anthropic's documentation describes one fallback for `fallbacks: "default"`.

Known limits:

- [ ] **After approval, the runtime cannot control the text inside Claude Desktop.** Claude can reuse it later in the conversation, in another conversation, or in a tool call such as an ordinary DeepSeek task. The tool instructions forbid that last case and the preview says so, but nothing enforces it. A spend cap limits money, not reuse.
- [ ] A DeepSeek worker's answer can quote the document, and it returns to Claude Desktop. The preview says this, so one approval covers both.
- [ ] The gate protects against MCP calls. A program that runs as this Mac user with a terminal, such as a coding agent, could open a terminal of its own and run `orchestra approve`, or edit the settings or database. The command proves that the text was displayed, not that a person read it.
- [ ] Claude Desktop does not reveal its model, so a model change there cannot invalidate an approval.
- [ ] Approvals do not expire with time.
- [ ] The caps are per project. Claude can create projects over MCP, and each starts with its own allowance. The tool instructions forbid using this to get around a cap, but no cap covers all projects together.
- [ ] **Failed calls can use up a day.** Their cost is unknown, so each keeps its maximum reserved until midnight: about 11 small DeepSeek calls, or 3 Claude API calls. The owner can raise a cap for the day.
- [ ] The caps count estimates from the price list. Since Phase 5, finished DeepSeek calls count at the off-peak rate when it surely applies. Use of the same API keys outside this program is not counted.
- [ ] A task that a cap refuses ends in `FAILED`. It does not wait for the next day.
- [ ] The upper bound relies on DeepSeek counting thinking tokens inside `max_tokens`. This has not been checked with a live call.
- [ ] If every attempt fails without a recorded cost, the third attempt of a request above about 310 KB, or any attempt once the daily cap is full, can be refused. It then needs a new preview.

Original scope:

Before adding any provider call that can receive document content:

- Prepare a preview naming the provider/model, document hashes, selected pages/sheets/regions, bytes to be sent and estimated cost.
- Require a distinct user approval for that specific preview. Approval must become invalid if the selected content changes.
- Require an explicit, configured spend ceiling. If no ceiling is configured, refuse the provider call.
- Record the approval, transmitted-content fingerprint and actual provider cost in the audit/call ledger.

Until both approval and a spend ceiling exist, the document pipeline is local-only.

### 3.1 — Local intake and digital text extraction (built, reviewed)

Done:

- [x] Inbox at `storage/documents/inbox/`. MCP `import_document` takes a filename only; paths, links, folders and pipes are refused.
- [x] PDF, DOCX, XLSX and PPTX extraction by local parsers in a child process with a 30 s limit and no API keys in its environment.
- [x] Original copied to `storage/documents/originals/<sha256>.<ext>`; the inbox file is never changed or deleted.
- [x] SHA-256, media type, size, embedded properties and parser warnings stored (schema v4: `documents`, `document_units`). Duplicates are detected by hash within a project.
- [x] Source locators: `page:3`; `paragraph:7`, `table:1`; `sheet:Q1 Plan!B2`; `slide:2/shape:3` (grouped: `slide:2/shape:3/shape:1`), `slide:2/notes`.
- [x] Formulas and cached values stored separately. A missing cached value stays `null` with a warning.
- [x] Limits: 50 MiB per file, 250 MiB expanded Office archive (`config/settings.yaml`), 200,000 units and 20 million characters per document.
- [x] Encrypted, malformed, mislabelled, old binary and unsupported files are refused with a fixed message that never quotes the file. All rows are written in one transaction.
- [x] MCP `list_documents` returns file facts and warnings only. No MCP tool returns extracted text or embedded properties.

Known limits (reported as document warnings where the parser can detect them):

- [ ] Not extracted from DOCX: headers, footers, notes, comments, text boxes, content controls, tracked insertions, equations. Nested tables and charts: since 3.3.
- [ ] Not extracted from XLSX: comments, text boxes, shapes, pictures. Charts: since 3.3.
- [ ] Not extracted from PPTX: SmartArt, pictures, comments. Chart values: since 3.3.
- [ ] PDFs that break the file format are refused, not repaired. Tables in PDFs: since 3.3.
- [ ] A document already imported is not extracted again when the parsers improve. A scanned PDF imported before 3.2 keeps its empty pages, and a document imported before 3.3 has no chart values or rebuilt tables.
- [ ] Extraction quality has not been measured on real business documents.
- [ ] Extracted text sits unencrypted in `storage/orchestra.db`, which other accounts on this Mac can read (Phase 2 risk S6).
- [ ] Killing the server during an import can leave a hidden temporary copy in `originals/`, without a database record.

Original scope:

- Provide a controlled import area under `storage/documents/inbox/`; MCP tools must not accept arbitrary filesystem paths.
- Identify type and compute a content hash before processing. Keep a local copy of the original.
- Extract digital PDF text with page numbers; DOCX paragraphs and tables; XLSX sheet/cell coordinates plus formulas and cached values when present; PPTX slide text, tables and chart metadata.
- Store normalized units with stable source locators so later tasks can cite the exact source.
- MCP may import from the controlled inbox and list metadata. Extracted contents stay local until a separate approval and budget gate permits a specific transmission.

### 3.2 — Scanned documents and images (built, reviewed)

Done:

- [x] OCR with Apple Vision (`orchestra/ocr.py`), on this Mac only. It runs in the same child process as the parsers and was tested with all network access denied.
- [x] JPEG and PNG files, and PDF pages without digital text. Pages with digital text keep the 3.1 path.
- [x] Vietnamese and English (`vi-VT`, `en-US`). Engine, request revision, macOS version and languages are stored in the document's `metadata.ocr`. A language the Mac does not support is reported.
- [x] One `ocr_region` unit per text region: locator `page:3/region:5` or `image:1/region:5`; content `{"text", "bounding_box"}`; confidence from 0 to 1; method `apple-vision`. The document row holds the SHA-256.
- [x] Bounding boxes are `x, y, width, height` as fractions of the upright page or image, measured from its lower-left corner. PDF rotation and cropping and the EXIF orientation of photos are applied first.
- [x] Warnings on regions with confidence below 0.6, on text less than 14 pixels high, and on text that was detected but not readable (stored as `null`). Pages without readable text are marked. Vision's language correction is off, so it does not swap in likelier words.
- [x] Damaged, mislabelled and oversized images are refused. The 250 MiB expansion limit also applies to one decoded image; a PDF page is drawn at 300 dpi, or less if that would exceed the limit.
- [x] No schema change: the v4 tables already had `confidence`, `warnings` and `metadata`.

Known limits:

- [ ] **Pictures on a page that has any digital text are not read.** A scan with a stamped page number counts as such a page. The document warning gives the number of these pages. Only pictures placed directly on the page are detected.
- [ ] Pictures inside DOCX, XLSX and PPTX files are not read (reported as warnings).
- [ ] **High confidence does not mean correct.** On 120 synthetic lines per size, Vision got every digit right from 11 px text upwards, but 5% of lines at 33 px and 24% at 12 px had another error, mostly extra spaces inside long numbers and missing accents, nearly all reported at confidence 1.0.
- [ ] The 30 s limit allows about 60 dense scanned pages. Longer scans are refused with advice to split them; 3.1 imported them with empty pages.
- [ ] Regions are in the order Vision returns them. Reading order is not reconstructed. Tables: since 3.3.
- [ ] Handwriting, stamps and real scans have not been measured. Only the first picture of a multi-picture file is read.

Original scope:

- Add local OCR for scanned PDFs and JPEG/PNG using Apple Vision where suitable.
- Retain page/region coordinates, recognized text, confidence and warnings.
- Flag uncertain results for review; never silently fill missing values.

### 3.3 — Complex tables, charts and analysis handoff (local part built, reviewed)

Done:

- [x] **Charts in DOCX, XLSX and PPTX** (`orchestra/charts.py`): type, title, axes, series names, values, categories and the cells they refer to. The values are the copy that Office stores in the chart. A gap stays `null`, dates become ISO dates, and a chart without stored values says so. Locators: `slide:2/shape:4`, `sheet:Q1!chart:1`, `paragraph:7/chart:1`.
- [x] **Merged cells** in DOCX, XLSX and PPTX tables, nested DOCX tables (`table:1/cell:R2C3/table:1`) and named Excel tables with their header and total rows. They are stored next to the table as `table_structure`, for example `table:1/structure` or `sheet:Q1!structure`. The content of the existing table units keeps its form.
- [x] **Tables on digital PDF pages** (`orchestra/tables.py`): from ruled lines, from text positions where there are no lines, and from both where a grid has no line between some columns. Locator `page:3/table:1`. The page text is stored unchanged as before.
- [x] **Tables in scans and images**: the same two methods on the OCR result. The lines of a table are erased before OCR, because Vision skipped 5% of the cells of ruled tables with them and 0.3% without. Pages and pictures without such a table reach OCR as before.
- [x] **Doubtful layouts are reported, not guessed.** A rebuilt table always carries the warning to check it, and how it was built. Something printed in a cell that OCR did not read becomes `[unreadable]`, not an empty cell. A layout without clear columns, or a grid that cuts through words, stays plain text and is reported by page. So is a page with a drawing, and a table next to unread print.
- [x] **The search for tables has one time budget for the whole PDF.** It stops 15 s after the start of a PDF, to leave room within the 30 s limit of 3.1. All scanned pages together get at most 5 s of it, because their tables are worked out while the text of later pages is still unread. After that, scans are read without tables. Digital pages are searched last, those with the most digits first. Warnings name the pages that were unclear and the pages left out (the first 20, then a count).
- [x] Analysis handoff: tables and charts go through the same gate as all other text, and can be selected alone (`page:3/table:1`, `sheet:Q1`). Each line sent carries its location, the request names the document's SHA-256, and the worker must return a location for each claim. `gate.py` and `budget.py` did not change.
- [x] No schema change. No network use: extraction has the same isolated child process as before, and a test denies it all network access.
- [x] Fixed on the way: about 1 to 5% of OCR imports failed at random in our runs with "The parser stopped unexpectedly", because macOS released OCR objects while Python was shutting down. The child now exits as soon as it has written its result.

Measured on generated cost tables with 5 to 13 rows, 3 to 6 columns and 8 to 11 pt text. The scans are clean 200 dpi pictures, not real scans:

| 60 tables each | Found | Rows, columns and all cells exact | Cells right |
|---|---|---|---|
| PDF: full grid, few lines, no lines | 60, 60, 60 | 60, 60, 60 | 2,422 of 2,422 each |
| Scan, full grid | 60 | 53 | 2,380 of 2,422 |
| Scan, few lines | 57 (3 reported as unclear) | 46 | 2,233 of 2,248 |
| Scan, no lines | 58 (2 reported as unclear) | 53 | 2,306 of 2,314 |

On another 450 scanned tables, 10 of about 12,000 value cells were wrong without any sign. All were misread by OCR, such as `286%` for `28.6%`. 56 unread values were marked. On 144 pages of prose, lists, references and letters there was no false table.

Known limits:

- [ ] **Values that exist only as a picture are not read**: charts and diagrams in PDFs, scans and images. Their page is reported when the PDF draws them with shapes; a chart inside a scan or photo is not recognised as one. Since 3.4 the owner can approve sending such a region to a vision model.
- [ ] **A rebuilt table can be wrong.** Real scans have not been measured, and OCR errors stay as they are. A heading centred over several columns without lines can end up in one of them. Text columns without lines are found only from three short columns; a two-column text list stays plain text unless its second column holds numbers.
- [ ] **OCR confuses commas and periods in small text**: on a generated sheet with 22 px type all digits of 1,440 numbers were right, but 178 had a period instead of a comma (`17.612` for `17,612`). A scanned table that mixes both styles carries a warning; if all of them are misread, nothing shows it.
- [ ] A table that continues on the next page is stored as one table per page. A table of contents can be stored as a table.
- [ ] Not read in Office files: newer chart types (waterfall, treemap, funnel and others, reported), charts in headers and text boxes (reported), and pivot table definitions.
- [ ] Sideways text on a page is left out of tables without lines, and marked in tables with lines.
- [ ] Long files: in 15 s the search covers about 110 to 190 dense digital pages, or 17 to 70 scanned pages. Scans take 2 to 20% longer than before during that time, and up to 5 s longer when their tables are hard to work out, so a scan that needs more than about 25 s for its text alone can be refused. Split it.
- [ ] Sending a whole page sends its text and its tables. Select the table alone to avoid the repetition.

Original scope:

- Detect content that local extraction cannot reliably interpret and describe the limitation.
- Only after §3.0 is implemented, allow a user-approved, budget-capped request for selected regions to a cloud vision/model provider.
- Keep provenance attached through task context and returned findings. Evidence Registry and the broader quality gate remain Phase 4, but Phase 3 must preserve the metadata they will need.

### 3.4 — Charts that exist only as a picture (built)

One approved region of a PDF page, JPEG or PNG goes to DeepSeek's vision model, which returns the values of the chart. It uses the gate, the caps and the worker of 3.0.

1. Claude calls `preview_picture` with the document, a page or image, and a region in percent. The region is drawn on this Mac, in the same isolated child process as the import, and stored as a PNG file. Nothing is sent, and Claude gets no picture.
2. The owner runs `uv run orchestra approve PRV-...`. It shows the fixed text that goes along, opens the stored PNG file, and then shows the region, size, SHA-256, destination, model and cost. Only then does it show the code. If the picture does not open, there is no code.
3. Claude calls `send_document`. The gate reads the same file again, rebuilds the request, compares it with the approved one and checks the limits and the daily cap. The file is never drawn a second time, so the bytes that the owner saw are the bytes that are sent.

Done:

- [x] The approval covers the picture's bytes, region and size, the document's SHA-256, the maximum cost, and everything that a text approval covers: destination, endpoint, model, effort, answer limit, fixed text, price, limits, caps and exchange rate. Any change refuses the request before a byte leaves. A text approval works as before, also one made before this change.
- [x] Only the region is sent: no other part of the page, no file name, no document id, no properties of the original file. The text that goes along is fixed (`orchestra/agents/chart_reader.py`); Claude cannot add to it.
- [x] Every value says how it was read: `printed` with the number as it is written, `estimated` from the axis, or `unreadable` without a value. Local code checks the form of the answer. A malformed answer is tried again with the same bytes. An answer without any value is not.
- [x] **Every finding from a picture is `unverified`.** Nothing on this Mac can compare the value with the picture. It does not become a part of the document either, so a later task cannot quote it as a source.
- [x] No migration. `document_previews.parts` holds a JSON object for a picture and a list for text. The code from before refuses a picture request and sends nothing.
- [x] To switch it off, remove the `vision` block from `config/models.yaml`.
- [x] **Box plots** (added after the first live call): `value` is the median, and `box` holds both box ends, both whisker ends and one number for each outlier. The finding shows them. A box that the answer leaves out is named as not reported, and is no reason for another paid call. Every box plot result says how many outliers the model reported, so that the owner can count the marks.

**The route.** DeepSeek's own pages, checked on 2026-12-14:

| Fact | Source |
|---|---|
| `deepseek-flash` takes images, `deepseek-v4-pro` (the worker) does not. Price per million tokens at peak: $0.30 input, $1.20 answer; half of that off-peak | [Pricing](https://api-docs.deepseek.com/quick_start/pricing/) |
| PNG inside the request; at most 8,192 pixels per side, 32 MiB per picture and 48 MiB per request; larger pictures are reduced to about 1300 × 1300 pixels in total; at most 1,024 tokens per picture | [Vision](https://api-docs.deepseek.com/guides/vision/) |
| The number of tokens can vary slightly from the calculation | [Token usage](https://api-docs.deepseek.com/quick_start/token_usage/) |

Two other routes do not fit the gate. Claude Desktop does not show which model it uses, so an approval could not name it. The Anthropic API takes images too, but this runtime calls it in api mode only.

**Cost assumptions.**

- The reservation counts a picture as 2,048 tokens: twice the documented maximum, because the number can vary. All other bytes count as one token each, and the answer has its full length of 64,000 tokens, as for text. Counting the encoded file by the byte would reserve up to about $2 for a picture that costs a fraction of a cent.
- The most that one attempt can cost is about $0.08 (CNY 0.53), nearly all of it the answer. Three attempts stay below $0.24, under the $2.00 per document task. The real cost replaces the reservation.
- A call with 2,000 input and 4,000 answer tokens would cost about $0.005. The first real call used 1,011 input and 6,207 answer tokens and has a recorded cost of $0.0078 (CNY 0.0529). The four calls of the measurement below used 6,164 to 32,178 answer tokens. The longest, for 12 boxes, is half of the answer limit, so a chart with many more boxes may not fit.
- Pictures are reduced to 1300 × 1300 pixels in total before the owner sees them, because DeepSeek would do it anyway. Sending more would add bytes and no detail.

**What the benchmark shows.** `uv run python -m benchmarks.chart_pictures` draws 30 charts with known values: 12 box plots (78 boxes, 186 outliers), 6 bar, 6 line and 6 pie charts, in English and Vietnamese. It scores a reader that makes no mistake and fills in every field that the prompt asks for, through the real check and conversion. What is lost then is lost by the answer format, whichever model reads the picture.

| Kept by the answer format | Before | After |
|---|---|---|
| Series names | 42 of 42 | 42 of 42 |
| Categories | 198 of 198 | 198 of 198 |
| Printed values, with their text | 48 of 48 | 48 of 48 |
| Estimated values: 78 medians, 60 bars and line points | 138 of 138 | 138 of 138 |
| Values that cannot be read, reported as such | 12 of 12 | 12 of 12 |
| Box ends and whisker ends | **0 of 312** | 312 of 312 |
| Outliers | **0 of 186** | 186 of 186 |
| Omitted outliers | **186 of 186** | 0 of 186 |

- **This is not the accuracy of DeepSeek.** It shows that the old format lost every outlier even with a perfect reader, and that the new one has a place for each. How well the model fills it in is measured below. A free note could hold an outlier before, and the one live answer had one there, but nothing can check or count a note.
- Scoring: a printed value needs the same number and the same text. An estimated value, box end, whisker end or outlier is close within 2% of the value axis. Each outlier of an answer is used for one mark only; what is left over counts as invented. Names, values and outliers are counted apart, so one wrong name does not lower the others.
- The baseline is the result at commit `e3e6e92`, on the same inputs (`e376accfefec`).
- The fixed text grew from 1,733 to 2,558 bytes. The most that one attempt can cost rose from $0.0784 to $0.0786. The gate, the limits and the caps did not change.
- **A picture request that was approved before this change and not sent yet is refused**, because the fixed text is part of the approval. It needs a new preview.

**To measure the model**, real calls are needed, and only the owner can approve them:

1. `uv run python -m benchmarks.chart_pictures --pictures DIR` writes the pictures.
2. Send each one like any other picture: import, preview, approval, send. All 30 can cost $2.36 (CNY 16) at most with one attempt each, and the 12 box plots $0.94 (CNY 6.4). The four calls below cost $0.009 each on average outside peak hours, which is half the peak price.
3. Save the record of each task (`get_task`) as `DIR/NAME.json`, with the name of its picture, and run the command with `--answers DIR`.

With `--small` the same command uses four box plots instead, and counts exact numbers, errors and omissions apart.

A comparison of the old and the new text needs the box plots once with each version.

**What DeepSeek read (2026-12-14).** Four synthetic pictures of `--small` (inputs `4335e95c2106`), one approved call each, with the box plot fields. Every known number is on a whole percent of the value axis, so an exact match is possible.

| Picture | Boxes | Medians, box ends and whisker ends: exact | Mean and largest error | Outliers found | Outliers exact |
|---|---|---|---|---|---|
| Two series | 8 | 22 of 40 | 0.45%, 1.0% | 23 of 27 | 10 of 27 |
| One series, printed medians, Vietnamese | 6 | 16 of 30 | 0.53%, 2.0% | 7 of 7 | 3 of 7 |
| Three series | 12 | 12 of 60 | 1.20%, 6.0% | **15 of 36** | 2 of 36 |
| Two series, small marks | 8 | 30 of 40 | 0.25%, 1.0% | 21 of 21 | 16 of 21 |
| All | 34 | 80 of 170 | 0.68%, 6.0% | 66 of 91 | 31 of 91 |

- Errors are in percent of the value axis. An outlier is found if its own box has a mark within 2%.
- All titles, units, names of series and categories were right, and all six printed medians with their text. Of the 28 medians that had to be read off the axis, 8 were exact.
- No median, box end or whisker end was left out. 160 of the 170 are within 2% of the axis; the other ten are all in the chart with three series.
- Of the 25 outliers that were not found, 15 have no mark in the answer for their box and 10 have one that is too far off. Five more marks were invented. Four of the 15 belong to one box of the first picture, whose answer lists one of its five outliers.
- In the chart with three series, five of the 21 outliers that were not found match a mark that the answer gave to another box of the same category. For three boxes with outliers the answer says that there are none.
- This is a first measurement and no general accuracy: four clean charts from one program, read once each. It does not show why three series are harder, or whether a second call would give the same answer. The old text was not measured, so there is no number for the improvement.

Known limits:

- [ ] **The accuracy on real charts is unverified.** In the one live smoke call, which used the format from before the box plot fields, the answer omitted most visible outliers. With the new fields and synthetic charts most outliers were found, but not with three series side by side. Compare the values with the picture, above all the estimated ones, and look for what the answer leaves out.
- [ ] An answer can still leave out an outlier and give an empty list, and it did in the measurement. Nothing on this Mac can notice that; only the number of marks in the picture can.
- [ ] Only the parts of a box plot have their own fields. Error bars, the mean mark in a box, violin plots and scatter plots do not.
- [ ] Small print on a full page is lost when the page is reduced. Select only the chart.
- [ ] Pictures inside Word, Excel and PowerPoint files cannot be selected. Export the page or slide as PDF or PNG and import that.
- [ ] Claude does not see the page, so the owner has to say where the chart is. A wrong region costs a new preview, not a call.
- [ ] If Claude copies a value into the `context` of another task, it counts as context there, like any text (`PHASE4_PLAN.md`).
- [ ] The PNG files of previews stay in `storage/documents/pictures/`, also after a refusal. Nothing deletes them.

## Data representation

Each document record should include its project, original filename, media type, byte size, SHA-256, local relative path and ingestion time. Each extracted unit should include a type (text, table, cell range, slide, image/OCR region), a source locator, extracted content, extraction method, confidence and warnings. Do not store cloud credentials or raw secrets in these records.

## Acceptance criteria

- Original files remain unchanged and local; duplicate imports are detected by content hash.
- Every extracted unit points back to a specific file and location.
- Spreadsheet formulas and cached values are represented separately; missing cached values remain missing.
- OCR uncertainty and parser limitations are visible in results.
- Malformed, oversized or unsupported inputs fail with a useful error and do not leave partial records.
- Offline intake makes no provider requests.
- Before any cloud request, the runtime requires the exact-content approval and a configured budget ceiling; otherwise it refuses without sending bytes.
- Logs and reports contain no API keys or document contents beyond explicitly approved content.

## Decisions still needed before cloud analysis

- Confirm or change the size limits now in `config/settings.yaml`: 50 MiB per source file, 250 MiB expanded for Office archives.
- Which benchmark documents to use for extraction quality. Prefer synthetic/public samples first; use private business documents only when explicitly selected by the owner.

## First implementation slice

Build Phase 3.1 as a local-only path first. The first code slice supports digital PDF/DOCX/XLSX/PPTX extraction; OCR and image formats follow in 3.2. Do not add cloud vision calls until §3.0 is implemented and the owner has selected the spend ceiling. Do not change the task orchestration architecture or begin dashboard/evidence-registry work in this phase.
