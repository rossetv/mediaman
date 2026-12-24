"""Disk-usage queries — the read-only side of storage.

This module owns ``get_aggregate_disk_usage`` (multi-device usage roll-up). The destructive
deletion operations live in ``deletion``; the delete-root allowlist
validation lives in ``_delete_roots``.
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)


# 0.1% of a multi-terabyte drive is gigabytes, enough to fold two real drives into one.
_FREE_TOLERANCE_CAP = 256 * 1024 * 1024


def is_same_disk(total: int, free: int, other_total: int, other_free: int) -> bool:
    """Return whether two readings are of one disk.

    They are when their totals are equal and their free bytes
    differ by under 0.1% of the total, at most 256 MiB.  The device id is left out of the
    comparison on purpose: one filesystem can show several ids (btrfs
    subvolumes, NFS mounts), and container binds can put two drives behind a
    single id.  The free bytes get a tolerance because they move between two
    reads of the same live disk, while two equal-sized drives rarely hold the
    same free space.
    """
    return total == other_total and abs(free - other_free) <= min(
        total * 0.001, _FREE_TOLERANCE_CAP
    )


def _accumulate_unique_disks(paths: Iterable[str]) -> dict[str, int]:
    """Sum ``shutil.disk_usage`` across *paths*, counting each disk once (``is_same_disk``).

    The first reading of each disk is the one summed.  Non-existent or unreadable paths are skipped.
    """
    seen: list[tuple[int, int]] = []
    total = used = free = 0
    for p in paths:
        if not p or not Path(p).exists():
            continue
        try:
            usage = shutil.disk_usage(p)
        except OSError:
            logger.debug("disk_usage failed for %s — skipping", p)
            continue
        if any(
            is_same_disk(usage.total, usage.free, total_seen, free_seen)
            for total_seen, free_seen in seen
        ):
            continue
        seen.append((usage.total, usage.free))
        total += usage.total
        used += usage.used
        free += usage.free
    return {"total_bytes": total, "used_bytes": used, "free_bytes": free}


def get_aggregate_disk_usage(base_path: str) -> dict[str, int]:
    """Return combined disk usage across all unique disks under *base_path*.

    Detects subdirectories on different devices (e.g. a separate disk mounted
    at ``/media/movies`` under ``/media``) and sums their usage so the total
    reflects all physical disks, not just the root mount.
    """
    if not Path(base_path).exists():
        raise FileNotFoundError(f"Path does not exist: {base_path}")

    paths = [base_path]
    try:
        paths.extend(
            entry.path for entry in os.scandir(base_path) if entry.is_dir(follow_symlinks=False)
        )
    except PermissionError:
        logger.debug("Cannot scandir %s — skipping subdirectory enumeration", base_path)

    return _accumulate_unique_disks(paths)
