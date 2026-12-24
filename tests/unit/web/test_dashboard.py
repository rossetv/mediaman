"""The storage panel's smaller endpoints and the reads under them: the reclaimed total,
the redownload window, and the media folder's cached reading."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

from fastapi.templating import Jinja2Templates

from tests.helpers.factories import insert_audit_log


class TestReclaimedTotal:
    def test_the_total_counts_what_was_evicted_and_what_an_admin_deleted(self, conn):
        from mediaman.web.repository.dashboard import sum_reclaimed_bytes

        insert_audit_log(conn, media_item_id="a", action="deleted", space_reclaimed_bytes=100)
        insert_audit_log(conn, media_item_id="b", action="evicted", space_reclaimed_bytes=200)
        insert_audit_log(conn, media_item_id="c", action="evicted_trial", space_reclaimed_bytes=400)

        assert sum_reclaimed_bytes(conn) == 300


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
