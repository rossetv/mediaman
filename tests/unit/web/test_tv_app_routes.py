"""Tests for the TV app's browsing routes: each acts as the person chosen on the TV, through the
viewer route it is the twin of, and gives the TV picture addresses of its own. Plex is faked;
TMDB and OpenAI are not set up, and downloads are off but where a test turns them on."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test
# takes them.
# ruff: noqa: F811

from __future__ import annotations

import contextlib
import threading
from concurrent.futures import Future
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth import tv_viewer
from mediaman.domain.downloads import requested, strip
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import seasons as _seasons
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes import downloads_strip, poster, tv_app
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.users.sessions import router as sessions_router
from mediaman.web.routes.watch import stream_api
from tests.helpers.factories import insert_media_item, insert_scheduled_action
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_device_app import App, _with_thumb, amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401
from tests.unit.web.watch.test_watch_catalog_api import tmdb  # noqa: F401

_ROUTES = [
    ("get", "app/home", None),
    ("get", "app/row/movies", None),
    ("get", "app/asked", None),
    ("get", "app/arrived", None),
    ("get", "app/search?q=glass", None),
    ("post", "app/ask", {"q": "something calm"}),
    ("get", "app/ask/1", None),
    ("get", "app/title/movie-101", None),
    ("get", "app/title/show-300/season/1", None),
    ("get", "app/person/31", None),
    ("post", "app/keep", {"media_item_id": "101", "days": 7}),
    ("post", "app/unkeep", {"media_item_id": "101"}),
    ("post", "app/request", {"media_type": "movie", "tmdb_id": 5, "title": "Dune"}),
]


@pytest.fixture
def app(device_app, app_factory, conn):
    """The device app with the TV app's routes as well."""
    del device_app  # its settings and fake Plex are what is wanted
    return app_factory(
        tv_routes.router,
        tv_routes.images,
        tv_app.router,
        stream_api.router,
        sessions_router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def library(conn):
    """Two films the TV's Plex has, one added of late."""
    now = now_utc()
    insert_media_item(
        conn, id="101", plex_rating_key="101", title="Glasshouse", added_at=now - timedelta(days=2)
    )
    insert_media_item(
        conn,
        id="102",
        plex_rating_key="102",
        title="Brightwater",
        added_at=now - timedelta(days=90),
    )
    conn.commit()


def _call(tv, method, path, body, token=None):
    if method == "get":
        return tv.get(path, token=token)
    return tv.post(path, body, token=token)


def _err(resp):
    return resp.status_code, resp.json()["error"]


def _strings(value):
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def _watched_part(conn, user, key):
    save_progress(
        conn,
        username=user,
        rating_key=key,
        media_item_id=key,
        show_rating_key=None,
        position_s=1200,
        duration_s=6000,
        played_s=1200,
        now=now_utc() - timedelta(minutes=10),
    )


class _Request:
    def __init__(self, app):
        self.app = app


def _held(tv):
    """The TV as the routes see it."""
    return tv_app.repo.find_by_token(tv_app.get_db(), tv_viewer.hash_token(tv.token))


# ── refusals ──


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_every_app_route_refuses_a_token_that_names_no_tv(home, tv, method, path, body):
    for token in ("short", "a" * 43):
        assert _err(_call(tv, method, path, body, token=token)) == (404, "not_found")
    no_header = tv.client.get(f"/api/tv/device/{path}")
    if method == "post":
        no_header = tv.client.post(f"/api/tv/device/{path}", json=body)
    assert _err(no_header) == (404, "not_found")


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_every_app_route_tells_a_tv_with_nobody_chosen_to_ask_who_is_watching(
    tv, amy, method, path, body
):
    tv.pair(amy)
    assert _err(_call(tv, method, path, body)) == (409, "no_viewer")


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_every_app_route_tells_the_tv_its_chosen_person_has_gone(tv, home, amy, method, path, body):
    assert amy.delete(f"/api/tvs/{home}").status_code == 200
    assert _err(_call(tv, method, path, body)) == (409, "viewer_gone")
    # An app route's refusal leaves the TV paired.
    assert tv.poll()["state"] == "ready"


def test_reads_from_one_tv_are_limited(tv, home, monkeypatch):
    monkeypatch.setattr(
        tv_viewer, "READS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    assert tv.get("app/search?q=x").status_code == 200
    resp = tv.get("app/search?q=x")
    assert _err(resp) == (429, "rate_limited")
    assert int(resp.headers["Retry-After"]) > 0


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [r for r in _ROUTES if r[1].split("/")[1] not in ("keep", "unkeep", "request")],
)
def test_every_read_route_is_held_to_the_read_limit(tv, home, monkeypatch, method, path, body):
    monkeypatch.setattr(
        tv_viewer, "READS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    assert _call(tv, method, path, body).status_code != 429
    assert _err(_call(tv, method, path, body)) == (429, "rate_limited")


# ── home and rows ──


def test_home_has_the_chosen_persons_rows_with_the_tvs_own_pictures(
    tv, home, library, conn, monkeypatch
):
    monkeypatch.setattr(PlexWatch, "fetch_image", lambda self, path: (b"jpeg", "image/jpeg"))
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    _watched_part(conn, "amy", "102")
    answer = tv.get("app/home").json()
    rows = {row["id"]: row for row in answer["rows"]}
    (going_on,) = rows["continue"]["items"]
    assert going_on["ref"] == "movie-102"
    assert going_on["rating_key"] == "102"
    assert going_on["progress"] == pytest.approx(0.2)
    assert [c["title"] for c in rows["recent"]["items"]] == ["Glasshouse"]
    assert {c["ref"] for c in rows["movies"]["items"]} == {"movie-101", "movie-102"}
    assert answer["hero"] == going_on
    assert going_on["poster"].startswith(f"/api/tv/device/img/{home}/plex/102?k=")
    assert tv.client.get(going_on["poster"]).status_code == 200


def test_a_title_the_chosen_person_watches_with_another_says_so_on_its_card_and_the_hero(
    tv, home, library, conn
):
    _watched_part(conn, "amy", "102")
    _watched_part(conn, "amy", "101")
    amy_id, bob_id = (
        conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]
        for name in ("amy", "bob")
    )
    with conn:
        conn.execute(
            "INSERT INTO watch_together VALUES ('102', ?, ?, '2026')",
            (min(amy_id, bob_id), max(amy_id, bob_id)),
        )

    answer = tv.get("app/home").json()
    cards = {c["ref"]: c for c in next(r for r in answer["rows"] if r["id"] == "continue")["items"]}
    # The names are the TV's to find its own picture of; the web page's address is not sent.
    assert cards["movie-102"]["together"] == {"label": "With bob", "names": ["bob"]}
    assert cards["movie-101"]["together"] is None
    assert all(c["together"] is None for c in _row(answer, "movies"))

    tv.choose(conn, "bob")
    theirs = tv.get("app/home").json()
    assert all(c["together"] is None for row in theirs["rows"] for c in row["items"])


def test_a_tv_names_nobody_its_person_watches_a_title_with_on_another_tv(
    tv, home, library, conn, person, amy, app
):
    """Whoever sits at this TV is not told of someone only another TV is shared with."""
    other = App(app)
    other.pair(amy)
    other.pair(person("cat"))
    _watched_part(conn, "amy", "102")
    ids = {
        name: conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]
        for name in ("amy", "bob", "cat")
    }
    with conn:
        conn.execute(
            "INSERT INTO watch_together VALUES ('102', ?, ?, '2026')",
            (min(ids["amy"], ids["cat"]), max(ids["amy"], ids["cat"])),
        )

    [card] = _row(tv.get("app/home").json(), "continue")
    assert card["together"] is None

    with conn:
        conn.execute(
            "INSERT INTO watch_together VALUES ('102', ?, ?, '2026')",
            (min(ids["amy"], ids["bob"]), max(ids["amy"], ids["bob"])),
        )
    [card] = _row(tv.get("app/home").json(), "continue")
    assert card["together"] == {"label": "With bob", "names": ["bob"]}


