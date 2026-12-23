"""The download queue, what is coming up, cancelling and trying again, for the web and for tools,
and the presses of a row of Downloads.

An Admin sees every download, a Viewer only what they asked for. Cancel and retry are for an
Admin. Each item carries a ``job_ref``, an opaque string only this module makes and reads.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Collection, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, cast

from mediaman.domain.downloads import coming_up as upcoming
from mediaman.domain.downloads import requested, strip, titles
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    DownloadsResponse,
    build_downloads_response,
    downloads_subtitle,
)
from mediaman.domain.downloads.queue.from_engine import ID_PREFIX, kept_cards, key_of, ref_of
from mediaman.domain.downloads.titles import PAST, forget_built
from mediaman.domain.engine.api import (
    CLIENT_PAUSED,
    AlreadyImporting,
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    Evicted,
    QueueItem,
    QueueStatus,
    TakesAFilesPlace,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.current import DOWNLOADS_OFF, STARTING
from mediaman.domain.engine.current import engine as running_engine
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_utc
from mediaman.web.routes.downloads_strip import current, kind_of, known_year, tmdb_id_of

if TYPE_CHECKING:
    from mediaman.domain.downloads.titles import Kept, Press, Row

logger = logging.getLogger(__name__)

_WAITING_STATES = frozenset({"queued", "searching", "stuck"})


class JobError(Exception):
    """A job action that cannot be done. *code* is one of: not_allowed, gone, unavailable,
    invalid, changed, not_cancellable, not_retryable, importing, not_stuck, none_smaller,
    client_paused, failed."""

    def __init__(self, code: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        #: What the answer tells besides.
        self.extra = extra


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
    """The download *job_ref* names, one kept for a video nobody could place marked ``kept``."""
    dl_id = _open(job_ref)
    if kept := next((i for i in kept_rows() if i["id"] == dl_id), None):
        return {**kept, "kept": True}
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
    asked_by, with no_room on one held for want of room and kept on one kept for a video nobody
    could place."""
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
    for item in kept_rows() if admin else []:
        tmdb_id = tmdb_id_of(item)
        items.append(
            {
                "job_ref": _mint(item),
                "title": item["title"],
                "kind": kind_of(item),
                "year": known_year(kind_of(item), tmdb_id) if tmdb_id else None,
                "progress": item.get("progress"),
                "state": item.get("state"),
                "mine": False,
                "asked_by": [],
                "kept": True,
            }
        )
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
    if item.get("kept"):
        return {
            "job_ref": job_ref,
            "title": item["title"],
            "kind": kind_of(item),
            "state": item.get("state"),
            "seasons": [],
            "deletes_video": True,
            "digest": _digest(item, []),
        }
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
    """Stop the engine wanting a download that is stuck searching, or has not come out yet, or
    remove one kept for a video nobody could place, and note who did it. With the *digest* of a
    preview, only while it is still in the state the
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
    out yet, all of it; of a download held for want of room, the episodes it holds that are not
    here. The library's files stay; a kept download is removed with its video. The caller has checked that
    the user may cancel.
    *before* runs after every check that can refuse, and before the engine is asked."""
    if item.get("kept"):
        return _cancel_kept(conn, item, user=user, via=via, digest=digest, before=before)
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
        download = _download_of(engine, ref_of(item)) if held else None
        # A copy of what is here is dropped alone: stopping it wants no less of the library.
        if download is not None and not movie:
            episodes = frozenset(download.episodes)
            missing = frozenset(
                s.episode for s in engine.episodes(key) if not s.has_file and s.episode in episodes
            )
            engine.set_episodes_wanted(key, missing, False)
            if missing != episodes:
                _drop_copies(engine, [download])
        elif download is not None and download.replaces_existing and download.asked:
            _drop_copies(engine, [download])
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
    _note_cancel(conn, item, user=user, via=via)
    done = [0] if key.kind == "movie" else [] if whole else sorted(chosen)
    return {"kind": "movie" if movie else "series", "succeeded": done, "failed": []}


