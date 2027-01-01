"""What a person asked mediaman to download, and which of it they have not watched.

Every read is of one person's own requests and plays, for admins too. Whatever names another
person, or cannot be told to be theirs, is left out.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from mediaman.domain.library import catalog
from mediaman.shared.evicted import says_files_there
from mediaman.shared.library_selected import LIBRARY_SELECTED
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.repository import watch_library as lib

Kind = Literal["movie", "tv"]

# A request's audit row and its notification are written in one transaction, which may wait
# for the write lock in between.
_TOGETHER = timedelta(seconds=30)
# Until the row has been loaded once, one that is not there is waited for this long.
_WAITS = timedelta(days=30)
_ID_RE = re.compile(r"(tmdb|tvdb):(\d{1,10})(?::s(\d{1,4}))?")


@dataclass(frozen=True, slots=True)
class Request:
    """One download a person asked for. *kind* is None when only a name of it is known."""

    kind: Kind | None
    title: str
    tmdb_id: int | None
    tvdb_id: int | None
    season: int | None  # None for the film or the whole show
    asked_at: datetime
    # The email that it is there is still to be sent. It is the same request once it is.
    waiting: bool = field(compare=False)

    @property
    def has_id(self) -> bool:
        return bool(self.tmdb_id or self.tvdb_id)

    def names(self, kind: Kind, tmdb_id: int | None, tvdb_id: int | None, title: str) -> bool:
        """Whether it asks for this title."""
        if self.kind not in (None, kind):
            return False
        for mine, other in ((self.tmdb_id, tmdb_id), (self.tvdb_id, tvdb_id)):
            if mine and other:
                return mine == other
        return catalog.normalise_title(self.title) == catalog.normalise_title(title)


@dataclass(frozen=True, slots=True)
class _Notice:
    request: Request
    mine: bool
    named: bool  # it names the person's own account


@dataclass(frozen=True, slots=True)
class _Only:
    """The titles one read is for, by their ids."""

    tmdb_ids: Collection[int]
    tvdb_ids: Collection[int]


def requests_of(
    conn: sqlite3.Connection, username: str, only: _Only | None = None
) -> list[Request]:
    """What *username* asked for and has not taken back, newest first, a title as often as it
    was asked for.

    The audit log names who was signed in, the notification what was asked for. A request made
    from an emailed link has no account in either: it is that of the one account with the
    address it was sent to, if it had it by then, unless the audit log says another account
    made it. With *only*, those of its titles are all there, others may be left out, and only
    what may be about those is read, however long the history.
    """
    user = conn.execute(
        "SELECT id, username, email, created_at FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    if user is None:
        return []
    notices = _notices(conn, user, only)
    written = _WrittenWith(notices)
    # Another's row only tells whose a notification naming nobody is.
    others = any(not notice.named for notice in notices)
    # Of *only*, the rows that name it: by a title of its mails, or by an id.
    named_it, names = "", {}
    if only is not None:
        requested = [n.request for n in notices]
        tvdb_ids = {*only.tvdb_ids, *(r.tvdb_id for r in requested if r.tvdb_id)}
        shows = [f"tvdb:{n}" for n in tvdb_ids]
        films = [f"tmdb:{n}" for n in only.tmdb_ids]
        names = {
            "names": json.dumps([*(r.title for r in requested), *films, *shows]),
            "shows": json.dumps(shows),
        }
        named_it = (
            " AND id IN (SELECT id FROM audit_log"
            " WHERE media_item_id IN (SELECT value FROM json_each(:names))"
            " UNION ALL SELECT a.id FROM json_each(:shows) s CROSS JOIN audit_log a"
            # Every season of the show: ';' follows ':'.
            " ON a.media_item_id >= s.value || ':' AND a.media_item_id < s.value || ';')"
        )
    # rationale: the fixed actions and the clause above only; every value is bound
    audits = conn.execute(
        "SELECT media_item_id, detail, created_at,"  # nosec B608
        " actor_id = :id OR (actor_id IS NULL AND actor = :name"
        " AND julianday(created_at) >= julianday(:since)) AS mine FROM audit_log"
        # The plus keeps SQLite off the index on the action, which holds all of history.
        " WHERE +action IN ('downloaded', 're_downloaded') AND COALESCE(actor, '') != ''"
        f" AND (:others OR actor_id = :id OR actor = :name){named_it} ORDER BY id",
        {
            "id": user["id"],
            "name": user["username"],
            "since": user["created_at"],
            "others": others,
            **names,
        },
    ).fetchall()
    found: list[Request] = []
    taken: set[int] = set()
    for row in audits:
        if not row["mine"] and not written.knows(row["media_item_id"]):
            continue
        at = parse_iso_utc(row["created_at"])
        if at is None:
            continue
        own = next(
            (
                place
                for place in written.places(row["media_item_id"], row["detail"] or "", at)
                if place not in taken and (row["mine"] or not notices[place].named)
            ),
            None,
        )
        if own is not None:
            taken.add(own)
        if not row["mine"]:
            continue
        if own is not None:
            found.append(replace(notices[own].request, asked_at=at))
        elif (named := _named(row["media_item_id"], row["detail"] or "", at)) is not None:
            found.append(named)
    for place, notice in enumerate(notices):
        # One an audit row was written with is that row's person's.
        if place not in taken and notice.mine:
            found.append(notice.request)
    cancelled = _cancelled(conn, user["id"])
    kept = [
        r for r in found if (at := cancelled.get((r.kind, r.tmdb_id))) is None or r.asked_at > at
    ]
    return sorted(kept, key=lambda r: r.asked_at, reverse=True)


def _cancelled(
    conn: sqlite3.Connection, user_id: int
) -> dict[tuple[str | None, int | None], datetime]:
    """When the person last took back their request of each title they did."""
    rows = conn.execute(
        "SELECT media_type, tmdb_id, cancelled_at FROM cancelled_requests WHERE user_id = ?",
        (user_id,),
    )
    return {
        (r["media_type"], r["tmdb_id"]): at
        for r in rows
        if (at := parse_iso_utc(r["cancelled_at"])) is not None
    }


# True of a mail sent to the account's address since it has had it, and no other account has.
_BY_ADDRESS = (
    ":email IS NOT NULL AND email = :email COLLATE NOCASE"
    " AND julianday(created_at) >= julianday(:since)"
    " AND NOT EXISTS (SELECT 1 FROM admin_users u WHERE u.email = :email COLLATE NOCASE"
    " AND u.id != :id)"
)


def _account(conn: sqlite3.Connection, user: sqlite3.Row) -> dict[str, object]:
    """What _BY_ADDRESS and a row's own account name are matched with."""
    return {
        "email": user["email"] or None,
        "since": _address_since(conn, user),
        "id": user["id"],
        "name": user["username"],
    }