def _row(answer, row_id):
    return next(r for r in answer["rows"] if r["id"] == row_id)["items"]


def _plex_widths(tv, monkeypatch, addresses) -> list[str]:
    """The width Plex is asked to size each address's picture to; "" for its original."""
    asked: list[str] = []

    def fetch(self, path):
        asked.append(parse_qs(urlsplit(path).query).get("width", [""])[0])
        return b"jpeg", "image/jpeg"

    monkeypatch.setattr(PlexWatch, "fetch_image", fetch)
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    for address in addresses:
        assert tv.client.get(address).status_code == 200
    return asked


def test_a_card_poster_is_fetched_at_the_width_of_the_card_not_plexs_original(
    tv, home, library, monkeypatch
):
    rows = tv.get("app/home").json()["rows"]
    posters = [card["poster"] for row in rows for card in row["items"] if card["poster"]]
    assert posters and set(_plex_widths(tv, monkeypatch, posters)) == {"300"}


@pytest.mark.parametrize(
    ("screen", "width"), [("1280", "200"), ("3840", "300"), ("wide", "300"), ("", "300")]
)
def test_a_card_poster_is_fetched_at_the_width_the_tvs_screen_draws_it(
    tv, home, library, monkeypatch, screen, width
):
    # A 720p TV draws the app's 1920 px stage at two thirds; a larger screen never asks for more.
    rows = tv.client.get(
        "/api/tv/device/app/home", headers={"X-TV-Token": tv.token, "X-TV-Width": screen}
    ).json()["rows"]
    posters = [card["poster"] for row in rows for card in row["items"] if card["poster"]]
    assert posters and set(_plex_widths(tv, monkeypatch, posters)) == {width}


