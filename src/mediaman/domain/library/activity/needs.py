"""What needs an admin, what goes on right now, and the verdict over both, as Activity says them.

A problem of downloading is sent as Settings, Downloading has it, and the page words it with
that page's own words; what Activity groups, or only the server can say, is worded here. One
cause is one entry, with a count and names.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from mediaman.domain.engine import current
from mediaman.domain.engine.api import GOES_ON, ROOM_GOES_ON, Engine, EngineError, EngineUnavailable
from mediaman.platform.db import is_scan_running
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.downloads.space import DiskLine
    from mediaman.domain.downloads.titles import Row
    from mediaman.domain.engine.problems import Problem

logger = logging.getLogger(__name__)

Entry = dict[str, Any]

# Health and the disks are read at most this often however many tabs poll, as a read costs a
# health check; the header's dot, asked on every page, is content with an older one.
_READ_EVERY = 8.0
_DOT_READ_EVERY = 60.0


class _Read(NamedTuple):
    problems: tuple[Problem, ...]
    #: What health says in a sentence only, with no code.
    lines: tuple[str, ...]
    disks: tuple[DiskLine, ...]


_lock = threading.Lock()
# (the engine read, when, what it said or None where it could not be read)
_held: tuple[Engine, float, _Read | None] | None = None
_error = ""


def forget() -> None:
    """Read the engine anew at the next ask."""
    global _held
    _held = None


def _read(conn: sqlite3.Connection, engine: Engine) -> _Read:
    from mediaman.domain.downloads.space import Space
    from mediaman.domain.engine.failures import held_problems

    health = engine.health()
    # A held download is told of as a stuck one.
    said = {p.text for p in health.found} | set(held_problems(conn))
    disks = Space(conn, engine, stored=True).disk_lines()
    return _Read(
        health.found,
        tuple(line for line in health.problems if line not in said),
        # Two disks can say the same; each line once.
        tuple(dict.fromkeys(disks)),
    )


def _engine_read(conn: sqlite3.Connection, max_age: float) -> _Read | None:
    """The engine's health and disks, read at most every *max_age* seconds; None where it
    cannot be read, which is logged when the error changes and not at each poll. Raises
    EngineUnavailable while the engine is off or starting."""
    global _held, _error
    engine = current.engine()
    held = _held if _held is not None and _held[0] is engine else None
    if held is not None and time.monotonic() - held[1] < max_age:
        return held[2]
    # With an older answer to give, nobody waits for the read another is making.
    if not _lock.acquire(blocking=held is None):
        return held[2]  # type: ignore[index]  # blocking when there is none
    try:
        now = time.monotonic()
        if _held is not None and _held[0] is engine and now - _held[1] < max_age:
            return _held[2]
        read = None
        try:
            read = _read(conn, engine)
        except EngineUnavailable:
            raise
        except EngineError as exc:
            said = f"{type(exc).__name__}: {exc}"
            if said != _error:
                _error = said
                logger.warning("activity.engine_unreadable", exc_info=True)
        else:
            _error = ""
        _held = (engine, now, read)
        return read
    finally:
        _lock.release()


# ── Entries ──


def _entry(
    ident: str,
    kind: str,
    title: str | None,
    why: str = "",
    *,
    names: Sequence[str] = (),
    count: int = 0,
    button: str = "",
    act: str = "go",
    to: str | None = None,
    **more: object,
) -> Entry:
    return {
        "id": ident,
        "kind": kind,
        "title": title,
        "why": why,
        "count": count or len(names) or 1,
        "names": list(names),
        "button": {"label": button, "act": act} if button else None,
        "to": to,
        **more,
    }


def _named(names: Sequence[str]) -> str:
    if len(names) < 3:
        return " and ".join(names)
    return f"{names[0]}, {names[1]} and {len(names) - 2} more"


# Problems that pass by themselves whatever their level, and those that wait for a person
# though their level says they pass.
_PASSING = frozenset(
    {"folder_checking", "nzbget_news_unproven", "indexer_limited", "indexer_used_up"}
)
_WAITS_FOR_A_PERSON = frozenset({"not_moved_over", "indexer_down"})
_SEVERAL = {
    "indexer_down": "{} indexers aren’t answering",
    "indexer_never": "{} indexers have never answered",
    "indexer_key": "{} indexers refuse your key",
    "indexer_key_unreadable": "{} indexers need their key again",
    "indexer_address": "{} indexers have a wrong address",
    "indexer_fault": "{} indexers aren’t working",
    "indexer_used_up": "{} indexers are used up for today",
    "indexer_limited": "{} indexers have had enough for now",
    "indexer_expiring": "{} indexers run out soon",
    "indexer_expired": "{} indexers have run out",
    "library_away": "{} library folders can’t be reached",
}
_BUTTONS = {
    "no_nzbget": "Add one",
    "no_indexer": "Add one",
    "nzbget_no_history": "Turn it on",
    "nzbget_password_unreadable": "Enter it",
    "indexer_key": "Enter it",
    "indexer_key_unreadable": "Enter it",
    "category_missing": "Fix it",
    "folder_unseen": "Fix it",
    "folder_missing": "Fix it",
    "folder_slow": "Fix it",
    "library_away": "Fix it",
    "not_writable": "Fix it",
    "may_not_delete": "Fix it",
    "not_moved_over": "Move it",
}
# Where Settings' own words lead nowhere.
_PLACES = {"not_moved_over": "settings/downloading"}


def _needs_person(problem: Problem) -> bool:
    if problem.code in _PASSING:
        return False
    return problem.level != "wait" or problem.code in _WAITS_FOR_A_PERSON


def _button(problem: Problem, count: int) -> tuple[str, str]:
    """The button's words and what it does; no words where nothing can be pressed."""
    if problem.code == "not_started":
        return "", "go"
    if count > 1:
        return "Check them", "go"
    if problem.code == "nzbget_down":
        return "Try again", "retry"
    # A pause of what follows a download is not one a resume ends.
    if problem.code == "nzbget_paused" and problem.what != "post":
        return "Resume", "resume"
    return _BUTTONS.get(problem.code, "Check it"), "go"


