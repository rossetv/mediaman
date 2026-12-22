"""The Engine check routes: the shadow comparison and the engine's health problems."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.shared.time import now_utc
from mediaman.web.routes.settings import engine_check
from mediaman.web.routes.settings.engine_check import router


class _Sonarr:
    def __init__(self, *records, total=None):
        self.records = list(records)
        self.total = len(self.records) if total is None else total

    def _get_page(self, path, *, quick=False):
        return (self.records if "page=1&" in path else []), self.total


def _grabbed(episode, group, ago=timedelta(hours=1)):
    return {
        "eventType": "grabbed",
        "date": (now_utc() - ago).isoformat(),
        "downloadId": f"d{episode}",
        "sourceTitle": f"Show.S01E0{episode}.1080p.WEB-DL-{group}",
        "quality": {"quality": {"name": "WEBDL-1080p"}},
        "data": {"releaseGroup": group},
        "series": {"title": "Show", "tvdbId": 100},
        "episode": {"seasonNumber": 1, "episodeNumber": episode},
    }


def _decided(conn, kind, release, *, title_id=1, season=1, episode=1, group="GRP", first_at=None):
    at = (now_utc() - timedelta(hours=2)).isoformat()
    conn.execute(
        "INSERT INTO engine_shadow_decisions (kind, title_id, title, tmdb_id, tvdb_id,"
        " season_number, episodes, release_title, guid, indexer_id, quality, release_group,"
        " size_bytes, reason, origin, first_decided_at, decided_at)"
        " VALUES (?, ?, 'Show', 500, 100, ?, ?, ?, ?, 1, 'WEBDL-1080p', ?, 1, 'why', 'rss', ?, ?)",
        (
            kind,
            title_id,
            season if kind == "tv" else None,
            f"[[{season}, {episode}]]" if kind == "tv" else "[]",
            release,
            release,
            group,
            first_at or at,
            at,
        ),
    )
    conn.commit()


@pytest.fixture(autouse=True)
def _nothing_remembered():
    from mediaman.domain.engine import read_cache

    read_cache.forget_all()


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    return authed_client(app_factory(router, conn=conn), conn)


def _arrs(monkeypatch, sonarr=None, radarr=None):
    def _build(client):
        def build(conn, secret_key):
            if isinstance(client, Exception):
                raise client
            return client

        return build

    monkeypatch.setattr(engine_check, "build_sonarr_from_db", _build(sonarr))
    monkeypatch.setattr(engine_check, "build_radarr_from_db", _build(radarr))


def test_both_routes_are_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.get("/api/engine/shadow").status_code == 404
    assert client.get("/api/engine/health").status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    client = TestClient(app_factory(router, conn=conn))
    assert client.get("/api/engine/shadow").status_code == 401
    assert client.get("/api/engine/health").status_code == 401


def test_the_shadow_check_counts_the_window_and_pages_the_rows(api, conn, monkeypatch):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP", episode=1)
    _decided(conn, "tv", "Show.S01E02.1080p.WEB-DL-AAA", episode=2, group="AAA")
    _decided(conn, "tv", "Show.S02E01.1080p.WEB-DL-GRP", season=2)
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP"), _grabbed(2, "BBB")))

    body = api.get("/api/engine/shadow?per_page=1").json()

    assert body["arrs"] == {"sonarr": "ok", "radarr": "not_set_up"}
    assert body["counts"] == {"differ": 1, "engine_only": 1, "arr_only": 0, "agree": 0}
    assert body["total"] == 2
    (row,) = body["rows"]
    assert row["verdict"] == "differ" and row["season"] == 1
    assert {p["release_group"] for p in row["arr"]} == {"GRP", "BBB"}
    assert row["engine"][0]["reason"] == "why"


def test_the_arr_history_is_read_once_for_reads_close_together_and_again_for_another_window(
    api, conn, monkeypatch
):
    sonarr = _Sonarr(_grabbed(1, "GRP"))
    asked = []
    read = sonarr._get_page
    sonarr._get_page = lambda path, *, quick=False: (asked.append(path), read(path))[1]
    _arrs(monkeypatch, sonarr=sonarr)

    api.get("/api/engine/shadow")
    api.get("/api/engine/shadow?verdict=agree&page=2")
    assert len(asked) == 1

    api.get("/api/engine/shadow?days=3")
    assert len(asked) == 2


def test_a_verdict_filter_pages_only_its_rows(api, conn, monkeypatch):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP")
    _decided(conn, "tv", "Show.S02E01.1080p.WEB-DL-GRP", season=2)
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP")))

    body = api.get("/api/engine/shadow?verdict=engine_only").json()

    assert body["total"] == 1 and [r["season"] for r in body["rows"]] == [2]
    assert body["counts"]["agree"] == 1


def test_picks_of_an_arr_that_cannot_be_read_are_not_shown_as_engine_only(api, conn, monkeypatch):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP")
    _decided(conn, "movie", "Film.2020.1080p.BluRay-GRP", title_id=2)
    _arrs(monkeypatch, sonarr=ArrError("down"), radarr=None)

    body = api.get("/api/engine/shadow").json()

    assert body["arrs"] == {"sonarr": "unreachable", "radarr": "not_set_up"}
    assert body["rows"] == [] and body["total"] == 0


def test_with_the_engine_on_the_arrs_are_not_asked_and_nothing_is_logged(
    app_factory, authed_client, conn, monkeypatch, caplog
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    asked = []

    def build(conn, secret_key):
        asked.append(1)
        raise ArrError("stopped")

    monkeypatch.setattr(engine_check, "build_sonarr_from_db", build)
    monkeypatch.setattr(engine_check, "build_radarr_from_db", build)
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP")
    client = authed_client(app_factory(router, conn=conn), conn)

    with caplog.at_level("WARNING"):
        body = client.get("/api/engine/shadow").json()

    assert body["arrs"] == {"sonarr": "not_used", "radarr": "not_used"}
    assert body["rows"] == [] and body["read_since"] == {}
    assert asked == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_engine_picks_older_than_the_history_read_whole_are_left_out(api, conn, monkeypatch):
    from mediaman.domain.engine import shadow

    monkeypatch.setattr(shadow, "MAX_PAGES", 1)
    _decided(conn, "tv", "Show.S01E05.1080p.WEB-DL-GRP", episode=5)
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP"), total=1000))

    body = api.get("/api/engine/shadow").json()

    assert body["read_since"]["sonarr"] > body["since"]
    assert [r["verdict"] for r in body["rows"]] == ["arr_only"]


def test_health_says_held_downloads_once_by_title_not_by_release_name(api, conn):
    show = store.add_series(conn, tmdb_id=9, title="Example Show", now="2026-01-01T00:00:00+00:00")
    for n, reason in enumerate(("no room", "no room", "no folder"), start=1):
        episode = store.add_episode(conn, show, 1, n)
        conn.commit()
        state.begin_grab(
            conn, tracking_id=f"t{n}", kind="tv", title_id=show,
            release_title=f"Show.S01E0{n}-GRP", origin="press",
            now="2026-01-01T00:00:00+00:00", episode_ids=[episode],
        )  # fmt: skip
        conn.execute(
            "UPDATE engine_grabs SET state = 'held', our_fault = 1, last_error = ?"
            " WHERE tracking_id = ?",
            (reason, f"t{n}"),
        )
    conn.commit()
    body = api.get("/api/engine/health").json()
    assert body["problems"] == []
    assert body["held"] == [
        {"title": "Example Show", "episodes": ["S01E01", "S01E02"], "reason": "no room"},
        {"title": "Example Show", "episodes": ["S01E03"], "reason": "no folder"},
    ]


def test_the_settings_package_mounts_both_routes(app_factory, authed_client, conn, monkeypatch):
    from mediaman.web.routes.settings import router as settings_router

    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    _arrs(monkeypatch)
    client = authed_client(app_factory(settings_router, conn=conn), conn)
    assert client.get("/api/engine/shadow").status_code == 200
    assert client.get("/api/engine/health").status_code == 200


def test_engine_picks_are_chosen_by_their_last_decision_and_dated_by_their_first(conn):
    from mediaman.domain.engine import shadow

    long_ago = (now_utc() - timedelta(days=30)).isoformat()
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP", first_at=long_ago)

    (pick,) = shadow.engine_picks(conn, now_utc() - timedelta(days=7))
    assert pick.at == long_ago
    assert shadow.engine_picks(conn, now_utc() + timedelta(hours=1)) == []


def _first_decided_days_ago(days):
    return (now_utc() - timedelta(days=days)).isoformat()


def test_a_pick_decided_before_the_window_and_grabbed_inside_it_agrees(api, conn, monkeypatch):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP", first_at=_first_decided_days_ago(10))
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP", timedelta(days=2))))

    body = api.get("/api/engine/shadow?days=7").json()

    assert [r["verdict"] for r in body["rows"]] == ["agree"]


def test_a_pick_the_arr_never_grabbed_stays_engine_only_however_old_its_first_decision(
    api, conn, monkeypatch
):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP", first_at=_first_decided_days_ago(40))
    _arrs(monkeypatch, sonarr=_Sonarr())

    body = api.get("/api/engine/shadow?days=7").json()

    assert [r["verdict"] for r in body["rows"]] == ["engine_only"]


def test_a_grab_before_the_window_is_not_left_to_make_a_decided_again_pick_engine_only(
    api, conn, monkeypatch
):
    _decided(conn, "tv", "Show.S01E01.1080p.WEB-DL-GRP", first_at=_first_decided_days_ago(30))
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP", timedelta(days=20))))

    body = api.get("/api/engine/shadow?days=7").json()

    assert [r["verdict"] for r in body["rows"]] == ["agree"]


def test_a_grab_before_the_window_and_before_the_first_decision_is_not_shown_as_arr_only(
    api, conn, monkeypatch
):
    _arrs(monkeypatch, sonarr=_Sonarr(_grabbed(1, "GRP", timedelta(days=20))))

    assert api.get("/api/engine/shadow?days=7").json()["rows"] == []


def test_health_names_what_the_running_engine_sees_such_as_a_paused_download_client(
    app_factory, authed_client, conn, monkeypatch
):
    from mediaman.domain.engine.api import CLIENT_PAUSED, Health

    class _Engine:
        def health(self):
            return Health((CLIENT_PAUSED,))

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    app = app_factory(router, conn=conn, state_extras={"engine": _Engine()})
    body = authed_client(app, conn).get("/api/engine/health").json()
    assert body["problems"] == [CLIENT_PAUSED]
