# Phase 5 plan: cost tuning

The earlier documents name Phase 5 but do not specify it. The only concrete item is "exact off-peak pricing" (`IMPLEMENTATION_LOG.md`, Phase 1); the budgets once planned here were built in Phase 3.0. This file is the specification.

**Status: built, merged (pull request #4) and in use since 2026-12-13.** Tests use mock providers. One real DeepSeek call, outside peak hours and without cached input, was recorded at half price, as expected. DeepSeek's usage page shows the same charge for an hour whose only request has the same token counts.

## Goal

Count what a DeepSeek call really costs, where DeepSeek documents it, without counting less than it can cost at the documented prices.

Before Phase 5 every DeepSeek call counted at the peak price, although DeepSeek charges half outside its peak hours. All priced calls in the production ledger until then ran on a weekend, so they count at twice their documented price. Outside peak hours the CNY 20 cap stopped a project after about CNY 10 of real spending.

## Owner's policy

80% output quality and speed, 20% cost. Nothing here changes a model, its effort, the answer length, the number of workers, the retries, a cap, a limit or the exchange rate. No task waits for a cheaper hour.

## Scope

In scope:

- The off-peak rate of DeepSeek for the recorded cost of a finished call.
- Cached and uncached input: check the prices, and keep inconsistent token counts from lowering a cost.
- `orchestra usage` shows the peak hours and the rate at that moment.

Not in scope:

- Reservations. They stay at the full peak price (see below).
- Delaying tasks to off-peak hours, and Anthropic's Batch API: both cost speed.
- Changing the order of the worker prompt for more cache hits: its effect on quality needs real calls to measure.
- Changing the worker model: see "For the owner".
- A dashboard (Phase 6), benchmarks (Phase 7) and new schema.

## Prices checked

Official provider documentation only, read on 2026-12-13. Prices are never fetched at runtime.

| Page | What it says |
|---|---|
| [DeepSeek, Models & Pricing](https://api-docs.deepseek.com/quick_start/pricing), also in [Chinese](https://api-docs.deepseek.com/zh-cn/quick_start/pricing) | Peak prices for cached input, uncached input and output. Off-peak is half, for every category. Peak hours: 01:00–04:00 and 06:00–10:00 UTC, Monday to Friday, except Chinese public holidays |
| [DeepSeek, Create Chat Completion](https://api-docs.deepseek.com/api/create-chat-completion) | `prompt_tokens` equals `prompt_cache_hit_tokens` plus `prompt_cache_miss_tokens` |
| [DeepSeek, Context Caching](https://api-docs.deepseek.com/guides/kv_cache) | Caching is on by default and not guaranteed. The page names no charge for storing |
| [DeepSeek, news of 2026-09-10](https://api-docs.deepseek.com/news/news260910) | From 2026-09-14, `deepseek-v4-pro` requests go to V4.1-Flash at Flash prices until V4.1-Pro launches |
| [Anthropic, Pricing](https://platform.claude.com/docs/en/about-claude/pricing) | Input, output, cache write and cache read prices. The page names no time-based rate |

All prices in `config/models.yaml` match these pages. None changed.

What the pages leave open, and what the runtime does:

| Open question | Treatment |
|---|---|
| Which moment of a call decides its rate: sending, processing or the end | Half price only if the whole call was outside peak hours |
| How exactly the provider's clock matches this Mac | Five minutes before and after each call must be off-peak too |
| Dates of Chinese public holidays (not on the page) | Holidays count as ordinary weekdays, so at the peak price in peak hours |
| `deepseek-v4-pro`: the pricing page lists its own, higher price; the news says Flash prices | The higher price stays, also if the reply names `deepseek-flash`. DeepSeek billed that price on 2026-12-13 |

## Rules

1. **Before a call: the maximum at peak price.** The reservation counts every byte as an uncached token and the full answer, as before. A call that starts off-peak can run into peak hours, so it is not reserved at half.
2. **After a call: the documented rate.** The recorded cost is cached input, uncached input and output at list price. It is halved only under the conditions above.
3. **Unknown cost: the maximum stays.** A call that failed, timed out or was cut off keeps its full reservation, off-peak too.
4. **Contradictory token counts count as uncached.** If the cached and uncached tokens do not add up, the higher uncached number is used.
5. **If another model answers than the one requested, the dearer of the two counts.**
6. **The rule is configuration** (`off_peak` in `config/models.yaml`). Without it, everything counts at the peak price. A malformed rule stops the start with a message, before any call.
7. Costs that are already recorded do not change.

## Acceptance criteria

- [x] An off-peak call is recorded at half, for cached input, uncached input and output.
- [x] A call that touches peak hours, or comes within five minutes of them, is recorded in full.
- [x] The reservation is the same at every hour, and a call whose maximum at peak price does not fit is refused off-peak too.
- [x] A call without a known cost keeps its full reservation off-peak.
- [x] Claude API costs do not change.
- [x] Caps, limits, exchange rate, models, effort, answer length, workers and retries are unchanged.
- [x] No schema change.
- [x] The owner sees the peak hours and the current rate in `orchestra usage`.

## Known limits

- **This does not lower DeepSeek's bill.** It corrects the count. Off-peak, a project can now do up to twice as much work before the cap stops it, so its real spending can come closer to CNY 20.
- **The half price depends on this file being right.** If DeepSeek ends the discount or moves its peak hours, off-peak calls count too low, by up to half, until `config/models.yaml` is changed. The same holds for any price rise. Check the page when DeepSeek announces new prices.
- The costs are estimates. They were compared with DeepSeek's usage page once, for 2026-12-13, a Sunday (`IMPLEMENTATION_LOG.md`, Phase 5). The page shows hourly totals, and the same API key had requests that are not in the ledger, so it does not prove the cost of a single call. No charge in peak hours has been compared, and no real call in or across peak hours, or with cached input, has been recorded with this code yet.
- A call near or across peak hours, or in peak hours on a Chinese public holiday, can count at up to twice its real cost.
- The ledger does not store which rate was used. It follows from the start time, the duration and the tokens of the call.
- Costs recorded before Phase 5 stay at the peak price, so totals in `orchestra usage` mix both.
- The ledger stores the model that was requested. If DeepSeek answers `deepseek-v4-pro` requests with another model, the ledger does not show it. DeepSeek's usage page names the billed model, which need not be the one that answered.

## For the owner

**Which DeepSeek model should the workers use?** DeepSeek cites tests that put V4.1-Flash ahead of V4-Pro on quality, cost and speed. It also says that it is phasing V4-Pro out and that `deepseek-v4-pro` requests already go to V4.1-Flash. The pricing page still lists `deepseek-v4-pro` as its own model at more than three times the price, and on 2026-12-13 DeepSeek billed that price. Which model really answers is not known. This is the largest cost question left, and it also concerns quality. It needs a comparison on real tasks, so nothing is changed here.
