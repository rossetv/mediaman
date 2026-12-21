"""A container's mount table for a test: bind mounts that all report one device id."""

from __future__ import annotations

import os

from mediaman.platform.storage import mounts


def container_mounts(monkeypatch, tmp_path, *rows: str) -> str:
    """Make the mount table hold *rows* after a root overlay and return the real path of
    *tmp_path*, which a row writes as ``{base}``. A row's mount point is where a test's
    folder is mounted, and its host folder is what tells two mounts apart."""
    base = os.path.realpath(tmp_path)
    table = tmp_path.parent / f"{tmp_path.name}-mountinfo"
    lines = ["20 1 0:30 / / rw,relatime - overlay overlay rw", *rows]
    table.write_text("".join(f"{line.format(base=base)}\n" for line in lines))
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(table))
    return base
