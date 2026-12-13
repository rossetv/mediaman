"""The storage panel's smaller endpoints and the reads under them: the reclaimed total and
chart, the redownload window, and the media folder's cached reading."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.web.routes.dashboard import router as dashboard_router
from tests.helpers.factories import insert_audit_log


class TestReclaimedTotal:
    def test_the_total_counts_what_was_evicted_and_what_an_admin_deleted(self, conn):
        from mediaman.web.repository.dashboard import sum_reclaimed_bytes

        insert_audit_log(conn, media_item_id="a", action="deleted", space_reclaimed_bytes=100)
        insert_audit_log(conn, media_item_id="b", action="evicted", space_reclaimed_bytes=200)
        insert_audit_log(conn, media_item_id="c", action="evicted_trial", space_reclaimed_bytes=400)

        assert sum_reclaimed_bytes(conn) == 300


class TestApiDashboardReclaimedChart:
    def test_chart_counts_evictions_with_deletions(self, app_factory, authed_client, conn):
        client = authed_client(app_factory(dashboard_router, conn=conn), conn)
        now = datetime.now(UTC)
        for action, space in (("deleted", 100), ("evicted", 200), ("evicted_trial", 400)):
            insert_audit_log(
                conn, action=action, space_reclaimed_bytes=space, created_at=now, media_item_id="m"
            )

        weeks = client.get("/api/dashboard/reclaimed-chart").json()["weeks"]

        assert [w["reclaimed_bytes"] for w in weeks] == [300]

    def test_chart_requires_auth(self, app_factory, conn):
        app = app_factory(dashboard_router, conn=conn)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.get("/api/dashboard/reclaimed-chart")
        assert resp.status_code == 401

    def test_chart_empty(self, app_factory, authed_client, conn):
        app = app_factory(dashboard_router, conn=conn)
        client = authed_client(app, conn)
        resp = client.get("/api/dashboard/reclaimed-chart")
        assert resp.status_code == 200
        assert resp.json() == {"weeks": []}

    def test_chart_aggregates_by_week(self, app_factory, authed_client, conn):
        app = app_factory(dashboard_router, conn=conn)
        client = authed_client(app, conn)
        # Two deletions in the same week
        now = datetime.now(UTC)
        for space in (100, 200):
            insert_audit_log(
                conn,
                media_item_id=f"m-{space}",
                action="deleted",
                space_reclaimed_bytes=space,
                created_at=now,
            )
        resp = client.get("/api/dashboard/reclaimed-chart")
        assert resp.status_code == 200
        weeks = resp.json()["weeks"]
        assert len(weeks) == 1
        assert weeks[0]["reclaimed_bytes"] == 300
        assert re.match(r"\d{4}-W\d{2}", weeks[0]["week"])
        assert isinstance(weeks[0]["reclaimed"], str)


class TestFetchRedownloadAuditRowsBounded:
    """fetch_redownload_audit_rows must bound its scan to a recent window so
    the dashboard render does not load an ever-growing audit_log into memory."""

    def test_recent_redownload_is_returned(self, conn):
        from mediaman.web.repository.dashboard import fetch_redownload_audit_rows

        insert_audit_log(
            conn,
            media_item_id="recent",
            action="re_downloaded",
            created_at=datetime.now(UTC) - timedelta(days=30),
        )

        rows = fetch_redownload_audit_rows(conn)
        assert {row.media_item_id for row in rows} == {"recent"}

    def test_redownload_older_than_window_is_excluded(self, conn):
        from mediaman.web.repository.dashboard import (
            _REDOWNLOAD_WINDOW_DAYS,
            fetch_redownload_audit_rows,
        )

        insert_audit_log(
            conn,
            media_item_id="ancient",
            action="re_downloaded",
            created_at=datetime.now(UTC) - timedelta(days=_REDOWNLOAD_WINDOW_DAYS + 5),
        )
        insert_audit_log(
            conn,
            media_item_id="fresh",
            action="downloaded",
            created_at=datetime.now(UTC) - timedelta(days=1),
        )

        media_ids = {row.media_item_id for row in fetch_redownload_audit_rows(conn)}
        assert "fresh" in media_ids
        assert "ancient" not in media_ids


_TEMPLATE_DIR = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates"
_AWKWARD_TEXT = """He said "Hi" & it's <b>bold</b>"""


class _AdminData(HTMLParser):
    """Collect what every element's ``data-admin`` holds."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[object] = []

    def handle_starttag(self, tag, attrs):
        if value := dict(attrs).get("data-admin"):
            self.found.append(json.loads(value))


class TestJsonDataAttributesRoundTrip:
    """Values encoded with tojson in data-* attributes must reach the JS intact."""

    def test_a_card_s_keep_and_delete_carry_values_with_quotes(self):
        env = Jinja2Templates(directory=str(_TEMPLATE_DIR)).env
        admin = {"id": _AWKWARD_TEXT, "title": _AWKWARD_TEXT, "delete": {"show_rk": _AWKWARD_TEXT}}
        html = env.get_template("_watch_card.html").module.card(  # type: ignore[attr-defined]
            {"title": "Dune", "href": "/watch/movie/1", "leaving_days": None, "admin": admin}
        )

        parser = _AdminData()
        parser.feed(str(html))
        assert parser.found == [admin]


class TestReclaimedChartIsoWeeks:
    def test_new_year_week_is_one_bucket_and_labels_sort_across_years(self, conn):
        from mediaman.web.repository.dashboard import fetch_reclaimed_chart

        # Mon 30 Dec 2024 and Wed 1 Jan 2025 are both ISO week 2025-W01.
        for day, size in (("2024-12-30", 1), ("2025-01-01", 2), ("2025-01-08", 4)):
            insert_audit_log(
                conn,
                action="deleted",
                space_reclaimed_bytes=size,
                created_at=f"{day}T10:00:00+00:00",
            )

        weeks = fetch_reclaimed_chart(conn, limit=12)

        assert [(w.week, w.reclaimed_bytes) for w in weeks] == [
            ("2025-W02", 4),
            ("2025-W01", 3),
        ]


class TestCachedDiskUsage:
    def _setup(self, monkeypatch):
        from mediaman.web.routes.dashboard import _data

        clock = [1000.0]
        calls: list[str] = []

        def fake_usage(key):
            calls.append(key)
            return {"total_bytes": len(calls)}

        monkeypatch.setattr(_data.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(_data, "get_aggregate_disk_usage", fake_usage)
        monkeypatch.setattr(_data, "_disk_usage_cache", {})
        return _data, clock, calls

    def test_value_is_cached_within_the_ttl(self, monkeypatch):
        data, clock, calls = self._setup(monkeypatch)
        data._cached_disk_usage("/m")
        clock[0] += 29
        data._cached_disk_usage("/m")
        assert len(calls) == 1

    def test_value_is_recomputed_after_the_ttl(self, monkeypatch):
        data, clock, calls = self._setup(monkeypatch)
        data._cached_disk_usage("/m")
        clock[0] += 31
        assert data._cached_disk_usage("/m") == {"total_bytes": 2}

    def test_expired_value_is_recomputed_once_not_on_every_render(self, monkeypatch):
        data, clock, calls = self._setup(monkeypatch)
        data._cached_disk_usage("/m")
        clock[0] += 31
        data._cached_disk_usage("/m")
        data._cached_disk_usage("/m")
        data._cached_disk_usage("/m")
        assert len(calls) == 2
