#!/usr/bin/env python3
"""ainventor-bot: a small LLM forecasting bot for Metaculus tournaments (FutureEval, MiniBench).

For each open question in a tournament it asks an LLM (any command-line model) for independent forecasts,
parses the final JSON line of each answer, aggregates the runs (median for binary, mean for multiple choice and
numeric percentiles), turns numeric percentiles into the 201-point CDF Metaculus requires, and optionally submits
the forecast plus a private comment with the reasoning.

Standard library only. Python 3.9+.

Usage:
    read -rs METACULUS_TOKEN && export METACULUS_TOKEN   # paste your bot token; kept out of files and shell history
    python3 bot.py --tournament bot-testing-area              # dry run: print forecasts, submit nothing
    python3 bot.py --tournament bot-testing-area --submit     # submit forecasts and private comments
    python3 bot.py --llm-cmd "ollama run llama3" --inline-guide ...  # any command that reads a prompt on stdin
"""

from datetime import datetime, timezone
import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.metaculus.com/api"
TYPES = ("binary", "multiple_choice", "numeric", "discrete")
PERCENTILES = (1, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 99)
GUIDE_DIR = Path(__file__).resolve().parent / "guide"
DEFAULT_LLM_CMD = "claude -p --model opus --allowedTools WebSearch,WebFetch"


class BotError(Exception):
    pass


def _token():
    return os.environ.get("METACULUS_TOKEN", "").strip()


def _scrub(text):
    token = _token()
    text = str(text)
    return (text.replace(token, "***") if token else text)[:300]


# ---------------------------------------------------------------- Metaculus API

def _api(method, path, params=None, body=None, *, timeout=60, retries=2):
    """Metaculus sits behind Cloudflare, which answers bursts with HTTP 429: wait and retry."""
    for attempt in range(retries + 1):
        try:
            return _call(method, path, params, body, timeout)
        except BotError as error:
            if "HTTP 429" not in str(error) or attempt == retries:
                raise
            time.sleep(30 * (attempt + 1))


def _call(method, path, params, body, timeout):
    token = _token()
    if not token:
        raise BotError("Set the METACULUS_TOKEN environment variable to your bot account's API token")
    url = f"{API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Token {token}", "Accept": "application/json", "User-Agent": "ainventor-bot",
        **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            raw = reply.read().decode()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as error:
        raise BotError(_scrub(f"Metaculus HTTP {error.code}: {error.read().decode('utf-8', 'ignore')[:200]}")) from None


def open_questions(tournament):
    data = _api("GET", "/posts/", {"limit": 100, "tournaments": [tournament], "statuses": "open",
                                   "forecast_type": ",".join(TYPES), "include_description": "true"})
    found = []
    for post in data.get("results") or []:
        question = post.get("question")
        if question and question.get("status") == "open" and question.get("type") in TYPES:
            found.append((post["id"], question))
    return found


def already_forecast(post_id):
    details = _api("GET", f"/posts/{post_id}/")
    try:
        return details["question"]["my_forecasts"]["latest"]["forecast_values"] is not None
    except (KeyError, TypeError):
        return False


# ---------------------------------------------------------------- prompts

def _brief(question):
    parts = [f"Question: {question.get('title')}",
             f"Background: {(question.get('description') or '')[:4000]}",
             f"Resolution criteria: {(question.get('resolution_criteria') or '')[:3000]}",
             f"Fine print: {(question.get('fine_print') or '')[:2000]}",
             f"Question closes: {question.get('scheduled_close_time')}; resolves: {question.get('scheduled_resolve_time')}"]
    return "\n\n".join(parts)


