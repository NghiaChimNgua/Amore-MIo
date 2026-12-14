# Delegation benchmark for Claude Desktop

Does it help when Claude Desktop gives part of the work to the DeepSeek workers? This benchmark compares two runs of the same small research task:

- **Delegated**: Claude Desktop splits the task, the MCP server of this project records the parts and gives them to DeepSeek workers, and Claude Desktop reviews their findings and writes the answer.
- **Claude only**: Claude Desktop answers the same question from the same sources without the server.

**Status: built and tested offline. No run in Claude Desktop has been made, so there is no result.**

A person makes both runs by hand. This project has no way to drive Claude Desktop, and no other Claude interface takes its place here: another program has other instructions, other tools and other settings, so it would measure something else. The program in `benchmarks/delegation.py` gives the prompts, guides the person, takes the time and scores the result. It calls no provider itself.

## The task

`benchmarks/cold_store.py` holds four made-up sources (about 13,600 characters): a memo with the rules of a decision, and dossiers on three towns. The question is which town should get a cold store. The key has 22 checks: 15 facts, three first-year costs, the ranking, one disagreement between two passages, one fact that no source states, and one withdrawn figure. Each of the two traps, the withdrawn figure and an estimate, would change the winner.

## The steps

Run the commands in the project folder, because the report reads the database of the server that Claude Desktop uses. From another checkout, set `ORCHESTRA_ROOT` to the project folder. Keep `DIR` outside the repository.

```bash
uv run python -m benchmarks.delegation show                  # print both prompts; sends nothing
uv run python -m benchmarks.delegation run delegated DIR     # guide one delegated run and save it
uv run python -m benchmarks.delegation run claude-only DIR   # guide one run without the server and save it
uv run python -m benchmarks.delegation report DIR            # score all saved runs
```

`run` puts the prompt on the clipboard and then asks for five things:

1. Press Enter at the moment you send the prompt in a new chat.
2. Press Enter at the moment the reply is complete.
3. Copy the whole reply and press Enter.
4. Type the model and the thinking setting that Claude Desktop shows.
5. Type whether web search, memory, past chats and other connectors were off.

Use the same model and setting for both runs. Change the order from pair to pair. The names of the switches in Claude Desktop can differ between versions.

**The delegated run costs money.** The workers call DeepSeek with the key of the project. The server refuses a call that could pass the daily cap of a project, which is CNY 20. Every delegated run creates its own project, so each one has its own cap. The cap is a limit and not an estimate: the real cost is not known yet. The run is recorded in the database of the project like any other work.

A plan has no approval for each request, unlike a document. When you send the prompt, you agree that Claude passes its text on to DeepSeek. All of it is made up.

## What the report shows

| Question | Measure | Where it comes from |
|---|---|---|
| Is the answer right? | The 22 checks, in the same way for both runs | The copied reply |
| Does it rest on the sources? | Facts with a quote that is in the right source word for word and holds the value. Facts with a value that no source has | The copied reply |
| How was the work split? | Plans, tasks, dependencies, the longest chain, how much of each source reached a worker word for word, text that was sent twice, and numbers that Claude changed while copying | Records of the server |
| Were the workers right? | Facts found, facts with a genuine quote, states of the findings, held and failed tasks | Records of the server |
| Can `sourced` be trusted? | Quotes that the evidence check accepted although they are not in the original sources. The check compares a quote with the text that Claude sent | Records of the server |
| What happened between the workers and the answer? | Facts that were kept, repaired, lost, or passed on wrong or missing | Both |
| How long did it take? | The whole run, and for a delegated run the parts before, during and after the work of the workers | Key presses, and records of the server |
| What did DeepSeek use? | Calls, retries, tokens, recorded cost, and reserved amounts of calls whose cost is unknown | Records of the server |
| What did Claude use? | **Not itemized** | Nowhere |

**Claude Desktop runs on a subscription.** Orchestra does not see its calls, tokens or limits and does not count them. The report says so and gives no cost for Claude. A total cost of a run, or a claim that delegation saves money, is therefore not possible.

The report marks a run when no plan or no finished worker task stands behind it, when the reply holds no answer in the asked form, when the settings were not confirmed, and when runs had different texts or settings.

## Accepting the workflow

One delegated run shows that the intended flow works when all of this holds in its report:

1. It is not marked `NOT A DELEGATED RUN`, and the split has at least two tasks.
2. Every task is `COMPLETED`, or the summary of Claude says which one is not. Read this yourself.
3. DeepSeek has calls, tokens and a recorded cost, and nothing reserved with an unknown cost.
4. The reply holds an answer, with no invented value.
5. Nothing was passed on wrong or missing.

This is a check of the flow. It says nothing about whether delegation is better than Claude alone.

## What cannot be measured automatically

- The tokens, the cost and the thinking of Claude Desktop.
- The model, the settings and the switches. The person types them, and nothing checks them.
- The exact start and end. They are key presses, so differences of a few seconds mean nothing. The time that a person needs to allow a tool counts in the delegated run.
- What Claude did with the findings. The server records plans and results, and not how Claude used them.
- Whether the instructions of a task stand on their own, and whether a finding says something wrong with a right number in it. The report lists findings with an unknown number, the withdrawn figure or the estimate, so that a person can read them.

## How far the comparison isolates delegation

The sources, the question, the answer form and the scoring are the same. The delegated prompt has one more paragraph, which asks for the delegation and names the project. These limits remain:

- **Claude reads the sources in both runs**, because a plan can only carry text that Claude writes into it. A right answer in the delegated run can come from Claude's own reading. "Kept" means that the workers and the answer are both right, and not that Claude relied on the workers.
- **The delegated run has more than the workers.** It also has the server's instructions and tool descriptions, and Claude has to write the sources out again for the workers. A difference can come from any of these.
- **The total effort is not the same.** DeepSeek works on top of Claude.
- **The task is small.** Claude alone can read all of it at once. A result says nothing about work that is too large for that.
- **Claude is told to delegate.** Whether it would choose to do so is not tested.
- **One pair proves nothing.** Answers differ from run to run. Three pairs can show a large difference at best.
- **Other conditions can differ**, such as the load on both services, the time of day, and an update of Claude Desktop between two runs.

Imported documents, with an approval for each request, are not part of this benchmark.

## What the offline tests show

They drive the real MCP server over its real connection with a plain test client. The queue, the workers, the DeepSeek request code, the call ledger and the evidence check are real. Only DeepSeek's answers are simulated. The tests show that the records of such a run are scored correctly, also with a misread number, an invented quote, retries, failed workers, a number that was copied wrongly, and a missing project.

**They show nothing about Claude Desktop**: not that it splits the task well, finds the right tools, waits for the workers, reviews their findings or keeps to the answer form. Only a run by hand can show that.
