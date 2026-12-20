"""Building an NZBGet client from settings."""

from __future__ import annotations

from mediaman.domain.downloads.build import build_nzbget_from_db
from tests.helpers.factories import insert_settings


def test_none_until_url_and_user_are_saved(conn):
    assert build_nzbget_from_db(conn, "k") is None
    insert_settings(conn, nzbget_url="http://nzb.local", encrypted=0, updated_at="2026-01-01")
    assert build_nzbget_from_db(conn, "k") is None


def test_a_client_once_configured(conn):
    insert_settings(conn, nzbget_url="http://nzb.local", encrypted=0, updated_at="2026-01-01")
    insert_settings(conn, nzbget_username="u", encrypted=0, updated_at="2026-01-01")
    assert build_nzbget_from_db(conn, "k") is not None