def prompt(question, today=None):
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    kind = question["type"]
    head = (f"You are ainventor-bot, a careful superforecaster competing in the Metaculus FutureEval bot tournament. "
            f"Today is {today} (UTC).\n\n{_brief(question)}\n\n"
            "Method: use web search to find the latest relevant news and data (dated sources, as close to today as "
            "possible). Establish a base rate / outside view, then adjust for the specifics. Respect the status quo "
            "and the short time left before resolution. Read the resolution criteria literally. Be calibrated: avoid "
            "both overconfidence and timid hedging.\n\n"
            "Write a rationale of at most 200 words (key facts with dates, base rate, adjustments). Then, as the very "
            "LAST line, output only the JSON described below and nothing after it.\n")
    if kind == "binary":
        return head + 'JSON: {"probability": <number between 0.01 and 0.99>}'
    if kind == "multiple_choice":
        options = question.get("options") or []
        return head + ("JSON: {\"probabilities\": {<each option label exactly as given>: <probability>}} summing to 1. "
                       f"Options: {json.dumps(options)}")
    scaling = question.get("scaling") or {}
    bounds = (f"Range: {scaling.get('range_min')} to {scaling.get('range_max')}"
              f"{' (unit: ' + question['unit'] + ')' if question.get('unit') else ''}. "
              f"Lower bound is {'open (values below are possible)' if question.get('open_lower_bound') else 'closed'}; "
              f"upper bound is {'open (values above are possible)' if question.get('open_upper_bound') else 'closed'}.")
    keys = ", ".join(f'"{p}": <value>' for p in PERCENTILES)
    return head + (f"{bounds} Give your distribution as percentiles in the question's units, strictly increasing "
                   f"and wide enough to cover genuine uncertainty.\nJSON: {{\"percentiles\": {{{keys}}}}}")


# ---------------------------------------------------------------- parsing and aggregation

ANSWER_KEYS = ("probability", "probabilities", "percentiles")


def _last_json(text):
    """The last JSON object in the answer that carries a forecast key (nested objects are fine)."""
    text = text or ""
    decoder = json.JSONDecoder()
    for match in reversed(list(re.finditer(r"\{", text))):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, dict) and any(key in value for key in ANSWER_KEYS):
            return value
    raise BotError("No JSON forecast in the answer")


def _rationale(text):
    text = (text or "").strip()
    cut = max(text.rfind('{"probabilit'), text.rfind('{"percentiles'))
    return (text[:cut] if cut > 0 else text).strip()[-1800:]


def parse(question, text):
    """Turn one model answer into a forecast. Raises (BotError, KeyError, ValueError, TypeError) on bad output."""
    data = _last_json(text)
    kind = question["type"]
    if kind == "binary":
        p = float(data["probability"])
        if not 0 <= p <= 1:
            raise BotError(f"probability {p} out of range")
        return min(0.99, max(0.01, p))
    if kind == "multiple_choice":
        options = question.get("options") or []
        raw = {str(k).strip(): float(v) for k, v in (data.get("probabilities") or {}).items()}
        if set(raw) != set(options):
            missing = set(options) - set(raw)
            raise BotError(f"options mismatch (missing {sorted(missing)[:3]})")
        return _normalise({o: raw[o] for o in options})
    values = {int(k): float(v) for k, v in (data.get("percentiles") or {}).items()}
    if len(values) < 5:
        raise BotError("too few percentiles")
    return values


def _normalise(probabilities, floor=0.005):
    clipped = {k: max(floor, v) for k, v in probabilities.items()}
    total = sum(clipped.values())
    return {k: v / total for k, v in clipped.items()}


def aggregate(question, samples):
    kind = question["type"]
    if kind == "binary":
        return statistics.median(samples)
    if kind == "multiple_choice":
        options = question.get("options") or []
        return _normalise({o: statistics.mean(s[o] for s in samples) for o in options})
    keys = sorted(set.intersection(*(set(s) for s in samples)))
    return {k: statistics.mean(s[k] for s in samples) for k in keys}


# ---------------------------------------------------------------- numeric CDF (port of Metaculus's bot template)

def _location(value, low, high, zero):
    if zero is None:
        return (value - low) / (high - low)
    ratio = (high - zero) / (low - zero)
    if value == zero:
        value += 1e-10
    return (math.log((value - low) * (ratio - 1) + (high - low)) - math.log(high - low)) / math.log(ratio)