def _problem_entries(found: Iterable[Problem], *, needs: bool) -> list[Entry]:
    from mediaman.domain.engine.problems import as_json

    groups: dict[str, list[Problem]] = {}
    for problem in found:
        # A second client saved is nothing wrong, only something Settings can tidy.
        if problem.code != "nzbget_second" and _needs_person(problem) is needs:
            groups.setdefault(problem.code, []).append(problem)
    entries = []
    for code, group in groups.items():
        count = len(group)
        names = [name for p in group if (name := p.name or p.path)]
        title, why, to = None, "", _PLACES.get(code)
        if count > 1:
            title = _SEVERAL.get(code, "{} things need a look").format(count)
            why, to = _named(names), "settings/downloading"
        button, act = _button(group[0], count) if needs else ("", "go")
        entries.append(
            _entry(
                code,
                "problem",
                title,
                why,
                names=names,
                count=count,
                button=button,
                act=act,
                to=to,
                level=group[0].level,
                problems=[as_json(p) for p in group],
            )
        )
    return entries


_SEVERAL_DISKS = {
    "making_room": "Making room for {} titles",
    "waiting": "{} titles are waiting for space",
    "limit": "{} titles are held by today’s eviction limit",
    "stopped": "Eviction has stopped on {} disks",
}
_DISK_BUTTONS = {
    "waiting": "Make room",
    "limit": "Allow more",
    "stopped": "Check it",
    "cannot_tell": "Fix it",
}


def _disk_entries(disks: Iterable[DiskLine], *, needs: bool) -> list[Entry]:
    groups: dict[str, list[DiskLine]] = {}
    for line in disks:
        if line.needs_you is needs:
            alike = line.kind if line.kind in _SEVERAL_DISKS and line.name else line.line
            groups.setdefault(alike, []).append(line)
    entries = []
    for alike, group in groups.items():
        first, count = group[0], len(group)
        names = [line.name for line in group if line.name]
        title, why = first.line, first.why
        if count > 1 and first.kind in _SEVERAL_DISKS:
            title, why = _SEVERAL_DISKS[first.kind].format(count), _named(names)
        entry = _entry(
            f"disk:{alike}",
            "disk",
            title,
            why,
            names=names,
            count=count,
            button=_DISK_BUTTONS.get(first.kind, "") if needs and first.to else "",
            to=first.to or None,
        )
        if first.see_all:
            entry["more"] = {"label": first.see_all, "to": "/storage"}
        if first.kind == "making_room" and not needs:
            entry["live"] = True
        entries.append(entry)
    return entries


