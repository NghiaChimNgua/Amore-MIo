# Phase 3 — Document Intelligence

## Status (2026-12-13)

| Part | State |
|---|---|
| 3.1 Local intake and digital text extraction | Built, committed (`4505496`) and in use: production is at schema v4 |
| 3.0 Data and cost gates | Not started. Required before any document content may reach a model provider or Claude Desktop |
| 3.2 Scanned documents and images (OCR) | **Built and tested on synthetic files, awaiting review.** One live smoke import worked; 33 of its 196 regions need review |
| 3.3 Complex tables, charts and analysis handoff | Not started; blocked by 3.0 |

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

### 3.0 — Data and cost gates

Before adding any provider call that can receive document content:

- Prepare a preview naming the provider/model, document hashes, selected pages/sheets/regions, bytes to be sent and estimated cost.
- Require a distinct user approval for that specific preview. Approval must become invalid if the selected content changes.
- Require an explicit, configured spend ceiling. If no ceiling is configured, refuse the provider call.
- Record the approval, transmitted-content fingerprint and actual provider cost in the audit/call ledger.

Until both approval and a spend ceiling exist, the document pipeline is local-only.

### 3.1 — Local intake and digital text extraction (built, awaiting review)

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

- [ ] Not extracted from DOCX: headers, footers, notes, comments, text boxes, content controls, tracked insertions, equations, nested tables.
- [ ] Not extracted from XLSX: comments, charts, drawings, pictures.
- [ ] Not extracted from PPTX: chart values, SmartArt, pictures, comments. Charts give type and title only.
- [ ] PDF tables come out as page text without cell structure. PDFs that break the file format are refused, not repaired.
- [ ] A document already imported is not extracted again when the parsers improve. A scanned PDF imported before 3.2 keeps its empty pages.
- [ ] Extraction quality has not been measured on real business documents.
- [ ] Extracted text sits unencrypted in `storage/orchestra.db`, which other accounts on this Mac can read (Phase 2 risk S6).
- [ ] Killing the server during an import can leave a hidden temporary copy in `originals/`, without a database record.

Original scope:

- Provide a controlled import area under `storage/documents/inbox/`; MCP tools must not accept arbitrary filesystem paths.
- Identify type and compute a content hash before processing. Keep a local copy of the original.
- Extract digital PDF text with page numbers; DOCX paragraphs and tables; XLSX sheet/cell coordinates plus formulas and cached values when present; PPTX slide text, tables and chart metadata.
- Store normalized units with stable source locators so later tasks can cite the exact source.
- MCP may import from the controlled inbox and list metadata. Extracted contents stay local until a separate approval and budget gate permits a specific transmission.

### 3.2 — Scanned documents and images (built, awaiting review)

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
- [ ] Regions are in the order Vision returns them. Columns, tables and reading order are not reconstructed.
- [ ] Handwriting, stamps and real scans have not been measured. Only the first picture of a multi-picture file is read.

Original scope:

- Add local OCR for scanned PDFs and JPEG/PNG using Apple Vision where suitable.
- Retain page/region coordinates, recognized text, confidence and warnings.
- Flag uncertain results for review; never silently fill missing values.

### 3.3 — Complex tables, charts and analysis handoff

- Detect content that local extraction cannot reliably interpret and describe the limitation.
- Only after §3.0 is implemented, allow a user-approved, budget-capped request for selected regions to a cloud vision/model provider.
- Keep provenance attached through task context and returned findings. Evidence Registry and the broader quality gate remain Phase 4, but Phase 3 must preserve the metadata they will need.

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

- Numeric spend ceiling per upload/task and per project/day.
- Confirm or change the size limits now in `config/settings.yaml`: 50 MiB per source file, 250 MiB expanded for Office archives.
- Which benchmark documents to use for extraction quality. Prefer synthetic/public samples first; use private business documents only when explicitly selected by the owner.

## First implementation slice

Build Phase 3.1 as a local-only path first. The first code slice supports digital PDF/DOCX/XLSX/PPTX extraction; OCR and image formats follow in 3.2. Do not add cloud vision calls until §3.0 is implemented and the owner has selected the spend ceiling. Do not change the task orchestration architecture or begin dashboard/evidence-registry work in this phase.
