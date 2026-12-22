"""Check an NZBGet setup in plain words, before the engine relies on it.

Nothing here appends a download, and every probe file it makes is removed again.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .base import (
    DownloadClientError,
    DownloadJob,
    DownloadNoAnswerError,
    DownloadNoMatchError,
    JobStatus,
)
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

logger = logging.getLogger(__name__)

_PROBE_PREFIX = ".mediaman-check-"
#: What tempfile makes of the prefix: eight random characters.
_PROBE_NAME = re.compile(r"\.mediaman-check-[A-Za-z0-9_]{8}")
#: A probe older than this was left by a run that was killed.
_STALE_SECONDS = 300


class Level(StrEnum):
    OK = "ok"
    PROBLEM = "problem"
    #: Works, but imports will be copied instead of renamed.
    SLOWER = "slower"
    #: Works, but may lose files.
    CARE = "care"


@dataclass(frozen=True)
class CheckResult:
    level: Level
    text: str
    #: The category the line is about, where it is one that works.
    category: str = ""


def check_nzbget(
    client: NzbgetClient,
    categories: Mapping[str, str | Sequence[str]],
    mappings: Iterable[tuple[str, str]],
) -> list[CheckResult]:
    """Check *client* against what mediaman needs of it.

    *categories* maps each category mediaman uses to the root folder, or the folders, as
    mediaman sees them, that its finished downloads are imported into; each is checked. *mappings* are the (remote, local)
    path prefixes that turn a path NZBGet reports into one mediaman can open.
    """
    results, reachable = _check_login(client)
    if not reachable:
        return results
    try:
        settings = client.settings()
    except DownloadClientError as exc:
        logger.info("could not read the settings of NZBGet: %s", exc)
        results.append(_problem("Could not read NZBGet's settings, its categories among them."))
        return results
    found = {c.name: c.dest_dir for c in settings.categories}
    results.append(_check_history_kept(settings.history_days))
    if settings.renames:
        results.append(
            CheckResult(
                Level.CARE,
                "NZBGet gives files with scrambled names the name of the download, so the "
                "episodes of a season pack replace each other. Set RenameAfterUnpack to no in "
                "NZBGet under Settings, Download queue.",
            )
        )

    mapper = PathMapper(mappings)
    wanted = {c: [r] if isinstance(r, str) else list(r) for c, r in categories.items()}
    roots = [r for rs in wanted.values() for r in rs]
    for category, folders in wanted.items():
        if category not in found:
            results.append(
                _problem(
                    f"NZBGet has no category '{category}'. Add it in NZBGet under "
                    "Settings, Categories."
                )
            )
            continue
        results += [
            _Category(category, found[category], root, roots, mapper).check() for root in folders
        ]
    return results


def _problem(text: str) -> CheckResult:
    return CheckResult(Level.PROBLEM, text)


def _check_login(client: NzbgetClient) -> tuple[list[CheckResult], bool]:
    """Test each right with a call that changes nothing; False when nothing got through,
    so there is no use asking for more.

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

    delete_ok: bool | None = True
    delete_error: DownloadClientError | None = None
    try:
        client.remove(_NO_SUCH_JOB)
    except DownloadNoMatchError:
        pass  # allowed, and nothing matched
    except DownloadNoAnswerError as exc:
        delete_ok, delete_error = None, exc
    except DownloadClientError:
        delete_ok = False

    if version_error and not (read_ok or delete_ok):
        logger.info("could not use NZBGet: %s", version_error)
        return [
            _problem(
                "mediaman could not reach NZBGet with this address and login. Check the "
                "address, the user name and the password, and use a login that is not add-only."
            )
        ], False
    results = [CheckResult(Level.OK, "The NZBGet login can add downloads.")]
    for allowed, right, text in (
        (read_ok, "read the history", "mediaman needs this to see what finished"),
        (delete_ok, "delete from the history", "mediaman needs this to clear finished jobs"),
    ):
        if allowed is None:
            logger.info("could not check whether the NZBGet login can %s: %s", right, delete_error)
            results.append(_problem(f"Could not check whether the NZBGet login can {right}."))
        elif allowed:
            results.append(CheckResult(Level.OK, f"The NZBGet login can {right}."))
        else:
            results.append(
                _problem(
                    f"The NZBGet login cannot {right}; {text}. Use the full or the restricted "
                    "login, not the add-only one."
                )
            )
    return results, True


def _check_history_kept(days: int) -> CheckResult:
    if days > 0:
        return CheckResult(Level.OK, f"NZBGet keeps its history for {days} days.")
    return _problem(
        "NZBGet's KeepHistory is 0, so finished downloads vanish before mediaman can import "
        "them. Set it above 0 in NZBGet under Settings, Download queue."
    )


class _Category:
    """Can a finished download be renamed from the category's folder into its root?"""

    def __init__(
        self, name: str, remote_dest: str, root: str, roots: list[str], mapper: PathMapper
    ) -> None:
        self._name = name
        self._remote = remote_dest
        self._root = root
        self._roots = roots
        self._mapper = mapper

    def check(self) -> CheckResult:
        label = f"Category '{self._name}'"
        if not self._remote.strip():
            return _problem(f"{label} has no output folder in NZBGet.")
        try:
            dest = self._mapper.map(self._remote)
        except ValueError as exc:
            return _problem(f"{label}: NZBGet's folder {self._remote} is not usable: {exc}.")
        # NZBGet makes a category's folder only when a job lands, so a fresh setup lacks it.
        if not os.path.isdir(dest) and self._inside_a_root(dest):
            try:
                os.makedirs(dest, exist_ok=True)
            except OSError as exc:
                return _problem(
                    f"{label}: mediaman cannot create its output folder {dest} "
                    f"({exc.strerror or exc}). Check the folder permissions."
                )
        for what, folder in (("its output folder", dest), ("its library folder", self._root)):
            if not os.path.isdir(folder):
                return _problem(
                    f"{label}: {what} {folder} does not exist for mediaman. Check the folder "
                    "mounts and the remote path mappings."
                )
        for folder in (dest, self._root):
            _remove_stale_probes(folder)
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
            self._name,
        )

    def _inside_a_root(self, folder: str) -> bool:
        target = os.path.normpath(folder)
        for root in self._roots:
            root = os.path.normpath(root)
            if target != root and os.path.commonpath([target, root]) == root:
                return True
        return False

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


def _remove_stale_probes(folder: str) -> None:
    """Remove probes an earlier, killed run left in *folder*: only the exact name the
    probes get, and only once old enough that no run in progress can own them."""
    cutoff = time.time() - _STALE_SECONDS
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for entry in entries:
        if not _PROBE_NAME.fullmatch(entry.name):
            continue
        try:
            if entry.is_symlink() or entry.stat(follow_symlinks=False).st_mtime > cutoff:
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            else:
                os.unlink(entry.path)
        except OSError:
            continue
