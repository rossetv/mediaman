"""How each service last answered is kept, and what makes it be tested again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.responses import JSONResponse

from mediaman.domain.setup import plex_server
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.web.routes.settings import router, testers
from mediaman.web.routes.settings.api import service_answers

KEY = "made-up-key-1234"


@pytest.fixture
def clock(monkeypatch):
    now = [datetime(2026, 1, 1, 12, tzinfo=UTC)]
    monkeypatch.setattr(testers, "now_utc", lambda: now[0])
    return now


@pytest.fixture
def runs(monkeypatch):
    """The keys OMDb was tested with; ``runs.answer`` is what it answers next."""

    class Runs(list[object]):
        answer: dict[str, object] = {"ok": True}

    seen = Runs()

    def tester(settings):
        seen.append(settings.get("omdb_api_key"))
        return JSONResponse(seen.answer)

    monkeypatch.setitem(testers.TESTERS, "omdb", tester)
    return seen


@pytest.fixture
def client(app_factory, authed_client, conn, clock):
    SETTINGS_TEST_LIMITER.reset()
    SETTINGS_WRITE_LIMITER.reset()
    client = authed_client(app_factory(router, conn=conn), conn, with_reauth=True)
    assert client.put("/api/settings", json={"omdb_api_key": KEY}).status_code == 200
    return client


def _by_itself(client):
    return client.post("/api/settings/test/omdb?auto=1").json()


def _press(client):
    return client.post("/api/settings/test/omdb").json()


def test_a_pass_is_tested_again_after_an_hour_and_a_failure_after_half_a_minute(
    client, clock, runs
):
    def runs_after(wait):
        clock[0] += wait
        _by_itself(client)
        return len(runs)

    assert runs_after(timedelta(0)) == 1
    assert runs_after(timedelta(minutes=59)) == 1
    runs.answer = {"ok": False, "error": "timeout"}
    assert runs_after(timedelta(minutes=2)) == 2
    assert runs_after(timedelta(seconds=20)) == 2
    assert runs_after(timedelta(seconds=20)) == 3


def test_pressing_test_always_tests(client, runs):
    _by_itself(client)
    _press(client)
    _press(client)
    assert len(runs) == 3


def test_an_old_answer_says_how_old_it_is_and_that_it_is_due(client, conn, clock, secret_key, runs):
    _press(client)
    clock[0] += timedelta(days=3, hours=2)
    assert service_answers(conn, secret_key) == {"omdb": {"ok": True, "days": 3, "due": True}}


def test_another_key_makes_the_kept_answer_void(client, conn, secret_key, runs):
    _press(client)
    assert client.put("/api/settings", json={"omdb_api_key": "another-key"}).status_code == 200
    assert service_answers(conn, secret_key) == {}


def test_an_answer_of_a_key_replaced_during_the_test_is_not_kept(
    client, conn, secret_key, monkeypatch
):
    def saved_meanwhile(_settings):
        body = {"omdb_api_key": "another-key"}
        assert client.put("/api/settings", json=body).status_code == 200
        return JSONResponse({"ok": True})

    monkeypatch.setitem(testers.TESTERS, "omdb", saved_meanwhile)
    assert _press(client)["ok"] is True
    assert service_answers(conn, secret_key) == {}


def test_what_is_written_holds_no_key_nor_a_hash_of_the_stored_settings(client, conn, runs):
    import hashlib
    import json

    runs.answer = {"ok": False, "error": "x", "message": "No.", "detail": KEY}
    _press(client)
    (written,) = conn.execute(
        "SELECT value FROM engine_meta WHERE key = 'service_answer:omdb'"
    ).fetchone()
    stored = conn.execute("SELECT key, value FROM settings WHERE key = 'omdb_api_key'").fetchone()
    for text in (KEY, stored[1], json.dumps([list(stored)])):
        assert text not in written
        assert hashlib.sha256(text.encode()).hexdigest() not in written


@pytest.mark.parametrize(("ok", "reached"), [(True, True), (False, False)])
def test_only_a_good_answer_of_plex_says_that_it_was_reached(conn, ok, reached):
    testers.keep_answer(conn, "plex", {"ok": ok}, mark="m")

    assert (plex_server.last_answered(conn) is not None) is reached


def test_when_a_service_was_asked_is_told_only_of_the_settings_now_saved(
    client, conn, secret_key, runs
):
    assert testers.asked_at(conn, "omdb", secret_key) is None
    _press(client)
    assert testers.asked_at(conn, "omdb", secret_key) == "2026-01-01T12:00:00+00:00"

    client.put("/api/settings", json={"omdb_api_key": "another-made-up-key"})
    assert testers.asked_at(conn, "omdb", secret_key) is None
