"""Steer a person's paired TVs: list them, start a title, pause, resume, stop, skip.

The web's remote and Claude both come through here. What starts or goes on is the one machinery of
the TV routes, resume writes included, so a TV picked up after a restart goes on as it does for a
phone, whoever started the play. The machinery lives with the routes, whose tests hold it fixed, so
it is read from there when called, not when this module loads.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from pydantic import ValidationError

from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexError,
    PlexItemNotFound,
    PlexWatch,
)
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import security_event
from mediaman.web.repository import tv as repo
from mediaman.web.repository.watch_progress import WatchProgress, show_progress

if TYPE_CHECKING:
    import sqlite3

    from fastapi import Request
    from starlette.responses import Response

    from mediaman.config import Config


class TvError(Exception):
    """A refusal to steer a TV: what the web answers, as a code, a status and what it adds."""

    def __init__(
        self,
        code: str,
        status: int,
        extra: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = dict(extra or {})
        self.headers = dict(headers or {})


class NotYours(TvError):
    """The TV is not paired with the person, or is none at all."""


class Gone(TvError):
    """The TV was the person's, and has since been unpaired from them or removed."""


class InUse(TvError):
    """Someone else plays on the TV, and ending that was not confirmed."""


class NotInLibrary(TvError):
    """The title is not one Plex has, or is not in a library mediaman scans."""


class RateLimited(TvError):
    """Too many commands or starts, for now."""


@dataclass(frozen=True)
class Sent:
    """What a command did: the id of the command the TV is to take, None where nothing was sent,
    and the TV as it shows now."""

    id: int | None
    tv: dict[str, Any]


class _Unset:
    pass


#: ``value`` of a ``subtitles`` command that gives no subtitle at all, which is not ``None``: that
#: clears the TV's own choice.
UNSET: Any = _Unset()


def _routes() -> ModuleType:
    from mediaman.web.routes import tv

    return tv


def _origin(config: Config) -> Request:
    """What the Plex helpers of the routes read off a request: the app's config."""
    return cast(
        "Request", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=config)))
    )


def _body_of(answer: Response) -> dict[str, Any]:
    import json

    try:
        body = json.loads(bytes(answer.body))
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _error_of(answer: Response, kind: type[TvError] | None = None) -> TvError:
    """The refusal an answer of the routes is."""
    body = _body_of(answer)
    code = str(body.pop("error", "invalid"))
    body.pop("ok", None)
    headers = {k: v for k, v in answer.headers.items() if k.lower() == "retry-after"}
    if kind is None:
        kind = {404: NotInLibrary, 410: Gone, 429: RateLimited}.get(answer.status_code, TvError)
    return kind(code, answer.status_code, body, headers)


def _limited(limiter: RateLimiter, username: str) -> None:
    answer = _routes()._limited(limiter, username)
    if answer is not None:
        raise _error_of(answer, RateLimited)


def _own(username: str, tv_id: int) -> repo.Tv:
    held = _routes()._own(username, tv_id)
    if isinstance(held, repo.Tv):
        return held
    raise _error_of(held, NotYours if held.status_code == 404 else Gone)


def list_tvs(
    conn: sqlite3.Connection, username: str, *, near: bool = False
) -> list[dict[str, Any]]:
    """The person's paired TVs, each with what plays on it. *near* says their phone is by the TV."""
    routes = _routes()
    _limited(routes._READ_LIMITER, username)
    players = routes.get_players()
    theirs = [routes._as(held, username) for held in repo.owned(conn, username)]
    if near:
        for held in theirs:
            players.phone_seen(held.token_hash or "")
    shown = [routes._shown(held) for held in theirs]
    routes._carry_out(players)
    return shown


def _first_and_next(plex: PlexWatch, conn: sqlite3.Connection, username: str, show_key: str) -> str:
    """What the person watches next of a show: where they left off, the episode after the last
    they saw, or the first."""
    seen: list[WatchProgress] = list(show_progress(conn, username, show_key).values())
    if seen:
        last = max(seen, key=lambda progress: progress.updated_at or "")
        if not last.watched:
            return last.rating_key
        following = plex.next_episode(last.rating_key)
        if following is not None:
            return following.rating_key
    for season in plex.get_show(show_key).seasons:
        episodes = plex.get_season_episodes(season.rating_key)
        if episodes:
            return episodes[0].rating_key
    raise PlexItemNotFound("Item not found in Plex")


def _episode_of(plex: PlexWatch, show_key: str, season: int, episode: int) -> PlexEpisode:
    for found in plex.get_show(show_key).seasons:
        if found.index == season:
            for candidate in plex.get_season_episodes(found.rating_key):
                if candidate.index == episode:
                    return candidate
    raise PlexItemNotFound("Item not found in Plex")


