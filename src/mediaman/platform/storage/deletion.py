"""TOCTOU-hardened filesystem deletion operations.

This module owns the destructive operations that consume the validated
delete-root allowlist: ``delete_tracked_files`` (an item's own files and
their sidecars) with ``remove_empty_folders`` (the folders those leave bare),
and ``still_on_disk``, which tells which files are still there after a delete. The
allowlist *validation* helpers (forbidden-root refusal, atomic symlink check) live in
``_delete_roots``.

Threat model: between the caller's containment check and the actual removal
there is a TOCTOU window. Each removal re-resolves only the parent, re-checks
containment and the root's filesystem device at unlink time, and refuses any
final component that is a symlink or not a regular file; ``os.unlink`` never
follows a final symlink. A bare folder is opened with ``O_NOFOLLOW`` and its
contents removed relative to that descriptor.

A disk may take seconds to give back a large file, but moves one at once. So a delete somebody
waits for only puts the files aside, in ``ASIDE`` on the same disk, and ``remove_set_aside``
removes them after. A file put aside is deleted: nothing brings it back.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat as _stat
import time
import unicodedata
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mediaman.platform.storage._delete_roots import (
    DeletionRefused,
    _is_forbidden_root,
    _validate_delete_roots,
)
from mediaman.platform.storage.mounts import MountTable, same_mount

#: The folder, in one that holds a library, of the files a delete put aside.
ASIDE = ".mediaman-deleted"
# The name a file is given there, as ``uuid4().hex`` is.
_SET_ASIDE = re.compile(r"[0-9a-f]{32}")


def folded(path: str) -> str:
    """*path* as a disk that tells neither letter case nor accent spelling apart takes it."""
    return unicodedata.normalize("NFC", path).casefold()


def path_within_delete_roots(path: str, allowed_roots: list[str]) -> bool:
    """Return True iff *path* is a strict descendant of a validated delete root.

    A pure containment predicate — it performs **no** filesystem mutation
    and never raises. Use it to decide whether a stored path *would have
    been* deletable by ``delete_tracked_files`` when the file itself is already
    absent (so its device / symlink checks cannot run). The crash-recovery path uses it to refuse crediting "freed bytes"
    for a path that was never inside the configured roots.

    Returns ``False`` (fail-closed) when *path* is empty, not absolute, the
    allowlist is empty or malformed (any forbidden / relative / symlink
    root), or *path* resolves to a root itself rather than a strict
    descendant, the same rule ``delete_tracked_files`` applies, so the
    predicate and the removal never disagree.
    """
    if not path or not isinstance(path, str):
        return False
    raw = Path(path)
    if not raw.is_absolute():
        return False
    try:
        resolved_roots = _validate_delete_roots(allowed_roots)
    except DeletionRefused:
        return False
    # resolve() on a missing path simply normalises it (there is no
    # symlink on disk to follow), which is the correct, conservative
    # behaviour for the file-absent recovery case.
    resolved = raw.resolve()
    return any(root in resolved.parents for root in resolved_roots)


def path_on_delete_root_device(path: str, allowed_roots: list[str]) -> bool:
    """Return False iff *path* exists on a different device from the delete root it falls under.

    The device rule ``delete_tracked_files`` enforces, for callers that judge deletability
    without deleting. A path that is missing, outside the roots or on a malformed allowlist
    gives True: containment is ``path_within_delete_roots``'s to judge, and a missing path
    is skipped by the removal.
    """
    try:
        roots = _validate_delete_roots(allowed_roots)
        real = Path(path).parent.resolve() / Path(path).name
        pinned = _pinned_root(real, roots)
        return same_mount(str(real), str(pinned))
    except (DeletionRefused, OSError, ValueError):
        return True


def _folder_on_root_device(folder: str, roots: list[str]) -> bool:
    """Whether *folder*, fully resolved, is on the disk of the root the guard pins its files to.

    The guard resolves each file's parent and pins the longest root above the file, which may
    be the folder itself; both are done here for the folder.
    """
    try:
        real = Path(folder).resolve()
        pinned = max(
            (
                root
                for root in _validate_delete_roots(roots)
                if root == real or root in real.parents
            ),
            key=lambda root: len(root.parts),
        )
        return pinned == real or same_mount(str(real), str(pinned))
    except (DeletionRefused, OSError, ValueError):
        return True


def delete_state(folder: str, roots: list[str]) -> str:
    """``yes`` when a file in *folder* lies inside the delete roots as the deletion guard counts
    it, ``other_disk`` when it is inside but on a different disk from its root (the guard refuses
    those), ``unusable`` when the folder is under a root the guard refuses to use, else ``no``."""
    if "\0" in folder:
        return "no"
    # The folder itself may be a root, which the guard does not count as inside one.
    if path_within_delete_roots(os.path.join(folder, "_"), roots):
        return "yes" if _folder_on_root_device(folder, roots) else "other_disk"
    target = os.path.normpath(folder)
    for root in roots:
        for spelled in {os.path.normpath(root), os.path.realpath(root)}:
            if target == spelled or target.startswith(os.path.join(spelled, "")):
                return "unusable"
    return "no"


def _resolver() -> Callable[[str], Path]:
    """``Path.resolve`` for many folders, which looks once at each folder above them."""
    known: dict[str, str] = {}

    def real(folder: str) -> str:
        if folder not in known:
            above, name = os.path.split(folder)
            if name in ("", ".", ".."):
                known[folder] = str(Path(folder).resolve())
            else:
                at = os.path.join(real(above), name)
                known[folder] = str(Path(at).resolve()) if os.path.islink(at) else at
        return known[folder]

    return lambda folder: Path(real(folder))


def _listed(folder: str, mounts: MountTable) -> tuple[int, dict[str, os.DirEntry[str]]] | None:
    """The device of the files in *folder* and its entries by name, or None where each file is to
    be looked at. The device is one file's: a folder need not report the one its files do."""
    if mounts.point_of(folder) is None:  # no table to tell a file mounted over
        return None
    try:
        with os.scandir(folder) as found:
            entries = {entry.name: entry for entry in found}
        for entry in entries.values():
            at = os.path.join(folder, entry.name)
            if not entry.is_dir(follow_symlinks=False) and mounts.point_of(at) != at:
                return os.lstat(at).st_dev, entries
    except OSError:
        pass
    return None


