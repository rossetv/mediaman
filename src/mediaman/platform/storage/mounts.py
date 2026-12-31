"""Which disk a folder is on, told by the mount table and not by the device number: inside a
container every bind mount reports one device number, so it cannot tell two disks apart or see
where one mount ends and the next begins."""

from __future__ import annotations

import contextlib
import os
import posixpath
import re
from collections.abc import Hashable, Iterable
from dataclasses import dataclass

_MOUNTINFO = "/proc/self/mountinfo"
_ESCAPED = re.compile(r"\\([0-7]{3})")
#: The system's own folders: no media disk is mounted in them.
_SYSTEM = ("/proc", "/sys", "/dev", "/etc", "/run", "/tmp")  # nosec B108
#: Filesystems that are no disk: the kernel's own, memory, and a container's layers.
_NOT_DISKS = frozenset(
    {
        *("autofs", "bpf", "binfmt_misc", "cgroup", "cgroup2", "configfs", "debugfs"),
        *("devpts", "devtmpfs", "fusectl", "hugetlbfs", "mqueue", "nsfs", "overlay", "proc"),
        *("pstore", "ramfs", "rpc_pipefs", "securityfs", "selinuxfs", "squashfs", "sysfs"),
        *("tmpfs", "tracefs"),
    }
)


@dataclass(frozen=True)
class _Mount:
    point: str
    device: str
    source: str
    #: The folder of its filesystem that the mount shows: a bind mount's host-side folder.
    root: str
    #: The filesystem's type, such as ext4 or virtiofs.
    kind: str


def _mounts() -> list[_Mount] | None:
    """The mount table, in mount order; None where there is none to read."""
    try:
        with open(_MOUNTINFO, "rb") as handle:
            text = os.fsdecode(handle.read())
    except OSError:
        return None
    mounts = []
    for line in text.splitlines():
        # The optional fields before " - " vary in number, so split there first.
        head, sep, tail = line.partition(" - ")
        fields, after = head.split(), tail.split()
        if not sep or len(fields) < 5 or len(after) < 2:
            continue
        point, root, source = (_unescape(f) for f in (fields[4], fields[3], after[1]))
        mounts.append(_Mount(point, fields[2], source, root, after[0]))
    return mounts


def _unescape(field: str) -> str:
    return _ESCAPED.sub(lambda found: chr(int(found.group(1), 8)), field)


def _place(path: str) -> tuple[_Mount, str] | None:
    """The mount *path* lives on and where in that mount it is, or None where there is no
    mount table. A container's file-sharing mounts all report one device id, so the device
    id alone cannot tell them apart. Raises OSError when *path* cannot be read."""
    os.stat(path)
    mounts = _mounts()
    if not mounts:
        return None
    real = os.path.realpath(path)
    best: tuple[_Mount, str] | None = None
    for mount in mounts:
        if real == mount.point:
            rest = ""
        elif real.startswith(mount.point.rstrip("/") + "/"):
            rest = real[len(mount.point.rstrip("/")) + 1 :]
        else:
            continue
        # A later mount on the same point hides the earlier one.
        if best is None or len(mount.point) >= len(best[0].point):
            best = (mount, rest)
    return best


class MountTable:
    """The mount table read once, to ask of many paths together. Not to be kept: a mount that
    comes or goes later is not in it."""

    def __init__(self) -> None:
        self._points = {mount.point for mount in _mounts() or ()}
        self._over: dict[str, str | None] = {}

    def point_led_to(self, path: str) -> str | None:
        """The mount point the absolute *path* leads to, or None where there is no mount table.
        Its links are followed only above the mounts, so nothing on a disk that may hang is
        read."""
        real, rest, links = "/", [part for part in path.split("/") if part], 0
        while rest and links < 40:  # as many links as the system itself follows
            step = posixpath.join(real, rest[0])
            if step in self._points:
                break
            try:
                target = os.readlink(step)
            except OSError:  # not a link
                real = step
                rest = rest[1:]
                continue
            links += 1
            led = posixpath.normpath(posixpath.join(real, target))
            real, rest = "/", [part for part in led.split("/") if part] + rest[1:]
        return self.point_of(posixpath.join(real, *rest))

    def point_of(self, real: str) -> str | None:
        """The mount point *real*, an absolute path with its links resolved, lives on, or None
        where there is no mount table."""
        if real in self._points:
            return real
        folder = posixpath.dirname(real)
        if folder not in self._over:
            above = [p for p in self._points if f"{folder}/".startswith(p.rstrip("/") + "/")]
            self._over[folder] = max(above, key=len, default=None)
        return self._over[folder]


