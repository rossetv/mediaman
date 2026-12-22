"""The routes that answer numbers in doubt and list what was turned down."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from mediaman.domain.engine.library import store
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.routes.settings import router

SETTLE = "/api/engine/numbering-review/settle"


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return authed_client(app_factory(router, conn=conn), conn)


def _show(conn, tmdb_id, title, *numbers):
    series = store.add_series(conn, tmdb_id=tmdb_id, title=title, now=now_iso())
    episodes = [store.add_episode(conn, series, 1, n) for n in numbers]
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 1 WHERE series_id = ?", (series,)
    )  # fmt: skip
    conn.commit()
    return series, episodes


def _waiting(conn):
    return conn.execute("SELECT COUNT(*) FROM engine_episodes WHERE numbering_review").fetchone()[0]


def test_the_routes_are_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)

    assert client.post(SETTLE, json={"shows": []}).status_code == 404
    assert client.get("/api/engine/turned-down").status_code == 404


def test_each_show_is_settled_or_left_on_its_own(api, conn):
    one, [first, second] = _show(conn, 1, "Example Show", 1, 2)
    two, [third, fourth] = _show(conn, 2, "Other Show", 1, 2)

    resp = api.post(
        SETTLE,
        json={
            "shows": [
                {"series_id": one, "answers": [
                    {"episode_id": first}, {"episode_id": second, "season_number": 2,
                                            "episode_number": 7}]},
                {"series_id": two, "answers": [
                    {"episode_id": third, "season_number": 1, "episode_number": 2},
                    {"episode_id": fourth}]},
            ]
        },
    )  # fmt: skip

    assert resp.json() == {
        "ok": True,
        "settled": 2,
        "left": [
            {"series_id": two, "episode_id": third, "error": "taken", "number": [1, 2],
             "by": "another episode"}
        ],
    }  # fmt: skip
    moved = store.get_episode(conn, second)
    assert (moved["season_number"], moved["episode_number"]) == (2, 7)
    assert _waiting(conn) == 2


def test_a_check_writes_nothing_and_takes_nothing_from_the_limit(api, conn):
    series, [episode] = _show(conn, 1, "Example Show", 1)
    body = {"shows": [{"series_id": series, "answers": [{"episode_id": episode}]}]}

    with patch.object(SETTINGS_WRITE_LIMITER, "check", return_value=False):
        checked = api.post(SETTLE, json={**body, "check": True})
        sent = api.post(SETTLE, json=body)

    assert (checked.status_code, checked.json()["settled"]) == (200, 1)
    assert sent.status_code == 429
    assert _waiting(conn) == 1


@pytest.mark.parametrize(
    "answer",
    [
        {"season_number": 1},
        {"season_number": 1, "episode_number": 0},
        {"season_number": 10**30, "episode_number": 1},
    ],
    ids=["half a number", "episode nought", "past what can be stored"],
)
def test_a_number_that_cannot_be_one_is_refused(api, conn, answer):
    series, [episode] = _show(conn, 1, "Example Show", 1)

    resp = api.post(
        SETTLE,
        json={"shows": [{"series_id": series, "answers": [{"episode_id": episode, **answer}]}]},
    )

    assert resp.status_code == 422
    assert _waiting(conn) == 1


def test_what_was_turned_down_is_listed(api, conn):
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'movie', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
    ).lastrowid
    movie = store.add_movie(
        conn, tmdb_id=9, title="Example Film", now=now_iso(), year=2014, profile_id=profile
    )
    conn.execute(
        "INSERT INTO turned_down (kind, title_id, season, episode, quality, release_title,"
        " dolby_vision, languages, at) VALUES ('movie', ?, -1, -1, 'SDTV', 'Example.Film.HDTV',"
        " 0, '[]', ?)",
        (movie, now_iso()),
    )
    conn.commit()

    [item] = api.get("/api/engine/turned-down").json()["items"]

    assert (item["title"], item["quality"], item["rule"]) == ("Example Film", "SDTV", "lo")
