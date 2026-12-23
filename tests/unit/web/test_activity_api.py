"""The Activity tab's endpoints: admins only, the server now and its history by period."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.activity import history
from mediaman.domain.library.activity.sampler import Sampler
from mediaman.web.models.settings import SettingsUpdate
from mediaman.web.routes.activity import router
from mediaman.web.routes.settings.core import validate_url_fields
from mediaman.web.routes.settings.testers import test_docker as docker_tester
from tests.unit.domain.library.activity.fakes import DOCKER, NZB, Stack, configure


@pytest.fixture(autouse=True)
def fresh_sampler(monkeypatch):
    # Healthy fakes answer at once, so a long budget costs nothing and a busy machine passes.
    monkeypatch.setattr("mediaman.web.routes.activity.SAMPLER", Sampler(budget=5.0))


@pytest.fixture
def stack(fake_http, fake_response):
    s = Stack(fake_response)
    fake_http.handler(s)
    yield s
    s.released.set()


@pytest.mark.parametrize("url", ["/api/activity", "/api/activity/history?period=1h"])
def test_only_admins_are_answered(url, app_factory, viewer_client, conn):
    app = app_factory(router, conn=conn)
    assert TestClient(app).get(url).status_code == 401
    assert viewer_client(app, conn).get(url).status_code == 403


def test_the_server_now_says_which_sources_are_set_up_and_what_mediaman_is_busy_with(
    app_factory, authed_client, conn
):
    body = authed_client(app_factory(router, conn=conn), conn).get("/api/activity").json()
    assert body["sources"] == {"plex": "off", "nzbget": "off", "docker": "off"}
    assert [c["line"] for c in body["work"]["care"]] == [current.DOWNLOADS_OFF]
    assert body["point"]["apps"]["mediaman"][1] > 0
    assert body["live"][-1]["at"] == body["point"]["at"]


def test_the_first_titles_searched_for_are_named_once_each(
    app_factory, authed_client, conn, monkeypatch
):
    engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    # A show searched for two seasons of is one title.
    past = [date(2026, 1, 1)]
    engine.know_show(601, "Salt Road", tvdb_id=9701, seasons={1: past, 2: past})
    engine.add_title(TitleKey("tv", 601))
    for i, name in enumerate(("Paper Lanterns", "Heron Lake", "Kestrel Point"), 501):
        engine.know_movie(i, name, year=2024)
        engine.add_title(TitleKey("movie", i))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    monkeypatch.setattr("mediaman.domain.library.activity._engine_read", None)

    work = authed_client(app_factory(router, conn=conn), conn).get("/api/activity").json()["work"]

    assert work["searching"] == {"movies": 3, "shows": 1}
    assert work["searching_titles"] == [
        {"ref": "tmdb-tv-601", "title": "Salt Road"},
        {"ref": "tmdb-movie-501", "title": "Paper Lanterns"},
        {"ref": "tmdb-movie-502", "title": "Heron Lake"},
    ]


@pytest.mark.parametrize("url", ["/api/activity", "/api/activity/history?period=1h"])
def test_a_request_of_the_open_tab_has_the_history_read_every_step(
    url, app_factory, authed_client, conn, monkeypatch
):
    from mediaman.domain.library import activity

    monkeypatch.setattr(activity, "_watched_until", 0.0)
    assert activity.sample_every() == history.IDLE_STEP

    authed_client(app_factory(router, conn=conn), conn).get(url)

    assert activity.sample_every() == history.STEP


def test_a_tab_just_opened_gets_the_last_minute_from_the_history(app_factory, authed_client, conn):
    now = time.time()
    history.store(conn, {"down": 5.0}, now - 40)
    history.store(conn, {"down": 6.0}, now - 20)
    history.store(conn, {"down": 7.0}, now - 600)  # older than the minute
    body = authed_client(app_factory(router, conn=conn), conn).get("/api/activity").json()
    assert [p["down"] for p in body["live"][:-1]] == [5.0, 6.0]


def test_a_period_answers_its_points_and_an_unknown_one_is_refused(
    app_factory, authed_client, conn
):
    now = time.time()
    history.store(conn, {"down": 5.0, "cpu": 40.0}, now - 30)
    client = authed_client(app_factory(router, conn=conn), conn)
    got = client.get("/api/activity/history?period=1h").json()
    assert [p["cpu"] for p in got["points"]] == [40.0]
    # Each point is the bucket of the period's step that starts at its time.
    step = history.PERIODS["1h"][2]
    assert got["step"] == step
    assert got["points"][0]["at"] == int(now - 30) // step * step
    assert got["since"] == int(now - 30)
    assert client.get("/api/activity/history?period=2y").status_code == 400


def test_the_docker_proxy_setting_must_be_a_web_address():
    assert SettingsUpdate(docker_proxy_url="http://docker-proxy:2375").docker_proxy_url
    with pytest.raises(ValueError):
        SettingsUpdate(docker_proxy_url="unix:///var/run/docker.sock")


def test_a_source_that_hangs_does_not_hold_the_answer_past_the_budget(
    app_factory, authed_client, conn, secret_key, stack, monkeypatch, fake_http
):
    monkeypatch.setattr("mediaman.web.routes.activity.SAMPLER", Sampler(budget=1.0))
    configure(conn, secret_key)
    stack.hang.add("nzbget")
    nzb_finished = threading.Event()

    def handler(method, url, **kwargs):
        try:
            return stack(method, url, **kwargs)
        finally:
            if url.startswith(NZB):
                nzb_finished.set()

    fake_http.handler(handler)
    client = authed_client(app_factory(router, conn=conn), conn)
    body = client.get("/api/activity").json()
    assert not nzb_finished.is_set()  # answered while NZBGet's call was still held
    assert body["sources"] == {"plex": "ok", "nzbget": "down", "docker": "ok"}


def test_plex_without_its_resource_figures_is_down_not_an_error(
    app_factory, authed_client, conn, secret_key, stack, fake_response
):
    configure(conn, secret_key)
    stack.odd["plex"] = fake_response(status=404)
    resp = authed_client(app_factory(router, conn=conn), conn).get("/api/activity")
    assert resp.status_code == 200
    assert resp.json()["sources"]["plex"] == "down"


@pytest.mark.parametrize("url", [DOCKER + "/?x=", DOCKER + "#y", DOCKER + "/dock?"])
def test_a_docker_proxy_address_with_a_query_or_fragment_is_refused(url):
    resp = validate_url_fields({"docker_proxy_url": url})
    assert resp is not None and resp.status_code == 400


def test_the_docker_test_calls_a_reply_that_is_not_json_unrecognised(stack, fake_response):
    stack.odd["docker"] = fake_response(text="<html>a web page</html>")
    body = json.loads(docker_tester({"docker_proxy_url": DOCKER}).body)
    assert body["error"] == "bad_reply"


def test_the_servers_size_is_no_setting_but_an_old_page_sending_it_still_saves():
    update = SettingsUpdate(server_memory_gb="16", server_cores="lots", base_url="")
    assert not {"server_memory_gb", "server_cores"} & set(update.model_dump(exclude_unset=True))


def test_the_servers_size_is_shown_with_the_reading_as_docker_tells_it(
    app_factory, authed_client, conn, secret_key, stack
):
    configure(conn, secret_key, plex=False, nzbget=False)
    body = authed_client(app_factory(router, conn=conn), conn).get("/api/activity").json()
    assert (body["cores"], body["mem_total"]) == (10, 64 * 2**30)


def test_what_is_known_is_answered_without_asking_a_source_or_the_engine(
    app_factory, authed_client, conn, secret_key, stack, fake_http, monkeypatch
):
    configure(conn, secret_key)
    asked = []
    fake_http.handler(
        lambda method, url, **kwargs: asked.append(url) or stack(method, url, **kwargs)
    )
    monkeypatch.setattr(current, "engine", lambda: pytest.fail("the engine was read"))
    history.store(conn, {"down": 5.0}, time.time() - 20)
    client = authed_client(app_factory(router, conn=conn), conn)

    body = client.get("/api/activity?known=true").json()

    assert asked == []
    assert body["sources"] == {"plex": "wait", "nzbget": "wait", "docker": "wait"}
    assert body["work"]["care"] is None and body["downloads"] is None
    assert [p["down"] for p in body["live"]] == [5.0]
