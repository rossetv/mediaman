"""The download queue, what is coming up, cancelling and trying again, for the web and for tools,
and the presses of a row of Downloads.

An Admin sees every download, a Viewer only what they asked for. Cancel and retry are for an
Admin. Each item carries a ``job_ref``, an opaque string only this module makes and reads.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Collection, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, cast

from mediaman.domain.downloads import cancelled, requested, strip, titles, waiting
from mediaman.domain.downloads import coming_up as upcoming
from mediaman.domain.downloads.notifications import close_stopped
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    DownloadsResponse,
    build_downloads_response,
    downloads_subtitle,
)
from mediaman.domain.downloads.queue.from_engine import key_of, ref_of
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine.api import (
    AlreadyImporting,
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    QueueItem,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.current import DOWNLOADS_OFF, STARTING
from mediaman.domain.engine.current import engine as running_engine
from mediaman.domain.media_actions.requests import forget_asked
from mediaman.shared.time import now_utc
from mediaman.web.routes.downloads_strip import current, kind_of, known_year, tmdb_id_of

if TYPE_CHECKING:
    from mediaman.domain.downloads.titles import Press, Row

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
    """The download *job_ref* names."""
    item = find_item(build_downloads_response(conn, hints=False), _open(job_ref))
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
    """Stop the engine wanting a download that is stuck searching, or has not come out yet, and note who did it. With the *digest* of a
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
    here. The library's files stay. The caller has checked that the user may cancel.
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
        pressed = None if whole else chosen
        if download is not None and not movie:
            pressed = [e.season for e in download.episodes]
        close_stopped(conn, engine, key, user, pressed)
        forget_asked(key.kind, key.tmdb_id)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    except ValueError as exc:
        raise JobError("invalid", "It doesn’t have that season.") from exc
    if held:
        from mediaman.domain.media_actions import swap as swaps

        swaps.stopped_by_a_person(conn, ref_of(item))
    forget_built()
    copy = download is not None and download.replaces_existing
    cancelled.note(conn, engine, key, user, pressed, via=via, copy=copy)
    done = [0] if key.kind == "movie" else [] if whole else sorted(chosen)
    return {"kind": "movie" if movie else "series", "succeeded": done, "failed": []}


def stopped_by_a_person(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    since: datetime,
    user: str,
    seasons: Collection[int] | None,
) -> None:
    """Close the asks that *user*'s stop of the title, or of these *seasons*, ended, and its
    replacements whose downloads were stopped from *since* on, as a person stopped wanting it: no
    other copy is then looked for in their place."""
    from mediaman.domain.media_actions import swap as swaps

    close_stopped(conn, engine, key, user, seasons)
    forget_asked(key.kind, key.tmdb_id)
    # As the engine says it, never by what has left its queue: that may have been imported.
    for event in engine.events(kinds={EventKind.CANCELLED}, since=since):
        if event.key == key:
            swaps.stopped_by_a_person(conn, event.ref)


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


# --- the presses of a row of Downloads ------------------------------------------------------

_NOT_LISTED = "It’s no longer listed."
_CHANGED = "It has changed since you looked."
_NOT_STUCK = "It isn’t stuck any more."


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
    raise JobError("gone", _NOT_LISTED)


def _check_offered(row: Row, press: Press) -> None:
    """Refuse a press the row no longer offers."""
    if press not in row.item["can"]:
        if press == "another":
            raise JobError("not_stuck", _NOT_STUCK)
        raise JobError("changed", _CHANGED)


def _check_importing(downloads: Sequence[QueueItem], searches: Sequence[QueueItem]) -> None:
    """Refuse to stop what is all being imported."""
    if downloads and not searches and not any(d.stoppable for d in downloads):
        raise JobError("importing", "It’s being imported and can no longer be stopped.")


def stop_row(
    conn: sqlite3.Connection, row: Row, seasons: Collection[int] = (), *, user: str | None = None
) -> None:
    """Stop, as *user* pressed on *row*: see stop_title. A show's *seasons* must be named, so that
    nothing is stopped that was listed only after the page was drawn."""
    _check_importing(row.downloads, row.searches)
    _check_offered(row, "stop")
    of_a_show = row.media is not None and row.media.kind == "tv"
    if of_a_show and not seasons and not _looks_again(row):
        raise JobError("changed", _CHANGED)
    stop_title(conn, row, seasons, user=user)


