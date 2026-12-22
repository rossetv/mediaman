"""The download queue, what is coming up, cancelling and trying again, for the web and for tools.

An Admin sees every download, a Viewer only what they asked for. Cancel and retry are for an
Admin. Each item carries a ``job_ref``, an opaque string only this module makes and reads.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import cast

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.build import build_nzbget_from_db
from mediaman.domain.acquisition.fetcher._base import is_film_id
from mediaman.domain.acquisition.import_retry import try_again
from mediaman.domain.downloads import coming_up as upcoming
from mediaman.domain.downloads import requested, strip
from mediaman.domain.downloads.abandon import (
    AbandonResult,
    abandon_movie,
    abandon_seasons,
    abandon_series,
)
from mediaman.domain.downloads.format import build_item
from mediaman.domain.downloads.nzbget import NzbgetError
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    build_downloads_response,
    downloads_subtitle,
)
from mediaman.domain.downloads.queue.from_engine import is_engine_id, key_of, ref_of
from mediaman.domain.downloads.queue.items import DownloadsResponse
from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    AlreadyImporting,
    Engine,
    EngineError,
    EngineUnavailable,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_utc
from mediaman.web.routes.download import drop_arr_cache
from mediaman.web.routes.downloads_strip import current, kind_of, known_year, tmdb_id_of

logger = logging.getLogger(__name__)

_WAITING_STATES = frozenset({"queued", "finding_copy", "searching", "stuck"})

_BUILT_LOCK = threading.Lock()
_built_generation = 0


def built_generation() -> int:
    """Which build of the queue is current: a build held from an earlier one is stale."""
    with _BUILT_LOCK:
        return _built_generation


def forget_built() -> None:
    """Say that what was just done to an item has changed the queue, so the one the pages hold
    is stale, and so is any build still under way."""
    global _built_generation
    with _BUILT_LOCK:
        _built_generation += 1


# rationale: which items an admin had tried again, by retry key and when; kept in the process,
# as a restart only puts off saying so. Guarded by _RETRY_LOCK.
_RETRY_PENDING: dict[str, float] = {}
_RETRY_LOCK = threading.Lock()
# A build that began before the click may still show the item stopped.
_RETRY_GRACE_S = 60.0


def mark_retry_pending(items: list[dict[str, object]], *, complete: bool) -> None:
    """Say on each item whether an admin has had it tried again and it has not yet changed: it
    is still stuck and mediaman has not stopped on it again. Once it has, or is out of the
    queue, it is no longer waited for."""
    now = time.monotonic()
    with _RETRY_LOCK:
        waiting: set[str] = set()
        for item in items:
            key = item.get("retry_key")
            since = _RETRY_PENDING.get(key) if isinstance(key, str) else None
            fresh = since is not None and now - since < _RETRY_GRACE_S
            pending = since is not None and item.get("state") == "needs_attention"
            pending = pending and (fresh or not item.get("stopped"))
            item["retry_pending"] = pending
            if pending and isinstance(key, str):
                waiting.add(key)
        if complete:
            for key in [k for k in _RETRY_PENDING if k not in waiting]:
                del _RETRY_PENDING[key]


#: What a title still searched for says of a try for another copy that brought none, by how
#: its search ended.
_NO_COPY = {
    "none_found": "No other copy found yet",
    "none_taken": "No other copy found yet",
    "grab_failed": "Another copy couldn’t be fetched yet",
    "unavailable": "No indexer could be searched: not answering, or at its daily limit",
    "not_fetched": "A copy was found, but the indexer didn’t hand it over",
    "client_busy": "A copy was found, but too many downloads are waiting for NZBGet",
    "error": "The search for another copy failed",
}


#: How long the row of a replacement asked for again goes on saying how that ended.
_SAID_FOR = timedelta(hours=24)


#: How a search ends that found nothing to take the place of the file there.
_NOTHING_BETTER = frozenset({"none_found", "none_taken", "nothing_wanted", "not_wanted"})


def _other_copy(conn: sqlite3.Connection, key: TitleKey, *, replacing: bool = False) -> str:
    """What a row says of a try for another copy of the title: ``looking``, words for one that
    brought none, or "" for nothing to say."""
    found = search_state.other_copy(conn, key.kind, key.tmdb_id) or ""
    if found == "looking":
        return found
    if replacing and found in _NOTHING_BETTER:
        return "No better copy was found"
    return _NO_COPY.get(found, "")


def other_copy_rows(
    conn: sqlite3.Connection, items: list[dict[str, object]]
) -> list[dict[str, object]]:
    """A row for each title whose replacement a person asked another copy of, while *items*
    has none for it: with no file missing, the queue lists nothing of it."""
    if engine_mode() != "on":
        return []
    listed = {key_of(i) for i in items if is_engine_id(str(i.get("id") or ""))}
    rows = []
    since = (now_utc() - _SAID_FOR).isoformat()
    for found in state.replacements_asked_again(conn, since):
        key = TitleKey(found["kind"], found["tmdb_id"])
        said = "" if key in listed else _other_copy(conn, key, replacing=True)
        if not said:
            continue
        listed.add(key)  # one row a title, however many of its replacements were asked again
        media = "movie" if key.kind == "movie" else "series"
        row = build_item(
            dl_id=f"engine:replace-{key.kind}-{key.tmdb_id}",
            title=found["title"],
            media_type=media,
            poster_url="",
            state="searching",
            progress=0,
            eta="",
            size_done="",
            size_total="",
            kind=media,
        )
        rows.append(
            {
                **row,
                "tmdb_id": key.tmdb_id,
                "other_copy": said,
                "other_copy_hint": "The file you have stays",
            }
        )
    return rows


def mark_other_copy(conn: sqlite3.Connection, items: list[dict[str, object]]) -> None:
    """Say on each title the engine is searching for how a try for another copy of it stands:
    ``other_copy`` is ``looking``, or in words that none was had."""
    for item in items:
        if not is_engine_id(str(item.get("id") or "")) or item.get("state") != "searching":
            continue
        key = key_of(item)
        said = "" if key is None else _other_copy(conn, key)
        if said:
            item["other_copy"] = said


class JobError(Exception):
    """A job action that cannot be done. *code* is one of: not_allowed, gone, ambiguous,
    unavailable, invalid, changed, not_cancellable, not_retryable, failed."""

    def __init__(self, code: str, message: str, *, result: AbandonResult | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.result = result


def _require_admin(role: str) -> None:
    if role != "admin":
        raise JobError("not_allowed", "Only an admin can do that.")


def _mint(item: dict[str, object]) -> str:
    raw = json.dumps([str(item["id"]), item.get("arr_id") or 0], separators=(",", ":"))
    return "job_" + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _open(job_ref: str) -> tuple[str, int]:
    try:
        body = job_ref.removeprefix("job_")
        parts = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        parts = None
    if (
        isinstance(parts, list)
        and len(parts) == 2
        and isinstance(parts[0], str)
        and isinstance(parts[1], int)
        and not isinstance(parts[1], bool)
    ):
        return parts[0], parts[1]
    raise JobError("invalid", "That is not a download this tool gave out.")


def _former_id(item: dict[str, object]) -> str | None:
    dl_id, title = str(item["id"]), str(item["title"])
    return f"radarr:{title}" if is_film_id(dl_id, title) else None


def _is_shown_as(item: dict[str, object], dl_id: str) -> bool:
    """Whether *item* is the title a page showed as *dl_id*: a film by its TMDB id, which stays
    with it when it is renamed, and anything else by its id. Radarr and Sonarr hand a number
    out again once reinstalled, so that alone does not tell."""
    item_id = str(item["id"])
    _, has_number, tmdb_id = dl_id.rpartition("#")
    if dl_id.startswith("radarr:") and has_number and tmdb_id.isdecimal():
        return is_film_id(item_id, str(item["title"])) and item_id.endswith(f"#{tmdb_id}")
    return item_id == dl_id


def find_item(
    payload: DownloadsResponse, dl_id: str, arr_id: int | None
) -> dict[str, object] | None:
    """The item of a freshly built *payload* that a page showed as *dl_id*: with *arr_id*, the one
    of that number that is still the same title; without, the one with the dl_id, which of a film
    may be the one it had when films had none of their own. None when there is none while every
    service answered; raises ambiguous for more than one title, unavailable when none is found
    while a service is unreachable."""
    items = [*payload.get("queue", []), *payload.get("upcoming", [])]
    if hero := payload.get("hero"):
        items.append(hero)
    if arr_id:
        found = [i for i in items if i.get("arr_id") == arr_id and _is_shown_as(i, dl_id)]
    else:
        found = [i for i in items if dl_id in (i["id"], _former_id(i))]
    if len({item.get("arr_id") for item in found}) > 1:
        raise JobError(
            "ambiguous", "More than one title has this name. Reload the page and try again."
        )
    if found:
        return found[0]
    if payload.get("outage") == arr_or_engine.STARTING:
        raise JobError("unavailable", arr_or_engine.STARTING)
    if not payload.get("unreachable"):
        # The whole queue was read, though a service is in trouble: it is gone.
        return None
    if (outage := payload.get("outage")) and payload.get("refused"):
        raise JobError("unavailable", f"{outage}. Check its details in Settings.")
    if outage:
        raise JobError("unavailable", f"{outage} right now. Try again later.")
    return None


def _lookup(conn: sqlite3.Connection, secret_key: str, job_ref: str) -> dict[str, object]:
    dl_id, arr_id = _open(job_ref)
    payload = build_downloads_response(conn, secret_key, steady=False)
    item = find_item(payload, dl_id, arr_id)
    if item is None:
        raise JobError("gone", "It’s no longer in the queue.")
    return item


def mark_askers(
    data: DownloadsResponse,
    asked: dict[tuple[str, int], list[str]],
    username: str,
    *,
    admin: bool,
) -> None:
    """Mark each download *username* asked for as theirs; an admin is told who else asked."""
    hero = [data["hero"]] if data["hero"] else []
    for item in [*hero, *data["queue"], *data["upcoming"]]:
        tmdb_id = tmdb_id_of(item)
        names = asked.get((kind_of(item), tmdb_id), []) if tmdb_id else []
        item["mine"] = username in names
        if admin:
            item["asked_by"] = [name for name in names if name != username]


def own_only(payload: DownloadsResponse) -> None:
    """Leave only the downloads the viewer asked for, as mark_askers marked them, and say how
    many in the words of downloads_subtitle, with no word of which service is down."""
    hero = payload["hero"]
    payload["hero"] = hero if hero and hero.get("mine") is True else None
    payload["queue"] = [item for item in payload["queue"] if item.get("mine") is True]
    payload["upcoming"] = [item for item in payload["upcoming"] if item.get("mine") is True]
    # Who has had what lately is nobody else's business, and nothing a viewer reads uses it.
    payload["recent"] = []
    rows = (1 if payload["hero"] else 0) + len(payload["queue"])
    coming = len(payload["upcoming"])
    if not payload["outage"]:
        payload["subtitle"] = downloads_subtitle(rows, coming)
        return
    soon = f"{coming} coming soon" if coming else ""
    payload["subtitle"] = (
        f"{downloads_subtitle(rows, coming)} · some may be missing" if rows else soon
    )


def for_viewer(payload: DownloadsResponse) -> None:
    """Clear what only an admin uses on every item: Abandon, where Radarr and Sonarr are and
    what they say is wrong, the names of releases, and the ids and dates kept for the server's
    own bookkeeping."""
    hero = payload["hero"]
    items = [*payload["queue"], *payload["upcoming"]]
    if hero is not None:
        items.append(hero)
    cast(dict[str, object], payload).pop("downloads_set_up", None)
    for item in items:
        item.update(
            abandon_visible=False,
            arr_link="",
            arr_source="",
            arr_id=0,
            attention="",
            attention_hint="",
        )
        item.pop("tmdb_id", None)
        item.pop("paused_ids", None)
        item.pop("queued_since", None)
        item.pop("searching_since", None)
    for item in [*items, *payload["recent"]]:
        item.update(strip.for_viewer(item))


def scope(conn: sqlite3.Connection, data: DownloadsResponse, user: str, *, admin: bool) -> None:
    """Reduce *data* to what *user* may see: everything for an admin, who is told who asked;
    a viewer's own, with what only an admin uses cleared."""
    mark_askers(data, requested.askers(conn), user, admin=admin)
    if not admin:
        cast(dict[str, object], data).pop("rate", None)
        own_only(data)
        for_viewer(data)


