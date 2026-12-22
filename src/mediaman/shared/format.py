"""Shared formatting helpers.

Byte sizes, relative time strings, and ISO-timestamp normalisation in a
single place so callers don't drift across subtle variants.

Stdlib only (json, re, datetime), no I/O, no imports from other mediaman
modules.  parse_iso_utc, imported from mediaman.shared.time, is the only
intra-package import.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

from mediaman.shared.time import now_utc
from mediaman.shared.time import parse_iso_utc as parse_iso_utc

_AUDIT_TITLE_RE = re.compile(
    r"^Deleted(?: \(recovered\))?[: ]+['\"]?(.+?)['\"]?(?:\s+by\s+.+?)?(?:\s+\[rk:.*\])?$"
)
# Only this wording carries a "— reason" tail; a title may itself hold an em dash.
_AUDIT_NOT_DELETED_RE = re.compile(r"^Not deleted(?: yet)?:\s+(.+?)\s+\u2014\s+.*$")
_AUDIT_RK_RE = re.compile(r"\[rk:([^\]]+)\]")

#: Hard cap on the length of a string fed to _AUDIT_TITLE_RE.
#: The non-greedy ``(.+?)`` followed by optional groups can exhibit
#: O(n^2) backtracking on long inputs, so we cap before matching to
#: keep the worst case bounded. 256 chars covers every legitimate
#: media title and a tag block by a wide margin.
_AUDIT_TITLE_MAX_INPUT = 256


def log_snippet(text: str, limit: int = 200) -> str:
    """*text* from another server as one line of printable characters for a log message, at
    most *limit* long."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


_ADDRESS_RE = re.compile(r"[\w.+-]+(?:@|%40)[\w.-]+", re.IGNORECASE)


def mask_addresses(text: str) -> str:
    """*text* with every address in it masked, plain or URL-encoded (``%40``), in any case."""
    return _ADDRESS_RE.sub(lambda m: mask_email(re.sub("%40", "@", m.group(), flags=re.I)), text)


def mask_email(address: str | None) -> str:
    """*address* for a log message: its first letter and its domain, ``"a***@example.com"``."""
    if not address:
        return ""
    local, at, domain = address.rpartition("@")
    return f"{local[:1]}***@{domain}" if at and local else "***"


def title_from_audit_detail(detail: str | None, *, strict: bool = False) -> str:
    """Extract a media title from an ``audit_log.detail`` string.

    Handles both formats produced by the application:

    * ``"Deleted: Some Title [rk:123]"`` — scanner engine
    * ``"Deleted 'Some Title' by admin [rk:123]"`` — library route

    Returns ``"Unknown"`` only when *detail* is empty. When *detail* is
    non-empty but does not match either pattern, the (length-capped) input
    is echoed back unchanged — a best-effort title is more useful to the
    storage panel and newsletter than a generic placeholder for a row that simply
    used an unrecognised wording.

    ``"Not deleted: A \u2014 B \u2014 reason"`` yields ``"A"``: the text is ambiguous, so the
    title ends at the first dash.

    With ``strict=True`` an unrecognised wording returns ``"Unknown"`` instead of the echo.

    Long inputs are truncated to _AUDIT_TITLE_MAX_INPUT before
    matching to bound the regex worst case; a malformed audit row
    cannot trigger pathological backtracking.
    """
    if not detail:
        return "Unknown"
    capped = detail if len(detail) <= _AUDIT_TITLE_MAX_INPUT else detail[:_AUDIT_TITLE_MAX_INPUT]
    m = _AUDIT_NOT_DELETED_RE.match(capped) or _AUDIT_TITLE_RE.match(capped)
    if m:
        return m.group(1)
    return "Unknown" if strict else capped


def rk_from_audit_detail(detail: str | None) -> str | None:
    """Extract the ``plex_rating_key`` from an ``[rk:...]`` tag in a detail string.

    Returns ``None`` if *detail* is empty or contains no ``[rk:…]`` tag.
    """
    if not detail:
        return None
    m = _AUDIT_RK_RE.search(detail)
    return m.group(1) if m else None