def stopped_by_a_person(
    conn: sqlite3.Connection, engine: Engine, key: TitleKey, since: datetime
) -> None:
    """Close the replacements of the title whose downloads were stopped from *since* on, as a
    person stopped wanting it: no other copy is then looked for in their place."""
    from mediaman.domain.media_actions import swap as swaps

    # As the engine says it, never by what has left its queue: that may have been imported.
    for event in engine.events(kinds={EventKind.CANCELLED}, since=since):
        if event.key == key:
            swaps.stopped_by_a_person(conn, event.ref)


def _note_cancel(conn: sqlite3.Connection, item: dict[str, object], *, user: str, via: str) -> None:
    if via == "web":
        return
    # The engine has already acted: a note that cannot be written must not undo that.
    try:
        record_cancel(conn, item, user=user, via=via)
    except Exception:
        logger.exception("downloads.cancel_audit_failed dl_id=%s via=%s", item["id"], via)


def _cancel_kept(
    conn: sqlite3.Connection,
    item: dict[str, object],
    *,
    user: str,
    via: str,
    digest: str | None,
    before: Callable[[], None] | None,
) -> dict[str, object]:
    if digest is not None and digest != _digest(item, []):
        raise JobError("changed", "It has changed since you looked. Look again before cancelling.")
    if before is not None:
        before()
    removed = remove_kept(str(item["id"]))
    forget_built()
    _note_cancel(conn, item, user=user, via=via)
    return {"kind": kind_of(item), "removed": removed}


def _download_of(engine: Engine, ref: str) -> QueueItem:
    """The download *ref*; raises gone when it is no longer in the queue."""
    try:
        queued = engine.queue()
    except EngineError as exc:
        raise _engine_error(exc) from exc
    for found in queued:
        if found.ref == ref:
            return found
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
        return JobError("importing", "It’s being imported and can no longer be stopped.")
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


def remove_kept(dl_id: str) -> bool:
    """Drop the download *dl_id*, kept for a video nobody could place, with its folder; whether
    the folder has gone. Raises gone when it is no longer kept."""
    try:
        return _engine().remove_kept(dl_id.removeprefix(ID_PREFIX))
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
    if item.get("kept"):
        raise JobError("not_retryable", "There’s nothing to try again. Cancel removes it.")
    if item.get("state") == "paused":
        resume_item(item)
        logger.info("downloads.resumed dl_id=%s by=%s via=%s", item["id"], user, via)
        return {"action": "resumed"}
    ref = retry_item(item)
    logger.info("downloads.try_again ref=%s by=%s via=%s", ref, user, via)
    return {"action": "retried"}


# --- the presses of a row of Downloads ------------------------------------------------------

_NOT_LISTED = "It’s no longer listed."
_CHANGED = "It has changed since you looked."
_OTHER_FOLDERS = (
    "The old downloads have changed since you looked. Look again before you remove them."
)
_NOT_STUCK = "It isn’t stuck any more."
_OLD_PAGE = "Titles may be deleted to make room for it. Reload this page before you use it."
_MAY_EVICT = "Titles may now be deleted to make room for it. Look again before you use it."
_NONE_CLEARED = "Nothing was removed: the other show’s files of them can’t be found right now."
_HAS_A_COPY = "It has a copy now, which this one would replace. Look again before you use it."


def find_row(conn: sqlite3.Connection, secret_key: str, key: str) -> Row:
    """The row *key* of a queue built now, never one a page was drawn from. Raises gone when
    there is none, unavailable while the queue cannot be read."""
    titles.forget_built()
    row = titles.find(conn, secret_key, key)
    if row is not None:
        return row
    # A queue that cannot be read lists nothing: the title may well still be there.
    engine = _engine()
    try:
        engine.queue()
    except EngineError as exc:
        down = "Downloads aren’t answering right now. Try again later."
        raise JobError("unavailable", down) from exc
    if key.startswith(PAST) and engine.past_folders() is not None:
        raise JobError("changed", _OTHER_FOLDERS)
    raise JobError("gone", _NOT_LISTED)


def _check_offered(row: Row, press: Press) -> None:
    """Refuse a press the row no longer offers."""
    if press not in row.item["can"]:
        if press in ("another", "smaller"):
            raise JobError("not_stuck", _NOT_STUCK)
        raise JobError("changed", _CHANGED)


