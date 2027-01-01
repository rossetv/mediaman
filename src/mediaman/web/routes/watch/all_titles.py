"""All titles: the whole library as one grid, with its filters and orders.

A viewer's is what Watch holds. An admin's is what the scans know, as one title each, so a title
Watch cannot open is in it too; its cards carry what Keep and Delete need, and the filter Kept and
the orders by size, last watched and eviction are an admin's alone. Evicted, for everyone, is what
was evicted for room and is not back, each card as an ordinary title's.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, tzinfo
from typing import Any, Literal, cast, get_args

from mediaman.domain.downloads import card_words
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.kept import kept_under_another_key
from mediaman.domain.eviction.line import line_for
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.library.catalog import DownloadView, EngineView, held_details
from mediaman.domain.library.following import still_fetched
from mediaman.domain.media_actions.requests import engine_show_id
from mediaman.shared.evicted import FOR_NEW_DETAIL, GONE_DETAIL
from mediaman.shared.format import format_bytes
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc
from mediaman.shared.title_path import title_path
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.kept import (
    fetch_keep,
    fetch_keeps,
    fetch_keeps_elsewhere,
    fetch_show_kept_status,
)
from mediaman.web.repository.library_query import (
    TitleSearch,
    days_ago,
    display_key,
    fetch_display_rows,
    row_items,
    shape_display_rows,
    title_ref,
)
from mediaman.web.repository.watch_progress import later, set_aside_film_watches
from mediaman.web.routes.kept import _keep_reply
from mediaman.web.routes.watch.library_order import library_page
from mediaman.web.routes.watch.title_seasons import seasons_on_card

logger = logging.getLogger(__name__)

# (value, label, admins only)
TYPES = (
    ("", "All", False),
    ("movies", "Movies", False),
    ("tv", "TV", False),
    ("anime", "Anime", False),
    ("unseen", "Not watched", False),
    ("evicted", "Evicted", False),
    ("kept", "Kept", True),
)
ADMIN_TYPES = frozenset(value for value, _, admin in TYPES if admin)
ADMIN_SORTS = frozenset(get_args(lib.AdminOrder))
DEFAULT_SORT: lib.TitleOrder = "added"
_NONE = {
    "movies": "No movies",
    "tv": "No TV shows",
    "anime": "No anime",
    "unseen": "You have watched everything",
    "evicted": "Nothing has been evicted",
    "kept": "Nothing is kept",
}
_FACTS = {
    "evicted": "Not here any more. Anyone can download one again, and gets an email when it is"
    " ready.",
    "kept": "Kept titles are never evicted. Only an admin deletes one, by hand.",
    "next": "Longest untouched first. Each disk has its own line, and nothing is evicted until a"
    " disk needs room. Kept titles are not in it.",
}
_KINDS = {"movie": "Movie", "tv": "TV", "anime": "Anime"}

# The cards of titles Watch holds, by their refs.
type CardsOf = Callable[[list[str]], dict[str, dict[str, Any]]]

#: Where an evicted title still named evicted is on its way back, the least far on first:
#: queued, or held back (it needs attention, waits for space, or a copy is still looked for),
#: then downloading (with a percent from 1), then arriving, when the engine has the file and
#: mediaman's library does not yet. Ready is the title no longer named.
AgainStep = Literal[
    "evicted",
    "needs_attention",
    "waiting_for_space",
    "searching",
    "queued",
    "downloading",
    "arriving",
]
_STEPS: tuple[AgainStep, ...] = get_args(AgainStep)
# What is said of a title, or of a season, that is not on its way.
_NOT_ASKED = frozenset({None, "not_asked", "not_out"})


@dataclass(frozen=True, slots=True)
class Library:
    """What All titles holds for one person; *rows* are an admin's, by key, and *reclaimable*
    what evicting each title in the line would free, by key."""

    titles: list[lib.LibraryTitle]
    seen: set[str]
    rows: dict[str, sqlite3.Row] | None
    evicted: list[dict[str, Any]] = field(default_factory=list)
    reclaimable: dict[str, int] = field(default_factory=dict)

    @property
    def admin(self) -> bool:
        return self.rows is not None


def again_step(asked: bool, state: str | None, pct: int | None) -> tuple[AgainStep, int | None]:
    """Where an evicted title is on its way back, and the percent of a download: *state* and
    *pct* are what the engine says of it (of a season, its status), *asked* whether
    somebody has asked for it since. Never ready: a title this is asked of is one the library
    does not hold, so a file the engine has is still on its way."""
    if state in ("in_library", "held"):
        return "arriving", None
    if state == "downloading":
        return "downloading", max(pct or 0, 1)
    if state in ("needs_attention", "waiting_for_space"):
        return cast(AgainStep, state), None
    if state not in _NOT_ASKED or asked:
        return "queued", None
    return "evicted", None


def room_for(detail: str, keep_free_gb: int, *, admin: bool = False) -> str | None:
    """What the room an eviction made was for, in words; the disk is named to an *admin* alone,
    as a viewer is never shown one."""
    if detail == FOR_NEW_DETAIL:
        return "To make room for new titles"
    kind, _, name = detail.partition(":")
    if not name:
        return None
    if kind == "for":
        return f"To make room for {_download_said(name)}"
    if kind == "keep_free":
        return f"To keep {keep_free_gb} GB free on {name}" if admin else "To make room"
    return None


def _download_said(name: str) -> str:
    """A download as a sentence names it: "Show · Season 2" as "Season 2 of Show"."""
    show, dot, part = name.rpartition(" \u00b7 ")
    if dot and part == "Specials":
        return f"the specials of {show}"
    if dot and part.startswith("Season ") and part[len("Season ") :].isdigit():
        return f"{part} of {show}"
    return name


def _seasons_said(numbers: Sequence[int]) -> str:
    """ "Season 3", "Seasons 1–2", "Seasons 1–2 and 4"."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    said = [str(a) if a == b else f"{a}–{b}" for a, b in runs]
    words = said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]
    return ("Season " if len(numbers) == 1 else "Seasons ") + words


