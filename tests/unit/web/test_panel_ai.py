"""What the AI page reads from the server beside the settings."""

from __future__ import annotations

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.shared.time import now_utc
from mediaman.web.routes.panes import router
from tests.helpers.factories import insert_settings


@pytest.fixture
def app(app_factory, conn, templates_stub):
    return app_factory(router, conn=conn, state_extras={"templates": templates_stub})


def _pick(conn, username: str, title: str, tmdb_id: int) -> None:
    conn.execute(
        "INSERT INTO user_picks (username, batch_id, title, media_type, tmdb_id, reason,"
        " poster_url, created_at) VALUES (?, ?, ?, 'movie', ?, 'Because', ?, ?)",
        (
            username,
            now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
            title,
            tmdb_id,
            "https://image.tmdb.org/t/p/w500/abc.jpg",
            now_utc().isoformat(),
        ),
    )
    conn.commit()


def test_the_overview_holds_three_of_the_admin_s_own_picks_and_the_month(
    app, authed_client, conn
) -> None:
    client = authed_client(app, conn)
    me = conn.execute("SELECT username FROM admin_users").fetchone()[0]
    for n, title in enumerate(["Monsoon Hotel", "Moth Season", "Low Tide", "Paper Harbour"]):
        _pick(conn, me, title, 100 + n)
    create_user(conn, "bob", "Correct-Horse-9-battery", enforce_policy=False, role="viewer")
    _pick(conn, "bob", "Somebody Else’s", 900)
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 4, 1.5)",
        (now_utc().strftime("%Y-%m"),),
    )
    insert_settings(conn, openai_search_model="")

    body = client.get("/api/panel/ai").json()

    assert body["you"] == me
    assert [p["title"] for p in body["picks"]] == ["Monsoon Hotel", "Moth Season", "Low Tide"]
    assert body["picks"][0]["poster"] == "/api/watch/img/tmdb/w342/abc.jpg"
    assert body["spent"] == 1.5 and body["usage"]["openai"]["calls"] == 4
    assert body["search_follows_picks"] is True
    assert body["refused"] == {"openai": False, "anthropic": False}


def test_a_viewer_is_refused_the_overview(app, viewer_client, conn) -> None:
    assert viewer_client(app, conn).get("/api/panel/ai").status_code == 403
