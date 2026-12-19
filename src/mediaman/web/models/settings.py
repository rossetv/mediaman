"""Settings-update payload models.

``SettingsUpdate`` is the canonical schema for the admin settings page
— every key the UI can persist must be declared here.  ``DiskThresholds``
is a smaller helper used for the per-path scanner thresholds.

``_validate_url`` lives here because ``SettingsUpdate`` is its only
caller; if a future model needs URL validation it should be promoted
to ``_common``.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from mediaman.bootstrap.validators import validate_scan_day, validate_scan_time
from mediaman.domain.ai.budget import HIGHEST as AI_BUDGET_HIGHEST
from mediaman.domain.ai.models import (
    ANTHROPIC,
    ANTHROPIC_MODELS,
    EFFORT_LEVELS,
    OPENAI,
    OPENAI_MODELS,
    current_model,
)
from mediaman.domain.ai.options import OPTIONS as AI_OPTIONS
from mediaman.domain.ai.options import PICKS_EVERY_DAYS
from mediaman.domain.library.scanner.runner import DAY_SETTING_RANGES
from mediaman.domain.mail.ses import ACCESS_KEY_ID_RE
from mediaman.domain.mail.smtp import SMTP_HOST_RE
from mediaman.platform.http.url_safety import AWS_REGION_PATTERN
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

#: How a refusal names each AI option, as the AI features card does.
_AI_OPTION_LABELS = {
    "ai_picks_per_person": "Picks for each person",
    "ai_people_per_scan": "People each time",
    "ai_refresh_every_days": "Days between refreshes",
    "ai_refreshes_per_day": "Refreshes a day",
    "ai_history_titles": "Watch history sent",
    "ai_answer_titles": "Titles in an answer",
    "ai_phrases": "Suggested phrases",
}
_PICKS_EVERY_REFUSAL = "New picks must be made daily, every 3 days or weekly"


# Keys once saved here and still sent by an older page; they are dropped, not refused.
_RETIRED_KEYS = frozenset({"server_memory_gb", "server_cores"})


def _ai_option_range(key: str) -> str:
    _, low, high = AI_OPTIONS[key]
    return f"{_AI_OPTION_LABELS[key]} must be between {low} and {high}"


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

    mailgun_domain: Annotated[str | None, Field(max_length=_HOST_MAX)] = None
    mailgun_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    mailgun_from_address: Annotated[str | None, Field(max_length=_MAX_EMAIL_LEN)] = None

    # Which provider sends email; never saved means Mailgun.
    mail_provider: Literal["mailgun", "ses", "smtp"] | None = None

    ses_region: Annotated[str | None, Field(max_length=32)] = None
    ses_access_key_id: Annotated[str | None, Field(max_length=128)] = None
    ses_secret_access_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    ses_from_address: Annotated[str | None, Field(max_length=_MAX_EMAIL_LEN)] = None

    smtp_host: Annotated[str | None, Field(max_length=_HOST_MAX)] = None
    # As text: an emptied port goes back to the one its security uses.
    smtp_port: Annotated[str | None, Field(max_length=5)] = None
    smtp_security: Literal["starttls", "tls"] | None = None
    smtp_username: Annotated[str | None, Field(max_length=_HOST_MAX)] = None
    smtp_password: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    smtp_from_address: Annotated[str | None, Field(max_length=_MAX_EMAIL_LEN)] = None

    tmdb_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    tmdb_read_token: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None

    openai_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    openai_web_search_enabled: bool | None = None
    # Allowlisted model identifier; validated by ``validate_openai_model``.
    openai_model: Annotated[str | None, Field(max_length=32)] = None
    # The same allowlist, or "" for the main model.
    openai_search_model: Annotated[str | None, Field(max_length=32)] = None
    # Whose AI answers; never saved means OpenAI.
    ai_provider: Literal["openai", "anthropic"] | None = None
    anthropic_api_key: Annotated[str | None, Field(max_length=_SECRET_MAX)] = None
    # Allowlisted like the OpenAI models: for recommendations, and for search.
    anthropic_model: Annotated[str | None, Field(max_length=32)] = None
    anthropic_search_model: Annotated[str | None, Field(max_length=32)] = None
    # How long the model thinks, for recommendations and for search: OpenAI's, then Claude's.
    ai_picks_effort: Annotated[str | None, Field(max_length=8)] = None
    ai_search_effort: Annotated[str | None, Field(max_length=8)] = None
    anthropic_picks_effort: Annotated[str | None, Field(max_length=8)] = None
    anthropic_search_effort: Annotated[str | None, Field(max_length=8)] = None
    ai_questions_per_day: int | None = None
    ai_everyone_per_day: int | None = None
    ai_monthly_budget: int | None = None
    ai_picks_per_person: int | None = None
    ai_people_per_scan: int | None = None
    ai_refresh_every_days: int | None = None
    ai_refreshes_per_day: int | None = None
    ai_picks_every_days: int | None = None
    ai_history_titles: int | None = None
    ai_answer_titles: int | None = None
    ai_phrases: int | None = None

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
    eviction_mode: Literal["on", "off"] | None = None
    keep_free_gb: Annotated[int | None, Field(ge=1, le=1000)] = None
    daily_limit_gb: Annotated[int | None, Field(ge=10, le=10000)] = None
    daily_limit_on: bool | None = None
    evict_only_recoverable: bool | None = None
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

    # The setup steps skipped for now, and whether setup was seen through to its end.
    setup_skipped: Annotated[
        list[Literal["apps", "email", "address"]] | None, Field(max_length=3)
    ] = None
    setup_finished: bool | None = None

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

    @model_validator(mode="before")
    @classmethod
    def drop_retired_keys(cls, data: object) -> object:
        """A page open since before the server's size was read from Docker still sends it."""
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in _RETIRED_KEYS}
        return data

    @field_validator(
        "plex_token",
        "sonarr_api_key",
        "radarr_api_key",
        "nzbget_password",
        "mailgun_api_key",
        "ses_secret_access_key",
        "smtp_password",
        "tmdb_api_key",
        "tmdb_read_token",
        "openai_api_key",
        "anthropic_api_key",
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
        "ses_from_address",
        "smtp_username",
        "smtp_from_address",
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

    @field_validator(
        "mail_provider",
        "smtp_security",
        "ai_provider",
        "anthropic_model",
        "anthropic_search_model",
        "ai_picks_effort",
        "ai_search_effort",
        "anthropic_picks_effort",
        "anthropic_search_effort",
        mode="before",
    )
    @classmethod
    def blank_choice_is_not_sent(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("ses_region", mode="before")
    @classmethod
    def validate_ses_region(cls, v: object) -> object:
        """A region goes into the host mediaman calls, so only an AWS region name is taken."""
        if isinstance(v, str) and v.strip():
            v = v.strip()
            if not re.fullmatch(AWS_REGION_PATTERN, v):
                raise ValueError("Amazon SES region must be an AWS region, such as eu-west-1")
        return v

    @field_validator("ses_access_key_id", mode="before")
    @classmethod
    def validate_ses_access_key_id(cls, v: object) -> object:
        if isinstance(v, str) and v.strip():
            v = v.strip()
            if not ACCESS_KEY_ID_RE.fullmatch(v):
                raise ValueError("Amazon SES access key ID must be capital letters and digits")
        return v

    @field_validator("smtp_username", mode="before")
    @classmethod
    def validate_smtp_username(cls, v: object) -> object:
        """smtplib can log in only with ASCII; the password is held to ASCII as every key is."""
        if isinstance(v, str) and not v.isascii():
            raise ValueError("SMTP user name must be ASCII letters, digits and symbols")
        return v

    @field_validator("smtp_host", mode="before")
    @classmethod
    def validate_smtp_host(cls, v: object) -> object:
        if isinstance(v, str) and v.strip():
            v = v.strip()
            if not SMTP_HOST_RE.fullmatch(v):
                raise ValueError("SMTP host must be a host name or an IP address")
        return v

    @field_validator("smtp_port", mode="before")
    @classmethod
    def validate_smtp_port(cls, v: object) -> object:
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        if isinstance(v, str) and v.strip():
            v = v.strip()
            if not v.isdigit() or not 1 <= int(v) <= 65535:
                raise ValueError("SMTP port must be a number from 1 to 65535")
        return v

    @field_validator("ses_from_address", "smtp_from_address", mode="after")
    @classmethod
    def validate_from_address(cls, v: str | None) -> str | None:
        """An address, or a name and an address as ``Name <address>``."""
        if v and v.strip():
            from email.utils import parseaddr

            from mediaman.shared.email_validation import validate_email_address

            try:
                validate_email_address(parseaddr(v)[1])
            except ValueError as exc:
                raise ValueError("From address must be an email address") from exc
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

    @field_validator(
        "openai_model",
        "openai_search_model",
        "anthropic_model",
        "anthropic_search_model",
        mode="after",
    )
    @classmethod
    def validate_model(cls, v: str | None, info: ValidationInfo) -> str | None:
        """Only a model the settings offer, so a hand-made save cannot send a provider any
        model name. "" is the OpenAI search model's "same as the main model"."""
        if v is None or (v == "" and info.field_name == "openai_search_model"):
            return v
        _reject_crlf(v)
        offered = (
            ANTHROPIC_MODELS if (info.field_name or "").startswith("anthropic") else OPENAI_MODELS
        )
        # A page opened before a model was replaced still posts the old name; save the new one.
        v = current_model(v)
        if v not in offered:
            raise ValueError(f"the model must be one of {list(offered)}")
        return v

    @field_validator(
        "ai_picks_effort",
        "ai_search_effort",
        "anthropic_picks_effort",
        "anthropic_search_effort",
        mode="after",
    )
    @classmethod
    def validate_effort(cls, v: str | None, info: ValidationInfo) -> str | None:
        """Only a level one of the provider's models takes."""
        if v is None:
            return v
        models = ANTHROPIC if (info.field_name or "").startswith("anthropic") else OPENAI
        offered = [e for e in EFFORT_LEVELS if any(e in m.efforts for m in models)]
        if v not in offered:
            raise ValueError(f"the effort must be one of {offered}")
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
        # A name too long for a file name fails with OSError, not "not found".
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError("scan_timezone is not a valid IANA timezone") from exc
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

    @field_validator("ai_monthly_budget", mode="before")
    @classmethod
    def validate_ai_monthly_budget(cls, v: object) -> object:
        """Whole dollars from 0 (no cap) to the highest; anything else names the range."""
        refusal = f"Monthly AI budget must be between 0 and {AI_BUDGET_HIGHEST} dollars"
        if isinstance(v, bool) or (isinstance(v, str) and not v.strip()):
            raise ValueError(refusal)
        if v is None:
            return v
        try:
            whole = int(str(v).strip()) if isinstance(v, str) else v
        except ValueError:
            raise ValueError(refusal) from None
        if not isinstance(whole, int) or not 0 <= whole <= AI_BUDGET_HIGHEST:
            raise ValueError(refusal)
        return whole

    @field_validator(*AI_OPTIONS, mode="before")
    @classmethod
    def emptied_ai_option_names_its_range(cls, v: object, info: ValidationInfo) -> object:
        """An emptied field is refused with the range it takes, not as a number that cannot be read."""
        if isinstance(v, str) and not v.strip():
            raise ValueError(_ai_option_range(info.field_name or ""))
        return v

    @field_validator(*AI_OPTIONS, mode="after")
    @classmethod
    def validate_ai_options(cls, v: int | None, info: ValidationInfo) -> int | None:
        if v is None:
            return v
        _, low, high = AI_OPTIONS[info.field_name or ""]
        if not (low <= v <= high):
            raise ValueError(_ai_option_range(info.field_name or ""))
        return v

    @field_validator("ai_picks_every_days", mode="before")
    @classmethod
    def validate_ai_picks_every_days(cls, v: object) -> object:
        """One of the choices the card offers, as a number or its digits; anything else is refused."""
        if v is None:
            return v
        if isinstance(v, str) and v.strip().isdigit():
            v = int(v.strip())
        if isinstance(v, bool) or v not in PICKS_EVERY_DAYS:
            raise ValueError(_PICKS_EVERY_REFUSAL)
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