# Where the second sentence of one of health's lines starts: a title can hold a full stop, so
# the lines are not cut at any.
_SECOND = ("Say in ", "In Plex, ", "Remove it ", "If its disk ", "Check ", "mediaman goes on ")


def _passes(line: str) -> bool:
    return line.endswith((GOES_ON, ROOM_GOES_ON))


def _line_entries(lines: Iterable[str], *, needs: bool) -> list[Entry]:
    entries = []
    for line in lines:
        if _passes(line) is needs:
            continue
        title, why = line, ""
        for start in _SECOND:
            head, stop, tail = line.partition(f". {start}")
            if stop:
                title, why = head, start + tail
                break
        to, button = None, ""
        if "mediaman goes on looking" in line:
            to, button = "downloads", "See it"
        elif "Settings" in line:
            to, button = "settings/files", "Fix it"
        entries.append(
            _entry(f"line:{line}", "line", title, why, button=button if needs else "", to=to)
        )
    return entries


def _is_stuck(row: Row) -> bool:
    """As the header counts what needs an admin."""
    return row.item["group"] == "needs" or "stuck" in row.item


def _stuck_entry(rows: Sequence[Row], read: _Read) -> list[Entry]:
    """Every stuck download in one entry, but those a disk's entry or the client's pause
    already asks about."""
    from mediaman.domain.eviction.incoming import notice_key

    asked = {d.key for d in read.disks if d.key and d.needs_you}
    paused = any(p.code == "nzbget_paused" for p in read.problems)
    stuck = [
        row
        for row in rows
        if _is_stuck(row)
        and not (paused and row.item.get("stuck") == "paused")
        and not (row.item.get("stuck") == "room" and row.media and notice_key(row.media) in asked)
    ]
    if not stuck:
        return []
    names = [row.item["title"] for row in stuck]
    one = len(stuck) == 1
    return [
        _entry(
            "stuck",
            "stuck",
            f"{names[0]} is stuck" if one else f"{len(stuck)} downloads are stuck",
            stuck[0].item.get("why", "") if one else _named(names),
            names=names,
            button="See it" if one else "See them",
            to="downloads",
        )
    ]


_SEARCHED = frozenset({"searching", "stuck", "given_up"})


def _on_the_way(
    rows: Sequence[Row], sources: Mapping[str, str], rate: object, *, can_search: bool
) -> list[Entry]:
    """The line of what is downloading or waits, and that of what is looked for, by the
    Downloads list's own rows."""
    rest = [r.item for r in rows if not _is_stuck(r) and r.item["group"] in ("way", "looking")]
    looking = [i["title"] for i in rest if i["state"] in _SEARCHED]
    way = [i for i in rest if i["state"] not in _SEARCHED]
    entries = []
    # Without NZBGet's answer nothing is said to move or to wait.
    if way and sources.get("nzbget") != "down":
        moving = sorted(
            (i for i in way if i["state"] in ("downloading", "almost_ready")),
            key=lambda i: (i["minutes"] is None, i["minutes"] or 0),
        )
        names = [i["title"] for i in moving + [i for i in way if i not in moving]]
        one, count = len(names) == 1, len(names)
        if moving:
            title = f"Downloading {names[0]}" if one else f"Downloading {count} titles"
        else:
            title = f"{names[0]} is waiting" if one else f"{count} titles are waiting"
        entries.append(
            _entry(
                "downloading",
                "downloading",
                title,
                "" if one else _named(names),
                names=names,
                to="downloads",
                rate=rate if moving else None,
                live=bool(moving),
            )
        )
    if looking and can_search:
        one = len(looking) == 1
        entries.append(
            _entry(
                "looking",
                "looking",
                f"Looking for {looking[0]}" if one else f"Looking for {len(looking)} titles",
                "" if one else _named(looking),
                names=looking,
                to="downloads",
            )
        )
    return entries


def _jobs(conn: sqlite3.Connection) -> list[Entry]:
    entries = []
    try:
        if is_scan_running(conn):
            entries.append(_entry("scan", "scan", "Scanning the library", live=True))
        row = conn.execute("SELECT status FROM user_ai_runs ORDER BY id DESC LIMIT 1").fetchone()
        if row and row[0] == "running":
            entries.append(_entry("ai", "ai", "AI is picking suggestions", live=True))
    except sqlite3.Error:
        logger.warning("activity.work_unreadable", exc_info=True)
    return entries


