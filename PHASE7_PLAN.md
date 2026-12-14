# Phase 7 plan: offline benchmarks

The earlier documents name Phase 7 "benchmarks" but do not specify it. `PHASE3_PLAN.md` leaves open which documents to use and prefers synthetic samples. This file is the specification.

**Status: built on a branch, not merged.**

## Goal

Know how well and how fast the local parts of AI Orchestra work, with numbers that can be produced again after a change. Until now such numbers came from one-off scripts that were not kept (Phase 3.2 and 3.3).

## Scope

In scope: one command, `uv run python -m benchmarks`, that makes its own files, runs them through the real import and the real evidence check, and reports counts and times.

| Suite | What is measured |
|---|---|
| `text` | Digital text from PDF, DOCX, PPTX and XLSX, in English and Vietnamese |
| `ocr` | Apple Vision on pictures of the same kind of text: 200, 96 and 72 dpi, and a worn scan |
| `tables` | Rows, columns and cells: digital PDF and scans, with a full grid, with few lines and with none; DOCX and PPTX with merged cells; pages without any table |
| `charts` | Values that PPTX and XLSX files store with their charts |
| `evidence` | Whether the check of Phase 4 accepts genuine quotes and holds false ones |
| `unsupported` | Things the pipeline cannot do. Each one is tried, so that the list stays true |

Not in scope:

- Provider calls, and everything that needs one: the quality of DeepSeek's or Claude's answers, and their cost or speed.
- Private documents, the production database, downloads and public document collections. All inputs are made by `benchmarks/fixtures.py`.
- Changes to the pipeline. A weak result is reported here and fixed, if the owner wants it, in its own change.
- Pass marks. The benchmark measures. Nobody has decided yet which numbers are good enough.
- One total score. Characters, cells and quotes are different things.

## Inputs

- Text, numbers and tables come from a fixed seed. The same versions of the fonts and libraries give the same inputs.
- A scan is the picture of a digital page that was drawn by the same code, so both have the same known content.
- The worn scan is tilted by 0.7 degrees, blurred, and has noise from the fixed seed.
- `inputs_sha256` in a result covers all files and all expected values. **Compare two results only when it is the same.** Office files are hashed by their parts, because the container stores the time of writing, and without the workbook copy inside a PPTX chart, which does the same.

## Metrics

Every metric is a count and its total. Before text is compared, Unicode is brought to one form (NFC) and runs of spaces and line breaks count as one space. Nothing else is forgiven: case, accents, punctuation and digits must be right.

| Suite | Metric | Meaning |
|---|---|---|
| `text`, `ocr` | `lines_exact` of `lines` | Lines that are completely right. For DOCX a line is a paragraph, for PPTX a shape, for XLSX a cell with its formula, stored value and number format |
| `text`, `ocr` | `character_edits` per `characters` | The smallest number of inserted, deleted and replaced characters that turns the result into the original, divided by the length of the original. This is the usual character error rate. Lower is better |
| `ocr` | `numbers_exact` of `numbers` | Words with a digit that were read exactly, in their own line |
| `ocr` | `lines_wrong_unmarked` | Lines with an error but without any OCR warning. These are the dangerous ones |
| `tables` | `tables_found` of `tables` | Pages with a table on which a table was rebuilt |
| `tables` | `tables_exact` of `tables` | Tables with the right number of rows and columns and every cell right |
| `tables` | `cells_exact` of `cells` | Cells with the right text in the right row and column. Empty and merged cells count too |
| `tables` | `cells_marked_unreadable` | Cells that the pipeline itself marked `[unreadable]`. An empty cell that it marked because of dirt counts here too |
| `tables` | `cells_wrong_unmarked` | Cells that are wrong or in the wrong place without that mark. Every rebuilt table carries a general warning to check it, but nothing points to these cells |
| `tables` | `cells_missing` | Cells of tables that were not found. These four cell counts add up to `cells` |
| `tables` | `tables_extra` | Tables reported where there is none |
| `charts` | `values_exact` of `values` | Stored numbers, in the right series and position. A gap must stay a gap |
| `charts` | `labels_exact` of `labels` | Titles, series names and categories |
| `evidence` | `genuine_accepted` of `genuine` | Evidence whose words a reader would find in the source, labelled `sourced` |
| `evidence` | `false_held` of `false` | Evidence that is altered, invented or from a part the task was not given, labelled `unsupported` |
| `evidence` | `memory_labelled` of `memory` | Evidence from the model's memory, labelled `unverified` |
| all but `evidence` | `seconds` | Time of one whole import: copy, start of the parser process, reading, storing. Median, shortest and longest of three runs |
| `evidence` | `seconds` | Time to check and record one whole answer |

A file that the import refuses counts as completely missed, and `files_refused` shows it.

## Bounds

- About 30 small files, three runs. One file has the 30 s limit of the import. The whole command stops after 300 s and writes no result. It looks at the clock before each file, so it can end up to 30 s later.
- Everything happens in a temporary folder that is deleted at the end. The data folder is set by the benchmark itself, so a path in `config/settings.yaml` cannot lead it to the production database. It also uses its own document limits, in memory only: the owner can empty the real ones to switch sending off, and the evidence suite, which sends nothing, must still work then. The approval gate itself is unchanged.
- The result holds counts, times, versions and the type of chip. It holds no path, user name, computer name or text from a document, not even from the made-up ones.