def queue(conn: sqlite3.Connection, secret_key: str, *, user: str, role: str) -> dict[str, object]:
    """What is downloading, for *user*: {"items": [...], "subtitle", "outage"}. Each item has
    job_ref (an admin's only), title, kind, year, progress, state, mine and, for an admin,
    asked_by."""
    admin = role == "admin"
    data = build_downloads_response(conn, secret_key)
    every = [*([data["hero"]] if data["hero"] else []), *data["queue"], *data["upcoming"]]
    held = catalog.held_arr_view()
    facts: dict[int, tuple[str | None, int | None]] = {}
    for item in every:
        tmdb_id = tmdb_id_of(item)
        year = known_year(kind_of(item), tmdb_id, held) if tmdb_id else None
        facts[id(item)] = (_mint(item) if admin else None, year)
    scope(conn, data, user, admin=admin)
    # A viewer is told that downloads are not available, and never which service is down.
    outage = data["outage"] if admin or not data["outage"] else VIEWER_OUTAGE
    shown = [*([data["hero"]] if data["hero"] else []), *data["queue"], *data["upcoming"]]
    items: list[dict[str, object]] = []
    for item in shown:
        job_ref, year = facts[id(item)]
        row: dict[str, object] = {
            "job_ref": job_ref,
            "title": item.get("label") or item["title"],
            "kind": kind_of(item),
            "year": year,
            "progress": item.get("progress"),
            "state": item.get("state"),
            "mine": item.get("mine"),
        }
        if admin:
            row["asked_by"] = item.get("asked_by", [])
        items.append(row)
    return {"items": items, "subtitle": data["subtitle"], "outage": outage}


