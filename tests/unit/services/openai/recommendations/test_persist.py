"""Tests for mediaman.services.openai.recommendations.persist."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.db import init_db
from mediaman.services.openai.recommendations import user_picks
from mediaman.services.openai.recommendations.persist import prune_old_picks, store_batch
from tests.helpers.factories import insert_suggestion, insert_user_pick

NOW = datetime(2026, 5, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(db_path, freezer):
    freezer.move_to(NOW)
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('amy', 'x', '2020', 'viewer')"
    )
    conn.commit()
    yield conn
    conn.close()


def _pick(title: str) -> dict:
    return {"title": title, "media_type": "movie", "reason": f"A story of {title}."}


class TestStoreBatch:
    def test_a_failure_part_way_stores_none_of_the_batch(self, conn):
        insert_user_pick(conn, "amy", title="Earlier", batch_id="2026-05-01")
        run = user_picks.start_run(conn, "amy", "scan", NOW)
        broken = _pick("Second")
        broken.pop("media_type")

        with pytest.raises(KeyError):
            store_batch(conn, [_pick("First"), broken], NOW, username="amy", run_id=run)

        titles = [r["title"] for r in conn.execute("SELECT title FROM user_picks")]
        assert titles == ["Earlier"]


class TestPrune:
    def test_old_shared_picks_age_out_and_the_rest_stay(self, conn):
        insert_suggestion(conn, title="Long Gone", batch_id="2026-01-01")
        insert_suggestion(conn, title="Still Here", batch_id="2026-05-01")

        prune_old_picks(conn)

        titles = [r["title"] for r in conn.execute("SELECT title FROM suggestions")]
        assert titles == ["Still Here"]
