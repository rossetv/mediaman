"""Parsing and text-normalisation helpers for the downloads page."""

from __future__ import annotations

import re
import unicodedata

_MATCH_NORMALISE = re.compile(r"[^a-z0-9]+")


def normalise_for_match(title: str) -> str:
    """Canonicalise a title for fuzzy matching against NZB names: strip Unicode Cf
    characters (invisible joiners and marks that make identical-looking strings differ),
    lowercase, and collapse non-alphanumeric runs to one space.

    This stops punctuation drift such as "Married at First Sight (AU)" versus "Married
    at First Sight AU" from orphaning episodes in the download queue.
    """
    s = (title or "").lower()
    # Strip Unicode Cf (format) characters — invisible glue that can
    # silently break equality checks between titles with/without BOM,
    # zero-width joiners, or directional marks.
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    return _MATCH_NORMALISE.sub(" ", s).strip()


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
