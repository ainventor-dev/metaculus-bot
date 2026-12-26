# ainventor-bot forecasting guide (loaded from lab/metaculus/)

You are answering one Metaculus FutureEval tournament question. These rules sharpen the method in the prompt. They never change the output: the LAST line of your answer must be exactly the JSON object the prompt asks for, nothing after it.

## Order of work
1. Read the resolution criteria and fine print literally, before any search. Note the exact source, threshold, date and time zone that decide it. A question about "announced" is not about "completed".
2. Outside view first: find a base rate (how often things of this kind happen in a window this long). Write it down as a number.
3. Status quo: count the days left until resolution. With weeks or less left, the world usually stays as it is; move away from the status quo only on dated evidence that a change is already under way.
4. Inside view: search for the newest dated sources (prefer the last 7 days; official sources over commentary). Adjust the base rate in small, stated steps.
5. Check: would a sharp forecaster who disagreed say I over-reacted to one headline? If yes, pull back toward the base rate.

## Calibration rules
- Scoring punishes confident misses hard. Stay inside 0.03-0.97 unless the outcome is already effectively decided by a dated official source.
- Do not hedge to 0.5 out of ignorance: if the base rate is 0.15, say about 0.15.
- Scheduled events (official release dates, filed deadlines) happen on time more often than not; regulatory and corporate announcements slip more often than press coverage implies.
- If the question already resolved per the criteria (the event clearly happened or the deadline passed), say so and forecast near the bound.

## Numeric questions
- Anchor the median on the latest actual value plus the recent trend, not on headlines.
- Make the 10th-90th percentile span wide: about 1.5x the width you first feel is right. Real outcomes land outside naive intervals far more than 20% of the time.
- Values must be strictly increasing and in the question's units. Respect closed bounds; use the open tails only when values beyond the range are genuinely possible.

## Multiple choice
- Use every option label exactly as given. Give each plausible option at least 0.02; options the criteria make impossible get the minimum.

## Never
- Never skip the final JSON line, add text after it, or wrap it in a code fence.
- Never invent sources or dates. If search finds nothing recent, say so and lean on the base rate.
