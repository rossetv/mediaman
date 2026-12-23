"""What asking for a season, a whole show or an episode does, for each way a season can stand: one
table, read off the engine's own tables."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import swap
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.routes import downloads_act
from mediaman.web.routes.download import submit
from tests.helpers.factories import insert_audit_log
from tests.unit.web.test_downloads_presses import client, fake  # noqa: F401

SHOW = TitleKey("tv", 601)
AIRED = "2025-01-01T00:00:00+00:00"
STAMP = "2026-03-01T12:00:00+00:00"
LOW = "WEBDL-720p"


@dataclass(frozen=True)
class Season:
    """How the season stands. Another copy of each file is stopped, but for a show from Sonarr."""

    files: tuple[int, ...] = ()
    listed: int = 3
    #: The last episode is still to air.
    airing: bool = False
    #: Episodes switched off one by one, of a season that is on.
    stopped: tuple[int, ...] = ()
    off: bool = False
    #: These episodes were then wanted, each by itself, on the title page.
    alone: tuple[int, ...] = ()
    #: The show is unwanted as a whole, its seasons as they were: brought over from Sonarr so.
    unmonitored: bool = False
    evicted: bool = False
    #: This episode's number waits for a check.
    checked: int = 0


HERE = Season((1, 2, 3))
AIRING = Season((1, 2), airing=True)
PART = Season((1,))
STANDS = {
    "here": HERE,
    "here, one to air": AIRING,
    "here, the one to air stopped": replace(AIRING, stopped=(3,)),
    "here, one waits for a check": Season((1, 2), checked=3),
    "here, off": replace(HERE, off=True),
    "here, off, one listed": Season((1,), listed=1, off=True),
    "here, each switched off": replace(HERE, stopped=(1, 2, 3)),
    "here, from Sonarr unwanted": replace(HERE, unmonitored=True),
    "part here, the rest on its way": PART,
    "part here, one stopped": replace(PART, stopped=(2,)),
    "part here, each switched off": replace(PART, stopped=(1, 2, 3)),
    "part here, off": replace(PART, off=True),
    "part here, off, one wanted alone": replace(PART, off=True, alone=(2,)),
    "part here, off, each missing one wanted alone": replace(PART, off=True, alone=(2, 3)),
    "part here, from Sonarr unwanted": replace(PART, unmonitored=True),
    "all but one here, off": Season((1, 2), off=True),
    "on its way": Season(),
    "off": Season(off=True),
    "off, one listed": Season(listed=1, off=True),
    "off, one listed, wanted alone": Season(listed=1, off=True, alone=(1,)),
    "off, each wanted alone": Season(off=True, alone=(1, 2, 3)),
    "off, none aired yet": Season(airing=True, off=True),
    "from Sonarr unwanted": Season(unmonitored=True),
    "evicted": Season(evicted=True),
}

# What is wanted after; the files another copy may take the place of; and whether an episode
# listed later is wanted, though nobody follows the show unless the ask does.
Result = tuple[tuple[int, ...], tuple[int, ...], bool]
ALL, NONE = (1, 2, 3), ()

# By a viewer: what is here is never replaced, whoever stopped or switched it off.
VIEWER: dict[str, Result] = {
    "here": (ALL, NONE, True),
    "here, one to air": (ALL, NONE, True),
    "here, the one to air stopped": (ALL, NONE, True),
    "here, one waits for a check": (ALL, NONE, True),
    "here, off": (NONE, NONE, False),
    "here, off, one listed": (NONE, NONE, False),
    "here, each switched off": (NONE, NONE, False),
    "here, from Sonarr unwanted": (NONE, NONE, False),
    "part here, the rest on its way": (ALL, NONE, True),
    "part here, one stopped": (ALL, NONE, True),
    "part here, each switched off": (ALL, NONE, True),
    "part here, off": (ALL, NONE, True),
    "part here, off, one wanted alone": (ALL, NONE, True),
    "part here, off, each missing one wanted alone": (ALL, NONE, True),
    "part here, from Sonarr unwanted": (ALL, NONE, True),
    "all but one here, off": (ALL, NONE, True),
    "on its way": (ALL, NONE, True),
    "off": (ALL, NONE, True),
    "off, one listed": ((1,), NONE, True),
    "off, one listed, wanted alone": ((1,), NONE, True),
    "off, each wanted alone": (ALL, NONE, True),
    "off, none aired yet": (ALL, NONE, True),
    "from Sonarr unwanted": (ALL, NONE, True),
    "evicted": (ALL, NONE, True),
}
# An admin's ask for a season that is off is for all of it: it lifts what was stopped.
ADMIN = VIEWER | {
    "part here, off": (ALL, (1,), True),
    "part here, from Sonarr unwanted": (ALL, (1,), True),
    "all but one here, off": (ALL, (1, 2), True),
}


def _all_of(stands: str) -> Result:
    """All of the season, with the stops of its copies lifted."""
    season = STANDS[stands]
    return tuple(range(1, season.listed + 1)), season.files, True


# Nothing of a show like this can be brought by asking for all of it.
NOTHING_TO_BRING = {
    "here",
    "here, one to air",
    "here, one waits for a check",
    "here, off",
    "here, off, one listed",
    "here, each switched off",
    "here, from Sonarr unwanted",
}
# An admin's ask for the whole show, or by the link of a season, is for all of it.
ADMIN_ALL = {s: VIEWER[s] if s in NOTHING_TO_BRING else _all_of(s) for s in STANDS}
# A season that is on, with nothing of it wanted, counts as on its way: the show is followed then,
# as it is where a season beside this one is missing, and what is on grows.
VIEWER_WHOLE = VIEWER | {
    "here, each switched off": (NONE, NONE, True),
    "part here, off, each missing one wanted alone": ((2, 3), NONE, True),
}
ADMIN_WHOLE = ADMIN_ALL | {"here, each switched off": _all_of("here, each switched off")}
ADMIN_OF_TWO = {s: _all_of(s) for s in STANDS}
# The first episode that is neither here nor wanted, alone, on the title page.
EPISODE: dict[str, Result] = {
    "here, the one to air stopped": (ALL, NONE, True),
    "part here, one stopped": (ALL, NONE, True),
    "part here, each switched off": ((2,), NONE, False),
    "part here, off": ((2,), NONE, False),
    "part here, off, one wanted alone": ((2, 3), NONE, False),
    "part here, from Sonarr unwanted": ((2,), NONE, False),
    "all but one here, off": ((3,), NONE, False),
    "off": ((1,), NONE, False),
    "off, one listed": ((1,), NONE, False),
    "off, none aired yet": ((1,), NONE, False),
    "from Sonarr unwanted": ((1,), NONE, False),
}
# An admin's press for another copy of the first episode.
COPY: dict[str, Result] = {
    "here": (ALL, (1,), True),
    "here, one to air": (ALL, (1,), True),
    "here, off": ((1,), (1,), False),
    "here, off, one listed": ((1,), (1,), False),
    "here, each switched off": ((1,), (1,), False),
    "here, from Sonarr unwanted": ((1,), (1,), False),
    "part here, off": ((1,), (1,), False),
    "part here, off, each missing one wanted alone": (ALL, (1,), False),
    "part here, from Sonarr unwanted": ((1,), (1,), False),
}
TABLE = {
    ("sam", "season"): VIEWER,
    ("sam", "whole"): VIEWER_WHOLE,
    ("sam", "whole of two"): VIEWER_WHOLE,
    ("sam", "whole link"): VIEWER_WHOLE,
    ("sam", "season link"): VIEWER,
    ("alex", "season"): ADMIN,
    ("alex", "whole"): ADMIN_WHOLE,
    ("alex", "whole of two"): ADMIN_OF_TWO,
    ("alex", "whole link"): ADMIN_WHOLE,
    ("alex", "season link"): ADMIN_ALL,
    ("alex", "episode"): EPISODE,
    ("alex", "another copy"): COPY,
}
CELLS = [
    pytest.param(name, ask, stands, result, id=f"{name}: {ask}, {stands}")
    for (name, ask), results in TABLE.items()
    for stands, result in results.items()
]


@pytest.fixture
def engine(fake, client, conn, tmp_path, monkeypatch) -> LiveEngine:  # noqa: F811
    runner = SimpleNamespace(
        problems=list,
        press=lambda *a, **k: 1,
        retry_later=lambda *a, **k: None,
        waited_for=frozenset,
    )
    parts = RuntimeParts(
        mode="on", connect=lambda: downloads_act.get_db(), runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    made = LiveEngine(parts, clock=now_utc)
    monkeypatch.setattr(current, "_published", [made])
    root = store.add_root_folder(conn, "tv", str(tmp_path), STAMP)
    show = store.add_series(conn, tmdb_id=601, title="Salt Road", now=STAMP, tvdb_id=901)
    store.set_title_path(conn, "series", show, root, "Salt Road")
    conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    conn.commit()
    return made


def _air(season: Season, number: int) -> str:
    later = (now_utc() + timedelta(days=5)).isoformat()
    return later if season.airing and number == season.listed else AIRED


def _add(conn, engine: LiveEngine, number: int, season: Season) -> None:
    for n in range(1, season.listed + 1):
        episode = store.add_episode(
            conn, 1, number, n, monitored=int(n not in season.stopped),
            air_date_utc=_air(season, n), tmdb_episode_id=number * 100 + n,
        )  # fmt: skip
        if n in season.files:
            store.add_episode_file(conn, episode, f"{number}x{n}.mkv", STAMP, quality_name=LOW)
        if n == season.checked:
            conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (episode,))
    conn.execute("UPDATE engine_seasons SET monitored = 1 WHERE season_number = ?", (number,))
    if season.unmonitored:
        conn.execute("UPDATE engine_series SET monitored = 0")
    conn.commit()
    if season.off:
        engine.set_wanted(SHOW, False, frozenset({number}))
    if season.evicted:
        engine.forget_files(SHOW, number)
    if not season.unmonitored:
        conn.execute("UPDATE engine_episode_files SET upgrades_stopped = 1")
        conn.commit()
    for n in season.alone:
        engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(number, n)}), True)


def _ask(conn, engine, app_factory, secret_key, name: str, ask: str) -> int:
    """The status of the answer to *name*'s ask of season 1, or of the show."""
    if ask == "episode":
        first = next(e.episode for e in engine.episodes(SHOW, 1) if not (e.has_file or e.wanted))
        engine.set_episodes_wanted(SHOW, frozenset({first}), True)
        return 200
    if ask == "another copy":
        swap.lift_stop(engine, SHOW, EpisodeRef(1, 1))
        return 200
    if "link" not in ask:
        picks = SeasonPicks(search_seasons=[1] if ask == "season" else None)
        return media_requests.add_title(
            conn, kind="tv", tmdb_id=601, seasons=picks, user=name, via="web",
            title="Salt Road", secret_key="k" * 64, limited=False,
        ).status  # fmt: skip
    (uid,) = conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()
    deleted = None
    if ask == "season link":
        deleted = insert_audit_log(conn, media_item_id="gone1", action="evicted", detail="x")
        record_deleted_media(
            conn, deleted, media_type="tv_season", tmdb_id=601, tvdb_id=901, season_number=1,
            title="Salt Road",
        )  # fmt: skip
        conn.commit()
    link = generate_download_token(
        user_id=uid, action="redownload" if deleted else "download", title="Salt Road",
        media_type="tv", tmdb_id=601, recommendation_id=deleted, secret_key=secret_key,
    )  # fmt: skip
    reply = TestClient(app_factory(submit.router, conn=conn)).post(f"/download/{link}")
    return reply.status_code


