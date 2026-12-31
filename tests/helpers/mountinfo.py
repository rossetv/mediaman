"""A container's mount table for a test: bind mounts that all report one device id."""

from __future__ import annotations

import os

from mediaman.domain.eviction import disks
from mediaman.platform.storage import mounts


def container_mounts(monkeypatch, tmp_path, *rows: str) -> str:
    """Make the mount table hold *rows* after a root overlay and return the real path of
    *tmp_path*, which a row writes as ``{base}``. A row's mount point is where a test's
    folder is mounted, and its host folder is what tells two mounts apart. Both of Linux's
    views of the table are made, so none of the machine's own mounts is read."""
    base = os.path.realpath(tmp_path)
    table = tmp_path.parent / f"{tmp_path.name}-mountinfo"
    listing = tmp_path.parent / f"{tmp_path.name}-mounts"
    lines = [
        line.format(base=base) for line in ("20 1 0:30 / / rw,relatime - overlay overlay rw", *rows)
    ]
    table.write_text("".join(f"{line}\n" for line in lines))
    listed = []
    for line in lines:
        head, _, tail = line.partition(" - ")
        kind, source = tail.split()[:2]
        listed.append(f"{source} {head.split()[4]} {kind} rw 0 0\n")
    listing.write_text("".join(listed))
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(table))
    monkeypatch.setattr(disks, "MOUNTS", str(listing))
    return base
