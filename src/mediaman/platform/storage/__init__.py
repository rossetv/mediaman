"""Filesystem operations — disk usage, deletion, and delete-root validation.

This package is the shared filesystem plumbing below every mediaman service.
It owns the most dangerous operation in the codebase — recursive deletion —
and the validation that gates it.

Threat model
------------
A buggy or compromised Plex part-path (``part.file``) could escalate a routine
library-cleanup job into a system-wide ``rmtree``. Two layers of defence
guard against that:

* **Forbidden-root allowlist refusal** — a deletion never starts unless the
  allowlist of delete folders (``MEDIAMAN_DELETE_ROOTS``) is well-formed: absolute,
  non-symlink, and not pointing at a system / mount-root directory
  (``_delete_roots``).
* **Strict-descendant + same-device + no-symlink rules at delete time** — the
  target's parent is re-resolved and re-checked, pinned to the root's
  filesystem device, and a final symlink is refused, never followed, so a
  TOCTOU symlink swap cannot redirect the deletion (``deletion``).

Package layout
--------------
The package is split into:

* ``_delete_roots`` — the path-safety exception
  (``DeletionRefused``), ``_FORBIDDEN_ROOTS``, and the allowlist
  *validation* helpers.
* ``deletion`` — the destructive operations: ``delete_tracked_files`` (an
  item's own files and their sidecars only) and ``remove_empty_folders``
  (folders those removals left bare), ``set_aside`` and ``remove_set_aside``
  (what a delete put aside), and ``still_on_disk``.
* ``disk_usage`` — the read-only query ``get_aggregate_disk_usage``.
* ``disk_reads`` — the deadline a request thread puts on such a read.

This module is the public barrel.

Lives under ``platform/`` because it is shared plumbing that every
domain package depends on; it must not grow business logic.
"""

from __future__ import annotations

from mediaman.platform.storage._delete_roots import (
    _FORBIDDEN_ROOTS,
    DeletionRefused,
)
from mediaman.platform.storage.deletion import (
    Stamp,
    TrackedFilesResult,
    delete_state,
    delete_tracked_files,
    file_stamp,
    folded,
    path_on_delete_root_device,
    path_within_delete_roots,
    remove_empty_folders,
    remove_set_aside,
    same_file,
    saw_it_go,
    set_aside,
    still_on_disk,
    unavailable_folder,
)
from mediaman.platform.storage.disk_usage import (
    get_aggregate_disk_usage,
)
from mediaman.platform.storage.path_safety import (
    configured_delete_roots,
    disk_usage_allowed_roots,
    resolve_safe_readonly_path,
)

__all__ = [
    "_FORBIDDEN_ROOTS",
    "DeletionRefused",
    "Stamp",
    "TrackedFilesResult",
    "configured_delete_roots",
    "delete_state",
    "delete_tracked_files",
    "disk_usage_allowed_roots",
    "file_stamp",
    "folded",
    "get_aggregate_disk_usage",
    "path_on_delete_root_device",
    "path_within_delete_roots",
    "remove_empty_folders",
    "remove_set_aside",
    "resolve_safe_readonly_path",
    "same_file",
    "saw_it_go",
    "set_aside",
    "still_on_disk",
    "unavailable_folder",
]
