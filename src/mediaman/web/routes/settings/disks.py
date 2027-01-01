"""Admin JSON routes of the disks: what Disk space and a disk's own page show, and what an admin
does with a disk.

A page asks for the list every few seconds, so it reads no disk: the figures are the ones Disk
space keeps and the rest is what the last look stored. Where a disk has to be looked at, the look
is waited for two seconds at most. Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sqlite3
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.platform.db import get_db, open_thread_connection, write_transaction
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.platform.storage import _FORBIDDEN_ROOTS, configured_delete_roots
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.dashboard import kept_reading
from mediaman.web.routes.dashboard._data import DISKS_SILENT
from mediaman.web.routes.settings.engine_common import reauth_refusal, require_engine, throttled

# The engine's code is imported where it is used: with downloads off the app loads none of it.
if TYPE_CHECKING:
    from mediaman.domain.disks import adding, emptying
    from mediaman.domain.engine.library import places

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/disks", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_DiskId = Annotated[int, Path(ge=1, le=10**18)]
_KINDS = ("movie", "tv", "anime")
#: The codes the page knows, for those ``emptying`` has other words for.
_STOP_CODES = {
    "last_disk": "last",
    "kept_dont_fit": "kept_too_large",
    "no_room": "changed",
    "not_in_use": "changed",
}
#: The states of a disk that is listed; one being added is shown by the page that adds it.
_LISTED = ("in_use", "emptying", "empty", "gone")

_candidate_reads: DiskReads[list[adding.Candidate]] = DiskReads(1)
_path_reads: DiskReads[bool] = DiskReads(4, keeps=False)
_room_reads: DiskReads[tuple[int, int]] = DiskReads(4, keeps=False)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Add(_Body):
    path: Annotated[str, Field(min_length=1, max_length=4096)]
    name: Annotated[str, Field(max_length=200)]


class _Name(_Body):
    name: Annotated[str, Field(max_length=200)]


class _Retry(_Body):
    plex_path: Annotated[str, Field(max_length=4096)] | None = None


class _Stop(_Body):
    evict: bool = False
    seen: Annotated[str, Field(max_length=200)] | None = None


def _silent() -> JSONResponse:
    return _said("disks_silent", 503, DISKS_SILENT)


def _said(code: str, status: int, sentence: str, **more: object) -> JSONResponse:
    """A refusal with its sentence, which the page shows for a code it has no words of."""
    return respond_err(code, status=status, message=sentence, said=sentence, **more)


def _found(disk_id: int, *states: str) -> places.Disk:
    """The disk, where there is one in one of *states* (any, with none named); else 404."""
    from mediaman.domain.engine.library import places

    disk = places.disk(get_db(), disk_id)
    if disk is None or (states and disk.state not in states):
        raise HTTPException(404, "No such disk.")
    return disk


def _write(admin: str, what: str) -> JSONResponse | None:
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is None:
        logger.info("disks.%s user=%r", what, admin)
    return refused


# === The list ===


def _figures(request: Request, username: str) -> dict[int, dict[str, Any]]:
    """What Disk space's kept reading says of each disk, by its id; nothing while there is none."""
    try:
        stats = kept_reading(request, username)[0].stats
    except HTTPException:
        return {}
    found: dict[int, dict[str, Any]] = {}
    storage: Any = stats["storage"]
    for disk in storage["disks"]:
        if disk["id"] is not None and disk["readable"]:
            found.setdefault(disk["id"], disk)
    return found


def _by_kind(figures: Mapping[str, Any] | None) -> dict[str, dict[str, int]]:
    kinds = figures["kinds"] if figures else {}
    return {
        kind: {
            "bytes": kinds.get(kind, {}).get("size_bytes", 0),
            "may_go": kinds.get(kind, {}).get("reclaimable_bytes", 0),
        }
        for kind in (*_KINDS, "other")
    }