def stop_copy(conn: sqlite3.Connection, row: Row, user: str) -> dict[str, object]:
    """Stop what mediaman fetches by itself to take the place of files of *row*'s title, and
    nothing else: the files stay, as do what else comes and who asked, and no other copy is
    fetched by itself in their place. Answers as cancel_row does."""
    downloads = [p.download for p in waiting.split(row)[1] if p.download is not None]
    if not downloads:
        raise JobError("changed", _CHANGED)
    _check_importing(downloads, ())
    engine = _engine()
    try:
        _drop_copies(engine, downloads)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    finally:
        forget_built()
    from mediaman.domain.media_actions import swap as swaps

    for download in downloads:
        if download.stoppable:
            swaps.stopped_by_a_person(conn, download.ref)
    if row.media is not None:
        of = {e.season for d in downloads for e in d.episodes} or None
        cancelled.note(conn, engine, row.media, user, of, copy=True)
    return {"arrived": 0, "all": False, "again": []}


def _here(engine: Engine, key: TitleKey) -> set[EpisodeRef | None]:
    """What of the title has a file or is being put in its place; None stands for a film."""
    going = [q for q in engine.queue() if q.key == key and not q.stoppable]
    if key.kind == "movie":
        return {None} if going or engine.files_of(key) else set()
    there = [s.episode for s in engine.episodes(key) if s.has_file]
    return {*there, *(e for q in going for e in q.episodes)}


def cancel_row(
    conn: sqlite3.Connection,
    row: Row,
    seasons: Collection[int],
    shown: Collection[tuple[int, int]],
    user: str,
) -> dict[str, object]:
    """stop_row, and what became of it: ``arrived``, how many of the episodes *shown* as arriving
    are here all the same, ``all``, whether everything is, and ``again``, what asks for what was
    stopped once more, a season at a time; none of a copy of what is here."""
    key, engine = row.media, _engine()
    copy = "copy" in row.item
    picked = {
        e
        for p in row.parts
        if not p.another
        for e in p.episodes
        if not seasons or e.season in seasons
    } | {EpisodeRef(*e) for e in shown}

    # Of a show with nothing here all is stopped, and with it what is still to come.
    followed = (
        key.kind == "tv"
        and conn.execute(
            "SELECT 1 FROM engine_series WHERE tmdb_id = ? AND monitor_new != 'none'",
            (key.tmdb_id,),
        ).fetchone()
    )
    listed = {e.season for p in row.parts for e in p.episodes}
    if copy:
        stop_row(conn, row, seasons, user=user)
        return {"arrived": 0, "all": False, "again": []}
    try:
        whole = not engine.files_of(key)
        try:
            stop_row(conn, row, seasons, user=user)
        except JobError as exc:
            # It may have come in while it was pressed.
            came = exc.code in ("importing", "changed") and _here(engine, key)
            if not came or not (key.kind == "movie" or (picked and picked <= came)):
                raise
        there = _here(engine, key)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    if key.kind == "movie":
        return {"arrived": len(there), "all": bool(there), "again": [] if there else [{}]}
    left = sorted(picked - there, key=lambda e: (e.season, e.number))
    again: list[dict[str, object]] = []
    if left and whole and followed and listed <= (set(seasons) or listed):
        return {"arrived": 0, "all": False, "again": [{}]}
    for season in sorted({e.season for e in left}):
        numbers = [e.number for e in left if e.season == season]
        again.append({"season": season} | ({} if whole else {"episodes": numbers}))
    arrived = sum(EpisodeRef(*e) in there for e in set(shown))
    return {"arrived": arrived, "all": not left, "again": again}


def _looks_again(row: Row) -> bool:
    """Whether *row* is nothing but a search for another copy: the queue lists nothing of it."""
    return all(p.another and p.download is None for p in row.parts)


