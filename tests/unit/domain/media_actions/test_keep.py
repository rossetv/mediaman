"""The shared keep service: who may keep, for how long, and what it records."""

from __future__ import annotations

import pytest

from mediaman.domain.media_actions.keep import KeepRefused, keep_item
from mediaman.web.repository.kept import KeepRow
from tests.helpers.factories import insert_media_item


@pytest.fixture
def movie(conn):
    insert_media_item(conn, id="m1", title="Quiet Engines")
    conn.commit()


def _keep(conn, duration="30 days", **kwargs):
    return keep_item(conn, "m1", duration, **{"user": "boss", "role": "admin", **kwargs})


def _rows(conn):
    return conn.execute(
        "SELECT action, snooze_duration, execute_at FROM scheduled_actions"
    ).fetchall()


def test_a_timed_keep_snoozes_the_title_and_audits_it(conn, movie):
    result = _keep(conn, "7 days")

    (row,) = _rows(conn)
    assert (row["action"], row["snooze_duration"]) == ("snoozed", "7 days")
    assert result.execute_at == row["execute_at"] and result.execute_at is not None
    audit = conn.execute("SELECT actor, detail FROM audit_log").fetchone()
    assert audit["actor"] == "boss" and audit["detail"] == "Kept for 7 days by admin (boss)"


def test_keep_forever_has_no_end_and_a_later_keep_replaces_it(conn, movie):
    _keep(conn, "forever")
    _keep(conn, "90 days")

    (row,) = _rows(conn)
    assert (row["action"], row["snooze_duration"]) == ("snoozed", "90 days")


def test_a_keep_for_ever_is_recorded_in_good_english(conn, movie):
    _keep(conn, "forever")

    detail = conn.execute("SELECT detail FROM audit_log").fetchone()["detail"]
    assert detail == "Kept forever by admin (boss)"


def test_the_door_it_came_through_is_in_the_history_line(conn, movie):
    _keep(conn, via="Claude (an app)")

    detail = conn.execute("SELECT detail FROM audit_log").fetchone()["detail"]
    assert detail.endswith("by admin (boss) via Claude (an app)")


def test_a_viewer_keeps_nothing(conn, movie):
    with pytest.raises(KeepRefused) as caught:
        _keep(conn, role="viewer")

    assert (caught.value.error, caught.value.status) == ("forbidden", 403)
    assert _rows(conn) == []


def test_a_duration_that_is_not_offered_is_refused(conn, movie):
    with pytest.raises(KeepRefused) as caught:
        _keep(conn, "1y")

    assert (caught.value.error, caught.value.status) == ("invalid_duration", 400)


def test_an_unknown_title_is_not_found(conn):
    with pytest.raises(KeepRefused) as caught:
        _keep(conn)

    assert (caught.value.error, caught.value.status) == ("not_found", 404)


def test_a_guarded_keep_refuses_when_the_keep_changed_since_it_was_read(conn, movie):
    _keep(conn, "7 days")

    with pytest.raises(KeepRefused) as caught:
        _keep(conn, "forever", guarded=True, read=KeepRow("protected_forever", None, None))

    assert caught.value.error == "keep_changed"
    assert _rows(conn)[0]["snooze_duration"] == "7 days"
