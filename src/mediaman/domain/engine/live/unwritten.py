"""How many bytes each running download has still to write on its library's disk.

The download client's folder for a category is normally inside the library: there the client
itself fills the disk, unpacking or moving a finished download into that folder, and the import
is a rename. Where that folder is on another mount the import copies, and only the copy fills
the library's disk.

Every figure is worked out from the database and the files when it is asked for, and none is
kept. The order of the reads matters: whatever is written, moved or recorded meanwhile may make
a figure too small, never too big, since titles are evicted by it. Read free space first.
"""

from __future__ import annotations

import contextlib
import os
import posixpath
import sqlite3
import stat
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path

from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.importing.run import _old_file_at, is_not_placed
from mediaman.domain.engine.importing.transfer import TEMP_PREFIX
from mediaman.domain.engine.importing.watcher import _PAST_TRANSFER, MISSING
from mediaman.domain.engine.live.reads import _ACTIVE, _ACTIVE_MARKS
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.platform.storage.mounts import same_mount

# What st_blocks counts in, whatever the filesystem's own block size is.
_BLOCK = 512

# A grab and the latest step of each of its files.
_Look = tuple[sqlite3.Row, list[sqlite3.Row]]


def still_to_write(
    conn: sqlite3.Connection,
    jobs: Mapping[str, DownloadJob],
    categories: Callable[[], Sequence[ClientCategory] | None],
    mapper: PathMapper,
) -> dict[str, int | None]:
    """By tracking id, the bytes each active download has still to write; None where that
    cannot be told. One that moved on while it was looked at is left out.

    *jobs* are the client's by tracking id, and *categories* its folders, None when it does
    not answer; it is asked only when a download not yet being imported needs it."""
    looks = _looks(conn)
    folders: Sequence[ClientCategory] | None = None
    if any(
        not steps and not is_not_placed(grab["state"], grab["last_error"])
        for grab, steps in looks.values()
    ):
        folders = categories()
    reads: DiskReads[int] = DiskReads(1)
    parts_counted: set[str] = set()
    left: dict[str, int | None] = {}
    for ref, (grab, steps) in looks.items():
        if is_not_placed(grab["state"], grab["last_error"]):
            left[ref] = 0  # all of it is here, and nothing imports it by itself
            continue
        measure = (
            partial(_import_left, grab, steps, parts_counted)
            if steps
            else partial(_download_left, grab, jobs.get(ref), folders, mapper)
        )
        left[ref] = reads.read(ref, lambda _ref, measure=measure: measure())  # type: ignore[misc]
    now = _looks(conn)
    return {ref: bytes_ for ref, bytes_ in left.items() if now.get(ref) == looks[ref]}


def _looks(conn: sqlite3.Connection) -> dict[str, _Look]:
    grabs = conn.execute(
        "SELECT g.id, g.tracking_id, g.kind, g.state, g.release_title, g.size_bytes, g.last_error,"
        " r.path AS root FROM engine_grabs g"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_series t ON g.kind = 'tv' AND t.id = g.title_id"
        " JOIN engine_root_folders r ON r.id = COALESCE(m.root_folder_id, t.root_folder_id)"
        f" WHERE g.state IN ({_ACTIVE_MARKS}) ORDER BY g.id",
        _ACTIVE,
    ).fetchall()
    steps: dict[int, dict[str, sqlite3.Row]] = defaultdict(dict)
    for step in conn.execute(
        "SELECT s.grab_id, s.source_path, s.target_path, s.temp_path, s.step"
        " FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
        f" WHERE s.target_path IS NOT NULL AND g.state IN ({_ACTIVE_MARKS}) ORDER BY s.id",
        _ACTIVE,
    ):
        steps[step["grab_id"]][step["source_path"]] = step
    return {g["tracking_id"]: (g, list(steps[g["id"]].values())) for g in grabs}


# --- while the client has it -----------------------------------------------------