def _evicted_when(at: str, now: datetime, zone: tzinfo) -> str:
    """When an eviction was, on the admin's clock: "today", "yesterday", "on 12 December"."""
    when = parse_iso_utc(at)
    if when is None:
        return ""
    day, today = when.astimezone(zone).date(), now.astimezone(zone).date()
    days = (today - day).days
    if days <= 0:
        return " today"
    if days == 1:
        return " yesterday"
    return f" on {day.day} {day:%B}" + (f" {day.year}" if day.year != today.year else "")


def evicted_said(
    e: lib.Evicted, keep_free_gb: int, *, admin: bool, now: datetime, zone: tzinfo
) -> str:
    """One film's or season's eviction as `now` says it, when and what for: "Evicted yesterday
    to make room for X."; a disk is named to an *admin* alone."""
    one = replace(e, season_number=None)
    return str(evicted_note([one], keep_free_gb, admin=admin, kept=False, now=now, zone=zone))


def evicted_note(
    evicted: Sequence[lib.Evicted],
    keep_free_gb: int,
    *,
    admin: bool,
    kept: bool,
    now: datetime,
    zone: tzinfo,
) -> str | None:
    """The line a title's page says of what of it was evicted, when and what for: of a film
    "Evicted today to make room for X.", of a show "Seasons 1–2 were evicted on 12 December to
    make room."; a disk is named to an *admin* alone. *kept*: the person has a place in it."""
    said: dict[tuple[str, str], list[int | None]] = {}
    # What left with its disk was not evicted, and no disk is named.
    gone = [e.season_number for e in evicted if e.detail == GONE_DETAIL]
    for e in evicted:
        if e.detail == GONE_DETAIL:
            continue
        why = room_for(e.detail, keep_free_gb, admin=admin) or "To make room"
        key = (_evicted_when(e.evicted_at, now, zone), why[0].lower() + why[1:])
        said.setdefault(key, []).append(e.season_number)
    lines = []
    for (when, why), seasons in said.items():
        numbers = [n for n in seasons if n is not None]
        if not numbers:
            lines.append(f"Evicted{when} {why}.")
        else:
            verb = "was" if len(numbers) == 1 else "were"
            lines.append(f"{_seasons_said(numbers)} {verb} evicted{when} {why}.")
    if gone:
        numbers = [n for n in gone if n is not None]
        if not numbers:
            lines.append("Not here any more. You can get it again.")
        else:
            is_, them = ("is", "it") if len(numbers) == 1 else ("are", "them")
            lines.append(
                f"{_seasons_said(numbers)} {is_} not here any more. You can get {them} again."
            )
    if not lines:
        return None
    return " ".join(lines + (["Your place is kept."] if kept else []))