def _check_importing(downloads: Sequence[QueueItem], searches: Sequence[QueueItem]) -> None:
    """Refuse to stop what is all being imported."""
    if downloads and not searches and not any(d.stoppable for d in downloads):
        raise JobError("importing", "It’s being imported and can no longer be stopped.")


def stop_row(conn: sqlite3.Connection, row: Row, seasons: Collection[int] = ()) -> None:
    """Stop, as pressed on *row*: see stop_title. A show's *seasons* must be named, so that
    nothing is stopped that was listed only after the page was drawn."""
    _check_importing(row.downloads, row.searches)
    _check_offered(row, "stop")
    of_a_show = row.media is not None and row.media.kind == "tv"
    if of_a_show and not seasons and not _looks_again(row):
        raise JobError("changed", _CHANGED)
    stop_title(conn, row, seasons)


def _looks_again(row: Row) -> bool:
    """Whether *row* is nothing but a search for another copy: the queue lists nothing of it."""
    return all(p.another and p.download is None for p in row.parts)


def stop_title(
    conn: sqlite3.Connection, row: Row, seasons: Collection[int] = (), *, copies: bool = True
) -> None:
    """Stop the engine fetching what *row* lists and is not here yet, of *seasons* alone where
    any are given, so that later episodes still come. A film stops being wanted, as does a show
    none of which is here when all it lists is picked. A search for another copy is ended. A
    copy on its way to take the place of one that is here is dropped alone, and not at all
    without *copies*. A kept copy *row* asks about goes too: nobody is asked about what they
    stopped. The library's files stay."""
    key = row.media
    if key is None:
        raise JobError("changed", _CHANGED)
    engine = _engine()
    looking_again = _looks_again(row)
    try:
        asked = _asked_about(engine, key, seasons) if copies and "kept" in row.item else []
        if looking_again:
            stopped: Sequence[QueueItem] = ()
        elif key.kind == "tv":
            stopped = _stop_show(engine, key, row, frozenset(seasons), copies=copies)
        elif row.downloads and all(d.replaces_existing and d.asked for d in row.downloads):
            stopped = row.downloads if copies else ()
            _drop_copies(engine, stopped)
        else:
            engine.set_wanted(key, False)
            stopped = row.downloads
        for ref in asked:
            # Most went with what they were for.
            with contextlib.suppress(UnknownDownload):
                engine.remove_kept(ref)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    except ValueError as exc:
        raise JobError("changed", _CHANGED) from exc
    finally:
        forget_built()
    if looking_again:
        from mediaman.domain.engine import state
        from mediaman.domain.engine.decide import search_state

        search_state.end_retries(conn, key.kind, key.tmdb_id, now_utc().isoformat())
        # Else its row stays, saying no better copy was found, when none was looked for.
        state.clear_replacements_asked_again(conn, key.kind, key.tmdb_id)
        forget_built()
    from mediaman.domain.media_actions import swap as swaps

    for download in stopped:
        if download.stoppable:
            swaps.stopped_by_a_person(conn, download.ref)


def _asked_about(engine: Engine, key: TitleKey, seasons: Collection[int]) -> list[str]:
    """The kept copies of the title that wait for a person's word, of *seasons* alone where any are
    given."""
    return [
        download.ref
        for download in engine.kept_downloads()
        if download.key == key
        and download.kept is not None
        and (not seasons or {e.season for e in download.episodes} <= set(seasons))
    ]


def _drop_copies(engine: Engine, downloads: Sequence[QueueItem]) -> None:
    """Drop these downloads, whose release is not to be taken again, leaving what they are for
    as wanted as it was."""
    for download in downloads:
        if download.stoppable:
            engine.retry(download.ref, fetch_next=False)


def _missing(
    engine: Engine, key: TitleKey, row: Row, seasons: Collection[int]
) -> frozenset[EpisodeRef]:
    """The episodes of *seasons* that are not here, and those looked for though they have a file:
    it is another show's."""
    searched = {e for s in row.searches for e in s.episodes}
    return frozenset(
        state.episode
        for number in seasons
        for state in engine.episodes(key, number)
        if not state.has_file or state.episode in searched
    )


