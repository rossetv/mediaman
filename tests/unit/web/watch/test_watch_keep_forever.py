"""Keep forever from Watch, an admin's choice, and its Undo putting the deletion back."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.web.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import browse_api
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
ROW_SQL = "SELECT * FROM scheduled_actions WHERE id = ?"


@pytest.fixture
def client(app_factory, conn, monkeypatch):
    monkeypatch.setattr(browse_api, "now_utc", lambda: NOW)
    browse_api._KEEP_LIMITER.reset()
    browse_api._UNDO.clear()
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="root", role="admin")
    insert_media_item(conn, id="100", plex_rating_key="100", title="Glasshouse")
    app = app_factory(browse_api.router, conn=conn)
    test_client = TestClient(app)
    test_client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "root"))
    return test_client


@pytest.fixture
def action_id(conn) -> int:
    return insert_scheduled_action(
        conn,
        media_item_id="100",
        execute_at=(NOW + timedelta(days=2)).isoformat(),
        token="tok-100",
    )


def _row(conn, action_id: int) -> dict:
    return dict(conn.execute(ROW_SQL, (action_id,)).fetchone())


def _keep_forever(client):
    return client.post("/api/watch/keep", json={"media_item_id": "100", "days": "forever"})


def _undo(client):
    return client.post("/api/watch/unkeep", json={"media_item_id": "100"})


def test_an_admin_keeps_forever_and_history_names_them(client, conn, action_id):
    resp = _keep_forever(client)

    assert resp.status_code == 200
    assert resp.json()["undo"] is True
    assert resp.json()["keep"]["action"] == "protected_forever"
    assert _row(conn, action_id)["action"] == "protected_forever"
    audit = conn.execute("SELECT action, detail, actor FROM audit_log").fetchone()
    assert tuple(audit) == ("kept", "Kept forever by root", "root")


def test_undo_after_forever_puts_the_deletion_back_as_it_was(client, conn, action_id):
    before = _row(conn, action_id)
    _keep_forever(client)

    resp = _undo(client)

    assert resp.status_code == 200
    assert _row(conn, action_id) == before


def test_a_viewer_cannot_keep_forever(client, conn, action_id):
    insert_admin_user(conn, username="aoife", role="viewer")
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    resp = _keep_forever(client)

    assert resp.status_code == 400
    assert _row(conn, action_id)["action"] == "scheduled_deletion"


@pytest.mark.parametrize("role", ["viewer", "admin"])
def test_only_the_admin_who_kept_forever_can_undo(client, conn, action_id, role):
    _keep_forever(client)
    insert_admin_user(conn, username="niamh", role=role)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "niamh"))

    resp = _undo(client)

    assert resp.status_code == 409
    assert _row(conn, action_id)["action"] == "protected_forever"


def test_undo_after_its_window_leaves_the_forever_keep(client, conn, action_id, monkeypatch):
    _keep_forever(client)
    kept = _row(conn, action_id)
    monkeypatch.setattr(
        browse_api, "now_utc", lambda: NOW + browse_api.UNDO_WINDOW + timedelta(seconds=1)
    )

    resp = _undo(client)

    assert resp.status_code == 409
    assert _row(conn, action_id) == kept


def test_undo_leaves_a_forever_keep_changed_since_alone(client, conn, action_id):
    _keep_forever(client)
    # Changed to a timed keep elsewhere, with the date left as it was.
    conn.execute(
        "UPDATE scheduled_actions SET action = 'snoozed', snooze_duration = '7 days' WHERE id = ?",
        (action_id,),
    )
    conn.commit()
    changed = _row(conn, action_id)

    resp = _undo(client)

    assert resp.status_code == 409
    assert _row(conn, action_id) == changed


def test_undo_leaves_a_newer_forever_keep_of_the_same_date_alone(client, conn, action_id):
    _keep_forever(client)
    # Kept forever again a minute later, elsewhere, on the same row and date.
    conn.execute(
        "UPDATE scheduled_actions SET snoozed_at = ? WHERE id = ?",
        ((NOW + timedelta(minutes=1)).isoformat(), action_id),
    )
    conn.commit()
    newer = _row(conn, action_id)

    resp = _undo(client)

    assert resp.status_code == 409
    assert _row(conn, action_id) == newer