def _show_tmdb_id(e: lib.Evicted, view: DownloadView | None) -> int | None:
    """The TMDB id of the evicted title; of a season, the one the engine holds its show under."""
    if e.season_number is None or view is None:
        return e.tmdb_id
    return engine_show_id(view, e.tmdb_id, e.tvdb_id)


def _step_of(e: lib.Evicted, view: DownloadView | None) -> tuple[AgainStep, int | None]:
    if view is None:
        return again_step(e.asked, None, None)
    if view.off:
        # Asked for or not, as its title's page says.
        return "evicted", None
    if e.season_number is None:
        state, pct = view.state("movie", e.tmdb_id) if e.tmdb_id else (None, None)
        asked = e.asked and not _tracked(view, "movie", e.tmdb_id)
        return _looked_for(again_step(asked, state, pct), view, "movie", e.tmdb_id)
    tmdb_id = _show_tmdb_id(e, view)
    seasons = view.show_seasons(tmdb_id, e.tvdb_id, {})
    held = seasons.states.get(e.season_number) if seasons else None
    status = held.status if held else None
    if held and status == "partly_held" and not held.asked:
        status = "held"  # what came is all that is coming
    # The show's own state says nothing of the percent where another season is on disk.
    pct = None
    if status == "downloading" and tmdb_id and isinstance(view, EngineView):
        pct = view.queue_progress("tv", tmdb_id)
    asked = e.asked and not _tracked(view, "tv", tmdb_id)
    return _looked_for(again_step(asked, status, pct), view, "tv", tmdb_id, e.season_number)


def _tracked(view: DownloadView, kind: str, tmdb_id: int | None) -> bool:
    """Whether the engine holds the title: it then knows whether the title is still wanted, which
    having been asked for since does not say."""
    return bool(
        tmdb_id and isinstance(view, EngineView) and view.title_state(kind, tmdb_id) is not None
    )


def _looked_for(
    step: tuple[AgainStep, int | None],
    view: DownloadView,
    kind: str,
    tmdb_id: int | None,
    season: int | None = None,
) -> tuple[AgainStep, int | None]:
    """*step*, or searching where it is queued only for a copy that is looked for now."""
    if (
        step[0] == "queued"
        and tmdb_id
        and isinstance(view, EngineView)
        and view.brought(kind, tmdb_id, season) == "asked"
        and view.looks_now(kind, tmdb_id, season)
    ):
        return "searching", None
    return step


def evicted_fields(
    e: lib.Evicted, view: DownloadView | None, keep_free_gb: int, *, admin: bool = False
) -> dict[str, Any]:
    """One evicted film or season as a title's page says it: when and what for, its size then
    (to an *admin* alone), and its step on the way back."""
    step, pct = _step_of(e, view)
    return {
        "season": e.season_number,
        "at": e.evicted_at,
        "size": format_bytes(e.size_bytes) if admin and e.size_bytes else None,
        "for": room_for(e.detail, keep_free_gb, admin=admin),
        "step": step,
        "pct": pct,
    }


def again_request(
    title: str, tmdb_id: int | None, seasons: Sequence[int] = (), tvdb_id: int | None = None
) -> dict[str, Any] | None:
    """What Download again posts: a film's Re-download, or a show's seasons asked for; None
    without the TMDB id either needs. A show's *tvdb_id* rides beside it, for asking after the
    seasons where the engine cannot map one id to the other."""
    if not tmdb_id:
        return None
    if not seasons:
        return {"url": "/api/media/redownload", "body": {"title": title, "tmdb_id": tmdb_id}}
    picked = sorted(seasons)
    body = {"media_type": "tv", "tmdb_id": tmdb_id, "title": title}
    return {
        "url": "/api/search/download",
        "body": body | {"monitored_seasons": picked, "search_seasons": picked},
        **({"tvdb_id": tvdb_id} if tvdb_id else {}),
    }


def _show_of(e: lib.Evicted) -> object:
    return e.tvdb_id or (f"tmdb:{e.tmdb_id}" if e.tmdb_id else e.title.casefold())


