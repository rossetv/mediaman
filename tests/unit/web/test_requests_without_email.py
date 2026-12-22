"""A signed-in person with no email still has their request noted, for the email they add."""

from __future__ import annotations

from mediaman.web.repository.library_api import record_redownload
from mediaman.web.repository.season_requests import ShowIds, record_season


def _notices(conn) -> list[tuple]:
    rows = conn.execute("SELECT email, username, season_number FROM download_notifications")
    return [tuple(r) for r in rows]


def test_a_season_asked_for_with_no_email_is_noted_for_the_asker(conn):
    show = ShowIds(tmdb_id=7, tvdb_id=70, titles=("Glass Coast",))

    record_season(
        conn,
        show,
        title="Glass Coast",
        number=2,
        actor="amy",
        email=None,
        added=True,
        was_removed=False,
    )

    assert _notices(conn) == [("", "amy", 2)]


def test_a_redownload_asked_for_with_no_email_is_noted_for_the_asker(conn):
    record_redownload(
        conn,
        audit_id="Dune",
        audit_detail="Re-downloaded 'Dune' by amy",
        actor="amy",
        email=None,
        title="Dune",
        media_type="movie",
        service="radarr",
        tmdb_id=42,
    )

    assert _notices(conn) == [("", "amy", None)]
