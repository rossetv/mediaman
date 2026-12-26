"""Keeping a title asks an admin for nothing; making a keep end sooner asks for a touch."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_media_item

_ORIGIN = {"origin": "http://testserver"}
_FILM = "/api/media/100/keep"
_SHOW = "/api/show/500/keep"


@pytest.fixture
def admin(conn):
    """An admin with a passkey for the site, signed in, with no touch."""
    set_connection(conn)
    create_user(conn, "amy", "password1234", enforce_policy=False)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', 'https://media.example.com', 0, '2026')"
    )
    conn.execute(
        "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
        " created_at) SELECT 'p', id, x'01', x'00', 'media.example.com', 'iPhone', '2026'"
        " FROM admin_users"
    )
    conn.commit()
    insert_media_item(conn, id="100", plex_rating_key="100", title="Copperline")
    for season, key in ((1, "501"), (2, "502")):
        insert_media_item(
            conn,
            id=key,
            plex_rating_key=key,
            title=f"Season {season}",
            show_title="Night Shift",
            media_type="tv_season",
            season_number=season,
            show_rating_key="500",
        )
    client = TestClient(create_app())
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))
    return client


def _film(admin, duration, **read):
    return admin.post(_FILM, data={"duration": duration, **read}, headers=_ORIGIN)


def _show(admin, duration, *seasons):
    body = {"duration": duration, "season_ids": list(seasons)}
    return admin.post(_SHOW, json=body, headers=_ORIGIN)


def _asked(resp):
    return (resp.status_code, resp.json().get("error")) == (403, "reauth_required")


def _touch(admin, conn):
    grant_recent_reauth(conn, admin.cookies[HOST_SESSION_COOKIE], "amy", method="passkey")


def _keeps(conn):
    rows = conn.execute(
        "SELECT media_item_id, snooze_duration FROM scheduled_actions ORDER BY media_item_id"
    )
    return [tuple(row) for row in rows]


def test_a_film_is_kept_longer_or_as_long_unasked_and_shorter_only_after_a_touch(admin, conn):
    assert [_film(admin, d).status_code for d in ("30 days", "30 days", "90 days")] == [200] * 3

    assert _asked(_film(admin, "7 days"))
    assert _keeps(conn) == [("100", "90 days")]
    assert _film(admin, "forever").status_code == 200
    assert _asked(_film(admin, "90 days"))
    assert _film(admin, "forever").status_code == 200

    _touch(admin, conn)
    assert _film(admin, "7 days").status_code == 200
    assert _keeps(conn) == [("100", "7 days")]


def test_a_keep_that_is_no_longer_the_one_read_is_refused_with_nothing_to_confirm(admin):
    _film(admin, "forever")

    resp = _film(admin, "7 days", read_action="none")

    assert (resp.status_code, resp.json()["error"]) == (409, "keep_changed")


@pytest.mark.parametrize("seasons", [("501", "502"), ("502",)])
def test_a_show_keep_that_would_end_sooner_asks(admin, conn, seasons):
    assert _show(admin, "90 days", "501").status_code == 200
    assert _show(admin, "90 days", "501").status_code == 200

    assert _asked(_show(admin, "30 days", *seasons))
    assert _keeps(conn) == [("501", "90 days")]

    _touch(admin, conn)
    assert _show(admin, "30 days", *seasons).status_code == 200


def test_a_listed_season_s_own_keep_is_not_cut_short_unasked(admin, conn):
    admin.post("/api/media/502/keep", data={"duration": "forever"}, headers=_ORIGIN)

    assert _asked(_show(admin, "90 days", "501", "502"))
    assert _show(admin, "90 days", "501").status_code == 200
    assert _keeps(conn) == [("501", "90 days"), ("502", "forever")]