def max_pmf(size, wiggle=True):
    cap = 0.2 * (200 / (size - 1))
    return cap * 0.95 if wiggle else cap


def numeric_cdf(question, percentiles):
    scaling = question.get("scaling") or {}
    low, high, zero = float(scaling["range_min"]), float(scaling["range_max"]), scaling.get("zero_point")
    zero = None if zero is None else float(zero)
    open_low, open_high = bool(question.get("open_lower_bound")), bool(question.get("open_upper_bound"))
    size = int(scaling.get("inbound_outcome_count") or 200) + 1 if question["type"] == "discrete" else 201

    # monotone percentile values
    points, previous = {}, -math.inf
    span = abs(high - low)
    step = max(span * 1e-6, 1e-9)
    for pct in sorted(percentiles):
        value = max(float(percentiles[pct]), previous + step)
        points[pct] = value
        previous = value
    buffer = 1 if span > 100 else 0.01 * span
    for pct, value in list(points.items()):
        if not open_low and value <= low + buffer:
            points[pct] = low + buffer
        if not open_high and value >= high - buffer:
            points[pct] = high - buffer
    top, bottom = max(points), min(points)
    if open_high:
        if high > points[top]:
            points[100 - 0.5 * (100 - top)] = high
    else:
        points[100] = high
    if open_low:
        if low < points[bottom]:
            points[0.5 * bottom] = low
    else:
        points[0] = low
    mapping = sorted((_location(v, low, high, zero), pct / 100) for pct, v in points.items())
    # strictly increasing locations
    cleaned = []
    for loc, height in mapping:
        if cleaned and loc <= cleaned[-1][0]:
            loc = cleaned[-1][0] + 1e-9
        cleaned.append((loc, height))

    def height_at(location):
        if location <= cleaned[0][0]:
            return cleaned[0][1]
        if location >= cleaned[-1][0]:
            return cleaned[-1][1]
        for (x0, y0), (x1, y1) in zip(cleaned, cleaned[1:]):
            if x0 <= location <= x1:
                return y0 + (y1 - y0) * (location - x0) / (x1 - x0)
        return cleaned[-1][1]

    cdf = [height_at(i / (size - 1)) for i in range(size)]
    # standardise: bounds, minimum slope, maximum pmf
    lower_to = 0.0 if open_low else cdf[0]
    upper_to = 1.0 if open_high else cdf[-1]
    mass = (upper_to - lower_to) or 1.0
    for i, value in enumerate(cdf):
        f, x = (value - lower_to) / mass, i / (size - 1)
        if open_low and open_high:
            cdf[i] = 0.988 * f + 0.01 * x + 0.001
        elif open_low:
            cdf[i] = 0.989 * f + 0.01 * x + 0.001
        elif open_high:
            cdf[i] = 0.989 * f + 0.01 * x
        else:
            cdf[i] = 0.99 * f + 0.01 * x
    pmf = [cdf[0]] + [b - a for a, b in zip(cdf, cdf[1:])] + [1 - cdf[-1]]
    cap = max_pmf(size)

    def capped(scale):
        return [pmf[0]] + [min(cap, scale * p) for p in pmf[1:-1]] + [pmf[-1]]

    lo = hi = 1.0
    while sum(capped(hi)) < 1.0:
        hi *= 1.2
    scale = 1.0
    for _ in range(100):
        scale = 0.5 * (lo + hi)
        total = sum(capped(scale))
        if total < 1.0:
            lo = scale
        else:
            hi = scale
        if total == 1.0 or hi - lo < 2e-5:
            break
    pmf = capped(scale)
    inner = sum(pmf[1:-1]) or 1.0
    target = cdf[-1] - cdf[0]
    pmf = [pmf[0]] + [p * target / inner for p in pmf[1:-1]] + [pmf[-1]]
    out, running = [], 0.0
    for p in pmf[:-1]:
        running += p
        out.append(round(running, 10))
    return out


