"""What a title's page sends, as its own scripts make it, put to the routes that take it."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_admin_user
from tests.helpers.node_batch import run_node

JS = Path(__file__).parents[1] / "js"


def _made(harness: str, scenario: str) -> dict:
    result = run_node(JS / harness, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def send(app_factory, conn, monkeypatch):
    """Puts a request the page made to the app, for its own title or another ref of it."""
    engine = FakeEngine(now=now_utc())
    past = now_utc().date() - timedelta(days=30)
    engine.know_movie(501, "Quarry", year=2024)
    engine.know_show(1234, "Harbour Lights", tvdb_id=9, seasons={n: [past] * 4 for n in (1, 2, 3)})
    engine.add_title(TitleKey("movie", 501))
    engine.add_title(TitleKey("tv", 1234))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    insert_admin_user(conn, username="alex", role="admin")
    client = TestClient(app_factory(downloads_act.router, manage_api.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "alex"))

    def to_app(url: str, body: object) -> int:
        url = url.replace("/show-1234/", "/tmdb-tv-1234/")
        # A body left out is sent as none, as the page's own api does.
        return client.post(url, **({} if body is None else {"json": body})).status_code

    return to_app


def test_a_film_is_looked_for_no_more_once_the_switch_is_off(send):
    (late,) = _made("title_manage_harness.js", "stopLooking")["late"]
    assert send(late["url"], late.get("body")) == 200


def test_a_look_and_the_switches_of_a_season_are_taken(send):
    url, body = _made("title_season_list_harness.js", "tools")["sent"]
    assert send(url, body) == 200
    later = _made("title_season_list_harness.js", "switchOff")["pressed"]["later"]
    assert send(later["url"], later["body"]) == 200
    (on,) = _made("title_season_list_harness.js", "switchBack")["after"]
    assert send(later["url"], on) == 200
