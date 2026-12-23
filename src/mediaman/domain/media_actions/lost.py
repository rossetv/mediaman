"""A person asks again for what the library holds whose file is gone from its disk."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection

from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine.api import Engine, EngineError, EpisodeRef, Title
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.requests import AddResult
from mediaman.shared.time import now_utc
from mediaman.web.repository.season_requests import record_season, season_refusals, show_ids

logger = logging.getLogger(__name__)

_THERE_AGAIN = "Its file is there again, so nothing was fetched."
_WHY = {
    "away": "The disk it’s on isn’t connected, so nothing was changed.",
    "silent": "Its disk can’t be read just now, so nothing was changed. Try again in a minute.",
    "busy": "Something of it is being put in place or deleted, so nothing was changed."
    " Try again once that’s done.",
}


def get_again(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title,
    *,
    name: str,
    season: int | None,
    episodes: Collection[int],
    user: str,
    secret_key: str,
    client_ip: str | None,
) -> AddResult:
    """Let go of the film's file, or of those of *episodes* of *season*, where they are truly
    gone, and fetch those alone as any ask of *user*'s. Anything else changes nothing."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.live import lost

    if (over := media_requests.check_limits(user, client_ip)) is not None:
        return over
    refs: frozenset[EpisodeRef] = frozenset()
    if season is not None:
        if refused := _season_refusal(conn, title, season, user):
            return refused
        refs = frozenset(EpisodeRef(season, n) for n in episodes)
    gone = lost.let_go(conn, title.key, refs)
    if gone is lost.Kept.THERE:
        return AddResult("already_there", _THERE_AGAIN, ok=True, extra={"back": True})
    if gone is lost.Kept.ASKED:
        return AddResult("already_requested", f"'{name}' was asked for already", ok=True)
    if isinstance(gone, lost.Kept):
        return AddResult("refused", _WHY[gone], status=409, extra={"unchanged": True})
    forget_built()
    if title.key.kind == "movie":
        return media_requests.add_title(
            conn, kind="movie", tmdb_id=title.key.tmdb_id, seasons=None, user=user, via="web",
            title=name, secret_key=secret_key, limited=False,
        )  # fmt: skip
    assert season is not None  # a show is asked for by its episodes
    return _get_episodes(conn, engine, title, name, season, frozenset(e for e in gone if e), user)


def _season_refusal(
    conn: sqlite3.Connection, title: Title, season: int, user: str
) -> AddResult | None:
    """Why the season may not be asked for by this person, as anywhere else; None when it may."""
    show = show_ids(conn, title.key.tmdb_id, title.tvdb_id, title)
    refused = season_refusals(conn, show, {season}).get(season)
    if refused == "leaving":
        text, status = f"Season {season} is about to be deleted: keep it first.", 409
    elif refused == "removed" and get_user_role(conn, user) != "admin":
        text = f"Season {season} was deleted by an admin, so only an admin can bring it back."
        status = 403
    else:
        return None
    return AddResult("refused", text, status=status, reason=refused)


def _get_episodes(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title,
    name: str,
    season: int,
    episodes: frozenset[EpisodeRef],
    user: str,
) -> AddResult:
    key = title.key
    is_admin = get_user_role(conn, user) == "admin"
    show = show_ids(conn, key.tmdb_id, title.tvdb_id, title)
    state = engine.states([key]).get(key)
    was_wanted = any(s.number == season and s.wanted for s in state.seasons) if state else False
    try:
        engine.set_episodes_wanted(key, episodes, True, copies=is_admin)
    except EngineError as exc:
        logger.warning("Lost episodes of %s could not be asked for", key, exc_info=True)
        return AddResult("refused", str(exc), status=503, reason="unanswered")
    try:
        record_season(
            conn, show, title=name, number=season, actor=user, email=get_user_email(conn, user),
            added=True, was_removed=season in season_refusals(conn, show, {season}),
        )  # fmt: skip
    except sqlite3.Error:
        logger.exception("Season %s of %s could not be recorded", season, key)
    requested.record_ask(
        conn, user, "tv", key.tmdb_id, now_utc(), started=not was_wanted,
        seasons=frozenset({season}), asked_for=frozenset({season}),
    )  # fmt: skip
    forget_built()
    return AddResult("added", f"Asked for '{name}' again", ok=True)
