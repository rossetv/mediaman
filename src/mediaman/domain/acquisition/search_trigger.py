# rationale: one cohesive concept — the reservation-token / TOCTOU throttle protocol; the
# lock discipline spans the whole file.
"""Throttle state, persistence, and trigger-decision logic for auto-triggered Arr searches.

This module is the single home for everything that governs whether and when
mediaman pokes Radarr/Sonarr to search for a stalled monitored item.

What this module owns:

* Module-level in-memory state dicts and the lock guarding them
  (sourced from ``mediaman.domain.acquisition._throttle_state``).
* Per-item and per-arr-instance backoff configuration and helpers.
* SQLite persistence to/from the ``arr_search_throttle`` table
  (sourced from ``mediaman.domain.acquisition._throttle_persistence``).
* The reconciliation pass that reaps stranded rows after a TTL.
* Inspection / reset helpers used by the UI and tests.
* ``maybe_trigger_search`` — the reservation-token locking discipline
  and the per-item throttle gate.
* ``trigger_pending_searches`` — the scheduler-driven sweep.
* ``_trigger_sonarr_partial_missing`` — the second pass for series with
  partial episode coverage, which stops searching for a series after
  ``_PARTIAL_TRIES`` tries until one of its missing episodes arrives.

State and persistence helpers are re-exported here at module level so that
``mediaman.domain.acquisition.search_trigger.<helper>`` remains a stable patch
target for tests; production calls in this file resolve them as bare names.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import requests

if TYPE_CHECKING:
    from mediaman.domain.acquisition.fetcher import ArrCard

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition._throttle_persistence import (  # noqa: F401
    _STRANDED_THROTTLE_TTL_SECONDS,
    _load_throttle_from_db,
    _save_trigger_to_db,
    forget_unwanted_throttle,
    reconcile_stranded_throttle,
    reset_search_triggers,
)
from mediaman.domain.acquisition._throttle_persistence import (
    clear_throttle as clear_throttle,
)
from mediaman.domain.acquisition._throttle_persistence import (
    get_search_info as get_search_info,
)
from mediaman.domain.acquisition._throttle_state import (  # noqa: F401
    _SEARCH_BACKOFF,
    _SEARCH_BACKOFF_BASE_SECONDS,
    _SEARCH_BACKOFF_JITTER,
    _SEARCH_BACKOFF_MAX_SECONDS,
    _arr_throttle_key,
    _last_search_trigger,
    _last_search_trigger_by_arr,
    _reservation_tokens,
    _search_count,
    _state_lock,
)
from mediaman.domain.acquisition._throttle_state import (
    _search_backoff_seconds as _search_backoff_seconds,
)
from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.fetcher import FetchResult, fetch_arr_queue_result
from mediaman.domain.acquisition.import_retry import retry_stuck_imports
from mediaman.domain.acquisition.self_care import searches_paused
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


_SEARCH_STALE_SECONDS = 5 * 60  # trigger if item has been searching > 5 min

# Per-arr-instance serialiser: don't fire more than one search per Radarr/Sonarr
# instance within this window, regardless of how many items are eligible. Caps
# fan-out to the indexer when many stuck items contend at the same moment.
_PER_ARR_THROTTLE_SECONDS = 15 * 60

# The partial-missing pass stops searching for a series after this many tries: as the backoff
# grows to a day, about ten in the first day and a half, then one a day for two weeks.
_PARTIAL_TRIES = 24
# A series missing more episodes than this is searched for whole, not episode by episode.
_EPISODE_SEARCH_MAX = 10
PARTIAL_STOPPED_ACTION = "search_stopped"


@dataclass(frozen=True, slots=True)
class _TriggerInputs:
    """The coerced, guard-cleared inputs ``maybe_trigger_search`` needs.

    Produced by ``_parse_trigger_inputs`` only when every cheap
    pre-lock guard has passed. ``now`` is captured once here and threaded
    through the lock phase and the commit phase so all three observe an
    identical timestamp.
    """

    dl_id: str
    arr_id: int
    kind: str  # "movie" or "series"
    service: str  # "radarr" or "sonarr"
    arr_throttle_key: str
    now: float


def _parse_trigger_inputs(
    item: Mapping[str, object], matched_nzb: bool, secret_key: str
) -> _TriggerInputs | None:
    """Coerce ``item`` and run the cheap pre-lock guards; return inputs or ``None``.

    Returns ``None`` (skip — do not trigger) when the item is upcoming,
    matched to an NZBGet entry, has no ``secret_key``, has no ``arr_id``,
    was added less than ``_SEARCH_STALE_SECONDS`` ago, or has an
    unrecognised ``kind``. This is the input-coercion preamble of
    ``maybe_trigger_search``; it touches no shared state and acquires no lock.
    """
    if item.get("is_upcoming"):
        return None
    if matched_nzb:
        return None
    if not secret_key:
        return None
    _arr_id_raw = item.get("arr_id")
    arr_id: int = int(_arr_id_raw) if isinstance(_arr_id_raw, int) else 0
    if not arr_id:
        return None
    _added_at_raw = item.get("added_at")
    added_at: float = float(_added_at_raw) if isinstance(_added_at_raw, (int, float)) else 0.0
    now = time.time()
    if now - added_at < _SEARCH_STALE_SECONDS:
        return None

    _dl_id_raw = item.get("dl_id")
    dl_id: str = str(_dl_id_raw) if isinstance(_dl_id_raw, str) else ""
    _kind_raw = item.get("kind")
    kind: str = str(_kind_raw) if isinstance(_kind_raw, str) else ""
    if kind not in ("movie", "series"):
        return None

    service = "radarr" if kind == "movie" else "sonarr"
    return _TriggerInputs(
        dl_id=dl_id,
        arr_id=arr_id,
        kind=kind,
        service=service,
        arr_throttle_key=_arr_throttle_key(service),
        now=now,
    )


def _commit_or_rollback_reservation(
    conn: sqlite3.Connection,
    inputs: _TriggerInputs,
    *,
    triggered: bool,
    previous_count: int,
    prev_last: float,
    my_token: str,
) -> None:
    """Phase 3: re-acquire the lock to commit the success or roll the slot back.

    The token check guards against a sibling thread that overwrote our
    reservation between phases 1 and 3 — without it, the prior
    float-equality on ``now`` could either silently no-op our rollback
    (if the sibling stamped a newer ``now``) or drop the sibling's
    reservation. With the token, we either restore our prior value or
    quietly defer to whoever beat us to the slot.
    """
    dl_id = inputs.dl_id
    now = inputs.now
    new_count: int | None
    with _state_lock:
        if triggered:
            new_count = previous_count + 1
            _search_count[dl_id] = new_count
            # Stamp the per-arr-instance fan-out cap with (now, dl_id) so the
            # next *different* eligible item on this instance is skipped in
            # phase 1 for the throttle window — capping fan-out to ONE search
            # per instance per window. Storing the dl_id lets this same item
            # keep advancing on its own backoff, while a renamed item (fresh
            # dl_id) is correctly blocked.
            _last_search_trigger_by_arr[inputs.arr_throttle_key] = (now, dl_id)
            # Successful trigger keeps the reservation timestamp;
            # the token is no longer load-bearing so drop it to
            # avoid leaking memory.
            if _reservation_tokens.get(dl_id) == my_token:
                _reservation_tokens.pop(dl_id, None)
        else:
            # Roll back the reservation only if it's still ours.
            if _reservation_tokens.get(dl_id) == my_token:
                if prev_last > 0.0:
                    _last_search_trigger[dl_id] = prev_last
                else:
                    _last_search_trigger.pop(dl_id, None)
                _reservation_tokens.pop(dl_id, None)
            new_count = None  # signals: do not persist

    # The DB write is also outside the throttle lock — SQLite
    # handles its own concurrency and we don't want to block sibling
    # workers' throttle reads on a slow disk fsync.
    if triggered and new_count is not None:
        _save_trigger_to_db(conn, dl_id, now, new_count)


def maybe_trigger_search(
    conn: sqlite3.Connection,
    item: Mapping[str, object],
    matched_nzb: bool,
    secret_key: str = "",
    searched: set[tuple[str, int]] | None = None,
) -> None:
    """Trigger a Radarr/Sonarr search for a stalled item, with throttling.

    ``secret_key`` is required for decrypting the stored Radarr/Sonarr API
    key. When not supplied (empty string) the search is skipped, for
    callers that don't hold a key.

    Does nothing when:
    - item is upcoming (Radarr/Sonarr correctly won't search for it)
    - item is matched to an NZBGet entry (actively downloading)
    - item was added less than 5 minutes ago
    - a search was triggered for the same dl_id within its per-item backoff
    - ANY search was triggered for the same arr instance within the last 15
      minutes (the per-arr-instance fan-out cap)
    - secret_key is empty
    - the item's film or show is in *searched*, the ``(service, id)`` of those already
      searched for in this pass; one searched for here is added to it

    Locking: the guards and the DB read run before the lock, so a slow SQLite
    read for one dl_id cannot stall every other item's throttle check. Under the
    lock only the in-memory throttle check and slot reservation run; the
    Radarr/Sonarr call runs outside it, so a slow upstream cannot starve other
    workers. Each attempt holds a unique reservation token, and rollback after a
    failure compares tokens, not timestamps, so it cannot undo a sibling's fresh
    reservation. ``_commit_or_rollback_reservation`` re-takes the lock to record
    the result and persists it on success.
    """
    inputs = _parse_trigger_inputs(item, matched_nzb, secret_key)
    if inputs is None:
        return
    dl_id, arr_id, kind, now = inputs.dl_id, inputs.arr_id, inputs.kind, inputs.now
    if searched is not None and (inputs.service, arr_id) in searched:
        return

    # Phase 0: warm-up DB read — done OUTSIDE the lock so a slow SQLite
    # query for one dl_id can't serialise every other dl_id's throttle
    # check across all workers.
    persisted = _load_throttle_from_db(conn, dl_id)
    if persisted is None:
        # Unread is not "never searched": after a restart nothing in memory says otherwise.
        return
    persisted_epoch, persisted_count = persisted

    # Phase 1: reserve the slot under the lock. Treat *now* as the
    # speculative trigger timestamp so concurrent siblings see the slot
    # taken; we'll roll this back if the network call ultimately fails.
    # ``my_token`` uniquely identifies this attempt so rollback can
    # detect a sibling thread having overwritten the reservation in the
    # meantime — comparing the token rather than float-equality on the
    # timestamp means a sibling's newer reservation is never silently
    # nuked by our rollback.
    my_token = uuid.uuid4().hex
    with _state_lock:
        # Per-arr-instance fan-out cap: if a *different* item on this arr
        # instance fired within _PER_ARR_THROTTLE_SECONDS, skip — this bounds 50
        # stuck movies to ONE Radarr search per window rather than 50
        # simultaneous MoviesSearch commands hammering the indexer. The stored
        # dl_id is checked so the *same* item is NOT blocked here — it still
        # advances along its own per-item backoff below (a renamed item presents
        # a fresh dl_id and so is correctly blocked). Best-effort in-process
        # state; see _last_search_trigger_by_arr.
        arr_last_epoch, arr_last_dl_id = _last_search_trigger_by_arr.get(
            inputs.arr_throttle_key, (0.0, "")
        )
        if arr_last_dl_id != dl_id and now - arr_last_epoch < _PER_ARR_THROTTLE_SECONDS:
            return
        last = _last_search_trigger.get(dl_id, 0.0)
        previous_count = _search_count.get(dl_id, 0)
        if persisted_epoch > last:
            # Another worker (or an earlier process) poked this dl_id more recently
            # than our memory says — honour the newer persisted timestamp, while
            # keeping an even fresher in-memory one. This also warms the cache on a
            # cold start.
            last = persisted_epoch
            _last_search_trigger[dl_id] = persisted_epoch
        if persisted_count > previous_count:
            # Restore count so the "Searched N×" UI hint doesn't reset
            # every time the process restarts.
            _search_count[dl_id] = persisted_count
            previous_count = persisted_count
        if now - last < _search_backoff_seconds(previous_count, dl_id, last):
            return
        # Reserve: bump the in-memory marker and stamp our token so a
        # sibling worker sees this slot as recently triggered. If the
        # network call fails we roll this back to *prev_last* in
        # _commit_or_rollback_reservation — but only if the token still matches.
        prev_last = last
        _last_search_trigger[dl_id] = now
        _reservation_tokens[dl_id] = my_token

    # Phase 2: outside the lock, do the network call.
    triggered = False
    try:
        builders = {"radarr": build_radarr_from_db, "sonarr": build_sonarr_from_db}
        client = builders[inputs.service](conn, secret_key)
        if client is None:
            return
        episode_ids = item.get("episode_ids")
        if kind == "movie":
            client.search_movie(arr_id)
        elif isinstance(episode_ids, list) and episode_ids:
            client.send_command({"name": "EpisodeSearch", "episodeIds": episode_ids})
        else:
            client.search_series(arr_id)
        triggered = True
        if searched is not None:
            searched.add((inputs.service, arr_id))
        # Late import: ``_deep_links`` lives in the ``mediaman.domain.downloads.queue`` package
        # whose ``__init__`` imports ``maybe_trigger_search`` from this module,
        # so a top-level import here would cycle.
        from mediaman.domain.downloads.queue.classify import (
            _format_next_attempt,
        )

        logger.info(
            "Triggered search for stalled item %s (n=%d, %s)",
            dl_id,
            previous_count + 1,
            _format_next_attempt(_search_backoff_seconds(previous_count + 1, dl_id, now)),
        )
    except (
        SafeHTTPError,
        requests.RequestException,
        ArrError,
        sqlite3.Error,
        ConfigDecryptError,
    ):
        logger.warning("Failed to trigger search for %s", dl_id, exc_info=True)
    finally:
        # Phase 3: re-acquire the lock to commit or roll back, then persist.
        _commit_or_rollback_reservation(
            conn,
            inputs,
            triggered=triggered,
            previous_count=previous_count,
            prev_last=prev_last,
            my_token=my_token,
        )


def trigger_pending_searches(conn: sqlite3.Connection, secret_key: str) -> None:
    """Poke Radarr/Sonarr to search for every monitored-but-missing item.

    Called from the APScheduler on a fixed interval so items don't sit in
    "searching" indefinitely when nobody's got the /downloads page open.

    Two passes:

    1. Iterate everything ``fetch_arr_queue`` surfaces — covers every
       Radarr movie with no file, and every Sonarr series with zero
       episode files.
    2. Hit Sonarr's ``wanted/missing`` endpoint to catch series that
       already have *some* episodes and are missing others — these are
       filtered out of pass 1 by the ``episodeFileCount > 0`` guard in
       ``fetch_arr_queue``.

    Reuses the per-item throttle and ``arr_id == 0`` gate inside
    ``maybe_trigger_search``, so already-queued items and
    recently-searched items are skipped automatically. Then the search
    counts of what neither pass found are forgotten, and last the
    requesters of what is still searching or was given up are mailed.

    Args:
        conn: Open SQLite connection with ``row_factory`` set to
            ``sqlite3.Row``.
        secret_key: Application secret used to decrypt stored Radarr/Sonarr
            API keys.

    While the engine is on, it searches, retries and gives up by itself: nothing is asked of
    Radarr or Sonarr, and only the requesters of what the engine still searches for, or gave
    up on, are mailed.
    """
    if arr_or_engine.engine_on():
        _mail_engine_requesters(conn, secret_key)
        return
    fetched: FetchResult | None
    try:
        fetched = fetch_arr_queue_result(conn, secret_key, steady=False)
    except (
        SafeHTTPError,
        requests.RequestException,
        ArrError,
        sqlite3.Error,
        ConfigDecryptError,
    ):
        logger.warning("trigger_pending_searches: failed to fetch arr queue", exc_info=True)
        fetched = None
    arr_items = fetched.cards if fetched is not None else []

    # Each film or show is searched for once in a pass, whichever path comes to it first; the
    # stuck imports go first, as removing a download that will not import comes before a search.
    searched: set[tuple[str, int]] = set()
    try:
        retry_stuck_imports(conn, secret_key, arr_items, searched)
    except Exception:  # rationale: scheduler must survive a failed retry pass
        logger.warning("import retry: pass failed", exc_info=True)

    # A service whose library is nearly full could not import what a search finds.
    paused = searches_paused(conn)
    if paused:
        logger.info("search.paused_low_disk services=%s", ",".join(sorted(paused)))
    now = time.time()
    for item in arr_items:
        if item["dl_id"].partition(":")[0] not in paused:
            maybe_trigger_search(
                conn, item, matched_nzb=False, secret_key=secret_key, searched=searched
            )
        try:
            maybe_auto_abandon(conn, secret_key, item=item, now=now)
        except Exception:  # rationale: scheduler must survive a single bad row
            logger.warning(
                "auto-abandon: skipped %s due to error", item.get("dl_id"), exc_info=True
            )

    missing: set[str] | None = None
    try:
        if "sonarr" not in paused:
            missing = _trigger_sonarr_partial_missing(conn, arr_items, secret_key, searched)
    except (
        SafeHTTPError,
        requests.RequestException,
        ArrError,
        sqlite3.Error,
        ConfigDecryptError,
    ):
        logger.warning(
            "trigger_pending_searches: sonarr partial-missing pass failed",
            exc_info=True,
        )

    if fetched is not None:
        _forget_unwanted(conn, fetched, missing)

    # Late import: the downloads package imports this module.
    from mediaman.domain.downloads.request_updates import send_request_updates

    try:
        send_request_updates(conn, secret_key, arr_items, now=now)
    except Exception:  # rationale: a mail failing must not fail the search pass
        logger.warning("request updates: pass failed", exc_info=True)


def _mail_engine_requesters(conn: sqlite3.Connection, secret_key: str) -> None:
    """Mail the requesters of what the engine still searches for, and of what it gave up on;
    nobody while it is starting, when it cannot tell."""
    # Late import: the downloads package imports this module.
    from mediaman.domain.downloads.request_updates import engine_cards, send_request_updates

    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable:
        return
    if engine is None:
        return
    try:
        cards = engine_cards(engine, now_utc().date())
        send_request_updates(conn, secret_key, cards, now=time.time())
    except Exception:  # rationale: a mail failing must not fail the scheduler's pass
        logger.warning("request updates: pass failed", exc_info=True)


def _forget_unwanted(
    conn: sqlite3.Connection, fetched: FetchResult, sonarr_missing: set[str] | None
) -> None:
    """Forget the searches of what Radarr and Sonarr no longer search for, from whole answers
    alone: of Sonarr, its series with episodes missing too, *sonarr_missing*, None when unknown."""
    for service, more in (("Radarr", set[str]()), ("Sonarr", sonarr_missing)):
        if more is None or service in fetched.unreachable:
            continue
        prefix = f"{service.lower()}:"
        wanted = {card["dl_id"] for card in fetched.cards if card["dl_id"].startswith(prefix)}
        forget_unwanted_throttle(conn, service.lower(), wanted | more)


def _trigger_sonarr_partial_missing(
    conn: sqlite3.Connection,
    arr_items: list[ArrCard],
    secret_key: str,
    searched: set[tuple[str, int]] | None = None,
) -> set[str] | None:
    """Search for the missing episodes of Sonarr series that have some, by EpisodeSearch where
    they are few, else SeriesSearch.

    Dedupes against series already handled by the main pass via
    ``arr_id`` and against *searched*, and reuses the ``sonarr:{title}`` dl_id format so the
    per-item throttle recognises the same series across passes. A series tried
    ``_PARTIAL_TRIES`` times is no longer searched for, which History says, until one of the
    episodes it missed then arrives.

    Returns the dl_ids of every series with episodes missing, or None
    where Sonarr is not set up.
    """
    sonarr_client = build_sonarr_from_db(conn, secret_key)
    if sonarr_client is None:
        return None

    already_poked = {
        item.get("arr_id")
        for item in arr_items
        if item.get("kind") == "series" and item.get("arr_id")
    }
    missing = sonarr_client.get_missing_episodes()
    stopped = _stopped_partials(conn)
    _forget_partials(conn, stopped.keys() - missing.keys())

    # Cheap pre-filter on the per-arr-instance fan-out cap: this pass only ever
    # builds *fresh* ``sonarr:{title}`` dl_ids (series the main pass didn't
    # cover), so if Sonarr fired any search within the window the inner
    # ``maybe_trigger_search`` would skip every one of them anyway (different
    # dl_id within the window). Short-circuit the searches rather than building
    # synthetic items only to have them all gated. This also closes the
    # title-rename bypass: a renamed series presents a fresh dl_id, but the
    # instance-level window still gates it.
    now = time.time()
    with _state_lock:
        arr_last_epoch, _ = _last_search_trigger_by_arr.get(_arr_throttle_key("sonarr"), (0.0, ""))
    if now - arr_last_epoch >= _PER_ARR_THROTTLE_SECONDS:
        for series_id, (title, episode_ids) in missing.items():
            if series_id in already_poked:
                continue
            dl_id = f"sonarr:{title}"
            if not _partial_due(conn, series_id, dl_id, title, episode_ids, stopped):
                continue
            maybe_trigger_search(
                conn,
                {
                    "kind": "series",
                    "dl_id": dl_id,
                    "arr_id": series_id,
                    "is_upcoming": False,
                    "added_at": 0.0,
                    "episode_ids": sorted(episode_ids)
                    if len(episode_ids) <= _EPISODE_SEARCH_MAX
                    else [],
                },
                matched_nzb=False,
                secret_key=secret_key,
                searched=searched,
            )
    return {f"sonarr:{title}" for title, _ids in missing.values()}


def _stopped_partials(conn: sqlite3.Connection) -> dict[int, frozenset[int]]:
    """The series the partial-missing pass stopped searching for, with the episodes then missing."""
    stopped: dict[int, frozenset[int]] = {}
    for series_id, text in conn.execute("SELECT series_id, missing FROM arr_partial_stopped"):
        try:
            ids = json.loads(text)
        except ValueError:
            ids = []
        stopped[series_id] = frozenset(i for i in ids if isinstance(i, int))
    return stopped


def _forget_partials(conn: sqlite3.Connection, series_ids: Collection[int]) -> None:
    if series_ids:
        with conn:
            conn.executemany(
                "DELETE FROM arr_partial_stopped WHERE series_id=?", [(i,) for i in series_ids]
            )


def _partial_due(
    conn: sqlite3.Connection,
    series_id: int,
    dl_id: str,
    title: str,
    episode_ids: list[int],
    stopped: Mapping[int, frozenset[int]],
) -> bool:
    """Whether the partial-missing pass may search for *series_id*, missing *episode_ids*.

    Not while it is stopped and none of the episodes it missed then has arrived: once one
    has, its tries count from none again. Not once it has been tried ``_PARTIAL_TRIES`` times:
    it is stopped then, which is logged and said to History.
    """
    if series_id in stopped:
        if not stopped[series_id] - set(episode_ids):
            return False
        _forget_partials(conn, [series_id])
        clear_throttle(conn, dl_id)
        logger.info("search.partial_resumed series_id=%d title=%s", series_id, title)
        return True
    loaded = _load_throttle_from_db(conn, dl_id)
    if loaded is None:
        return False
    with _state_lock:
        tries = max(loaded[1], _search_count.get(dl_id, 0))
    if tries < _PARTIAL_TRIES:
        return True
    count = len(episode_ids)
    episodes = f"{count} episode{'' if count == 1 else 's'}" if count else "the missing episodes"
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO arr_partial_stopped (series_id, missing, stopped_at)"
            " VALUES (?, ?, ?)",
            (series_id, json.dumps(sorted(episode_ids)), now_utc().isoformat()),
        )
        log_audit(
            conn,
            dl_id,
            PARTIAL_STOPPED_ACTION,
            f"Still can’t find {episodes} of '{title}' after 2 weeks. Stopped searching;"
            " mediaman searches again when one of them arrives",
        )
    logger.info(
        "search.partial_stopped series_id=%d title=%s tries=%d episodes=%d",
        series_id,
        title,
        tries,
        count,
    )
    return False