def _kinds_held(conn: sqlite3.Connection, disk: places.Disk) -> list[str]:
    """The kinds of the libraries the disk has folders for."""
    from mediaman.domain.engine import config_store

    settings = config_store.list_library_settings(conn)
    by_library = {s["plex_library_id"]: s["kind"] for s in settings}
    by_root = {s["root_folder_id"]: s["kind"] for s in settings}
    held = {by_library.get(r.library or "") or by_root.get(r.id) for r in disk.roots}
    return [kind for kind in _KINDS if kind in held]


def _no_leave(folders: Collection[str]) -> list[str]:
    """Those of *folders* mediaman may not delete in. Compared as text, as setup does: no disk
    is looked at."""
    configured = configured_delete_roots()
    roots = [os.path.normpath(root) for root in configured if os.path.isabs(root)]
    # One root that may not be used and nothing at all is deleted.
    if len(roots) != len(configured) or any(root in _FORBIDDEN_ROOTS for root in roots):
        roots = []
    return [
        folder
        for folder in folders
        if not any(folder == r or folder.startswith(r.rstrip("/") + "/") for r in roots)
    ]


def _delete_line(folders: Collection[str]) -> str | None:
    """The line that lets mediaman delete in *folders* beside where it may already; None with no
    folder, or one the line cannot carry."""
    if not folders or any(":" in f or "," in f for f in folders):
        return None
    kept = [
        os.path.normpath(root)
        for root in configured_delete_roots()
        if os.path.isabs(root)
        and os.path.normpath(root) not in _FORBIDDEN_ROOTS
        and "," not in root
    ]
    return "MEDIAMAN_DELETE_ROOTS: " + ":".join(dict.fromkeys([*kept, *folders]))


def _moving(conn: sqlite3.Connection, disk_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT CASE m.kind WHEN 'movie' THEN"
        " (SELECT title FROM engine_movies WHERE id = m.title_id)"
        " ELSE (SELECT title FROM engine_series WHERE id = m.title_id) END AS title,"
        " m.season, d.name AS target FROM engine_moves m JOIN engine_disks d ON d.id = m.to_disk"
        " WHERE m.from_disk = ? AND m.state IN ('copying', 'copied', 'switched') ORDER BY m.id",
        (disk_id,),
    ).fetchone()
    if row is None:
        return None
    return {"title": row["title"], "season": row["season"], "to": row["target"]}


def _bytes_on(conn: sqlite3.Connection, disk_id: int) -> int:
    """The bytes of the films' and episodes' files on the disk."""
    total = 0
    for kind, files, slots in (
        ("movie", "engine_movie_files", "engine_movies"),
        ("episode", "engine_episode_files", "engine_episodes"),
    ):
        total += conn.execute(
            f"SELECT COALESCE(SUM(f.size_bytes), 0) FROM {files} f"  # nosec B608
            f" WHERE f.id IN (SELECT file_id FROM {slots}) AND f.id IN"
            " (SELECT p.file_id FROM engine_file_places p JOIN engine_root_folders r"
            "  ON r.id = p.root_folder_id WHERE p.kind = ? AND r.disk_id = ?)",
            (kind, disk_id),
        ).fetchone()[0]
    return total


