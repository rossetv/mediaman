"""The "Recommended for you" row of the Watch page as JSON: every batch of picks, each
pick marked when the library holds it or the engine is fetching it. The latest batch is the
person's pool, the newest picks of theirs still fresh across batches; it comes in the person's
order of the day, those new to them first, under one shown large."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.ai.picks import user_picks
from mediaman.domain.ai.picks.taste_portrait import updating_by
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.library.personal import recommendations
from mediaman.platform.db import get_db
from mediaman.shared.settings_reader import get_bool_setting
from mediaman.shared.time import now_utc
from mediaman.shared.title_states import ACTION_QUEUED
from mediaman.web.repository import recommended_visits as visits
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.recommended import (
    effective_fit,
    rated_titles,
    scored_median,
)
from mediaman.web.repository.search import card_scores
from mediaman.web.repository.seen_titles import person_marks
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.recommended.own import my_refresh
from mediaman.web.routes.watch.card_marks import CardMarks, card_marks, scored, title_key
from mediaman.web.routes.watch.catalog_api import held_fields

router = APIRouter()

_FEW_RATINGS = 5
# The picks shown large over Recommended, the spotlight first.
_TOP_PICKS = 5
_EVERY_PICK_MOST = 100  # the page of every pick shows the newest this many, and no older one

# How well a pick fits the person now, from its row and since when picks are new to them (see
# effective_fit).
Fit = Callable[[dict[str, object], datetime | None], float]


def _attach_states(
    conn: sqlite3.Connection,
    rows: list[dict[str, object]],
    view: catalog.DownloadView,
    username: str,
) -> None:
    """Mark each pick with its download state and percent done. A pick marked as sent
    for download that the service, set up and answering, no longer tracks loses the
    mark here and in the database, so it stops showing as queued. A view that an
    invalidate has outdated heals nothing: the flag may have been set since."""
    stale: list[object] = []
    view.prime(
        (media_type, tmdb_id)
        for row in rows
        if isinstance(tmdb_id := row.get("tmdb_id"), int)
        and (media_type := row.get("media_type")) in ("movie", "tv")
    )
    for row in rows:
        tmdb_id = row.get("tmdb_id")
        media_type = row.get("media_type")
        if not isinstance(tmdb_id, int) or tmdb_id <= 0 or media_type not in ("movie", "tv"):
            continue
        state, pct = view.state(media_type, tmdb_id)
        if state is not None:
            row["download_state"] = state
            row["download_pct"] = pct
        elif row.get("downloaded_at") and view.answers_for(media_type):
            row["downloaded_at"] = None
            stale.append(row["id"])
    user_picks.clear_downloaded(conn, username, stale)


def _card(
    row: dict[str, object],
    index: catalog.LibraryIndex,
    view: catalog.DownloadView,
    held: Callable[[str | None], dict[str, object]],
    marks: CardMarks,
) -> dict[str, object]:
    pick_ref = f"pick-{row['id']}"
    kind: Literal["movie", "tv"] = "movie" if row.get("media_type") == "movie" else "tv"
    tmdb_id = row.get("tmdb_id")
    title = str(row.get("title") or "")
    library_ref = None
    pct = row.get("download_pct")
    state = row.get("download_state")
    year = row.get("year")
    says = None
    if isinstance(tmdb_id, int) and tmdb_id > 0:
        library_ref = index.library_ref(
            kind, tmdb_id, title, view, year=year if isinstance(year, int) else None
        )
        # Of a pick the engine says a state of, not of one only marked as sent.
        if state is not None:
            says = view.says(kind, tmdb_id, listed=library_ref is not None)
    if state is None and row.get("downloaded_at"):
        state = ACTION_QUEUED
    rating = row.get("rating")
    poster = row.get("poster_url")
    if not poster and isinstance(tmdb_id, int) and tmdb_id > 0:
        # A pick stored without a poster can have one on its title's page, once read.
        poster = (catalog.held_details(kind, tmdb_id) or {}).get("poster_url")
    card = catalog.discover_card(
        ref=library_ref or pick_ref,
        kind="movie" if kind == "movie" else "show",
        title=title,
        year=year if isinstance(year, int) else None,
        poster_url=catalog.tmdb_image_url(poster, "w342"),
        rating=round(float(rating), 1) if isinstance(rating, int | float) and rating else None,
        library_ref=library_ref,
        download_state=state if isinstance(state, str) else None,
        download_pct=pct if isinstance(pct, int) else None,
        says=says,
    )
    fields = held(library_ref)
    return {
        **card,
        **fields,
        **marks(title_key(kind, tmdb_id), library_ref, bool(fields["watched"])),
        # The pick's own scores, from when it was made; the ratings cache's, newer, win.
        **card_scores(_text(row.get("rt_rating")), _text(row.get("imdb_rating"))),
        "tmdb_id": tmdb_id if isinstance(tmdb_id, int) and tmdb_id > 0 else None,
        "pick_ref": pick_ref,
        "own": True,
        "ai_pick": True,
        "reason": row.get("reason") or None,
    }


def _untouched(card: dict[str, object]) -> bool:
    """Whether the person has done nothing with a pick yet: not rated, marked, held or fetched."""
    return not (
        card["in_library"] or card["download_state"] or card["level"] is not None or card["watched"]
    )


def _can_fetch(card: dict[str, object], view: catalog.DownloadView) -> bool:
    """Whether Download can fetch a pick: a TMDB title, downloading on, and not a show
    tracked already."""
    tmdb_id = card["tmdb_id"]
    if not isinstance(tmdb_id, int) or engine_mode() != "on":
        return False
    return card["kind"] == "movie" or not view.show_tracked(tmdb_id)


def _freshen(
    conn: sqlite3.Connection,
    username: str,
    pairs: list[tuple[dict[str, object], dict[str, object]]],
    view: catalog.DownloadView,
    *,
    visit: bool,
    seen: bool,
    fit: Fit,
) -> tuple[list[dict[str, object]], list[str], datetime | None]:
    """The latest picks' cards in the order of the day, the refs of those shown large at the
    top, and since when picks are new to the person. Those shown large are none, or the spotlight and up to four more of the person's own that are still to be
    rated or fetched, those that *fit* them best. A *visit* puts another of the best at the top;
    anything else reads the visit's. The top one comes first, then those made since the visit
    before, then the rest by the day's draw; one rated down stays last."""
    keys = [
        visits.title_key(row.get("media_type"), row.get("tmdb_id"), str(card["pick_ref"]))
        for row, card in pairs
    ]
    free = [
        i for i, (_row, card) in enumerate(pairs) if _untouched(card) and _can_fetch(card, view)
    ]
    if visit:

        def best(since: datetime | None) -> list[str]:
            # The best fits, of those the newer batches first, and in a batch the order made in.
            ordered = sorted(
                free, key=lambda i: str(pairs[i][0].get("created_at") or "")[:10], reverse=True
            )
            ordered.sort(key=lambda i: -fit(pairs[i][0], since))
            return [keys[i] for i in ordered[:_TOP_PICKS]]

        going = visits.start_visit(conn, username, now_utc(), best)
    elif seen:
        going = visits.continue_visit(conn, username, now_utc())
    else:
        going = visits.read_visit(conn, username)
    spotlight = going.spotlight if going.spotlight in keys else None
    today = date.today()

    def place(i: int) -> tuple[bool, bool, bool, str]:
        row, card = pairs[i]
        level = card["level"]
        return (
            keys[i] != spotlight,
            isinstance(level, int) and level < 0,
            not card.get("new"),
            visits.day_place(username, today, keys[i]),
        )

    for row, card in pairs:
        if visits.is_new(row.get("created_at"), going.since):
            card["new"] = True
    order = sorted(range(len(pairs)), key=place)
    tops: list[str] = []
    if spotlight is not None:
        top = keys.index(spotlight)
        pairs[top][1]["spotlight"] = True
        # The person's own that fit them best after it, in the page's order, while there is
        # something to do with them.
        mine = [i for i in order if i != top and i in free]
        fits_best = set(
            sorted(mine, key=lambda i: -fit(pairs[i][0], going.since))[: _TOP_PICKS - 1]
        )
        chosen = [top] + [i for i in mine if i in fits_best]
        for i in chosen:
            row, card = pairs[i]
            backdrop = catalog.tmdb_image_url(row.get("backdrop_url"), "w1280")
            card.update(backdrop_url=backdrop, trailer_key=row.get("trailer_key"))
            tops.append(str(card["pick_ref"]))
    return [pairs[i][1] for i in order], tops, going.since


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _unseen(
    batches: list[dict[str, object]], start: int, chosen: int
) -> tuple[list[dict[str, object]], str | None]:
    """The picks of batch *chosen* that a row starting at batch *start* does not show yet,
    and the id of the next older batch that adds a title, or None when none does. Batches
    are named by their place in *batches*, newest first."""
    seen = catalog.SeenTitles()
    items: list[dict[str, object]] = []
    for place in range(min(start, chosen), len(batches)):
        picks: list[dict[str, object]] = batches[place]["items"]  # type: ignore[assignment]
        fresh = [pick for pick in picks if _add_pick(seen, pick)]
        if place == chosen:
            items = fresh
        elif place > chosen and fresh:
            return items, str(batches[place]["id"])
    return items, None


