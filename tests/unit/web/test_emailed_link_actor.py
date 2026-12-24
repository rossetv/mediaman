"""An emailed link opened by someone signed in is recorded as theirs; an old keep link records
nothing."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates

import mediaman.web
from mediaman.domain.engine import current
from mediaman.domain.scheduled_actions import token_hash
from mediaman.platform.crypto import generate_download_token, generate_keep_token
from mediaman.shared.time import now_utc
from mediaman.web.routes.download import reset_used_tokens
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from mediaman.web.routes.keep import router as keep_router
from tests.helpers.factories import insert_media_item, insert_scheduled_action
from tests.helpers.fake_engine import FakeEngine


@pytest.fixture(autouse=True)
def _clear():
    reset_used_tokens()
    _DOWNLOAD_LIMITER_POST.reset()


def _actor(conn):
    (row,) = conn.execute("SELECT actor, actor_id FROM audit_log").fetchall()
    return tuple(row)


def _keep_token(conn, secret_key):
    insert_media_item(conn, id="mi1")
    action = insert_scheduled_action(
        conn, media_item_id="mi1", execute_at=(now_utc() + timedelta(days=7)).isoformat()
    )
    token = generate_keep_token(
        media_item_id="mi1",
        action_id=action,
        expires_at=int(time.time()) + 86400,
        secret_key=secret_key,
    )
    conn.execute(
        "UPDATE scheduled_actions SET token = ?, token_hash = ?", (token, token_hash(token))
    )
    conn.commit()
    return token


def test_an_old_keep_link_records_nothing_whoever_opens_it(
    conn, app_factory, authed_client, secret_key
):
    token = _keep_token(conn, secret_key)
    client = authed_client(app_factory(keep_router, conn=conn), conn)

    client.app.state.templates = Jinja2Templates(
        directory=Path(mediaman.web.__file__).parent / "templates"
    )
    reply = client.get(f"/keep/{token}")

    assert reply.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_a_download_is_the_signed_in_persons(
    conn, app_factory, authed_client, secret_key, monkeypatch
):
    engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    engine.know_movie(42, "Dune", year=2021)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    token = generate_download_token(
        email="viewer@example.com",
        action="download",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        recommendation_id=None,
        secret_key=secret_key,
    )
    assert client.post(f"/download/{token}").status_code == 200
    assert _actor(conn) == ("admin", 1)
