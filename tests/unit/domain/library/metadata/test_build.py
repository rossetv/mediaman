"""Building a Plex client from settings."""

from __future__ import annotations

from mediaman.domain.library.metadata.build import build_plex_from_db
from tests.helpers.factories import insert_settings


def test_none_without_a_token(conn):
    insert_settings(conn, plex_url="http://plex.local", encrypted=0, updated_at="2026-01-01")
    assert build_plex_from_db(conn, "k") is None


def test_a_client_with_url_and_token(conn, monkeypatch):
    made = []
    monkeypatch.setattr(
        "mediaman.domain.library.metadata.plex.PlexClient",
        lambda url, token: made.append((url, token)) or "client",
    )
    insert_settings(conn, plex_url="http://plex.local", encrypted=0, updated_at="2026-01-01")
    insert_settings(conn, plex_token="t", encrypted=0, updated_at="2026-01-01")
    assert build_plex_from_db(conn, "k") == "client"
    assert made == [("http://plex.local", "t")]
