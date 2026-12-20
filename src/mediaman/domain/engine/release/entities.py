"""Decode the HTML entities an indexer leaves in a release title."""

from __future__ import annotations

import html

_MAX_PASSES = 3


def unescape_entities(name: str) -> str:
    """``name`` with HTML entities decoded, again while it changes, at most three times.

    Indexers sometimes encode twice, so ``&amp;amp;`` has to come out as ``&``.
    """
    for _ in range(_MAX_PASSES):
        decoded = html.unescape(name)
        if decoded == name:
            break
        name = decoded
    return name
