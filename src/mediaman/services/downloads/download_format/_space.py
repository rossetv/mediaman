"""Downloads that wait for room on their disk, or have room made for them.

The evictor says so in ``eviction_notices``, naming the film, or the show and season, the room
is for, and in ``held`` each other download the disk leaves waiting. Such a download is told as
importing, never as a fault: it carries on by itself.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from mediaman.core.format import format_bytes
from mediaman.services.downloads.download_format._parsing import normalise_for_match
from mediaman.services.eviction.config import read_eviction_config
from mediaman.services.eviction.disks import LibraryDisk, disk_name, library_disks

WAITING = "waiting"
MAKING_ROOM = "making_room"

LABELS = {WAITING: "Waiting for space", MAKING_ROOM: "Making room"}

# A notice of the limit holds the download as one without room does.
_KIND = {"waiting": WAITING, "limit": WAITING, "making_room": MAKING_ROOM}
# A download that is done, or not begun, is not held for room.
_HELD = frozenset({"downloading", "queued", "almost_ready", "needs_attention"})


class _Notice(NamedTuple):
    disk: str
    kind: str
    need: int | None
    title: str
    detail: str | None
    since: str | None
    reclaimable: int | None


def _held(disk: str, raw: str | None, reclaimable: int | None) -> list[_Notice]:
    """The other downloads a disk's notice lists as waiting, each as a notice of its own."""
    try:
        held = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(held, list):
        return []
    return [
        _Notice(disk, h["kind"], h.get("need"), h["title"], None, None, reclaimable)
        for h in held
        if isinstance(h, dict) and h.get("kind") in _KIND and isinstance(h.get("title"), str)
    ]


def _notices(conn: sqlite3.Connection) -> list[_Notice]:
    rows = conn.execute(
        "SELECT disk_key, kind, need_bytes, for_title, detail, updated_at, reclaimable_bytes, held"
        " FROM eviction_notices WHERE kind IN ('waiting', 'limit', 'making_room') ORDER BY disk_key"
    ).fetchall()
    notices = []
    for row in rows:
        if row[3]:
            notices.append(_Notice(*row[:7]))
        notices += _held(row[0], row[7], row[6])
    if not notices:
        return notices
    disks = library_disks(conn)
    return [n._replace(disk=disk_name(n.disk, disks)) for n in notices]


def _season(item: Mapping[str, Any], number: int) -> bool:
    """Whether *item* is of season *number*; one that does not list its episodes is of any."""
    episodes = item.get("episodes")
    if not isinstance(episodes, list):
        return True
    return any(isinstance(e, dict) and e.get("season") == number for e in episodes)


def _season_named(title: str) -> tuple[str, int | None]:
    """The show and season a notice names, as the evictor writes it; a film's has no season."""
    show, sep, label = title.rpartition(" · ")
    if sep and label == "Specials":
        return show, 0
    number = label.removeprefix("Season ")
    if sep and number != label and number.isdecimal():
        return show, int(number)
    return title, None


def _is_for(item: Mapping[str, Any], title: str) -> bool:
    name, season = _season_named(title)
    if (item.get("media_type") == "series") != (season is not None):
        return False
    if normalise_for_match(str(item.get("title") or "")) != normalise_for_match(name):
        return False
    return season is None or _season(item, season)


def _evicted(conn: sqlite3.Connection, notice: _Notice) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'evicted' AND detail = ? AND created_at >= ?",
        (notice.detail, notice.since or ""),
    ).fetchone()
    return int(row[0])


def _hint(conn: sqlite3.Connection, notice: _Notice) -> str:
    """What an admin is told of the notice: how much room, and on which disk."""
    need = format_bytes(notice.need).replace(".0 ", " ") if notice.need else ""
    if notice.kind == "making_room":
        gone = _evicted(conn, notice)
        if gone:
            line = f"Evicted {gone} title{'s' if gone != 1 else ''} from {notice.disk}"
            return f"{line}, {need} to go" if need else line
        line = f"Evicting older titles from {notice.disk}"
        return f"{line}, {need}" if need else line
    needs = f"Needs {need or 'room'}"
    if notice.kind == "limit":
        return f"{needs} on {notice.disk}. Today’s limit there is reached."
    if notice.reclaimable:
        there = format_bytes(notice.reclaimable).replace(".0 ", " ")
        return f"{needs} on {notice.disk}; {there} there is reclaimable."
    return f"{needs} on {notice.disk}. Nothing there is reclaimable."


def mark_space(conn: sqlite3.Connection, items: Iterable[Any]) -> None:
    """Tell each of *items* that waits for room, or has room made for it, so.

    It is shown as importing, in ``space`` kind and its ``state_label``, and ``attention_hint``
    says how much room on which disk, for an admin alone: a viewer's items have it cleared. While
    eviction is on, one Radarr or Sonarr holds for lack of space alone waits too, where no notice
    names it yet, if its title's folder is on a library disk the evictor makes room on. Each
    item's ``title_folder`` is taken off: it is for the server alone.
    """
    from mediaman.services.arr.stuck_modes import held_for_space
    from mediaman.services.eviction.incoming import room_is_made_on

    notices = _notices(conn)
    room_made = read_eviction_config(conn).mode == "on"
    disks: list[LibraryDisk] | None = None

    def room_made_for(folder: str) -> bool:
        nonlocal disks
        if not folder:
            return False
        if disks is None:
            disks = library_disks(conn)
        # No service is asked here: a folder whose path does not tell its disk is not one.
        return room_is_made_on(folder, list, disks)

    for item in items:
        folder = str(item.pop("title_folder", "") or "")
        if item.get("state") not in _HELD:
            continue
        notice = next((n for n in notices if _is_for(item, n.title)), None)
        if notice is not None:
            kind, hint = _KIND[notice.kind], _hint(conn, notice)
        elif (
            room_made
            and item.get("state") == "needs_attention"
            and held_for_space(str(item.get("attention") or ""))
            and room_made_for(folder)
        ):
            kind, hint = WAITING, ""
        else:
            continue
        item.update(
            state="almost_ready",
            state_label=LABELS[kind],
            space=kind,
            attention="",
            attention_hint=hint,
            fixing="",
        )