def _wanted(engine: LiveEngine, season: int) -> tuple[int, ...]:
    return tuple(e.episode.number for e in engine.episodes(SHOW, season) if e.wanted)


def _replaceable(conn) -> tuple[int, ...]:
    """The episodes of season 1 with a file the engine would fetch another copy of by itself."""
    rows = wanted.wanted_episodes(conn, lambda file, profile: True)
    return tuple(r["episode_number"] for r in rows if r["file_id"] and r["season_number"] == 1)


def _one_more_is_listed(conn) -> None:
    """The source lists an episode more of season 1."""
    listed = [
        {
            "tmdb_episode_id": e["tmdb_episode_id"],
            "season_number": e["season_number"],
            "episode_number": e["episode_number"],
            "air_date_utc": e["air_date_utc"],
        }
        for e in store.list_episodes(conn, 1)
    ]
    more = {"tmdb_episode_id": 199, "season_number": 1, "episode_number": 9, "air_date_utc": AIRED}
    store.refresh_episodes(conn, 1, [*listed, more], STAMP)


@pytest.mark.parametrize(("name", "ask", "stands", "result"), CELLS)
def test_an_ask_brings_what_it_is_for_and_nothing_else(
    engine, conn, app_factory, secret_key, name, ask, stands, result
):
    season = STANDS[stands]
    _add(conn, engine, 1, season)
    whole = "whole" in ask
    if ask == "whole of two":
        _add(conn, engine, 2, Season(off=not season.unmonitored, unmonitored=season.unmonitored))
    elif not whole:  # one nobody asks for
        _add(conn, engine, 2, replace(PART, off=not season.unmonitored))

    status = _ask(conn, engine, app_factory, secret_key, name, ask)

    brought, may_be_replaced, later = result
    assert _wanted(engine, 1) == brought
    assert _replaceable(conn) == may_be_replaced
    if not whole:
        assert _wanted(engine, 2) == NONE
    else:
        (follows,) = conn.execute("SELECT monitor_new FROM engine_series").fetchone()
        nothing = ask != "whole of two" and stands in NOTHING_TO_BRING - {"here, each switched off"}
        assert follows == ("none" if nothing else "all")
        assert status == 409 or not nothing
        assert ask != "whole of two" or _wanted(engine, 2) == ALL
    _one_more_is_listed(conn)
    assert (9 in _wanted(engine, 1)) is later
