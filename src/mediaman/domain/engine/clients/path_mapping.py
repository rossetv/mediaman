"""Translate a path as a download client sees it into one this machine can open."""

from __future__ import annotations

import re
from collections.abc import Iterable

_WINDOWS = re.compile(r"^[A-Za-z]:|\\")


def _is_windows(path: str) -> bool:
    return bool(_WINDOWS.search(path))


def _segments(path: str) -> list[str]:
    return [s for s in re.split(r"[\\/]+", path) if s]


class PathMapper:
    """Maps remote path prefixes to local ones. Pure: no filesystem access.

    A prefix matches whole path segments only, so ``/data/tv`` never matches
    ``/data/tv2``. Windows-style remote paths (a drive letter or backslashes)
    match case-insensitively. The longest matching prefix wins; a path that
    matches none comes back unchanged.
    """

    def __init__(self, mappings: Iterable[tuple[str, str]]) -> None:
        self._rules = sorted(
            ((_segments(remote), _is_windows(remote), local) for remote, local in mappings),
            key=lambda rule: len(rule[0]),
            reverse=True,
        )

    def map(self, remote_path: str) -> str:
        parts = _segments(remote_path)
        for prefix, windows, local in self._rules:
            head = parts[: len(prefix)]
            if windows:
                same = [p.lower() for p in head] == [p.lower() for p in prefix]
            else:
                same = head == prefix
            if not same:
                continue
            rest = parts[len(prefix) :]
            if not rest:
                return local
            sep = "\\" if _is_windows(local) else "/"
            return local.rstrip("\\/") + sep + sep.join(rest)
        return remote_path