def evicted_groups(
    evicted: Sequence[lib.Evicted], view: DownloadView | None
) -> list[dict[str, Any]]:
    """The evicted titles as cards show them, newest first: each film alone, a show's seasons
    together. ``step`` is the least far on of its seasons."""
    if view is not None:
        view.prime(
            ("movie" if e.season_number is None else "tv", e.tmdb_id) for e in evicted if e.tmdb_id
        )
    groups: dict[object, list[lib.Evicted]] = {}
    for e in evicted:
        key = ("film", e.audit_id) if e.season_number is None else ("show", _show_of(e))
        groups.setdefault(key, []).append(e)
    out = []
    for members in groups.values():
        first = members[0]
        step, pct = min((_step_of(e, view) for e in members), key=lambda s: _STEPS.index(s[0]))
        seasons = sorted(e.season_number for e in members if e.season_number is not None)
        out.append(
            {
                "kind": first.kind,
                "title": first.title,
                "tmdb_id": next((t for e in members if (t := _show_tmdb_id(e, view))), None),
                "tvdb_id": first.tvdb_id,
                "media_key": first.media_key,
                "seasons": seasons,
                "step": step,
                "pct": pct,
            }
        )
    return out


def in_one_read[T](conn: sqlite3.Connection, read: Callable[[], T]) -> T:
    """What *read* answers, of one moment: a keep made between two reads must not pass for the one
    a card shows."""
    if conn.in_transaction:
        return read()
    with conn:
        conn.execute("BEGIN")
        return read()


def known_type(value: str | None, admin: bool) -> str:
    """*value* when this person has that filter; else All."""
    known = {v for v, _, only in TYPES if admin or not only}
    return value if value in known else ""


def known_sort(value: str | None, admin: bool) -> lib.TitleOrder:
    """*value* when this person has that order; else Recently added."""
    orders = {*get_args(lib.RowOrder), *(ADMIN_SORTS if admin else ())}
    return cast(lib.TitleOrder, value) if value in orders else DEFAULT_SORT


def _held(
    movies: Sequence[lib.LibraryMovie], shows: Sequence[lib.LibraryShow]
) -> dict[str, lib.LibraryTitle]:
    titles = [
        lib.LibraryTitle(f"id:{m.key}", m.title, "movies", m.added_at, m.year, f"movie-{m.key}")
        for m in movies
    ] + [
        lib.LibraryTitle(
            f"show:{s.key}",
            s.title,
            "anime" if s.anime else "tv",
            s.added_at,
            s.year,
            f"show-{s.key}",
        )
        for s in shows
    ]
    return {t.key: t for t in titles}


def _opens(title: lib.LibraryTitle) -> bool:
    kind: Literal["movie", "show"] = "movie" if title.kind == "movies" else "show"
    return title_ref(kind, (title.ref or "").partition("-")[2]) is not None


def seen_of(films: set[str], shows: dict[str, lib.ShowSeen]) -> set[str]:
    """The refs of the titles seen, from the films and shows a caller has already read."""
    return {f"movie-{key}" for key in films} | {
        f"show-{key}" for key, seen in shows.items() if seen.watched
    }


def _line(conn: sqlite3.Connection) -> tuple[dict[str, str], dict[str, int]]:
    """By All titles' key, when each title that may be evicted was last touched (a show by its
    latest-touched such season, as the line places it), and what evicting it would free.

    The order is the evictor's, estimated without asking Plex what plays or the engine
    what downloads: the evictor asks them before it evicts anything.
    """
    cfg = read_eviction_config(conn)
    now = now_utc()
    playing = playing_now(conn, lambda: ())
    touched: dict[str, str] = {}
    freed: dict[str, int] = {}
    for disk in library_disks(conn):
        if not disk.trusted:
            continue
        for c in line_for(conn, disk, playing=playing, queue=(), cfg=cfg, now=now):
            if not c.evictable or c.untouched_at is None:
                continue
            key = f"show:{c.show_rating_key}" if c.show_rating_key else f"id:{c.media_item_id}"
            touched[key] = max(touched.get(key, ""), c.untouched_at.isoformat())
            freed[key] = freed.get(key, 0) + c.size_bytes
    return touched, freed


def load(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    movies: Sequence[lib.LibraryMovie],
    shows: Sequence[lib.LibraryShow],
    *,
    admin: bool,
    seen: set[str] | None = None,
    view: DownloadView | None = None,
) -> Library:
    """*seen* is seen_of's answer, when the caller has the reads already; *view* the
    download view the evicted titles' steps are read from, without which they are only evicted or
    queued."""
    if seen is None:
        seen = lib.seen_refs(conn, username, libraries)
    held = _held(movies, shows)
    evicted = _evicted_cards(conn, libraries, shows, view, admin=admin)
    if not admin:
        return Library(list(held.values()), seen, None, evicted)
    rows = {display_key(r): r for r in fetch_display_rows(conn)}
    touched, freed = _line(conn)
    return Library(
        _admin_titles(conn, rows, held, touched, set_aside_film_watches(conn)),
        seen,
        rows,
        evicted,
        freed,
    )