def _stop_show(
    engine: Engine, key: TitleKey, row: Row, seasons: frozenset[int], *, copies: bool
) -> Sequence[QueueItem]:
    """stop_title of a show; returns the downloads it stops."""
    items = (*row.downloads, *row.searches)
    listed = {e.season for p in row.parts for e in p.episodes}
    picked = seasons or listed
    if not picked or not picked <= listed:
        raise JobError("changed", _CHANGED)
    if picked == listed and not engine.files_of(key):
        engine.set_wanted(key, False)
        return row.downloads
    missing = _missing(engine, key, row, picked)
    if items:
        of_picked = frozenset(e for i in items for e in i.episodes if e.season in picked)
    else:  # not out yet: the queue lists nothing of it
        of_picked = missing
    downloads = [d for d in row.downloads if set(d.episodes) <= of_picked]
    # One that brings an episode that is here is a copy: that episode stays wanted.
    replacing = [d for d in downloads if not set(d.episodes) <= missing]
    if not copies:
        downloads = [d for d in downloads if d not in replacing]
        replacing = []
    _check_importing(downloads, [s for s in row.searches if set(s.episodes) & of_picked])
    engine.set_episodes_wanted(key, of_picked & missing, False)
    _drop_copies(engine, replacing)
    return downloads


def resume_row(row: Row) -> None:
    """Go on with each of *row*'s downloads paused by itself."""
    engine = _engine()
    try:
        # Of the whole client paused no download can be resumed by itself.
        if CLIENT_PAUSED in engine.health().problems:
            raise JobError("client_paused", "The download program is paused. Resume it first.")
        _check_offered(row, "resume")
        resumed = [engine.resume(d.ref) for d in row.downloads if d.status is QueueStatus.PAUSED]
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    if not any(resumed):
        raise JobError("changed", "It’s not paused any more.")


def look_now(row: Row) -> None:
    """Search at once for what *row*'s title is missing; nothing more while a search is on."""
    if row.item.get("looking"):
        return
    _check_offered(row, "look")
    engine = _engine()
    try:
        found = row.media is not None and engine.search_now(row.media)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    if not found:
        raise JobError("changed", "There’s nothing left to look for.")


def _stuck(row: Row, why: str) -> list[QueueItem]:
    """The downloads of *row* that wait for a person for *why*: "room" or "other"."""
    return [
        p.download
        for p in row.parts
        if p.download is not None and p.stuck == why and not p.download.unfetched
    ]


def smaller_copies(row: Row) -> frozenset[str]:
    """The downloads of *row* held for want of room of which the indexers offer a copy that is
    smaller and that the engine would take. Asks the indexers, and drops nothing. Raises
    none_smaller when there are none."""
    _check_offered(row, "smaller")
    engine = _engine()
    found = set()
    for held in _stuck(row, "room"):
        seasons = {e.season for e in held.episodes}
        try:
            offered = engine.search_releases(held.key, seasons.pop() if len(seasons) == 1 else None)
        except EngineError as exc:
            raise _engine_error(exc) from exc
        if any(
            release.size_bytes < held.size_bytes
            and set(held.episodes) <= set(release.episodes)
            and release.takeable(replace_existing=held.replaces_existing)
            for release in offered
        ):
            found.add(held.ref)
    if not found:
        raise JobError("none_smaller", "No smaller copy was found. The one held stays.")
    return frozenset(found)


def another_copy(row: Row, smaller: frozenset[str] | None = None) -> None:
    """Drop each download of *row* that needs a person, or of the *smaller* ones alone, and
    have the engine fetch another copy."""
    _check_offered(row, "another" if smaller is None else "smaller")
    if smaller is None:
        stuck = [d.ref for d in _stuck(row, "other")]
    else:
        stuck = [d.ref for d in _stuck(row, "room") if d.ref in smaller]
    if not stuck:
        raise JobError("not_stuck", _NOT_STUCK)
    engine = _engine()
    try:
        for ref in stuck:
            engine.retry(ref)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()


def clear_tried(conn: sqlite3.Connection, row: Row) -> None:
    """Clear the row of a try for another copy that is over."""
    _check_offered(row, "clear")
    from mediaman.domain.engine import state

    key = row.media
    cleared = key is not None and state.clear_replacements_asked_again(conn, key.kind, key.tmdb_id)
    forget_built()
    if not cleared:
        raise JobError("changed", _CHANGED)


