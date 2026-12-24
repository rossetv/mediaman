"""What the storage meter and the panel's Storage tab show, and the notices over them.

Figures come from `mediaman.domain.eviction.line`, so the meter, the panel and Settings
all say the same Available. Reads of the database live in
`mediaman.web.repository.dashboard`.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from mediaman.domain.downloads.space import disk_state, limit_goes_on
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.disks import (
    LibraryDisk,
    disk_name,
    has_library_folders,
    libraries_without_folder,
)
from mediaman.domain.eviction.line import (
    GB,
    KINDS,
    Candidate,
    DiskFigures,
    Storage,
    available,
    left_today,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now, plex_sessions
from mediaman.domain.eviction.removed import WAITS_FOR
from mediaman.domain.eviction.run import LimitState, limit_states
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexNotConfigured
from mediaman.domain.media_actions.swap import held_apart
from mediaman.domain.setup import plex_server
from mediaman.platform.db import note_in_passing
from mediaman.platform.storage import get_aggregate_disk_usage
from mediaman.platform.storage.disk_reads import media_root_reads
from mediaman.shared.format import format_bytes
from mediaman.shared.settings_reader import ConfigDecryptError, plex_is_configured
from mediaman.shared.settings_reader import get_media_path as _get_media_path
from mediaman.shared.time import now_utc
from mediaman.web.repository.dashboard import (
    NoticeRow,
    fetch_deletions_called_off,
    fetch_evicted_progress,
    fetch_last_evicted,
    fetch_media_type_sizes,
    fetch_notices,
    read_meta,
    sum_reclaimed_bytes,
)

logger = logging.getLogger(__name__)

# A reading of what plays on Plex this young stands in for a new one: the figures only
# estimate, and the evictor reads the sessions itself when it removes anything.
_SESSIONS_FRESH_SECONDS = 30.0
# When Plex was last asked, and what plays there; None when it did not say.
_sessions_read: tuple[float, list[PlexSession] | None] | None = None
# Free space under these shares of the disks' whole size is called low and nearly out.
_LOW_SHARE = 0.10
_NEARLY_OUT_SHARE = 0.05

DISKS_SILENT = "The disks are not answering. Try again in a moment."

KIND_ROWS = (*KINDS, "other")
# What each notice is shown over; a notice about one disk is shown on the Storage tab alone.
_BOTH_TABS = ("storage", "reclaimable")
_NOTICE_TABS = {
    "making_room": _BOTH_TABS,
    "waiting": _BOTH_TABS,
    "waits": _BOTH_TABS,
    "off": _BOTH_TABS,
    "downloads_off": _BOTH_TABS,
    "held_file": _BOTH_TABS,
    "held_newer": _BOTH_TABS,
}


def _sessions(conn: sqlite3.Connection, secret_key: str) -> Callable[[], Sequence[PlexSession]]:
    """Reads what plays on Plex, asking it again only once the last answer is old."""

    def read() -> Sequence[PlexSession]:
        global _sessions_read
        now = time.monotonic()
        if _sessions_read is None or now - _sessions_read[0] >= _SESSIONS_FRESH_SECONDS:
            try:
                found = plex_sessions(conn, secret_key)
            except PlexNotConfigured:
                found = []
            except (PlexError, ConfigDecryptError):
                found = None
            _sessions_read = (now, found)
        if _sessions_read[1] is None:
            raise OSError("Plex did not answer")
        return _sessions_read[1]

    return read


#: What plays, as far as a disk's line is made from it: titles, and shows.
Plays = tuple[frozenset[str], frozenset[str]]


def _playing(conn: sqlite3.Connection, secret_key: str) -> PlayingNow:
    return playing_now(conn, _sessions(conn, secret_key))


def what_plays(conn: sqlite3.Connection, secret_key: str) -> Plays:
    """What plays now; no disk is read for it."""
    found = _playing(conn, secret_key)
    return found.media_ids, found.show_keys


def _disk_state(figures: DiskFigures, notice: NoticeRow | None) -> str:
    """What holds eviction on the disk: downloads_off, or its ``disk_state``."""
    if figures.held_by == "downloads_off":
        return figures.held_by
    return disk_state(
        notice.kind if notice else None,
        trusted=figures.disk.trusted,
        limit_reached=figures.held_by == "limit",
    )


def disk_states(st: Storage, notices: Iterable[NoticeRow]) -> dict[str, str]:
    """The state of each disk, by its key."""
    by_disk = {n.disk_key: n for n in notices}
    return {d.disk.disk_key: _disk_state(d, by_disk.get(d.disk.disk_key)) for d in st.disks}


@dataclass
class _Title:
    """The seasons of a show, or the one film, on the library disks."""

    key: str
    kind: str
    members: list[Candidate] = field(default_factory=list)

    @property
    def tag(self) -> str:
        """Kept, reclaimable, arrived_today or not_reclaimable, whichever comes first."""
        statuses = {c.status for c in self.members}
        if "kept" in statuses:
            return "kept"
        if any(c.evictable for c in self.members):
            return "reclaimable"
        return "arrived_today" if "arrived_today" in statuses else "not_reclaimable"


def titles_of(st: Storage) -> list[_Title]:
    """Each title on the library disks once, a show with all its seasons."""
    found: dict[str, _Title] = {}
    for disk in st.disks:
        for c in disk.line:
            key = c.show_rating_key or c.media_item_id
            found.setdefault(key, _Title(key, c.kind)).members.append(c)
    return list(found.values())


def _kind_figures(st: Storage, titles: list[_Title], states: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kind in KIND_ROWS:
        figures = st.by_kind[kind]
        row: dict[str, Any] = {
            "size_bytes": figures.size_bytes,
            "size": format_bytes(figures.size_bytes),
            "reclaimable_bytes": figures.reclaimable_bytes,
            "reclaimable": format_bytes(figures.reclaimable_bytes),
        }
        if kind != "other":
            of_kind = [t for t in titles if t.kind == kind]
            row.update(
                titles=len(of_kind),
                kept=sum(t.tag == "kept" for t in of_kind),
                reclaimable_titles=sum(t.tag == "reclaimable" for t in of_kind),
                arrived_today=sum(t.tag == "arrived_today" for t in of_kind),
                not_reclaimable=sum(t.tag == "not_reclaimable" for t in of_kind),
                disks=sorted(
                    {d.disk.disk_key for d in st.disks if any(c.kind == kind for c in d.line)}
                ),
            )
        out[kind] = row
    return out


def _disk_figures(d: DiskFigures, state: str) -> dict[str, Any]:
    keep = d.keep_free_bytes
    return {
        "key": d.disk.disk_key,
        "path": d.disk.name,
        "folders": list(d.disk.folders),
        "readable": d.disk.trusted,
        "reason": d.disk.reason,
        "state": state,
        "held_by": d.held_by,
        "total_bytes": d.total_bytes,
        "free_bytes": d.free_bytes,
        "keep_free_bytes": keep,
        "above_keep_free_bytes": d.free_bytes if d.would_be else max(d.free_bytes - keep, 0),
        "reclaimable_bytes": d.reclaimable_bytes,
        # What would go if eviction ran: the reclaimable figure is none while the disk is held.
        "evictable_bytes": sum(c.size_bytes for c in d.line if c.evictable),
        "available_bytes": d.available_bytes,
        "stays_bytes": d.stays_bytes,
        "other_bytes": d.other_bytes,
        "leaving_bytes": d.leaving_bytes,
    }


def _level(st: Storage, states: Iterable[str]) -> str:
    """The meter's warning: bad when eviction is stopped or what is available is nearly out,
    warn when a download waits or it runs low."""
    held = set(states)
    if held & {"untrusted", "stopped"}:
        return "bad"
    share = st.available_bytes / st.total_bytes if st.total_bytes else 1.0
    if share < _NEARLY_OUT_SHARE:
        return "bad"
    if share < _LOW_SHARE or "waiting" in held or "limit" in held:
        return "warn"
    return ""


def _figures_of(st: Storage, titles: list[_Title], states: dict[str, str]) -> dict[str, Any]:
    disks = [_disk_figures(d, states[d.disk.disk_key]) for d in st.disks]
    readable = any(d["readable"] and d["total_bytes"] for d in disks)
    out: dict[str, Any] = {
        "configured": True,
        "readable": readable,
        "level": _level(st, states.values()) if readable else "",
        "would_be": st.would_be,
        "total_bytes": st.total_bytes,
        "total": format_bytes(st.total_bytes),
        "free_bytes": st.free_bytes,
        "free": format_bytes(st.free_bytes),
        "keep_free_bytes": st.keep_free_bytes,
        "above_keep_free_bytes": sum(d["above_keep_free_bytes"] for d in disks),
        # What free space below keep-free takes off the sum, so the parts add up to available.
        "short_of_keep_free_bytes": max(
            sum(d["above_keep_free_bytes"] for d in disks)
            + st.reclaimable_bytes
            - st.available_bytes,
            0,
        )
        if not st.would_be
        else 0,
        "reclaimable_bytes": st.reclaimable_bytes,
        "reclaimable": format_bytes(st.reclaimable_bytes),
        "evictable_bytes": sum(d["evictable_bytes"] for d in disks),
        "available_bytes": st.available_bytes,
        "available": format_bytes(st.available_bytes),
        "stays_bytes": st.stays_bytes,
        "stays": format_bytes(st.stays_bytes),
        "other_bytes": st.other_bytes,
        "leaving_bytes": st.leaving_bytes,
        "disks": disks,
        "kinds": _kind_figures(st, titles, states),
    }
    return out


def _read_media_root(base_path: str) -> dict[str, int]:
    usage = get_aggregate_disk_usage(base_path)
    if not usage["total_bytes"]:
        raise OSError("no disk could be read")
    return usage


def _media_root_usage(base_path: str) -> dict[str, int]:
    """The usage of the disks under *base_path*; raises OSError when none could be read."""
    usage = media_root_reads.read(base_path, _read_media_root)
    if usage is None:
        raise OSError(f"No disk could be read under {base_path}")
    return usage


#: The media folder whose figures were last read, so that a restart does not forget there are any.
_MEDIA_READ = "media_root_read"


def _keep_media_read(conn: sqlite3.Connection, path: str) -> None:
    """Note that the media folder *path* was read, or, with "" that it could not be."""
    if path != _media_read(conn):
        note_in_passing(conn, _MEDIA_READ, path)


def _media_read(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_MEDIA_READ,)).fetchone()
    return "" if row is None else str(row[0])


def storage_shape(conn: sqlite3.Connection) -> str:
    """Which drawing ``space_reading`` will come to, as far as can be told with no disk waited for:
    of the ``libraries``' folders, of the ``whole`` media folder, once that has been read, or
    ``bare``, with nothing to draw.
    """
    if has_library_folders(conn):
        return "libraries"
    return "whole" if _media_read(conn) == _get_media_path() else "bare"


def _media_root_figures(conn: sqlite3.Connection) -> dict[str, Any]:
    """The figures of the whole media folder, for a setup with no folder set per library.

    Nothing is known of its disks, so nothing is evicted there: all that is free is available.
    """
    try:
        usage = _media_root_usage(_get_media_path())
        total, used, free = usage["total_bytes"], usage["used_bytes"], usage["free_bytes"]
        readable = True
    except (OSError, KeyError):
        total = used = free = 0
        readable = False
    _keep_media_read(conn, _get_media_path() if readable else "")
    sizes = fetch_media_type_sizes(conn)
    held = {
        "movie": sizes.get("movie", 0),
        "tv": sum(sizes.get(t, 0) for t in ("tv_season", "tv", "season")),
        "anime": sum(sizes.get(t, 0) for t in ("anime_season", "anime")),
    }
    # The sizes also count titles the disk may no longer hold: they never add up to more than it does.
    fit = min(1.0, used / sum(held.values())) if used and sum(held.values()) else 1.0
    sized = {k: int(v * fit) for k, v in held.items()}
    sized["other"] = max(0, used - sum(sized.values())) if used else 0
    return {
        "configured": False,
        "readable": readable,
        "level": "",
        "would_be": True,
        "total_bytes": total,
        "total": format_bytes(total),
        "free_bytes": free,
        "free": format_bytes(free),
        "keep_free_bytes": 0,
        "above_keep_free_bytes": free,
        "short_of_keep_free_bytes": 0,
        "reclaimable_bytes": 0,
        "reclaimable": format_bytes(0),
        "evictable_bytes": 0,
        "available_bytes": free,
        "available": format_bytes(free),
        "stays_bytes": used,
        "stays": format_bytes(used),
        "other_bytes": sized["other"],
        "disks": [],
        "kinds": {
            kind: {
                "size_bytes": n,
                "size": format_bytes(n),
                "reclaimable_bytes": 0,
                "reclaimable": format_bytes(0),
                **(
                    {}
                    if kind == "other"
                    else {
                        "titles": 0,
                        "kept": 0,
                        "reclaimable_titles": 0,
                        "arrived_today": 0,
                        "not_reclaimable": 0,
                        "disks": [],
                    }
                ),
            }
            for kind, n in sized.items()
        },
    }


def _show_storage(storage: dict[str, Any], plex_configured: bool) -> bool:
    """Without Plex the storage card is hidden only when it has nothing to show."""
    return plex_configured or bool(
        storage["total_bytes"] or any(k["size_bytes"] for k in storage["kinds"].values())
    )


def _notice_dict(kind: str, **fields: Any) -> dict[str, Any]:
    return {"kind": kind, "tabs": list(_NOTICE_TABS.get(kind, ("storage",))), **fields}


def _waiting(held: str | None) -> list[str]:
    """The titles of the downloads a stopped disk leaves waiting."""
    try:
        return [str(h["title"]) for h in json.loads(held)] if held else []
    except (ValueError, TypeError, KeyError):
        return []


def _disk_notices(
    conn: sqlite3.Connection,
    st: Storage,
    cfg: EvictionConfig,
    notices: Sequence[NoticeRow],
    limits: Mapping[str, LimitState],
) -> list[dict[str, Any]]:
    by_disk = {n.disk_key: n for n in notices}
    out: list[dict[str, Any]] = []
    for d in st.disks:
        key = d.disk.disk_key
        state = _disk_state(d, by_disk.get(key))
        n = by_disk.get(key)
        need = n.need_bytes if n else None
        title = n.for_title if n else None
        if state == "untrusted":
            out.append(
                _notice_dict(
                    "untrusted", disk=key, reason=d.disk.reason or (n.detail if n else None)
                )
            )
        elif state == "stopped" and n:
            out.append(
                _notice_dict(
                    "stopped", disk=key, title=title, reason=n.detail, waiting=_waiting(n.held)
                )
            )
        elif state == "limit":
            out.append(
                _notice_dict(
                    "limit",
                    disk=key,
                    title=title,
                    need_bytes=need,
                    next_bytes=n.next_bytes if n else None,
                    allow_bytes=cfg.daily_limit_gb * GB,
                    allow_gb=cfg.daily_limit_gb,
                    left_bytes=left_today(conn, key, cfg, now_utc()),
                    # Sent back with the press, which allows nothing once it has changed.
                    seen=limits[key]._asdict(),
                    # A disk held by the limit can have no notice yet.
                    goes_on=n is None
                    or limit_goes_on(n.need_bytes, n.next_bytes, cfg.daily_limit_gb),
                )
            )
        elif state == "waiting" and n:
            out.append(_notice_dict("waiting", disk=key, title=title, need_bytes=need))
        elif state == "making_room" and n and n.detail not in WAITS_FOR:
            count, freed = fetch_evicted_progress(conn, n.detail or "", n.updated_at or "")
            out.append(
                _notice_dict(
                    "making_room",
                    disk=key,
                    title=title,
                    need_bytes=need,
                    evicted=count,
                    freed_bytes=freed,
                    since=n.updated_at,
                )
            )
    names = {d.disk.disk_key: d.disk.name for d in st.disks}
    return [{**n, "name": names[n["disk"]]} for n in out]


def _notices(
    conn: sqlite3.Connection,
    st: Storage | None,
    cfg: EvictionConfig,
    rows: Sequence[NoticeRow],
    limits: Mapping[str, LimitState],
) -> list[dict[str, Any]]:
    if cfg.mode != "off" and engine_mode() != "on":
        # Nothing is evicted, so what a pass last said of the disks no longer holds.
        out = [_notice_dict("downloads_off")]
    else:
        out = _disk_notices(conn, st, cfg, rows, limits) if st else []
        if st and cfg.mode != "off" and (libraries := libraries_without_folder(conn)):
            out.append(_notice_dict("no_folder", libraries=libraries))
        # One is enough: a client that is silent removes nothing either.
        if said := [words for wait, words in WAITS_FOR.items() if wait in {n.detail for n in rows}]:
            out.append(_notice_dict("waits", say=said[0]))
        for n in rows:
            if n.kind == "cannot_tell":
                out.append(_notice_dict("cannot_tell", title=n.for_title, detail=n.detail))
        if cfg.mode == "off":
            out.append(_notice_dict("off"))
    if reason := plex_server.trouble(conn):
        out.append(_notice_dict("plex_server", reason=reason))
    held = held_apart(conn)
    for why, kind in (
        ("failed", "held_file"),
        ("newer", "held_newer"),
    ):
        if files := [{"title": t, "path": p} for t, p, said in held if said == why]:
            out.append(_notice_dict(kind, files=files))
    if read_meta(conn, "upgrade_notice") == "pending":
        out.append(_notice_dict("upgrade", called_off=fetch_deletions_called_off(conn)))
    return out


def _foot(cfg: EvictionConfig, states: dict[str, str], names: dict[str, str]) -> dict[str, Any]:
    """What the panel's foot says first: off, downloads off, a disk stopped or held, a
    download waiting, else idle."""
    if cfg.mode == "off":
        return {"state": "off", "disk": None}
    if engine_mode() != "on":
        return {"state": "downloads_off", "disk": None}
    for wanted, name in (
        (("untrusted", "stopped"), "stopped"),
        (("limit",), "limit"),
        (("waiting",), "waiting"),
    ):
        for key, state in states.items():
            if state in wanted:
                return {"state": name, "disk": key, "name": names[key]}
    return {"state": "idle", "disk": None}


def title_name(title: str, season_number: int | None, show_title: str | None = None) -> str:
    """A film's title, or a season's as "Show · Season 2"."""
    if season_number is None:
        return title
    show = show_title or title
    return f"{show} · " + ("Specials" if season_number == 0 else f"Season {season_number}")


def eviction_reason(detail: str | None, disks: Sequence[LibraryDisk] = ()) -> dict[str, str | None]:
    """What the room was for, from an ``evicted`` audit detail: a title it was made for, or a disk
    it keeps free."""
    detail = detail or ""
    return {
        "for_title": detail[4:] if detail.startswith("for:") else None,
        "keep_free_disk": disk_name(detail[10:], disks)
        if detail.startswith("keep_free:")
        else None,
    }


def kept_free(conn: sqlite3.Connection, audit_ids: list[int]) -> dict[int, int]:
    """The keep-free amount each eviction was made under; older rows did not record it."""
    out: dict[int, int] = {}
    for start in range(0, len(audit_ids), 500):
        chunk = audit_ids[start : start + 500]
        # rationale: only "?" placeholders are interpolated; every value is bound
        rows = conn.execute(  # nosec B608
            "SELECT audit_id, keep_free_bytes FROM eviction_facts"
            f" WHERE keep_free_bytes IS NOT NULL AND audit_id IN ({','.join('?' * len(chunk))})",
            chunk,
        )
        out.update({r["audit_id"]: r["keep_free_bytes"] for r in rows})
    return out


def _last_evicted(conn: sqlite3.Connection, disks: Sequence[LibraryDisk]) -> dict[str, Any] | None:
    row = fetch_last_evicted(conn)
    if row is None:
        return None
    return {
        "title": title_name(row.title, row.season_number),
        "at": row.created_at,
        "size_bytes": row.space_bytes,
        "keep_free_bytes": kept_free(conn, [row.audit_id]).get(row.audit_id),
        **eviction_reason(row.detail, disks),
    }


class Reading(NamedTuple):
    """What one reading of the disks has to show."""

    #: What the storage panel and the meter that opens it show.
    stats: dict[str, object]
    #: The disks' figures and lines, without the titles' files; None once let go.
    lines: Storage | None
    plays: Plays


def _without_files(st: Storage) -> Storage:
    """*st* as the lists need it: each title's files are most of its size, and no list names one."""
    disks = tuple(replace(d, line=tuple(replace(c, paths=()) for c in d.line)) for d in st.disks)
    return replace(st, disks=disks)


