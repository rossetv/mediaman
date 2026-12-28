"""Undo of one's own Stop or Take back is a new ask: with asking switched off, exactly what was
stopped goes through, once and for a while."""

# The fixtures of the presses tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, EpisodeRef, TitleStatus
from mediaman.domain.media_actions import taken_back
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act
from mediaman.web.routes.search import download as search_download
from mediaman.web.routes.watch import manage_api
from tests.unit.web.test_downloads_presses import (  # noqa: F401
    FILM,
    SHOW,
    _downloading,
    _press,
    _release,
    fake,
)

_WANTED = "/api/watch/manage/tmdb-{}/wanted"


@pytest.fixture
def page(app_factory, conn, fake):
    """Signed in as the person named: alex and robin are admins, sam a viewer."""
    taken_back._notes.clear()
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, role, email, created_at)"
        " VALUES (?, 'x', ?, ?, '2026-01-01')",
        [
            (n, r, f"{n}@example.com")
            for n, r in (("alex", "admin"), ("robin", "admin"), ("sam", "viewer"))
        ],
    )
    conn.commit()
    routers = (downloads_act, search_download, manage_api)
    app = app_factory(*(r.router for r in routers), conn=conn)

    def signed_in(name: str) -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return signed_in


def _switch_off(conn) -> None:
    conn.execute("UPDATE admin_users SET may_ask = 0")
    conn.commit()


def _ask(client, kind: str = "movie", **seasons) -> int:
    key = FILM if kind == "movie" else SHOW
    body = {"media_type": kind, "tmdb_id": key.tmdb_id, "title": "Ember Coast", **seasons}
    return client.post("/api/search/download", json=body).status_code


def _on(client, ref: str, **body) -> int:
    return client.post(_WANTED.format(ref), json={"wanted": True, **body}).status_code


def _undo_of_a_stop(client, reply) -> list[int]:
    return [_on(client, "tv-601", **one) for one in reply.json()["again"]]


def test_a_film_taken_back_is_asked_for_again_once(fake, page, conn):
    sam = page("sam")
    assert _ask(sam) == 200
    _switch_off(conn)
    assert _press(sam, "movie-501", "forget").json()["again"] == [{}]

    assert _ask(sam) == 200
    assert fake.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED
    assert _press(sam, "movie-501", "forget").status_code == 200
    assert _ask(page("alex")) == 403  # another person
    assert _ask(sam, "tv") == 403  # another title
    assert _ask(sam) == 200  # taken back once more, so once more
    assert _ask(sam) == 403


def test_a_show_taken_back_gives_the_seasons_it_named(fake, page, conn):
    sam = page("sam")
    assert _ask(sam, "tv", search_seasons=[1]) == 200
    _switch_off(conn)
    again = _press(sam, "tv-601", "forget").json()["again"]
    assert again == [{"search_seasons": [1]}]

    assert _ask(sam, "tv", search_seasons=[2]) == 403
    assert _ask(sam, "tv", search_seasons=[1, 2]) == 403
    assert _ask(sam, "tv") == 403
    assert _ask(sam, "tv", **again[0]) == 200
    assert _ask(sam, "tv", **again[0]) == 403


def _stopped_show(fake, page, conn) -> tuple[TestClient, object]:
    """alex stops a show of two seasons, one episode of which is here."""
    fake.add_title(SHOW)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))
    _switch_off(conn)
    alex = page("alex")
    reply = _press(alex, "tv-601", "stop", seasons=[1, 2])
    assert [one["season"] for one in reply.json()["again"]] == [1, 2]
    return alex, reply


def test_a_show_stopped_is_undone_a_season_at_a_time(fake, page, conn):
    alex, reply = _stopped_show(fake, page, conn)

    assert _on(alex, "tv-601") == 403  # the whole show was not what was stopped
    assert _on(alex, "tv-601", season=1, episodes=[1]) == 403  # it is here, so was not stopped
    assert _on(alex, "tv-601", season=1) == 403
    assert _on(page("robin"), "tv-601", season=2) == 403
    assert _undo_of_a_stop(alex, reply) == [200, 200]
    assert {e.season for q in fake.queue() for e in q.episodes} == {1, 2}
    assert _undo_of_a_stop(alex, reply) == [403, 403]


def test_after_ten_minutes_nothing_stopped_may_be_asked_for(fake, page, conn, monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(taken_back, "time", SimpleNamespace(monotonic=lambda: now[0]))
    alex, reply = _stopped_show(fake, page, conn)

    now[0] += 601

    assert _undo_of_a_stop(alex, reply) == [403, 403]


def test_an_undo_that_failed_may_be_sent_again(fake, page, conn, monkeypatch):
    sam, alex = page("sam"), page("alex")
    assert _ask(sam) == 200
    _switch_off(conn)
    _press(sam, "movie-501", "forget")
    monkeypatch.setattr(current, "_published", [None])
    assert _ask(sam) == 503

    monkeypatch.setattr(current, "_published", [fake])
    assert _ask(sam) == 200
    _press(alex, "movie-501", "stop")

    def fail(*_args, **_kwargs):
        raise EngineUnavailable("starting")

    with monkeypatch.context() as broken:
        broken.setattr(fake, "set_wanted", fail)
        assert _on(alex, "movie-501") == 503
    assert _on(alex, "movie-501") == 200


@pytest.mark.parametrize(
    "off",
    [{}, {"season": 1}, {"season": 1, "episodes": [2]}],
    ids=["show", "season", "episode"],
)
def test_what_is_switched_off_on_the_title_page_is_switched_on_again_once(fake, page, conn, off):
    fake.add_title(SHOW)
    _switch_off(conn)
    alex = page("alex")
    assert alex.post(_WANTED.format("tv-601"), json={"wanted": False, **off}).status_code == 200

    assert _on(alex, "tv-601", **off) == 200
    assert _on(alex, "tv-601", **off) == 403


def test_switching_off_what_was_not_wanted_gives_no_leave_to_want_it(fake, page, conn):
    fake.add_title(FILM)
    fake.set_wanted(FILM, False)
    fake.add_title(SHOW)
    fake.set_wanted(SHOW, False, frozenset({2}))
    _switch_off(conn)
    alex = page("alex")
    for ref, body in (("movie-501", {}), ("tv-601", {"season": 2})):
        reply = alex.post(_WANTED.format(ref), json={"wanted": False, **body})
        assert reply.status_code == 200

    assert _on(alex, "movie-501") == 403
    assert _on(alex, "tv-601", season=2) == 403


def test_switched_on_nothing_is_counted(fake, page):
    fake.add_title(FILM)
    alex = page("alex")

    assert [_on(alex, "movie-501"), _on(alex, "movie-501")] == [200, 200]