def test_an_episode_still_is_fetched_wide_enough_for_the_widest_card_it_is_drawn_in(
    tv, home, app, monkeypatch
):
    shown = tv_app._pictures(
        _Request(app),
        _held(tv),
        {"thumb_url": "/api/watch/thumb/101", "poster_url": "/api/poster/101"},
    )
    widths = _plex_widths(tv, monkeypatch, [shown["thumb_url"], shown["poster_url"]])
    assert widths == ["480", "300"]


def test_the_width_the_web_page_asks_is_not_the_one_the_tv_asks_for(tv, home, app, monkeypatch):
    shown = tv_app._pictures(
        _Request(app),
        _held(tv),
        {
            "thumb_url": "/api/watch/thumb/101?w=360",
            "poster_url": "/api/poster/101?w=100",
            "poster": "/api/poster/102?w=780",
        },
    )
    addresses = [shown["thumb_url"], shown["poster_url"], shown["poster"]]
    assert _plex_widths(tv, monkeypatch, addresses) == ["480", "300", "300"]


def test_a_poster_drawn_on_a_wide_card_or_as_a_films_own_is_fetched_at_that_width(
    tv, home, library, conn, monkeypatch
):
    # Continue watching's cards are 420 px wide, and a film's page draws its poster 400 px wide.
    _watched_part(conn, "amy", "102")
    cards = _row(tv.get("app/home").json(), "continue") + tv.get("app/row/continue").json()["items"]
    title = tv.get("app/title/movie-101").json()
    addresses = [card["poster"] for card in cards] + [title["poster_url"]]
    assert set(_plex_widths(tv, monkeypatch, addresses)) == {"480"}


def test_home_is_the_chosen_persons_not_the_tv_owners(tv, home, library, conn):
    _watched_part(conn, "bob", "102")
    assert "continue" not in [row["id"] for row in tv.get("app/home").json()["rows"]]
    tv.choose(conn, "bob")
    assert "continue" in [row["id"] for row in tv.get("app/home").json()["rows"]]


