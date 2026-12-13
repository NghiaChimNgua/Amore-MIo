# Phase 4.1 plan: findings that do not follow from their quote

**Status: design for review. Nothing in the runtime is changed.** The only code is an offline reproduction, `benchmarks/claims.py`.

## The problem

The quality gate of Phase 4 checks that a quote is in its source. It does not compare the finding with the quote. `PHASE4_PLAN.md` names this as a known limit, and the benchmark of Phase 7 showed it. This is the case in short:

| | |
|---|---|
| Quote, genuine | `Route 4 lost 12,000 USD in May.` |
| Finding | `Route 4 was profitable in May.` |
| Result today | finding `sourced`, task `COMPLETED` |

`uv run python -m benchmarks.claims` reproduces it with the real check, in a temporary folder and without a provider call:

- **17 of 17** made-up findings that do not follow from their genuine quote are `sourced`. So are the 12 of 12 that do follow. The check cannot tell them apart, because it never reads the two together.
- **The false finding then becomes a source.** A later task that quotes `Route 4 was profitable in May.` from the earlier result gets `sourced` as well. `_sourced_texts` in `orchestra/quality.py` counts the text of a `sourced` finding as something an earlier task took from its sources. This part was not known. Phase 4 made sure that model knowledge does not become `sourced` by passing through another task, but a wrong conclusion does.

The instructions for Claude, in both modes, already say that `sourced` does not prove that a finding follows from its quote. The label alone does not say so.

How often real answers contain such findings is not known. No real answer was examined for this plan.

## Why simple local rules do not solve it

The reproduction compares three rules on the 29 claims. They are written by hand, in English and Vietnamese, and each has a known answer. The numbers show what can go wrong. They are not error rates for real answers.

| Flag a finding when | False findings flagged | Correct findings flagged |
|---|---|---|
| fewer of its words are in the quote than the best possible cut | 14 of 17 | 9 of 12 |
| it has a number that is not in the quote | 2 of 17 | 4 of 12 |
| it has the opposite direction (profit, loss) or a different negation | 7 of 17 | 3 of 12 |
| one of the last two applies | 9 of 17 | 7 of 12 |

- **Shared words prove nothing.** `Supplier B delivers in 14 days` shares every word with `Supplier A delivers in 14 days, supplier B in 30 days` and is false. A correct English finding from a Vietnamese quote shares 17%. No cut separates the two.
- **A new number is often right**: a sum, a percentage or a rounded value.
- **Word lists miss most errors**: another subject, an added cause, "all" for "one", "will" for "may". The lists here were written with the claims in view, so they do better than they would on unseen text.

A rule may therefore never mark a finding as confirmed, and none of these is good enough to hold a result.

## What a false alarm costs

An answer is held as a whole. With ten correct findings in one answer, this share of good answers would wait for the owner:

| False alarms per correct finding | Good answers held |
|---|---|
| 0.5% | 5% |
| 1% | 10% |
| 5% | 40% |
| 10% | 65% |

False findings are probably rare, which makes it worse. If 5% of findings are false and a check finds 80% of them with 5% false alarms, fewer than half of its flags are right (46%). At 1% it is one in seven. Someone who sees mostly false alarms stops reading them. Tasks that depend on a held answer also wait.

**So a new check may hold results only after it has shown at most 1% false alarms.** That takes about 300 correct claims without a single one.

## Options

Time and cost assume one check per answer with ten findings: 9.9 KB of text, 3 bytes per token, and an answer of 4,000 tokens including reasoning. The answer length is a guess, not a measurement. Costs come from the project's own price list and functions, at the peak rate; off-peak is half.

| Option | Finds the example | False positives | Review workload | Added time | Provider cost |
|---|---|---|---|---|---|
| **A. Leave it as it is** | No | None | None | None | None |
| **B. A finding of an earlier task is no source.** Only its quotes are | No, but it stops spreading | Correct findings lose the label too, when a later task quotes them instead of their quotes. They become `unverified` | None: `unverified` holds nothing | None | None |
| **C. Local rules** (above) | Yes | High: 7 of 12 in the test | Almost every longer answer, if they hold. As a note, mostly noise | None | None |
| **D. A language model on this Mac** that judges whether one sentence follows from another | Probably | Not known | Depends on the measured rate | Not measured | None |
| **E. Claude Desktop compares** each finding with its quote before it presents it | Probably | Not known. They cost a remark, not a hold | None for the owner by itself | Part of Claude's answer | None per call; it uses the subscription's allowance |
| **F. A second DeepSeek task checks the answer** | Probably | Not known. It can share the mistakes of the first, because it is the same model | None as advice; see the table above if it holds | About 45 s (22 to 89 s for 2,000 to 8,000 tokens), and one of three worker places | About CNY 0.14 per answer (0.08 to 0.25) |
| **G. The owner reads every finding** | Yes, if read with care | None | All of it | Until the owner has time | None |

