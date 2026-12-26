"""Sample count used by the live tournament daemon.

`bot.decide` is the portable CLI. It can return 3 samples. This function is the
daemon rule read from the running code on 2026-12-25: the base count is capped
at 2, and it drops to 1 when the combined queue is above the threshold or
Claude's five-hour window is at or above the limit. There is no 3-sample case.

The daemon can override the threshold and the usage limit. The defaults here
are 33 and 70, which is what the code uses when those settings are unset.
Counting the queue and reading the five-hour gauge stay in the private process.
"""

THRESHOLD, PCT = 33, 70.0


def decide(configured, queued, pct, *, recent_forecasts=0, limit=None, pct_at=None):
    """Choose samples using the current queue, recent forecasts and Claude usage."""
    combined = None if queued is None else queued + recent_forecasts
    configured = min(configured, 2)
    limit = THRESHOLD if limit is None else limit
    pct_at = PCT if pct_at is None else pct_at
    reasons = []
    if combined is not None and combined > limit:
        reasons.append(f"{recent_forecasts} forecast in 5h + {queued} queued > {limit}")
    if pct is not None and pct >= pct_at:
        reasons.append(f"Claude 5h at {pct:g}% >= {pct_at:g}%")
    burst = bool(reasons) and configured > 1
    return {"samples_used": 1 if burst else configured, "burst_downshift": burst,
            "reason": "; ".join(reasons) if burst else ""}