def _download_left(
    grab: sqlite3.Row,
    job: DownloadJob | None,
    categories: Sequence[ClientCategory] | None,
    mapper: PathMapper,
) -> int:
    """What a download no import has planned yet has to write: its size, less what is in its
    folder where that is on the library's mount. Raises OSError when it cannot be told."""
    size = int(grab["size_bytes"] or 0)
    if categories is None:
        raise OSError("the download client does not answer")
    # One the client does not list, as before it is read again, may be in any of them.
    try:
        dests = {
            mapper.map(c.dest_dir)
            for c in categories
            if c.dest_dir.strip() and (job is None or c.name == job.category)
        }
    except ValueError as exc:
        raise OSError(f"the download client's folder is unusable: {exc}") from None
    seen = [dest for dest in sorted(dests) if _in_sight(dest)]
    if not seen:
        raise FileNotFoundError("the download client's folder is not in sight")
    inside = [dest for dest in seen if same_mount(_nearest(dest), grab["root"])]
    if not inside:
        return size
    if grab["state"] in ("completed", "importing"):
        return 0
    name = job.name if job else str(grab["release_title"] or "")
    if not name or name in (".", "..") or "/" in name:
        raise OSError("the download has no folder name")
    written = _written_in(posixpath.join(dest, name) for dest in inside)
    if written is None:
        if job is None and grab["state"] == "downloading":
            raise FileNotFoundError("neither the client nor its folder shows the download")
        return size
    if written and grab["state"] == "held" and grab["last_error"] != MISSING:
        # Held once the client was done with it: what is there is all there is.
        return 0
    return max(size - written, 0)


def _in_sight(dest: str) -> bool:
    """Whether the category folder *dest* is there, or will be made in a library that is."""
    if os.path.isdir(dest):
        return True
    parts = Path(dest).parts
    return INCOMING in parts and Path(*parts[: parts.index(INCOMING)]).is_dir()


def _nearest(folder: str) -> str:
    """*folder*, or the closest one above it that exists."""
    while not os.path.lexists(folder) and folder != posixpath.dirname(folder):
        folder = posixpath.dirname(folder)
    return folder


def _written_in(folders: Iterable[str]) -> int | None:
    """The bytes on disk in *folders*; None when none of them is there."""
    found = None
    for folder in folders:
        with contextlib.suppress(FileNotFoundError):
            found = (found or 0) + _allocated(folder)
    return found


def _allocated(folder: str) -> int:
    """The bytes the files in *folder* take up on disk, which for one being written is less
    than its size. The folders in it are read before its own files: a file the client moves up
    out of ``_unpack`` meanwhile is then counted twice, never missed."""
    with os.scandir(folder) as entries:
        below = [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
    total = 0
    for path in below:
        with contextlib.suppress(FileNotFoundError):
            total += _allocated(path)
    return total + _blocks(folder)


def _blocks(folder: str, prefix: str = "") -> int:
    """The bytes the files right in *folder* named from *prefix* on take up on disk."""
    total = 0
    with os.scandir(folder) as entries:
        for entry in entries:
            if not entry.name.startswith(prefix):
                continue
            with contextlib.suppress(FileNotFoundError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    total += info.st_blocks * _BLOCK
    return total


# --- once its import is planned -----------------------------------------------------


def _import_left(grab: sqlite3.Row, steps: Sequence[sqlite3.Row], parts_counted: set[str]) -> int:
    """What an import has to copy: the files not at their place yet, less what is in the temp
    file of the copy that runs, which *parts_counted*, the folders looked in, counts once.
    Raises OSError when it cannot be told."""
    todo = [step for step in steps if step["step"] not in _PAST_TRANSFER]
    copied = 0
    # Before the targets: a copy that ends in between then has its target.
    for folder in {posixpath.dirname(step["target_path"]) for step in todo} - parts_counted:
        if grab["state"] == "importing":
            parts_counted.add(folder)
            with contextlib.suppress(FileNotFoundError):
                copied += _blocks(folder, TEMP_PREFIX)
    left = 0
    for step in todo:
        source, target = step["source_path"], step["target_path"]
        try:
            size = os.lstat(source).st_size
        except FileNotFoundError:
            continue
        if same_mount(posixpath.dirname(source), _nearest(posixpath.dirname(target))):
            continue
        if not _placed(target, step["temp_path"], size):
            left += size
    return max(left - copied, 0)


def _placed(target: str, aside: str | None, size: int) -> bool:
    try:
        return os.lstat(target).st_size == size and not _old_file_at(target, aside)
    except FileNotFoundError:
        return False