def waiting_titles(
    conn: sqlite3.Connection,
    secret_key: str,
    read: Callable[[sqlite3.Connection, str], strip.Answer] = current,
) -> set[tuple[str, int]]:
    """The titles listed as waiting to download, which Coming up does not repeat: as the shared
    answer of the top bar has them, which the services are asked for only when it is past its
    time."""
    try:
        items = read(conn, secret_key).strip.items
    except strip.Unavailable:
        return set()
    return {
        ("movie" if item.kind == "movie" else "tv", item.tmdb_id)
        for item in items
        if item.state in _WAITING_STATES and item.tmdb_id
    }


def visible_coming(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    user: str,
    admin: bool,
    today: date,
    waiting: set[tuple[str, int]],
) -> list[tuple[upcoming.Coming, bool, list[str]]]:
    """What is expected out soon that *user* may see, soonest first, each with whether they asked
    for it and the names of the others who did."""
    asked = requested.askers(conn)
    found = []
    for coming in upcoming.soon(conn, secret_key, today=today):
        if (coming.kind, coming.tmdb_id) in waiting:
            continue
        names = asked.get((coming.kind, coming.tmdb_id), [])
        mine = user in names
        if admin or mine:
            found.append((coming, mine, [name for name in names if name != user]))
    return found


def coming_up(
    conn: sqlite3.Connection, secret_key: str, *, user: str, role: str, today: date
) -> list[dict[str, object]]:
    """What Radarr and Sonarr expect out soon, soonest first: all of it and who asked for an
    admin, only what they asked for for a viewer."""
    admin = role == "admin"
    held = catalog.held_arr_view()
    rows: list[dict[str, object]] = []
    for coming, mine, others in visible_coming(
        conn,
        secret_key,
        user=user,
        admin=admin,
        today=today,
        waiting=waiting_titles(conn, secret_key),
    ):
        row: dict[str, object] = {
            "title": coming.title,
            "kind": coming.kind,
            "year": known_year(coming.kind, coming.tmdb_id, held),
            "date": coming.date,
            "season": coming.season,
            "episode": coming.episode,
            "mine": mine,
        }
        if admin:
            row["asked_by"] = others
        rows.append(row)
    return rows