def ensure_tz(dt: datetime | None) -> datetime:
    """Return *dt* in UTC, treating naive datetimes as UTC.

    Every authoritative source of datetimes in mediaman now produces
    UTC: PlexAPI's ``viewedAt`` is built with ``tz=timezone.utc``, the
    scanner uses ``datetime.now(timezone.utc).isoformat()`` for
    ``added_at``, and Radarr/Sonarr emit ISO timestamps that
    parse_iso_utc already treats as UTC when no offset is
    present.

    A naive input is *not* treated as local time: that would silently
    shift timestamps by the local UTC offset and disagree with
    parse_iso_utc's naive-as-UTC convention. Both helpers apply one
    rule: "naive is UTC".

    A ``None`` input returns the current UTC time.
    """
    if dt is None:
        return now_utc()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def format_bytes(n: int | None) -> str:
    """Return a human-readable byte-count string (e.g. ``"1.3 GB"``).

    Renders one decimal below 100 and whole numbers above, drops a trailing
    ``.0``, and handles negative / None inputs gracefully. A value that rounds
    to 1024 of a unit is said in the next one: ``"1 GB"``, never ``"1024 MB"``.
    """
    if not n or n <= 0:
        return "0 B"
    units = (
        ("B", 1),
        ("KB", 1 << 10),
        ("MB", 1 << 20),
        ("GB", 1 << 30),
        ("TB", 1 << 40),
        ("PB", 1 << 50),
    )
    i = max((k for k, (_, threshold) in enumerate(units) if n >= threshold), default=0)
    if i == 0:
        return f"{n} B"
    text = _one_place(n / units[i][1])
    if float(text) >= 1024 and i < len(units) - 1:
        i += 1
        text = _one_place(n / units[i][1])
    return f"{text} {units[i][0]}"


def _one_place(value: float) -> str:
    text = f"{value:.1f}" if value < 100 else f"{value:.0f}"
    return text.removesuffix(".0")


def timeleft_seconds(timeleft: object) -> int | None:
    """Seconds in Radarr's or Sonarr's "[d.]hh:mm:ss"; None for anything else."""
    if not isinstance(timeleft, str) or not timeleft:
        return None
    days, _, clock = (
        timeleft.rpartition(".") if "." in timeleft.split(":")[0] else ("", "", timeleft)
    )
    parts = clock.split(":")
    if len(parts) != 3:
        return None
    try:
        hours, mins, secs = (int(p) for p in parts)
        return int(days or 0) * 86400 + hours * 3600 + mins * 60 + secs
    except ValueError:
        return None


def minutes_left(seconds: float) -> int:
    """Whole minutes in *seconds* of a download's time left, as a clock counts them: 0 under a minute."""
    return int(max(0, seconds) // 60)


def time_left(minutes: int) -> str:
    """*minutes* left as mediaman says it everywhere: "<1m left", "20 min left",
    "1 h left", "1 h 5 min left"."""
    if minutes < 1:
        return "<1m left"
    if minutes < 60:
        return f"{minutes} min left"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest} min left" if rest else f"{hours} h left"


#: English month names — used to keep formatted dates locale-stable
#: even when the host's ``LC_TIME`` is set to something else. ``strftime``
#: honours the system locale by default which would render the same
#: timestamp differently across hosts (e.g. "1 abr 2026" on a Spanish
#: locale, breaking deterministic output the newsletter relies on).
_ENGLISH_MONTH_FULL = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_ENGLISH_MONTH_ABBR = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def format_day_month(dt: datetime, *, long_month: bool = False) -> str:
    """Format *dt* as a day-month-year string without the ``%-d`` platform gotcha.

    ``%-d`` (GNU strftime extension for zero-strip) works on Linux but
    raises ``ValueError`` on Windows and some BSD platforms.  This helper
    builds the day component manually and uses an internal English
    month-name table, so it is safe and locale-stable everywhere.

    The internal month table sidesteps ``strftime``'s locale awareness:
    on a host with a non-English ``LC_TIME``, ``%b`` / ``%B`` would
    render the month in the host's language and break newsletters
    rendered for English-speaking readers.

    Args:
        dt: A datetime instance (aware or naive).
        long_month: When ``True``, use the full month name (e.g. ``"April"``);
            when ``False`` (default), use the abbreviated form (e.g. ``"Apr"``).

    Examples:
        ``format_day_month(dt)``          → ``"1 Apr 2026"``
        ``format_day_month(dt, long_month=True)`` → ``"1 April 2026"``
    """
    table = _ENGLISH_MONTH_FULL if long_month else _ENGLISH_MONTH_ABBR
    return f"{dt.day} {table[dt.month - 1]} {dt.year}"


