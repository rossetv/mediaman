"""Settings-update payload models.

``SettingsUpdate`` is the canonical schema for the admin settings page
— every key the UI can persist must be declared here.  ``DiskThresholds``
is a smaller helper used for the per-path scanner thresholds.

``_validate_url`` lives here because ``SettingsUpdate`` is its only
caller; if a future model needs URL validation it should be promoted
to ``_common``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from mediaman.bootstrap.validators import validate_scan_day, validate_scan_time
from mediaman.scanner.runner import DAY_SETTING_RANGES
from mediaman.web.repository.search_assist import DAILY_LIMITS

from ._common import (
    _ALLOWED_URL_SCHEMES,
    _HOST_MAX,
    _MAX_EMAIL_LEN,
    _SECRET_MAX,
    _URL_MAX,
    _reject_crlf,
    _validate_api_key,
)


def _validate_url(v: str | None) -> str | None:
    """Validate that *v* is an http(s) URL with no CR/LF injection.

    Returns ``None`` if *v* is ``None`` or an empty string, to allow
    callers to clear a URL field. CR/LF rejection is applied before the
    scheme check so a header-injection attempt is never silently
    normalised away.
    """
    if v is None or v == "":
        return v
    _reject_crlf(v)
    if len(v) > 2048:
        raise ValueError("URL must not exceed 2048 characters")
    from urllib.parse import urlparse

    try:
        parsed = urlparse(v)
    except ValueError as exc:
        raise ValueError(f"invalid URL: {exc}") from exc
    if parsed.scheme not in _ALLOWED_URL_SCHEMES:
        raise ValueError(f"URL scheme must be http or https, got {parsed.scheme!r}")
    if not parsed.netloc:
        raise ValueError("URL must include a host")
    return v


# Field -> (label on the Settings page, lowest, highest), matching the min and
# max the page's inputs offer.
_DAY_SETTING_LABELS = {
    "min_age_days": "Minimum age",
    "inactivity_days": "Watch inactivity",
    "grace_days": "Grace period",
}
_DAY_SETTING_BOUNDS: dict[str, tuple[str, int, int]] = {
    key: (label, *DAY_SETTING_RANGES[key]) for key, label in _DAY_SETTING_LABELS.items()
}


class DiskThresholds(BaseModel):
    """Per-path disk-space warning thresholds, expressed as integer percentages.

    Keys are filesystem paths (e.g. ``"/media"``); values are the usage
    percentage (0–100) at which a warning should be surfaced.

    ``max_length=64`` on the ``thresholds`` dict caps the number of
    libraries an admin can configure in one request — an admin
    typically tracks 5–10 libraries; 64 is a generous bound that still
    refuses a payload of millions of bogus paths designed to OOM the
    JSON parser.
    """

    model_config = ConfigDict(extra="forbid")

    thresholds: dict[str, int] = Field(default_factory=dict, max_length=64)

    @field_validator("thresholds")
    @classmethod
    def validate_thresholds(cls, v: dict[str, int]) -> dict[str, int]:
        for path, pct in v.items():
            _reject_crlf(path)
            if not isinstance(pct, int) or not (0 <= pct <= 100):
                raise ValueError(f"threshold for {path!r} must be an integer in 0–100, got {pct!r}")
        return v


class SettingsUpdate(BaseModel):
    """Full settings update — every key the UI can persist must be declared here.

    ``extra="forbid"`` means an unknown key from the client raises HTTP 422
    rather than being silently dropped. This makes schema drift visible
    immediately instead of causing silent data loss on save.

    All string fields are validated for CR/LF injection (header-injection
    defence) and have a per-field length cap.  Secret fields (API keys,
    tokens, passwords) are additionally restricted to ASCII printable
    characters via ``_validate_api_key``.  URL fields must use http(s)
    and must have a host component (``_validate_url``).
    """

    model_config = ConfigDict(extra="forbid")

    plex_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    plex_public_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    plex_token: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    plex_libraries: Annotated[
        list[Annotated[str, Field(max_length=_HOST_MAX)]] | None,
        Field(max_length=128),
    ] = None

    sonarr_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    sonarr_public_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    sonarr_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    radarr_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    radarr_public_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    radarr_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    nzbget_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    nzbget_public_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    nzbget_username: Annotated[str | None, Field(max_length=128)] = None
    nzbget_password: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    # A read-only Docker socket proxy, for each app's CPU and memory on Activity. Optional.
    docker_proxy_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    # The server's size, for Activity: Plex gives its memory only as a share. Optional; empty
    # leaves it unset.
    server_memory_gb: Annotated[str | None, Field(max_length=16)] = None
    server_cores: Annotated[str | None, Field(max_length=16)] = None

    mailgun_domain: Annotated[str | None, Field(max_length=_HOST_MAX)] = None
    mailgun_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    mailgun_from_address: Annotated[str | None, Field(max_length=_MAX_EMAIL_LEN)] = None

    tmdb_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    tmdb_read_token: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    openai_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    openai_web_search_enabled: bool | None = None
    # Allowlisted model identifier; validated by ``validate_openai_model``.
    openai_model: Annotated[str | None, Field(max_length=32)] = None
    ai_questions_per_day: int | None = None
    ai_everyone_per_day: int | None = None

    omdb_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    base_url: Annotated[str | None, Field(max_length=_URL_MAX)] = None
    # ``scan_day`` is a short weekday token ("mon") or a comma list of them;
    # the 16-char cap refuses an oversized payload before the token check.
    scan_day: Annotated[str | None, Field(max_length=16)] = None
    # ``scan_time`` is a HH:MM clock value; 16 chars accommodates the
    # broadest variant without admitting garbage.
    scan_time: Annotated[str | None, Field(max_length=16)] = None
    # IANA zone names go up to ~30 chars (e.g. ``America/Argentina/
    # ComodRivadavia``).  64 is a generous cap.
    scan_timezone: Annotated[str | None, Field(max_length=64)] = None
    library_sync_interval: int | None = None
    min_age_days: int | None = None
    inactivity_days: int | None = None
    grace_days: int | None = None
    dry_run: bool | None = None
    suggestions_enabled: bool | None = None

    # rationale: ``disk_thresholds`` is stored as a JSON dict keyed by Plex
    # library id, whose value is a ``{"path": str, "threshold": int}`` config.
    # See ``scanner/runner.py`` for the canonical consumer.  We type the
    # field as ``dict[str, Any]`` and validate the shape in
    # ``validate_disk_thresholds`` below — Pydantic's structural typing
    # would otherwise reject the nested dict at parse time.
    # max_length=256 caps the number of entries; a real Plex install
    # has at most a few dozen libraries, so 256 is generous while still
    # refusing an OOM-aimed payload of millions of bogus keys.
    disk_thresholds: Annotated[dict[str, Any] | None, Field(max_length=256)] = None

    auto_abandon_enabled: bool | None = None
    import_retry_enabled: bool | None = None
    # The downloads folder as Radarr and Sonarr name it, which mediaman sees at the same path;
    # "" leaves downloads untouched on disk.
    import_fix_folder: Annotated[str | None, Field(max_length=512)] = None

    # Where Keep me signed in works: any network, the same network only, or not offered.
    keep_signed_in: Literal["anywhere", "same_network", "off"] | None = None

    # Never stored or read: a settings page left open from an earlier version still sends them.
    older_tvs_enabled: bool | None = None
    older_tvs_http: bool | None = None
    tv_address: str | None = None
    google_cast_enabled: bool | None = None

    @field_validator(
        "plex_url",
        "plex_public_url",
        "sonarr_url",
        "sonarr_public_url",
        "radarr_url",
        "radarr_public_url",
        "nzbget_url",
        "nzbget_public_url",
        "docker_proxy_url",
        "base_url",
        mode="before",
    )
    @classmethod
    def validate_url_fields(cls, v: object) -> object:
        if isinstance(v, str):
            return _validate_url(v)
        return v

    @field_validator("server_memory_gb", "server_cores", mode="before")
    @classmethod
    def validate_server_size(cls, v: object, info: ValidationInfo) -> object:
        """A whole number of cores from 1 to 1024, or GB of memory from 1 to 4096; empty
        unsets it."""
        if v is None:
            return v
        text = str(v).strip()
        if not text:
            return ""
        cores = info.field_name == "server_cores"
        try:
            n = int(text) if cores else float(text)
        except ValueError:
            n = 0
        high = 1024 if cores else 4096
        if not (1 <= n <= high):
            what = "Server cores must be a whole number" if cores else "Server memory must be GB"
            raise ValueError(f"{what} from 1 to {high}")
        return str(n if cores else round(n, 1)).removesuffix(".0")

    @field_validator(
        "plex_token",
        "sonarr_api_key",
        "radarr_api_key",
        "nzbget_password",
        "mailgun_api_key",
        "tmdb_api_key",
        "tmdb_read_token",
        "openai_api_key",
        "omdb_api_key",
        mode="before",
    )
    @classmethod
    def validate_api_key_fields(cls, v: object) -> object:
        if isinstance(v, str):
            return _validate_api_key(v)
        return v

    @field_validator(
        "scan_day",
        "scan_time",
        "nzbget_username",
        "mailgun_domain",
        "mailgun_from_address",
        "plex_libraries",
        mode="before",
    )
    @classmethod
    def validate_plain_string_fields(cls, v: object) -> object:
        if isinstance(v, str):
            _reject_crlf(v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    _reject_crlf(item)
        return v

    @field_validator("scan_day", "scan_time", mode="before")
    @classmethod
    def blank_schedule_field_is_not_sent(cls, v: object) -> object:
        """The page sends a cleared input as "", which must keep the stored value, not fail the save."""
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("scan_day", mode="after")
    @classmethod
    def validate_scan_day_field(cls, v: str | None) -> str | None:
        """Refuse a day the scheduler cannot parse, which would keep it down at the next start."""
        return None if v is None else validate_scan_day(v)

    @field_validator("scan_time", mode="after")
    @classmethod
    def validate_scan_time_field(cls, v: str | None) -> str | None:
        """Refuse a time the scheduler cannot parse, which would keep it down at the next start."""
        if v is not None:
            validate_scan_time(v)
        return v

    @field_validator("openai_model", mode="before")
    @classmethod
    def validate_openai_model(cls, v: object) -> object:
        """Restrict ``openai_model`` to the allowlisted identifiers.

        Defence-in-depth: the settings page renders a fixed ``<select>``
        with these options, but the API must reject anything else so
        a hand-crafted POST cannot smuggle an arbitrary model string into
        the OpenAI client.
        """
        if v is None or v == "":
            return v
        if not isinstance(v, str):
            raise ValueError("openai_model must be a string")
        _reject_crlf(v)
        from mediaman.services.openai.client import OPENAI_MODELS

        if v not in OPENAI_MODELS:
            raise ValueError(f"openai_model must be one of {list(OPENAI_MODELS)}")
        return v

    @field_validator("import_fix_folder", mode="before")
    @classmethod
    def validate_import_fix_folder(cls, v: object) -> object:
        """An absolute folder other than the root, without ".." in it, or "" for none."""
        if v is None:
            return v
        if not isinstance(v, str):
            raise ValueError("import_fix_folder must be a string")
        v = v.strip()
        if not v:
            return ""
        _reject_crlf(v)
        parts = v.split("/")
        if not v.startswith("/") or "\x00" in v or ".." in parts or not v.strip("/"):
            raise ValueError("import_fix_folder must be an absolute folder path, not /")
        return v.rstrip("/")

    @field_validator("scan_timezone", mode="before")
    @classmethod
    def validate_timezone(cls, v: object) -> object:
        if v is None:
            return v
        if not isinstance(v, str) or not v.strip():
            raise ValueError("scan_timezone must be a non-empty string")
        _reject_crlf(v)
        try:
            import zoneinfo

            zoneinfo.ZoneInfo(v)
        except KeyError as exc:
            # ZoneInfoNotFoundError is a subclass of KeyError; catching
            # KeyError alone covers both the "zone not found" case and the
            # underlying dict-lookup failure inside the zoneinfo machinery.
            raise ValueError(f"scan_timezone {v!r} is not a valid IANA timezone") from exc
        return v

    @field_validator("library_sync_interval", mode="before")
    @classmethod
    def validate_library_sync_interval(cls, v: object) -> object:
        """Bound library_sync_interval to 0–1440 minutes (0 = disabled, max = 1 day).

        The dropdown in ``_sec_general.html`` writes this value in minutes
        (matching how ``bootstrap/scheduling.py`` consumes it as
        ``sync_interval_minutes``), so the bound is in minutes, the unit
        the rest of the codebase uses.
        """
        if v is None:
            return v
        if not isinstance(v, (int, str, bytes)):
            raise ValueError("library_sync_interval must be an integer")
        try:
            iv = int(v)
        except (TypeError, ValueError) as exc:
            raise ValueError("library_sync_interval must be an integer") from exc
        if not (0 <= iv <= 1440):
            raise ValueError("library_sync_interval must be between 0 and 1440 minutes")
        return iv

    @field_validator(*_DAY_SETTING_BOUNDS, mode="before")
    @classmethod
    def emptied_day_setting_names_its_range(cls, v: object, info: ValidationInfo) -> object:
        """An emptied field is refused with the range it takes, not as a number that cannot be read."""
        if isinstance(v, str) and not v.strip():
            label, low, high = _DAY_SETTING_BOUNDS[info.field_name or ""]
            raise ValueError(f"{label} must be between {low} and {high} days")
        return v

    @field_validator(*_DAY_SETTING_BOUNDS, mode="after")
    @classmethod
    def validate_day_settings(cls, v: int | None, info: ValidationInfo) -> int | None:
        """Bound the cleanup day settings to the range the Settings page offers.

        The message names the setting and its range because the page shows it
        as the reason a save was refused.
        """
        if v is None:
            return v
        label, low, high = _DAY_SETTING_BOUNDS[info.field_name or ""]
        if not (low <= v <= high):
            raise ValueError(f"{label} must be between {low} and {high} days")
        return v

    @field_validator(*DAILY_LIMITS, mode="after")
    @classmethod
    def validate_daily_limits(cls, v: int | None, info: ValidationInfo) -> int | None:
        if v is None:
            return v
        _, highest = DAILY_LIMITS[info.field_name or ""]
        if not (0 <= v <= highest):
            raise ValueError(f"{info.field_name} must be between 0 and {highest}")
        return v

    @field_validator("disk_thresholds", mode="before")
    @classmethod
    def validate_disk_thresholds(cls, v: object) -> object:
        """Validate the nested ``{lib_id: {"path": str, "threshold": int}}`` shape.

        Keys are Plex library ids (string-coerced from the integer ids
        Plex returns).  Each entry is a dict with a string ``path`` and
        an integer ``threshold`` in 0–100 (where 0 = scan unconditionally,
        matching the scanner's "fail open" semantics).  Empty values are
        permitted to model "unset" — the user might have selected the
        library but not yet typed a path.
        """
        if v is None:
            return v
        if not isinstance(v, dict):
            raise ValueError("disk_thresholds must be a JSON object")
        if len(v) > 256:
            raise ValueError("disk_thresholds must not contain more than 256 entries")
        for lib_id, cfg in v.items():
            if not isinstance(lib_id, str):
                raise ValueError("disk_thresholds keys must be strings")
            _reject_crlf(lib_id)
            if cfg is None:
                continue
            if not isinstance(cfg, dict):
                raise ValueError(
                    f"disk_thresholds entry for library {lib_id!r} must be an object "
                    "with 'path' and 'threshold' keys"
                )
            path = cfg.get("path")
            if path is not None:
                if not isinstance(path, str):
                    raise ValueError(
                        f"disk_thresholds path for library {lib_id!r} must be a string"
                    )
                _reject_crlf(path)
            threshold = cfg.get("threshold")
            if threshold is not None and threshold != "":
                try:
                    pct_int = int(threshold)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"disk_thresholds threshold for library {lib_id!r} must be an integer"
                    ) from exc
                if not (0 <= pct_int <= 100):
                    raise ValueError(
                        f"disk_thresholds threshold for library {lib_id!r} "
                        "must be between 0 and 100"
                    )
        return v
