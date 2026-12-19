"""Keep from Watch keeps nothing now that nothing leaves on a date: an admin is told so, a viewer
that only an admin keeps, and the deletion row is left as it was."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import browse_api
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
_ROW = "SELECT * FROM scheduled_actions WHERE id = ?"


@pytest.fixture
def client(app_factory, conn):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="aoife", role="admin")
    insert_media_item(conn, id="100", plex_rating_key="100", title="Glasshouse")
    test_client = TestClient(app_factory(browse_api.router, conn=conn))
    test_client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
    return test_client


@pytest.fixture
def action_id(conn) -> int:
    return insert_scheduled_action(
        conn, media_item_id="100", execute_at=(NOW + timedelta(days=2)).isoformat(), token="t"
    )


@pytest.mark.parametrize("path", ["/api/watch/keep", "/api/watch/unkeep"])
def test_an_admin_is_told_there_is_nothing_to_keep_and_nothing_changes(
    client, conn, action_id, path
):
    before = dict(conn.execute(_ROW, (action_id,)).fetchone())

    resp = client.post(path, json={"media_item_id": "100", "days": 7})

    assert (resp.status_code, resp.json()["error"]) == (410, "keep_retired")
    assert resp.json()["message"]
    assert dict(conn.execute(_ROW, (action_id,)).fetchone()) == before
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


@pytest.mark.parametrize("path", ["/api/watch/keep", "/api/watch/unkeep"])
def test_a_viewer_is_told_only_an_admin_keeps_and_nothing_changes(client, conn, action_id, path):
    before = dict(conn.execute(_ROW, (action_id,)).fetchone())
    insert_admin_user(conn, username="niamh", role="viewer")
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "niamh"))

    resp = client.post(path, json={"media_item_id": "100", "days": 7})

    assert resp.status_code == 403
    assert "admin" in resp.json()["message"]
    assert dict(conn.execute(_ROW, (action_id,)).fetchone()) == before
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
