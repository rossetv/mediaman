"""Building the NZBGet client the download pages read."""

from __future__ import annotations

import pytest

from mediaman.domain.downloads.build import build_nzbget_from_db
from mediaman.domain.engine.config_store import add_client, delete_client, update_client
from tests.helpers.factories import insert_settings

_KEY = "0123456789abcdef" * 4


def _asked(client):
    """The address and login *client* asks NZBGet with."""
    return client._url, client._auth


def _save_plain_settings(conn):
    insert_settings(conn, nzbget_url="http://old.local", encrypted=0, updated_at="2026-01-01")
    insert_settings(conn, nzbget_username="reader", encrypted=0, updated_at="2026-01-01")


def test_none_until_url_and_user_are_saved(conn):
    assert build_nzbget_from_db(conn, _KEY) is None
    insert_settings(conn, nzbget_url="http://nzb.local", encrypted=0, updated_at="2026-01-01")
    assert build_nzbget_from_db(conn, _KEY) is None


def test_the_plain_settings_serve_an_install_that_never_had_a_download_client(conn):
    _save_plain_settings(conn)
    assert _asked(build_nzbget_from_db(conn, _KEY)) == ("http://old.local", ("reader", ""))


@pytest.mark.parametrize("gone", ["switched off", "deleted"])
def test_the_plain_settings_stay_unused_once_there_has_been_a_download_client(conn, gone):
    _save_plain_settings(conn)
    added = add_client(conn, _KEY, kind="nzbget", name="New", url="http://new.local")
    if gone == "deleted":
        delete_client(conn, added)
    else:
        update_client(conn, _KEY, added, enabled=False)
    assert build_nzbget_from_db(conn, _KEY) is None


def test_the_download_client_switched_on_wins_over_the_plain_settings(conn):
    _save_plain_settings(conn)
    add_client(conn, _KEY, kind="nzbget", name="Off", url="http://off.local", enabled=False)
    add_client(
        conn,
        _KEY,
        kind="nzbget",
        name="Main",
        url="http://new.local",
        username="control",
        password="s3cret",
    )
    assert _asked(build_nzbget_from_db(conn, _KEY)) == ("http://new.local", ("control", "s3cret"))


def test_a_client_whose_password_cannot_be_read_is_still_asked_without_it(conn):
    add_client(conn, _KEY, kind="nzbget", name="Main", url="http://new.local", password="s3cret")
    assert _asked(build_nzbget_from_db(conn, "f" * 64)) == ("http://new.local", ("", ""))
