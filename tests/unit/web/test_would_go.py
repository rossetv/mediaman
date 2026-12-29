"""The route that tells what would be evicted before the settings are saved."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.eviction import disks, preview
from mediaman.domain.eviction.line import GB
from mediaman.web.routes.dashboard import router as dashboard_router
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine

URL = "/api/dashboard/would-go"


@pytest.fixture
def folders(conn, tmp_path, monkeypatch):
    """Two libraries on one disk with 5 GB free, each with a film of 10 GB."""
    found = {}
    for library, name in (("1", "films"), ("2", "shorts")):
        folder = tmp_path / name
        (folder / name).mkdir(parents=True)
        path = folder / name / f"{name}.mkv"
        with open(path, "wb") as file:
            file.truncate(10 * GB)
        insert_media_item(
            conn,
            id=name,
            plex_rating_key=name,
            title=name,
            plex_library_id=int(library),
            added_at=(datetime.now(UTC) - timedelta(days=100)).isoformat(),
            file_path=str(path),
            file_size_bytes=10 * GB,
        )
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = ?",
            (json.dumps([{"path": str(path), "size": 10 * GB}]), name),
        )
        found[library] = {"path": str(folder), "threshold": 0}
    insert_settings(
        conn,
        plex_libraries='["1", "2"]',
        disk_thresholds=json.dumps(found),
        keep_free_gb="1",
        eviction_mode="on",
        evict_only_recoverable="false",
    )
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=datetime.now(UTC))])
    monkeypatch.setattr(preview, "plex_sessions", lambda *_: [])
    usage = shutil._ntuple_diskusage(100 * GB, 95 * GB, 5 * GB)  # type: ignore[attr-defined]
    monkeypatch.setattr(disks.shutil, "disk_usage", lambda _: usage)
    return found


@pytest.fixture
def client(app_factory, authed_client, conn):
    return authed_client(app_factory(dashboard_router, conn=conn), conn)


def _stored(conn) -> list[tuple[str, str]]:
    return [tuple(r) for r in conn.execute("SELECT key, value FROM settings ORDER BY key")]


def test_an_amount_typed_is_answered_with_what_would_go_and_nothing_is_saved(conn, folders, client):
    before = _stored(conn)

    reply = client.post(URL, json={"values": {"keep_free_gb": 10}})

    assert reply.status_code == 200
    found = reply.json()
    assert (found["known"], found["reason"], found["count"], found["bytes"]) == (
        True,
        None,
        1,
        10 * GB,
    )
    assert found["titles"] == [{"title": "films", "bytes": 10 * GB}]
    assert found["ids"] == ["films"]
    assert found["today"] == {"count": 1, "bytes": 10 * GB}
    assert found["about"] is False
    assert _stored(conn) == before


def test_asked_for_every_title_what_would_go_anyway_is_told_too(conn, folders, client):
    conn.execute("UPDATE settings SET value = '10' WHERE key = 'keep_free_gb'")
    conn.commit()
    values = {"keep_free_gb": 8}

    assert client.post(URL, json={"values": values}).json()["count"] == 0
    assert client.post(URL, json={"values": values, "every": True}).json()["count"] == 1


def test_libraries_and_folders_are_merged_with_what_is_stored_as_a_save_merges_them(
    conn, folders, client
):
    conn.execute("UPDATE settings SET value = '[\"1\"]' WHERE key = 'plex_libraries'")
    conn.execute("UPDATE settings SET value = '20' WHERE key = 'keep_free_gb'")
    conn.commit()

    # From a page that still showed no library ticked: it adds 2 and keeps 1.
    reply = client.post(
        URL,
        json={
            "values": {
                "plex_libraries": ["2"],
                "plex_libraries_base": [],
                "disk_thresholds": {"2": folders["2"]},
            }
        },
    )

    assert [t["title"] for t in reply.json()["titles"]] == ["shorts"]


@pytest.mark.parametrize(
    "body",
    [
        {"values": {"plex_url": "http://example.com"}},
        {"values": {"keep_free_gb": 0}},
        {"values": {"no_such_setting": 1}},
        {"values": {}, "keep_free_gb": 10},
        {},
    ],
)
def test_only_eviction_settings_a_save_would_take_are_asked_about(folders, client, body):
    assert client.post(URL, json=body).status_code == 422


def test_asking_uses_up_none_of_the_saves_allowance(folders, client):
    replies = [client.post(URL, json={"values": {"keep_free_gb": 10}}) for _ in range(25)]

    assert {r.status_code for r in replies} == {200}


def test_only_an_admin_may_ask(app_factory, conn, folders, viewer_client):
    from fastapi.testclient import TestClient

    app = app_factory(dashboard_router, conn=conn)

    assert TestClient(app).post(URL, json={"values": {}}).status_code == 401
    assert viewer_client(app, conn).post(URL, json={"values": {}}).status_code == 403