def normalise_media_type(raw: str | None) -> str:
    """Normalise a raw media-type string to ``"movie"``, ``"tv"``, or ``"anime"``.

    Season rows (``tv_season``, ``anime_season``, ``season``) map to their show's type.
    Returns ``"movie"`` for any unrecognised or empty input.
    """
    if not raw:
        return "movie"
    lower = raw.strip().lower()
    if lower in ("tv", "show", "series"):
        return "tv"
    if lower in ("tv_season", "season"):
        return "tv"
    if lower in ("anime", "anime_season"):
        return "anime"
    return "movie"


def media_type_badge(media_type: str | None) -> tuple[str, str]:
    """Return ``(badge_class, type_label)`` for a media-type string.

    Encapsulates the ``{"movie": "badge-movie", ...}.get(...)`` dict that
    was repeated in kept.py, dashboard.py, and history.py.

    Returns:
        A tuple ``(badge_class, type_label)`` where both are non-empty strings.
    """
    mt = normalise_media_type(media_type)
    badge = {"movie": "badge-movie", "tv": "badge-tv", "anime": "badge-anime"}.get(
        mt, "badge-movie"
    )
    return badge, mt.upper()


def calendar_days_until(target: datetime, now: datetime) -> int:
    """UTC calendar days from *now* to *target*; negative once *target*'s date has passed.

    Calendar days, not elapsed time, so the count agrees with the date shown beside it:
    0 means later today, 1 means tomorrow.
    """
    return (target.astimezone(UTC).date() - now.astimezone(UTC).date()).days


def relative_day_label(
    target: datetime,
    *,
    now: datetime,
    today: str = "today",
    tomorrow: str = "tomorrow",
    future: Callable[[int], str],
    past: Callable[[int], str] | None = None,
) -> str:
    """Render *target* relative to *now* as a short English phrase.

    Callers supply the label producers.  ``future(days)`` produces the
    label for "in N days"; ``past`` (optional) for "N days ago".  When
    ``past`` is ``None``, past dates collapse to the ``today`` label —
    a passed-deadline still renders as "Expires today" / "Deletes today".
    """
    delta = calendar_days_until(target, now)
    if delta == 1:
        return tomorrow
    if delta > 0:
        return future(delta)
    # delta <= 0 from here. A past date renders via ``past`` when one was
    # supplied; otherwise (and for delta == 0) it collapses to ``today``.
    # Testing ``past is None`` here narrows the type for the call below
    # without a runtime ``assert``.
    if delta < 0 and past is not None:
        return past(-delta)
    return today


def days_ago(value: str | None) -> str:
    """Return a human-readable "N days ago" string for an ISO timestamp.

    Returns ``""`` for unparseable or missing inputs, ``"today"`` for
    zero-day deltas, ``"yesterday"`` for one-day deltas, otherwise
    ``"N days ago"``.
    """
    dt = parse_iso_utc(value)
    if dt is None:
        return ""
    delta = (now_utc() - dt).days
    if delta <= 0:
        return "today"
    if delta == 1:
        return "yesterday"
    return f"{delta} days ago"


def clamp_progress(size: int, sizeleft: int) -> int:
    """Compute integer progress percentage from size/sizeleft, clamped to [0, 100].

    Returns 0 when ``size`` is 0 (avoids division by zero and meaningless 100% on
    empty payloads). Only a download with nothing left is 100: the last part of one
    stays at 99, as 100 is read as done.
    """
    if size <= 0:
        return 0
    done = max(0, min(100, round((1 - sizeleft / size) * 100)))
    return min(done, 99) if sizeleft > 0 else done
