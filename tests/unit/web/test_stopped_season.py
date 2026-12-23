"""A season whose download somebody stopped is told as stopped, not as on its way, wherever it
is read, and can be asked for again; what is here of a partly stopped one is told as ready, by
how many episodes. On the live engine's own state."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import notifications, titles
from mediaman.domain.downloads._notification_claims import (
    ClaimedNotificationRow,
)
from mediaman.domain.downloads.queue import from_engine
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.library import catalog
from mediaman.domain.media_actions import seasons as _seasons
from mediaman.shared.title_states import ACTION_IN_LIBRARY, ACTION_QUEUED
from mediaman.web.routes.download.confirm import read_download_state
from mediaman.web.routes.download.status._engine import engine_status
from mediaman.web.routes.watch.asked_api import _still_wanted
from mediaman.web.routes.watch.title_seasons import season_standings
from tests.helpers.factories import insert_download_notification
from tests.unit.domain.engine.live.test_engine import NOW, _on_engine

SHOW = TitleKey("tv", 700)
TO_AIR = date(2099, 1, 1)


def _row(season_number: int | None) -> ClaimedNotificationRow:
    return ClaimedNotificationRow(
        id=1,
        email="amy@example.com",
        title="Example Show",
        media_type="tv",
        tmdb_id=700,
        tvdb_id=7000,
        service="sonarr",
        season_number=season_number,
        claimed_at=NOW.isoformat(),
    )


def _stopped(
    conn,
    monkeypatch,
    *,
    filed: int,
    airing: bool,
    out: int = 2,
    stop: tuple[int, ...] = (),
    season_2: int = 0,
) -> LiveEngine:
    """Season 1 with *out* episodes out, the first *filed* of them on disk, and one still to
    air when *airing*; *stop* (else all without a file) were stopped, as Stop on a download
    held for room does. *season_2* episodes of a second season are out too."""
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
        ]
        + [
            {
                "tmdb_episode_id": 100 + n,
                "season_number": 2,
                "episode_number": n,
                "air_date_utc": aired,
            }
            for n in range(1, season_2 + 1)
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


def _mail_says(conn, engine, row) -> tuple[int, int] | bool | None:
    """How much the ready mail would say is here, None for all; False when none is to go."""
    news = notifications._ready_news(row, engine, conn, NOW)
    return False if news is None else news.part


@pytest.mark.parametrize("airing", [False, True])
@pytest.mark.parametrize("filed", [0, 1])
def test_every_reader_tells_a_stopped_season_as_not_on_its_way(conn, monkeypatch, filed, airing):
    engine = _stopped(conn, monkeypatch, filed=filed, airing=airing)
    view = catalog.EngineView(engine=engine)
    found = engine.states([SHOW])[SHOW]
    # Only what is still to air is on its way.
    coming = airing and not filed

    # The mail and the emailed link's status page, for the season and for the whole show.
    told = (1, 2) if filed else False
    page_says = "ready" if filed else "searching" if airing else "stopped"
    for number in (1, None):
        assert _mail_says(conn, engine, _row(number)) == told
        assert engine_status(conn, engine, SHOW, number)["state"] == page_says
    # The page the link opens offers Download.
    assert read_download_state("tv", tmdb_id=700, season_number=1, tvdb_id=None)[0] is None
    # The home page's row of what was asked for.
    title_state = view.state("tv", 700)[0]
    assert title_state == (ACTION_IN_LIBRARY if filed else ACTION_QUEUED if coming else None)
    assert (view.brought("tv", 700, 1), _still_wanted(found, 1)) == (None, coming)
    assert catalog.still_to_air(found.seasons, 1) == (coming, TO_AIR if coming else None)
    # Downloads' Coming up.
    assert from_engine._not_out(SHOW, found) is (not filed)
    # The show's page.
    said = season_standings(
        conn,
        view,
        "amy",
        tmdb_id=700,
        tvdb_id=7000,
        title="Example Show",
        seasons=[{"number": 1, "episode_count": 2, "key": None}],
        air_dates={},
    )[1]
    assert (said["status"], said["askable"]) == ("partly_held" if filed else "not_asked", True)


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


def test_downloads_has_a_row_for_an_unlisted_episode_only_while_it_comes(conn, monkeypatch):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False)
    show, episode = conn.execute(
        "SELECT series_id, id FROM engine_episodes WHERE episode_number = 2"
    ).fetchone()
    conn.execute(
        "UPDATE engine_episodes SET monitored = 1, gone_from_source_at = ? WHERE id = ?",
        (NOW.isoformat(), episode),
    )
    conn.commit()

    def rows():
        titles.reset()
        return titles.built(conn, "0" * 64).rows

    # It is looked for, and the season is whole without it.
    assert wanted.wanted_episodes(conn, lambda *_a: False)[0]["id"] == episode
    assert engine.states([SHOW])[SHOW].seasons[0].sought == 1
    assert list(rows()) == []

    state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=show, release_title="Example.S01E02",
        origin="press", now=NOW.isoformat(), episode_ids=[episode],
    )  # fmt: skip
    [row] = rows()
    assert [(e["n"], e["state"]) for e in titles._episodes(
        engine, row, SHOW, {1: "11"}, 1, NOW.date()
    )] == [(1, "ready"), (2, "moving")]  # fmt: skip


def test_episodes_in_doubt_that_nobody_wants_are_told_as_missing_and_asked_about_once_asked_for(
    conn, monkeypatch
):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=3)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE episode_number > 1")
    conn.commit()
    season = engine.states([SHOW])[SHOW].seasons[0]
    assert (season.with_file, season.aired, season.stopped, season.held) == (1, 3, 2, 0)
    assert store.episodes_for_review(conn) == []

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
    assert [r["episode_number"] for r in store.episodes_for_review(conn)] == [2, 3]
    assert engine.states([SHOW])[SHOW].seasons[0].held == 2


@pytest.mark.parametrize("filed", [0, 1])
def test_a_season_with_episodes_still_searched_for_is_not_called_stopped(conn, monkeypatch, filed):
    engine = _stopped(conn, monkeypatch, filed=filed, airing=False, out=3, stop=(3,))

    assert engine_status(conn, engine, SHOW, 1)["state"] == "searching"
    assert catalog.EngineView(engine=engine).brought("tv", 700, 1) == "asked"


@pytest.mark.parametrize("season", [1, None])
def test_the_mail_and_the_page_say_how_many_episodes_of_a_partly_stopped_one_are_ready(
    conn, monkeypatch, season
):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=3)
    notifications.record_download_notification(
        conn,
        email="amy@example.com",
        title="Example Show",
        media_type="tv",
        service="sonarr",
        tmdb_id=700,
        season_number=season,
    )
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda *a, **k: mailer)

    notifications.check_download_notifications(conn, "k" * 64)

    sent = mailer.send.call_args.kwargs
    assert sent["subject"].startswith("1 of 3 episodes ready: Example Show")
    assert "1 of 3 episodes is ready" in sent["html"]
    page = engine_status(conn, engine, SHOW, season)
    assert (page["state"], page["ready_note"]) == ("ready", "1 of 3 episodes is ready")


@pytest.mark.parametrize(
    ("filed", "out", "airing", "told", "page_says"),
    [
        (1, 3, False, (1, 3), "ready"),
        (1, 1, True, None, "ready"),
        (0, 3, False, False, "stopped"),
    ],
)
def test_a_season_given_up_from_downloads_is_ready_by_what_arrived(
    conn, monkeypatch, filed, out, airing, told, page_says
):
    engine = _stopped(conn, monkeypatch, filed=filed, airing=airing, out=out)
    engine.set_wanted(SHOW, False, frozenset({1}))

    assert _mail_says(conn, engine, _row(1)) == told
    assert engine_status(conn, engine, SHOW, 1)["state"] == page_says


def test_a_show_with_nothing_left_to_come_is_ready_though_what_arrived_is_of_a_season_given_up(
    conn, monkeypatch
):
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=1, season_2=1)
    engine.set_wanted(SHOW, False, frozenset({1}))
    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(2, 1)}), False)

    assert _mail_says(conn, engine, _row(None)) == (1, 2)
    assert engine_status(conn, engine, SHOW, None)["state"] == "ready"


@pytest.mark.parametrize(
    ("season", "told"),
    [
        (1, "1 of 2 episodes ready: Example Show, season 1"),
        (None, "1 of 3 episodes ready: Example Show"),
    ],
    ids=["season", "show with season 2 stopped"],
)
def test_the_mail_counts_an_episode_whose_number_is_in_doubt_as_one_that_is_not_here(
    conn, monkeypatch, season, told
):
    monkeypatch.setattr(
        "mediaman.domain.downloads._notification_email._tmdb_meta", lambda *a, **k: None
    )
    engine = _stopped(conn, monkeypatch, filed=1, airing=False, out=2, stop=(), season_2=1)
    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 2)}), True, search=False)
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 1"
        " WHERE season_number = 1 AND episode_number = 2"
    )
    conn.commit()
    insert_download_notification(
        conn, email="amy@example.com", title="Example Show", media_type="tv", service="sonarr",
        tmdb_id=700, season_number=season,
    )  # fmt: skip
    engine.set_wanted(SHOW, False, frozenset({2}))
    notifications.close_stopped(conn, engine, SHOW, "boss", [2])
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda *a, **k: mailer)

    notifications.check_download_notifications(conn, "k" * 64)

    said = mailer.send.call_args.kwargs
    assert said["subject"] == told
    assert "check" not in said["html"]
