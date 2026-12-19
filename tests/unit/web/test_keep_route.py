"""The Keep link of an email sent before eviction: its token is still verified, and its page and
posts keep nothing."""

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
from mediaman.domain.scheduled_actions import (
    VerifiedKeepAction,
    lookup_verified_action,
    token_hash,
)
from mediaman.platform.crypto import generate_keep_token, validate_poster_token
from mediaman.platform.db import set_connection
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.keep import (
    _KEEP_GET_LIMITER,
    _KEEP_POST_LIMITER,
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
        "UPDATE scheduled_actions SET token=?, token_hash=? WHERE id=?",
        (token, token_hash(token), action_id),
    )
    conn.commit()
    return token


def _pictures(html: str) -> list[str]:
    """The addresses of the hero's wide picture, its fill and its poster."""
    return re.findall(
        r'<img class="watch-banner__[^"]*" src="([^"]+)"[^>]*referrerpolicy="no-referrer"'
        r"[^>]*data-broken-on-error>",
        html,
    )


def _shown(html: str) -> str:
    """The page with its spaces run together, and no tag around its days."""
    return " ".join(re.sub(r"</?time\b[^>]*>", "", html).split())


class TestLookupVerifiedAction:
    def test_valid_token_returns_row(self, conn):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, token, SECRET)

        assert row is not None
        assert row.media_item_id == "mi1"

    def test_invalid_hmac_returns_none(self, conn):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, "tampered_token", SECRET)

        assert row is None

    def test_missing_db_row_returns_none(self, conn):
        """Token validates but no matching scheduled_actions row exists."""
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)
        # Delete the action so DB lookup fails
        conn.execute("DELETE FROM scheduled_actions WHERE id=?", (action_id,))
        conn.commit()

        row = lookup_verified_action(conn, token, SECRET)

        assert row is None

    def test_payload_mismatch_rejected(self, conn):
        """Token with wrong action_id in payload is rejected even if HMAC is valid."""
        import time

        _insert_media_item(conn)
        _insert_media_item(conn, "mi2")
        action_id_1 = _insert_action(conn, "mi1", "placeholder1")
        action_id_2 = _insert_action(conn, "mi2", "placeholder2")
        # Build a token for action_id_1 but point it at action_id_2's row
        token_for_1 = generate_keep_token(
            media_item_id="mi1",
            action_id=action_id_1,
            expires_at=int(time.time()) + 86400,
            secret_key=SECRET,
        )
        # Store action_id_2's token in action_id_1's DB row — payload and row disagree
        token_for_2 = generate_keep_token(
            media_item_id="mi2",
            action_id=action_id_2,
            expires_at=int(time.time()) + 86400,
            secret_key=SECRET,
        )
        conn.execute("UPDATE scheduled_actions SET token=? WHERE id=?", (token_for_2, action_id_1))
        conn.commit()

        # Looking up token_for_1 finds the row (stored token differs) → None
        row = lookup_verified_action(conn, token_for_1, SECRET)

        assert row is None

    def test_wrong_secret_returns_none(self, conn):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, token, "b" * 64)

        assert row is None

    def test_returns_verified_keep_action_with_all_join_fields(self, conn):
        """lookup_verified_action returns a VerifiedKeepAction carrying both the
        scheduled_actions columns and the joined media_items display columns."""
        insert_media_item(
            conn,
            id="mi1",
            title="Some Show",
            media_type="tv",
            show_title="Some Show",
            season_number=2,
            plex_rating_key="rk-xyz",
            poster_path="/posters/abc.jpg",
            file_path="/f",
            file_size_bytes=1234,
        )
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, token, SECRET)

        assert isinstance(row, VerifiedKeepAction)
        # scheduled_actions side
        assert row.id == action_id
        assert row.media_item_id == "mi1"
        assert row.action == "scheduled_deletion"
        assert row.execute_at is not None
        assert row.token == token
        assert row.token_used == 0
        assert row.delete_status == "pending"
        assert row.token_hash == token_hash(token)
        # media_items side (the JOIN columns the route/template rely on)
        assert row.title == "Some Show"
        assert row.media_type == "tv"
        assert row.show_title == "Some Show"
        assert row.season_number == 2
        assert row.poster_path == "/posters/abc.jpg"
        assert row.file_size_bytes == 1234
        assert row.plex_rating_key == "rk-xyz"
        assert row.added_at  # NOT NULL in schema — always populated


