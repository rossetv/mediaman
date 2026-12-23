"""The made-up reads Settings, Downloading's views are put in, answered to the browser in place of
the app: a fault of NZBGet or of an indexer is outside what the stand-in app can be.

``stand_in(page, scene)`` routes the page's read and writes to *scene*; every name and host is
made up.
"""

from __future__ import annotations

import copy
import html
import json
import re
from collections.abc import Callable
from typing import Any

NOW = "2026-12-12T13:12:00+00:00"
TODAY = "2026-12-12"
LONG = (
    "The Extraordinarily Long Winded Indexer of the Northern Isles and Surrounding Waters,"
    " Members Only"
)


def _indexer(indexer_id: int, name: str, url: str, **more: Any) -> dict[str, Any]:
    return {
        "id": indexer_id,
        "name": name,
        "base_url": url,
        "api_path": "/api",
        "categories": [],
        "priority": 25,
        "rss_enabled": True,
        "search_enabled": True,
        "enabled": True,
        "daily_query_limit": None,
        "daily_grab_limit": None,
        "has_key": True,
        "expires_on": "2027-06-14",
        "expires_in": 184,
        "state": "ok",
        "worked": True,
        "used": {"searches": 57, "downloads": 3},
        "searched_at": "2026-12-12T13:04:00+00:00",
        "read_at": "2026-12-12T12:58:00+00:00",
        "since": None,
        "until": None,
        **more,
    }


def _library(kind: str, folder: str | None, category: str, state: str = "ok") -> dict[str, Any]:
    dest = None if folder is None else f"{folder}/.mediaman-incoming/{category}"
    return {
        "kind": kind,
        "folder": folder,
        "more": 0,
        "category": category,
        "own": False,
        "dest_dir": dest,
        "state": state,
    }


def _problem(code: str, about: str, level: str = "stop", **more: Any) -> dict[str, Any]:
    at = {"nzbget": "get", "indexer": "find"}.get(about, "file")
    return {
        "code": code,
        "level": level,
        "at": at,
        "about": about,
        "id": None,
        "name": None,
        "kinds": [],
        "worked": True,
        "since": None,
        "until": None,
        "what": None,
        "path": None,
        "days": None,
        "text": "",
        **more,
    }


def _usual() -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "on",
        "state": "ready",
        "now": NOW,
        "today": TODAY,
        "email": True,
        "problems": [],
        "indexers": [
            _indexer(
                1,
                "Example Indexer",
                "https://indexer.example",
                priority=10,
                daily_query_limit=1000,
                daily_grab_limit=100,
                used={"searches": 412, "downloads": 12},
                expires_on="2027-11-03",
                expires_in=326,
            ),
            _indexer(2, "Northwind NZB", "https://nzb.example.org"),
            _indexer(
                3,
                "Lantern Index",
                "https://lantern.example.net",
                priority=40,
                daily_query_limit=200,
                used={"searches": 38, "downloads": 0},
            ),
        ],
        "nzbget": {
            "id": 1,
            "url": "http://nzbget.example:6789",
            "username": "mediaman",
            "enabled": True,
            "has_password": True,
            "priority_user": 50,
            "priority_auto": 0,
            "category_movie": "",
            "category_tv": "",
            "category_anime": "",
            "state": "ok",
            "worked": True,
            "answered_at": NOW,
            "history_days": 30,
            "under_way": 0,
            "can_add_categories": True,
        },
        "second": None,
        "libraries": [
            _library("movie", "/media/films", "mm-movies"),
            _library("tv", "/media/tv", "mm-tv"),
            _library("anime", "/media/anime", "mm-anime"),
        ],
        "held": [],
        "run": None,
        "last_run": None,
        "suggest": None,
    }


def _expiring(body: dict[str, Any]) -> None:
    body["indexers"][0].update(expires_on="2027-01-03", expires_in=22, state="indexer_expiring")
    body["problems"] = [
        _problem("indexer_expiring", "indexer", "warn", id=1, name="Example Indexer", days=22),
    ]


def _second(body: dict[str, Any]) -> None:
    body["second"] = {"id": 2, "url": "http://old-nzbget.example:6789"}


def _login(body: dict[str, Any]) -> None:
    body["nzbget"]["state"] = "nzbget_login"
    body["problems"] = [_problem("nzbget_login", "nzbget", what="wrong")]


def _first(body: dict[str, Any]) -> None:
    body.update(indexers=[], nzbget=None, state="setup")