def _kept_shown(row: Row, press: Press, download: str) -> Kept:
    """The kept copy that *row* asks of, where it is still the *download* the page showed."""
    kept = row.item.get("kept")
    if kept is None or kept["download"] != download:
        raise JobError("changed", _CHANGED)
    _check_offered(row, press)
    return kept


def use_row(row: Row, download: str, *, replaces: Collection[int], evicts: bool | None) -> bool:
    """Put the kept copy *download* in its title's place, as an admin said that it is the title's;
    whether it waits for room first. *replaces* holds the copies that the page told them it takes
    the place of, and *evicts* whether it told them titles may be deleted to make room: None for a
    page of before it could, which nothing but loading it anew teaches."""
    kept = _kept_shown(row, "use", download)
    if not set(kept["replaces"]) <= set(replaces):
        raise JobError("changed", _HAS_A_COPY)
    if kept["evicts"] and not evicts:
        raise JobError("changed", _OLD_PAGE if evicts is None else _MAY_EVICT, evicts=True)
    if kept["found"]:
        _answer_found(download, use=True)
        return True
    try:
        return _engine().use_kept(download, replace=replaces)
    except TakesAFilesPlace as exc:
        raise JobError("changed", _HAS_A_COPY) from exc
    except Evicted as exc:
        gone = "It was removed to make room. Ask for it again first."
        raise JobError("changed", gone) from exc
    except AlreadyImporting as exc:
        busy = "Another copy is being put in its place right now. Look again in a moment."
        raise JobError("importing", busy) from exc
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()


def give_row(row: Row, download: str, *, evicts: bool) -> bool:
    """Put the kept copy *download* in the show it is of, which has no file of it, as an admin said;
    whether it waits for room first. *evicts* is as in ``use_row``."""
    give = _kept_shown(row, "give", download).get("give")
    if give is None:
        raise JobError("changed", _CHANGED)
    if give["evicts"] and not evicts:
        raise JobError("changed", _MAY_EVICT, evicts=True)
    try:
        return _engine().give_kept(download)
    except Evicted as exc:
        gone = "It was removed to make room. Ask for it again first."
        raise JobError("changed", gone) from exc
    except AlreadyImporting as exc:
        busy = "Another copy is being put in its place right now. Look again in a moment."
        raise JobError("importing", busy) from exc
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()


def clear_others(row: Row, downloads: Collection[str]) -> tuple[int, int]:
    """Remove those of *downloads*, the kept copies the page showed as one other show's which has
    them, that are so still; how many went and how many of them stay."""
    others = row.item["kept"].get("others") if "kept" in row.item else None
    _check_offered(row, "clear_others")
    # What came since the page was drawn was not said, so it stays for the next question.
    shown = set(downloads)
    still = [ref for ref in others["downloads"] if ref in shown] if others else []
    if not still:
        raise JobError("changed", _CHANGED)
    try:
        engine = _engine()
        gone = engine.remove_others(still)
        # One that someone else answered for meanwhile is not there to stay.
        stay = sum(kept.ref in shown for kept in engine.kept_downloads())
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    if not gone:
        raise JobError("changed", _NONE_CLEARED if stay else _CHANGED)
    return gone, stay


def _answer_found(download: str, *, use: bool) -> None:
    try:
        _engine().answer_found(download, use=use)
    except UnknownDownload as exc:
        gone = "That copy isn’t there to take any more. mediaman goes on looking."
        raise JobError("changed", gone) from exc
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()


def is_let_go(conn: sqlite3.Connection, key: str, download: str = "") -> bool:
    """Whether the download that a Remove on the row *key* was about has gone already, as after a
    second press: *download*, or the one a leftover's own key names."""
    from mediaman.domain.engine.live import reads

    return reads.is_let_go(conn, download or key.removeprefix("kept:"))