def close_notices(
    conn: sqlite3.Connection,
    username: str,
    kind: str,
    tmdb_id: int,
    tvdb_id: int | None,
) -> None:
    """Close each mail of the title still owed to *username*, by their account or their
    address: none follows. Does not commit."""
    user = conn.execute(
        "SELECT id, username, email, created_at FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    if user is None:
        return
    # The TMDB id is written where only the TVDB one was, for _cancelled to know the row by.
    conn.execute(
        "UPDATE download_notifications SET notified = 1, claimed_at = NULL,"
        " tmdb_id = COALESCE(tmdb_id, :tmdb)"
        " WHERE (media_type = 'movie') = (:kind = 'movie')"
        " AND (tmdb_id = :tmdb OR tvdb_id = :tvdb)"
        " AND notified != 1"
        f" AND (username = :name OR (username IS NULL AND {_BY_ADDRESS}))",
        {
            **_account(conn, user),
            "kind": kind,
            "tmdb": tmdb_id,
            "tvdb": tvdb_id,
        },
    )


def owed_seasons(
    conn: sqlite3.Connection, kind: str, tmdb_id: int, tvdb_id: int | None
) -> list[int | None]:
    """The season of each mail of the title still owed to somebody with no request of it open,
    None for one of the film or of no single season."""
    rows = conn.execute(
        "SELECT season_number FROM download_notifications n WHERE notified != 1"
        " AND (media_type = 'movie') = (:kind = 'movie') AND (tmdb_id = :tmdb OR tvdb_id = :tvdb)"
        " AND NOT EXISTS (SELECT 1 FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE r.done_at IS NULL"
        " AND r.media_type = :kind AND r.tmdb_id = :tmdb AND (u.username = n.username"
        " OR (n.username IS NULL AND u.email = n.email COLLATE NOCASE)))",
        {"kind": kind, "tmdb": tmdb_id, "tvdb": tvdb_id},
    )
    return [r[0] for r in rows]


def _notices(conn: sqlite3.Connection, user: sqlite3.Row, only: _Only | None) -> list[_Notice]:
    of_only, ids = "", {}
    if only is not None:
        ids = {
            "tmdb": json.dumps(list(only.tmdb_ids)),
            "tvdb": json.dumps(list(only.tvdb_ids)),
        }
        # Every mail of a title that has the name of one of them: an audit row says no more.
        of_only = (
            " AND title IN (SELECT title FROM download_notifications"
            " WHERE tmdb_id IN (SELECT value FROM json_each(:tmdb))"
            " UNION SELECT title FROM download_notifications"
            " WHERE tmdb_id IS NULL AND tvdb_id IN (SELECT value FROM json_each(:tvdb)))"
        )
    rows = conn.execute(
        "SELECT title, media_type, tmdb_id, tvdb_id, season_number, notified, created_at,"  # nosec B608
        f" username, {_BY_ADDRESS} AS by_address"
        " FROM download_notifications WHERE title != '' AND (email != '' OR username = :name)"
        f" AND (username IS NULL OR username = :name){of_only} ORDER BY id",
        {**_account(conn, user), **ids},
    ).fetchall()
    found = []
    for r in rows:
        at = parse_iso_utc(r["created_at"])
        if at is None:
            continue
        request = Request(
            "movie" if r["media_type"] == "movie" else "tv",
            r["title"],
            r["tmdb_id"],
            r["tvdb_id"],
            r["season_number"],
            at,
            r["notified"] != 1,
        )
        mine = r["username"] is not None or bool(r["by_address"])
        found.append(_Notice(request, mine, r["username"] is not None))
    return found


def _address_since(conn: sqlite3.Connection, user: sqlite3.Row) -> str | None:
    """Since when the account has had its address, without a break; None when not known.

    An entry from before the log named the address may be of any change, so the time of the
    latest one counts.
    """
    born = parse_iso_utc(user["created_at"])
    if not user["email"] or born is None:
        return None
    email = user["email"].lower()
    since = None
    for row in conn.execute(
        "SELECT actor, actor_id, detail, created_at FROM audit_log"
        " WHERE action = 'sec:user.email_updated' ORDER BY id DESC"
    ):
        at = parse_iso_utc(row["created_at"])
        if at is None or at < born:
            continue
        body = _body_of(row["detail"] or "")
        target = body.get("target_username")
        if target is None:
            own = row["actor_id"] == user["id"] or (
                row["actor_id"] is None and row["actor"] == user["username"]
            )
        else:
            own = target == user["username"]
        if not own:
            continue
        if body.get("cleared") or str(body.get("email") or email).lower() != email:
            break
        since = at
        if str(body.get("previous") or "").lower() != email:
            break
    return since.isoformat() if since else None


def _body_of(detail: str) -> Mapping[str, object]:
    """The JSON that ends a security entry's *detail*, after its actor and address."""
    try:
        body = json.loads(detail[detail.index(" {") + 1 :])
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def day_out(conn: sqlite3.Connection, kind: Kind, tmdb_id: int, season: int | None) -> str | None:
    """The day ("2026-01-31") the download engine has on record for the film's release, or for
    the first episode of the show or of its season *season*; None where it has none. From the
    database, so it can be read with downloads off."""
    if kind == "movie":
        row = conn.execute(
            "SELECT substr(release_date, 1, 10) FROM engine_movies WHERE tmdb_id = ?", (tmdb_id,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT substr(MIN(e.air_date_utc), 1, 10) FROM engine_episodes e"
            " JOIN engine_series t ON t.id = e.series_id WHERE t.tmdb_id = :tmdb AND CASE"
            " WHEN :season IS NULL THEN e.season_number > 0 ELSE e.season_number = :season END",
            {"tmdb": tmdb_id, "season": season},
        ).fetchone()
    return row[0] if row else None


def _added_to(name: str, detail: str) -> Kind | None:
    # Stored lines name the app that took the add, not the kind.
    if detail.startswith((f"Added film '{name}' by ", f"Added '{name}' to Radarr")):
        return "movie"
    shows = (f"Added show '{name}' by ", f"Added '{name}' to Sonarr")
    return "tv" if detail.startswith(shows) else None


class _WrittenWith:
    """The notifications, to be found by the audit row one was written with."""

    def __init__(self, notices: Sequence[_Notice]) -> None:
        self._notices = notices
        #: Their places by what an audit row calls the title, then by the time.
        self._places: dict[tuple[str, str], dict[int, list[int]]] = {}
        for place, notice in enumerate(notices):
            asked = notice.request
            for key in (
                ("title", asked.title),
                ("tmdb", str(asked.tmdb_id)),
                ("tvdb", str(asked.tvdb_id)),
            ):
                slots = self._places.setdefault(key, {})
                slots.setdefault(_slot(asked.asked_at), []).append(place)

    @staticmethod
    def _key(name: str) -> tuple[str, str]:
        id_of = _ID_RE.fullmatch(name)
        return (id_of[1], str(int(id_of[2]))) if id_of else ("title", name)

    def knows(self, name: str) -> bool:
        return self._key(name) in self._places

    def places(self, name: str, detail: str, at: datetime) -> Iterator[int]:
        """The places of those the audit row of *name* may have been written with, in order."""
        key = self._key(name)
        kind = _added_to(name, detail) if key[0] == "title" else None
        slots = self._places.get(key, {})
        slot = _slot(at)
        for place in sorted(p for near in (-1, 0, 1) for p in slots.get(slot + near, ())):
            asked = self._notices[place].request
            if abs(asked.asked_at - at) <= _TOGETHER and kind in (None, asked.kind):
                yield place


def _slot(at: datetime) -> int:
    return int(at.timestamp() // _TOGETHER.total_seconds())


def _named(name: str, detail: str, at: datetime) -> Request | None:
    """The request of an audit row with no notification: it knows an id or a title."""
    id_of = _ID_RE.fullmatch(name)
    if id_of is None:
        kind = _added_to(name, detail)
        return Request(kind, name, None, None, None, at, False) if name else None
    id_kind, number, season = id_of.groups()
    if id_kind == "tmdb":
        return Request("movie", "", int(number), None, None, at, False)
    return Request("tv", "", None, int(number), int(season) if season else None, at, False)


@dataclass(frozen=True, slots=True)
class Held:
    """The library, as requests are matched to it, and what the person has seen of it."""

    index: catalog.LibraryIndex
    movies: dict[str, lib.LibraryMovie]
    shows: dict[str, lib.LibraryShow]
    seen_films: set[str]
    seen_shows: dict[str, lib.ShowSeen]
    _by_title: dict[tuple[Kind, str], list[str]] = field(default_factory=dict)

    def refs_titled(self, kind: Kind | None, title: str) -> list[str]:
        """The refs of the titles of that name, of either kind when *kind* is None."""
        kinds: tuple[Kind, ...] = (kind,) if kind else ("movie", "tv")
        name = catalog.normalise_title(title)
        return [ref for k in kinds for ref in self._by_title.get((k, name), [])]

    def ref_of(self, request: Request) -> str | None:
        """The library ref of what was asked for. By its name alone only where one title has it."""
        if request.kind == "movie" and request.tmdb_id:
            return self.index.movies_by_tmdb.get(request.tmdb_id)
        if request.kind == "tv" and (request.tmdb_id or request.tvdb_id):
            by_tvdb = self.index.shows_by_tvdb.get(request.tvdb_id or 0)
            return by_tvdb or self.index.shows_by_tmdb.get(request.tmdb_id or 0)
        named = self.refs_titled(request.kind, request.title) if request.title else []
        return named[0] if len(named) == 1 else None

    def is_there(self, ref: str, season: int | None) -> bool:
        """Whether the library has the title, and its *season* if that was asked for. The index,
        held a while, may name one that is gone."""
        kind, _, key = ref.partition("-")
        if kind == "movie":
            return key in self.movies
        return key in self.shows and (season is None or season in self._seen(key).seasons)

    def is_watched(self, ref: str, season: int | None) -> bool:
        kind, _, key = ref.partition("-")
        if kind == "movie":
            return key in self.seen_films
        show = self._seen(key)
        if season is None:
            return show.watched
        return season in show.seasons and show.seasons[season].watched

    def _seen(self, key: str) -> lib.ShowSeen:
        return self.seen_shows.get(key) or lib.ShowSeen()


def held_library(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
) -> Held:
    movies = {m.key: m for m in lib.library_movies(conn, libraries)}
    shows = {s.key: s for s in lib.library_shows(conn, libraries)}
    held = Held(
        index,
        movies,
        shows,
        lib.seen_films(conn, username, libraries) | _films_played_in_plex(conn, username),
        _with_plex_plays(conn, username, lib.show_seen(conn, username, libraries)),
    )
    for m in movies.values():
        held._by_title.setdefault(("movie", catalog.normalise_title(m.title)), []).append(
            f"movie-{m.key}"
        )
    for s in shows.values():
        held._by_title.setdefault(("tv", catalog.normalise_title(s.title)), []).append(
            f"show-{s.key}"
        )
    return held


def _films_played_in_plex(conn: sqlite3.Connection, username: str) -> set[str]:
    rows = conn.execute(
        "SELECT rating_key FROM plex_plays WHERE username = ? AND media_type = 'movie'"
        " AND rating_key IS NOT NULL",
        (username,),
    )
    return {r["rating_key"] for r in rows}


def _with_plex_plays(
    conn: sqlite3.Connection, username: str, seen: dict[str, lib.ShowSeen]
) -> dict[str, lib.ShowSeen]:
    """*seen* with the episodes played in Plex's own apps that it does not count."""
    rows = conn.execute(
        "SELECT mi.show_rating_key, mi.season_number, json_extract(e.value, '$.key') AS episode"
        " FROM media_items mi, json_each(mi.episode_keys) e"
        " WHERE mi.show_rating_key IN (SELECT show_rating_key FROM plex_plays"
        " WHERE username = :name) AND mi.season_number > 0"
        " AND EXISTS (SELECT 1 FROM plex_plays p WHERE p.username = :name"
        " AND p.rating_key = json_extract(e.value, '$.key'))"
        " AND NOT EXISTS (SELECT 1 FROM watch_progress wp WHERE wp.username = :name"
        " AND wp.rating_key = json_extract(e.value, '$.key')"
        " AND (wp.watched = 1 OR wp.seen_at IS NOT NULL))",
        {"name": username},
    ).fetchall()
    for r in rows:
        season = seen.get(r["show_rating_key"], lib.ShowSeen()).seasons.get(r["season_number"])
        if season is not None and r["episode"] not in season.by_mark:
            seen[r["show_rating_key"]].seasons[r["season_number"]] = replace(
                season, seen=season.seen + 1
            )
    return seen


def is_over(
    conn: sqlite3.Connection, username: str, requests: Iterable[Request], *, plays: bool = True
) -> set[Request]:
    """Those of *requests* whose title was deleted, or played by the person, since: for one the
    library does not hold, over and done with unless it was asked for again. With *plays* False,
    those deleted alone."""
    requests = list(requests)
    # Where each has a TMDB id, a deletion or a play with another one is of none of them.
    ids = {r.tmdb_id for r in requests}
    theirs, values = "", []
    if all(ids):
        theirs = " (tmdb_id IN (SELECT value FROM json_each(?)) OR tmdb_id IS NULL) AND"
        values = [json.dumps([*ids, 0])]
    # rationale: the fixed clause above only; every value is bound
    deleted = conn.execute(
        "SELECT d.media_type, d.tmdb_id, d.tvdb_id, d.season_number, d.title, a.created_at"  # nosec B608
        f" FROM deleted_media d JOIN audit_log a ON a.id = d.audit_id WHERE{theirs} 1",
        values,
    ).fetchall()
    played = (
        []
        if not plays
        else conn.execute(
            "SELECT media_type, tmdb_id, NULL AS tvdb_id, NULL AS season_number, title,"  # nosec B608
            f" played_at AS created_at FROM played_titles WHERE{theirs} username = ?"
            " AND media_type = 'movie'",
            (*values, username),
        ).fetchall()
    )
    ends: dict[tuple[Kind, str, object], list[tuple[sqlite3.Row, datetime]]] = {}
    for row in (*deleted, *played):
        at = parse_iso_utc(row["created_at"])
        if at is None:
            continue
        kind: Kind = "movie" if row["media_type"] == "movie" else "tv"
        for key in _end_keys(kind, row["tmdb_id"], row["tvdb_id"], row["title"]):
            ends.setdefault(key, []).append((row, at))

    def ended(request: Request) -> bool:
        kinds: tuple[Kind, ...] = (request.kind,) if request.kind else ("movie", "tv")
        return any(
            at >= request.asked_at
            and (request.season is None or row["season_number"] in (None, request.season))
            and request.names(kind, row["tmdb_id"], row["tvdb_id"], row["title"])
            for kind in kinds
            for key in _end_keys(kind, request.tmdb_id, request.tvdb_id, request.title)
            for row, at in ends.get(key, ())
        )

    return {request for request in requests if ended(request)}


def _end_keys(
    kind: Kind, tmdb_id: int | None, tvdb_id: int | None, title: str
) -> list[tuple[Kind, str, object]]:
    """All that a deletion or a play and a request of the same title can have in common."""
    keys: list[tuple[Kind, str, object]] = [(kind, "title", catalog.normalise_title(title))]
    if tmdb_id:
        keys.append((kind, "tmdb", tmdb_id))
    if tvdb_id:
        keys.append((kind, "tvdb", tvdb_id))
    return keys


# The state each request had in the row when it was last loaded, by the person, None when it
# was not in it: what is not in the library is known to the download engine alone. Lost with a
# restart.
_shown: dict[str, dict[Request, str | None]] = {}
# The keys of the cards of each person's row as last loaded: the header's strip says how those
# stand first. Lost with a restart, until the row is loaded again.
_rows: dict[str, tuple[str, ...]] = {}


def remember_shown(
    conn: sqlite3.Connection,
    username: str,
    requests: Iterable[Request],
    shown: Mapping[Request, str | None],
    cards: Iterable[str] = (),
) -> None:
    """*shown* is of those of the person's *requests* it is known of now, *cards* the keys of
    the row's cards in order. What is remembered of others than *requests*, and of accounts
    deleted since, is dropped."""
    earlier = _shown.get(username, {})
    _shown[username] = {r: earlier[r] for r in requests if r in earlier} | dict(shown)
    _rows[username] = tuple(cards)
    accounts = {r["username"] for r in conn.execute("SELECT username FROM admin_users")}
    for gone in set(_shown) - accounts:
        _shown.pop(gone, None)
        _rows.pop(gone, None)


def forget_card(username: str, key: str) -> None:
    """Drop the card *key* from what is remembered of the person's row."""
    if username in _rows:
        _rows[username] = tuple(k for k in _rows[username] if k != key)


def row_keys(username: str) -> tuple[str, ...]:
    """The keys of the cards of *username*'s row as last loaded, in its order."""
    return _rows.get(username, ())


def list_keys(conn: sqlite3.Connection, username: str, keys: Collection[str]) -> dict[str, bool]:
    """Which of *keys*, as the list of downloads names titles, are *username*'s by what they
    asked for, as their row has it: an ask held only as a mail notice too. False for a show
    whose asks are all for what was deleted since, which is theirs only in what is still to
    come."""
    if not keys:
        return {}
    view = catalog.download_view()
    shown = set(row_keys(username))
    found: dict[str, bool] = {}
    # What the row has not shown of them is put to the row's rule here.
    unshown: list[tuple[str, Request]] = []
    split = [k.partition("-")[::2] for k in keys]
    named = [(kind, int(n)) for kind, n in split if n.isdecimal()]
    only = _Only(
        {n for _, n in named},
        {tvdb for kind, n in named if kind == "tv" and (tvdb := view.tvdb_id(n))},
    )
    for request in requests_of(conn, username, only):
        tmdb_id = request.tmdb_id
        if not tmdb_id and request.tvdb_id:
            tmdb_id = view.tmdb_id_for_tvdb(request.tvdb_id)
        kind = "movie" if request.kind == "movie" else "tv"
        if not tmdb_id or (key := f"{kind}-{tmdb_id}") not in keys:
            continue
        if key in shown:
            found[key] = True
        else:
            unshown.append((key, replace(request, tmdb_id=tmdb_id)))
    # Of what the library still holds, a season that went takes nothing from the rest. The
    # deletions are many: they are read only where something is left to ask them of.
    missing = [r for _, r in unshown if not _in_library(conn, r)]
    over = is_over(conn, username, missing) if missing else set()
    for key, request in unshown:
        if request not in over:
            found[key] = True
        elif request.kind == "tv":
            found.setdefault(key, False)
    return found


def _in_library(conn: sqlite3.Connection, request: Request) -> bool:
    row = conn.execute(
        "SELECT 1 FROM media_items WHERE (media_type = 'movie') = (? = 'movie')"
        " AND (tmdb_id = ? OR tvdb_id = ?) LIMIT 1",
        (request.kind, request.tmdb_id, request.tvdb_id),
    ).fetchone()
    return row is not None


def _only_unticked(conn: sqlite3.Connection, request: Request) -> bool:
    """Whether what was asked for is in a library that is not ticked, and in none that is."""
    evicted_at = (
        "(SELECT MAX(a.created_at) FROM audit_log a"
        " WHERE a.media_item_id = mi.id AND a.action = 'evicted')"
    )
    # rationale: the interpolated conditions are fixed strings; every value is bound
    row = conn.execute(
        f"SELECT MAX({LIBRARY_SELECTED}) FROM media_items mi"  # nosec B608
        " WHERE (mi.media_type = 'movie') = (:kind = 'movie')"
        " AND (mi.tmdb_id = :tmdb OR mi.tvdb_id = :tvdb)"
        " AND (:season IS NULL OR mi.season_number = :season)"
        f" AND {says_files_there('mi', evicted_at)}",
        {
            "kind": request.kind,
            "tmdb": request.tmdb_id,
            "tvdb": request.tvdb_id,
            "season": request.season,
            "now": now_utc().isoformat(),
        },
    ).fetchone()
    return bool(row[0] == 0)


def listed_episodes(
    conn: sqlite3.Connection, show_keys: Collection[str]
) -> dict[str, list[tuple[int, int, str]]]:
    """By show, the season, number and rating key of each episode the last scan lists of it."""
    evicted_at = (
        "(SELECT MAX(a.created_at) FROM audit_log a"
        " WHERE a.media_item_id = mi.id AND a.action = 'evicted')"
    )
    # rationale: the interpolated condition is a fixed string; every value is bound
    rows = conn.execute(  # nosec B608
        "SELECT mi.show_rating_key AS show, mi.season_number AS season,"
        " json_extract(e.value, '$.number') AS number, json_extract(e.value, '$.key') AS key"
        " FROM media_items mi, json_each(mi.episode_keys) e"
        " WHERE mi.show_rating_key IN (SELECT value FROM json_each(:shows))"
        " AND mi.season_number IS NOT NULL AND number IS NOT NULL AND key IS NOT NULL"
        f" AND {says_files_there('mi', evicted_at)}"
        " ORDER BY season, number",
        {"shows": json.dumps(list(show_keys)), "now": now_utc().isoformat()},
    )
    found: dict[str, list[tuple[int, int, str]]] = {key: [] for key in show_keys}
    for r in rows:
        found[r["show"]].append((r["season"], r["number"], str(r["key"])))
    return found


def has_any(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
    above: Collection[str] = (),
    just_added: bool = False,
) -> bool:
    """Whether something they asked for, but the titles *above* the row, is there unwatched, or
    is still waited for, as far as is known here: the engine is not asked. With *just_added*,
    *above* is what only just arrived, and what is still to come of it is the row's."""
    asked = requests_of(conn, username)
    if not asked:
        return False
    held = held_library(conn, username, libraries, index)
    shown = _shown.get(username, {})
    young = now_utc() - _WAITS
    unsure = []
    for request in asked:
        ref = held.ref_of(request)
        if ref is not None and ref in above:
            # What only just arrived hides no more than what is there of it.
            there = held.is_there(ref, request.season) and shown.get(request) in (None, "ready")
            if not just_added or there:
                continue
        if ref is None or not held.is_there(ref, request.season):
            # The engine cannot look up a title known by its name alone; the downloads list has
            # none of it, so it is no place held here.
            if not request.has_id:
                continue
            state = shown.get(request)
            # Of a show, what is not out yet is none of what was deleted.
            if state == "coming" and request.kind != "movie":
                return True
            if state or (
                request not in shown
                and request.waiting
                and request.asked_at >= young
                and not _only_unticked(conn, request)
            ):
                unsure.append(request)
        elif not held.is_watched(ref, request.season):
            if request.has_id:
                return True
            # By its name alone, it may be another title than the one deleted.
            unsure.append(request)
    return bool(set(unsure) - is_over(conn, username, unsure))
