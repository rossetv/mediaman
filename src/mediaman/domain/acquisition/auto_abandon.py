"""Auto-abandon escalation policy for long-stalled monitored items.

When a monitored Radarr/Sonarr item has been sitting in `searching` state
beyond ``_AUTO_ABANDON_AFTER_SECONDS`` (14 days), and the operator has
enabled the ``auto_abandon_enabled`` setting, this module unmonitors it
and emits a ``sec:auto_abandon.fired`` audit row. The audit row makes a
compromised-settings attack discoverable after the fact.

The policy logic and its audit guarantees are isolated here, separate
from the trigger-decision state machine in
``mediaman.domain.acquisition.search_trigger`` (which calls
``maybe_auto_abandon`` per item).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

import requests

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.build import build_sonarr_from_db
from mediaman.domain.acquisition.state import missing_episodes
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import security_event
from mediaman.shared.settings_reader import get_bool_setting

logger = logging.getLogger(__name__)

# How long an item has to sit in `searching` state before the manual Abandon
# button appears in the queue UI. Time-based (clock = item.searching_since) so the
# threshold is independent of how often the page is polled.
_ABANDON_BUTTON_VISIBLE_AFTER_SECONDS = 10 * 3600  # 10 h

# When auto-abandon is enabled in settings, items searching for longer than this
# get unmonitored automatically.
_AUTO_ABANDON_AFTER_SECONDS = 14 * 86_400  # 14 d

# Refuse to abandon anything whose release date isn't at least this far in
# the past. Coming-soon items naturally have no copies on indexers; movies
# released a week ago might still be propagating. Only items released
# meaningfully long ago should ever count as "stuck" rather than "fresh".
_AUTO_ABANDON_RELEASE_GRACE_SECONDS = 30 * 86_400  # 30 d


@dataclass(frozen=True, slots=True)
class _AbandonDecision:
    """The parsed, guard-cleared inputs an abandon branch needs.

    Produced by ``_should_auto_abandon`` only when every guard has
    passed; carries the values the movie/series branches would otherwise
    re-parse from the raw ``item`` mapping.
    """

    dl_id: str
    arr_id: int
    searching_for_seconds: int


def _parse_season_number(ep: object) -> int:
    """Return *ep*'s ``season_number`` as an int, or 0 if absent/non-numeric.

    ``item["episodes"]`` is typed ``Mapping[str, object]`` and is untrusted
    here, so a malformed ``season_number`` (missing, ``None``, or a
    non-numeric string) must not raise — it is treated as season 0 (which
    the caller filters out) rather than aborting the whole abandon for the
    item via the scheduler's outer handler.
    """
    if not isinstance(ep, dict):
        return 0
    raw = ep.get("season_number")
    if isinstance(raw, bool):  # bool is an int subclass — exclude explicitly
        return 0
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return 0
    return 0


def _should_auto_abandon(
    conn: sqlite3.Connection, item: Mapping[str, object], now: float
) -> _AbandonDecision | None:
    """Run the auto-abandon guard cascade; return parsed inputs or ``None``.

    Returns ``None`` (skip — do not abandon) when any guard fails: the
    setting is off, the item is upcoming, its release date is unknown or
    too recent, its ``searching_since`` is missing, it hasn't been searching long
    enough, or ``dl_id``/``arr_id`` are missing. Otherwise returns the
    parsed ``_AbandonDecision``.
    """
    if not get_bool_setting(conn, "auto_abandon_enabled", default=False):
        return None
    if item.get("is_upcoming"):
        # Movies/series the user sees under "Coming soon" — Radarr/Sonarr
        # correctly won't find indexer matches yet, and abandoning them
        # would silently unmonitor something the user is actively waiting
        # for.
        return None
    _released_at_raw = item.get("released_at")
    released_at: float = (
        float(_released_at_raw) if isinstance(_released_at_raw, (int, float)) else 0.0
    )
    if released_at <= 0.0:
        # Release date unknown — be conservative and never abandon. The
        # alternative (assuming "released long ago") would mistakenly
        # unmonitor coming-soon entries whose dates haven't been filled
        # in by metadata providers yet.
        return None
    if now - released_at < _AUTO_ABANDON_RELEASE_GRACE_SECONDS:
        # Too fresh: NZBs/torrents may still be propagating. Auto-abandon
        # is meant to clean up genuinely stuck items, not bin recent
        # releases that just haven't surfaced yet.
        return None
    # Not added_at: an old title re-monitored today has only just begun its search.
    _since_raw = item.get("searching_since")
    since: float = float(_since_raw) if isinstance(_since_raw, (int, float)) else 0.0
    if since <= 0.0:
        # No reliable timestamp — treat as unknown age and skip rather than
        # immediately abandoning (now - 0.0 ≈ 1.7e9 s, way past any threshold).
        return None
    if now - since < _AUTO_ABANDON_AFTER_SECONDS:
        return None

    _dl_id_raw = item.get("dl_id")
    dl_id: str = str(_dl_id_raw) if isinstance(_dl_id_raw, str) else ""
    _arr_id_raw = item.get("arr_id")
    arr_id: int = int(_arr_id_raw) if isinstance(_arr_id_raw, int) else 0
    if not dl_id or not arr_id:
        return None

    return _AbandonDecision(dl_id=dl_id, arr_id=arr_id, searching_for_seconds=int(now - since))


def _abandon_movie_with_audit(
    conn: sqlite3.Connection,
    secret_key: str,
    decision: _AbandonDecision,
    item: Mapping[str, object],
) -> None:
    """Emit the audit row, abandon the movie, then close the requests for it.

    SECURITY: ``security_event`` is called *strictly before* the
    destructive ``abandon_movie`` so the trail records the policy firing
    even if Radarr is down — see the module docstring.
    """
    # Late import breaks the otherwise-circular dependency between
    # auto_abandon and the abandon service (which itself imports
    # clear_throttle from the throttle module).
    from mediaman.domain.downloads.abandon import abandon_movie

    # Audit BEFORE the abandon call so the trail records the policy
    # firing even if Radarr is down. Pass actor="" so the row is
    # marked as a system-driven (not admin-triggered) event.
    security_event(
        conn,
        event="auto_abandon.fired",
        actor="",
        ip="",
        detail={
            "dl_id": decision.dl_id,
            "arr_id": decision.arr_id,
            "service": "radarr",
            "kind": "movie",
            "searching_for_seconds": decision.searching_for_seconds,
        },
    )
    result = abandon_movie(conn, secret_key, arr_id=decision.arr_id, dl_id=decision.dl_id)
    if result.succeeded:
        _close_requests(conn, item, None)


def _close_requests(
    conn: sqlite3.Connection, item: Mapping[str, object], seasons: list[int] | None
) -> None:
    """Close the requests of what was just abandoned and owe them their "couldn't find it"
    mail, which the search pass sends; nothing here can undo the abandon."""
    from mediaman.domain.downloads.request_updates import close_given_up

    try:
        close_given_up(conn, item, seasons)
    except Exception:  # rationale: the abandon has happened; its requests must not undo it
        logger.warning(
            "auto-abandon: could not close the requests for %s", item.get("dl_id"), exc_info=True
        )


def _stuck_seasons(
    conn: sqlite3.Connection, secret_key: str, decision: _AbandonDecision
) -> list[int]:
    """Return the monitored season numbers with an aired episode missing, sorted.

    A season still to air is not stuck, and Specials are monitored on purpose: both stay
    monitored, as the Abandon dialog leaves them by default. Returns ``[]`` when Sonarr is
    not configured, the series cannot be read or does not show zero episode files, so the
    caller skips the abandon rather than guessing seasons.
    """
    client = build_sonarr_from_db(conn, secret_key)
    if client is None:
        return []
    try:
        series = client.get_series_by_id(decision.arr_id)
    except (SafeHTTPError, requests.RequestException, ArrError):
        logger.warning("auto-abandon: could not read seasons for %s", decision.dl_id, exc_info=True)
        return []
    # The list-time check is a snapshot; only abandon when Sonarr still shows
    # no files. Missing or malformed statistics count as unknown, not zero.
    stats = series.get("statistics")
    files = stats.get("episodeFileCount") if isinstance(stats, dict) else None
    if isinstance(files, bool) or not isinstance(files, int) or files != 0:
        logger.info(
            "auto-abandon: skipping %s, Sonarr does not show zero episode files (%r)",
            decision.dl_id,
            files,
        )
        return []
    seasons_raw = series.get("seasons")
    if not isinstance(seasons_raw, list):
        return []
    return sorted(
        s["seasonNumber"]
        for s in seasons_raw
        if isinstance(s, dict)
        and s.get("monitored")
        and isinstance(s.get("seasonNumber"), int)
        and not isinstance(s.get("seasonNumber"), bool)
        and s["seasonNumber"] > 0
        and missing_episodes(s) > 0
    )


def _abandon_series_with_audit(
    conn: sqlite3.Connection,
    secret_key: str,
    decision: _AbandonDecision,
    item: Mapping[str, object],
) -> None:
    """Emit the audit row, abandon the series' stuck seasons, then close the requests for them.

    A series with none (only specials, or nothing aired missing) is skipped.
    SECURITY: ``security_event`` is called *strictly before* the destructive
    ``abandon_seasons`` — see the module docstring.
    """
    # Late import breaks the otherwise-circular dependency between
    # auto_abandon and the abandon service (which itself imports
    # clear_throttle from the throttle module).
    from mediaman.domain.downloads.abandon import abandon_seasons

    # Filter season 0 (specials): Sonarr uses S00 for specials, and
    # ``abandon_seasons`` would otherwise unmonitor every special when
    # all queue rows happen to be specials. Specials are typically opt-in
    # monitored separately — we never want to auto-unmonitor them.
    _episodes_raw = item.get("episodes")
    _episodes: list[object] = list(_episodes_raw) if isinstance(_episodes_raw, list) else []
    if _episodes:
        seasons = sorted({n for n in (_parse_season_number(ep) for ep in _episodes) if n > 0})
    else:
        # A series still searching has no queue rows to read seasons from.
        seasons = _stuck_seasons(conn, secret_key, decision)
    if not seasons:
        return
    security_event(
        conn,
        event="auto_abandon.fired",
        actor="",
        ip="",
        detail={
            "dl_id": decision.dl_id,
            "arr_id": decision.arr_id,
            "service": "sonarr",
            "kind": "series",
            "seasons": seasons,
            "searching_for_seconds": decision.searching_for_seconds,
        },
    )
    result = abandon_seasons(
        conn,
        secret_key,
        series_id=decision.arr_id,
        season_numbers=seasons,
        dl_id=decision.dl_id,
    )
    if result.succeeded:
        _close_requests(conn, item, result.succeeded)


def maybe_auto_abandon(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    item: Mapping[str, object],
    now: float,
) -> None:
    """Auto-unmonitor *item* if it has been searching beyond the time threshold.

    Driven by the boolean ``auto_abandon_enabled`` setting (default off).
    Time clock is ``item["searching_since"]``, matching the manual Abandon button's
    visibility threshold. A series with only specials to fetch, or with no aired
    episode missing, is skipped; a season still to air stays monitored.

    Release-date guard: items the user can see in the "Coming soon" section
    (``is_upcoming``) and items whose release is too recent to plausibly
    have stalled (``released_at`` within
    ``_AUTO_ABANDON_RELEASE_GRACE_SECONDS``) are never abandoned. When
    the release date is unknown (``released_at`` is 0) we also skip — we'd
    rather leave a search running than mistakenly bin a coming-soon item
    whose Radarr/Sonarr metadata simply hasn't filled in dates yet.

    Abandons via the same service entry-points the manual button uses, so
    semantics (throttle clear, partial-failure behaviour, logging) are
    identical. The guard cascade lives in ``_should_auto_abandon``;
    each branch emits its ``security_event`` audit row *before* the
    destructive abandon call.
    """
    decision = _should_auto_abandon(conn, item, now)
    if decision is None:
        return

    if item.get("kind") == "movie":
        _abandon_movie_with_audit(conn, secret_key, decision, item)
        return
    _abandon_series_with_audit(conn, secret_key, decision, item)