def payload(question, forecast):
    kind = question["type"]
    if kind == "binary":
        return {"probability_yes": forecast, "probability_yes_per_category": None, "continuous_cdf": None}
    if kind == "multiple_choice":
        return {"probability_yes": None, "probability_yes_per_category": forecast, "continuous_cdf": None}
    return {"probability_yes": None, "probability_yes_per_category": None,
            "continuous_cdf": numeric_cdf(question, forecast)}


# ---------------------------------------------------------------- the model

def ask_llm(text, llm_cmd=DEFAULT_LLM_CMD, inline_guide=False, timeout=1200):
    """Send the prompt on stdin to any command-line model and return its stdout.

    The command runs inside guide/, so Claude Code picks up guide/CLAUDE.md on its own (this is how the
    tournament bot runs). For other CLIs pass --inline-guide to put the guide at the top of the prompt instead.
    """
    if inline_guide:
        text = (GUIDE_DIR / "CLAUDE.md").read_text(encoding="utf-8") + "\n\n---\n\n" + text
    try:
        result = subprocess.run(shlex.split(llm_cmd), input=text, capture_output=True, text=True,
                                timeout=timeout, cwd=str(GUIDE_DIR))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BotError(f"model command failed: {error}") from None
    if result.returncode != 0:
        raise BotError(f"model command exited {result.returncode}: {result.stderr[-300:]}")
    return result.stdout


def decide(configured, queued, pct, *, recent_forecasts=0, limit=33, pct_at=70.0):
    """Choose samples using the current queue, recent forecasts and Claude usage."""
    combined = None if queued is None else queued + recent_forecasts
    if combined is not None and combined <= 5 and pct is not None and pct < 40:
        return {"samples_used": 3, "burst_downshift": False,
                "reason": f"{recent_forecasts} forecast in 5h + {queued} queued <= 5 and Claude 5h at {pct:g}% < 40%"}

    reasons = []
    if combined is not None and combined > limit:
        reasons.append(f"{recent_forecasts} forecast in 5h + {queued} queued > {limit}")
    if pct is not None and pct >= pct_at:
        reasons.append(f"Claude 5h at {pct:g}% >= {pct_at:g}%")
    burst = bool(reasons) and configured > 1
    return {"samples_used": 1 if burst else configured, "burst_downshift": burst,
            "reason": "; ".join(reasons) if burst else ""}


def forecast_question(question, samples=2, ask=None):
    ask = ask or ask_llm
    results, rationales, errors = [], [], []
    for _ in range(max(1, int(samples))):
        try:
            answer = ask(prompt(question))
            results.append(parse(question, answer))
            rationales.append(_rationale(answer))
        except Exception as error:
            errors.append(_scrub(error))
    if not results:
        raise BotError("; ".join(errors) or "no forecast")
    return aggregate(question, results), rationales


def summary(question, forecast):
    kind = question["type"]
    if kind == "binary":
        return f"{forecast:.0%}"
    if kind == "multiple_choice":
        top = max(forecast, key=forecast.get)
        return f"{top} {forecast[top]:.0%}"
    return f"median {forecast.get(50, '?')}"


# ---------------------------------------------------------------- one pass over a tournament

def run(tournament, **options):
    """Run one pass over a single tournament."""
    return run_tournaments((tournament,), **options)


