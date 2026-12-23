"""A title that can be watched leaves what is waited for while the panel is open: the panel reads
the route's own answers, before, as it is put in place, and once Plex lists it."""

# ruff: noqa: F811 - the fixtures shared from test_states_agree are taken as arguments

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested, strip, titles
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.library.catalog import clear_library_index
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads_strip import router as strip_router
from tests.helpers.factories import insert_admin_user, insert_media_item
from tests.helpers.node_batch import run_node
from tests.unit.web.test_states_agree import (  # noqa: F401 - fixtures
    FILM,
    NAMES,
    SHOW,
    _fresh_memo,
    amy,
    app,
    bob,
    clock,
    device_app,
    fake,
    home,
    lookups,
    person,
    plex,
    tmdb,
    tv,
)

HARNESS = Path(__file__).parent / "js" / "downloads_list_harness.js"
ROLES = {"alex": "admin", "amy": "member"}


@pytest.fixture
def pages(app_factory, conn, home, amy):
    insert_admin_user(conn, username="alex", role="admin")
    web = app_factory(strip_router, conn=conn)

    def client(name: str) -> TestClient:
        made = TestClient(web)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return client


def _grab(fake, key: TitleKey, *episodes: tuple[int, int]) -> str:
    release = Release(
        key, f"g{len(fake.queue())}-{episodes}", 1, "Indexer A", f"R.{episodes}", "WEBDL-1080p",
        1_000, 1, episodes=tuple(EpisodeRef(*e) for e in episodes),
    )  # fmt: skip
    fake.offer(release)
    return fake.grab(release)


def _ask(conn, fake, key: TitleKey) -> None:
    fake.add_title(key)
    requested.record(conn, "amy", key.kind, key.tmdb_id, now_utc() - timedelta(hours=1))
    conn.commit()


def _answers(pages) -> dict[str, dict]:
    strip.shared.clear()
    titles.forget_built()
    clear_library_index()
    return {who: pages(who).get("/api/downloads/strip?panel=1").json() for who in ROLES}


def _plex_lists(conn, key: TitleKey, seasons: dict[int, list[int]] | None = None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('plex_libraries', '[\"1\"]', 0, '2026-01-01')"
    )
    if seasons is None:
        insert_media_item(
            conn, id="701", plex_rating_key="701", title=NAMES[key], media_type="movie",
            plex_library_id=1,
        )  # fmt: skip
    for season, numbers in (seasons or {}).items():
        item = f"80{season}"
        if not conn.execute("SELECT 1 FROM media_items WHERE id = ?", (item,)).fetchone():
            insert_media_item(
                conn, id=item, plex_rating_key=item, show_rating_key="800", title=NAMES[SHOW],
                show_title=NAMES[SHOW], media_type="tv_season", season_number=season,
                plex_library_id=1,
            )  # fmt: skip
        keys = [{"number": n, "key": f"90{season}{n}"} for n in numbers]
        conn.execute(
            "UPDATE media_items SET episode_keys = ? WHERE id = ?", (json.dumps(keys), item)
        )
    conn.commit()


def _panel(who: str, steps: list[dict[str, dict]]) -> list:
    args = [json.dumps(ROLES[who]), *(json.dumps(step[who]) for step in steps)]
    ran = run_node(HARNESS, "lands", *args)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def test_a_film_that_lands_says_ready_and_plays(conn, fake, pages):
    _ask(conn, fake, FILM)
    grab = _grab(fake, FILM)
    fake.progress(grab, 500, bytes_per_second=1)
    steps = [_answers(pages)]
    fake.finish(grab)
    steps.append(_answers(pages))
    _plex_lists(conn, FILM)
    steps.append(_answers(pages))

    for who in ROLES:
        before, placing, there = _panel(who, steps)
        assert [r["when"] for r in placing] == ["Almost ready"], who
        (row,) = there
        assert (row["when"], row["play"], row["said"]) == (
            "Ready",
            "/watch/play/701?resume=1",
            f"{NAMES[FILM]} is ready",
        ), who


def test_an_episode_that_lands_is_said_and_the_season_then_says_ready(conn, fake, pages):
    _ask(conn, fake, SHOW)
    one, rest = _grab(fake, SHOW, (1, 1)), _grab(fake, SHOW, (1, 2), (1, 3))
    fake.progress(one, 500, bytes_per_second=1)
    steps = [_answers(pages)]
    fake.finish(one)
    _plex_lists(conn, SHOW, {1: [1]})
    steps.append(_answers(pages))
    fake.finish(rest)
    _plex_lists(conn, SHOW, {1: [1, 2, 3]})
    steps.append(_answers(pages))

    for who in ROLES:
        _, part, there = _panel(who, steps)
        assert part[0]["said"] == f"{NAMES[SHOW]}: 1 of 3 ready", who
        (row,) = there
        assert (row["when"], row["sub"], row["play"]) == (
            "Ready",
            "Season 1 · All 3 ready",
            "/watch/play/9011?resume=1",
        ), who
        # The season that has just landed keeps its numbers, each to be pressed.
        assert row["tiles"] == [f"/watch/play/901{n}?resume=1" for n in (1, 2, 3)], who


def test_several_seasons_that_land_say_ready_and_count_none(conn, fake, pages, tmdb):
    past = now_utc().date() - timedelta(days=30)
    fake.know_show(SHOW.tmdb_id, NAMES[SHOW], tvdb_id=9701, seasons={1: [past], 2: [past]})
    _ask(conn, fake, SHOW)
    one, two = _grab(fake, SHOW, (1, 1)), _grab(fake, SHOW, (2, 1))
    fake.progress(one, 500, bytes_per_second=1)
    steps = [_answers(pages)]
    fake.finish(one)
    fake.finish(two)
    _plex_lists(conn, SHOW, {1: [1], 2: [1]})
    steps.append(_answers(pages))

    for who in ROLES:
        _, there = _panel(who, steps)
        (row,) = there
        assert (row["when"], row["sub"]) == ("Ready", "2 seasons"), who
        assert row["play"].startswith("/watch/play/90"), who
