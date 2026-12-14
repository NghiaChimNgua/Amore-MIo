# Phase 4 plan: Evidence Registry and quality gate

The earlier documents name Phase 4 in a few places but do not specify it. This file is the specification.

**Status: built, reviewed, merged (pull request #2) and in use since 2026-12-13.** The production database is at schema v7. Tests use synthetic documents and a mock provider. One real DeepSeek answer, to an easy task on made-up text, has gone through the gate and was labelled correctly. Phase 4.1 changes one rule, for quotes from an earlier task; this file describes the new rule (`PHASE4.1_PLAN.md` gives the reasons).

## Goal

Today a task becomes `COMPLETED` when its answer is well-formed JSON. Nothing checks whether a finding has evidence, whether a quote exists, or where it came from. Phase 4 adds:

1. **Evidence Registry**: every finding and every piece of evidence is stored with a link between them and a link to the source (document unit, earlier task, or the context of the task).
2. **Quality gate**: a local check between a worker's answer and `COMPLETED`. An answer that fails is held for the owner.

Both run on this Mac, without a model and without a cloud call.

## Scope

In scope:

- The worker's answer links evidence to findings by number (`supports`).
- Migration 7 with three new tables.
- `orchestra/quality.py`: check, record, decide.
- `orchestra review` in Terminal, where the owner sees held results and decides.
- `get_evidence` over MCP (read only), and the state of each finding in `get_plan`.

Not in scope: a dashboard, cost tuning, cloud calls (also no second model that judges an answer), new settings, and any change to the approval gate for document text, the spend caps or the 80/20 policy.

## The check

Sources a task can cite:

| Source | Evidence is checked against |
|---|---|
| Document | The parts of the document that the approved request contained, and no others |
| Earlier task | The result of a task named in `depends_on`. Only the quotes that this task took from its own sources count as `sourced` |
| Context | The `context` the conductor passed |
| `model knowledge` | Nothing. It is allowed and stays labelled |

Evidence and findings have one of three states:

| State | Evidence | Finding |
|---|---|---|
| `sourced` | The quote is in the named source, word for word. From an earlier task: it is in one of that task's own `sourced` quotes | Has `sourced` evidence, and none that is `unsupported` |
| `unverified` | `model knowledge`, a value that a model read from a picture, or a quote of anything else in an earlier result: a finding, the summary, a claim, a quote that is itself not `sourced` | Has only such evidence |
| `unsupported` | The source or part was not given to the task, the quote is missing, or it is not in the source | Has no evidence, or some that is `unsupported` |

A quote matches when the text is the same after Unicode normalisation (NFC) and with any run of spaces and line breaks counted as one space. It must not cut a number or drop its minus sign: `234` does not match `1,234`, and `6%` does not match `-6%`.

**Outcome.** The task is `COMPLETED` when it has at least one finding and nothing is `unsupported`. Otherwise it is `ESCALATED`.

`unverified` does not hold a task: workers have no web access, so many ordinary tasks can only use model knowledge. It is shown instead.

## Task states

```
RUNNING -> REVIEW -> COMPLETED
                  -> ESCALATED -> COMPLETED   the owner accepts it
                               -> PENDING     the owner has it done again (a new paid call, within the caps)
                               -> CANCELLED   the owner rejects it
```

- `RUNNING -> COMPLETED` is no longer allowed, so no result can pass around the gate. `REVIEW` leads only to `COMPLETED` or `ESCALATED`.
- The answer is stored when the task enters `REVIEW`. If the process stops there, the next scheduler pass finishes the check without a new call.
- Tasks that depend on an `ESCALATED` task become `BLOCKED`. They return to `PENDING` by themselves once none of their dependencies is `FAILED`, `BLOCKED`, `ESCALATED` or `CANCELLED`.
- Only the owner decides, in Terminal. Accepting does not change the states in the registry: an accepted finding stays `unsupported`.
- A repeat takes the held answer off the task, so that it is never shown without its states. Its findings and evidence stay in the registry; its summary and other fields do not.

## Data model (migration 7)

Three new tables. No existing table or row changes.

- `findings`: task, attempt, number in the answer, text, state.
- `evidence`: task, attempt, number, what the worker wrote (claim, source, location, quote), and what the check found: source type, `unit_id` (a row of `document_units`, and through it the file, its SHA-256, the locator, the extraction method, confidence and warnings), `source_task_id`, state and problem.
- `finding_evidence`: which evidence supports which finding.

A new attempt adds rows and keeps the earlier ones. Results from before migration 7 get no rows.

## Acceptance criteria

- [x] Every finding of a `COMPLETED` task has linked evidence that is `sourced` or `unverified`, unless the owner accepted it.
- [x] Evidence from a document leads to the exact unit, and through it to the file and its SHA-256.
- [x] A part of the document that was not in the approved request cannot serve as evidence.
- [x] Model knowledge does not become `sourced` by passing through another task.
- [x] Neither does a finding (Phase 4.1). A quote that was checked against its source stays `sourced` through any number of tasks.
- [x] The check makes no provider call and sends nothing.
- [x] A held result does not reach dependent tasks, and a plan with one still settles.
- [x] The owner can accept, repeat or reject a held result. No MCP tool can.
- [x] Error texts and audit entries of the gate hold numbers and fixed texts only, never text from a document or an answer.
- [x] A v6 database upgrades with every row unchanged.

## Failure cases

| Case | Result |
|---|---|
| Evidence has a wrong form, or `supports` names a finding that does not exist | Malformed output: the existing retry, then `FAILED` |
| No findings, a finding without evidence, an unknown source or part, a quote that is missing or not in the source | `ESCALATED` with the numbers of the findings and evidence |
| The process stops during the check | The task stays in `REVIEW`; the next pass finishes it |
| Two processes check the same task | One wins; the other changes nothing |
| The check itself fails | `ESCALATED`, never `COMPLETED` |
| The database is locked | The task stays in `REVIEW` and is tried again |
| A dependency finished before migration 7 and has no registry rows | Evidence from it is `unverified` |
| A dependency was checked before Phase 4.1 and has a quote of a finding recorded as `sourced` | The record stays as it is and readable. The quote is traced again and does not pass on as `sourced` |

## Known limits

- **`sourced` means that the quote is there, not that the finding follows from it or is true.** A worker can quote a real sentence and draw a wrong conclusion. A very short quote proves little.
- **A correct finding of an earlier task is `unverified` in a later task too.** The check cannot tell a right conclusion from a wrong one. The later task gets `sourced` only if it repeats the quote behind the finding.
- The rule follows `depends_on` only. If Claude copies a finding into the `context` of a new task, it counts as context, and a quote of it is `sourced`.
- A finding that something is missing from a document ("no termination clause") has no quote. It is held, or `unverified` if the worker names model knowledge as its source.
- A worker can also name model knowledge for something it read in the document. The finding then passes as `unverified`, not as `sourced`.
- A quote that joins several document units, for example two OCR lines, is held.
- **How often real answers are held is not known.** The worker prompt asks for numbers, exact quotes and source names. DeepSeek followed it in the one real task so far, with a short text as `context`. Documents, scans, results of earlier tasks and held results have only been tested with mock answers. If many good answers are held, the prompt needs work, not the check.
- Only answers that the worker calls complete are recorded. `partial`, `blocked` and `failed` answers are kept with the task as before, without registry rows.
- The worker of a dependent task does not see the states of the findings it receives. Its own evidence still gets them.
- `orchestra review` refuses input that is not typed in a terminal. It cannot tell the owner from another person or program with a terminal on this Mac.
- The `summary` is not checked. Neither is the report that Claude writes in api mode; it gets the state of each finding.
- Text that OCR read wrongly is still `sourced`. The registry shows the confidence and warnings of the unit.