def _nocat(body: dict[str, Any]) -> None:
    body["libraries"][1]["state"] = "category_missing"
    body["problems"] = [_problem("category_missing", "library", "warn", kinds=["tv"])]


def _renames(body: dict[str, Any]) -> None:
    body["nzbget"].update(state="nzbget_renames", can_stop_renaming=True)
    body["problems"] = [_problem("nzbget_renames", "nzbget", "warn")]


def _unseen(body: dict[str, Any]) -> None:
    body["libraries"][0]["state"] = "folder_unseen"
    body["problems"] = [
        _problem("folder_unseen", "folder", "warn", kinds=["movie"], path="/downloads"),
    ]


def _long(body: dict[str, Any]) -> None:
    body["indexers"][0].update(
        name=LONG,
        base_url="https://a-very-long-host-name-for-an-indexer.members.northern-isles.example.org",
    )
    body["nzbget"]["url"] = "http://nzbget-on-the-old-server-in-the-hall-cupboard.example.org:6789"
    body["libraries"][0] = _library(
        "movie",
        "/media/volume-one/shared/household/films-and-documentaries/everything",
        "mm-movies",
    )


def _twelve(body: dict[str, Any]) -> None:
    body["indexers"] = [
        _indexer(n, f"Indexer {n}", f"https://indexer-{n}.example") for n in range(1, 13)
    ]
    body["indexers"][10]["state"] = "indexer_key"
    body["indexers"][11]["state"] = "indexer_down"
    body["problems"] = [
        _problem("indexer_key", "indexer", "warn", id=11, name="Indexer 11"),
        _problem("indexer_down", "indexer", "wait", id=12, name="Indexer 12"),
    ]


def _news(body: dict[str, Any]) -> None:
    body["nzbget"]["state"] = "nzbget_news_server"
    body["problems"] = [_problem("nzbget_news_server", "nzbget")]


def _refused(body: dict[str, Any]) -> None:
    body["nzbget"]["state"] = "nzbget_address"
    body["indexers"] = body["indexers"][:1]
    body["indexers"][0]["state"] = "indexer_address"
    body["problems"] = [
        _problem("nzbget_address", "nzbget", what="refused"),
        _problem("indexer_address", "indexer", id=1, name="Example Indexer", what="refused"),
    ]


SCENES: dict[str, Callable[[dict[str, Any]], None]] = {
    "news": _news,
    "refused": _refused,
    "usual": lambda body: None,
    "expiring": _expiring,
    "second": _second,
    "login": _login,
    "first": _first,
    "nocat": _nocat,
    "renames": _renames,
    "unseen": _unseen,
    "long": _long,
    "twelve": _twelve,
}


def read(scene: str) -> dict[str, Any]:
    body = _usual()
    SCENES[scene](body)
    return copy.deepcopy(body)


def send_with_pane(page: Any, known: dict[str, Any] | None) -> None:
    """Have Settings' pane come with *known* as what it holds of downloading, or with nothing, in
    place of what the app holds."""
    sent = "" if known is None else f" data-known='{html.escape(json.dumps(known))}'"

    def pane(route: Any) -> None:
        response = route.fetch()
        body = re.sub(r" data-known='[^']*'", lambda _: sent, response.text())
        route.fulfill(response=response, body=body)

    page.route("**/settings?pane=1*", pane)


def stand_in(page: Any, scene: str, refuse: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """Answer the page's reads with *scene*, and every write with success, or with *refuse* as a
    422's detail. Returns the writes made, as (method, path) pairs, filled as they come."""
    body = read(scene)
    writes: list[tuple[str, str]] = []

    def answer(route: Any) -> None:
        request = route.request
        path = request.url.split("/api/engine/", 1)[1].split("?")[0]
        if request.method == "GET":
            got: Any = body if path == "downloading" else {"ok": True, "mappings": []}
            route.fulfill(json=got)
            return
        writes.append((request.method, path))
        if refuse is not None and path != "downloading/check":
            route.fulfill(status=422, body=json.dumps({"detail": [refuse]}))
        elif path == "downloading/check":
            route.fulfill(json=body)
        else:
            route.fulfill(json={"ok": True})

    for pattern in ("downloading", "downloading/**", "indexers**", "clients**", "path-mappings**"):
        page.route(f"**/api/engine/{pattern}", answer)
    send_with_pane(page, None)
    return writes
