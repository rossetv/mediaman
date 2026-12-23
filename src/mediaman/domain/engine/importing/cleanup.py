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
import functools
import logging
import os
import re
import shutil
import stat
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    DownloadNoMatchError,
    JobStatus,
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

#: Why a folder another download has files in is kept.
SHARED = "another download has the same folder"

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


class Sharer(StrEnum):
    """Who else has, or will have, files in a job's folder: the client names a finished job's
    folder after the job alone, so two jobs of one name end up in one folder."""

    NOBODY = "nobody"
    #: Another finished job: its own cleanup takes the folder along.
    FINISHED = "finished"
    #: A job still in the queue, or a grab, whose files may be in the folder now.
    OTHER = "other"


class Grabbed(NamedTuple):
    """A grab not finished yet, as far as sharer_of cares."""

    title: str
    tracking_id: str
    state: str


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


def letters(name: str) -> str:
    """*name* without what the client may change in it for a folder's name."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", name).casefold())


def sharer_of(
    job: DownloadJob,
    jobs: Collection[DownloadJob],
    grabs: Iterable[Grabbed],
    *,
    direct: Callable[[], bool],
) -> Sharer:
    """Who shares the folder of the finished *job*, among the client's *jobs* and the other
    *grabs* not finished yet. Only one whose files can be in the folder by now counts: the
    next release is often named like the one that just failed. *direct* tells whether the
    client writes into the folder while downloading (writes_direct). Letter case is ignored,
    as some disks do, and in a name what the client may have changed for the folder's, unless its
    history shows that download in another."""
    if job.output_path is None:
        return Sharer.NOBODY
    folder = _folder_key(job.output_path)
    named = letters(folder.name)
    found = Sharer.NOBODY
    for other in jobs:
        if other.client_id == job.client_id or other.status is JobStatus.DELETED:
            continue
        if other.in_history:
            if other.output_path is not None and _folder_key(other.output_path) == folder:
                return Sharer.FINISHED
        elif (
            other.category == job.category
            and letters(other.name) == named
            and _has_files(other, direct)
        ):
            found = Sharer.OTHER
    listed = {other.tracking_id for other in jobs}
    # By the folder's own name: two paths may lead to one folder, as after the client's own moved.
    elsewhere = {
        other.tracking_id
        for other in jobs
        if other.in_history
        and other.output_path is not None
        and _folder_key(other.output_path).name != folder.name
        and other.status is not JobStatus.DELETED
        and not other.duplicate
    }
    for grab in grabs:
        if grab.tracking_id == job.tracking_id:
            continue
        # A queued or downloading grab whose job is listed was judged by that job above;
        # one the client no longer lists may have finished.
        may = grab.state in ("completed", "importing", "held") or (
            grab.state in ("queued", "downloading") and grab.tracking_id not in listed
        )
        alike = letters(grab.title) == named and grab.tracking_id not in elsewhere
        if may and (alike or grab.title.casefold() == folder.name):
            found = Sharer.OTHER
    return found


def _has_files(job: DownloadJob, direct: Callable[[], bool]) -> bool:
    """Whether the queued *job* may have files in its finished folder. NZBGet writes there
    only once the download is done (unpacking, moving) unless it writes direct. The client
    reports a job that is post-processing as having nothing left, or as paused with only the
    par files left that nothing asked for."""
    begun = job.remaining_bytes < job.total_bytes
    if direct():
        return begun or job.status is JobStatus.DOWNLOADING
    return begun and (job.remaining_bytes == 0 or job.status is JobStatus.PAUSED)


def writes_direct(client: DownloadClient, job: DownloadJob, mapper: PathMapper) -> bool:
    """Whether the client may write into the finished *job*'s folder while another job of
    its name still downloads: it has no InterDir, or an ``_unpack`` folder is there, where
    NZBGet's DirectUnpack extracts as it downloads. Raises DownloadClientError."""
    if not client.inter_dir():
        return True
    if job.output_path is None:
        return False
    try:
        return (Path(mapper.map(job.output_path)) / "_unpack").is_dir()
    except ValueError:
        return False
    except OSError as exc:
        logger.warning("the folder of %s was not read: %s", job.name, exc)
        return True  # it may be: the folder is then left to the others


def _folder_key(path: str) -> PurePosixPath:
    return PurePosixPath(path.casefold())