class TestKeepLimiters:
    """GET and POST must have independent rate-limit counters."""

    def test_get_and_post_limiters_are_separate_objects(self):
        assert _KEEP_GET_LIMITER is not _KEEP_POST_LIMITER

    def test_exhausting_get_limiter_does_not_block_post_limiter(self):
        # Drain the GET limiter to its cap.
        test_ip = "10.99.0.1"
        while _KEEP_GET_LIMITER.check(test_ip):
            pass
        # GET is now exhausted for this IP.
        assert _KEEP_GET_LIMITER.check(test_ip) is False
        # POST limiter must still accept the same IP — counters are independent.
        assert _KEEP_POST_LIMITER.check(test_ip) is True


def _client(conn: sqlite3.Connection) -> TestClient:
    app = FastAPI()
    app.include_router(keep_router)
    app.state.config = Config(secret_key=SECRET)
    app.state.db = conn
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    set_connection(conn)
    return TestClient(app, raise_server_exceptions=True)


_HTML = {"accept": "text/html,application/xhtml+xml"}
_RETIRED = "This link no longer keeps anything"


def _unchanged(conn: sqlite3.Connection, action_id: int) -> bool:
    """Whether the row is as it was made, its token unused and nothing audited."""
    row = conn.execute(
        "SELECT action, token_used, snooze_duration FROM scheduled_actions WHERE id = ?",
        (action_id,),
    ).fetchone()
    used = conn.execute("SELECT COUNT(*) FROM keep_tokens_used").fetchone()[0]
    audited = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    return tuple(row) == ("scheduled_deletion", 0, None) and used == 0 and audited == 0


class TestKeepPage:
    def test_a_genuine_link_names_its_title_and_says_it_keeps_nothing(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        resp = _client(conn).get(f"/keep/{token}")

        assert resp.status_code == 200
        html = _shown(resp.text)
        assert _RETIRED in html and "anyone can download it again" in html
        assert "Test" in html
        assert "<form" not in html and "Leaving" not in html

    def test_a_link_whose_title_was_since_removed_still_names_it(self, conn):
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

        assert _RETIRED in html and "The Long Coast" in html and "Season 2" in html

    def test_a_link_of_a_title_nothing_is_known_of_says_it_keeps_nothing(self, conn):
        token = _make_keep_token(conn, "unknown", 1)

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert _RETIRED in html

    @pytest.mark.parametrize("token", ["badtoken", "x" * 5000])
    def test_a_forged_or_overlong_link_does_not_work(self, conn, token):
        resp = _client(conn).get(f"/keep/{token}")

        assert resp.status_code == 200
        assert "This link does not work any more" in resp.text
        assert _RETIRED not in resp.text

    def test_a_link_past_its_time_says_nothing_leaves_on_a_date(self, conn):
        _insert_media_item(conn)
        token = generate_keep_token(
            media_item_id="mi1", action_id=1, expires_at=1_700_000_000, secret_key=SECRET
        )

        html = _shown(_client(conn).get(f"/keep/{token}").text)

        assert "Nothing is deleted on a date any more" in html
        assert "anyone can download it again" in html
        # Nothing on the page vouches for the link: it names no title.
        assert "Test" not in html

    def test_logged_out_pictures_are_signed_and_the_poster_stands_in_for_the_wide_one(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _client(conn).get(f"/keep/{token}").text

        wide, fill, poster = _pictures(html)
        assert wide == f"{poster}&amp;kind=art" and fill == poster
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
            ({"media_type": "movie", "plex_rating_key": "rk1"}, "/login"),
        ],
        ids=["film", "season", "no usable key"],
    )
    def test_signing_in_from_the_page_leads_to_its_title(self, conn, fields, ref):
        insert_media_item(conn, id="mi1", title="Test", file_path="/f", **fields)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        html = _client(conn).get(f"/keep/{token}").text

        assert re.findall(r'href="([^"]*)">Sign in', html) == [ref]

    @pytest.mark.parametrize("role", ["admin", "viewer"])
    def test_someone_signed_in_is_never_told_to_sign_in(self, conn, authed_client, role):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))
        client = authed_client(_client(conn).app, conn)
        conn.execute("UPDATE admin_users SET role=? WHERE username='admin'", (role,))
        conn.commit()

        for page in (client.get(f"/keep/{token}"), client.get("/keep/badtoken")):
            assert "Sign in" not in page.text and "Open mediaman" in page.text

    def test_too_many_opens_are_asked_to_wait(self, conn):
        client = _client(conn)
        for _ in range(31):
            resp = client.get("/keep/badtoken")
        _KEEP_GET_LIMITER.reset()

        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "60"


