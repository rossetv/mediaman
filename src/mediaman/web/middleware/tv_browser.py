"""Send a TV's browser that opens the site's front door to /tv, the page made for a remote."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from mediaman.web.middleware._asgi import AnswerFirstMiddleware

# What the browsers of Samsung, LG, Sony, Hisense and HbbTV sets put in their user agents.
_TV_MARKS = (
    "SMART-TV",
    "SmartTV",
    "Web0S",
    "webOS",
    "NetCast",
    "HbbTV",
    "BRAVIA",
    "VIDAA",
    "InettvBrowser",
    "SonyDTV",
    "NETTV",
    "Viera",
    "Android TV",
    "; AFT",  # Fire TV model names, e.g. "; AFTMM Build"
)

# Only the doors: an address opened on purpose, such as a title's player or an emailed link, stays.
_DOORS = frozenset({"/", "/login", "/watch"})


def is_tv_browser(user_agent: str) -> bool:
    """Whether *user_agent* is a TV's own browser."""
    if any(mark in user_agent for mark in _TV_MARKS):
        return True
    # Tizen also runs Samsung phones and watches, which say "Mobile"; a TV does not.
    if "Tizen" in user_agent and "Mobile" not in user_agent:
        return True
    # Hisense also makes Android phones; its sets name themselves a TV, its phones say "Mobile".
    lowered = user_agent.lower()
    return "hisense" in lowered and (
        "mobile" not in lowered or " tv" in lowered or "tv;" in lowered
    )


class TvBrowserMiddleware(AnswerFirstMiddleware):
    """Redirect a TV's browser from the site's front door to /tv."""

    async def answer(self, request: Request) -> Response | None:
        if request.method not in ("GET", "HEAD") or request.url.path not in _DOORS:
            return None
        if not is_tv_browser(request.headers.get("user-agent", "")):
            return None
        return RedirectResponse("/tv", status_code=302)
