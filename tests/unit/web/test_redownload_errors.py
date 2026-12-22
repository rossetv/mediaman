"""What a re-download that cannot be done answers: its status and the reason a person reads."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER


@pytest.fixture(autouse=True)
def _reset_limiter():
    _REDOWNLOAD_LIMITER.reset()


@pytest.fixture(autouse=True)
def engine(monkeypatch) -> FakeEngine:
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(42, "Dune", year=2021)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


@pytest.fixture
def post(app_factory, authed_client, conn):
    client = authed_client(app_factory(library_api_router, conn=conn), conn)
    return lambda payload: client.post("/api/media/redownload", json=payload)


@pytest.mark.parametrize(
    ("mode", "said"), [("off", current.DOWNLOADS_OFF), ("on", current.STARTING)]
)
def test_without_the_engine_the_reason_is_said_under_message(post, monkeypatch, mode, said):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [None])

    resp = post({"title": "Dune", "tmdb_id": 42})

    assert (resp.status_code, resp.json()["message"]) == (503, said)


def test_a_bad_request_carries_its_reason_under_message(post):
    resp = post({"title": "  "})
    assert (resp.status_code, resp.json()["message"]) == (400, "No title provided")

    resp = post({"title": "Dune"})
    assert resp.status_code == 400
    assert resp.json()["message"] == resp.json()["error"]
    assert "tmdb_id" in resp.json()["message"]


def test_a_title_the_engine_cannot_look_up_is_not_found(post):
    resp = post({"title": "Nowhere", "tmdb_id": 999999})

    assert resp.status_code == 404
    assert "Nowhere" in resp.json()["message"]


def test_throttled_redownload_carries_its_reason_under_message(post):
    for _ in range(21):
        resp = post({"title": "Dune", "tmdb_id": 42})

    assert resp.status_code == 429
    assert resp.json()["message"] == "That’s a lot at once. Wait a minute, then try again."


def test_season_0_is_answered_and_audited_as_specials(post, engine, conn):
    engine.know_show(77, "Severance", tvdb_id=999, seasons={0: [date(2025, 1, 1)]})
    audit_id = log_audit(conn, "9", "deleted", "for:Severance")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=77,
        tvdb_id=999,
        season_number=0,
        title="Severance",
    )
    conn.commit()

    resp = post({"title": "Severance", "tvdb_id": 999, "season_number": 0})

    assert "specials of 'Severance'" in resp.json()["message"]
    (detail,) = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 're_downloaded'"
    ).fetchone()
    assert detail == "Re-downloaded specials of 'Severance' by admin"


@pytest.mark.parametrize(
    "body",
    [
        {"title": "Dune", "tmdb_id": 2**63},
        {"title": "Severance", "tvdb_id": 2**63, "season_number": 1},
    ],
)
def test_an_id_too_big_to_store_is_refused_before_the_engine_is_asked(post, body):
    assert post(body).status_code == 422