def remove_job(
    client: DownloadClient,
    job: DownloadJob,
    *,
    category_root: str | None,
    mapper: PathMapper,
    sharer: Callable[[], Sharer],
) -> Cleaned:
    """Remove a job nobody wants any more from the client, with its folder: a finished job's
    folder first, by remove_job_folder's guards, and its history entry only once the folder
    is gone, since the entry says where the folder was. A folder the client deletes with the
    entry (see _client_deletes) is left to it. *category_root* is the category's DestDir,
    None when the client did not give one.

    *sharer* tells who else has files in the folder, asked only when that matters. One that
    is shared stays: with another finished job only this job's entry goes, so that the last
    of them takes the folder; otherwise the entry stays too."""
    try:
        by_client = _client_deletes(client, job)
        shared = (
            sharer()
            if job.in_history and job.output_path is not None and not by_client
            else Sharer.NOBODY
        )
    except DownloadClientError as exc:
        return Cleaned(Outcome.FAILED, str(exc))
    if shared is Sharer.FINISHED and not job.removal_deletes_files:
        return remove_history(client, job, recorded=True)
    if shared is not Sharer.NOBODY:
        return Cleaned(Outcome.KEPT, SHARED)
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
    client: DownloadClient,
    tracking_ids: Iterable[str],
    *,
    mapper: PathMapper,
    titles: Collection[Grabbed] = (),
) -> dict[str, Cleaned]:
    """Remove the client's jobs with these tracking ids, each by remove_job. A job the
    client does not list is not there to remove; a client that does not answer fails
    them all. *titles* are the other grabs not finished yet (sharer_of)."""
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
                client,
                job,
                category_root=roots.get(job.category),
                mapper=mapper,
                sharer=functools.partial(
                    sharer_of,
                    job,
                    jobs,
                    titles,
                    direct=functools.partial(writes_direct, client, job, mapper),
                ),
            )
            if done[tracking].outcome is Outcome.REMOVED:
                jobs.remove(job)
    return done


def remove_job_file(path: str, *, category_root: str, mapper: PathMapper) -> Cleaned:
    """Remove the one file at *path* from its job's folder, by remove_job_folder's guards."""
    return _remove(path, category_root=category_root, mapper=mapper, folder=False)


def remove_job_folder(path: str, *, category_root: str, mapper: PathMapper) -> Cleaned:
    """Remove the job folder at *path*, with everything in it.

    *path* and *category_root* (the category's DestDir) are both as the client sees them,
    and are mapped here. The folder is removed only when it lies strictly inside the
    category root, which must be ``<library>/.mediaman-incoming/<category>`` once resolved.
    A symlink at *path* is refused, and so is anything that is not a folder; a symlink on
    the way down counts where it leads, so one that leads out of the root is refused too.
    """
    return _remove(path, category_root=category_root, mapper=mapper, folder=True)


def _remove(path: str, *, category_root: str, mapper: PathMapper, folder: bool) -> Cleaned:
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
    between = parent.relative_to(real_root).parts
    return _remove_inside(real_root, between, target.name, folder=folder)


def _incoming_shape(root: Path) -> bool:
    return root.parent.name == INCOMING and bool(root.name) and not root.name.startswith(".")


def _remove_inside(root: Path, between: tuple[str, ...], name: str, *, folder: bool) -> Cleaned:
    """Walk down from *root* through *between* without following a symlink, and remove the
    *folder* or plain file *name* there, relative to that folder's descriptor so nothing can be swapped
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
        if not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode):
            wanted = "folder" if folder else "file"
            return Cleaned(Outcome.REFUSED, f"{name} is a symlink or not a {wanted}")
        if info.st_dev != device or not same_mount(os.path.join(root, *between, name), str(root)):
            return Cleaned(Outcome.REFUSED, f"{name} is on another disk")
        if folder:
            shutil.rmtree(name, dir_fd=fd)
        else:
            os.unlink(name, dir_fd=fd)
    except OSError as exc:
        logger.warning("could not remove %s: %s", name, exc)
        return Cleaned(Outcome.FAILED, str(exc))
    finally:
        os.close(fd)
    return Cleaned(Outcome.REMOVED)


def sweep_temp(
    folder: str,
    now: float,
    older_than: float | None,
    note: Callable[[str, int], object] | None = None,
) -> list[str]:
    """Remove the temp files a crashed copy left in *folder*, and return their names.

    Only plain files named as a copy names them, and last written more than *older_than*
    seconds before *now* (a time stamp), are removed, or whatever their age where it is None,
    which is only for before any copy can run; the folder is not walked further down. *note* is
    told each and its size just before it goes. Raises
    ValueError for an *older_than* under MIN_TEMP_AGE, since a copy still syncing can leave
    its file untouched for that long.
    """
    if older_than is not None and older_than < MIN_TEMP_AGE:
        raise ValueError(f"older_than must be at least {MIN_TEMP_AGE} seconds")
    removed: list[str] = []
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with os.scandir(fd) as entries:
            names = [entry.name for entry in entries if _TEMP_NAME.fullmatch(entry.name)]
        for name in names:
            with contextlib.suppress(FileNotFoundError):
                info = os.lstat(name, dir_fd=fd)
                young = older_than is not None and now - info.st_mtime <= older_than
                if not stat.S_ISREG(info.st_mode) or young:
                    continue
                if note is not None:
                    note(os.path.join(folder, name), info.st_size)
                os.unlink(name, dir_fd=fd)
                removed.append(name)
    finally:
        os.close(fd)
    return removed
