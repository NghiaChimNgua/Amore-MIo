# Delegation benchmark for Claude Desktop

Does it help when Claude Desktop gives part of the work to the DeepSeek workers? This benchmark compares two runs of the same small research task:

- **Delegated**: Claude Desktop reads and analyzes all the sources, decides how to split the task, and delegates suitable parts. The MCP server of this project records them and gives them to DeepSeek workers. Claude Desktop reviews their results and assembles the answer.
- **Claude only**: Claude Desktop answers the same question from the same sources without the server.

It compares three things: the quality of the answer, the time, and how much each run moves the meter of the 5-hour session in Claude Desktop. Next to them stands what DeepSeek used and cost.

**Status: built and tested offline. No run in Claude Desktop has been made, so there is no result.**

A person makes both runs by hand. This project has no way to drive Claude Desktop, and no other Claude interface takes its place here: another program has other instructions, other tools and other settings, so it would measure something else. The program in `benchmarks/delegation.py` gives the prompts, guides the person, takes the time, keeps the readings of the meter and scores the result. It calls no provider itself.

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

`run` first says how to prepare Claude Desktop, and then guides these steps:

1. Type the model and the thinking or effort setting, and whether web search, memory, past chats and other connectors are off.
2. **Reading before the run.** Open Settings > Usage and type the percentage shown as used for the current session, and the reset as shown.
3. Paste the prompt into a new chat. Press Enter at the moment you send it.
4. Press Enter at the moment the reply is complete.
5. **Reading after the run**, in the same way.
6. Type whether Claude was used for anything else.
7. Copy the whole reply and press Enter.

Two runs of different kinds, one directly after the other, are a pair. Use the same model and setting for both, and a separate new chat for each. Change the order from pair to pair. The names in Claude Desktop can differ between versions.

**The delegated run costs money.** The workers call DeepSeek with the key of the project. The server refuses a call that could pass the daily cap of a project, which is CNY 20. Every delegated run creates its own project, so each one has its own cap. The cap is a limit and not an estimate: the real cost is not known yet. The run is recorded in the database of the project like any other work.

## The session meter

Settings > Usage shows how much of the 5-hour session is used, in percent, and the time until its reset. The difference between the two readings of a run is its **displayed quota-use change**, in percentage points. The program saves the percentage, the time at which it was typed (from the clock of this Mac), the reset as it was typed, and the moment of the reset that follows from it.

**Use Claude for nothing else from the first reading of a pair to the last one.** The meter is shared by claude.ai, the desktop and phone apps and Claude Code, and scheduled tasks move it too. Both runs have to fit into the same session, so begin when enough time and quota are left. A session begins with the first message. If the page shows no reset, send one short message in another chat before the first reading.

A pair is marked `CONTAMINATED` and is not compared when:

- the readings are not from the same session (two resets may differ by 10 minutes, because they are typed by hand),
- the meter went down,
- the meter moved between the two runs, because of other use or because the page was updated late,
- the meter reached 100%,
- Claude was used for something else, or nobody confirmed that it was not.

A pair is marked `NOT COMPARABLE` when its texts or settings differ, when the switches were not confirmed to be off, or when no worker finished a task. When a pair is spoiled before the second prompt is sent, the program says so and stops, unless the person wants to go on.

**One pair is a pilot.** The report labels it that way. It shows that the steps work and gives a first impression. It is not a general performance claim, and several pairs of this one small task are not one either.

## What a plan sends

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
| How far did Claude move the session meter? | The displayed quota-use change, in points | Two readings typed by a person |
| What tokens and cost did Claude use? | **Not itemized** | Nowhere |

**Claude Desktop runs on a subscription.** Orchestra does not see its calls, tokens or limits and does not count them. The quota-use change is what Claude Desktop displays. It is not a count of tokens and not a cost, and nothing here turns it into one. A total cost of a run, or a claim that delegation saves money, is therefore not possible.

The report also marks a run when no plan or no finished worker task stands behind it, and when the reply holds no answer in the asked form.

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
- The session meter. A person reads and types it. The program notices readings that do not fit together, and not a wrong number that does.
- Small use of Claude elsewhere. If it does not move the display between the runs, only the answer of the person can show it.
- The model, the settings and the switches. The person types them, and nothing checks them.
- The exact start and end. They are key presses, so differences of a few seconds mean nothing. The time that a person needs to allow a tool counts in the delegated run.
- What Claude did with the findings. The server records plans and results, and not how Claude used them.
- Whether the instructions of a task stand on their own, and whether a finding says something wrong with a right number in it. The report lists findings with an unknown number, the withdrawn figure or the estimate, so that a person can read them.

## How far the comparison isolates delegation

The sources, the question, the answer form and the scoring are the same. The delegated prompt has one more paragraph, which asks for the delegation and names the project. These limits remain:

- **The meter is coarse.** With whole percents, the change of one run can be off by 1 point, and the difference of a pair by 2. The task is small, so both runs may move the display by the same few points or not at all. The report calls a difference of less than 2 points too close to tell apart.
- **How the meter counts is not known here.** A point is not a fixed number of tokens, it depends on the plan, and it may depend on the model and on text that was used shortly before. Points of different accounts, plans or days are not comparable.
- **Claude reads all the sources in both runs.** That is the intended workflow: Claude analyzes the task and checks the workers. It also means that delegation cannot save Claude the reading. A right answer in the delegated run can come from Claude's own reading. "Kept" means that the workers and the answer are both right, and not that Claude relied on the workers.
- **The delegated run has more than the workers.** It also has the server's instructions and tool descriptions, Claude has to write the source text out again for the workers, and it reviews their results. A difference can come from any of these.
- **The total effort is not the same.** DeepSeek works on top of Claude.
- **The task is small.** Claude alone can read all of it at once. A result says nothing about work that is too large for that.
- **Claude is told to delegate.** Whether it would choose to do so is not tested.
- **One pair proves nothing.** Answers differ from run to run. Three pairs can show a large difference at best.
- **Other conditions can differ**, such as the load on both services, the time of day, and an update of Claude Desktop between two runs.

Imported documents, with an approval for each request, are not part of this benchmark.

## What the offline tests show

They drive the real MCP server over its real connection with a plain test client. The queue, the workers, the DeepSeek request code, the call ledger and the evidence check are real. Only DeepSeek's answers are simulated. The tests show that the records of such a run are scored correctly, also with a misread number, an invented quote, retries, failed workers, a number that was copied wrongly, and a missing project.

**They show nothing about Claude Desktop**: not that its meter behaves as described here, that it splits the task well, finds the right tools, waits for the workers, reviews their findings or keeps to the answer form. Only a run by hand can show that.
