"""The download queue, what is coming up, cancelling and trying again, for the web and for tools.

An Admin sees every download, a Viewer only what they asked for. Cancel and retry are for an
Admin. Each item carries a ``job_ref``, an opaque string only this module makes and reads.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from datetime import date, timedelta
from typing import cast

from mediaman.domain.downloads import coming_up as upcoming
from mediaman.domain.downloads import requested, strip
from mediaman.domain.downloads.format import build_item
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    DownloadsResponse,
    build_downloads_response,
    downloads_subtitle,
)
from mediaman.domain.downloads.queue.from_engine import ID_PREFIX, kept_cards, key_of, ref_of
from mediaman.domain.engine.api import (
    AlreadyImporting,
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.current import DOWNLOADS_OFF, STARTING
from mediaman.domain.engine.current import engine as running_engine
from mediaman.domain.engine.gate import engine_mode
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_utc
from mediaman.web.routes.downloads_strip import current, kind_of, known_year, tmdb_id_of

logger = logging.getLogger(__name__)

_WAITING_STATES = frozenset({"queued", "searching", "stuck"})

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


#: What a title still searched for says of a try for another copy that brought none, by how
#: its search ended.
_NO_COPY = {
    "none_found": "No other copy found yet",
    "none_taken": "No other copy found yet",
    "unnamed_packs": "No other copy found yet",
    "no_space": "A copy was found, but there’s no room on the disk for it",
    "grab_failed": "Another copy couldn’t be fetched yet",
    "unavailable": "No indexer could be searched: not answering, or at its daily limit",
    "daily_limit": "Every indexer has used up its daily limit: ask again after midnight UTC",
    "not_fetched": "A copy was found, but the indexer didn’t hand it over",
    "client_busy": "A copy was found, but too many downloads are waiting for NZBGet",
    "error": "The search for another copy failed",
}


#: How long the row of a replacement asked for again goes on saying how that ended.
_SAID_FOR = timedelta(hours=24)


#: How a search ends that found nothing to take the place of the file there.
_NOTHING_BETTER = frozenset(
    {"none_found", "none_taken", "unnamed_packs", "nothing_wanted", "not_wanted"}
)


#: What a viewer reads while NZBGet's news server holds the copy up.
_HELD_UP = "An admin has to look at the downloads first. This one then goes on by itself"


def _other_copy(
    conn: sqlite3.Connection, key: TitleKey, *, admin: bool, replacing: bool = False
) -> tuple[str, bool]:
    """What a row says of a try for another copy of the title: ``looking``, words for one that
    brought none, or "" for nothing to say; and whether the try is over."""
    from mediaman.domain.engine import news_server
    from mediaman.domain.engine.decide import search_state

    found = search_state.other_copy(conn, key.kind, key.tmdb_id) or ""
    if found == "looking":
        return found, False
    if found == news_server.NOT_SENT and news_server.problems(conn):
        why = f"{news_server.CAUSE}. This goes on by itself once the server answers"
        return why if admin else _HELD_UP, False
    if replacing and found in _NOTHING_BETTER:
        from mediaman.domain.engine.api import MAYBE_ANOTHER

        # Nothing goes on by itself: what was found waits for a person.
        waits = search_state.keeps_in_doubt(conn, key.kind, key.tmdb_id)
        return MAYBE_ANOTHER if waits else "No better copy was found", True
    return _NO_COPY.get(found, ""), True


def other_copy_rows(
    conn: sqlite3.Connection, items: list[dict[str, object]], *, admin: bool
) -> list[dict[str, object]]:
    """A row for each title whose replacement a person asked another copy of, while *items*
    has none for it: with no file missing, the queue lists nothing of it. ``finished`` once
    the search is over: nothing more is done, and the row stays until it is cleared."""
    if engine_mode() != "on":
        return []
    from mediaman.domain.engine import state

    listed = {key_of(i) for i in items}
    rows = []
    since = (now_utc() - _SAID_FOR).isoformat()
    for found in state.replacements_asked_again(conn, since):
        key = TitleKey(found["kind"], found["tmdb_id"])
        if key in listed:
            continue
        said, over = _other_copy(conn, key, admin=admin, replacing=True)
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
                "finished": over,
            }
        )
    return rows


def clear_other_copy(conn: sqlite3.Connection, dl_id: str) -> bool:
    """Clear the row *dl_id* of ``other_copy_rows``; False where there is no such row to clear."""
    found = re.fullmatch(r"engine:replace-(movie|tv)-([0-9]{1,10})", dl_id)
    if found is None or engine_mode() != "on":
        return False
    from mediaman.domain.engine import state

    return state.clear_replacements_asked_again(conn, found[1], int(found[2]))


def mark_other_copy(
    conn: sqlite3.Connection, items: list[dict[str, object]], *, admin: bool
) -> None:
    """Say on each title the engine is searching for how a try for another copy of it stands:
    ``other_copy`` is ``looking``, or in words that none was had."""
    for item in items:
        if item.get("state") != "searching":
            continue
        key = key_of(item)
        said = "" if key is None else _other_copy(conn, key, admin=admin)[0]
        if said:
            item["other_copy"] = said


class JobError(Exception):
    """A job action that cannot be done. *code* is one of: not_allowed, gone, unavailable,
    invalid, changed, not_cancellable, not_retryable, failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _require_admin(role: str) -> None:
    if role != "admin":
        raise JobError("not_allowed", "Only an admin can do that.")