def _admin_titles(
    conn: sqlite3.Connection,
    rows: dict[str, sqlite3.Row],
    held: dict[str, lib.LibraryTitle],
    touched: dict[str, str],
    set_aside: dict[str, str],
) -> list[lib.LibraryTitle]:
    """*set_aside* is when a returned film was last watched while it was away, by its library id."""
    titles = []
    elsewhere = kept_under_another_key(
        conn, [i for row in rows.values() if not row["is_kept"] for i in row_items(row)]
    )
    for key, row in rows.items():
        kind = cast(Any, "movies" if row["display_type"] == "movie" else row["display_type"])
        own = held.get(key)
        # Nor can one be opened whose key Plex does not give.
        own = (
            own
            if own and _opens(own)
            else lib.LibraryTitle(key, row["title"], kind, row["added_at"] or "")
        )
        titles.append(
            replace(
                own,
                size_bytes=row["file_size_bytes"] or 0,
                watched_at=later(row["last_watched_at"], set_aside.get(row["id"])),
                kept=bool(row["is_kept"]) or not elsewhere.isdisjoint(row_items(row)),
                untouched_at=touched.get(key),
            )
        )
    return titles


# The download state an evicted title's card shows for its step on the way back, as an ordinary
# title's says how its download stands; a file in that the library does not hold yet is still
# downloading.
_BADGE_OF: dict[str, str] = {
    "needs_attention": "needs_attention",
    "waiting_for_space": "waiting_for_space",
    "searching": "searching",
    "queued": "queued",
    "downloading": "downloading",
    "arriving": "downloading",
}


def _years(
    conn: sqlite3.Connection, films: Sequence[dict[str, Any]], view: DownloadView | None
) -> dict[str, int]:
    """The year of each evicted film, by the key it had: from its old library row, or once a
    scan has pruned that, the engine's or the one TMDB told before. TMDB is not asked."""
    if not films:
        return {}
    rows = conn.execute(
        "SELECT id, year FROM media_items WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps([g["media_key"] for g in films]),),
    )
    years: dict[str, int] = {r["id"]: r["year"] for r in rows if r["year"]}
    for g in films:
        if (
            g["media_key"] not in years
            and g["tmdb_id"]
            and (year := _told_year(g["tmdb_id"], view))
        ):
            years[g["media_key"]] = year
    return years


def _told_year(tmdb_id: int, view: DownloadView | None) -> int | None:
    year = view.year(tmdb_id) if isinstance(view, EngineView) else None
    if not year:
        try:
            year = (held_details("movie", tmdb_id) or {}).get("year")
        except Exception:  # a failed ask of TMDB is kept for a while and raised again
            logger.debug("No held year for film %s", tmdb_id)
    return year if isinstance(year, int) and year > 0 else None


