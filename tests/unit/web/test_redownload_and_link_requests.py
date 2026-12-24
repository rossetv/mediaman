"""A re-download and an emailed download link are the asker's own downloads too."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.download._tokens import reset_used_tokens
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER
from tests.helpers.fake_engine import FakeEngine


@pytest.fixture(autouse=True)
def _reset():
    _REDOWNLOAD_LIMITER.reset()
    _DOWNLOAD_LIMITER_POST.reset()
    reset_used_tokens()


@pytest.fixture(autouse=True)
def engine(monkeypatch) -> FakeEngine:
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(42, "Dune", year=2021)
    fake.know_show(77, "Severance", tvdb_id=999, seasons={1: [date(2025, 1, 1)]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _rows(conn) -> list[tuple[str, str, int]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
            " JOIN admin_users u ON u.id = r.user_id"
        )
    ]


def test_a_film_downloaded_again_is_the_asker_s(app_factory, authed_client, conn):
    client = authed_client(app_factory(library_api_router, conn=conn), conn)

    reply = client.post("/api/media/redownload", json={"title": "Dune", "tmdb_id": 42})

    assert reply.json()["ok"] is True
    assert _rows(conn) == [("admin", "movie", 42)]


def test_a_season_downloaded_again_is_the_asker_s_by_its_show(app_factory, authed_client, conn):
    audit_id = log_audit(conn, "9", "deleted", "for:Severance")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=77,
        tvdb_id=999,
        season_number=1,
        title="Severance",
    )
    conn.commit()
    client = authed_client(app_factory(library_api_router, conn=conn), conn)

    reply = client.post(
        "/api/media/redownload", json={"title": "Severance", "tvdb_id": 999, "season_number": 1}
    )

    assert reply.json()["ok"] is True
    assert _rows(conn) == [("admin", "tv", 77)]


def _emailed(secret_key: str, email: str) -> str:
    return generate_download_token(
        email=email,
        action="download",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        recommendation_id=None,
        secret_key=secret_key,
    )


def test_an_emailed_link_opened_by_nobody_signed_in_is_its_recipient_s(
    app_factory, conn, secret_key
):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, email, created_at)"
        " VALUES ('vera', 'h', 'vera@example.com', '2026')"
    )
    conn.commit()
    client = TestClient(app_factory(submit_router, conn=conn))
    assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
    client.post(f"/download/{_emailed(secret_key, 'ghost@example.com')}")
    assert _rows(conn) == [("vera", "movie", 42)]


def test_an_emailed_link_opened_signed_in_is_the_signed_in_person_s(
    app_factory, authed_client, conn, secret_key
):
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
    assert _rows(conn) == [("admin", "movie", 42)]


def test_an_emailed_link_for_a_title_added_already_is_the_asker_s_too(
    app_factory, authed_client, conn, secret_key, engine
):
    engine.add_title(TitleKey("movie", 42))
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    reply = client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}")
    assert reply.status_code == 409
    assert _rows(conn) == [("admin", "movie", 42)]


def test_an_emailed_link_still_asks_when_its_asker_cannot_be_noted(
    app_factory, authed_client, conn, secret_key, engine
):
    conn.execute("DROP TABLE user_download_requests")
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
    assert engine.title_for("movie", tmdb_id=42) is not None