class TestKeepPostsKeepNothing:
    def test_the_old_page_s_form_shows_the_page_and_changes_nothing(self, conn):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        resp = _client(conn).post(f"/keep/{token}", data={"duration": "30 days"}, headers=_HTML)

        assert resp.status_code == 410
        assert resp.headers["content-type"].startswith("text/html")
        assert _RETIRED in resp.text
        assert _unchanged(conn, action_id)

    def test_a_caller_that_is_no_page_is_told_in_the_envelope(self, conn):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        resp = _client(conn).post(f"/keep/{token}", data={"duration": "30 days"})

        assert resp.status_code == 410
        assert resp.json()["error"] == "keep_retired"
        assert _unchanged(conn, action_id)

    def test_an_admin_s_forever_keeps_nothing(self, conn, authed_client):
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)
        client = authed_client(_client(conn).app, conn)

        resp = client.post(f"/api/keep/{token}/forever")

        assert resp.status_code == 410
        assert _unchanged(conn, action_id)

    def test_forever_still_asks_for_an_admin(self, conn):
        _insert_media_item(conn)
        token = _make_keep_token(conn, "mi1", _insert_action(conn))

        assert _client(conn).post(f"/api/keep/{token}/forever").status_code == 401


class TestKeepTokenHash:
    """Token hash helpers and insert-only-hash logic."""

    def test_lookup_verified_action_returns_row_when_token_matches(self, conn):
        """lookup_verified_action must return the row when HMAC is valid and conditions are met."""
        _insert_media_item(conn)
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, token, SECRET)
        assert row is not None
        assert row.id == action_id

    def test_lookup_verified_action_returns_verified_keep_action_with_join_fields(self, conn):
        """lookup_verified_action returns a VerifiedKeepAction whose media_items display
        columns are populated via the JOIN."""
        insert_media_item(
            conn,
            id="mi1",
            title="Joined Title",
            media_type="movie",
            plex_rating_key="rk-join",
            poster_path="/p/join.jpg",
            file_path="/f",
            file_size_bytes=999,
        )
        action_id = _insert_action(conn)
        token = _make_keep_token(conn, "mi1", action_id)

        row = lookup_verified_action(conn, token, SECRET)

        assert isinstance(row, VerifiedKeepAction)
        assert row.id == action_id
        assert row.media_item_id == "mi1"
        assert row.token_hash == token_hash(token)
        # media_items columns attached by the JOIN
        assert row.title == "Joined Title"
        assert row.media_type == "movie"
        assert row.poster_path == "/p/join.jpg"
        assert row.file_size_bytes == 999
        assert row.plex_rating_key == "rk-join"

    def test_lookup_verified_action_returns_none_for_wrong_secret(self, conn):
        import time as _time

        from mediaman.platform.crypto import generate_keep_token

        _insert_media_item(conn)
        action_id = _insert_action(conn)
        # Mint a token with a different secret — HMAC check must reject it
        wrong_token = generate_keep_token(
            media_item_id="mi1",
            action_id=action_id,
            expires_at=int(_time.time()) + 86400,
            secret_key="b" * 64,
        )
        row = lookup_verified_action(conn, wrong_token, SECRET)
        assert row is None
