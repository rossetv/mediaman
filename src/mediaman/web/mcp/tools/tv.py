"""Tools for playing on, and steering, the caller's own TVs."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from mcp_types import CallToolResult
from pydantic import Field

from mediaman.domain.tv import control
from mediaman.platform.db import get_db
from mediaman.web.mcp.audit import mcp_play_event
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.outside_text import as_name
from mediaman.web.mcp.registry import ok, plural, refusal, tool
from mediaman.web.mcp.tools import _shared

logger = logging.getLogger(__name__)

_ACTIONS = {"pause": "pause", "resume": "play", "stop": "stop", "next": "next"}

_NOT_ALLOWED_HINT = "ask the person to try again from the TV's remote in mediaman"

_NOT_IN_LIBRARY = (
    "That title is not in the library. Use the `request` tool to ask for it, "
    "then play it once it has arrived."
)

TvId = Annotated[
    int | None, Field(ge=1, description="The TV's tv_id from my_tvs, for two TVs of one name.")
]


def _summary(held: dict[str, Any]) -> dict[str, Any]:
    """What Claude is told of a TV: its id, name and what it shows, and nothing it plays from."""
    play = held.get("play") or {}
    state = play.get("state") if play else None
    return {
        "tv_id": held["id"],
        "name": held["name"],
        "online": bool(held.get("on")),
        "status": state or ("idle" if held.get("on") else "off"),
        "now_playing": play.get("title") if play else None,
    }


def _names(tvs: list[dict[str, Any]]) -> str:
    return ", ".join(f"{as_name(t['name'])} (tv_id {t['id']})" for t in tvs) or "none paired"


def _own(
    name: str | None, tvs: list[dict[str, Any]], tv_id: int | None = None
) -> dict[str, Any] | CallToolResult:
    """The caller's TV that *tv_id*, or else *name*, means, or the refusal that says which there are.

    A tv_id is exact. A name matches exactly, ignoring case; a part of a name only suggests the
    TVs it could mean, as nothing should start on a guess. Only the caller's own TVs are looked
    at, so nothing tells of a TV that is someone else's.
    """
    if tv_id is not None:
        found = [t for t in tvs if t["id"] == tv_id]
        if found:
            return found[0]
    asked = (name or "").strip().casefold()
    if tv_id is None and not asked and len(tvs) == 1:
        return tvs[0]
    if tv_id is None and asked:
        exact = [t for t in tvs if str(t["name"]).casefold() == asked]
        if len(exact) == 1:
            return exact[0]
        if exact:
            return refusal(
                f"Which one? {len(exact)} TVs are called '{name}': {_names(exact)}. "
                "Call again with that TV's tv_id.",
                names=True,
            )
        if near := [t for t in tvs if asked in str(t["name"]).casefold()]:
            return refusal(
                f"No TV is called '{name}'. Did you mean {_names(near)}? "
                "Ask the user, then call again with that TV's exact name or tv_id.",
                names=True,
            )
    if not tvs:
        return refusal("You have no TVs paired. Pair one in mediaman first.")
    if tv_id is None and not asked:
        return refusal(f"Which TV? Give its name or tv_id. Your TVs: {_names(tvs)}.", names=True)
    return refusal(f"No such TV. Your TVs: {_names(tvs)}.", names=True)


def _library_row(conn: Any, item_key: str) -> Any:
    return conn.execute(
        "SELECT id, title, show_title, media_type, show_rating_key FROM media_items"
        " WHERE id = ? OR show_rating_key = ? ORDER BY id = ? DESC LIMIT 1",
        (item_key, item_key, item_key),
    ).fetchone()


def _failed(exc: control.TvError) -> CallToolResult:
    if isinstance(exc, control.NotYours | control.Gone):
        return refusal("That TV is no longer paired with you. Call my_tvs for your TVs.")
    if isinstance(exc, control.InUse):
        return refusal("Someone else is playing on that TV, so nothing was started.")
    if isinstance(exc, control.NotInLibrary):
        return refusal(_NOT_IN_LIBRARY)
    if isinstance(exc, control.RateLimited):
        return refusal("Too many TV commands just now. Wait a moment and try again.")
    return refusal(f"The TV could not do that ({exc.code}); {_NOT_ALLOWED_HINT}.")


@tool(role="any", twin="GET /api/tvs", read_only=True)
def my_tvs() -> CallToolResult:
    """List my TVs: what they are called and whether they are on or playing.

    Use for "what TVs do I have" or "what's on the TV"."""
    caller = current_caller()
    try:
        tvs = control.list_tvs(get_db(), caller.username)
    except control.TvError as exc:
        return _failed(exc)
    shown = [_summary(t) for t in tvs]
    if not shown:
        return ok("You have no TVs paired.", {"tvs": []})
    return ok(f"{plural(len(shown), 'TV')}: {_names(tvs)}.", {"tvs": shown})


@tool(role="any", twin="POST /api/tvs/{tv_id}/play")
def play_on_tv(
    item_key: str,
    tv: str | None = None,
    tv_id: TvId = None,
    season: int | None = None,
    episode: int | None = None,
) -> CallToolResult:
    """Play a movie, or a show, on one of my TVs, e.g. "play Adventure Time on the Living Room TV".

    tv is the TV's name as my_tvs gives it; a part of a name only gets a "Did you mean" back.
    Give tv_id (from my_tvs) instead when two TVs share a name. item_key is the library item key from the discover or library tools. For a show
    give season and episode for one episode, or neither to carry on from where I am up to. A
    title that is not in the library cannot be played; ask for it first with the `request` tool.
    """
    caller = current_caller()
    conn = get_db()
    try:
        tvs = control.list_tvs(conn, caller.username)
        held = _own(tv, tvs, tv_id)
        if isinstance(held, CallToolResult):
            return held
        row = _library_row(conn, item_key)
        if row is None:
            return refusal(_NOT_IN_LIBRARY)
        movie = row["media_type"] == "movie"
        ref = row["id"] if movie else (row["show_rating_key"] or row["id"])
        if movie and (season is not None or episode is not None):
            return refusal(
                "That is a film, so it has no seasons or episodes. Ask again without them."
            )
        if not movie and (episode is not None and season is None):
            return refusal("Give the season as well as the episode, or neither to carry on.")
        started = control.play(
            conn,
            _shared.config(),
            caller.username,
            held["id"],
            str(ref),
            confirm=False,
            client_ip=None,
            origin="claude",
            season=season,
            episode=episode,
            next_up=not movie and season is None,
        )
    except control.TvError as exc:
        return _failed(exc)
    title = row["show_title"] or row["title"]
    now = started.get("play") or {}
    at_episode = not movie and now.get("season") is not None and now.get("episode") is not None
    try:
        mcp_play_event(
            conn,
            caller,
            title=title,
            device=held["name"],
            episode=f"S{now['season']}E{now['episode']}" if at_episode else None,
        )
        conn.commit()
    except (
        Exception
    ):  # rationale: the TV is already playing; a lost history row must not say it failed
        logger.exception("mcp.play_event_failed tv_id=%s", held["id"])
    data: dict[str, Any] = {"tv_id": held["id"], "tv": held["name"], "title": title}
    named = as_name(title)
    if at_episode:
        shown = {"season": now["season"], "episode": now["episode"], "title": now["episode_title"]}
        data["episode"] = shown
        named += f" S{shown['season']}E{shown['episode']}"
        if shown["title"]:
            named += f" '{as_name(shown['title'])}'"
    return ok(f"Playing {named} on {as_name(held['name'])}.", data)


@tool(role="any", twin="POST /api/tvs/{tv_id}/commands")
def tv_control(
    action: Literal["pause", "resume", "stop", "next"],
    tv: str | None = None,
    tv_id: TvId = None,
) -> CallToolResult:
    """Pause, resume, stop or skip to the next episode on one of my TVs.

    tv is the TV's name as my_tvs gives it; a part of a name only gets a "Did you mean" back.
    Give tv_id (from my_tvs) instead when two TVs share a name."""
    caller = current_caller()
    conn = get_db()
    try:
        held = _own(tv, control.list_tvs(conn, caller.username), tv_id)
        if isinstance(held, CallToolResult):
            return held
        control.command(conn, _shared.config(), caller.username, held["id"], _ACTIONS[action])
    except control.TvError as exc:
        return _failed(exc)
    return ok(
        f"Sent {action} to {as_name(held['name'])}.", {"tv_id": held["id"], "tv": held["name"]}
    )