def test_one_failing_row_never_fails_home(tv, home, library, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(tv_app, "api_watch_next", broken)
    monkeypatch.setattr(tv_app, "_continue", broken)
    resp = tv.get("app/home")
    assert resp.status_code == 200
    assert "movies" in [row["id"] for row in resp.json()["rows"]]


def test_a_slow_row_never_holds_up_home_and_comes_later_from_app_row(
    tv, home, library, monkeypatch
):
    release = threading.Event()
    real_next = tv_app.api_watch_next

    def slow(real):
        def answer(*args, **kwargs):
            release.wait(10)
            return real(*args, **kwargs)

        return answer

    monkeypatch.setattr(tv_app, "_ROW_DEADLINE_S", 0.3)
    monkeypatch.setattr(tv_app, "api_watch_next", slow(real_next))
    monkeypatch.setattr(tv_app, "api_watch_recommended", slow(tv_app.api_watch_recommended))
    try:
        # Home waiting on them would end only as their waits run out, and send them made.
        rows = tv.get("app/home").json()["rows"]
    finally:
        release.set()
    by_id = {row["id"]: row for row in rows}
    assert by_id["next"] == {
        "id": "next",
        "title": "Watch next",
        "items": [],
        "after": None,
        "pending": True,
    }
    assert by_id["recommended"]["pending"] is True
    assert by_id["movies"]["items"] and "pending" not in by_id["movies"]
    assert tv.get("app/row/next").status_code == 200
    assert tv.get("app/row/recommended").json() == {"ok": True, "items": [], "after": None}


def test_a_downloads_row_the_server_cannot_make_yet_is_sent_as_pending(tv, home, monkeypatch):
    def busy(*args, **kwargs):
        raise strip.Unavailable

    monkeypatch.setattr(downloads_strip, "current", busy)
    pending = {"items": [], "after": None, "pending": True}
    assert tv.get("app/row/downloads").json() == {"ok": True, **pending}
    rows = {row["id"]: row for row in tv.get("app/home").json()["rows"]}
    assert rows["downloads"] == {"id": "downloads", "title": "Downloads", **pending}


def test_a_row_still_being_made_is_not_begun_again_by_the_next_home(tv, home, library, monkeypatch):
    release = threading.Event()
    began: list[int] = []

    def hangs(*args, **kwargs):
        began.append(1)
        release.wait(10)
        return respond_ok({"items": []})

    monkeypatch.setattr(tv_app, "_ROW_DEADLINE_S", 0.2)
    monkeypatch.setattr(tv_app, "api_watch_next", hangs)
    try:
        for _ in range(3):
            rows = {row["id"]: row for row in tv.get("app/home").json()["rows"]}
            assert rows["next"]["pending"] is True
    finally:
        release.set()
    assert len(began) == 1


def test_home_answers_in_time_when_the_downloads_list_hangs(tv, home, library, monkeypatch):
    release, gave_up = threading.Event(), threading.Event()

    def hangs(*args, **kwargs):
        if not release.wait(10):
            gave_up.set()
        raise RuntimeError("down")

    monkeypatch.setattr(tv_app, "_ROW_DEADLINE_S", 0.3)
    # Whoever waits on the list waits until it gives up.
    monkeypatch.setattr(strip, "WAIT_S", 30.0)
    monkeypatch.setattr(downloads_strip, "_make", hangs)
    try:
        rows = {row["id"]: row for row in tv.get("app/home").json()["rows"]}
        waited = gave_up.is_set()
    finally:
        release.set()
    # Each of the rows with cards used to wait on the list on its own.
    assert not waited
    for row_id in ("recent", "movies"):
        assert rows[row_id]["items"] and "pending" not in rows[row_id]


def test_a_late_row_fetched_while_home_is_still_making_it_is_not_made_twice(
    tv, home, library, monkeypatch
):
    release = threading.Event()
    began: list[int] = []

    def slow(*args, **kwargs):
        began.append(1)
        release.wait(10)
        return respond_ok({"items": []})

    monkeypatch.setattr(tv_app, "_ROW_DEADLINE_S", 0.2)
    monkeypatch.setattr(tv_app, "api_watch_recommended", slow)
    try:
        rows = {row["id"]: row for row in tv.get("app/home").json()["rows"]}
        assert rows["recommended"]["pending"] is True
        threading.Timer(0.3, release.set).start()
        assert tv.get("app/row/recommended").json() == {"ok": True, "items": [], "after": None}
    finally:
        release.set()
    assert len(began) == 1


@pytest.mark.parametrize("kind", ["movies", "recommended"])
def test_a_row_home_dropped_while_queued_after_app_row_found_it_is_made_afresh(
    tv, home, library, monkeypatch, kind
):
    dropped: Future = Future()
    dropped.cancel()
    monkeypatch.setattr(tv_app, "_in_flight", lambda key: dropped)
    monkeypatch.setattr(tv_app, "_making", lambda key, make: dropped)
    resp = tv.get(f"app/row/{kind}")
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == (2 if kind == "movies" else 0)


@pytest.mark.parametrize("kind", ["movies", "recommended"])
def test_a_row_home_was_making_that_failed_is_made_afresh(tv, home, library, monkeypatch, kind):
    failed: Future = Future()
    failed.set_exception(RuntimeError("plex dropped the line"))
    monkeypatch.setattr(tv_app, "_in_flight", lambda key: failed)
    monkeypatch.setattr(tv_app, "_making", lambda key, make: failed)
    resp = tv.get(f"app/row/{kind}")
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == (2 if kind == "movies" else 0)


def test_a_failing_row_home_is_not_making_is_made_once_per_ask(tv, home, library, monkeypatch):
    tried: list[int] = []

    def down(*args, **kwargs):
        tried.append(1)
        raise RuntimeError("plex hangs up")

    monkeypatch.setattr(tv_app, "api_watch_recommended", down)
    with contextlib.suppress(RuntimeError):
        tv.get("app/row/recommended")
    assert len(tried) == 1


def test_a_row_pages_on_from_where_it_ended(tv, home, library):
    first = tv.client.get("/api/tv/device/app/row/movies", headers={"X-TV-Token": tv.token}).json()
    assert len(first["items"]) == 2
    assert tv.get("app/row/nope").status_code == 404
    assert tv.get("app/row/movies?after=not-a-place").status_code == 400


# ── search ──


def test_search_finds_the_librarys_titles_and_asks_tmdb_only_of_three_letters_or_more(
    tv, home, library, monkeypatch
):
    asked = []
    real = tv_app.api_watch_search_tmdb

    def counting(request, q, username):
        asked.append((q, username))
        return real(request, q=q, username=username)

    monkeypatch.setattr(tv_app, "api_watch_search_tmdb", counting)
    found = tv.get("app/search?q=gl").json()
    assert [c["ref"] for c in found["library"]] == ["movie-101"]
    assert (found["elsewhere"], asked) == ([], [])
    tv.get("app/search?q=glass")
    assert asked == [("glass", "amy")]


def test_search_says_when_tmdb_failed_and_not_when_it_found_nothing(tv, home, library, monkeypatch):
    found = tv.get("app/search?q=glass").json()
    assert "elsewhere_failed" not in found
    monkeypatch.setattr(
        tv_app,
        "api_watch_search_tmdb",
        lambda *a, **k: respond_err("tmdb_request_failed", status=502),
    )
    failed = tv.get("app/search?q=glass").json()
    assert failed["elsewhere_failed"] is True
    assert [c["ref"] for c in failed["library"]] == ["movie-101"]
    assert "elsewhere_failed" not in tv.get("app/search?q=glass&only=library").json()


def test_a_search_of_the_library_alone_never_asks_tmdb(tv, home, library, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("TMDB asked")

    monkeypatch.setattr(tv_app, "api_watch_search_tmdb", never)
    found = tv.get("app/search?q=glasshouse&only=library").json()
    assert [c["ref"] for c in found["library"]] == ["movie-101"]


def test_a_misspelt_search_lists_each_title_once(tv, home, library, conn, tmdb):
    conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = '101'")
    conn.commit()
    found = tv.get("app/search?q=glasshose").json()
    assert [c["ref"] for c in found["library"]] == ["movie-101"]
    assert [c["ref"] for c in found["elsewhere"]] == ["tmdb-movie-12"]


def test_an_ai_answer_gives_its_titles_as_cards(tv, home, monkeypatch):
    held = {
        "ref": "tmdb-movie-5",
        "library_ref": "movie-101",
        "kind": "movie",
        "title": "Glasshouse",
        "year": 2019,
        "poster_url": "/api/watch/img/tmdb/w342/a.jpg",
        "in_library": True,
        "play_href": "/watch/play/101",
        "reason": "Quiet.",
    }
    other = {
        **held,
        "library_ref": None,
        "in_library": False,
        "play_href": None,
        "ref": "tmdb-tv-7",
    }
    other["kind"] = "show"
    monkeypatch.setattr(
        tv_app.assist,
        "api_run",
        lambda run_id, request, username: respond_ok(
            {"status": "done", "owned": [held], "others": [other], "chips": ["calm"]}
        ),
    )
    answer = tv.get("app/ask/3").json()
    (owned,), (others,) = answer["owned"], answer["others"]
    assert (owned["ref"], owned["rating_key"], owned["kind"]) == ("movie-101", "101", "movie")
    assert (others["ref"], others["rating_key"], others["kind"]) == ("tmdb-tv-7", None, "show")
    assert "/tmdb-w342/a.jpg?" in owned["poster"]
    assert answer["chips"] == ["calm"]


# ── title ──


def test_a_title_comes_with_none_of_the_sites_own_picture_addresses(tv, home, library):
    resp = tv.get("app/title/movie-101")
    assert resp.status_code == 200, resp.text
    strings = _strings(resp.json())
    assert not [s for s in strings if s.startswith(("/api/poster", "/api/watch/", "/api/img"))]
    assert any(s.startswith(f"/api/tv/device/img/{home}/") for s in strings)


@pytest.mark.parametrize(("screen", "width"), [("1920", "480"), ("1280", "300")])
def test_a_films_poster_is_fetched_at_the_width_its_page_draws_it(
    tv, home, library, monkeypatch, screen, width
):
    shown = tv.client.get(
        "/api/tv/device/app/title/movie-101",
        headers={"X-TV-Token": tv.token, "X-TV-Width": screen},
    ).json()
    assert _plex_widths(tv, monkeypatch, [shown["poster_url"]]) == [width]


def test_a_title_says_whether_an_admin_is_at_the_tv(tv, home, library, conn):
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'amy'")
    conn.commit()
    told = {}
    for name in ("amy", "bob"):
        tv.choose(conn, name)
        told[name] = tv.get("app/title/movie-101").json()["admin"]
    assert told == {"amy": True, "bob": False}


def test_tmdb_pictures_are_given_at_a_size_the_tv_may_load_and_plex_backdrops_as_art(tv, home, app):
    shown = tv_app._pictures(
        _Request(app),
        _held(tv),
        {
            "backdrop_url": "https://image.tmdb.org/t/p/original/a.jpg",
            "poster_url": "/api/watch/img/tmdb/w300/b.jpg",
            "profile_url": "https://elsewhere.example/c.jpg",
            "href": "/watch/movie/101",
            "art_url": "/api/poster/101?kind=art",
            "photo_url": "/api/poster/101?kind=art&source=tmdb",
        },
    )
    assert f"/api/tv/device/img/{home}/plex-art/101?k=" in shown["art_url"]
    # A page told to leave Plex's backdrop out gets none from the TV either.
    assert shown["photo_url"] is None
    assert "/tmdb-w1280/a.jpg?" in shown["backdrop_url"]
    assert "/tmdb-w342/b.jpg?" in shown["poster_url"]
    assert shown["profile_url"] is None
    assert shown["href"] == "/watch/movie/101"


@pytest.mark.parametrize(
    ("screen", "kinds"),
    [
        ("1280", ("tmdb-w342", "tmdb-w780", "tmdb-w1280")),
        ("1920", ("tmdb-w342", "tmdb-w780", "tmdb-w1280")),
    ],
)
def test_tmdb_pictures_are_asked_for_at_the_width_the_tvs_screen_draws_them(
    tv, home, app, screen, kinds
):
    request = _Request(app)
    request.headers = {"x-tv-width": screen}
    shown = tv_app._pictures(
        request,
        _held(tv),
        {
            "poster_url": "/api/watch/img/tmdb/w500/a.jpg",
            "still_url": "https://image.tmdb.org/t/p/w780/b.jpg",
            "backdrop_url": "https://image.tmdb.org/t/p/original/c.jpg",
        },
        scale=tv_app._scale(request),
    )
    got = tuple(shown[k].split("/")[-2] for k in ("poster_url", "still_url", "backdrop_url"))
    assert got == kinds


@pytest.mark.parametrize(
    ("screen", "width"), [("1280", "1280"), ("1920", "1920"), ("3840", "1920"), ("wide", "1920")]
)
def test_a_backdrop_is_asked_for_at_the_width_the_tvs_screen_needs(
    tv, home, library, screen, width
):
    headers = {"X-TV-Token": tv.token, "X-TV-Width": screen}
    get = lambda path: tv.client.get(f"/api/tv/device/{path}", headers=headers).json()  # noqa: E731
    cards = [c for row in get("app/home")["rows"] for c in row["items"] if c["backdrop"]]
    assert cards
    assert {parse_qs(urlsplit(c["backdrop"]).query)["w"][0] for c in cards} == {width}
    title = get("app/title/movie-101")
    assert parse_qs(urlsplit(title["backdrop_url"]).query)["w"] == [width]


def test_plex_art_the_page_names_is_asked_for_at_the_screens_width(tv, home, app):
    request = _Request(app)
    request.headers = {"x-tv-width": "1280"}
    shown = tv_app._pictures(
        request,
        _held(tv),
        {"art_url": "/api/poster/101?kind=art&w=1920"},
        scale=tv_app._scale(request),
    )
    assert parse_qs(urlsplit(shown["art_url"]).query)["w"] == ["1280"]


@pytest.mark.parametrize(
    ("said", "scale"),
    [("²", 1.0), ("9" * 50, 1.0), ("", 1.0), ("-1", 1.0), ("1280", 1280 / 1920)],
)
def test_the_screen_width_a_tv_says_is_read_only_as_up_to_five_ascii_digits(app, said, scale):
    request = _Request(app)
    request.headers = {"x-tv-width": said}
    assert tv_app._scale(request) == pytest.approx(scale)


def _plex_has_art(monkeypatch, tmp_path):
    monkeypatch.setattr(poster, "_get_cache_dir", lambda data_dir: tmp_path)
    monkeypatch.setattr(
        poster, "_fetch_plex_art", lambda conn, key, base, token: (b"art", "image/jpeg")
    )


def test_a_library_cards_backdrop_is_plexs_art_served_to_the_tv_alone(
    tv, home, library, conn, monkeypatch, tmp_path
):
    _plex_has_art(monkeypatch, tmp_path)
    insert_media_item(conn, id="901", plex_rating_key="901", title="Elsewhere", plex_library_id=9)
    conn.commit()
    card = tv.get("app/row/movies").json()["items"][0]
    resp = tv.client.get(card["backdrop"])
    assert (resp.status_code, resp.content) == (200, b"art")
    assert resp.headers["Cache-Control"] == "public, max-age=86400, s-maxage=86400"
    key = card["ref"].partition("-")[2]
    assert tv.client.get(card["backdrop"].replace(f"/{key}?", "/901?")).status_code == 404
    elsewhere = tv_viewer.img_url(_Request(tv.client.app), _held(tv), "plex-art", "901")
    # A title outside the scanned libraries has no backdrop, even at an address made for it.
    resp = tv.client.get(elsewhere)
    assert resp.status_code == 404 and not resp.content


def test_a_library_title_without_a_tmdb_backdrop_gets_plexs(tv, home, library):
    title = tv.get("app/title/movie-101").json()
    assert title["backdrop_url"].startswith(f"/api/tv/device/img/{home}/plex-art/101?k=")


# ── keep ──


def test_a_viewer_chosen_on_the_tv_is_told_only_an_admin_keeps(tv, home, library, conn):
    insert_scheduled_action(
        conn, media_item_id="101", execute_at=(now_utc() + timedelta(days=3)).isoformat()
    )
    conn.commit()

    for path, body in (
        ("app/keep", {"media_item_id": "101", "days": 7}),
        ("app/unkeep", {"media_item_id": "101"}),
    ):
        resp = tv.post(path, body)
        assert resp.status_code == 403, resp.text
        assert "admin" in resp.json()["message"]
    (action,) = conn.execute("SELECT action FROM scheduled_actions").fetchone()
    assert action == "scheduled_deletion"
    assert not conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:tv.app.keep'").fetchone()


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("app/keep", {"media_item_id": "101", "days": 7}),
        ("app/unkeep", {"media_item_id": "101"}),
    ],
)
def test_keeps_from_one_tv_are_held_to_the_write_limit(tv, home, library, monkeypatch, path, body):
    monkeypatch.setattr(
        tv_app, "_KEEPS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    tv.post("app/unkeep", {"media_item_id": "101"})
    assert _err(tv.post(path, body)) == (429, "rate_limited")
    # Reads keep their own limit.
    assert tv.get("app/search?q=x").status_code == 200


def test_an_app_write_refuses_a_field_it_does_not_know(tv, home):
    resp = tv.post("app/keep", {"media_item_id": "101", "days": 7, "admin": True})
    assert resp.status_code == 422


# ── requests ──


@pytest.fixture(autouse=True)
def fresh_requests(monkeypatch):
    """No request of another test is taken for this one's second click."""
    monkeypatch.setattr(media_requests, "_download_dedup", {})


DUNE = TitleKey("movie", 438631)
_DUNE = {"media_type": "movie", "tmdb_id": DUNE.tmdb_id, "title": "Dune"}


@pytest.fixture
def engine(monkeypatch):
    """The download engine on, knowing Dune."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=now_utc())
    fake.know_movie(DUNE.tmdb_id, "Dune", year=2021)
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _grabbed(engine) -> str:
    """Dune wanted, with a download of it waiting its turn; its ref."""
    engine.add_title(DUNE)
    engine.offer(Release(DUNE, "g", 1, "Indexer A", "Dune.1080p", "Bluray-1080p", 1000, 1))
    engine.run_searches()
    return next(q.ref for q in engine.queue() if q.release_name)


def test_a_request_is_queued_and_logged(tv, home, conn, engine, monkeypatch):
    # The words asserted are those of a finished setup.
    monkeypatch.setattr("mediaman.domain.setup.progress.download_gaps", lambda conn: [])
    resp = tv.post("app/request", _DUNE)
    assert (resp.status_code, resp.json()["outcome"]) == (200, "queued")
    # The words the TV's toast shows.
    assert resp.json()["message"] == "Asked for Dune"
    (detail,) = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.app.request' AND actor = 'amy'"
    ).fetchone()
    assert "Dune" in detail


def test_a_title_already_asked_for_is_told_so(tv, home, engine):
    engine.add_title(DUNE)
    resp = tv.post("app/request", _DUNE)
    assert (resp.status_code, resp.json()["outcome"]) == (200, "already_asked")


def test_a_title_already_downloading_is_told_so(tv, home, engine):
    engine.progress(_grabbed(engine), 500)
    assert tv.post("app/request", _DUNE).json()["outcome"] == "already_downloading"


def test_a_film_waiting_its_turn_to_download_is_already_downloading(tv, home, engine):
    _grabbed(engine)
    assert tv.post("app/request", _DUNE).json()["outcome"] == "already_downloading"


@pytest.mark.parametrize(
    ("results", "status", "outcome"),
    [
        ({3: "leaving"}, 409, "season_leaving"),
        # A 200 that asked for nothing new.
        ({3: "already_asked", 4: "held"}, 200, "already_asked"),
        ({3: "asked", 4: "already_asked"}, 200, "queued"),
    ],
)
def test_a_show_request_tells_what_became_of_its_seasons(
    tv, home, conn, engine, monkeypatch, results, status, outcome
):
    monkeypatch.setattr(
        media_requests,
        "_engine_show",
        lambda conn, *_: media_requests._from_seasons(
            _seasons._answer("Severed", results), None, conn, "Severed"
        ),
    )
    show = {"media_type": "tv", "tmdb_id": 55, "title": "Severed", "search_seasons": [3, 4]}
    resp = tv.post("app/request", show)
    assert (resp.status_code, resp.json()["outcome"]) == (status, outcome)
    logged = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'sec:tv.app.request'"
    ).fetchone()[0]
    assert logged == (outcome == "queued")


def test_the_persons_own_request_limit_applies_on_the_tv(tv, home, engine, monkeypatch):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    monkeypatch.setattr(media_requests, "DOWNLOAD_ADMIN_LIMITER", limiter)
    limiter.check("amy")
    resp = tv.post("app/request", _DUNE)
    assert (resp.status_code, resp.json()["outcome"]) == (429, "over_quota")


def test_a_request_while_downloads_are_off_is_refused(tv, home):
    resp = tv.post("app/request", _DUNE)
    assert resp.json()["outcome"] == "refused"


def test_requests_from_one_tv_are_limited(tv, home, monkeypatch):
    monkeypatch.setattr(
        tv_viewer, "REQUESTS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    tv.post("app/request", _DUNE)
    assert _err(tv.post("app/request", {**_DUNE, "tmdb_id": 2})) == (429, "rate_limited")


def test_a_poster_standing_in_for_its_width_is_not_kept_by_the_tv_for_a_day(
    tv, home, library, monkeypatch
):
    def stand_in(request, rating_key, username, w):
        return Response(
            b"wide", media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"}
        )

    monkeypatch.setattr(tv_routes, "api_watch_thumb", stand_in)
    address = tv_viewer.img_url(_Request(tv.client.app), _held(tv), "plex", "101") + "&w=300"

    resp = tv.client.get(address)

    assert (resp.status_code, resp.headers["Cache-Control"]) == (200, "private, no-cache")


def test_a_download_waiting_for_room_says_so_on_the_tv(tv, home, conn, engine):
    requested.record(conn, "amy", "movie", DUNE.tmdb_id, now_utc())
    ref = _grabbed(engine)
    engine.hold(ref, "no_room: 1000 bytes needed, 0 free")
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, updated_at)"
        " VALUES ('/library/movies', 'making_room', 'Dune', ?, '2026-01-01')",
        (f"movie:{DUNE.tmdb_id}",),
    )
    conn.commit()

    rows = {row["id"]: row for row in tv.get("app/home").json()["rows"]}

    assert [c["state"] for c in rows["downloads"]["items"]] == ["waiting_for_space"]
    assert tv.post("app/request", _DUNE).json()["outcome"] == "already_downloading"
