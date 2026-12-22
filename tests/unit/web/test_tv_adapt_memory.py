"""What a TV remembers about adapting: its last smooth quality and the User-Agent HEVC failed on."""

from __future__ import annotations

import pytest

from mediaman.platform.db.connection import _add_missing_columns
from mediaman.web.repository import tv as repo


@pytest.fixture
def tv_id(conn):
    conn.execute(
        "INSERT INTO tvs (kind, name, address, created_at) VALUES ('older', 'old', '192.0.2.7', '2020')"
    )
    conn.commit()
    return conn.execute("SELECT id FROM tvs").fetchone()[0]


def test_memory_starts_empty_then_holds_the_last_step_and_can_be_cleared(conn, tv_id):
    assert repo.adapt_quality(conn, tv_id) is None
    repo.set_adapt_quality(conn, tv_id, "720p-2000")
    assert repo.adapt_quality(conn, tv_id) == "720p-2000"
    repo.set_adapt_quality(conn, tv_id, None)
    assert repo.adapt_quality(conn, tv_id) is None


def test_hevc_is_allowed_until_marked_off_for_that_user_agent(conn, tv_id):
    assert repo.hevc_allowed(conn, tv_id, "ua-1")
    repo.mark_hevc_off(conn, tv_id, "ua-1")
    assert not repo.hevc_allowed(conn, tv_id, "ua-1")
    assert not repo.hevc_allowed(conn, tv_id, "ua-1")


def test_a_changed_user_agent_allows_hevc_again_and_clears_the_mark(conn, tv_id):
    repo.mark_hevc_off(conn, tv_id, "ua-1")
    assert repo.hevc_allowed(conn, tv_id, "ua-2")
    assert conn.execute("SELECT hevc_off_ua FROM tvs").fetchone()[0] is None
    assert repo.hevc_allowed(conn, tv_id, "ua-1")


def test_an_empty_user_agent_neither_clears_nor_replaces_a_mark(conn, tv_id):
    repo.mark_hevc_off(conn, tv_id, "ua-1")
    assert not repo.hevc_allowed(conn, tv_id, "")
    repo.mark_hevc_off(conn, tv_id, "")
    assert not repo.hevc_allowed(conn, tv_id, "ua-1")


def test_an_empty_user_agent_leaves_an_unmarked_tv_unmarked(conn, tv_id):
    repo.mark_hevc_off(conn, tv_id, "")
    assert conn.execute("SELECT hevc_off_ua FROM tvs").fetchone()[0] is None


def test_an_older_table_gains_both_columns(conn):
    conn.execute("ALTER TABLE tvs DROP COLUMN adapt_quality")
    conn.execute("ALTER TABLE tvs DROP COLUMN hevc_off_ua")
    _add_missing_columns(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tvs)")}
    assert {"adapt_quality", "hevc_off_ua"} <= cols