def remove_row(row: Row, download: str = "") -> bool:
    """Remove the download kept for a video nobody could place, with its folder: of a title's row
    the one it asks of, which has to be *download*. A release only found is refused. Whether a
    folder is still there, which goes by itself once it can."""
    if row.item["key"].startswith(PAST):
        _check_offered(row, "remove")
        try:
            _engine().clear_past_folders(row.item["key"].removeprefix(PAST))
        except UnknownDownload as exc:
            raise JobError("changed", _OTHER_FOLDERS) from exc
        except EngineError as exc:
            raise _engine_error(exc) from exc
        finally:
            forget_built()
        return False
    if row.media is None:
        _check_offered(row, "remove")
        refs = [kept.ref for kept in row.downloads]
    elif _kept_shown(row, "remove", download)["found"]:
        _answer_found(download, use=False)
        return False
    else:
        refs = [download]
    try:
        gone = []
        for ref in refs:
            try:
                gone.append(remove_kept(ref))
            except JobError as exc:
                # One of several that went by itself meanwhile keeps none of the others.
                if exc.code != "gone" or len(refs) == 1:
                    raise
    finally:
        forget_built()
    return not all(gone)


def cancel_request(conn: sqlite3.Connection, row: Row, user: str) -> None:
    """Take back *user*'s own request of *row*'s title, stopping the title only where that
    request is what started it and nobody else waits for it. A title they did not ask for is
    answered as one that is not there."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository.asked import list_keys

    key = row.media
    if (
        key is None
        or row.item["group"] == "back"
        or (
            user not in requested.askers(conn).get((key.kind, key.tmdb_id), [])
            and row.item["key"] not in list_keys(conn, user, {row.item["key"]})
        )
    ):
        raise JobError("gone", _NOT_LISTED)
    if row.item["state"] == "ready":
        raise JobError("changed", "It’s already here.")
    if row.item["state"] == "almost_ready" or "arriving" in row.item:
        raise JobError("changed", "It’s almost ready, so it can no longer be cancelled.")
    engine = _engine()
    try:
        title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        found = engine.states([key]).get(key)
        # Stopping a title drops what is kept of it for a video nobody could place.
        kept = [k for k in engine.kept_downloads() if k.key == key]
    except EngineError as exc:
        raise _engine_error(exc) from exc
    tvdb_id = title.tvdb_id if title else None
    # Specials are no part of a show asked for whole.
    every = frozenset(s.number for s in found.seasons if s.number) if found else frozenset()
    started = requested.forget(conn, user, key.kind, key.tmdb_id, tvdb_id, now_utc(), every)
    if kept and started is not None:
        # Those it is of, or any where that is not known.
        of_kept = {e.season for k in kept for e in k.episodes} or every
        started -= of_kept
    if started != frozenset() and not (kept and key.kind == "movie"):
        try:
            _stop_started(conn, row, started)
        except JobError as exc:
            # The request is gone, and the answer is the same: only an admin is told.
            logger.warning("downloads.cancelled_request_not_stopped key=%s: %s", key, exc.message)
    forget_built()


def _stop_started(conn: sqlite3.Connection, row: Row, seasons: frozenset[int] | None) -> None:
    """Stop what a request alone switched on: these *seasons* of *row*'s show, with TO_COME
    for the following of it, or the whole film when None. A copy to take the place of one that
    is here is never part of it, nor is a film such a copy is of."""
    key = row.media
    assert key is not None  # a row with no title has no request
    copies = [d for d in row.downloads if d.replaces_existing]
    if key.kind == "movie":
        if not (_looks_again(row) or copies):
            stop_title(conn, row, copies=False)
        return
    assert seasons is not None  # only a film is stopped whole
    engine = _engine()
    try:
        found = engine.states([key]).get(key)
        have = {s.number for s in found.seasons} if found else set()
        # Switching a season off would drop a copy of it too, or end the search for one: there
        # only what is missing goes.
        copied = seasons & (
            have if _looks_again(row) else {e.season for d in copies for e in d.episodes}
        )
        if off := frozenset((seasons & have) - copied):
            engine.set_wanted(key, False, off)
        missing = _missing(engine, key, row, copied)
        engine.set_episodes_wanted(key, missing, False)
        # What is to take the place of another show's file is no copy of what is here.
        of_others = [
            d
            for d in row.downloads
            if not (d.replaces_existing or set(d.episodes) <= missing)
            and {e.season for e in d.episodes} <= copied
        ]
        _drop_copies(engine, of_others)
        if requested.TO_COME in seasons:
            engine.unfollow(key)
    except EngineError as exc:
        raise _engine_error(exc) from exc
