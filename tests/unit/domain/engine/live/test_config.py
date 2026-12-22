"""The database-backed indexer status and the engine parts built from saved settings."""

from __future__ import annotations

import io
import json
import socket
import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest
import requests

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine import news_server, state
from mediaman.domain.engine.clients.nzbget import NzbgetClient
from mediaman.domain.engine.grab.grabber import WaitingFull
from mediaman.domain.engine.indexers.status import IndexerStatus, IndexerStatusService
from mediaman.domain.engine.library.store import add_movie, add_root_folder
from mediaman.domain.engine.live.config import (
    DbStatusStore,
    SavedClient,
    SavedPaths,
    build_download_setup,
    build_slots,
    media_roots,
)
from mediaman.platform.http.client import _core

KEY = "k" * 64
NOW = "2026-01-01T12:00:00+00:00"
NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def _indexer(conn, name="Alpha", key="secret-key", **kw):
    return cs.add_indexer(
        conn, KEY, name=name, base_url="https://idx.example", api_key=key, now=NOW, **kw
    )


def _client(conn, **kw):
    return cs.add_client(
        conn, KEY, kind="nzbget", name="Box", url="http://nzb.example:6789", password="pw", **kw
    )


# --- status store ---


def test_a_backoff_and_the_daily_count_survive_a_new_store_on_the_same_database(conn):
    clock = [NOON]
    first = IndexerStatusService(DbStatusStore(lambda: conn), lambda: clock[0])
    idx = _indexer(conn)
    clock[0] += timedelta(hours=1)
    first.record_query(idx)
    first.record_query(idx)
    first.record_failure(idx, "boom")

    second = IndexerStatusService(DbStatusStore(lambda: conn), lambda: clock[0])
    assert second.is_blocked(idx)
    assert second.get(idx).query_count == 2
    assert second.get(idx).count_day == clock[0].date()
    assert second.get(idx).disabled_until == clock[0] + timedelta(seconds=60)

    clock[0] += timedelta(minutes=2)
    assert second.is_blocked(idx, query_limit=2)  # the daily limit still holds after the backoff
    assert not second.is_blocked(idx, query_limit=3)


def test_an_indexer_never_seen_reads_as_clean(conn):
    assert DbStatusStore(lambda: conn).get(99) == IndexerStatus()


def test_a_status_put_for_a_deleted_indexer_is_dropped_not_raised(conn):
    DbStatusStore(lambda: conn).put(404, IndexerStatus(query_count=1))
    assert DbStatusStore(lambda: conn).get(404) == IndexerStatus()


def test_unreadable_time_text_in_a_row_reads_as_not_set(conn):
    idx = _indexer(conn)
    cs.put_indexer_status(conn, idx, disabled_until="garbage", count_day="also garbage")
    got = DbStatusStore(lambda: conn).get(idx)
    assert got is not None
    assert got.disabled_until is None
    assert got.count_day is None


def test_the_status_round_trips_every_field(conn):
    idx = _indexer(conn)
    status = IndexerStatus(
        escalation_level=3,
        failure_count=2,
        initial_failure=NOON,
        most_recent_failure=NOON,
        disabled_until=NOON + timedelta(hours=1),
        last_failure_reason="rate limited",
        last_rss_at=NOON,
        last_search_at=NOON,
        count_day=date(2026, 3, 10),
        query_count=5,
        grab_count=1,
    )
    store = DbStatusStore(lambda: conn)
    store.put(idx, status)
    assert store.get(idx) == status


# --- indexers ---


def test_slots_carry_each_indexers_limits_and_flags(conn):
    idx = _indexer(
        conn, daily_query_limit=100, daily_grab_limit=7, priority=10, search_enabled=False
    )
    slot = build_slots(conn, KEY)[idx]
    assert (slot.daily_query_limit, slot.daily_grab_limit, slot.priority) == (100, 7, 10)
    assert slot.search_enabled is False
    assert slot.rss_enabled is True


def test_slots_leave_out_indexers_turned_off_or_without_a_use(conn):
    on = _indexer(conn, "On")
    _indexer(conn, "Off", enabled=False)
    _indexer(conn, "Idle", search_enabled=False, rss_enabled=False)
    assert list(build_slots(conn, KEY)) == [on]


def test_a_key_that_cannot_be_opened_is_ignored_on_a_row_turned_off_only(conn):
    on = _indexer(conn, "On")
    off = _indexer(conn, "Off", enabled=False)
    conn.execute("UPDATE engine_indexers SET api_key = 'junk' WHERE id = ?", (off,))
    assert list(build_slots(conn, KEY)) == [on]
    conn.execute("UPDATE engine_indexers SET api_key = 'junk' WHERE id = ?", (on,))
    with pytest.raises(Exception):  # noqa: B017 - which error depends on the damage
        build_slots(conn, KEY)


def test_slots_given_a_dict_are_updated_in_place(conn):
    a = _indexer(conn, "A")
    b = _indexer(conn, "B")
    view = build_slots(conn, KEY)
    assert set(view) == {a, b}
    same = view

    cs.delete_indexer(conn, a)
    c = _indexer(conn, "C")
    assert build_slots(conn, KEY, view) is same
    assert set(view) == {b, c}
    assert view[c].name == "C"


def test_a_reload_keeps_the_client_of_an_indexer_whose_saved_row_is_unchanged(conn):
    kept = _indexer(conn, "Kept")
    changed = _indexer(conn, "Changed")
    view = build_slots(conn, KEY)
    first = {i: s.client for i, s in view.items()}

    cs.update_indexer(conn, KEY, changed, api_key="rotated")
    cs.update_indexer(conn, KEY, kept, priority=7)
    build_slots(conn, KEY, view)

    # Its cached caps and connection pool live in the client, so a reload keeps the client.
    assert view[kept].client is first[kept] and view[kept].priority == 7
    assert view[changed].client is not first[changed]


