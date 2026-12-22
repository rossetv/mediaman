"""Tidy up after an import: the client's history entry, the job's folder, and stray temp files.

The incoming folder sits inside a library root, so a delete that strays by one folder loses
media. A job folder is removed only when it lies strictly inside its category's output
folder, and that folder must itself be ``<library>/.mediaman-incoming/<category>``: a
category mapped onto the library proper, or a path that climbs out, is refused before
anything is touched. Symlinks are never followed out of the incoming folder.

A failed job stays in the client's own folder for unfinished downloads, which mediaman need
not be able to reach: the client is asked to delete that one, with its history entry.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    DownloadNoMatchError,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.transfer import TEMP_PREFIX
from mediaman.platform.storage.mounts import same_mount

#: The hidden folder in a library root that holds each category's downloads.
INCOMING = ".mediaman-incoming"
#: The youngest temp file a sweep may take. A copy writes its temp file as it goes, but the
#: sync that follows can run for a long time on a large file without touching it, so a
#: younger file may still be in use.
MIN_TEMP_AGE = 6 * 3600.0

# tempfile.mkstemp's name: the prefix, then eight characters from this set.
_TEMP_NAME = re.compile(re.escape(TEMP_PREFIX) + r"[a-z0-9_]{8}")

logger = logging.getLogger(__name__)


class Outcome(StrEnum):
    REMOVED = "removed"
    #: Nothing was there to remove.
    ALREADY_GONE = "already_gone"
    #: The caller's condition was not met, so nothing was tried.
    KEPT = "kept"
    #: A guard said no; nothing was touched.
    REFUSED = "refused"
    #: The removal was tried and went wrong, perhaps part way.
    FAILED = "failed"


@dataclass(frozen=True)
class Cleaned:
    outcome: Outcome
    detail: str = ""


def remove_history(client: DownloadClient, job: DownloadJob, *, recorded: bool) -> Cleaned:
    """Remove *job* from the client, only once its import is *recorded*: until then the
    history entry is the only trace of where the files are."""
    if not recorded:
        return Cleaned(Outcome.KEPT, "the import is not recorded")
    try:
        client.remove(job)
    except DownloadNoMatchError:
        return Cleaned(Outcome.ALREADY_GONE)
    except DownloadClientError as exc:
        return Cleaned(Outcome.FAILED, str(exc))
    return Cleaned(Outcome.REMOVED)


def remove_job(
    client: DownloadClient, job: DownloadJob, *, category_root: str | None, mapper: PathMapper
) -> Cleaned:
    """Remove a job nobody wants any more from the client, with its folder: a finished job's
    folder first, by remove_job_folder's guards, and its history entry only once the folder
    is gone, since the entry says where the folder was. A folder the client deletes with the
    entry (see _client_deletes) is left to it. *category_root* is the category's DestDir,
    None when the client did not give one."""
    try:
        by_client = _client_deletes(client, job)
    except DownloadClientError as exc:
        return Cleaned(Outcome.FAILED, str(exc))
    if job.in_history and job.output_path is not None and not by_client:
        if category_root is None:
            return Cleaned(Outcome.REFUSED, f"the client gives no folder for {job.category}")
        folder = remove_job_folder(job.output_path, category_root=category_root, mapper=mapper)
        if folder.outcome not in (Outcome.REMOVED, Outcome.ALREADY_GONE):
            return folder
    return remove_history(client, job, recorded=True)


def _client_deletes(client: DownloadClient, job: DownloadJob) -> bool:
    """Whether the client deletes the job's folder with its history entry, and the folder is
    surely the job's own: ``<InterDir>/<name>.#<job id>``, as NZBGet names one no other job
    shares. A folder anywhere else could be a category mapped onto the library."""
    if not job.removal_deletes_files or not job.output_path:
        return False
    folder = PurePosixPath(job.output_path)
    inter = client.inter_dir()
    return (
        bool(inter)
        and folder.parent == PurePosixPath(inter)
        and folder.name.endswith(f".#{job.client_id}")
        and folder.name != f"..#{job.client_id}"
    )


def remove_jobs(
    client: DownloadClient, tracking_ids: Iterable[str], *, mapper: PathMapper
) -> dict[str, Cleaned]:
    """Remove the client's jobs with these tracking ids, each by remove_job. A job the
    client does not list is not there to remove; a client that does not answer fails
    them all."""
    wanted = set(tracking_ids)
    if not wanted:
        return {}
    try:
        # The queue first: a job that finishes between the two reads is then in the history.
        jobs = client.queue() + client.history()
        roots = {c.name: c.dest_dir for c in client.categories()}
    except DownloadClientError as exc:
        return dict.fromkeys(wanted, Cleaned(Outcome.FAILED, str(exc)))
    found = {j.tracking_id: j for j in jobs if j.tracking_id in wanted}
    done = {}
    for tracking in wanted:
        job = found.get(tracking)
        if job is None:
            done[tracking] = Cleaned(Outcome.ALREADY_GONE)
        else:
            done[tracking] = remove_job(
                client, job, category_root=roots.get(job.category), mapper=mapper
            )
    return done


def remove_job_folder(path: str, *, category_root: str, mapper: PathMapper) -> Cleaned:
    """Remove the job folder at *path*, with everything in it.

    *path* and *category_root* (the category's DestDir) are both as the client sees them,
    and are mapped here. The folder is removed only when it lies strictly inside the
    category root, which must be ``<library>/.mediaman-incoming/<category>`` once resolved.
    A symlink at *path* is refused, and so is anything that is not a folder; a symlink on
    the way down counts where it leads, so one that leads out of the root is refused too.
    """
    try:
        local = mapper.map(path)
        root = mapper.map(category_root)
    except ValueError as exc:
        return Cleaned(Outcome.REFUSED, str(exc))
    target, root_path = Path(local), Path(root)
    if not (target.is_absolute() and root_path.is_absolute()):
        return Cleaned(Outcome.REFUSED, "a path is not absolute")
    # A last part of ".." would be taken relative to the folder above it.
    if ".." in target.parts:
        return Cleaned(Outcome.REFUSED, "the path has '..' parts")
    real_root = Path(os.path.realpath(root_path))
    if not _incoming_shape(real_root):
        return Cleaned(Outcome.REFUSED, f"{root} is not a {INCOMING} category folder")
    # Only the parent is resolved: the target itself must not be a symlink.
    parent = Path(os.path.realpath(target.parent))
    if parent != real_root and real_root not in parent.parents:
        return Cleaned(Outcome.REFUSED, f"{local} is not inside {root}")
    return _remove_inside(real_root, parent.relative_to(real_root).parts, target.name)


def _incoming_shape(root: Path) -> bool:
    return root.parent.name == INCOMING and bool(root.name) and not root.name.startswith(".")


def _remove_inside(root: Path, between: tuple[str, ...], name: str) -> Cleaned:
    """Walk down from *root* through *between* without following a symlink, and remove the
    folder *name* there, relative to that folder's descriptor so nothing can be swapped
    under the walk."""
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        # A missing category folder is an unmounted disk or a path left unmapped, not a
        # job already cleaned up.
        return Cleaned(Outcome.FAILED, str(exc))
    try:
        device = os.fstat(fd).st_dev
        for part in between:
            try:
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return Cleaned(Outcome.ALREADY_GONE)
            except OSError as exc:
                return Cleaned(Outcome.REFUSED, f"cannot open {part} without a symlink: {exc}")
            os.close(fd)
            fd = below
        try:
            info = os.lstat(name, dir_fd=fd)
        except FileNotFoundError:
            return Cleaned(Outcome.ALREADY_GONE)
        if not stat.S_ISDIR(info.st_mode):
            return Cleaned(Outcome.REFUSED, f"{name} is a symlink or not a folder")
        if info.st_dev != device or not same_mount(os.path.join(root, *between, name), str(root)):
            return Cleaned(Outcome.REFUSED, f"{name} is on another disk")
        shutil.rmtree(name, dir_fd=fd)
    except OSError as exc:
        logger.warning("could not remove the job folder %s: %s", name, exc)
        return Cleaned(Outcome.FAILED, str(exc))
    finally:
        os.close(fd)
    return Cleaned(Outcome.REMOVED)


def sweep_temp(folder: str, now: float, older_than: float) -> list[str]:
    """Remove the temp files a crashed copy left in *folder*, and return their names.

    Only plain files named as a copy names them, and last written more than *older_than*
    seconds before *now* (a time stamp), are removed; the folder is not walked further
    down. Raises ValueError for an *older_than* under MIN_TEMP_AGE, since a copy still
    syncing can leave its file untouched for that long.
    """
    if older_than < MIN_TEMP_AGE:
        raise ValueError(f"older_than must be at least {MIN_TEMP_AGE} seconds")
    removed: list[str] = []
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with os.scandir(fd) as entries:
            names = [entry.name for entry in entries if _TEMP_NAME.fullmatch(entry.name)]
        for name in names:
            with contextlib.suppress(FileNotFoundError):
                info = os.lstat(name, dir_fd=fd)
                if not stat.S_ISREG(info.st_mode) or now - info.st_mtime <= older_than:
                    continue
                os.unlink(name, dir_fd=fd)
                removed.append(name)
    finally:
        os.close(fd)
    return removed
