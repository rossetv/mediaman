"""Shared infrastructure — SSRF-safe HTTP client, rate-limit infrastructure, path safety, and storage.

Sub-packages: ``http`` (DNS-pinning, retry, streaming, SafeHTTPClient),
``storage`` (TOCTOU-hardened file deletion), ``path_safety``
(allowlist parsing and containment checks), ``settings_reader``
(settings-row fetch + decryption helpers), ``url_safety`` (outbound URL
validation guard).

The outbound URL guard honours ``MEDIAMAN_STRICT_EGRESS=1`` (env) /
``strict_egress=True`` (per call): in the default permissive mode loopback
and RFC1918 are allowed for self-hosted LAN services; strict mode refuses
them. The metadata-IP / link-local / IPv6-ULA / unspecified deny-list is
always on.

Allowed dependencies: Python standard library, ``mediaman.crypto``; must NOT
import from ``mediaman.web``, ``mediaman.scanner``, or ``mediaman.services.arr``.

Forbidden patterns: do not add business logic here — this package supplies
primitives that every other service package depends on.

Public surface
--------------
The package ``__init__.py`` is the public surface.  All callers
**must** import from ``mediaman.services.infra`` directly:

    >>> from mediaman.services.infra import get_string_setting, SafeHTTPError

Reaching past this surface into sub-modules
(``mediaman.services.infra.settings_reader``, ``mediaman.services.infra.http``,
etc.) couples callers to implementation detail and is a code-review blocker.
The only exception is a site with an explicit ``# rationale:`` comment
explaining why the public surface cannot satisfy the requirement.
"""

from __future__ import annotations

from mediaman.services.infra.http import (
    SafeHTTPClient,
    SafeHTTPError,
    no_answer,
)
from mediaman.services.infra.path_safety import (
    disk_usage_allowed_roots,
    parse_delete_roots_env,
    resolve_safe_readonly_path,
)
from mediaman.services.infra.settings_reader import (
    ConfigDecryptError,
    get_bool_setting,
    get_int_setting,
    get_media_path,
    get_setting,
    get_string_setting,
)
from mediaman.services.infra.storage import (
    DeletionRefused,
    TrackedFilesResult,
    delete_tracked_files,
    get_aggregate_disk_usage,
    get_directory_size,
    get_disk_usage_for_paths,
    is_same_disk,
    path_on_delete_root_device,
    path_within_delete_roots,
    remove_empty_folders,
)
from mediaman.services.infra.url_safety import (
    PINNED_EXTERNAL_HOSTS,
    SSRFRefused,
    allowed_outbound_hosts,
    is_safe_outbound_url,
    resolve_safe_outbound_url,
)

__all__ = [
    "PINNED_EXTERNAL_HOSTS",
    "ConfigDecryptError",
    "DeletionRefused",
    "SSRFRefused",
    "SafeHTTPClient",
    "SafeHTTPError",
    "TrackedFilesResult",
    "allowed_outbound_hosts",
    "delete_tracked_files",
    "disk_usage_allowed_roots",
    "get_aggregate_disk_usage",
    "get_bool_setting",
    "get_directory_size",
    "get_disk_usage_for_paths",
    "get_int_setting",
    "get_media_path",
    "get_setting",
    "get_string_setting",
    "is_safe_outbound_url",
    "is_same_disk",
    "no_answer",
    "parse_delete_roots_env",
    "path_on_delete_root_device",
    "path_within_delete_roots",
    "remove_empty_folders",
    "resolve_safe_outbound_url",
    "resolve_safe_readonly_path",
]
