"""The one-time upgrade from calendar deletion: what it calls off, keeps and sets."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mediaman.domain.eviction.upgrade import run_upgrade
from tests.helpers.factories import insert_media_item, insert_scheduled_action, insert_settings


@pytest.fixture(autouse=True)
def _delete_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))


def _old_install(conn, **settings):
    """An install that has run before: one title, so it is no fresh one."""
    insert_media_item(conn, id="m1", plex_rating_key="m1")
    insert_settings(conn, **settings)


def _schedule(conn, media_id, **fields):
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action=fields.pop("action", "scheduled_deletion"),
        token=f"tok-{media_id}",
        execute_at=fields.pop("execute_at", "2020-01-01T00:00:00+00:00"),
        token_used=fields.pop("token_used", False),
        **fields,
    )


def _actions(conn):
    return [
        (r["media_item_id"], r["action"])
        for r in conn.execute("SELECT media_item_id, action FROM scheduled_actions ORDER BY id")
    ]


def _meta(conn, key):
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def _mode(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = 'eviction_mode'").fetchone()
    return None if row is None else row["value"]


def _called_off(conn):
    rows = conn.execute("SELECT detail FROM audit_log WHERE action = 'deletions_called_off'")
    return [r["detail"] for r in rows]


def test_pending_deletions_are_called_off_with_one_history_line_and_keeps_stay(conn):
    _old_install(conn)
    for media_id in ("a", "b", "c"):
        insert_media_item(conn, id=media_id, plex_rating_key=media_id)
    _schedule(conn, "a")
    _schedule(conn, "b", execute_at="2099-01-01T00:00:00+00:00")
    _schedule(conn, "c", action="protected_forever", execute_at=None, token_used=True)
    _schedule(conn, "m1", action="snoozed", execute_at="2099-01-01T00:00:00+00:00")

    run_upgrade(conn)

    assert _actions(conn) == [("c", "protected_forever"), ("m1", "snoozed")]
    assert _called_off(conn) == ["2"]


def test_no_history_line_when_nothing_was_pending(conn):
    _old_install(conn)

    run_upgrade(conn)

    assert _called_off(conn) == []
    assert _meta(conn, "upgrade_notice") == "pending"


def _removed(conn, media_id, *files, left=()):
    """Record that the deletion of *media_id* took *files* (the title tracks them and *left*)."""
    tracked = [{"path": path, "size": 4} for path in (*files, *left)]
    record = {"paths": list(files), "bytes": 4 * len(files), "sizes": {}, "left": list(left)}
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, file_path = '/m/x' WHERE id = ?",
        (json.dumps(tracked), media_id),
    )
    conn.execute(
        "UPDATE scheduled_actions SET removed_files = ? WHERE media_item_id = ?",
        (json.dumps(record), media_id),
    )
    conn.commit()


def test_a_deletion_that_took_all_its_files_is_booked_as_deleted_and_one_part_done_is_not(conn):
    _old_install(conn)
    for media_id in ("whole", "part"):
        insert_media_item(conn, id=media_id, plex_rating_key=media_id, title=media_id)
        _schedule(conn, media_id)
    _removed(conn, "whole", "/m/a.mkv", "/m/b.mkv")
    _removed(conn, "part", "/m/c.mkv", left=("/m/d.mkv",))

    run_upgrade(conn)

    booked = conn.execute(
        "SELECT media_item_id, action, space_reclaimed_bytes FROM audit_log "
        "WHERE action IN ('deleted', 'evicted') ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in booked] == [("whole", "deleted", 8), ("part", "deleted", 4)]
    assert _actions(conn) == []


@pytest.mark.parametrize(
    "settings",
    [{}, {"radarr_url": "http://radarr", "radarr_api_key": "key"}, {"dry_run": "true"}],
    ids=["no_arr", "arr_and_cleanup_on", "dry_run"],
)
def test_the_upgrade_turns_eviction_on_for_nobody(conn, settings):
    _old_install(conn, **settings)

    run_upgrade(conn)

    assert _mode(conn) == "off"


@pytest.mark.parametrize("mode", ["on", "off"])
def test_a_mode_already_saved_is_kept(conn, mode):
    _old_install(conn, eviction_mode=mode)

    run_upgrade(conn)

    assert _mode(conn) == mode


def test_a_saved_trial_mode_becomes_off_on_every_run(conn):
    _old_install(conn, eviction_mode="trial")

    run_upgrade(conn)
    assert _mode(conn) == "off"

    conn.execute("UPDATE settings SET value = 'trial' WHERE key = 'eviction_mode'")
    conn.commit()
    run_upgrade(conn)
    assert _mode(conn) == "off"


def test_it_runs_once(conn):
    _old_install(conn)
    _schedule(conn, "m1")
    run_upgrade(conn)
    conn.execute("DELETE FROM settings WHERE key = 'eviction_mode'")
    conn.execute("DELETE FROM eviction_meta WHERE key = 'upgrade_notice'")
    conn.commit()
    _schedule(conn, "m1")

    run_upgrade(conn)

    assert _actions(conn) == [("m1", "scheduled_deletion")]
    assert _called_off(conn) == ["1"]
    assert _mode(conn) == "off"
    assert _meta(conn, "upgrade_notice") is None


def test_a_fresh_install_gets_no_notice_and_no_history_line(conn):
    run_upgrade(conn)

    assert _meta(conn, "upgrade_notice") is None
    assert _meta(conn, "upgrade_done") == "1"
    assert _mode(conn) == "off"
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_an_install_with_cleanup_settings_but_no_media_is_not_fresh(conn):
    insert_settings(conn, grace_days="7")

    run_upgrade(conn)

    assert _meta(conn, "upgrade_notice") == "pending"


def test_an_upgrade_that_dies_after_calling_off_keeps_its_history_line_when_run_again(
    conn, monkeypatch
):
    from mediaman.domain.eviction import upgrade

    _old_install(conn)
    _schedule(conn, "m1")

    def dies(_conn, _mode):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(upgrade, "_set_mode_if_unset", dies)
        with pytest.raises(sqlite3.OperationalError):
            run_upgrade(conn)
    run_upgrade(conn)

    assert _called_off(conn) == ["1"]
    assert _actions(conn) == []


_RADARR = {"radarr_url": "http://radarr", "radarr_api_key": "k"}
_SONARR = {"sonarr_url": "http://sonarr", "sonarr_api_key": "k"}


@pytest.mark.parametrize(
    ("upgraded", "settings", "switched_on", "mode"),
    [
        (True, _RADARR, False, "on"),
        (True, _SONARR, False, "on"),
        (True, {}, True, "on"),
        (True, {}, False, "off"),
        (True, {**_RADARR, "eviction_mode": "off"}, True, "off"),
        (False, {}, False, "off"),
    ],
)
def test_only_an_install_that_was_evicting_with_no_mode_stored_goes_on_evicting(
    conn, upgraded, settings, switched_on, mode
):
    if upgraded:
        conn.execute("INSERT INTO eviction_meta (key, value) VALUES ('upgrade_done', '1')")
    insert_settings(conn, **settings)
    if switched_on:
        conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', '2026')")
    conn.commit()

    run_upgrade(conn)

    assert _mode(conn) == mode


def test_a_new_install_that_later_saves_an_app_still_does_not_evict(conn):
    run_upgrade(conn)
    insert_settings(conn, **_RADARR)

    run_upgrade(conn)

    assert _mode(conn) == "off"