def _emptying(conn: sqlite3.Connection, disk_id: int, since: str | None) -> dict[str, Any]:
    from mediaman.domain.disks import emptying

    # A switched title's files are the target's already; one still being copied is still here.
    gone, under_way = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN state IN ('switched', 'done') THEN bytes_total END), 0),"
        " COALESCE(SUM(CASE WHEN state IN ('copying', 'copied') THEN bytes_done END), 0)"
        " FROM engine_moves WHERE from_disk = ? AND updated_at >= ?",
        (disk_id, since or ""),
    ).fetchone()
    left = emptying.left(conn, disk_id)
    moved = gone + under_way
    of = max(gone + _bytes_on(conn, disk_id) - left.no_room_bytes, moved)
    # One move that finds Plex silent holds them all.
    silent = conn.execute(
        "SELECT 1 FROM engine_moves WHERE error = 'plex_silent'"
        " AND state IN ('queued', 'copying', 'copied', 'switched')"
    ).fetchone()
    return {
        "silent": silent is not None,
        "moved": moved,
        "of": of,
        "percent": min(100 * moved // of, 100) if of else 100,
        "left": [why._asdict() for why in left.stays],
        "rest_moved": left.rest_moved,
    }


def _away(conn: sqlite3.Connection, disk: places.Disk, row: sqlite3.Row) -> dict[str, Any]:
    from mediaman.domain.disks import absence, clock
    from mediaman.domain.engine.library import presence

    since = parse_iso_utc(row["away_since"])
    assert since is not None
    # Where Plex reads it, it is back for everybody but mediaman, and nothing is asked.
    restart = row["plex_sees"] == 1
    can_go = (
        not restart and disk.state in ("in_use", "emptying") and absence._replaceable(conn, disk)
    )
    counts_on = None
    if can_go and row["answer"] != "coming":
        counted = clock.Absence(away_seconds=row["away_seconds"] or 0)
        # From the last look, as the time since counts at the next one; never named later.
        looked = parse_iso_utc(row["looked_at"]) or now_utc()
        counts_on = clock.counts_on(counted, looked).replace(second=0, microsecond=0).isoformat()
    return {
        "since": since.isoformat(),
        "asked": row["asked_at"] is not None,
        "answer": row["answer"],
        "counts_on": counts_on,
        "can_go": can_go,
        "restart": restart,
        "replaced": presence.is_replaced(conn, disk.id),
        "was": disk.state,
    }


def _gone(row: sqlite3.Row) -> dict[str, Any]:
    said = json.loads(row["gone_said"] or "{}")
    return {
        "at": row["gone_at"],
        "by": said.get("by", "week"),
        **{fate: said.get(fate, 0) for fate in ("kept", "partly", "others")},
        "restart": row["plex_sees"] == 1,
    }


def _disk(
    conn: sqlite3.Connection,
    disk: places.Disk,
    listed: list[places.Disk],
    figures: Mapping[str, Any] | None,
) -> dict[str, Any]:
    from mediaman.domain.disks import adding, measuring

    row = conn.execute("SELECT * FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    is_away = row["away_since"] is not None
    moving = None if disk.state == "gone" else _moving(conn, disk.id)
    emptying = _emptying(conn, disk.id, row["emptying_at"]) if disk.state == "emptying" else None
    if disk.state == "gone":
        state = "gone"
    elif is_away:
        state = "away"
    elif disk.state in ("empty", "emptying"):
        state = disk.state
    else:
        state = "moving" if moving else "ok"
    in_use = disk.state == "in_use" and not is_away
    return {
        "id": disk.id,
        "name": disk.name,
        "path": disk.path,
        "total": figures["total_bytes"] if figures else 0,
        # Kept while the disk is out, so that its card keeps its place.
        "size": (figures["total_bytes"] if figures else 0) or measuring.size(conn, disk.id),
        "free": figures["free_bytes"] if figures else 0,
        "by_kind": _by_kind(figures),
        "holds": _kinds_held(conn, disk),
        # Bytes a second, and when that was measured; none of a disk that is yet to be.
        "speed": disk.speed,
        "measured_at": row["measured_at"],
        "shared": disk.shared,
        "can_share": (
            in_use
            and not disk.shared
            and not disk.bad
            and disk.id not in adding.unended(conn)
            and adding.can_serve_more(conn, disk)
        ),
        "can_stop": in_use and any(d.state == "in_use" and d.id != disk.id for d in listed),
        "state": state,
        # Beside the state, which it changes nothing of; of a disk that is out it says nothing.
        "errors": disk.bad and not is_away and disk.state != "gone",
        "moving": moving,
        "emptying": emptying,
        "away": _away(conn, disk, row) if is_away and disk.state != "gone" else None,
        "gone": _gone(row) if disk.state == "gone" else None,
        "no_leave": [] if disk.state == "gone" else _no_leave([r.path for r in disk.roots]),
    }


def _being_set_up(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The disks whose setup has begun and not ended, for a page that did not start it."""
    from mediaman.domain.disks import adding
    from mediaman.domain.engine.library import places

    def room(path: str) -> tuple[int, int]:
        usage = shutil.disk_usage(path)
        return usage.total, usage.free

    def state(disk_id: int) -> str:
        steps = adding._setup(conn, disk_id).values()
        if any(step["state"] == "failed" or step["code"] == "nzbget_paused" for step in steps):
            return "needs_you"
        if any(step["code"] == "nzbget_busy" for step in steps):
            return "waiting"
        return "working"

    unended = adding.unended(conn)
    found = []
    for disk in places.disks(conn, "adding", "in_use"):
        if disk.id in unended:
            total, free = _room_reads.read(disk.path, room) or (0, 0)
            found.append(
                {
                    "id": disk.id,
                    "name": disk.name,
                    "path": disk.path,
                    "total": total,
                    "free": free,
                    "state": state(disk.id),
                }
            )
    return found


def _kept_first(
    tiers: list[list[places.Disk]], listed: list[places.Disk], told: list[dict[str, Any]]
) -> bool:
    """Whether a disk kept to its own libraries takes new titles before the first tier does."""
    from mediaman.domain.disks import rules

    if not tiers:
        return False
    kept = [
        disk
        for disk, said in zip(listed, told, strict=True)
        if not disk.shared and said["state"] in ("ok", "moving") and not said["errors"]
    ]
    fastest = rules.by_speed([*(d for tier in tiers for d in tier), *kept])[0]
    return any(d in kept for d in fastest)


@router.get("")
def list_disks(request: Request, username: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import moves
    from mediaman.domain.engine.library import places

    conn = get_db()
    listed = places.disks(conn, *_LISTED)
    figures = _figures(request, username) if listed else {}
    disks = [_disk(conn, d, listed, figures.get(d.id)) for d in listed]
    tiers = moves.tiers(conn)
    return respond_ok(
        {
            "shared": places.is_shared(conn),
            "disks": disks,
            # The way titles go as they age: the disks' ids, those of one tier together.
            "tiers": [[d.id for d in tier] for tier in tiers],
            "kept_first": _kept_first(tiers, listed, disks),
            "delete_line": _delete_line([f for d in disks for f in d["no_leave"]]),
            "adding": _being_set_up(conn),
        }
    )


# === Adding a disk ===


def _candidates(request: Request) -> list[adding.Candidate] | None:
    """The disks that can be taken up; None where they do not answer in time."""
    from mediaman.domain.disks import adding
    from mediaman.domain.engine.live.config import build_download_setup

    state = request.app.state

    def read(_: str) -> list[adding.Candidate]:
        with contextlib.closing(open_thread_connection(state.db_path)) as own:
            setup = build_download_setup(own, state.config.secret_key)
            return adding.candidates(own, None if setup is None else setup.client)

    return _candidate_reads.read(state.db_path, read)


def _refusal(exc: adding.Refused) -> JSONResponse:
    from mediaman.domain.disks import adding

    status = 422 if exc.code in ("bad_name", "bad_path") else 409
    more = (
        {"folders": exc.folders, "line": _delete_line(exc.folders)}
        if isinstance(exc, adding.NoLeave)
        else {}
    )
    return _said(exc.code, status, str(exc), **more)


@router.get("/candidates")
def offer_disks(request: Request) -> JSONResponse:
    from mediaman.domain.disks import adding
    from mediaman.domain.engine import config_store

    found = _candidates(request)
    if found is None:
        return _silent()
    conn = get_db()
    libraries = adding._libraries(conn, adding._plex(conn))
    if libraries is None:
        return _said("plex_silent", 409, "Plex isn’t answering. Try again once it does.")
    kinds = {s["plex_library_id"]: s["kind"] for s in config_store.list_library_settings(conn)}

    def closed(path: str, disk_id: int | None) -> list[str]:
        made = adding._missing(conn, path, disk_id, libraries)
        return _no_leave(list((made or {}).values()))

    offered = [(c, closed(c.path, c.disk_id)) for c in found]
    return respond_ok(
        {
            "disks": [
                {
                    "path": c.path,
                    "name": c.name,
                    "total": c.total,
                    "free": c.free,
                    "why_not": c.why_not,
                    "holds": [k for k in _KINDS if k in {kinds.get(x) for x in c.libraries}],
                    "disk_id": c.disk_id,
                    "no_leave": folders,
                    "delete_line": _delete_line(folders),
                }
                for c, folders in offered
            ],
            "libraries": [
                {"id": library, "name": one.title, "kind": one.kind}
                for library, one in libraries.items()
            ],
        }
    )


@router.post("")
def add_disk(request: Request, body: _Add, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import adding

    if refused := _write(admin, "add"):
        return refused
    # begin looks at the disks itself and waits for them however long: asked here first.
    if _candidates(request) is None:
        return _silent()
    try:
        disk_id = adding.begin(get_db(), body.path, body.name)
    except adding.Refused as exc:
        return _refusal(exc)
    return respond_ok({"id": disk_id}, status=202)


@router.post("/{disk_id}/share")
def share_disk(
    request: Request, disk_id: _DiskId, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.disks import adding

    _found(disk_id)
    if refused := _write(admin, "share"):
        return refused
    if _candidates(request) is None:
        return _silent()
    try:
        adding.share(get_db(), disk_id)
    except adding.Refused as exc:
        return _refusal(exc)
    return respond_ok({"id": disk_id}, status=202)


@router.get("/{disk_id}/setup")
def read_setup(disk_id: _DiskId) -> JSONResponse:
    from mediaman.domain.disks import adding

    disk = _found(disk_id, "adding", "in_use")
    conn = get_db()
    stored = adding._setup(conn, disk_id)
    steps = {
        name: {key: step.get(key) for key in ("state", "code", "said")}
        for name, step in stored.items()
    }
    for step in steps.values():
        if step["code"] == "no_leave":
            libraries = adding._libraries(conn, adding._plex(conn))
            missing = libraries and adding._missing(conn, disk.path, disk_id, libraries)
            folders = list((missing or {}).values())
            step["folders"], step["line"] = folders, _delete_line(folders)
    ready = disk_id not in adding.unended(conn)
    # Only one that was never in use can be given up.
    return respond_ok({"ready": ready, "steps": steps, "can_cancel": disk.state == "adding"})


@router.post("/{disk_id}/setup")
def try_setup_again(
    disk_id: _DiskId, body: _Retry, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.disks import adding

    disk = _found(disk_id)
    if refused := _write(admin, "retry"):
        return refused
    if _path_reads.read(disk.path, lambda path: os.path.exists(path) or True) is None:
        return _silent()
    try:
        adding.retry(get_db(), disk_id, body.plex_path)
    except adding.Refused as exc:
        return _refusal(exc)
    return respond_ok()


@router.put("/{disk_id}")
def rename_disk(
    disk_id: _DiskId, body: _Name, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    _found(disk_id)
    if refused := _write(admin, "rename"):
        return refused
    name = body.name.strip()
    if not 0 < len(name) <= 64 or not name.isprintable():
        return _said("bad_name", 422, "Give the disk a name.")
    conn = get_db()
    with write_transaction(conn):
        others = conn.execute("SELECT name FROM engine_disks WHERE id != ?", (disk_id,))
        if name.casefold() in {row["name"].casefold() for row in others}:
            return _said("name_taken", 409, "Another disk has that name.")
        conn.execute("UPDATE engine_disks SET name = ? WHERE id = ?", (name, disk_id))
    return respond_ok()


# === Emptying a disk ===


def _not_emptied(exc: emptying.Refused) -> JSONResponse:
    return _said(_STOP_CODES.get(exc.code, exc.code), 409, str(exc))


@router.get("/{disk_id}/stop")
def would_stop(disk_id: _DiskId) -> JSONResponse:
    from mediaman.domain.disks import emptying

    _found(disk_id)
    try:
        would = emptying.would(get_db(), disk_id)
    except emptying.Refused as exc:
        return _not_emptied(exc)
    return respond_ok(
        {
            "fits": would.fits,
            "short": would.short_bytes,
            "evicts": would.evicts,
            "kept_fit": would.kept_fit,
            "may_evict": would.may_evict,
            "stays": would.stays,
            "seen": would.seen,
        }
    )


@router.post("/{disk_id}/stop")
def stop_disk(
    disk_id: _DiskId,
    body: _Stop,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    from mediaman.domain.disks import emptying

    _found(disk_id)
    refused = _write(admin, "stop")
    # Leave to evict takes titles away, as the settings that say what may be evicted do.
    if refused is None and body.evict:
        refused = reauth_refusal(get_db(), session_token, admin)
    if refused is not None:
        return refused
    try:
        emptying.stop_using(get_db(), disk_id, evict=body.evict, seen=body.seen)
    except emptying.Refused as exc:
        return _not_emptied(exc)
    return respond_ok()


@router.post("/{disk_id}/keep")
def keep_disk(disk_id: _DiskId, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import emptying

    _found(disk_id)
    if refused := _write(admin, "keep"):
        return refused
    try:
        emptying.keep_using(get_db(), disk_id)
    except emptying.Refused as exc:
        return _not_emptied(exc)
    return respond_ok()


@router.post("/{disk_id}/use")
def use_disk_again(disk_id: _DiskId, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import emptying

    _found(disk_id)
    if refused := _write(admin, "use"):
        return refused
    try:
        emptying.use_again(get_db(), disk_id)
    except emptying.Refused as exc:
        return _not_emptied(exc)
    return respond_ok()


# === A disk that is away ===


@router.post("/{disk_id}/coming")
def say_coming(disk_id: _DiskId, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import absence

    _found(disk_id)
    if refused := _write(admin, "coming"):
        return refused
    absence.answer(get_db(), disk_id, "coming")
    return respond_ok()


def _can_go(disk_id: int) -> bool:
    disk = _found(disk_id)
    conn = get_db()
    row = conn.execute("SELECT * FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    return row["away_since"] is not None and _away(conn, disk, row)["can_go"]


def _cannot_go() -> JSONResponse:
    return respond_err("refused", status=409, message="This disk can’t be counted as gone now.")


@router.get("/{disk_id}/gone")
def would_be_gone(disk_id: _DiskId) -> JSONResponse:
    from mediaman.domain.disks import absence

    if not _can_go(disk_id):
        return _cannot_go()
    conn = get_db()
    kept, partly, others = absence.would_leave(conn, disk_id)
    evicts = read_eviction_config(conn).mode == "on"
    return respond_ok({"kept": kept, "partly": partly, "others": others, "evicts": evicts})


@router.post("/{disk_id}/gone")
def count_disk_as_gone(
    disk_id: _DiskId,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    from mediaman.domain.disks import absence

    can_go = _can_go(disk_id)
    refused = _write(admin, "gone") or reauth_refusal(get_db(), session_token, admin)
    if refused is not None:
        return refused
    if not can_go:
        return _cannot_go()
    try:
        absence.count_as_gone(get_db(), disk_id, by="person")
    except absence.Refused as exc:
        return respond_err("refused", status=409, message=str(exc))
    return respond_ok()


@router.delete("/{disk_id}")
def take_disk_off(disk_id: _DiskId, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.disks import absence, adding

    disk = _found(disk_id)
    if refused := _write(admin, "take_off"):
        return refused
    conn = get_db()
    plex = adding._plex(conn)
    if disk.state not in ("gone", "adding"):
        said = "Only a disk that counts as gone can be taken off the list."
    elif plex is None:
        said = "Plex isn’t answering. Try again once it does."
    else:
        take = adding.give_up if disk.state == "adding" else absence.take_off
        try:
            take(conn, plex, disk_id)
        except (absence.Refused, adding.Refused) as exc:
            said = str(exc)
        else:
            return respond_ok()
    return respond_err("refused", status=409, message=said)