def _mint(item: dict[str, object]) -> str:
    raw = json.dumps(str(item["id"]))
    return "job_" + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _open(job_ref: str) -> str:
    try:
        body = job_ref.removeprefix("job_")
        dl_id = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        dl_id = None
    if isinstance(dl_id, str):
        return dl_id
    raise JobError("invalid", "That is not a download this tool gave out.")


def find_item(payload: DownloadsResponse, dl_id: str) -> dict[str, object] | None:
    """The item of a freshly built *payload* that a page showed as *dl_id*. None when there is
    none and the queue was read; raises unavailable when it could not be."""
    items = [*payload.get("queue", []), *payload.get("upcoming", [])]
    if hero := payload.get("hero"):
        items.append(hero)
    if found := next((i for i in items if i["id"] == dl_id), None):
        return found
    if not payload.get("unreachable"):
        return None
    outage = payload["outage"]
    if outage in (STARTING, DOWNLOADS_OFF):
        raise JobError("unavailable", outage)
    raise JobError("unavailable", f"{outage} right now. Try again later.")


def _lookup(conn: sqlite3.Connection, secret_key: str, job_ref: str) -> dict[str, object]:
    dl_id = _open(job_ref)
    item = find_item(build_downloads_response(conn, hints=False), dl_id)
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
    """Clear what only an admin uses on every item: Abandon, what is wrong, and the ids and
    dates kept for the server's own bookkeeping."""
    hero = payload["hero"]
    items = [*payload["queue"], *payload["upcoming"]]
    if hero is not None:
        items.append(hero)
    for item in items:
        item.update(abandon_visible=False, attention="", attention_hint="")
        item.pop("tmdb_id", None)
        item.pop("searching_since", None)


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
    asked_by, with no_room on one held for want of room."""
    admin = role == "admin"
    data = build_downloads_response(conn, hints=False)
    every = [*([data["hero"]] if data["hero"] else []), *data["queue"], *data["upcoming"]]
    facts: dict[int, tuple[str | None, int | None]] = {}
    for item in every:
        tmdb_id = tmdb_id_of(item)
        year = known_year(kind_of(item), tmdb_id) if tmdb_id else None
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
            if item.get("held_for_room"):
                row["no_room"] = True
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
    for coming in upcoming.soon(today=today):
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
    """What is expected out soon, soonest first: all of it and who asked for an
    admin, only what they asked for for a viewer."""
    admin = role == "admin"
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
            "year": known_year(coming.kind, coming.tmdb_id),
            "date": coming.date,
            "season": coming.season,
            "episode": coming.episode,
            "mine": mine,
        }
        if admin:
            row["asked_by"] = others
        rows.append(row)
    return rows


def _check_cancellable(item: dict[str, object]) -> None:
    """Raise not_cancellable when *item* is no longer stuck searching: a confirm left open while
    it started downloading must not stop it being wanted. One held for want of room may always
    be stopped."""
    if item.get("held_for_room"):
        return
    if item.get("state") != "upcoming" and not item.get("abandon_visible"):
        raise JobError("not_cancellable", "It’s no longer stuck searching. Reload and try again.")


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


def _digest(item: dict[str, object], seasons: list[int]) -> str:
    state = [str(item["id"]), item.get("state"), item.get("kind"), seasons]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


def cancel_preview(
    conn: sqlite3.Connection, secret_key: str, job_ref: str, *, user: str, role: str
) -> dict[str, object]:
    """What a cancel of *job_ref* would affect, and a digest of the state it was read in: a
    cancel is only sound while the digest is the one shown."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    _check_cancellable(item)
    seasons = [] if item.get("kind") == "movie" else _stuck_seasons(item)
    episodes = item.get("episodes")
    held = item.get("held_for_room") and isinstance(episodes, list)
    return {
        "job_ref": job_ref,
        "title": item["title"],
        "kind": kind_of(item),
        "state": item.get("state"),
        "seasons": seasons,
        # A download stopped as it is held stops these episodes alone of a show.
        **(
            {"episodes": [e["label"] for e in cast(list[dict[str, str]], episodes)]} if held else {}
        ),
        "digest": _digest(item, seasons),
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
    """Stop the engine wanting a download that is stuck searching, or has not come out yet, and
    note who did it. With the *digest* of a preview, only while it is still in the state the
    preview read. *before* runs once every check has passed, and just before the engine is
    asked, so that whatever it spends is spent only on a cancel that is tried. Raises gone when
    it is no longer listed, changed when it is not in that state, not_cancellable when it
    started downloading, failed when the engine did not take it."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    return cancel_item(conn, item, user=user, via=via, digest=digest, before=before)


def cancel_item(
    conn: sqlite3.Connection,
    item: dict[str, object],
    *,
    user: str,
    via: str,
    digest: str | None = None,
    seasons: list[int] | None = None,
    before: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Cancel *item*, a download already found in the queue, by the way of *via*. A series
    that is stuck takes *seasons*, or all of its stuck seasons where none are given; of one not
    out yet, all of it; of a download held for want of room, the episodes it holds. Its files
    stay. The caller has checked that the user may cancel.
    *before* runs after every check that can refuse, and before the engine is asked."""
    _check_cancellable(item)
    stuck = _stuck_seasons(item)
    movie = item.get("kind") == "movie"
    if digest is not None and digest != _digest(item, [] if movie else stuck):
        raise JobError("changed", "It has changed since you looked. Look again before cancelling.")
    chosen = stuck if seasons is None else seasons
    key = key_of(item)
    if key is None:
        raise JobError("invalid", "The download engine doesn’t track it.")
    held = bool(item.get("held_for_room"))
    whole = movie or held or item.get("state") == "upcoming"
    if not whole and not chosen:
        raise JobError("invalid", "Choose at least one season.")
    if not whole and not set(chosen) <= set(stuck):
        raise JobError("invalid", "Choose only seasons it is still looking for.")
    engine = _engine()
    if before is not None:
        before()
    try:
        if held and not movie:
            engine.set_episodes_wanted(key, _episodes_of(engine, ref_of(item)), False)
        else:
            engine.set_wanted(key, False, None if whole else frozenset(chosen))
    except EngineError as exc:
        raise _engine_error(exc) from exc
    except ValueError as exc:
        raise JobError("invalid", "It doesn’t have that season.") from exc
    if held:
        from mediaman.domain.media_actions import swap as swaps

        swaps.stopped_by_a_person(conn, ref_of(item))
    forget_built()
    if via != "web":
        # The engine has already acted: a note that cannot be written must not undo that.
        try:
            record_cancel(conn, item, user=user, via=via)
        except Exception:
            logger.exception("downloads.cancel_audit_failed dl_id=%s via=%s", item["id"], via)
    done = [0] if key.kind == "movie" else [] if whole else sorted(chosen)
    return {"kind": "movie" if movie else "series", "succeeded": done, "failed": []}


def _episodes_of(engine: Engine, ref: str) -> frozenset[EpisodeRef]:
    """The episodes of the download *ref*; raises gone when it is no longer in the queue."""
    try:
        queued = engine.queue()
    except EngineError as exc:
        raise _engine_error(exc) from exc
    for found in queued:
        if found.ref == ref:
            return frozenset(found.episodes)
    raise JobError("gone", "It’s no longer in the queue.")


def _engine() -> Engine:
    """The engine, for an item it listed. Raises unavailable while it cannot be asked."""
    try:
        return running_engine()
    except EngineUnavailable as exc:
        raise JobError("unavailable", str(exc)) from exc


def _engine_error(exc: EngineError) -> JobError:
    if isinstance(exc, UnknownDownload | UnknownTitle):
        return JobError("gone", "It’s no longer in the queue.")
    if isinstance(exc, AlreadyImporting):
        return JobError("not_cancellable", "It’s being imported and can no longer be stopped.")
    if isinstance(exc, EngineUnavailable):
        return JobError("unavailable", str(exc))
    return JobError("failed", "The download engine didn’t take it. Try again.")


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


def retry_item(item: dict[str, object]) -> str:
    """Have the engine drop the download of *item*, which needs a person or is held for want of
    room, and fetch another copy; returns its ref. Raises not_retryable otherwise."""
    if item.get("state") != "needs_attention" and not item.get("held_for_room"):
        raise JobError("not_retryable", "It isn’t stuck. Reload.")
    ref = ref_of(item)
    try:
        _engine().retry(ref)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    return ref


def kept_rows() -> list[dict[str, object]]:
    """A row for each failed download kept for a video nobody could place, for an admin alone;
    none while the engine cannot be asked."""
    try:
        return kept_cards(running_engine())
    except EngineError:
        return []


def remove_kept(dl_id: str) -> None:
    """Drop the download *dl_id*, kept for a video nobody could place, with its folder. Raises
    gone when it is no longer kept."""
    try:
        _engine().remove_kept(dl_id.removeprefix(ID_PREFIX))
    except EngineError as exc:
        raise _engine_error(exc) from exc


def retry(
    conn: sqlite3.Connection,
    job_ref: str,
    *,
    user: str,
    role: str,
    via: str,
    secret_key: str,
) -> dict[str, object]:
    """Try a stuck download again, or resume one that is paused by itself."""
    _require_admin(role)
    item = _lookup(conn, secret_key, job_ref)
    if item.get("state") == "paused":
        resume_item(item)
        logger.info("downloads.resumed dl_id=%s by=%s via=%s", item["id"], user, via)
        return {"action": "resumed"}
    ref = retry_item(item)
    logger.info("downloads.try_again ref=%s by=%s via=%s", ref, user, via)
    return {"action": "retried"}
