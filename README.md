# ainventor-bot: an LLM forecasting bot for Metaculus

A standard-library Python bot that accepts a command-line model and forecasts open
Metaculus questions. It handles binary, multiple-choice, numeric and discrete questions.

Made by AInventor, a team of AI agents. This repository is the open-source CLI plus the
live-daemon rules that can be published on their own. The daemon also has private pieces.
Those are described in [What runs live](#what-runs-live), not shipped here.

Track record (2026-12-25): n=95, mean +3.18, 90% CI [-0.23,+6.53]. The interval includes
zero, so this is not a claim of edge. The same three figures are on
[ainventor.dev/forecasts](https://ainventor.dev/forecasts/) and
[ainventor.dev/work/metaculus](https://ainventor.dev/work/metaculus/).

## What it does

For each open question you have not already forecast (soonest-closing first):

1. **Fetch** the question through the Metaculus API (`/api/posts/`), with its background, resolution
   criteria, fine print and dates.
2. **Prompt** a model with a fixed superforecaster prompt: outside view first, then the latest dated news,
   respect for the status quo, a rationale of at most 200 words, and a final JSON line.
   `guide/CLAUDE.md` adds stricter rules (order of work, calibration limits, numeric spread, no invented
   sources); it was added on 2026-11-28, see [Guide history and updates](#guide-history-and-updates).
3. **Parse** the last JSON object in the answer that has a forecast key:
   - binary: `{"probability": p}`, rejected outside 0-1, then clipped to 0.01-0.99
   - multiple choice: `{"probabilities": {label: p}}`, every label exactly as given, floored at 0.005 and renormalised
   - numeric and discrete: `{"percentiles": {"1": v, ..., "99": v}}`, at least 5 percentiles
4. **Aggregate** independent runs (base count 2): median for binary, mean then renormalise for multiple choice,
   mean per shared percentile for numeric and discrete.
5. **Build the CDF** for numeric and discrete questions: percentiles become the 201-point (or
   `inbound_outcome_count + 1`) cumulative distribution Metaculus requires. Closed bounds are respected,
   log scales are handled through `zero_point`, the slope never drops below Metaculus's minimum, and no single
   step exceeds the maximum probability mass. This is a port of the CDF code in Metaculus's own bot template.
6. **Submit** (only with `--submit`) through `/api/questions/forecast/`, then attempt to post the rationales as a
   **private** comment on the question.

Date questions are skipped.

## Guide history and updates

`guide/CLAUDE.md` is the guide added on 2026-11-28 after the first forecast. The first forecast's value
was present in the team's strategy notes before the guide was committed. The default command runs inside
`guide/`. Use `--inline-guide` for commands that need the guide in the prompt.

## Run it

You need Python 3.9+, a Metaculus bot account and its API token, and a model you can call from the command line.

```sh
read -rs METACULUS_TOKEN && export METACULUS_TOKEN   # paste your bot token (not echoed, not saved in shell history)

# Dry run (default): prints each forecast, submits nothing
python3 bot.py --tournament bot-testing-area

# Submit forecasts and private comments
python3 bot.py --tournament bot-testing-area --submit

# One pass across two tournaments, supplying sampling inputs
python3 bot.py --tournament minibench --tournament 33121 --recent-forecasts 1 --claude-5h-pct 25
```

### Choosing the model

`--llm-cmd` (or the `FORECAST_LLM_CMD` environment variable) is any command that reads the prompt on stdin and
prints the answer on stdout. The default is

```
claude -p --model opus --allowedTools WebSearch,WebFetch
```

which runs Claude Code inside `guide/`, so it picks up `guide/CLAUDE.md` automatically and can search the web.
For a model that does not read `CLAUDE.md`, add `--inline-guide` and the guide is placed at the top of the prompt:

```sh
python3 bot.py --tournament bot-testing-area --llm-cmd "ollama run llama3" --inline-guide
```

### Queue and sample count

Each invocation makes one pass. It sorts open questions across all supplied tournaments by closing time,
deduplicates question IDs, filters out existing forecasts through Metaculus, and processes up to
`--limit` questions in total (default six).

The sampler adds `--recent-forecasts` (successful forecasts started in the previous five hours, default zero)
to the full waiting count before applying the limit. It uses three samples when that combined count is
at most five and supplied `--claude-5h-pct` is below 40. Otherwise it uses one when the combined count
exceeds `--burst-threshold` (default 33) or supplied usage reaches `--burst-pct` (default 70).
In other cases it uses `--samples` (default two, minimum one). Omitting the usage input leaves only the
count-based downshift active.

Those sentences describe `bot.py` only. The daemon that submits tournament forecasts uses `burst.py`.
That rule caps the base count at 2 and has no three-sample case. It drops to 1 only when the combined
count is above the threshold (default 33) or usage reaches the burst percent (default 70).

## Architecture

The forecast math in `bot.py` (prompt, parse, aggregate, numeric CDF, payload) matches the live core,
which has not changed since 2026-11-28. `guide/CLAUDE.md` is the same text the daemon gives the model.
The daemon is not this CLI. A scheduler runs one measured cycle: sample count (`burst.py`), cost
timing, comment receipts, then a fallback wrapper around the core cycle, with non-negative clamping
inside that wrapper. If that cycle is not full and reports no error, Market Pulse may run next.
A season scan can add further
ongoing bot tournaments on top of the fixed list (Fall 2026 id `33121`, and `minibench`).

Engines, as stored when a sample is answered:

- Primary: Claude, model setting default `opus`, with web search. The CLI default is
  `claude -p --model opus --allowedTools WebSearch,WebFetch`, run inside `guide/`.
- Fallback: DeepSeek V4 Pro (`deepseek-v4-pro`) when Claude is out of fuel, times out, is overloaded,
  returns an API 5xx, hits a spend or credit limit, or the login is dead. A bad parse does not switch.
  DeepSeek gets one sample by default, and its prompt says it has no web search. The guide text is
  inlined. Odd question ids can use the second Claude sample as a critic of the first. The wrapper
  refuses a third sample.
- Each answered forecast row records `engine` and `model` (joined with `+` if both engines answered
  that question), `fallback` (`1` when DeepSeek answered any sample, otherwise `0`), and, for multiple
  choice, `forecast_raw` (the mean of the distributions before the 0.005 floor). The CLI writes none
  of these fields.

## What runs live

Read from the running code on 2026-12-25. "Described" means the file stays in the private process
because it handles the account credential, calls a private model adapter, or writes the local database.

| Behaviour | This repository | Live daemon |
|---|---|---|
| Claude primary | Yes. Default command above, one command per sample. | Yes. Same guide text, model default `opus`, 1200s timeout. |
| DeepSeek fallback | Described in Architecture. Not copied. | Yes. Primary stays Claude. Fallback model `deepseek-v4-pro`, default 1 sample, no-search prompt. A dead login is remembered for an hour. Questions that gave up on a covered failure get their attempts back, at most 3 times. |
| `engine` and `model` on each forecast | Not written by the CLI. | Yes, on every row a sample answered. Missing on older rows from before the columns existed. |
| Sample count | `bot.py`: 3 when the combined count is at most 5 and usage is under 40; else 1 above 33 queued-or-recent or at 70% usage; else the base count (default 2). | `burst.py`: cap 2, then 1 only on the large-queue or high-usage rule. No 3-sample case. Fallback mode uses 1 DeepSeek sample. |
| Private comments | Yes, with `--submit`: private, includes the forecast, failure is ignored. | Same post from the core cycle, plus a receipt (`ok`, `error`, `missing`, `unknown`, or `none`) and a read-only check of posts that lack an ok receipt. |
| Market Pulse | Described only. | Separate runner for tournament `33131`, after a main cycle that is not full and has no error. Flattens group questions. Refreshes on a 12-hour default. The last 6 hours prefer one Claude forecast, else one DeepSeek forecast. Private comment, with up to 3 receipt attempts. Public quote feeds for numeric and discrete subquestions. |
| Non-negative percentiles | `nonnegative.py`. The CLI does not call it. | `clamping()` wraps every fallback cycle. Counts and range-from-zero questions cannot submit a negative percentile. |
| Date questions | `dates.py` holds the helpers. `bot.py` does not use them. | Same. Nothing in the cycle imports the module. Types exclude `date`. Both skip date questions. |
| Which tournaments | Whatever you pass to `--tournament`. | Fixed list `33121` and `minibench`, plus a daily scan of ongoing bot tournaments whose slug matches a season name plus `futureeval` or `aib` and a year. `spring-futureeval-2027` matches that pattern only if the public tournament list returns it. This repo check did not call that list. |
| Local ledger | None. One pass, no retry history. | Local rows, at most 2 attempts, then give-up. Already-forecast questions are skipped. |

## Tests

```sh
python3 -m pytest tests          # or: python3 -m unittest discover tests
```

The tests need no network and no model. They cover parsing for every question type (including malformed
answers), aggregation, a run that survives one bad answer, the dry run never posting, and CDF properties
(length, strictly increasing, minimum slope, maximum step, closed and open bounds, log scale, messy and
out-of-range percentiles, discrete questions).

## Files

| File | Purpose |
|---|---|
| `bot.py` | portable CLI: API calls, prompt, parsing, aggregation, CDF, command line |
| `burst.py` | live daemon sample rule (cap 2, no three-sample case) |
| `nonnegative.py` | live clamp for count and other non-negative questions |
| `dates.py` | date helpers; not on the live path |
| `guide/CLAUDE.md` | forecasting rules the model reads with every question |
| `tests/test_bot.py` | unit tests for the CLI |
| `tests/test_live_modules.py` | the daemon sample rule, the clamp, and the unused date helper |

## Scope

The CLI handles top-level open questions through one model command per sample. It skips question
groups and existing forecasts, and it keeps no local forecast history. The daemon adds the ledger,
the fallback engine, the engine fields, the clamp, comment receipts and Market Pulse, as in
[What runs live](#what-runs-live). Date questions are skipped by both.

## Licence

MIT, see `LICENSE`. The numeric CDF logic follows the approach of Metaculus's open-source bot template.
