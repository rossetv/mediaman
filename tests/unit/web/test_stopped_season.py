"""A season whose download somebody stopped is told as stopped, not as on its way, wherever it
is read, and can be asked for again. On the live engine's own state."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads.notifications import _engine_ready
from mediaman.domain.downloads.queue import from_engine
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.library import catalog
from mediaman.domain.media_actions import seasons as _seasons
from mediaman.shared.title_states import ACTION_IN_LIBRARY, ACTION_QUEUED
from mediaman.web.routes.download.confirm import read_download_state
from mediaman.web.routes.download.status._engine import engine_status
from mediaman.web.routes.watch.asked_api import _engine_season_state
from mediaman.web.routes.watch.manage_api import _state
from mediaman.web.routes.watch.title_seasons import fill_season_status
from tests.unit.domain.engine.live.test_engine import NOW, _on_engine

SHOW = TitleKey("tv", 700)
TO_AIR = date(2099, 1, 1)


def _stopped(
    conn, monkeypatch, *, filed: int, airing: bool, out: int = 2, stop: tuple[int, ...] = ()
) -> LiveEngine:
    """Season 1 with *out* episodes out, the first *filed* of them on disk, and one still to
    air when *airing*; *stop* (else all without a file) were stopped, as Stop on a download
    held for room does."""
    show = store.add_series(
        conn, tmdb_id=SHOW.tmdb_id, tvdb_id=7000, title="Example Show", now=NOW.isoformat()
    )
    aired = (NOW - timedelta(days=90)).isoformat()
    dates = [aired] * out + ([f"{TO_AIR}T12:00:00+00:00"] if airing else [])
    store.refresh_episodes(
        conn,
        show,
        [
            {"tmdb_episode_id": n, "season_number": 1, "episode_number": n, "air_date_utc": at}
            for n, at in enumerate(dates, start=1)
        ],
        NOW.isoformat(),
    )
    if filed:
        (first,) = conn.execute(
            "SELECT id FROM engine_episodes WHERE series_id = ? AND episode_number = 1", (show,)
        ).fetchone()
        store.add_episode_file(conn, first, "Season 01/e1.mkv", NOW.isoformat())
    engine = _on_engine(conn)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    stopped = stop or range(1 + filed, out + 1)
    engine.set_episodes_wanted(SHOW, frozenset(EpisodeRef(1, n) for n in stopped), False)
    return engine


@pytest.mark.parametrize("airing", [False, True])
@pytest.mark.parametrize("filed", [0, 1])
def test_every_reader_tells_a_stopped_season_as_not_on_its_way(conn, monkeypatch, filed, airing):
    engine = _stopped(conn, monkeypatch, filed=filed, airing=airing)
    view = catalog.EngineView(engine=engine)
    found = engine.states([SHOW])[SHOW]
    # Only what is still to air is on its way.
    coming = airing and not filed

    # The emailed link's status page, and the page the link opens, which offers Download.
    assert engine_status(conn, engine, SHOW, 1)["state"] == "stopped"
    assert read_download_state("tv", tmdb_id=700, season_number=1, tvdb_id=None)[0] is None
    # The home page's row of what was asked for.
    title_state = view.state("tv", 700)[0]
    assert title_state == (ACTION_IN_LIBRARY if filed else ACTION_QUEUED if coming else None)
    assert _engine_season_state(found, 1, title_state) == (ACTION_QUEUED if coming else None)
    assert catalog.still_to_air(found.seasons, 1) == (coming, TO_AIR if coming else None)
    # Downloads' Coming up.
    assert from_engine._not_out(SHOW, found) is (not filed)
    # The show's page.
    page = {
        "title": "Example Show",
        "seasons": [{"number": 1, "episode_count": 2, "in_library": False, "key": None}],
        "more_seasons": [],
        "seasons_request": None,
    }
    fill_season_status(page, conn, view, "amy", tmdb_id=700, tvdb_id=7000)
    (season,) = page["seasons"]
    assert (season["status"], season["askable"]) == ("partly_held" if filed else "not_asked", True)


@pytest.mark.parametrize("airing", [False, True])
def test_asking_again_never_wants_an_episode_the_source_no_longer_lists(conn, monkeypatch, airing):
    engine = _stopped(conn, monkeypatch, filed=0, airing=airing)
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ? WHERE episode_number = 2",
        (NOW.isoformat(),),
    )
    conn.commit()

    answer = _seasons.add_to_engine_show(
        conn,
        engine,
        tracked=engine.title_for("tv", tmdb_id=700),
        title="Example Show",
        numbers=[1],
        actor="boss",
        email=None,
    )

    assert answer.extra["seasons"] == [{"number": 1, "result": "asked"}]
    wanted = conn.execute(
        "SELECT episode_number FROM engine_episodes WHERE monitored = 1 ORDER BY episode_number"
    )
    assert [row[0] for row in wanted] == ([1, 3] if airing else [1])


@pytest.mark.parametrize("filed", [0, 1])
def test_a_season_with_episodes_still_searched_for_is_not_called_stopped(conn, monkeypatch, filed):
    engine = _stopped(conn, monkeypatch, filed=filed, airing=False, out=3, stop=(3,))

    assert engine_status(conn, engine, SHOW, 1)["state"] == "searching"
    found = engine.states([SHOW])[SHOW]
    assert _engine_season_state(found, 1, None) == ACTION_QUEUED


def test_manage_shows_a_partly_stopped_season_as_it_is_stored(conn, monkeypatch):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=3)

    def shown() -> tuple[bool, list[bool]]:
        (season,) = _state(conn, engine, engine.title_for("tv", tmdb_id=700))["seasons"]
        return season["wanted"], [e["wanted"] for e in season["episodes"]]

    assert shown() == (True, [True, False, False])
    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 1)}), False)
    assert shown() == (True, [False, False, False])


def test_a_partly_stopped_season_is_not_mailed_as_ready(conn, monkeypatch):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=3)
    row = SimpleNamespace(id=1, service="sonarr", tmdb_id=700, tvdb_id=7000, season_number=1)

    assert _engine_ready(row, engine, NOW, conn) is False