def paths_deletable(
    paths: Iterable[str],
    allowed_roots: list[str],
    *,
    known: dict[str, bool] | None = None,
    got_on: Callable[[], object] = lambda: None,
) -> dict[str, bool]:
    """Whether each of *paths* passes both ``path_within_delete_roots`` and
    ``path_on_delete_root_device``, and is no file in a folder mediaman may not write to, by path,
    for a list of many titles.

    The roots and the mount table are read once for all of them, and each folder's links are
    resolved once. A folder holding several of them is listed once and one file in it looked
    at; a file asked alone or with one other, a folder, one the listing does not tell of, and
    every file where there is no mount table, is looked at itself. A path that cannot
    be resolved, such as a loop of links, may not go; it stops none of the others. For
    listing and planning only: a removal judges each path for itself, at that moment.

    Each answer is put in *known* as it is found, and a path already there is not looked at.
    *got_on* is called before each look; what it raises ends them.
    """
    wanted = dict.fromkeys(paths)
    try:
        roots = _validate_delete_roots(allowed_roots)
    except DeletionRefused:
        return dict.fromkeys(wanted, False)
    mounts = MountTable()
    resolved = _resolver()
    folders: dict[str, tuple[Path, Path | None]] = {}
    devices: dict[Path, int | None] = {}
    may = {} if known is None else known
    asked: dict[str, int] = {}
    for path in wanted:
        if path not in may:
            asked[os.path.dirname(path)] = asked.get(os.path.dirname(path), 0) + 1
    listings: dict[str, tuple[int, dict[str, os.DirEntry[str]]] | None] = {}
    writable: dict[Path, bool] = {}

    def judged(path: str) -> bool:
        above, name = os.path.split(path)
        if not os.path.isabs(path):
            return False
        if name in ("", ".", ".."):
            return _deletable(path, allowed_roots)
        if above not in folders:
            folder = resolved(above)
            matching = [root for root in roots if root == folder or root in folder.parents]
            pinned = max(matching, key=lambda root: len(root.parts), default=None)
            folders[above] = folder, pinned
        folder, pinned = folders[above]
        real = os.path.join(folder, name)
        # For one or two files a listing costs more than it saves.
        if asked[above] > 2 and above not in listings:
            listings[above] = _listed(str(folder), mounts)
        listing = listings.get(above)
        entry = listing[1].get(name) if listing else None
        try:
            if listing and entry and not entry.is_dir(follow_symlinks=False):
                link, device, is_file = entry.is_symlink(), listing[0], True
            else:
                found = os.lstat(real)
                link, device = _stat.S_ISLNK(found.st_mode), found.st_dev
                is_file = _stat.S_ISREG(found.st_mode)
        except OSError:
            return pinned is not None
        if link:
            return _deletable(path, allowed_roots)
        if pinned is None:
            return False
        if is_file and folder not in writable:
            writable[folder] = os.access(folder, os.W_OK | os.X_OK)
        if is_file and not writable[folder]:
            return False
        if pinned not in devices:
            try:
                devices[pinned] = os.stat(pinned).st_dev
            except OSError:
                devices[pinned] = None
        if devices[pinned] is None:
            return True
        if device != devices[pinned]:
            return False
        here, there = mounts.point_of(real), mounts.point_of(str(pinned))
        return here is None or there is None or here == there

    for path in wanted:
        if path in may:
            continue
        got_on()
        try:
            may[path] = bool(path) and judged(path)
        except (OSError, RuntimeError, ValueError):
            may[path] = False
    return {path: may[path] for path in wanted}


