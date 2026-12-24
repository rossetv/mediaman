"""Safe filesystem path resolution for admin-controlled path inputs.

The disk-usage endpoint accepts a path string from the client.  These
helpers enforce that the resolved path sits within a known-safe root and
that no symlink in the chain points outside of it — preventing symlink
traversal from escaping the allowed tree.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

#: Conventional mount points in Docker deployments, resolved like configured roots.
_CONVENTIONAL_ROOTS = ("/media", "/data")

# The roots are read several times each scan; what is wrong with them is said once.
_said = False


def configured_delete_roots() -> list[str]:
    """The folders mediaman may delete from: ``MEDIAMAN_DELETE_ROOTS``, split on ``':'``.

    An empty list means nothing is deleted. Nothing is checked here: see ``_delete_roots``.
    """
    global _said
    value = os.environ.get("MEDIAMAN_DELETE_ROOTS", "")
    roots = [r.strip() for r in value.split(":") if r.strip()]
    if not _said and (not roots or "," in value):
        _said = True
        if "," in value:
            logger.error(
                "MEDIAMAN_DELETE_ROOTS has a ',' in it: only ':' separates folders, so ',' "
                "is read as part of a folder's name. Its value: %r",
                value,
            )
        elif value:
            logger.error("MEDIAMAN_DELETE_ROOTS names no folder, so nothing is deleted: %r", value)
        else:
            logger.info(
                "Scheduled deletion is off until MEDIAMAN_DELETE_ROOTS is set (the folders "
                "it may delete from, separated by ':')."
            )
    return roots


def disk_usage_allowed_roots() -> list[Path]:
    """Return the filesystem root paths the disk-usage endpoint may stat.

    Roots are sourced from:

    * ``configured_delete_roots``.
    * ``MEDIAMAN_DATA_DIR`` — the container data directory.
    * ``/media`` and ``/data`` — conventional mount points in Docker
      deployments.
    """
    roots: list[Path] = []

    def _try_add(raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            p = Path(raw).resolve()
        except (OSError, ValueError):
            return
        roots.append(p)

    for token in configured_delete_roots():
        _try_add(token)

    _try_add(os.environ.get("MEDIAMAN_DATA_DIR", ""))
    for token in _CONVENTIONAL_ROOTS:
        _try_add(token)
    return roots


def resolve_safe_readonly_path(raw: str, roots: list[Path]) -> Path | None:
    """Resolve *raw* and verify it is safe to **stat** (read-only callers only).

    Only for callers that merely *stat* the result (the disk-usage endpoint): the
    per-component ``is_symlink``-then-``resolve`` walk leaves a small TOCTOU
    window. A **destructive** caller must NOT use this; deletion resolves roots
    through the fd-based ``O_NOFOLLOW`` validation in
    ``mediaman.platform.storage._delete_roots``, which closes it.

    Returns the resolved ``Path``, or ``None`` if:

    * *raw* cannot be parsed as a path.
    * Any component in the chain is a symlink (blocked, not followed).
    * The resolved path is not a descendant of any allowed root.

    A swap inside the TOCTOU window must still land inside a configured root, so
    the worst case is stat data from another path under that root, not
    arbitrary file disclosure.
    """
    try:
        candidate = Path(raw)
        abs_candidate = candidate.absolute()
    except (OSError, ValueError):
        return None

    built = Path(abs_candidate.anchor)
    for part in abs_candidate.parts[1:]:
        built = built / part
        try:
            if built.is_symlink():
                return None
        except (OSError, PermissionError):
            return None

    try:
        resolved = abs_candidate.resolve()
    except (OSError, ValueError):
        return None

    for root in roots:
        if resolved == root or root in resolved.parents:
            return resolved

    return None