def _title_key(
    conn: sqlite3.Connection,
    config: Config,
    username: str,
    plex_ref: str,
    season: int | None,
    episode: int | None,
    next_up: bool,
) -> str:
    """The rating key of what to play: *plex_ref* as it is, or, of a show, the episode asked for
    or the one up next."""
    if season is None and episode is None and not next_up:
        return plex_ref
    routes = _routes()
    try:
        plex = routes.open_plex(_origin(config), conn, timeout=routes.ITEM_TIMEOUT)
        if next_up:
            return _first_and_next(plex, conn, username, plex_ref)
        return _episode_of(plex, plex_ref, season or 1, episode or 1).rating_key
    except PlexError as exc:
        raise _error_of(routes.plex_failure(exc)) from exc


def play(
    conn: sqlite3.Connection,
    config: Config,
    username: str,
    tv_id: int,
    plex_ref: str,
    *,
    confirm: bool,
    client_ip: str | None,
    origin: str | None,
    season: int | None = None,
    episode: int | None = None,
    next_up: bool = False,
    quality: str | None = None,
    subtitle: str | None = None,
    autoplay: bool = True,
    position_s: float | None = None,
    asked_s: float = 0,
    over: str | None = None,
    after: str | None = None,
    asked_by: str | None = None,
) -> dict[str, Any]:
    """Start a title on the person's TV, as their stream; the TV as it shows now.

    *plex_ref* is a rating key: of a film or an episode, it plays; of a show, with *season* and
    *episode*, or *next_up*, the episode that names. Without *confirm*, what someone else plays on
    the TV is left on. *asked_by* is the session that asks, where one does, and nothing starts once
    it has ended. *origin* is where the person asks from, which History notes of a play it ended.
    """
    routes = _routes()
    _limited(routes._COMMAND_LIMITER, username)
    held = _own(username, tv_id)
    routes.get_players().phone_seen(held.token_hash or "")
    theirs = routes._others_play(held, username)
    if theirs is not None and not confirm:
        raise InUse("in_use", 409, {"playing": True, **theirs})
    rating_key = _title_key(conn, config, username, plex_ref, season, episode, next_up)
    choice = routes.Choice(
        quality=quality or routes._kept_quality(held, username),
        subtitle=subtitle,
        autoplay=autoplay,
    )
    done = routes._start_on(
        _origin(config),
        held,
        rating_key,
        choice,
        start_s=routes._not_behind_saved(held, username, rating_key, position_s),
        asked_s=asked_s,
        over=over,
        after=after,
        asked_by=asked_by,
        asker=username,
        # An Undo puts back what was on: nobody is asked again whom they watch it with.
        asks=over is None and after is None,
    )
    if not isinstance(done, int):
        raise _error_of(done)
    if theirs is not None:
        detail = {"device": held.name, "user": theirs["by"]}
        if origin is not None:
            detail["origin"] = origin
        security_event(
            conn,
            event="tv.play_replaced",
            actor=username,
            ip=client_ip or "",
            detail=detail,
        )
    shown: dict[str, Any] = routes._shown(held)
    return shown


def command(
    conn: sqlite3.Connection,
    config: Config,
    username: str,
    tv_id: int,
    kind: str,
    *,
    value: Any = None,
    client_ip: str | None = None,
    play_id: str | None = None,
    audio: str | None = None,
    asked_by: str | None = None,
) -> Sent:
    """Steer what plays on the person's TV: ``play`` goes on from a pause, ``pause``, ``stop``,
    ``next`` and ``again`` and ``cancel``; ``seek``, ``volume``, ``mute``, ``quality``,
    ``subtitles`` and ``loud`` carry *value*, which ``subtitles`` takes as a subtitle id, ``off``,
    or None for the person's usual (``UNSET`` for none given, which is refused).

    *play_id* names the play it is for, where it must still be that one.
    """
    del client_ip  # Steering is not audited, only the replacement of another's play is.
    routes = _routes()
    _limited(routes._COMMAND_LIMITER, username)
    held = _own(username, tv_id)
    routes.get_players().phone_seen(held.token_hash or "")
    fields: dict[str, Any] = {"kind": kind, "play_id": play_id, "audio": audio}
    given = {
        "seek": "position_s",
        "volume": "level",
        "mute": "muted",
        "quality": "quality",
        "subtitles": "subtitle",
        "loud": "reduce_loud",
    }.get(kind)
    if given is not None and not isinstance(value, _Unset):
        fields[given] = value
    try:
        body = routes._Command.model_validate(fields)
    except ValidationError as exc:
        raise TvError("invalid", 422) from exc
    done = routes._run(_origin(config), held, body, asked_by, username)
    if isinstance(done, int):
        return Sent(done, routes._shown(held))
    if done.status_code != 200:
        raise _error_of(done)
    # A change that leaves nothing to start, as one already as asked.
    return Sent(_body_of(done).get("id"), routes._shown(held))