def _evicted_cards(
    conn: sqlite3.Connection,
    libraries: list[str],
    shows: Sequence[lib.LibraryShow],
    view: DownloadView | None,
    *,
    admin: bool,
) -> list[dict[str, Any]]:
    """The cards of the Evicted filter, newest first, each as an ordinary title's: it opens its
    title's page, a show's own where the library still holds some of it, and says how its
    download stands while it comes back."""
    groups = evicted_groups(lib.evicted_titles(conn, libraries), view)
    by_ids = {("tvdb", s.tvdb_id): s for s in shows if s.tvdb_id} | {
        ("tmdb", s.tmdb_id): s for s in shows if s.tmdb_id
    }
    years = _years(conn, [g for g in groups if not g["seasons"]], view)
    cards = []
    for g in groups:
        show = bool(g["seasons"])
        held = by_ids.get(("tvdb", g["tvdb_id"])) or by_ids.get(("tmdb", g["tmdb_id"]))
        tmdb_id = g["tmdb_id"] or (held.tmdb_id if show and held is not None else None)
        if show and held is not None:
            ref: str | None = f"show-{held.key}"
        elif tmdb_id:
            ref = f"tmdb-{'tv' if show else 'movie'}-{tmdb_id}"
        else:
            ref = None
        kind = _KINDS.get(g["kind"], "TV" if show else "Movie")
        if show:
            count = seasons_on_card(held.seasons if held is not None else g["seasons"], tmdb_id)
            subtitle = f"{kind} · {count} season{'' if count == 1 else 's'}" if count else kind
        else:
            year = years.get(g["media_key"])
            subtitle = f"{kind} · {year}" if year else kind
        state = _BADGE_OF.get(g["step"])
        says = None
        if view and state and tmdb_id:
            says = view.says("tv" if show else "movie", tmdb_id, listed=held is not None)
        cards.append(
            {
                "key": f"evicted:{g['media_key']}",
                "kind": "show" if show else "movie",
                "title": g["title"],
                "subtitle": subtitle,
                "poster_url": f"/api/poster/{g['media_key']}",
                "href": title_path(ref, g["title"]) if ref else None,
                "ref": ref,
                "progress_pct": None,
                "minutes_left": None,
                "watched": False,
                "mark_kind": None,
                "mark_key": None,
                "dismiss_ref": None,
                "together": None,
                "tmdb_ref": ref if ref and ref.startswith("tmdb-") else None,
                "level": None,
                "in_library": False,
                "download_state": state,
                "download_pct": g["pct"] if g["step"] == "downloading" else None,
                "download_says": says and {**says, "text": card_words.as_told(says, admin=admin)},
            }
        )
    return cards


def _is_of(title: lib.LibraryTitle, type_: str, seen: set[str]) -> bool:
    if type_ == "unseen":
        return title.ref not in seen
    if type_ == "kept":
        return title.kept
    return not type_ or title.kind == type_


def _filtered(
    library: Library, type_: str, sort: lib.TitleOrder | None = None
) -> list[lib.LibraryTitle]:
    """The titles of the filter *type_*; in the order Next to go, only those in the line, which
    the Kept filter is not bound by: kept titles are never in it."""
    in_line = sort == "next" and type_ != "kept"
    return [
        t
        for t in library.titles
        if _is_of(t, type_, library.seen) and (not in_line or t.untouched_at is not None)
    ]


def _big(n: int) -> str:
    """*n* bytes as the totals here say them: a terabyte or more to two places, as the meter does."""
    if n >= 1 << 50:
        return f"{n / (1 << 50):.2f} PB"
    return f"{n / (1 << 40):.2f} TB" if n >= 1 << 40 else format_bytes(n)


def _fact(library: Library, titles: Sequence[lib.LibraryTitle], type_: str, sort: str) -> str:
    if type_ in _FACTS:
        return _FACTS[type_]
    if sort == "next":
        return _FACTS["next"]
    said = [f"{_big(sum(t.size_bytes for t in titles))} of titles on disk"]
    freed = sum(library.reclaimable.get(t.key, 0) for t in titles)
    if freed:
        said.append(f"{_big(freed)} of it reclaimable")
    return " · ".join(said)


def bar(
    conn: sqlite3.Connection,
    library: Library,
    type_: str,
    now: datetime,
    sort: lib.TitleOrder | None = None,
) -> dict[str, Any]:
    """What stands over the grid: how many titles each filter has and, for an admin, the disk;
    Evicted says to anyone what it is."""
    shown = library.evicted if type_ == "evicted" else _filtered(library, type_, sort)
    counts = {
        value: sum(1 for t in library.titles if _is_of(t, value, library.seen))
        for value, _, only in TYPES
        if (library.admin or not only) and value != "evicted"
    }
    counts["evicted"] = len(library.evicted)
    fact = None
    if type_ == "evicted" or library.admin:
        fact = _fact(library, cast(list[lib.LibraryTitle], shown), type_, sort or "")
    return {
        "type": type_,
        "counts": counts,
        "fact": fact,
        "total": len(shown),
        "empty": _empty(conn, type_, library.admin),
    }


def _empty(conn: sqlite3.Connection, type_: str, admin: bool) -> dict[str, str]:
    """What a grid of *type_* with nothing in it says."""
    if type_:
        title = _NONE[type_]
        return {
            "title": title,
            "link": "Show all titles",
            "href": "/all/library",
            "filter": "",
        }
    if not admin:
        return {
            "title": "The library is empty for now",
            "link": "Back to all rows",
            "href": "/",
        }
    if not plex_is_configured(conn):
        return {
            "title": "Connect Plex to get started",
            "text": "Connect it to start watching.",
            "link": "Set up Plex",
            "href": "/setup/plex",
        }
    return {
        "title": "Your library is empty",
        "text": "Press Sync now in Settings to pull in media from Plex.",
        "link": "Open Settings",
        "href": "/settings/libraries",
    }


