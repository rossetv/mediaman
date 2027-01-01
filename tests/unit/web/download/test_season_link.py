"""A Re-Download link for an evicted season, as a weekly mail carried it, fetches that season and
no other."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.platform.crypto import generate_download_token, validate_poll_token
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.routes.download import (
    reset_download_caches,
    reset_download_limiters,
)
from mediaman.web.routes.download import router as download_router
from tests.helpers.factories import insert_audit_log
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
SHOW = TitleKey("tv", 60622)
_TVDB = 269613


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    reset_download_caches()
    reset_download_limiters()
    fake = FakeEngine(now=NOW)
    fake.know_show(SHOW.tmdb_id, "Fargo", tvdb_id=_TVDB, seasons={0: [PAST], 1: [PAST], 2: [PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


@pytest.fixture
def client(app_factory, conn, templates_stub):
    app = app_factory(download_router, conn=conn, state_extras={"templates": templates_stub})
    return TestClient(app)


def _delete_season(conn, number: int, action: str = "evicted") -> int:
    audit_id = insert_audit_log(
        conn,
        media_item_id=f"gone{number}",
        action=action,
        detail="Evicted: Fargo",
        created_at=now_utc() - timedelta(days=1),
    )
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=SHOW.tmdb_id,
        tvdb_id=_TVDB,
        season_number=number,
        title="Fargo",
    )
    conn.commit()
    return audit_id


def _link(secret_key: str, audit_id: int) -> str:
    return "/download/" + generate_download_token(
        email="a@example.com",
        action="redownload",
        title="Fargo",
        media_type="tv",
        tmdb_id=SHOW.tmdb_id,
        recommendation_id=audit_id,
        secret_key=secret_key,
    )


def _wanted(engine: FakeEngine) -> set[int]:
    return {s.number for s in engine.states([SHOW])[SHOW].seasons if s.wanted}


@pytest.mark.parametrize("tracked", [False, True])
def test_the_link_asks_for_that_season_alone_and_mails_for_it(
    client, conn, secret_key, engine, tracked
):
    if tracked:
        engine.add_title(SHOW, frozenset({1}))
    resp = client.post(_link(secret_key, _delete_season(conn, 2)))

    assert resp.status_code == 200
    assert _wanted(engine) == ({1, 2} if tracked else {2})
    assert resp.json()["message"].startswith("Added season 2 of 'Fargo'")
    poll = validate_poll_token(resp.json()["poll_token"], secret_key)
    assert poll is not None and poll["mid"] == "sonarr-season:2:Fargo"
    row = conn.execute("SELECT season_number, tvdb_id FROM download_notifications").fetchone()
    assert tuple(row) == (2, _TVDB)


def test_a_link_for_a_shows_other_listing_gives_its_own_deletions_the_tvdb_id(
    client, conn, secret_key, engine
):
    held = TitleKey("tv", 60623)
    engine.know_show(held.tmdb_id, "Fargo", tvdb_id=_TVDB, seasons={1: [PAST], 2: [PAST]})
    engine.add_title(held, frozenset({1}))
    audit_id = _delete_season(conn, 2)
    conn.execute("UPDATE deleted_media SET tvdb_id = NULL")
    conn.commit()

    assert client.post(_link(secret_key, audit_id)).status_code == 200

    assert [r[0] for r in conn.execute("SELECT tvdb_id FROM deleted_media")] == [_TVDB]


def test_a_deletions_link_goes_to_the_show_held_under_its_tvdb_id_whatever_its_name(
    client, conn, secret_key, engine
):
    held = TitleKey("tv", 60623)
    engine.know_show(held.tmdb_id, "Fargo Stories", tvdb_id=_TVDB, seasons={1: [PAST], 2: [PAST]})
    engine.add_title(held, frozenset({1}))
    link = _link(secret_key, _delete_season(conn, 2))

    assert client.get(link).json()["item"]["tmdb_id"] == held.tmdb_id
    resp = client.post(link)

    assert (resp.status_code, resp.json()["tmdb_id"]) == (200, held.tmdb_id)
    assert {s.number for s in engine.states([held])[held].seasons if s.wanted} == {1, 2}
    assert engine.states([SHOW]) == {}


def test_a_season_already_complete_is_already_there_and_frees_the_link(
    client, conn, secret_key, engine
):
    engine.add_title(SHOW, frozenset({2}))
    release = Release(
        key=SHOW,
        guid="s2",
        indexer_id=1,
        indexer="Indexer A",
        name="Fargo.S02E01.1080p.WEB-DL-s2",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(2, 1),),
    )
    engine.offer(release)
    engine.finish(engine.grab(release))
    link = _link(secret_key, _delete_season(conn, 2))

    for _ in range(2):
        resp = client.post(link)
        assert resp.status_code == 409
        assert resp.json()["error"] == "Season 2 of 'Fargo' already exists"


def test_season_0_is_answered_as_specials(client, conn, secret_key):
    resp = client.post(_link(secret_key, _delete_season(conn, 0)))
    assert resp.json()["message"].startswith("Added specials of 'Fargo'")


def test_a_season_an_admin_deleted_cannot_be_fetched_by_the_link(client, conn, secret_key, engine):
    resp = client.post(_link(secret_key, _delete_season(conn, 2, action="deleted")))
    assert resp.status_code == 410
    assert engine.states([SHOW]) == {}


def test_the_page_reads_the_season_not_the_rest_of_the_show(client, conn, secret_key, engine):
    engine.add_title(SHOW, frozenset({1}))
    link = _link(secret_key, _delete_season(conn, 2))

    item = client.get(link).json()["item"]

    assert (item["season_number"], item["download_state"]) == (2, None)


def test_a_reopened_link_still_promises_the_season_s_email(client, conn, secret_key):
    link = _link(secret_key, _delete_season(conn, 2))
    client.post(link)

    item = client.get(link).json()["item"]

    assert (item["download_state"], item["notify_by_email"]) == ("queued", True)


@pytest.mark.parametrize("files", [0, 1])
def test_the_link_brings_back_episodes_somebody_stopped(client, conn, secret_key, engine, files):
    engine.know_show(SHOW.tmdb_id, "Fargo", tvdb_id=_TVDB, seasons={2: [PAST, PAST]})
    engine.add_title(SHOW, frozenset({2}))
    if files:
        release = Release(
            SHOW, "s2e1", 1, "Indexer A", "Fargo.S02E01.1080p.WEB-DL", "WEBDL-1080p", 1_000, 2,
            episodes=(EpisodeRef(2, 1),),
        )  # fmt: skip
        engine.offer(release)
        engine.finish(engine.grab(release))
    engine.set_episodes_wanted(SHOW, frozenset(EpisodeRef(2, n) for n in (1 + files, 2)), False)
    link = _link(secret_key, _delete_season(conn, 2))

    assert client.get(link).json()["item"]["download_state"] is None
    assert client.post(link).status_code == 200
    assert all(e.wanted for e in engine.episodes(SHOW, 2))


@pytest.mark.parametrize(("followed", "started"), [(1, (1, "[2]")), (2, (0, None))])
def test_the_link_is_noted_as_starting_only_a_season_it_switched_on(
    client, conn, secret_key, engine, followed, started
):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, email, created_at)"
        " VALUES ('sam', 'x', 'viewer', 'a@example.com', '2026-01-01')"
    )
    conn.commit()
    engine.add_title(SHOW, frozenset({followed}))

    client.post(_link(secret_key, _delete_season(conn, 2)))

    row = conn.execute("SELECT started, started_seasons FROM user_download_requests").fetchone()
    assert tuple(row) == started