## Acceptance criteria

- [x] Two builds of the inputs have the same `inputs_sha256`.
- [x] Three runs give the same counts for every case; a case that varies is named, and the command fails.
- [x] The command ends within 300 s, or stops by itself.
- [x] It works with every network operation denied, and the call ledger of its database stays empty.
- [x] It does not open a database outside its temporary folder, also when the settings name another one.
- [x] It also works when the document limits in the settings are empty, without changing the settings and without a provider call.
- [x] Every metric falls when the result it looks at is damaged on purpose.
- [x] Charts that exist only as a picture, and the other unsupported cases, appear as unsupported, never as a score.
- [x] The result holds nothing private.
- [x] No change to `orchestra/`, `config/`, the schema, the MCP tools or the dependencies.

## Results of 2026-12-14

`benchmarks/results/2026-12-14.json` has every count. Apple M3, macOS 26.0, three runs with the same counts, 126 s in all.

| What | Result |
|---|---|
| Digital text: PDF, DOCX, PPTX, XLSX | Every line and cell right: 410 of 410 |
| OCR, English | 158 of 160 lines right, 2 wrong characters in 8,128, every number right |
| OCR, Vietnamese, 200 and 96 dpi | 66 of 80 lines right, 14 wrong characters in 4,050 |
| OCR, Vietnamese, 72 dpi | 22 of 40 lines right, 21 wrong characters in 2,025 |
| OCR, Vietnamese, worn scan at 200 dpi | 39 of 40 lines right, 1 wrong character in 2,025 |
| Tables in digital PDFs | 30 of 30 exact, 1,361 of 1,361 cells right |
| Tables in clean scans | 30 of 30 found, 27 exact, 1,351 of 1,361 cells right, 8 marked unreadable, 2 wrong without a mark |
| Tables in worn scans, full grid | 10 of 10 found, 3 exact, 440 of 491 cells right, 49 marked unreadable, 2 wrong without a mark |
| Pages without a table | No false table on 12 pages |
| Tables in DOCX and PPTX | 6 of 6 exact |
| Chart values stored in PPTX and XLSX | 60 of 60 values, 40 of 40 labels |
| Evidence: false quotes and sources | 128 of 128 held |
| Evidence: genuine quotes | 54 of 79 accepted: all 54 that differ from the source at most in spaces, line breaks or Unicode form, and none of the 25 in the two cases below |
| Evidence: model knowledge | 18 of 18 labelled as such |

| Time of one import | Median |
|---|---|
| Digital PDF, 3 to 10 pages | 0.5 to 0.8 s |
| DOCX, PPTX, XLSX | 0.1 to 0.2 s |
| One picture with 40 lines | 0.8 to 1.1 s |
| Scanned PDF, 10 pages with one table each | 3.7 to 4.2 s |
| Check of one whole answer | 0.012 s |

What stands out:

- **Vietnamese accents are the weak point of the OCR.** Nearly all errors are a wrong accent, such as `trể` for `trễ`. Of 33 wrong lines, 25 have no warning.
- **A scanned table lost a minus sign without a mark**: `-4.5` became `4.5`. It is one cell in 1,361, but it turns a fall into a rise.
- In one clean scan, a whole column of eight short numbers was not read. The pipeline marked all eight.
- On worn scans, about one cell in ten is marked unreadable: 49, of which 11 are empty in the original. Two more are wrong without a mark, for example `8,7%` for `8.7%`.
- **The evidence check holds two kinds of genuine quotes**: those with a typographic minus sign (`−` for `-`), and those that join two paragraphs. The second is a known limit of Phase 4. The first was not known.

None of this was changed here.

## What these results do not establish

- **How good the pipeline is on real documents.** All pages are made by one program, in one font and mostly two sizes, and are clean or worn by one fixed recipe. The numbers show what is possible at best, and whether a change makes something worse.
- **That an error rate is zero.** No error in 120 lines still allows a real rate of about 2.5%, and no error in 40 lines about 7%. The sentences come from twelve patterns, so the lines resemble each other and the true uncertainty is larger.
- **Anything about the answers of DeepSeek or Claude.** The answers for the evidence check are made up. How often a real answer has a false quote, or a genuine one that is held, is not known.
- **That a finding is true.** The check accepted all ten findings that had a real quote and said something else.
- **The speed on another Mac or under another load.** Other programs were running. The first OCR import took 8.8 s instead of 0.9 s, probably because macOS had to load its model; only the shortest, median and longest times are kept.
- **That long documents fit into the 30 s limit.** The longest file here has 10 pages.
- **Charts that exist only as a picture.** The import does not read them, so there is nothing to measure. Since Phase 3.4 a model can read one after the owner's approval. `benchmarks/chart_pictures.py` is a separate command for that: offline it measures only what the answer format keeps (`PHASE3_PLAN.md` section 3.4). A chart in a PNG file is not even reported as a gap.

## Dependencies

None added. The files are made with libraries that the project already installs: AppKit and Quartz (with the OCR framework), Pillow, pypdf, python-docx, python-pptx and XlsxWriter (with python-pptx, and already used by the tests).