def _every_pick(batches: list[dict[str, object]]) -> list[list[dict[str, object]]]:
    """The picks of each batch, newest first, less the titles a newer batch holds."""
    seen = catalog.SeenTitles()
    every: list[list[dict[str, object]]] = []
    for b in batches:
        picks: list[dict[str, object]] = b["items"]  # type: ignore[assignment]
        every.append([pick for pick in picks if _add_pick(seen, pick)])
    return every


def _rank_key(row: dict[str, object]) -> tuple[str, object]:
    """A pick's title, as one whose copies in two batches share a rank."""
    tmdb_id = row.get("tmdb_id")
    kind = "movie" if row.get("media_type") == "movie" else "tv"
    if isinstance(tmdb_id, int) and tmdb_id > 0:
        return kind, tmdb_id
    return kind, catalog.normalise_title(str(row.get("title") or ""))


def _add_pick(seen: catalog.SeenTitles, pick: dict[str, object]) -> bool:
    tmdb_id, year = pick.get("tmdb_id"), pick.get("year")
    return seen.add(
        "movie" if pick.get("media_type") == "movie" else "tv",
        tmdb_id if isinstance(tmdb_id, int) and tmdb_id > 0 else None,
        str(pick.get("title") or ""),
        year if isinstance(year, int) else None,
    )