def abandon_target(item: dict[str, object]) -> int:
    """The Radarr or Sonarr id of *item* when it may be abandoned, 0 of one the engine lists;
    raises invalid when neither tracks it, not_cancellable when it is no longer stuck searching:
    a confirm left open while it started downloading must not unmonitor it."""
    arr_id_raw = item.get("arr_id")
    arr_id = int(arr_id_raw) if isinstance(arr_id_raw, int) else 0
    if arr_id == 0 and not is_engine_id(str(item.get("id") or "")):
        raise JobError("invalid", "Radarr and Sonarr don’t track it.")
    if item.get("state") != "upcoming" and not item.get("abandon_visible"):
        raise JobError("not_cancellable", "It’s no longer stuck searching. Reload and try again.")
    return arr_id


def failure_words(item: dict[str, object], result: AbandonResult) -> str:
    service = "Radarr" if result.kind == "movie" else "Sonarr"
    done = "stop tracking" if item.get("state") == "upcoming" else "abandon"
    return f"{service} didn’t {done} it. Try again."


def record_cancel(
    conn: sqlite3.Connection, item: dict[str, object], *, user: str, via: str
) -> None:
    """Write the audit row that says who cancelled *item*, and by what way."""
    dl_id = str(item.get("id", ""))
    title = str(item.get("title") or dl_id)
    with conn:
        log_audit(
            conn,
            dl_id,
            "download_cancelled",
            f"Cancelled '{title}' by {user} via {via}",
            actor=user,
        )