def _deletable(path: str, allowed_roots: list[str]) -> bool:
    return path_within_delete_roots(path, allowed_roots) and path_on_delete_root_device(
        path, allowed_roots
    )


def unavailable_folder(path: str, allowed_roots: list[str]) -> str | None:
    """Return the folder found missing or empty above *path*, or None if it has content.

    The folder looked at is the closest existing one above *path*, or the
    delete root holding *path* when that is missing; the search stops at that
    root. A media mount that has dropped leaves its mount point missing or
    empty, and every target under it then looks deleted. A caller that finds
    its target absent asks this first, so it does not book an unmounted file
    as removed. Roots and *path* are resolved as ``path_within_delete_roots``
    resolves them, so a root reached through a symlink or spelled another way
    still matches. Never raises; any doubt (no matching root, unreadable
    folder) names a folder, or *path* itself when there is none to name. It
    does not vet the allowlist: ``delete_tracked_files`` does that.
    """
    if not path or not isinstance(path, str) or not os.path.isabs(path):
        return str(path)
    roots: list[Path] = []
    try:
        target = Path(path).resolve()
        for raw in allowed_roots:
            if raw and isinstance(raw, str) and os.path.isabs(raw):
                root = Path(raw).resolve()
                if root in target.parents:
                    roots.append(root)
    except (OSError, RuntimeError):
        return path
    if not roots:
        return path
    pinned_root = max(roots, key=lambda root: len(root.parts))
    # A separate mount below the root that has dropped leaves an empty mount
    # point while the root itself still has content, so look at the closest
    # folder that still exists above the target.
    closest = next(
        folder for folder in target.parents if folder == pinned_root or os.path.lexists(folder)
    )
    try:
        with os.scandir(closest) as entries:
            if next(entries, None) is not None:
                return None
    except OSError:
        pass
    return str(closest)


#: What tells a file from any put at its path after it: its inode, then its size, modification
#: time, birth time (None where the disk or the system has none), change time and link count,
#: then its folder's inode. JSON keeps it as it is.
type Stamp = list[Any]


def _told_by(found: os.stat_result) -> list[Any]:
    return [found.st_size, found.st_mtime_ns, getattr(found, "st_birthtime", None)]