def _lines_mark(st: Storage) -> int:
    """Another once a disk's line reads otherwise, though no figure moved."""
    lines = tuple(
        (
            d.disk.disk_key,
            d.held_by,
            tuple(
                (c.media_item_id, c.status, c.reason, c.size_bytes, c.untouched_at) for c in d.line
            ),
        )
        for d in st.disks
    )
    return hash(lines) & 0xFFFFFFFF


def space_reading(conn: sqlite3.Connection, secret_key: str) -> Reading:
    """The disks read now, for what the storage panel and its meter show."""
    # Before the notices and the disks: more allowed meanwhile must not pass for seen.
    limits = limit_states(conn)
    cfg = read_eviction_config(conn)
    rows = fetch_notices(conn)
    plex_configured = plex_is_configured(conn)
    playing = _playing(conn, secret_key)
    # Downloads under way are not read here: this estimates, and they are read fresh at the
    # moment anything is evicted.
    st = available(conn, playing=playing, cfg=cfg)
    if st.disks:
        states = disk_states(st, rows)
        storage = _figures_of(st, titles_of(st), states)
        notices = _notices(conn, st, cfg, rows, limits)
    else:
        states = {}
        storage = _media_root_figures(conn)
        notices = _notices(conn, None, cfg, rows, limits)
    reclaimed = sum_reclaimed_bytes(conn)
    stats: dict[str, object] = {
        "mode": cfg.mode,
        "storage": storage,
        "notices": notices,
        "foot": _foot(cfg, states, {d.disk.disk_key: d.disk.name for d in st.disks}),
        "last_evicted": _last_evicted(conn, [d.disk for d in st.disks]),
        "reclaimed_total_bytes": reclaimed,
        "reclaimed_total": format_bytes(reclaimed),
        "plex_configured": plex_configured,
        "show_storage": _show_storage(storage, plex_configured),
        "lines": _lines_mark(st),
    }
    return Reading(stats, _without_files(st), (playing.media_ids, playing.show_keys))
