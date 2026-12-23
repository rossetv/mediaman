"""Which Plex server the libraries were chosen on, and when that cannot be told."""

from __future__ import annotations

from mediaman.domain.setup import plex_server
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_settings

HERE = "http://attic.lan:32400"


def _restarted(conn, db_path):
    init_db(str(db_path)).close()


def test_an_install_that_never_noted_its_server_takes_the_first_to_answer(conn, db_path):
    insert_settings(conn, plex_url=HERE, plex_libraries='["1"]')
    _restarted(conn, db_path)

    assert plex_server.is_known_server(conn, "attic-id")

    assert not plex_server.is_known_server(conn, "shed-id")
    assert plex_server.is_known_server(conn, "attic-id")


def test_an_address_changed_before_any_server_answered_cannot_be_told(conn, db_path):
    insert_settings(conn, plex_url=HERE, plex_libraries='["1"]')
    _restarted(conn, db_path)
    conn.execute("UPDATE settings SET value = 'http://shed.lan:32400' WHERE key = 'plex_url'")
    conn.commit()

    assert not plex_server.is_known_server(conn, "shed-id")


def test_with_nothing_kept_by_library_any_server_is_taken(conn, db_path):
    insert_settings(conn, plex_url=HERE, setup_plex_server="attic-id")

    assert plex_server.is_known_server(conn, "shed-id")