def candidates() -> list[str]:
    """The mounted folders a person may have meant for media. Of a folder that holds disks, each
    disk is offered in its place: a folder in it that is mounted by itself, or that shows another
    size, as each disk does through the one folder a Mac shares. None where there is no mount
    table."""
    # A later mount on the same point hides the earlier one.
    table = {mount.point: mount for mount in _mounts() or ()}
    offered = {
        point
        for point, mount in table.items()
        if point != "/"
        and mount.kind not in _NOT_DISKS
        # Linux desktops mount a person's disks under /run/media.
        and (point.startswith("/run/media/") or not _is_under(point, _SYSTEM))
        and os.path.isdir(point)
    }
    found: set[str] = set()
    for point in offered:
        disks = _disks_in(point, table)
        found.update(disks or [point])
        if disks and _has_own_content(point, disks):
            found.add(point)
    return sorted(found)


def _disks_in(folder: str, table: dict[str, _Mount]) -> list[str]:
    """The folders directly in *folder* that are disks of their own. One that cannot be read
    is left out."""
    disks = []
    try:
        size = _size(folder)
        with os.scandir(folder) as entries:
            for entry in entries:
                with contextlib.suppress(OSError):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    mount = table.get(entry.path)
                    if mount.kind not in _NOT_DISKS if mount else _size(entry.path) != size:
                        disks.append(entry.path)
    except OSError:
        pass
    return disks


def _is_under(path: str, tops: Iterable[str]) -> bool:
    return any(path == top or path.startswith(f"{top}/") for top in tops)


def _has_own_content(folder: str, disks: list[str]) -> bool:
    """Whether *folder* holds files of its own beside the *disks* in it, so that it is a disk
    too and not only where they are mounted."""
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                with contextlib.suppress(OSError):
                    if entry.name.startswith(".") or entry.is_symlink() or entry.path in disks:
                        continue
                    if not entry.is_dir():
                        return True
                    with os.scandir(entry.path) as inside:
                        if any(not child.name.startswith(".") for child in inside):
                            return True
    except OSError:
        pass
    return False


def _size(folder: str) -> int:
    found = os.statvfs(folder)
    return found.f_blocks * found.f_frsize


def disk_key(folder: str) -> Hashable:
    """The key of the disk *folder* is on: the mount it lives on, so two bind mounts of
    different host folders are two disks, and two mounts of one host folder are one.
    The device id where there is no mount table."""
    found = _place(folder)
    if found is None:
        return os.stat(folder).st_dev
    mount, _ = found
    return (mount.device, mount.source, mount.root)


def same_folder_roots(roots: Iterable[str]) -> list[list[str]]:
    """Groups of library roots that are one folder: the same path written twice, a
    symlink to another root, or a second mount of it. A root that cannot be read is
    left out."""
    groups: dict[Hashable, list[str]] = {}
    for root in roots:
        try:
            found = _place(root)
            if found is None:
                info = os.stat(root)
                key: Hashable = (info.st_dev, info.st_ino)
            else:
                # Inode numbers from different host disks can match under one device id.
                mount, rest = found
                key = (
                    mount.device,
                    mount.source,
                    posixpath.normpath(posixpath.join(mount.root, rest)),
                )
        except OSError:
            continue
        groups.setdefault(key, []).append(root)
    return [group for group in groups.values() if len(group) > 1]


def same_source(path: str, other: str) -> bool:
    """Whether *path* and *other* may be on one disk by the mount table: one device number or one
    source. Not proof of it, since every folder a container shares can show one of both; the
    device ids decide where there is no table. Raises OSError when either cannot be read."""
    here, there = _place(path), _place(other)
    if here is None or there is None:
        return os.stat(path).st_dev == os.stat(other).st_dev
    return here[0].device == there[0].device or here[0].source == there[0].source


def same_mount(path: str, other: str) -> bool:
    """Whether *path* is on the same mount as *other*, so a walk from one to the other crosses
    no mount boundary. A path and *other* on different device ids are never one mount, nor are
    two mount points. Raises OSError when either cannot be read."""
    if os.lstat(path).st_dev != os.stat(other).st_dev:
        return False
    here, there = _place(path), _place(other)
    return here is None or there is None or here[0].point == there[0].point