@router.get("/api/watch/recommended")
def api_watch_recommended(
    request: Request,
    batch: str | None = None,
    start: str | None = None,
    visit: bool = False,
    flat: bool = False,
    username: str = Depends(get_current_user),
    seen: Annotated[bool, Query(include_in_schema=False)] = True,
) -> JSONResponse:
    """The person's own picks of one batch (the latest unless *batch* names another), the
    list of batches, and whether they may have their picks made again. No title comes twice: *start* names
    the batch the row began with, and what the batches from it to this one hold is left
    out. No title without a poster, or that they rated a strong no or marked watched, is among them, and one rated down
    comes last in its batch. ``next_batch`` is the older batch to go on with, or None when the picks are
    finished. ``few_ratings`` says whether they have rated fewer than five titles.

    The latest picks come in the order of the day, those made since their visit before
    marked ``new``; ``spotlight`` is the ref of the one shown large, first of them, and
    ``top_picks`` the refs of the up to five that fit the person best, shown large in turn, it
    first. Each item's ``fit`` is its place among the items by how well it fits them, 1 the
    best. *visit*:
    the person has come to their picks, so another is put there. *seen* False: a reader that
    shows no New marks, so what it reads stays new for the next visit. *flat*: every batch's picks
    at once, from the latest, in one list of the newest hundred titles, each once. An answer of
    the latest picks says in ``total`` how many that list holds."""
    conn = get_db()
    enabled = get_bool_setting(conn, "suggestions_enabled", default=True)
    payload: dict[str, object] = {"enabled": enabled, "batch": None, "batches": [], "items": []}
    payload["next_batch"] = None
    payload["spotlight"] = None
    payload["top_picks"] = []
    payload["my_refresh"] = my_refresh(conn, username, request.app.state.config.secret_key)
    # The row says so from its first paint while their taste portrait is made again.
    payload["taste_updating"] = updating_by(conn, username, now_utc()) is not None
    if not enabled:
        return respond_ok(payload)

    own = person_marks(conn, username)
    payload["few_ratings"] = len(own.levels) < _FEW_RATINGS
    batches = recommendations(conn, username, own)
    places = {b["id"]: place for place, b in enumerate(batches)}
    if any(b is not None and b not in places for b in (batch, start)):
        return respond_err("not_found", status=404)
    payload["batches"] = [{"id": b["id"]} for b in batches if b["items"]]
    # A batch with every title rated a strong no or marked watched gives way to the next older one.
    chosen = next(
        (
            p
            for p in range(places[batch] if batch is not None else 0, len(batches))
            if batches[p]["items"]
        ),
        None,
    )
    if chosen is None:
        return respond_ok(payload)

    latest = next(p for p, b in enumerate(batches) if b["items"])
    # Ranks are of every pick, so that a pick has one rank in its row and in the list of all.
    everything = [row for part in _every_pick(batches)[latest:] for row in part]
    if flat:
        chosen, start = latest, None
        parts = _every_pick(batches)[latest:]
    else:
        rows, payload["next_batch"] = _unseen(
            batches, places[start] if start is not None else chosen, chosen
        )
        parts = [rows]
    view = catalog.download_view()
    libraries = lib.scanned_library_ids(conn)
    client = TmdbClient.from_db(conn, request.app.state.config.secret_key)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    payload["batch"] = batches[chosen]["id"]
    held = held_fields(conn, username, libraries)
    marks = card_marks(own, client)

    def pairs_of(
        rows: list[dict[str, object]], *, pool: bool
    ) -> list[tuple[dict[str, object], dict[str, object]]]:
        _attach_states(conn, rows, view, username)
        pairs = [(row, _card(row, index, view, held, marks)) for row in rows]
        pairs = [(row, card) for row, card in pairs if card["poster_url"]]
        if pool:
            # The person's pool of picks, and the list of every pick, leave out what the library
            # has come to hold, except a title still marked as fetched, so its badge says it is ready.
            pairs = [
                (row, card)
                for row, card in pairs
                if not (card["in_library"] and not card["download_state"])
            ]
        return pairs

    def every_listed(
        every: list[list[dict[str, object]]],
    ) -> list[list[tuple[dict[str, object], dict[str, object]]]]:
        """The pairs of the list of every pick, as far as the batch that fills it."""
        listed: list[list[tuple[dict[str, object], dict[str, object]]]] = []
        for rows in every:
            listed.append(pairs_of(rows, pool=True))
            if sum(map(len, listed)) >= _EVERY_PICK_MOST:
                break
        return listed

    parted = every_listed(parts) if flat else [pairs_of(r, pool=chosen == latest) for r in parts]
    newest = chosen == latest and (start is None or places[start] == chosen)
    if newest:
        # As many as the list of every pick holds.
        listed = parted if flat else every_listed(_every_pick(batches)[latest:])
        payload["total"] = min(sum(map(len, listed)), _EVERY_PICK_MOST)
    items = [card for pairs in parted for _row, card in pairs]
    scored(conn, items)
    median = scored_median(everything)
    rated = rated_titles(conn, username)

    def fit(row: dict[str, object], since: datetime | None) -> float:
        new = visits.is_new(row.get("created_at"), since)
        return effective_fit(row, new=new, median=median, rated=rated)

    if newest:
        fresh, tops, since = _freshen(
            conn, username, parted[0], view, visit=visit, seen=seen, fit=fit
        )
        payload["spotlight"] = tops[0] if tops else None
        payload["top_picks"] = tops
        items = fresh + items[len(fresh) :]
    else:
        since = visits.read_visit(conn, username).since
    if flat:
        items = items[:_EVERY_PICK_MOST]
    # Each card's place among every pick by how well it fits, 1 the best; the score itself is
    # never sent.
    ranks: dict[tuple[str, object], int] = {}
    for place, row in enumerate(sorted(everything, key=lambda r: -fit(r, since)), start=1):
        ranks.setdefault(_rank_key(row), place)
    row_of = {id(card): row for pairs in parted for row, card in pairs}
    for card in items:
        card["fit"] = ranks.get(_rank_key(row_of[id(card)]), len(everything) + 1)
    payload["items"] = items
    return respond_ok(payload)
