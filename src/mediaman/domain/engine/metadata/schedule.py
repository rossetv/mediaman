"""When a stored series or movie is due for a metadata refresh.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
src/NzbDrone.Core/Tv/ShouldRefreshSeries.cs and src/NzbDrone.Core/Movies/ShouldRefreshMovie.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

Both answers are pure: they take stored values and ``now``. Times are ISO 8601 strings, as
the store keeps them; one that cannot be read makes the title due, as upstream does on any error.
Unlike upstream, a series with an episode airing (or just aired) within 48 hours is due every
hour, so a fresh title or air date lands soon. A movie has no stored status, so its release
window is worked out from its digital and physical dates: with neither yet out it is announced or
in cinemas, and due.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

_ENDED = frozenset({"ended", "canceled", "cancelled"})
_TBA = "TBA"


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def series_due(
    last_refreshed_at: str | None,
    status: str | None,
    episodes: Iterable[Mapping[str, Any]],
    now: datetime,
) -> bool:
    """True when the series should be refreshed now.

    Each episode needs ``season_number``, ``air_date_utc`` and ``title``.
    """
    try:
        if not last_refreshed_at:
            return True
        last = _parse(last_refreshed_at)
        assert last is not None
        if last < now - timedelta(days=30):
            return True

        aired: list[datetime] = []
        for ep in episodes:
            air = _parse(ep["air_date_utc"])
            if air is None:
                continue
            aired.append(air)
            if ep["season_number"] > 0 and air < now and ep["title"] == _TBA:
                return True

        if last < now - timedelta(hours=1) and any(
            abs(a - now) <= timedelta(hours=48) for a in aired
        ):
            return True

        if last >= now - timedelta(hours=6):
            return False
        if (status or "").lower() not in _ENDED:
            return True
        return bool(aired) and max(aired) > now - timedelta(days=30)
    except (ValueError, TypeError, KeyError):
        return True


def movie_due(
    last_refreshed_at: str | None,
    digital_date: str | None,
    physical_date: str | None,
    now: datetime,
) -> bool:
    """True when the movie should be refreshed now."""
    try:
        if not last_refreshed_at:
            return True
        last = _parse(last_refreshed_at)
        assert last is not None
        if last < now - timedelta(days=180):
            return True
        if last >= now - timedelta(hours=12):
            return False

        digital, physical = _parse(digital_date), _parse(physical_date)
        home = [d for d in (digital, physical) if d is not None]
        if any(d <= now for d in home):
            # Released: due while the home release is under 30 days old.
            return min(d for d in home if d <= now) >= now - timedelta(days=30)
        # Announced, or in cinemas: the dates may still move.
        return True
    except (ValueError, TypeError, KeyError):
        return True