def _watched(title: lib.LibraryTitle) -> str:
    ago = days_ago(title.watched_at)
    return f"Watched {ago}" if ago else "Never watched"


def _how_long(since: str | None, now: datetime) -> str:
    """How long ago *since* was, in its largest whole unit: "3 years", "5 months", "2 weeks"."""
    at = parse_iso_utc(since)
    days = max((now - at).days, 1) if at else 1
    for unit, size in (("year", 365), ("month", 30), ("week", 7), ("day", 1)):
        if days >= size * (2 if unit in ("month", "week") else 1):
            n = days // size
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return "1 day"


def _caption(
    title: lib.LibraryTitle, item: dict[str, Any], sort: lib.TitleOrder, type_: str, now: datetime
) -> tuple[str | None, str | None]:
    """The line under the poster where it says what the grid goes by, and how it stands out."""
    kept = bool(item["protected"])
    if sort in ("size", "small"):
        return format_bytes(title.size_bytes) + (" · Kept" if kept else ""), None
    if sort in ("seen", "stalest"):
        said = _watched(title)
        return said, "bad" if said == "Never watched" else None
    if sort == "next" and title.untouched_at:
        if title.watched_at is None:
            return "Never watched", None
        return f"Untouched {_how_long(title.untouched_at, now)}", None
    if type_ == "kept" and item["protection_label"]:
        return str(item["protection_label"]), None
    return None, None


def _admin_fields(
    conn: sqlite3.Connection, title: lib.LibraryTitle, item: dict[str, Any], keep: object
) -> dict[str, Any]:
    """What an admin's Keep and Delete of the title need, as watch/admin.js takes them."""
    tv = bool(item["is_tv"])
    several = tv and item["season_count"] != 1
    # A show of several seasons carries no item to delete, only the show whose seasons are listed.
    delete: dict[str, Any] = {"show_rk": item["show_rating_key"]}
    if not several:
        delete |= {
            "id": item["id"],
            "kind": "season" if tv else "movie",
            "size": item["file_size"],
        }
        if item["protected"]:
            now = now_utc()
            delete["keep"] = _keep_reply(fetch_keep(conn, item["id"]), now)
            show = item["show_rating_key"]
            of_show = fetch_show_kept_status(conn, show) if show else None
            delete["show_keep"] = _keep_reply(of_show, now)
            if tv:
                (delete["season"],) = conn.execute(
                    "SELECT season_number FROM media_items WHERE id = ?", (item["id"],)
                ).fetchone()
        if tv and (fetched := still_fetched(conn, item["show_rating_key"])):
            (number,) = conn.execute(
                "SELECT season_number FROM media_items WHERE id = ?", (item["id"],)
            ).fetchone()
            if number in fetched:
                delete["ends"] = [number]
    unkeep = None
    if item["protected"]:
        # A show's keeps can sit on several seasons and on the show itself.
        unkeep = "dialog" if several or item["show_kept"] else "item"
    facts: list[str] = [format_bytes(title.size_bytes), f"{_watched(title)} by anyone"]
    if item["protection_label"]:
        facts.append(item["protection_label"])
    return {
        "id": item["id"],
        "is_tv": tv,
        "show_rk": item["show_rating_key"],
        "has_rk": item["has_rating_key"],
        "show_title": item["show_title_raw"],
        "title": item["title"],
        "kept": item["protected"],
        "keep": keep,
        "seasons": item["season_count"],
        "has_keeps": bool(item["protection_label"]),
        "delete": delete,
        "unkeep": unkeep,
        "facts": " · ".join(facts),
    }


def _unheld_card(item: dict[str, Any]) -> dict[str, Any]:
    """A title Watch cannot open: a card that leads nowhere."""
    subtitle = _KINDS[item["media_type"]]
    key = item["plex_rating_key"]
    return {
        "kind": item["media_type"],
        "title": item["title"],
        "subtitle": subtitle,
        "poster_url": f"/api/poster/{key}" if key else None,
        "href": None,
        "watched": False,
        "mark_kind": None,
        "mark_key": None,
    }


