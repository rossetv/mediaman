"""Reading a request's Accept-Encoding."""

from __future__ import annotations


def takes_gzip(accept_encoding: str) -> bool:
    """Whether *accept_encoding* takes gzip: named, and not weighted ``q=0``."""
    for part in accept_encoding.split(","):
        coding, *params = (p.strip() for p in part.split(";"))
        if coding.lower() != "gzip":
            continue
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    return float(value) > 0
                except ValueError:
                    return False
        return True
    return False