# --- the download client ---


def test_the_first_client_turned_on_is_built_with_its_path_mapping(conn):
    _client(conn, enabled=False)
    cid = _client(conn)
    cs.add_path_mapping(conn, cid, "/downloads", "/mnt/dl")
    setup = build_download_setup(conn, KEY)
    assert setup is not None
    assert setup.client_id == cid
    assert setup.mapper.map("/downloads/x") == "/mnt/dl/x"


def test_each_kind_goes_to_the_category_saved_on_the_client_or_else_the_default(conn):
    _client(conn, category_movie="films", category_tv="")
    assert build_download_setup(conn, KEY).categories == {
        "movie": "films",
        "tv": "mm-tv",
        "anime": "mm-anime",
    }


def test_the_saved_client_is_built_again_only_when_what_is_saved_for_it_changes(conn):
    saved = SavedClient(lambda: conn, KEY)
    paths = SavedPaths(saved)
    client_id = _client(conn)
    first = saved.setup()
    assert saved.setup() is first  # no new HTTP client for each read

    cs.add_path_mapping(conn, client_id, "/remote/tv", "/local/tv")
    assert paths.map("/remote/tv/a") == "/local/tv/a"

    conn.execute("UPDATE engine_download_clients SET password = 'damaged'")
    conn.commit()
    assert saved.setup() is None

    cs.update_client(conn, KEY, client_id, password="entered again")
    assert saved.setup() is not None


def test_nothing_is_sent_while_the_news_server_gives_nothing_and_the_time_to_try_has_not_come(
    conn, monkeypatch
):
    monkeypatch.setattr(NzbgetClient, "keep_history_days", lambda self: 7)
    _client(conn)
    movie = add_movie(conn, tmdb_id=1, title="Example Movie", now=NOW)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="Example.Movie",
        origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "queued", NOON.isoformat(), client_job_id="7")
    state.cancel_grab(conn, grab, NOON.isoformat(), error="dropped")
    clock = [NOON + timedelta(minutes=1)]
    saved = SavedClient(lambda: conn, KEY, lambda: clock[0])
    assert saved.send_to() is saved.setup()

    news_server.stalled(conn, now=NOON.isoformat())
    with pytest.raises(WaitingFull):  # which a search takes as: try no other pick either
        saved.send_to()

    clock[0] = NOON + news_server.TRY_EVERY
    assert saved.send_to() is saved.setup()


def test_no_client_turned_on_builds_nothing(conn):
    _client(conn, enabled=False)
    assert build_download_setup(conn, KEY) is None


# --- media roots ---


def test_media_roots_join_root_folders_and_library_folders(conn):
    add_root_folder(conn, "movie", "/media/movies", NOW)
    disks = {"a": {"path": " /media/tv "}, "b": {"path": "relative"}, "c": "nope"}
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        ("disk_thresholds", json.dumps(disks), NOW),
    )
    roots = media_roots(conn)
    assert "/media/movies" in roots
    assert "/media/tv" in roots
    assert "relative" not in roots


def _saved_before_it_was_noted(conn, monkeypatch):
    """An inside indexer with nothing noted, and the answer to anything asked of it."""
    idx = _indexer(conn)
    conn.execute(
        "UPDATE engine_indexers SET base_url = 'http://box.example:9117', inside_address = NULL"
    )
    conn.commit()

    def dispatch(caller, method, url, **kwargs):
        answer = requests.Response()
        answer.status_code = 200
        answer.raw = io.BytesIO(b"<nzb></nzb>")
        return answer

    monkeypatch.setattr(_core, "_dispatch", dispatch)
    return idx


def _found_at(monkeypatch, ip):
    def resolve(host, port, *args, **kwargs):
        if ip is None:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


LINK = "http://box.example:9117/a.nzb"


def test_an_inside_indexer_not_found_at_the_start_works_once_its_name_is(conn, monkeypatch):
    idx = _saved_before_it_was_noted(conn, monkeypatch)
    _found_at(monkeypatch, None)
    view = build_slots(conn, KEY, connect=lambda: conn)
    client = view[idx].client
    assert cs.get_indexer(conn, KEY, idx)["inside_address"] is None

    _found_at(monkeypatch, "10.0.0.5")
    assert client.fetch_nzb(LINK) == b"<nzb></nzb>"
    assert cs.get_indexer(conn, KEY, idx)["inside_address"] == 1

    # What a request found is no change of the saved row.
    build_slots(conn, KEY, view, connect=lambda: conn)
    assert view[idx].client is client


def test_a_save_while_the_name_is_not_found_keeps_what_a_request_found(conn, monkeypatch):
    idx = _saved_before_it_was_noted(conn, monkeypatch)
    _found_at(monkeypatch, "10.0.0.5")
    view = build_slots(conn, KEY, connect=lambda: conn)
    client = view[idx].client
    client.fetch_nzb(LINK)

    _found_at(monkeypatch, None)
    cs.update_indexer(conn, KEY, idx, base_url="http://box.example:9117", priority=3)
    build_slots(conn, KEY, view, connect=lambda: conn)

    assert cs.get_indexer(conn, KEY, idx)["inside_address"] == 1
    assert view[idx].client is client


def test_an_inside_indexer_works_even_when_that_cannot_be_noted(conn, monkeypatch):
    idx = _saved_before_it_was_noted(conn, monkeypatch)
    _found_at(monkeypatch, "10.0.0.5")

    def no_database():
        raise sqlite3.OperationalError("database is locked")

    client = build_slots(conn, KEY, connect=no_database)[idx].client
    assert client.fetch_nzb(LINK) == b"<nzb></nzb>"
