"""A TV paired to an admin keeps nothing: it is told so, and the deletion row stays."""

# The fixtures of the TV tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from datetime import timedelta

from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_scheduled_action
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app, fresh_requests, library  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401


def test_a_tv_paired_to_an_admin_is_told_there_is_nothing_to_keep(tv, home, library, conn):
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'amy'")
    action_id = insert_scheduled_action(
        conn, media_item_id="101", execute_at=(now_utc() + timedelta(days=3)).isoformat()
    )
    conn.commit()
    row_sql = "SELECT * FROM scheduled_actions WHERE id = ?"
    before = dict(conn.execute(row_sql, (action_id,)).fetchone())

    for path, body in (
        ("app/keep", {"media_item_id": "101", "days": 7}),
        ("app/unkeep", {"media_item_id": "101"}),
    ):
        resp = tv.post(path, body)
        assert (resp.status_code, resp.json()["error"]) == (410, "keep_retired")
    assert dict(conn.execute(row_sql, (action_id,)).fetchone()) == before
