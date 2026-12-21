"""Check an NZBGet setup in plain words, before the engine relies on it.

Nothing here appends a download, and every probe file it makes is removed again.
"""

from __future__ import annotations

import contextlib
import errno
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from .base import DownloadClientError, DownloadJob, JobStatus
from .nzbget import NzbgetClient
from .path_mapping import PathMapper

#: No NZBGet job has this id, so deleting it from the history removes nothing.
_NO_SUCH_JOB = DownloadJob(
    client_id=str(2**31 - 1),
    tracking_id=None,
    name="",
    status=JobStatus.COMPLETED,
    category="",
    total_bytes=0,
    remaining_bytes=0,
    in_history=True,
)

#: The start of the error NZBGet's client raises when the call was allowed but matched
#: no job; any other failure of that call means the login may not delete history.
_ALLOWED_BUT_NO_MATCH = "NZBGet did not run"

_PROBE_PREFIX = ".mediaman-check-"


class Level(StrEnum):
    OK = "ok"
    PROBLEM = "problem"
    #: Works, but imports will be copied instead of renamed.
    SLOWER = "slower"


@dataclass(frozen=True)
class CheckResult:
    level: Level
    text: str


def check_nzbget(
    client: NzbgetClient,
    categories: Mapping[str, str],
    mappings: Iterable[tuple[str, str]],
) -> list[CheckResult]:
    """Check *client* against what mediaman needs of it.

    *categories* maps each category mediaman uses to the root folder, as mediaman sees it,
    that its finished downloads are imported into. *mappings* are the (remote, local)
    path prefixes that turn a path NZBGet reports into one mediaman can open.
    """
    results = _check_login(client)
    try:
        found = {c.name: c.dest_dir for c in client.categories()}
    except DownloadClientError as exc:
        results.append(_problem(f"Could not read NZBGet's categories: {exc}"))
        found = None
    results.append(_check_history_kept(client))
    if found is None:
        return results

    mapper = PathMapper(mappings)
    for category, root in categories.items():
        if category not in found:
            results.append(
                _problem(
                    f"NZBGet has no category '{category}'. Add it in NZBGet under "
                    "Settings, Categories."
                )
            )
            continue
        results.append(_Category(category, found[category], root, mapper).check())
    return results


def _problem(text: str) -> CheckResult:
    return CheckResult(Level.PROBLEM, text)


def _check_login(client: NzbgetClient) -> list[CheckResult]:
    """Test each right with a call that changes nothing.

    Every NZBGet login that gets in may append, and the add-only login may do nothing
    else, so append is proven by any call being let through. Reading the history and
    deleting from it are probed directly; the delete asks for a job that does not exist.
    """
    version_error: DownloadClientError | None = None
    try:
        client.version()
    except DownloadClientError as exc:
        version_error = exc

    read_ok = True
    try:
        client.history()
    except DownloadClientError:
        read_ok = False

    delete_ok = True
    try:
        client.remove(_NO_SUCH_JOB)
    except DownloadClientError as exc:
        delete_ok = str(exc).startswith(_ALLOWED_BUT_NO_MATCH)

    if version_error and not (read_ok or delete_ok):
        return [
            _problem(
                "mediaman could not use NZBGet with this login. Check the address, the user "
                f"name and the password, and use a login that is not add-only: {version_error}"
            )
        ]
    results = [CheckResult(Level.OK, "The NZBGet login can add downloads.")]
    for allowed, right, text in (
        (read_ok, "read the history", "mediaman needs this to see what finished"),
        (delete_ok, "delete from the history", "mediaman needs this to clear finished jobs"),
    ):
        if allowed:
            results.append(CheckResult(Level.OK, f"The NZBGet login can {right}."))
        else:
            results.append(
                _problem(
                    f"The NZBGet login cannot {right}; {text}. Use the full or the restricted "
                    "login, not the add-only one."
                )
            )
    return results


def _check_history_kept(client: NzbgetClient) -> CheckResult:
    try:
        days = client.keep_history_days()
    except DownloadClientError as exc:
        return _problem(f"Could not read NZBGet's history setting: {exc}")
    if days > 0:
        return CheckResult(Level.OK, f"NZBGet keeps its history for {days} days.")
    return _problem(
        "NZBGet's KeepHistory is 0, so finished downloads vanish before mediaman can import "
        "them. Set it above 0 in NZBGet under Settings, Incoming NZBs."
    )


class _Category:
    """Can a finished download be renamed from the category's folder into its root?"""

    def __init__(self, name: str, remote_dest: str, root: str, mapper: PathMapper) -> None:
        self._name = name
        self._remote = remote_dest
        self._root = root
        self._mapper = mapper

    def check(self) -> CheckResult:
        label = f"Category '{self._name}'"
        if not self._remote.strip():
            return _problem(f"{label} has no output folder in NZBGet.")
        try:
            dest = self._mapper.map(self._remote)
        except ValueError as exc:
            return _problem(f"{label}: NZBGet's folder {self._remote} is not usable: {exc}.")
        for what, folder in (("its output folder", dest), ("its library folder", self._root)):
            if not os.path.isdir(folder):
                return _problem(
                    f"{label}: {what} {folder} does not exist for mediaman. Check the folder "
                    "mounts and the remote path mappings."
                )
        try:
            renamed = self._probe_rename(dest)
        except OSError as exc:
            return _problem(
                f"{label}: mediaman cannot write in {dest} and {self._root} "
                f"({exc.strerror or exc}). Check the folder permissions."
            )
        if renamed:
            return CheckResult(
                Level.OK, f"{label}: finished downloads are moved into {self._root} by rename."
            )
        return CheckResult(
            Level.SLOWER,
            f"{label}: {dest} is on a different disk from {self._root}, so imports will be "
            "copied, which is slower.",
        )

    def _probe_rename(self, dest: str) -> bool:
        """Rename a tiny file from *dest* into a hidden folder in the root. False when the
        rename crosses disks; OSError when a folder cannot be written. Cleans up either way."""
        probe = folder = None
        try:
            fd, probe = tempfile.mkstemp(prefix=_PROBE_PREFIX, dir=dest)
            with os.fdopen(fd, "wb") as handle:
                handle.write(b"mediaman")
            folder = tempfile.mkdtemp(prefix=_PROBE_PREFIX, dir=self._root)
            target = os.path.join(folder, os.path.basename(probe))
            try:
                os.rename(probe, target)
            except OSError as exc:
                if exc.errno == errno.EXDEV:
                    return False
                raise
            probe = target
            return True
        finally:
            with contextlib.suppress(OSError):
                if probe:
                    os.unlink(probe)
            with contextlib.suppress(OSError):
                if folder:
                    os.rmdir(folder)
