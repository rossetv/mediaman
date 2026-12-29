"""The pane of what is left to set up."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane

router = APIRouter()


@router.get("/pane/setup", response_class=HTMLResponse)
def setup_pane(request: Request) -> Response:
    return render_pane(request, "setup")


def steps_left(state: dict[str, Any]) -> list[str]:
    """The rows of the page that are still to do in *state* (``setup.state.read_state``), by what
    is saved. A service that is saved and fails is no step: the page lists it apart."""
    library, hidden = state["library"], state["hidden"]
    steps = {
        "plex": state["plex"]["state"] != "ok",
        "tmdb": not state["tmdb"],
        "library": library["state"] == "reading"
        or (library["state"] == "ask" and library["open"])
        or (library["state"] in ("plex", "arr") and bool(library["unread"] or library["unfound"]))
        or (library["state"] == "plex" and not library["held"]),
    }
    if state["mode"] != "off":
        gaps = state["progress"]["missing"]
        steps["nzbget"] = any(g.startswith("client") for g in gaps)
        steps["indexer"] = any(g.startswith("indexer") for g in gaps)
    steps["email"] = not state["email"] and "email" not in hidden
    steps["address"] = not state["address"] and "address" not in hidden
    steps["delete"] = state["delete"]["state"] != "ok" and "delete" not in hidden
    return [name for name, left in steps.items() if left]