def file_stamp(path: str) -> Stamp | None:
    """Return the stamp of the file at *path*, or None when there is none.

    A disk may give a new file the inode of one just removed, at once, and a new
    file may have the size and modification time of the old one; its change time
    cannot be set. Raises ``OSError`` when the disk cannot say.
    """
    try:
        found = os.lstat(path)
        folder = os.stat(os.path.dirname(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [found.st_ino, [*_told_by(found), found.st_ctime_ns, found.st_nlink], folder.st_ino]


def same_file(now: Stamp | None, then: Stamp | None) -> bool:
    """Return True when the stamps are of one unchanged file; any difference is a doubt, and
    then it is not. A stamp kept by an earlier version has the change time alone.
    """
    if now is None or then is None or isinstance(then[1], list):
        return bool(now == then)
    return bool([now[0], now[1][3], now[2]] == then)


def saw_it_go(path: str, stamp: Stamp, others: Collection[str] = ()) -> bool:
    """Return True when the folder *path* was in is there and no longer holds its file.

    A folder moved away, or the bare mount point of one unmounted, tells nothing; nor
    does one that holds the file under another name. A file with its inode is another one
    where it is not as *stamp* says, or is one of *others*, known to have been beside it.
    """
    # What is there now, however the path is spelt, may be the file itself, changed since.
    if os.path.lexists(path):
        return False
    inode, state, folder_inode = stamp
    folder = os.path.dirname(path)
    empty = True
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                empty = False
                if entry.inode() != inode or os.path.join(folder, entry.name) in others:
                    continue
                if not isinstance(state, list):
                    return False
                if _told_by(entry.stat(follow_symlinks=False)) == state[:3]:
                    return False
        return not empty or os.stat(folder).st_ino == folder_inode
    except OSError:
        return False


def still_on_disk(stamps: Mapping[str, Stamp], *, wait_seconds: float) -> list[str]:
    """Return which of the files *stamps*, by path, are still on disk once up to
    *wait_seconds* have passed. Another file put at a path since is not one of them.

    A network mount can show a removed file for a moment after its removal.
    """

    def there(path: str) -> bool:
        try:
            now = file_stamp(path)
        except OSError:
            return True
        return same_file(now, stamps[path])

    deadline = time.monotonic() + wait_seconds
    left = [path for path in stamps if there(path)]
    while left and time.monotonic() < deadline:
        time.sleep(_GONE_POLL_SECONDS)
        left = [path for path in left if there(path)]
    return left


_GONE_POLL_SECONDS = 0.25


_SIDECAR_EXTENSIONS = frozenset({"srt", "ass", "ssa", "sub", "idx", "vtt", "nfo"})
_SUBTITLE_FLAGS = frozenset({"forced", "sdh", "cc", "hi", "default", "foreign"})
# ISO 639-1, then the common ISO 639-2 codes. The bibliographic codes that are
# also English words (may, per, ice, ...) are left out; their terminology
# codes (msa, fas, isl, ...) stand in.
_ISO_639_CODES = """
    aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch
    co cr cs cu cv cy da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga
    gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja
    jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv
    mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or
    os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr
    ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi
    vo wa wo xh yi yo za zh zu
    afr amh ara aze bos bul cat ces chi cym cze dan deu dut ell eng est eus fas
    fil fin fra fre ger gle glg gre guj heb hin hrv hun hye ind isl ita jpn kan
    kat kaz khm kor lao lav lit mal mkd msa mya nep nld nno nob nor pol por ron
    rus slk slv spa sqi srp swa swe tel tgl tha tur ukr und urd uzb vie yue zho
"""
_LANGUAGE_CODES = frozenset(_ISO_639_CODES.split())
# A language code with an optional region ("pt-BR", "es-419") or script ("zh-Hans").
_LANGUAGE_TAG = re.compile(r"([a-z]{2,3})(?:[-_](?:[a-z]{2}|[0-9]{3}|[a-z]{4}))?", re.IGNORECASE)
_ARTWORK = re.compile(
    r"(?:poster|fanart|folder|banner|landscape|clearlogo|clearart|thumb|discart"
    r"|season[a-z0-9-]*-(?:poster|banner|fanart))\.(?:jpg|png)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TrackedFilesResult:
    """What ``delete_tracked_files`` did.

    ``removed`` lists every file unlinked (tracked files and their sidecars),
    ``bytes_freed`` sums only their sizes, ``not_found`` lists the tracked
    files that were not on disk, and ``failed`` each file whose removal
    failed, with the reason.
    """

    removed: list[str]
    bytes_freed: int
    not_found: list[str]
    failed: list[tuple[str, str]] = field(default_factory=list)


def delete_tracked_files(
    tracked_files: list[dict[str, Any]],
    *,
    allowed_roots: list[str],
    protected_paths: Collection[str] = frozenset(),
    sweep_sidecars_of: Collection[str] = frozenset(),
    note: Callable[[str, int], object] | None = None,
    stamps: Mapping[str, Stamp | None] | None = None,
    aside: Collection[str] = (),
) -> TrackedFilesResult:
    """Remove each tracked file of an item and its same-stem sidecars, nothing else.

    *tracked_files* holds entries with a ``"path"``. Every path is checked
    before anything is removed (absolute, strict descendant of a validated
    root, not a symlink, on the root's device) and it must be a regular file; any failure raises
    ``DeletionRefused`` with nothing removed. Each removal re-checks the root,
    device and file type at unlink time; a file that fails then is reported in
    ``failed`` (with its sidecars left alone) and the others still go.

    A sidecar is a regular file beside the video named ``<stem>.<tags>.<ext>``
    with only language (ISO 639) or flag tags and a subtitle or ``.nfo``
    extension. Any other file in the folder whose extension is not a sidecar
    one owns the sidecars of its stem: while one with the video's own stem
    remains (``Film.mp4`` beside ``Film.mkv``) no sidecar is removed, and a
    longer stem claims its own (``Alien.Two.srt`` beside ``Alien.Two.mts``
    belongs to that file). A path in
    *protected_paths* (tracked by other items) is never removed, whether it
    is spelled as given or reached through a symlinked folder: a protected
    tracked file is kept, with its sidecars. A tracked file that is missing is reported in
    ``not_found`` and its sidecars are left alone, unless its path is in
    *sweep_sidecars_of*: a video already removed whose sidecars may have
    failed to go, so they are looked for and removed by the same rules. A
    video whose folder cannot be listed when its sidecars are looked for, or
    is missing while ``unavailable_folder`` finds its mount down, is reported
    in ``failed``. *note* is told each file, and the bytes its going frees (none while another
    link keeps them), just before it is removed, though that may still fail; one it raises
    ``OSError`` for stays.

    With *stamps* (path -> ``file_stamp`` when the removal was worked out) a tracked
    file that came or changed since is left, with its sidecars, and reported in ``failed``.
    Removing one hard link changes the others: those of them that are tracked still go.

    A tracked file inside one of the folders *aside* is put aside in the nearest of them, to be
    removed later: ``set_aside`` lists it, and *note* is not told of it. A folder that is no delete root nor inside one is not used, and
    a file that cannot be moved there is removed at once.
    """
    roots = _validate_delete_roots(allowed_roots)
    real_asides = [Path(folder).resolve() for folder in aside]
    inside = [f for f in real_asides if any(root == f or root in f.parents for root in roots)]
    targets = [_checked_tracked_path(entry, roots) for entry in tracked_files]
    protected = _protected_by_name(protected_paths)
    sweep = {os.path.normpath(path) for path in sweep_sidecars_of}
    removed: list[str] = []
    not_found: list[str] = []
    failed: list[tuple[str, str]] = []
    freed = 0
    seen: set[Path] = set()
    expected = dict(stamps or {})
    for target in targets:
        try:
            real = target.parent.resolve() / target.name
        except (OSError, RuntimeError) as exc:
            failed.append((str(target), str(exc)))
            continue
        if real in seen:
            continue
        seen.add(real)
        if _is_protected(target, protected):
            continue
        try:
            links: list[str] = []
            if stamps is not None:
                now = file_stamp(str(target))
                if now is not None and not same_file(now, expected.get(str(target))):
                    failed.append((str(target), f"{target.name} came or changed meanwhile"))
                    continue
                links = _other_links(str(target), expected)
            if inside:
                size = _unlink_regular_file(target, roots, aside=inside, note=note)
            else:
                _tell_of(target, note)
                size = _unlink_regular_file(target, roots)
            for link in links:
                expected[link] = _one_link_less(link, expected[link])
        except (DeletionRefused, OSError) as exc:
            failed.append((str(target), str(exc)))
            continue
        if size is None:
            not_found.append(str(target))
            if os.path.normpath(target) not in sweep:
                continue
        else:
            removed.append(str(target))
            freed += size
        try:
            sidecars = _sidecars_of(target, protected)
        except OSError as exc:
            # A folder gone while its delete root still has content took its
            # sidecars with it (an earlier pass may have removed it bare); a
            # dropped mount or an unreadable folder cannot show them gone.
            if not isinstance(exc, FileNotFoundError):
                failed.append((str(target), f"its folder could not be listed: {exc}"))
            elif (empty := unavailable_folder(str(target), allowed_roots)) is not None:
                failed.append(
                    (str(target), f"its folder is missing and {empty} is empty or not mounted")
                )
            continue
        for sidecar in sidecars:
            try:
                _tell_of(sidecar, note)
                size = _unlink_regular_file(sidecar, roots)
            except (DeletionRefused, OSError) as exc:
                failed.append((str(sidecar), str(exc)))
                continue
            if size is not None:
                removed.append(str(sidecar))
                freed += size
    return TrackedFilesResult(
        removed=removed,
        bytes_freed=freed,
        not_found=not_found,
        failed=failed,
    )


def _other_links(path: str, expected: Mapping[str, Stamp | None]) -> list[str]:
    """The other paths of *expected* that are hard links of *path*, each still as it says."""
    stamp = expected.get(path)
    if stamp is None:
        return []
    return [
        other
        for other, its in expected.items()
        if other != path
        and its is not None
        and its[0] == stamp[0]
        and same_file(file_stamp(other), its)
    ]


def _one_link_less(path: str, before: Stamp | None) -> Stamp | None:
    """The stamp of *path* now that another of its links went, where nothing else of it is
    changed; else the one *before*, which it no longer matches."""
    try:
        now = file_stamp(path)
    except OSError:
        return before
    if now is None or before is None or not isinstance(before[1], list):
        return before
    (*told, _, links), (*told_before, _, links_before) = now[1], before[1]
    same = (now[0], now[2], told, links) == (before[0], before[2], told_before, links_before - 1)
    return now if same else before


def remove_empty_folders(
    removed_files: list[str], *, allowed_roots: list[str], boundaries: Mapping[str, str]
) -> list[str]:
    """Remove the folders *removed_files* left bare, walking up; return those removed.

    A folder is bare when it holds nothing, or only regular files that are
    standard artwork (``poster.jpg``, ``season01-banner.png`` and the like) or
    ``.nfo`` files; those files are removed first, then the folder. The walk
    stops at the first folder that is not bare, never removes a delete root,
    a folder above one or a denied folder, and stops on any symlink,
    subfolder or other device. A folder reached through a symlinked parent is
    skipped. Raises ``DeletionRefused`` only for a bad allowlist.

    *boundaries* maps each path in *removed_files* to the highest folder its
    walk may remove: the film's own folder, or the series folder for a
    season. A boundary that is missing, not strictly inside a delete root,
    or not above the file limits that walk to the file's own folder.
    """
    roots = _validate_delete_roots(allowed_roots)
    limits: dict[Path, Path] = {}
    for removed_file in removed_files:
        parent = Path(removed_file).parent
        if not parent.is_absolute() or os.path.islink(parent):
            continue
        start = parent.resolve()
        limit = _walk_limit(start, boundaries.get(removed_file), roots)
        current = limits.get(start)
        # Files sharing a folder but given different boundaries walk only as
        # far as the lower one allows.
        if current is None or len(limit.parts) > len(current.parts):
            limits[start] = limit
    removed: list[str] = []
    for folder, limit in limits.items():
        while _remove_bare_folder(folder, roots):
            removed.append(str(folder))
            if folder == limit:
                break
            folder = folder.parent
    return removed


def _walk_limit(start: Path, boundary: object, roots: list[Path]) -> Path:
    """Return *boundary* resolved when it is a valid limit for a walk from *start*, else *start*."""
    if not isinstance(boundary, str) or not os.path.isabs(boundary):
        return start
    try:
        limit = Path(boundary).resolve()
    except (OSError, RuntimeError):
        return start
    if limit in roots or not any(root in limit.parents for root in roots):
        return start
    if limit != start and limit not in start.parents:
        return start
    return limit


def _pinned_root(resolved: Path, roots: list[Path]) -> Path:
    """Return the longest root *resolved* strictly descends from, or refuse."""
    matching = [root for root in roots if root in resolved.parents]
    if not matching:
        raise DeletionRefused(
            f"Refusing to delete '{resolved}' — must be a strict descendant of "
            f"an allowed root. Allowed roots: {[str(r) for r in roots]}"
        )
    return max(matching, key=lambda root: len(root.parts))


def _checked_tracked_path(entry: object, roots: list[Path]) -> Path:
    """Return the tracked file's path once it passes the checks before any removal."""
    path = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(path, str) or not os.path.isabs(path):
        raise DeletionRefused(f"Refusing to delete tracked file {entry!r} — not an absolute path.")
    raw = Path(path)
    if raw.name in ("", ".", ".."):
        raise DeletionRefused(f"Refusing to delete '{raw}' — not a file path.")
    real = raw.parent.resolve() / raw.name
    pinned = _pinned_root(real, roots)
    try:
        lst = os.lstat(real)
    except FileNotFoundError:
        return raw
    if _stat.S_ISLNK(lst.st_mode) or raw.is_symlink():
        raise DeletionRefused(f"Refusing to delete '{raw}' — target path is a symlink.")
    if not _stat.S_ISREG(lst.st_mode):
        raise DeletionRefused(f"Refusing to delete '{raw}' — not a regular file.")
    _require_root_device(real, lst, pinned)
    return raw


def _require_root_device(real: Path, lst: os.stat_result, pinned: Path) -> None:
    """Refuse unless *lst* (the stat of *real*) is on the same device as root *pinned*."""
    try:
        root_dev = os.stat(pinned).st_dev
    except FileNotFoundError as exc:
        raise DeletionRefused(
            f"Refusing to delete '{real}' — allowed root '{pinned}' no longer exists."
        ) from exc
    try:
        same = lst.st_dev == root_dev and same_mount(str(real), str(pinned))
    except OSError:
        same = False
    if not same:
        raise DeletionRefused(
            f"Refusing to delete '{real}' — different device from allowed root '{pinned}'."
        )


def _tell_of(path: Path, note: Callable[[str, int], object] | None) -> None:
    """Tell *note* of the file at *path*, about to be removed."""
    if note is None or not os.path.lexists(path):
        return
    lst = os.lstat(path)
    note(str(path), lst.st_size if lst.st_nlink == 1 else 0)


def _unlink_regular_file(
    path: Path,
    roots: list[Path],
    aside: Collection[Path] = (),
    note: Callable[[str, int], object] | None = None,
) -> int | None:
    """Unlink the regular file at *path*, or put it aside in the nearest folder of *aside*, and
    return its size, or None if it is missing. *note* is told of one about to be unlinked.

    Only the parent is resolved, so a final component swapped for a symlink
    is seen by ``lstat`` and refused rather than followed.
    """
    real = path.parent.resolve() / path.name
    pinned = _pinned_root(real, roots)
    try:
        lst = os.lstat(real)
    except FileNotFoundError:
        return None
    _require_root_device(real, lst, pinned)
    if not _stat.S_ISREG(lst.st_mode):
        raise DeletionRefused(f"Refusing to delete '{real}' — not a regular file.")
    above = max((f for f in aside if f in real.parents), key=lambda f: len(f.parts), default=None)
    # One of several links gives nothing back, so it goes at once.
    if above is None or lst.st_nlink != 1 or not _put_aside(real, above):
        _tell_of(path, note)
        os.unlink(real)
    return lst.st_size


def _put_aside(real: Path, folder: Path) -> bool:
    """Move the file at *real* to ``ASIDE`` in *folder*; False where that cannot be done, as
    where another disk is mounted in between, with the file left as it was."""
    kept = folder / ASIDE
    # Twice, as it may be removed in between, with the last file of an earlier delete.
    for _ in range(2):
        try:
            kept.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(kept, _ONLY_A_FOLDER)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        try:
            os.rename(real, uuid.uuid4().hex, dst_dir_fd=fd)
            return True
        except FileNotFoundError:
            continue
        except OSError:
            return False
        finally:
            os.close(fd)
    return False


_ONLY_A_FOLDER = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY


def set_aside(folder: str) -> dict[str, int]:
    """The files put aside in *folder*, with the bytes each frees; none where nothing was. Any
    other file there is somebody else's, or one put aside that is open and that its disk only
    renames till it is closed. Raises ``OSError`` when the disk cannot say."""
    kept = os.path.join(folder, ASIDE)
    try:
        fd = os.open(kept, _ONLY_A_FOLDER)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        # A link in its place is not followed.
        if os.path.islink(kept):
            return {}
        raise
    try:
        with os.scandir(fd) as entries:
            found = {}
            for entry in entries:
                if _SET_ASIDE.fullmatch(entry.name):
                    # One may go as it is looked at.
                    with contextlib.suppress(FileNotFoundError):
                        found[entry.name] = entry.stat(follow_symlinks=False)
    finally:
        os.close(fd)
    return {
        os.path.join(kept, name): stat.st_size if stat.st_nlink == 1 else 0
        for name, stat in found.items()
        if _stat.S_ISREG(stat.st_mode)
    }


def remove_set_aside(path: str) -> None:
    """Remove the file at *path*, one of ``set_aside``, and the folder with the last of them. One
    that is gone already is no error; raises ``OSError`` when it cannot go."""
    kept, name = os.path.split(path)
    fd = os.open(kept, _ONLY_A_FOLDER)
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=fd)
    finally:
        os.close(fd)
    # Refused while it holds another.
    with contextlib.suppress(OSError):
        os.rmdir(kept)


def _extension(name: str) -> str:
    return name.rpartition(".")[2].lower() if "." in name else ""


def _protected_by_name(protected_paths: Collection[str]) -> dict[str, list[str]]:
    """Group the absolute *protected_paths* by file name, so only same-named ones are resolved."""
    by_name: dict[str, list[str]] = {}
    for path in protected_paths:
        if isinstance(path, str) and os.path.isabs(path):
            by_name.setdefault(os.path.basename(os.path.normpath(path)), []).append(path)
    return by_name


def _is_protected(path: Path, protected: dict[str, list[str]]) -> bool:
    """Return True if *path* is a protected path, as spelled or once both parents are resolved."""
    candidates = protected.get(path.name)
    if not candidates:
        return False
    normal = os.path.normpath(path)
    try:
        real = path.parent.resolve() / path.name
        return any(
            os.path.normpath(p) == normal or Path(p).parent.resolve() / path.name == real
            for p in candidates
        )
    except (OSError, RuntimeError):
        return True


def _sidecars_of(video: Path, protected: dict[str, list[str]]) -> list[Path]:
    """Return the sidecar files of *video* in its folder, skipping *protected* ones.

    Raises ``OSError`` when the folder is missing or cannot be listed.
    """
    folder = video.parent
    with os.scandir(folder.resolve()) as entries:
        regular = {
            e.name: e.is_file(follow_symlinks=False)
            for e in entries
            if not e.is_dir(follow_symlinks=False)
        }
    stem = video.stem
    owner_stems = {Path(n).stem for n in regular if _extension(n) not in _SIDECAR_EXTENSIONS}
    if stem in owner_stems:
        return []
    owner_stems.add(stem)
    sidecars: list[Path] = []
    for name, is_regular in regular.items():
        if not is_regular or not _is_sidecar(name, stem, owner_stems):
            continue
        candidate = folder / name
        if _is_protected(candidate, protected):
            continue
        sidecars.append(candidate)
    return sidecars


def _is_sidecar_tag(tag: str) -> bool:
    if tag.lower() in _SUBTITLE_FLAGS:
        return True
    match = _LANGUAGE_TAG.fullmatch(tag)
    return match is not None and match.group(1).lower() in _LANGUAGE_CODES


def _is_sidecar(name: str, stem: str, owner_stems: set[str]) -> bool:
    if not name.startswith(stem + "."):
        return False
    *tags, extension = name[len(stem) + 1 :].split(".")
    if extension.lower() not in _SIDECAR_EXTENSIONS:
        return False
    if not all(_is_sidecar_tag(tag) for tag in tags):
        return False
    owner = max((s for s in owner_stems if name.startswith(s + ".")), key=len)
    return owner == stem


def _is_folder_dressing(name: str) -> bool:
    return _extension(name) == "nfo" or _ARTWORK.fullmatch(name) is not None


def _remove_bare_folder(folder: Path, roots: list[Path]) -> bool:
    """Remove *folder* if it holds only artwork or ``.nfo`` files; return True if removed."""
    if any(folder == root or folder in root.parents for root in roots):
        return False
    matching = [root for root in roots if root in folder.parents]
    if not matching or _is_forbidden_root(folder):
        return False
    pinned = max(matching, key=lambda root: len(root.parts))
    try:
        root_dev = os.stat(pinned).st_dev
        fd = os.open(folder, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError:
        return False
    try:
        if os.fstat(fd).st_dev != root_dev or not same_mount(str(folder), str(pinned)):
            return False
        dressing: list[str] = []
        with os.scandir(fd) as entries:
            for entry in entries:
                entry_stat = entry.stat(follow_symlinks=False)
                if (
                    not _stat.S_ISREG(entry_stat.st_mode)
                    or entry_stat.st_dev != root_dev
                    or not _is_folder_dressing(entry.name)
                ):
                    return False
                dressing.append(entry.name)
        for name in dressing:
            os.unlink(name, dir_fd=fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    try:
        # rmdir neither follows a final symlink nor removes a folder that
        # gained an entry since the scan.
        os.rmdir(folder)
    except OSError:
        return False
    return True
