"""How far setup got, read from what is saved."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.engine.config_store import add_client, add_indexer, update_client
from mediaman.domain.setup.progress import read_progress


def _save(conn, **values):
    with conn:
        for key, value in values.items():
            stored = json.dumps(value) if isinstance(value, list | bool) else value
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
                "VALUES (?, ?, 0, '2026-01-01T00:00:00+00:00')",
                (key, stored),
            )


def _states(conn):
    return {s["name"]: s["state"] for s in read_progress(conn)["steps"]}


def test_a_fresh_install_has_every_step_to_do(conn):
    progress = read_progress(conn)
    assert set(_states(conn).values()) == {"todo"}
    assert progress["next"] == "account"
    assert progress["finished"] is False


def test_saved_settings_mark_their_steps_done_and_skips_are_kept(conn):
    create_user(conn, "amy", "x", enforce_policy=False)
    _save(
        conn,
        plex_url="http://plex.test:32400",
        plex_token="cipher",
        plex_libraries=["1"],
        setup_skipped=["apps", "email"],
    )
    assert _states(conn) == {
        "account": "done",
        "plex": "done",
        "libraries": "done",
        "apps": "skipped",
        "email": "skipped",
        "address": "todo",
    }
    assert read_progress(conn)["next"] == "address"


def test_a_step_needs_all_it_requires(conn):
    _save(conn, plex_url="http://plex.test:32400", mail_provider="smtp", smtp_host="mail.test")
    states = _states(conn)
    assert states["plex"] == "todo"
    assert states["email"] == "todo"
    _save(conn, smtp_from_address="me@example.com")
    assert _states(conn)["email"] == "done"


def test_an_empty_library_list_is_not_done_and_a_required_step_cannot_be_skipped(conn):
    _save(conn, plex_libraries=[], setup_skipped=["libraries", "plex"])
    states = _states(conn)
    assert states["libraries"] == "todo"
    assert states["plex"] == "todo"


def test_finished_is_read_back(conn):
    _save(conn, setup_finished=True)
    assert read_progress(conn)["finished"] is True


def test_the_download_step_is_a_download_client_switched_on(conn):
    # NZBGet's address saved as a plain setting downloads nothing.
    _save(conn, nzbget_url="http://n.test", nzbget_username="reader")
    assert _states(conn)["apps"] == "todo"
    client = add_client(conn, "", kind="nzbget", name="Main", url="http://n.test", enabled=False)
    assert _states(conn)["apps"] == "todo"
    update_client(conn, "", client, enabled=True)
    assert _states(conn)["apps"] == "done"


def test_what_downloading_lacks_is_listed_until_each_is_set_up(conn, secret_key, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert read_progress(conn)["missing"] == ["indexer", "client", "tmdb"]
    add_indexer(conn, secret_key, name="A", base_url="http://indexer.test", api_key="k", now="now")
    add_client(conn, secret_key, kind="nzbget", name="N", url="http://nzbget.test", password="p")
    _save(conn, tmdb_read_token="t")
    assert read_progress(conn)["missing"] == []


def test_nothing_is_lacking_while_downloads_are_switched_off(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert read_progress(conn)["missing"] == []


@pytest.mark.parametrize(
    "off", [{"enabled": False}, {"search_enabled": False, "rss_enabled": False}]
)
def test_an_indexer_that_is_never_asked_counts_as_switched_off(conn, secret_key, monkeypatch, off):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    add_indexer(
        conn, secret_key, name="A", base_url="http://indexer.test", api_key="k", now="now", **off
    )
    add_client(
        conn, secret_key, kind="nzbget", name="N", url="http://nzbget.test", password="p",
        enabled=False,
    )  # fmt: skip
    assert read_progress(conn)["missing"] == ["indexer_off", "client_off", "tmdb"]
