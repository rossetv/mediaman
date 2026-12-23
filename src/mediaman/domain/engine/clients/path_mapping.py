"""Translate a path as a download client sees it into one this machine can open."""

from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Iterable, Sequence

_WINDOWS = re.compile(r"^(?:[A-Za-z]:|\\)")


def _is_windows(path: str) -> bool:
    return bool(_WINDOWS.search(path))


def _segments(path: str, windows: bool) -> list[str]:
    # A backslash separates segments only in a Windows-style path; in a POSIX one it is
    # part of a name.
    return [s for s in re.split(r"[\\/]+" if windows else r"/+", path) if s]


#: Folders that hold far more than downloads, so one name for them would cover too much.
_BROAD = (["home"], ["media"], ["mnt"], ["mnt", "user"], ["srv"], ["volumes"])


def shared_folder(paths: Sequence[str]) -> str | None:
    """The folder that holds every one of *paths*, to map as one; None when they share no more
    than a root, a drive or a folder as broad as ``/mnt``."""
    windows = _is_windows(paths[0])
    try:
        shared = (ntpath if windows else posixpath).commonpath(paths)
    except ValueError:  # another drive or network share, or a path that is not whole
        return None
    parts = _segments(shared, windows)
    broad = not windows and [part.lower() for part in parts] in _BROAD
    return shared if len(parts) > windows and not broad else None


class PathMapper:
    """Maps remote path prefixes to local ones. Pure: no filesystem access.

    A prefix matches whole path segments only, so ``/data/tv`` never matches
    ``/data/tv2``. Windows-style remote paths (a drive letter, or a leading backslash)
    match case-insensitively; only they treat a backslash as a separator. A remote
    path with ``..`` segments raises ValueError rather than map outside the local
    root. The longest matching prefix wins; a path that matches none comes back
    unchanged.
    """

    def __init__(self, mappings: Iterable[tuple[str, str]]) -> None:
        self._rules = sorted(
            (
                (_segments(remote, _is_windows(remote)), _is_windows(remote), local)
                for remote, local in mappings
            ),
            key=lambda rule: len(rule[0]),
            reverse=True,
        )

    def map(self, remote_path: str) -> str:
        if ".." in _segments(remote_path, _is_windows(remote_path)):
            raise ValueError("remote path has '..' segments")
        for prefix, windows, local in self._rules:
            parts = _segments(remote_path, windows)
            if ".." in parts:  # this rule may split on a separator the path's own style does not
                raise ValueError("remote path has '..' segments")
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
