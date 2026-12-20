"""Tools for playing on, and steering, the caller's own TVs."""

from __future__ import annotations

import functools
from typing import Any, Literal

from mcp_types import CallToolResult

from mediaman.config import Config, load_config
from mediaman.domain.tv import control
from mediaman.platform.db import get_db
from mediaman.web.mcp.audit import mcp_play_event
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.registry import ok, refusal, tool

_ACTIONS = {"pause": "pause", "resume": "play", "stop": "stop", "next": "next"}

_NOT_ALLOWED_HINT = "ask the person to try again from the TV's remote in mediaman"


@functools.cache
def _config() -> Config:
    return load_config()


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
    return ", ".join(t["name"] for t in tvs) or "none paired"


def _own(name: str | None, tvs: list[dict[str, Any]]) -> dict[str, Any] | CallToolResult:
    """The caller's TV that *name* means, or the refusal that says which names there are.

    An exact name, ignoring case, wins; otherwise a part of exactly one name. Only the caller's
    own TVs are looked at, so nothing tells of a TV that is someone else's.
    """
    asked = (name or "").strip().casefold()
    if not asked and len(tvs) == 1:
        return tvs[0]
    if asked:
        exact = [t for t in tvs if str(t["name"]).casefold() == asked]
        near = exact or [t for t in tvs if asked in str(t["name"]).casefold()]
        if len(near) == 1:
            return near[0]
        if near:
            return refusal(
                f"Which one? {len(near)} TVs match '{name}': {_names(near)}. "
                "Call again with the full name."
            )
    if not tvs:
        return refusal("You have no TVs paired. Pair one in mediaman first.")
    return refusal(f"No such TV. Your TVs: {_names(tvs)}.")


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
        return refusal(
            "That title is not in the library. Use the request tool to ask for it, "
            "then play it once it has arrived."
        )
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
    return ok(f"{len(shown)} TV(s): {_names(tvs)}.", {"tvs": shown})


@tool(role="any", twin="POST /api/tvs/{tv_id}/play")
def play_on_tv(
    tv: str,
    item_key: str,
    season: int | None = None,
    episode: int | None = None,
) -> CallToolResult:
    """Play a movie, or a show, on one of my TVs, e.g. "play Adventure Time on the Living Room TV".

    tv is the TV's name in words ("living room"). item_key is the library item key from the
    discover or library tools. For a show give season and episode for one episode, or neither to
    carry on from where I am up to. A title that is not in the library cannot be played; request
    it first.
    """
    caller = current_caller()
    conn = get_db()
    try:
        tvs = control.list_tvs(conn, caller.username)
        held = _own(tv, tvs)
        if isinstance(held, CallToolResult):
            return held
        row = _library_row(conn, item_key)
        if row is None:
            return refusal(
                "That title is not in the library. Use the request tool to ask for it, "
                "then play it once it has arrived."
            )
        movie = row["media_type"] == "movie"
        ref = row["id"] if movie else (row["show_rating_key"] or row["id"])
        if not movie and (episode is not None and season is None):
            return refusal("Give the season as well as the episode, or neither to carry on.")
        control.play(
            conn,
            _config(),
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
    mcp_play_event(conn, caller, title=title, device=held["name"])
    conn.commit()
    return ok(
        f"Playing {title} on {held['name']}.",
        {"tv_id": held["id"], "tv": held["name"], "title": title},
    )


@tool(role="any", twin="POST /api/tvs/{tv_id}/commands")
def tv_control(tv: str, action: Literal["pause", "resume", "stop", "next"]) -> CallToolResult:
    """Pause, resume, stop or skip to the next episode on one of my TVs.

    tv is the TV's name in words ("living room")."""
    caller = current_caller()
    conn = get_db()
    try:
        held = _own(tv, control.list_tvs(conn, caller.username))
        if isinstance(held, CallToolResult):
            return held
        control.command(conn, _config(), caller.username, held["id"], _ACTIONS[action])
    except control.TvError as exc:
        return _failed(exc)
    return ok(f"Sent {action} to {held['name']}.", {"tv_id": held["id"], "tv": held["name"]})
