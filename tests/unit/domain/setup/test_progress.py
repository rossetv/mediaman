"""How far setup got, read from what is saved."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.engine.config_store import add_client, add_indexer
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


def test_finished_is_read_back(conn):
    _save(conn, setup_finished=True)
    assert read_progress(conn)["finished"] is True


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
