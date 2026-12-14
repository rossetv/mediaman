"""Reading a request's Accept-Encoding."""

from __future__ import annotations


def _weights(accept_encoding: str) -> dict[str, float]:
    """Each coding *accept_encoding* names, by its ``q`` weight (1 when unweighted, 0 when unreadable)."""
    weights: dict[str, float] = {}
    for part in accept_encoding.split(","):
        coding, *params = (p.strip() for p in part.split(";"))
        if not coding:
            continue
        weight = 1.0
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        weights.setdefault(coding.lower(), weight)
    return weights


def takes_gzip(accept_encoding: str) -> bool:
    """Whether *accept_encoding* takes gzip: named, and not weighted ``q=0``."""
    return _weights(accept_encoding).get("gzip", 0.0) > 0


def best_coding(accept_encoding: str, offered: tuple[str, ...] = ("br", "gzip")) -> str | None:
    """The coding of *offered* that *accept_encoding* weighs highest, the earlier on a tie; None for none."""
    weights = _weights(accept_encoding)
    best, best_weight = None, 0.0
    for coding in offered:
        weight = weights.get(coding, 0.0)
        if weight > best_weight:
            best, best_weight = coding, weight
    return best