def _stuck_seasons(item: dict[str, object]) -> list[int]:
    seasons = item.get("stuck_seasons")
    if not isinstance(seasons, list):
        return []
    return [
        s["number"] for s in seasons if isinstance(s, dict) and isinstance(s.get("number"), int)
    ]


def _digest(item: dict[str, object], arr_id: int, seasons: list[int]) -> str:
    state = [str(item["id"]), arr_id, item.get("state"), item.get("kind"), seasons]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


def cancel_preview(
    conn: sqlite3.Connection, secret_key: str, job_ref: str, *, user: str, role: str
) -> dict[str, object]:
    """What a cancel of *job_ref* would affect, and a digest of the state it was read in: a
    cancel is only sound while the digest is the one shown."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    arr_id = abandon_target(item)
    seasons = [] if item.get("kind") == "movie" else _stuck_seasons(item)
    return {
        "job_ref": job_ref,
        "title": item["title"],
        "kind": kind_of(item),
        "state": item.get("state"),
        "seasons": seasons,
        "digest": _digest(item, arr_id, seasons),
    }


def cancel(
    conn: sqlite3.Connection,
    secret_key: str,
    job_ref: str,
    *,
    user: str,
    role: str,
    via: str,
    digest: str | None = None,
    before: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Stop Radarr or Sonarr tracking a download that is stuck searching, or has not come out
    yet, and note who did it. With the *digest* of a preview, only while it is still in the
    state the preview read. *before* runs once every check has passed, and just before the
    service is asked, so that whatever it spends is spent only on a cancel that is tried.
    Raises gone when it is no longer listed, changed when it is not in that state,
    not_cancellable when it started downloading, failed when the service did not take it."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    return cancel_item(conn, secret_key, item, user=user, via=via, digest=digest, before=before)


def cancel_item(
    conn: sqlite3.Connection,
    secret_key: str,
    item: dict[str, object],
    *,
    user: str,
    via: str,
    digest: str | None = None,
    seasons: list[int] | None = None,
    before: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Cancel *item*, a download already found in the queue, by the way of *via*. A series
    that is stuck takes *seasons*, or all of its stuck seasons where none are given. The
    caller has checked that the user may cancel. *before* runs after every check that can
    refuse, and before the service is asked."""
    arr_id = abandon_target(item)
    dl_id = str(item["id"])
    stuck = _stuck_seasons(item)
    if digest is not None and digest != _digest(
        item, arr_id, [] if item.get("kind") == "movie" else stuck
    ):
        raise JobError("changed", "It has changed since you looked. Look again before cancelling.")
    chosen = stuck if seasons is None else seasons
    series_seasons = item.get("kind") != "movie" and item.get("state") != "upcoming"
    if series_seasons and not chosen:
        raise JobError("invalid", "Choose at least one season.")
    if is_engine_id(dl_id):
        return _cancel_engine(conn, item, chosen, stuck, user=user, via=via, before=before)
    if before is not None:
        before()
    if item.get("kind") == "movie":
        result = abandon_movie(conn, secret_key, arr_id=arr_id, dl_id=dl_id)
    elif item.get("state") == "upcoming":
        result = abandon_series(conn, secret_key, series_id=arr_id, dl_id=dl_id)
    else:
        result = abandon_seasons(
            conn, secret_key, series_id=arr_id, season_numbers=chosen, dl_id=dl_id
        )
    drop_arr_cache()
    forget_built()
    if result.failed:
        raise JobError("failed", failure_words(item, result), result=result)
    if via != "web":
        # The service has already acted: a note that cannot be written must not undo that.
        try:
            record_cancel(conn, item, user=user, via=via)
        except Exception:
            logger.exception("downloads.cancel_audit_failed dl_id=%s via=%s", dl_id, via)
    return {"kind": result.kind, "succeeded": result.succeeded, "failed": result.failed}


def _engine() -> Engine:
    """The engine, for an item it listed. Raises unavailable while it is starting, and gone once
    the arr code answers again, which does not know the item."""
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable as exc:
        raise JobError("unavailable", str(exc)) from exc
    if engine is None:
        raise JobError("gone", "It’s no longer in the queue.")
    return engine


def _engine_error(exc: EngineError) -> JobError:
    if isinstance(exc, UnknownDownload | UnknownTitle):
        return JobError("gone", "It’s no longer in the queue.")
    if isinstance(exc, AlreadyImporting):
        return JobError("not_cancellable", "It’s being imported and can no longer be stopped.")
    if isinstance(exc, EngineUnavailable):
        return JobError("unavailable", str(exc))
    return JobError("failed", "The download engine didn’t take it. Try again.")