def _cards(
    conn: sqlite3.Connection,
    library: Library,
    page: list[lib.LibraryTitle],
    cards_of: CardsOf,
    sort: lib.TitleOrder,
    type_: str,
    now: datetime,
) -> list[dict[str, Any]]:
    held = cards_of([t.ref for t in page if t.ref])
    if library.rows is None:
        return [{**held[t.ref], "key": t.key} for t in page if t.ref in held]
    items = shape_display_rows(conn, [library.rows[t.key] for t in page])
    ids = [cast(str, i["id"]) for i in items]
    keeps = fetch_keeps(conn, ids, now_iso())
    keeps |= fetch_keeps_elsewhere(conn, [i for i in ids if i not in keeps])
    cards = []
    for title, item in zip(page, items, strict=True):
        card = {**(held.get(title.ref or "") or _unheld_card(item)), "key": title.key}
        said, tone = _caption(title, item, sort, type_, now)
        if said:
            card["subtitle"] = said
        keep = keeps.get(cast(str, item["id"]))
        card["tone"] = tone
        card["admin"] = _admin_fields(conn, title, item, keep.as_read() if keep else None)
        cards.append(card)
    return cards


def page_of(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    library: Library,
    cards_of: CardsOf,
    *,
    type_: str,
    sort: lib.TitleOrder,
    limit: int,
    now: datetime,
    after: str = "",
) -> dict[str, Any]:
    """A page of the titles of *type_* in the order *sort*, past *after*, and the bar over them.
    Evicted comes whole, newest first, whatever the order."""
    if type_ == "evicted":
        return {"items": library.evicted, "next": None, **bar(conn, library, type_, now)}
    titles = _filtered(library, type_, sort)
    page, end = library_page(conn, username, libraries, titles, sort, limit, after)
    items = _cards(conn, library, page, cards_of, sort, type_, now)
    return {"items": items, "next": end, **bar(conn, library, type_, now, sort)}


def one_of(
    conn: sqlite3.Connection,
    library: Library,
    cards_of: CardsOf,
    key: str,
    *,
    type_: str,
    sort: lib.TitleOrder,
    now: datetime,
) -> dict[str, Any]:
    """The card of the title *key* as it is now, none when it is gone, and the bar."""
    if type_ == "evicted":
        items = [c for c in library.evicted if c["key"] == key]
        return {"items": items, "next": None, **bar(conn, library, type_, now)}
    titles = [t for t in library.titles if t.key == key]
    items = _cards(conn, library, titles, cards_of, sort, type_, now)
    return {"items": items, "next": None, **bar(conn, library, type_, now, sort)}


def unheld(
    conn: sqlite3.Connection,
    libraries: list[str],
    term: str,
    found: Sequence[lib.LibraryMovie | lib.LibraryShow],
) -> list[dict[str, Any]]:
    """An admin's cards of the titles *term* finds that Watch cannot open; *found* is every library
    title it finds."""
    # Finding their rows reads every title's name, which a search need not do with none there.
    if not conn.execute(
        "SELECT 1 FROM media_items WHERE CAST(plex_library_id AS TEXT) NOT IN"
        " (SELECT CAST(value AS TEXT) FROM json_each(?))"
        " OR (media_type != 'movie' AND show_rating_key IS NULL) LIMIT 1",
        (json.dumps(libraries),),
    ).fetchone():
        return []
    held = _held(
        [t for t in found if isinstance(t, lib.LibraryMovie)],
        [t for t in found if isinstance(t, lib.LibraryShow)],
    )
    # Neither what was seen nor its place in the line is on such a card.
    rows = {display_key(r): r for r in fetch_display_rows(conn, q=term)}
    library = Library(
        _admin_titles(conn, rows, held, {}, set_aside_film_watches(conn)), set(), rows
    )
    search = TitleSearch(conn, term)
    page = [t for t in library.titles if t.key not in held and search.distance(t.title) is not None]
    return _cards(conn, library, page, lambda _refs: {}, DEFAULT_SORT, "", now_utc())


__all__ = [
    "ADMIN_SORTS",
    "ADMIN_TYPES",
    "TYPES",
    "AgainStep",
    "Library",
    "again_request",
    "again_step",
    "bar",
    "evicted_fields",
    "evicted_groups",
    "evicted_note",
    "evicted_said",
    "in_one_read",
    "known_sort",
    "known_type",
    "load",
    "one_of",
    "page_of",
    "room_for",
    "unheld",
]
