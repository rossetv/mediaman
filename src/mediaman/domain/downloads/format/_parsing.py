"""Text helpers for the downloads page."""

from __future__ import annotations


def format_relative_time(ts: float, now: float) -> str:
    """Render a relative time like "12m ago"; "" when *ts* is non-positive (unknown).

    Same shape as the JS helper so server-rendered and poll-updated labels do not
    jitter.
    """
    if ts <= 0:
        return ""
    delta = int(now - ts)
    if delta < 0:
        delta = 0
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"