def stop_title(
    conn: sqlite3.Connection,
    row: Row,
    seasons: Collection[int] = (),
    *,
    copies: bool = True,
    user: str | None = None,
) -> None:
    """Stop the engine fetching what *row* lists and is not here yet, of *seasons* alone where
    any are given, so that later episodes still come. A film stops being wanted, as does a show
    none of which is here when all it lists is picked. A search for another copy is ended. A
    copy on its way to take the place of one that is here is dropped alone, and not at all
    without *copies*. The library's files stay. Of the asks it ends, *user*'s own is closed though
    some of it is here."""
    key = row.media
    if key is None:
        raise JobError("changed", _CHANGED)
    engine = _engine()
    looking_again = _looks_again(row)
    try:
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
        close_stopped(conn, engine, key, user, seasons or None)
        forget_asked(key.kind, key.tmdb_id)
        if user is not None:
            cancelled.note(conn, engine, key, user, seasons or None, copy="copy" in row.item)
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


def _drop_copies(engine: Engine, downloads: Sequence[QueueItem]) -> None:
    """Drop these downloads, leaving what they are for as wanted as it was."""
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


def another_copy(row: Row) -> None:
    """Drop each download of *row* that is stuck, and have the engine fetch another copy."""
    _check_offered(row, "another")
    stuck = [
        p.download.ref
        for p in row.parts
        if p.download is not None and p.stuck == "other" and not p.download.unfetched
    ]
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


def cancel_request(
    conn: sqlite3.Connection, row: Row, user: str, shown: Collection[tuple[int, int]] = ()
) -> dict[str, object]:
    """Take back *user*'s own request of *row*'s title, stopping the title only where that
    request is what started it and nobody else waits for it. A title they did not ask for is
    answered as one that is not there. What is already being put in its place, or is in it, stays.
    Returns ``arrived`` and ``all`` as cancel_row does, and as ``again`` the seasons that a new
    request for the same names, as ``SeasonPicks`` takes them: none of a film, nor of a show asked
    for whole."""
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
    engine = _engine()
    listed = {e for p in row.parts for e in p.episodes} | {EpisodeRef(*e) for e in shown}
    picked = {None} if key.kind == "movie" else listed | row.arrived
    try:
        title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        found = engine.states([key]).get(key)
        before = _here(engine, key)
    except EngineError as exc:
        raise _engine_error(exc) from exc
    going = row.searches or any(d.stoppable for d in row.downloads)
    too_late = not going and bool(picked) and picked <= before
    tvdb_id = title.tvdb_id if title else None
    # Specials are no part of a show asked for whole.
    every = frozenset(s.number for s in found.seasons if s.number) if found else frozenset()
    again: dict[str, list[int]] = {}
    if key.kind == "tv" and (named := requested.seasons_of(conn, user, key.tmdb_id)) is not None:
        # One held only as a mail notice does not say.
        again = {"search_seasons": sorted(named or {e.season for e in listed})}
    started = requested.forget(conn, user, key.kind, key.tmdb_id, tvdb_id, now_utc(), every)
    forget_asked(key.kind, key.tmdb_id)
    # What has stopped being fetched: of a film all of it where None.
    ended: frozenset[int] | None = frozenset()
    if started != frozenset() and not too_late:
        try:
            _stop_started(conn, row, started)
            ended = started
        except JobError as exc:
            # The request is gone, and the answer is the same: only an admin is told.
            logger.warning("downloads.cancelled_request_not_stopped key=%s: %s", key, exc.message)
    forget_built()
    there = before
    if not too_late:
        try:
            there = _here(engine, key)
        except EngineError:
            # The request is gone all the same.
            logger.warning("downloads.cancelled_request_not_read_again key=%s", key, exc_info=True)
        # It may have come in while it was pressed.
        too_late = bool(picked - before) and picked <= there
    # Cancelled is only what stopped: not what goes on for another, nor a copy, which never does.
    if not too_late and ended != frozenset() and "copy" not in row.item:
        if ended is None or key.kind == "movie":
            cancelled.note(conn, engine, key, user, own=True)
        else:
            theirs = set(again.get("search_seasons") or {e.season for e in listed})
            gone = theirs & ended
            whole = "search_seasons" not in again and gone == theirs
            if gone or (whole and requested.TO_COME in ended):
                cancelled.note(conn, engine, key, user, None if whole else gone, own=True)
    return {
        "arrived": 0 if "copy" in row.item else sum(EpisodeRef(*e) in there for e in set(shown)),
        "all": too_late,
        "again": [] if too_late else [again],
    }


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
