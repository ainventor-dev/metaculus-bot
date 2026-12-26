"""Non-negative percentiles for count and quantity questions.

The live daemon wraps `bot.aggregate` and `bot.numeric_cdf` with `clamping()`
for one forecast cycle, so every engine stores and submits the clamped values.
The portable CLI does not call `clamping()` on its own.

A numeric or discrete question is non-negative when its range starts at 0 or
its title asks for a count or a snowfall amount. Percentiles below 0 are raised
to 0. The CDF is still built by `bot.numeric_cdf`, including the small tail the
API requires on an open lower bound. Signed quantities and date questions pass
through unchanged.
"""

import contextlib
import re

import bot

FLOOR = 0.0
COUNTING = re.compile(r"\b(?:how many|number of|count of|snowfall|inches of snow|snow)\b", re.IGNORECASE)


def floor_for(question):
    """The lowest sensible percentile value for this question, or None when negative values are meaningful."""
    if (question or {}).get("type") not in ("numeric", "discrete"):
        return None
    try:
        low = float((question.get("scaling") or {})["range_min"])
    except (KeyError, TypeError, ValueError):
        low = None
    if low == 0 or COUNTING.search(str(question.get("title") or "")):
        return FLOOR
    return None


def clamp(question, percentiles):
    """percentiles with every value below the floor raised to it; unchanged when the question is signed."""
    floor = floor_for(question)
    if floor is None or not isinstance(percentiles, dict):
        return percentiles
    out = {}
    for pct, value in percentiles.items():
        try:
            out[pct] = max(floor, float(value))
        except (TypeError, ValueError):
            out[pct] = value
    return out


@contextlib.contextmanager
def clamping():
    """While the block runs, aggregate and numeric_cdf clamp non-negative questions."""
    inner_aggregate, inner_cdf = bot.aggregate, bot.numeric_cdf

    def aggregate(question, samples):
        return clamp(question, inner_aggregate(question, samples))

    def numeric_cdf(question, percentiles):
        return inner_cdf(question, clamp(question, percentiles))

    bot.aggregate, bot.numeric_cdf = aggregate, numeric_cdf
    try:
        yield
    finally:
        bot.aggregate, bot.numeric_cdf = inner_aggregate, inner_cdf