def _cancel_engine(
    conn: sqlite3.Connection,
    item: dict[str, object],
    chosen: list[int],
    stuck: list[int],
    *,
    user: str,
    via: str,
    before: Callable[[], None] | None,
) -> dict[str, object]:
    """Stop the engine wanting what of *item* is stuck searching: of a show, the *chosen* of its
    *stuck* seasons; of one not out yet, all of it. Its files stay."""
    key = key_of(item)
    if key is None:
        raise JobError("invalid", "The download engine doesn’t track it.")
    movie = key.kind == "movie"
    whole = movie or item.get("state") == "upcoming"
    if not whole and not set(chosen) <= set(stuck):
        raise JobError("invalid", "Choose only seasons it is still looking for.")
    engine = _engine()
    if before is not None:
        before()
    try:
        engine.set_wanted(key, False, None if whole else frozenset(chosen))
    except EngineError as exc:
        raise _engine_error(exc) from exc
    except ValueError as exc:
        raise JobError("invalid", "It doesn’t have that season.") from exc
    forget_built()
    if via != "web":
        # The engine has already acted: a note that cannot be written must not undo that.
        try:
            record_cancel(conn, item, user=user, via=via)
        except Exception:
            logger.exception("downloads.cancel_audit_failed dl_id=%s via=%s", item["id"], via)
    done = [0] if movie else [] if whole else sorted(chosen)
    return {"kind": "movie" if movie else "series", "succeeded": done, "failed": []}


def resume_item(item: dict[str, object]) -> None:
    """Go on with the engine's download of *item*, paused in the download client by itself.
    Raises not_retryable when it is not paused by itself."""
    try:
        resumed = _engine().resume(ref_of(item))
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    if not resumed:
        raise JobError("not_retryable", "It’s not paused by itself. Reload.")


def _retry_engine(item: dict[str, object]) -> str:
    """Have the engine drop the download of *item*, which needs a person, and fetch another
    copy; returns its ref."""
    if item.get("state") != "needs_attention":
        raise JobError("not_retryable", "It isn’t stuck. Reload.")
    ref = ref_of(item)
    try:
        _engine().retry(ref)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    return ref


def retry_item(conn: sqlite3.Connection, item: dict[str, object]) -> str:
    """Have mediaman replace the stuck download of *item* again; returns its retry key, or of one
    the engine lists its ref. Raises not_retryable when mediaman had not stopped on it."""
    if is_engine_id(str(item.get("id") or "")):
        return _retry_engine(item)
    key = item.get("retry_key")
    if not isinstance(key, str) or not key or not try_again(conn, key):
        raise JobError("not_retryable", "mediaman is still trying it.")
    with _RETRY_LOCK:
        _RETRY_PENDING[key] = time.monotonic()
    forget_built()
    return key


def retry(
    conn: sqlite3.Connection,
    job_ref: str,
    *,
    user: str,
    role: str,
    via: str,
    secret_key: str,
) -> dict[str, object]:
    """Try a stuck download again, or resume one NZBGet holds paused by itself."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    if is_engine_id(str(item["id"])) and item.get("state") == "paused":
        resume_item(item)
        logger.info("downloads.resumed dl_id=%s by=%s via=%s", item["id"], user, via)
        return {"action": "resumed"}
    ids = item.get("paused_ids")
    if item.get("state") == "paused" and isinstance(ids, list) and ids:
        try:
            _resume(conn, secret_key, [int(i) for i in ids])
        finally:
            # NZBGet may have taken it before it failed to say so.
            forget_built()
        logger.info(
            "downloads.resumed dl_id=%s nzb_ids=%s by=%s via=%s", item["id"], ids, user, via
        )
        return {"action": "resumed"}
    key = retry_item(conn, item)
    logger.info("downloads.try_again key=%s by=%s via=%s", key, user, via)
    return {"action": "retried"}


def _resume(conn: sqlite3.Connection, secret_key: str, ids: list[int]) -> None:
    client = build_nzbget_from_db(conn, secret_key)
    if client is None:
        raise JobError("unavailable", "NZBGet isn’t set up.")
    try:
        client.resume_groups(ids)
    except (SafeHTTPError, requests.RequestException, NzbgetError) as exc:
        raise JobError("failed", "NZBGet didn’t resume it. Try again.") from exc