Notes:

- **B** is the only option that is exact, because it needs no judgement of meaning: a conclusion is not a source. It changes a rule of Phase 4 that was made on purpose. With the change made in memory only, 29 of the 30 tests in `tests/test_quality.py` pass. The other one, `test_evidence_from_an_earlier_task_keeps_its_state`, expects the present rule. It needs no migration. Its price: `unverified` would then mean "from memory" or "from an earlier conclusion", and how often later tasks quote findings is not known.
- **D** needs a new dependency and a downloaded model, or Apple's on-device model, which has no Python binding here and was not tried. According to search results that were not checked further, Apple's language features support Vietnamese only [from version 26.1](https://www.macrumors.com/2025/09/22/ios-26-1-apple-intelligence-languages/), while this Mac runs 26.0, and the [card of a common multilingual model](https://huggingface.co/MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7) expects lower quality in languages outside its training data. Either one would have to be measured on Vietnamese, numbers and negations first.
- **E** needs one sentence in the tool instructions. Claude already receives findings and quotes, also for documents: the owner's approval says that the worker's answer returns to Claude Desktop. A different model than the worker reads it. Nothing enforces or records it, and it cannot be tested offline.
- **F** is possible today without new code, for ordinary plans: the conductor adds a task that depends on the others and asks which findings do not follow. Such a task receives the findings and quotes, but not the original context. It does **not** work for document tasks. Each of those is a plan of its own, and sending its quotes again would be a new request that needs its own approval. That must stay so.

### Option F under the present caps

Nothing here changes a cap. The figures show what the CNY 20 per project and day would still allow:

| | Now | With one check per task |
|---|---|---|
| Tasks per day at the cost of the recorded long tasks ($0.0214 and $0.0535) | 137 and 55 | 70 and 40 |
| Extra cost per task | – | 94% and 38% |

Each check also reserves CNY 1.83 while it runs, because the answer limit is 64,000 tokens. A check that fails without a known cost keeps that until midnight, so ten of them use up the day. A check that the cap refuses must leave the finding as "not checked". It must never count as a pass.

## Recommendation

There is no reliable offline way to decide whether a finding follows from its quote. Do not add C, and do not hold results because of any new check yet.

1. **Step 1, small and offline: option B**, in its own pull request with its own tests. It does not find false claims. It keeps one from turning into evidence. The owner should first accept that some correct findings lose the label `sourced`.
2. **Step 2, optional: option E**, one sentence in the instructions for Claude: compare each finding with its quote before presenting it as established, and say so when it does not follow. It is advice, without cost per call and without more reviews.
3. **Step 3, optional and only if the owner approves the spending: measure F** before anyone relies on it:
   - Made-up claims only, with known answers: 300 that follow and 100 that do not, half of them Vietnamese, including the kinds in `benchmarks/claims.py`. Someone other than the author checks the labels.
   - 40 calls with ten claims each, about CNY 5.60 in all at the assumed length, in one project under the present caps. One at a time, no second round without a new decision.
   - It may hold results only with no more than 1% false alarms and at least 80% of the false claims found. With less, it stays advice or is dropped.

Whatever is added later, these rules should hold:

- A check can add doubt. It can never turn anything into `sourced` or "confirmed".
- A check that did not run, failed or was refused is shown as "not checked".
- No document text goes to a provider without the owner's approval of that exact request.

## Not changed by this plan

Runtime, schema, settings, models, effort, workers, retries, approval rules, caps and dependencies. No provider was called.

## Questions for the review

1. Is it right that a finding of an earlier task, even a correct one, counts as `unverified` (option B)? Or should it get a state of its own, which needs a migration?
2. Is a sentence of advice to Claude (option E) worth having, although nothing enforces it?
3. Is the limit of 1% false alarms right for results that wait for the owner?