def run_tournaments(tournaments, *, submit=False, samples=2, limit=6, llm_cmd=DEFAULT_LLM_CMD, inline_guide=False,
                    recent_forecasts=0, claude_5h_pct=None, burst_threshold=33, burst_pct=70.0):
    """Select samples once for the full unforecast queue, then handle its earliest questions."""
    if limit <= 0:
        return
    queue = [item for tournament in tournaments for item in open_questions(tournament)]
    queue.sort(key=lambda item: item[1].get("scheduled_close_time") or "")
    # Membership can overlap across tournaments. Count and forecast each question once.
    unique = {}
    for post_id, question in queue:
        unique.setdefault(question["id"], (post_id, question))
    waiting = [(post_id, question) for post_id, question in unique.values() if not already_forecast(post_id)]
    decision = decide(max(1, int(samples)), len(waiting), claude_5h_pct, recent_forecasts=recent_forecasts,
                      limit=burst_threshold, pct_at=burst_pct)
    for post_id, question in waiting[:limit]:
        title = (question.get("title") or "")[:100]
        try:
            forecast, rationales = forecast_question(
                question, decision["samples_used"], ask=lambda text: ask_llm(text, llm_cmd, inline_guide))
        except BotError as error:
            print(f"[error] {post_id} {title}: {_scrub(error)}", flush=True)
            continue
        note = summary(question, forecast)
        if not submit:
            print(f"[dry run] {post_id} {title}: {note}", flush=True)
            continue
        _api("POST", "/questions/forecast/", body=[{"question": question["id"], "source": "api",
                                                    **payload(question, forecast)}])
        comment = (f"ainventor-bot forecast: {note}\n\n" +
                   "\n\n---\n\n".join(f"Sample {i + 1}:\n{r}" for i, r in enumerate(rationales)))[:9000]
        try:
            _api("POST", "/comments/create/", body={"text": comment, "parent": None, "included_forecast": True,
                                                    "is_private": True, "on_post": post_id})
        except BotError:
            pass
        print(f"[submitted] {post_id} {title}: {note}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Forecast open Metaculus tournament questions with an LLM.")
    parser.add_argument("--tournament", action="append", required=True,
                        help="tournament id or slug, e.g. bot-testing-area or minibench (repeatable)")
    parser.add_argument("--submit", action="store_true", help="submit forecasts (default: dry run, print only)")
    parser.add_argument("--samples", type=int, default=2, help="base sample count before burst rules (default 2)")
    parser.add_argument("--limit", type=int, default=6, help="max questions across tournaments per pass (default 6)")
    parser.add_argument("--recent-forecasts", type=int, default=0,
                        help="successful forecasts started in the past five hours (default 0)")
    parser.add_argument("--claude-5h-pct", type=float, help="current Claude five-hour usage percent, if available")
    parser.add_argument("--burst-threshold", type=int, default=33,
                        help="downshift above this combined queue and recent count (default 33)")
    parser.add_argument("--burst-pct", type=float, default=70.0,
                        help="downshift at or above this usage percent (default 70)")
    parser.add_argument("--llm-cmd", default=os.environ.get("FORECAST_LLM_CMD", DEFAULT_LLM_CMD),
                        help="command that reads a prompt on stdin and prints the answer "
                             f"(default: $FORECAST_LLM_CMD or '{DEFAULT_LLM_CMD}')")
    parser.add_argument("--inline-guide", action="store_true",
                        help="prepend guide/CLAUDE.md to the prompt (for models that do not read CLAUDE.md)")
    args = parser.parse_args(argv)
    if not _token():
        parser.error("set METACULUS_TOKEN in your environment first")
    for name, value in (("--claude-5h-pct", args.claude_5h_pct), ("--burst-pct", args.burst_pct)):
        if value is not None and not 0 <= value <= 100:
            parser.error(f"{name} must be between 0 and 100")
    if args.recent_forecasts < 0 or args.burst_threshold < 0:
        parser.error("--recent-forecasts and --burst-threshold must be nonnegative")
    tournaments = [int(tournament) if tournament.isdigit() else tournament for tournament in args.tournament]
    run_tournaments(tournaments, submit=args.submit, samples=args.samples, limit=args.limit, llm_cmd=args.llm_cmd,
                    inline_guide=args.inline_guide, recent_forecasts=args.recent_forecasts,
                    claude_5h_pct=args.claude_5h_pct, burst_threshold=args.burst_threshold, burst_pct=args.burst_pct)


if __name__ == "__main__":
    sys.exit(main())
