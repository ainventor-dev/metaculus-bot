"""Date-question helpers. The live daemon does not import this module.

Live question types stay binary, multiple choice, numeric and discrete, so date
questions are skipped. These helpers are the unpublished date path: the model
answers ISO-8601 percentiles, they become unix timestamps, and `bot.numeric_cdf`
builds the same continuous CDF a numeric question uses.
"""

from datetime import datetime, timezone
import json
import math
import re

import bot

TYPE = "date"
TYPES = tuple(bot.TYPES) + ((TYPE,) if TYPE not in bot.TYPES else ())
# 1900-01-01 .. 2300-01-01: anything outside is a parsing accident, not a forecast
EARLIEST, LATEST = -2208988800.0, 10413792000.0
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?(Z|[+-]\d{2}:?\d{2})?$")


def to_timestamp(value):
    """ISO-8601 date or datetime (or an already-numeric timestamp from the API) -> unix seconds, UTC."""
    if isinstance(value, bool):
        raise bot.BotError(f"not a date: {value!r}")
    if isinstance(value, (int, float)):
        stamp = float(value)
    else:
        text = str(value).strip()
        if not _ISO.match(text):
            raise bot.BotError(f"not an ISO-8601 date: {text[:40]!r}")
        text = text.replace(" ", "T", 1)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise bot.BotError(f"not a valid date: {text[:40]!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        stamp = moment.timestamp()
    if not math.isfinite(stamp) or not EARLIEST <= stamp <= LATEST:
        raise bot.BotError(f"date out of range: {value!r}")
    return stamp


def iso(stamp):
    return datetime.fromtimestamp(float(stamp), timezone.utc).strftime("%Y-%m-%d")


def normalise(question):
    """A copy whose scaling bounds are float timestamps (the API may send ISO strings), ready for numeric_cdf."""
    scaling = dict(question.get("scaling") or {})
    for key in ("range_min", "range_max"):
        if scaling.get(key) is None:
            raise bot.BotError(f"date question without scaling.{key}")
        scaling[key] = to_timestamp(scaling[key])
    if scaling.get("zero_point") is not None:
        scaling["zero_point"] = to_timestamp(scaling["zero_point"])
    if scaling["range_max"] <= scaling["range_min"]:
        raise bot.BotError("date question with an empty range")
    return {**question, "scaling": scaling}


def prompt(question):
    """The bot's numeric prompt, with the range shown as dates and the percentiles asked for as ISO-8601 dates."""
    question = normalise(question)
    scaling = question["scaling"]
    shown = {**question, "type": "numeric", "unit": None,
             "scaling": {**scaling, "range_min": iso(scaling["range_min"]), "range_max": iso(scaling["range_max"])}}
    text = bot.prompt(shown)
    keys = ", ".join(f'"{p}": "<YYYY-MM-DD>"' for p in bot.PERCENTILES)
    head, _, _ = text.partition(" Give your distribution as percentiles")
    return head + (" Give your distribution as percentiles of the resolution DATE, each an ISO-8601 date "
                   "(YYYY-MM-DD), strictly increasing and wide enough to cover genuine uncertainty."
                   f"\nJSON: {{\"percentiles\": {{{keys}}}}}")


def parse(question, text):
    """{percentile: unix timestamp}; rejects answers whose dates do not parse."""
    data = bot._last_json(text)
    raw = data.get("percentiles")
    if not isinstance(raw, dict):
        raise bot.BotError("no percentiles object")
    values = {}
    for key, value in raw.items():
        try:
            pct = int(key)
        except (TypeError, ValueError):
            raise bot.BotError(f"bad percentile key {str(key)[:10]!r}") from None
        if not 0 < pct < 100:
            raise bot.BotError(f"percentile {pct} out of range")
        values[pct] = to_timestamp(value)
    if len(values) < 5:
        raise bot.BotError("too few percentiles")
    return values


def cdf(question, percentiles):
    return bot.numeric_cdf(normalise(question), percentiles)


def payload(question, forecast):
    """Same continuous_cdf payload as a numeric question."""
    return {"probability_yes": None, "probability_yes_per_category": None, "continuous_cdf": cdf(question, forecast)}


def summary(forecast):
    median = forecast.get(50)
    return f"median {iso(median)}" if median is not None else "median ?"


def wiring_patch():
    """What would have to change in the core before date questions are forecast. None of this is live."""
    return json.dumps([
        "TYPES: add \"date\"",
        "prompt(): if kind == 'date': return dates.prompt(question)",
        "parse(): if kind == 'date': return dates.parse(question, text)",
        "payload(): if kind == 'date': return dates.payload(question, forecast)",
        "summary(): if kind == 'date': return dates.summary(forecast)",
    ], indent=1)