def _settings(conn: sqlite3.Connection) -> dict[str, object]:
    """What Settings' words need of the settings to word a problem."""
    indexers = conn.execute(
        "SELECT id, name, base_url, api_path, expires_on, daily_query_limit, daily_grab_limit,"
        " api_key != '' AS has_key FROM engine_indexers ORDER BY priority, id"
    ).fetchall()
    client = conn.execute(
        "SELECT url, username FROM engine_download_clients ORDER BY enabled DESC, id LIMIT 1"
    ).fetchone()
    return {
        "now": now_utc().isoformat(),
        "indexers": [{**row, "has_key": bool(row["has_key"])} for row in indexers],
        "nzbget": None
        if client is None
        else {"url": client["url"], "username": client["username"] or ""},
    }


def _verdict(
    needs: Sequence[Entry],
    sources: Mapping[str, str],
    *,
    unread: bool,
    quiet: bool,
) -> dict[str, object]:
    if needs:
        count = len(needs)
        title = "One thing needs you" if count == 1 else f"{count} things need you"
        return {"title": title, "line": "", "ok": False}
    missing = [
        name
        for name, lost in (
            ("Plex isn’t answering.", sources.get("plex") == "down"),
            ("NZBGet isn’t answering.", sources.get("nzbget") == "down"),
            ("mediaman can’t read its downloads just now.", unread),
        )
        if lost
    ]
    if missing:
        return {"title": "Can’t see everything", "line": " ".join(missing), "ok": False}
    if quiet:
        line = "Nobody is watching and nothing is on its way."
        return {"title": "All quiet", "line": line, "ok": True}
    return {"title": "All is well", "line": "", "ok": True}


def say(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    sources: Mapping[str, str],
    rate: object,
    watching: int,
) -> dict[str, object]:
    """``needs``, ``now``, ``verdict`` and ``settings`` of the Activity tab: *sources* as the
    last reading had them, *rate* the download speed, *watching* how many streams play."""
    from mediaman.domain.downloads import titles

    built = titles.built(conn, secret_key)
    read: _Read | None = _Read((), (), ())
    off: list[Entry] = []
    try:
        read = _engine_read(conn, _READ_EVERY)
    except EngineUnavailable:
        if built.outage == "starting":
            off = [
                _entry("starting", "starting", "Downloads are starting", "Give it a minute",
                       live=True)
            ]  # fmt: skip
        else:
            off = [_entry("off", "off", "Downloads are switched off", to="settings/downloading")]
    unread = read is None or built.outage == "engine"
    read = read or _Read((), (), ())

    first = [p for p in read.problems if p.level in ("stop", "setup")]
    rest = [p for p in read.problems if p.level not in ("stop", "setup")]
    needs = [
        *_problem_entries(first, needs=True),
        *_stuck_entry(built.rows, read),
        *_problem_entries(rest, needs=True),
        *_disk_entries(read.disks, needs=True),
        *_line_entries(read.lines, needs=True),
    ]

    now = []
    if sources.get("plex") == "down":
        now.append(
            _entry(
                "plex_away",
                "plex_away",
                "Can’t see who is watching",
                "Plex isn’t answering",
                to="settings/integrations",
            )
        )
    can_search = not any(p.code in ("no_indexer", "indexers_off") for p in read.problems)
    now += [
        *_on_the_way(built.rows, sources, rate, can_search=can_search),
        *_disk_entries(read.disks, needs=False),
        *_problem_entries(read.problems, needs=False),
        *_line_entries(read.lines, needs=False),
        *_jobs(conn),
        *off,
    ]
    return {
        "needs": needs,
        "now": now,
        "verdict": _verdict(needs, sources, unread=unread, quiet=not now and not watching),
        "settings": _settings(conn) if any("problems" in e for e in needs + now) else None,
    }


def something_needs_you(conn: sqlite3.Connection) -> bool | None:
    """Whether something other than a download needs an admin, for the header's dot; None
    where it cannot be told. That NZBGet is down or paused the header tells by itself."""
    try:
        read = _engine_read(conn, _DOT_READ_EVERY)
    except EngineUnavailable:
        return False
    except Exception:  # the dot never takes the header's downloads with it
        logger.warning("activity.work_unreadable", exc_info=True)
        return None
    if read is None:
        return None
    return (
        any(
            _needs_person(p) and p.code not in ("nzbget_down", "nzbget_paused", "nzbget_second")
            for p in read.problems
        )
        or any(d.needs_you for d in read.disks)
        or not all(_passes(line) for line in read.lines)
    )
