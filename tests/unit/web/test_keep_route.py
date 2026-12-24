"""The Keep link of an email sent before eviction: its token is still verified, and its page keeps
nothing."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.config import Config
from mediaman.platform.crypto import generate_keep_token, validate_poster_token
from mediaman.platform.db import set_connection
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.keep import (
    _KEEP_GET_LIMITER,
)
from mediaman.web.routes.keep import router as keep_router
from tests.helpers.factories import insert_media_item, insert_scheduled_action

# Keep tokens in this file are minted with an isolated SECRET (not the
# conftest's ``secret_key``) so the test seam stays orthogonal to the rest
# of the suite — that means the local class ``_make_app`` methods cannot
# adopt the shared ``app_factory`` (which always uses the conftest secret).
SECRET = "a" * 64
_TEMPLATE_DIR = Path(mediaman.web.__file__).parent / "templates"


def _insert_media_item(conn: sqlite3.Connection, media_id: str = "mi1") -> None:
    insert_media_item(
        conn,
        id=media_id,
        title="Test",
        plex_rating_key="rk1",
        file_path="/f",
        file_size_bytes=0,
    )


def _insert_action(
    conn: sqlite3.Connection, media_id: str = "mi1", placeholder: str = "placeholder"
) -> int:
    execute_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    return insert_scheduled_action(
        conn,
        media_item_id=media_id,
        token=placeholder,
        execute_at=execute_at,
    )


def _make_keep_token(conn: sqlite3.Connection, media_id: str, action_id: int) -> str:
    import time

    token = generate_keep_token(
        media_item_id=media_id,
        action_id=action_id,
        expires_at=int(time.time()) + 86400 * 180,
        secret_key=SECRET,
    )
    conn.execute(
        "UPDATE scheduled_actions SET token=? WHERE id=?",
        (token, action_id),
    )
    conn.commit()
    return token


def _pictures(html: str) -> list[str]:
    """The addresses of the page's pictures: the poster, blurred behind it and beside the words."""
    return re.findall(
        r'<img [^>]*?src="([^"]+)"[^>]*referrerpolicy="no-referrer"[^>]*data-broken-on-error>', html
    )


def _shown(html: str) -> str:
    """The page with its spaces run together, and no tag around its days."""
    return " ".join(re.sub(r"</?time\b[^>]*>", "", html).split())


def _client(conn: sqlite3.Connection) -> TestClient:
    app = FastAPI()
    app.include_router(keep_router)
    app.state.config = Config(secret_key=SECRET)
    app.state.db = conn
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    set_connection(conn)
    return TestClient(app, raise_server_exceptions=True)


_RETIRED = "This link no longer keeps anything"


class TestKeepPage:
    def test_a_genuine_link_names_its_title_and_says_it_keeps_nothing(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        resp = _client(conn).get(f"/keep/{token}")

        assert resp.status_code == 200
        html = _shown(resp.text)
        assert _RETIRED in html and "<form" not in html
        assert "If <b>Test</b> ever goes, it can be asked for again" in html
        assert "an admin can keep it for good" in html

    def test_a_title_that_can_still_be_removed_is_not_said_to_be_staying(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert "only when a disk needs room" in html
        assert "going anywhere" not in html and "othing to keep" not in html

    def test_a_title_since_removed_is_not_said_to_be_staying(self, conn):
        token = _make_keep_token(conn, "gone", 1)
        audit_id = log_audit(conn, "gone", "evicted", "for:Quiet Engines")
        record_deleted_media(
            conn,
            audit_id,
            media_type="tv_season",
            tmdb_id=None,
            tvdb_id=7,
            season_number=2,
            title="The Long Coast",
        )
        conn.commit()

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert _RETIRED in html and "The Long Coast" not in html

    def test_a_link_of_a_title_nothing_is_known_of_says_it_keeps_nothing(self, conn):
        token = _make_keep_token(conn, "unknown", 1)

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert _RETIRED in html

    @pytest.mark.parametrize("token", ["badtoken", "x" * 5000])
    def test_a_forged_or_overlong_link_vouches_for_no_title(self, conn, token):
        resp = _client(conn).get(f"/keep/{token}")

        assert resp.status_code == 200
        assert _RETIRED in resp.text and "ever goes" not in resp.text

    def test_a_link_past_its_time_says_nothing_leaves_on_a_date(self, conn):
        _insert_media_item(conn)
        token = generate_keep_token(
            media_item_id="mi1", action_id=1, expires_at=1_700_000_000, secret_key=SECRET
        )

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert _RETIRED in html
        # Nothing on the page vouches for the link: it names no title.
        assert "Test" not in html

    def test_logged_out_the_poster_is_signed(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _client(conn).get(f"/keep/{token}").text

        behind, poster = _pictures(html)
        assert behind == poster
        path, _, query = poster.partition("?sig=")
        assert path == "/api/poster/rk1"
        payload = validate_poster_token(query, SECRET)
        assert payload is not None and payload["rk"] == "rk1"

    def test_the_page_says_nothing_of_the_household(self, conn):
        insert_media_item(
            conn,
            id="mi1",
            title="Test",
            plex_rating_key="rk1",
            file_path="/films/secret/f.mkv",
            file_size_bytes=12_240_656_794,
            added_at="2019-03-02T10:00:00+00:00",
            last_watched_at="2025-05-14T10:00:00+00:00",
        )
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _client(conn).get(f"/keep/{token}").text

        assert "Test" in html
        for private in ("2019", "2025", "11.4", "12240656794", "atched", "/films/secret"):
            assert private not in html, private

    @pytest.mark.parametrize(
        ("fields", "ref"),
        [
            ({"media_type": "movie", "plex_rating_key": "501"}, "/movie/test-501"),
            (
                {
                    "media_type": "tv_season",
                    "plex_rating_key": "777",
                    "show_rating_key": "88",
                    "show_title": "Harbour Lights",
                },
                "/show/harbour-lights-88",
            ),
        ],
        ids=["film", "season"],
    )
    def test_the_page_opens_mediaman_at_its_title(self, conn, fields, ref):
        insert_media_item(conn, id="mi1", title="Test", file_path="/f", **fields)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _client(conn).get(f"/keep/{token}").text

        assert re.search(rf'<a class="share-pill[^>]*href="{ref}"', html)

    def test_too_many_opens_are_asked_to_wait(self, conn):
        client = _client(conn)
        for _ in range(31):
            resp = client.get("/keep/badtoken")
        _KEEP_GET_LIMITER.reset()

        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "60"
