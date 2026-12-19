"""Safe filesystem path resolution for admin-controlled path inputs.

The disk-usage endpoint accepts a path string from the client.  These
helpers enforce that the resolved path sits within a known-safe root and
that no symlink in the chain points outside of it — preventing symlink
traversal from escaping the allowed tree.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

#: Conventional mount points in Docker deployments, resolved like configured roots.
_CONVENTIONAL_ROOTS = ("/media", "/data")


def parse_delete_roots_env(env_val: str, *, quiet: bool = False) -> list[str]:
    """Parse ``MEDIAMAN_DELETE_ROOTS`` using the canonical colon/comma rules.

    The canonical separator is ``':'`` (PATH-style).  A ``','`` separator
    is accepted with a deprecation warning.  Mixed separators are accepted
    but logged as an error because they almost always indicate a
    misconfiguration.

    Returns the list of non-empty stripped path strings.  An empty list means
    the env var was set but yielded no usable paths.

    Single source of truth for separator handling — both the disk-usage
    path and the deletion path go through here.

    ``quiet=True`` skips the separator warnings for read-only callers.
    """
    if not env_val:
        return []
    has_colon = ":" in env_val
    has_comma = "," in env_val
    if has_comma and not quiet:
        logger.warning(
            "MEDIAMAN_DELETE_ROOTS uses ',' separator — this is deprecated. "
            "Use ':' (PATH-style) instead; see .env.example."
        )
    if has_comma and has_colon and not quiet:
        logger.error(
            "MEDIAMAN_DELETE_ROOTS contains both ':' and ',' separators — "
            "this is almost certainly a mistake.  Pick one (':' preferred) and retry."
        )
    return [r.strip() for r in re.split(r"[:,]", env_val) if r.strip()]


def disk_usage_allowed_roots() -> list[Path]:
    """Return the filesystem root paths the disk-usage endpoint may stat.

    Roots are sourced from:

    * ``MEDIAMAN_DELETE_ROOTS`` — colon-separated list of paths (same env var
      used by the scanner; commas accepted for legacy installs with a warning).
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

    for token in parse_delete_roots_env(os.environ.get("MEDIAMAN_DELETE_ROOTS") or ""):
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
    ``mediaman.services.infra.storage._delete_roots``, which closes it.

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
