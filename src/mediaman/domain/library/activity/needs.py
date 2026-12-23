"""What needs an admin, what goes on right now, and the verdict over both, as Activity says them.

A problem of downloading is sent as Settings, Downloading has it, and the page words it with
that page's own words; what Activity groups, or only the server can say, is worded here. One
cause is one entry, with a count and names.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    GOES_ON,
    ROOM_GOES_ON,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    QueueStatus,
    TitleKey,
)
from mediaman.platform.db import is_scan_running
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.downloads.space import DiskLine
    from mediaman.domain.downloads.titles import Built, Item, Row
    from mediaman.domain.engine.problems import Problem

logger = logging.getLogger(__name__)

Entry = dict[str, Any]

# The year a title is told from another of its name by.
_YEAR = re.compile(r" \(\d{4}\)$")


class _Read(NamedTuple):
    problems: tuple[Problem, ...]
    #: What health says in a sentence only, with no code.
    lines: tuple[str, ...]
    disks: tuple[DiskLine, ...]
    #: The titles looked for that one of the lines asks about.
    asks_of: frozenset[TitleKey] = frozenset()


def _read(conn: sqlite3.Connection, built: Built) -> _Read | None:
    """The health the Downloads list was built with, so nothing is asked for Activity's sake, and
    eviction's disks from what is kept; None where there is no engine to read."""
    from mediaman.domain.downloads.space import Space
    from mediaman.domain.engine.failures import held_problems

    health = built.response.get("health")
    if health is None:
        return None
    try:
        engine = current.engine()
    except EngineUnavailable:
        return None
    # A held download is told of as a stuck one.
    said = {p.text for p in health.found} | set(held_problems(conn))
    disks = Space(conn, engine, stored=True).disk_lines()
    return _Read(
        health.found,
        tuple(line for line in health.problems if line not in said),
        # Two disks can say the same; each line once.
        tuple(dict.fromkeys(disks)),
        health.asks_of,
    )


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
# Folders that are there, and wait for an admin's word: what is said of several, and why.
_ASKING = {
    "empty": ("{} library folders are empty", "Say whether their disks are connected."),
    "unwritable": ("mediaman can’t write to {} library folders", "Check their permissions."),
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
    "not_moved_over": "See why",
}
# Where Settings' own words lead nowhere.
_PLACES = {"not_moved_over": "settings/overview"}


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

    groups: dict[tuple[str, str], list[Problem]] = {}
    for problem in found:
        # A second client saved is nothing wrong, only something Settings can tidy.
        if problem.code != "nzbget_second" and _needs_person(problem) is needs:
            asks = problem.asks
            waits = "" if asks is None else "unwritable" if asks.unwritable else "empty"
            groups.setdefault((problem.code, waits), []).append(problem)
    entries = []
    for (code, waits), group in groups.items():
        count = len(group)
        names = [name for p in group if (name := p.name or p.path)]
        title, why, to = None, "", _PLACES.get(code)
        if count > 1 and waits:
            title, why = _ASKING[waits]
            title, to = title.format(count), "settings/files"
        elif count > 1:
            title = _SEVERAL.get(code, "{} things need a look").format(count)
            why, to = _named(names), "settings/downloading"
        button, act = _button(group[0], count) if needs else ("", "go")
        entry = _entry(
            f"{code}:{waits}" if waits else code,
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
        # Its reason says what to do about it, so none of it is cut.
        if code == "not_moved_over":
            entry["whole"] = True
        entries.append(entry)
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
        if first.kind == "cannot_tell":
            entry["whole"] = True
        if first.kind == "making_room" and not needs:
            entry["live"] = True
        entries.append(entry)
    return entries


# Where the second sentence of one of health's lines starts: a title can hold a full stop, so
# the lines are not cut at any.
_SECOND = ("Say what ", "In Plex, ", "Remove it ", "If its disk ", "Check ", "mediaman goes on ")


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
        # A sentence of the engine's can be long: none of it is cut.
        entry = _entry(
            f"line:{line}", "line", title, why, button=button if needs else "", to=to, whole=True
        )
        entries.append(entry)
    return entries


def _place(episodes: Sequence[EpisodeRef]) -> str:
    """Which part of a show *episodes* are; "" of a film."""
    seasons = {e.season for e in episodes}
    if len(seasons) != 1:
        return "Several seasons" if seasons else ""
    season = seasons.pop()
    if len(episodes) > 1:
        return f"Season {season}" if season else "Specials"
    number = episodes[0].number
    return f"Season {season}, episode {number}" if season else f"Special {number}"


def _why(row: Row) -> str:
    """Why *row* is stuck, as a sentence that says of itself which episode it is about."""
    why = row.item.get("why", "")
    if not why:
        return ""
    stuck = next((p for p in row.parts if p.stuck and p.why == why), None)
    episodes = stuck.episodes if stuck else ()
    place = _place(episodes)
    end = "" if why.endswith((".", "!", "?")) else "."
    if why.startswith("it "):
        # The reason of a video, whose name is told beside it elsewhere.
        video = f"A video of {place[0].lower()}{place[1:]}" if place else "The video"
        return f"{place if len(episodes) == 1 else video}{why[2:]}{end}"
    if place:
        return f"{place}: {why}{end}"
    # The name of mediaman has a small letter everywhere.
    first = why[0] if why.startswith("mediaman") else why[0].upper()
    return f"{first}{why[1:]}{end}"


def _by_one_name(built: Built, read: _Read) -> tuple[Built, _Read]:
    """*built* and *read* with one name for each title: where a sentence of theirs tells it from
    another of its name by the year, its year is in all of them."""
    from mediaman.domain.engine.decide.whose import dated_name
    from mediaman.domain.eviction.incoming import notice_key

    said = "\n".join(
        [*read.lines, *(d.line for d in read.disks)]
        + [text for r in built.rows for text in (r.item["title"], r.item.get("why", ""))]
    )
    plain = {r.item["key"]: _YEAR.sub("", r.item["title"]) for r in built.rows}
    media = {r.media: plain[r.item["key"]] for r in built.rows if r.media}
    alone = {title for title, count in Counter(media.values()).items() if count == 1}
    dated: dict[TitleKey, str] = {}
    try:
        for key, title in media.items():
            # A list is long, and most titles are told from no other.
            if f"{title} (" in said and re.search(rf"\b{re.escape(title)} \(\d{{4}}", said):
                known = current.engine().title_for(key.kind, tmdb_id=key.tmdb_id)
                if known and known.year:
                    dated[key] = dated_name(title, known.year)
    except EngineError:
        return built, read
    if not dated:
        return built, read

    def of_disk(line: DiskLine) -> DiskLine:
        keys = {line.key, *line.titles}
        name = line.name.partition(" · Season ")[0]
        for key, full in dated.items():
            title = media[key]
            mine = notice_key(key) in keys or (not line.key and name == title and title in alone)
            if mine and full not in line.line:
                return line._replace(
                    line=line.line.replace(title, full, 1), name=line.name.replace(title, full, 1)
                )
        return line

    def of_line(line: str) -> str:
        asked = Counter(media.get(key) for key in read.asks_of)
        for key in read.asks_of & dated.keys():
            title = media[key]
            if asked[title] == 1 and line.startswith(f"{title}, season "):
                return dated[key] + line.removeprefix(title)
        return line

    rows = tuple(
        replace(r, item=cast("Item", {**r.item, "title": dated[r.media]}))
        if r.media in dated
        else r
        for r in built.rows
    )
    return replace(built, rows=rows), read._replace(
        lines=tuple(map(of_line, read.lines)), disks=tuple(map(of_disk, read.disks))
    )


def _title_key(item: Item) -> str:
    """The key of the title *item* is of: a better copy of it has a row of its own."""
    return item["key"].removesuffix(":better")


def _is_stuck(row: Row) -> bool:
    """As the header counts what needs an admin."""
    return row.item["group"] == "needs" or "stuck" in row.item


def _told_by(disks: Sequence[DiskLine]) -> Callable[[Row], bool]:
    """Whether a line of *disks* tells of a title already: nothing else here speaks of it too."""
    from mediaman.domain.downloads.format import normalise_for_match
    from mediaman.domain.eviction.incoming import notice_key

    keys = {key for line in disks for key in line.titles}
    # A notice written without its title's key has the name alone, a show's with its season.
    names = {
        normalise_for_match(line.name.partition(" · Season ")[0])
        for line in disks
        if line.name and not line.key and line.kind != "stopped"
    }

    def told(row: Row) -> bool:
        by_key = row.media is not None and notice_key(row.media) in keys
        return by_key or normalise_for_match(row.item["title"]) in names

    return told


def _stuck(rows: Sequence[Row], read: _Read) -> list[Row]:
    """The stuck titles, but those a disk's entry or the client's pause already asks about."""
    asked = _told_by([d for d in read.disks if d.needs_you])
    paused = any(p.code == "nzbget_paused" for p in read.problems)
    return [
        row
        for row in rows
        if _is_stuck(row)
        and not (paused and row.item.get("stuck") == "paused")
        and not (row.item.get("stuck") == "room" and asked(row))
    ]


def _still_to_say(disks: Iterable[DiskLine], stuck: Sequence[Row]) -> list[DiskLine]:
    """*disks* without those that ask about one title that is stuck for something else as well:
    Downloads, where that leads, asks about both."""
    return [
        d
        for d in disks
        if not (d.needs_you and d.kind in ("waiting", "limit") and any(map(_told_by([d]), stuck)))
    ]


def _stuck_entry(stuck: Sequence[Row]) -> list[Entry]:
    """All that is *stuck* in one entry."""
    if not stuck:
        return []
    names = [row.item["title"] for row in stuck]
    one = len(stuck) == 1
    title = f"{names[0]} is stuck" if one else f"{len(stuck)} downloads are stuck"
    why = stuck[0].item.get("why", "") if one else _named(names)
    if one and (kept := stuck[0].item.get("kept")):
        copies = kept["more"] + 1
        some = f"{copies} copies" if copies > 1 else "A copy"
        title = f"{some} of {names[0]} may be another title’s"
        why = "Say which of them are its own" if copies > 1 else "Say whether it is its own"
    entry = _entry(
        "stuck",
        "stuck",
        title,
        why,
        names=names,
        button="See it" if one else "See them",
        to="downloads",
    )
    if one:
        entry["whole"] = True
    return [entry]


_SEARCHED = frozenset({"searching", "stuck", "given_up"})
_MOVES = frozenset({"downloading", "almost_ready"})
# The outages under which nothing comes, so Downloads says "On hold".
_HOLDS = frozenset({"paused", "client", "news_server"})


def _is_filed(row: Row) -> bool:
    """Whether mediaman is putting something of *row* in the library, for which it needs no NZBGet."""
    return bool(row.item.get("arriving")) or any(
        q.status is QueueStatus.IMPORTING and not q.finishing for q in row.downloads
    )


def _on_the_way(
    built: Built,
    read: _Read,
    sources: Mapping[str, str],
    rate: object,
    *,
    can_search: bool,
) -> list[Entry]:
    """The line of what is put in the library, that of what is downloading, waits or is on hold,
    and that of what is looked for, by the Downloads list's own rows."""
    from mediaman.domain.eviction.incoming import notice_key

    told_already = _told_by(read.disks)
    rest = [
        r
        for r in built.rows
        if not _is_stuck(r) and r.item["group"] in ("way", "looking") and not told_already(r)
    ]
    looking = [
        r.item["title"]
        for r in rest
        if r.item["state"] in _SEARCHED and r.media not in read.asks_of
    ]
    # An entry that names no title has still said of these that they wait.
    told = {d.key for d in read.disks if d.key}
    way = [
        r.item
        for r in rest
        if r.item["state"] not in _SEARCHED
        and not (r.item["state"] == "waiting_for_space" and r.media and notice_key(r.media) in told)
    ]
    entries = []
    # NZBGet's last word of a download stands while it cannot be asked: not that it moves.
    # What the news server refuses is told of the download itself: the word of its title may be of
    # something else of it that is stuck.
    held = (
        built.outage in _HOLDS
        or sources.get("nzbget") == "down"
        or any(p.told == "news_server" and p.download for r in built.rows for p in r.parts)
    )
    # What moves, or would, is told of though a part of it is asked about, a disk's line names it,
    # or it is only a better copy: the speed is of all of it.
    known = {id(r) for r in rest}
    way += [r.item for r in built.rows if r.item["state"] in _MOVES and id(r) not in known]
    # Of a title of which more still downloads, that is said, while it can.
    downloads = {_title_key(i) for i in way if i["state"] == "downloading" and not held}
    filed = {
        _title_key(r.item): r.item["title"]
        for r in built.rows
        if built.outage != "filing" and _title_key(r.item) not in downloads and _is_filed(r)
    }
    if filed:
        names, count = list(filed.values()), len(filed)
        title = f"Adding {names[0] if count == 1 else f'{count} titles'} to the library"
        why = "" if count == 1 else _named(names)
        entries.append(
            _entry("filing", "downloading", title, why, names=names, to="downloads", live=True)
        )
    if way := [i for i in way if _title_key(i) not in filed]:
        moving = sorted(
            (i for i in way if not held and i["state"] in _MOVES),
            key=lambda i: (i["minutes"] is None, i["minutes"] or 0),
        )
        # What moves is named first, and a title once, whichever of its rows it is.
        names = list({_title_key(i): i["title"] for i in (*moving, *way)}.values())
        one, count = len(names) == 1, len(names)
        if held:
            kind = "on_hold"
            title = f"{names[0]} is on hold" if one else f"{count} titles are on hold"
        elif moving:
            kind = "downloading"
            title = f"Downloading {names[0]}" if one else f"Downloading {count} titles"
        else:
            kind = "downloading"
            title = f"{names[0]} is waiting" if one else f"{count} titles are waiting"
        entry = _entry(kind, kind, title, "" if one else _named(names), names=names, to="downloads")
        if moving:
            entry.update(rate=rate, live=True)
        entries.append(entry)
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
    off: list[Entry] = []
    if built.outage == "starting":
        entry = _entry("starting", "starting", "Downloads are starting", "Give it a minute")
        off = [{**entry, "live": True}]
    elif built.outage == "off":
        off = [_entry("off", "off", "Downloads are switched off", to="settings/downloading")]
    unread = built.outage == "engine"
    read = _read(conn, built) or _Read((), (), ())
    built, read = _by_one_name(built, read)
    rows = (replace(r, item=cast("Item", {**r.item, "why": _why(r)})) for r in built.rows)
    built = replace(built, rows=tuple(rows))

    first = [p for p in read.problems if p.level in ("stop", "setup")]
    rest = [p for p in read.problems if p.level not in ("stop", "setup")]
    stuck = _stuck(built.rows, read)
    needs = [
        *_problem_entries(first, needs=True),
        *_stuck_entry(stuck),
        *_problem_entries(rest, needs=True),
        *_disk_entries(_still_to_say(read.disks, stuck), needs=True),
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
    queued = any(r.item["state"] in _MOVES | {"queued"} for r in built.rows)
    now += [
        *_on_the_way(built, read, sources, rate, can_search=can_search),
        *_disk_entries(read.disks, needs=False),
        *_problem_entries(read.problems, needs=False),
        *_line_entries(read.lines, needs=False),
        *_jobs(conn),
        *off,
    ]
    return {
        "needs": needs,
        "now": now,
        "verdict": _verdict(needs, sources, unread=unread, quiet=not (now or watching or queued)),
        "settings": _settings(conn) if any("problems" in e for e in needs + now) else None,
    }


def something_needs_you(conn: sqlite3.Connection, secret_key: str) -> bool | None:
    """Whether something other than a download needs an admin, for the header's dot; None
    where it cannot be told. That NZBGet is down or paused the header tells by itself. Told from
    the Downloads list's own build, so a mend shows with the next one."""
    from mediaman.domain.downloads import titles

    try:
        built = titles.built(conn, secret_key)
        if built.outage in ("off", "starting"):
            return False
        read = _read(conn, built)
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
