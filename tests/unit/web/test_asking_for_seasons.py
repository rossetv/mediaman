"""What asking for a season, a whole show or an episode does, for each way a season can stand: one
table, read off the engine's own tables."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.media_actions import requests as media_requests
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


@dataclass(frozen=True)
class Season:
    """How the season of three episodes stands. Another copy of each file is stopped."""

    files: tuple[int, ...] = ()
    #: The last episode is still to air.
    airing: bool = False
    #: Episodes a person stopped, of a season that is on.
    stopped: tuple[int, ...] = ()
    off: bool = False
    #: The show is unwanted as a whole, its seasons as they were: brought over from Sonarr so.
    unmonitored: bool = False
    evicted: bool = False
    #: Its number waits for a check.
    checked: int = 0


HERE = Season((1, 2, 3))
AIRING = Season((1, 2), airing=True)
PART = Season((1,))
STANDS = {
    "here": HERE,
    "here, one to air": AIRING,
    "here, the one to air stopped": replace(AIRING, stopped=(3,)),
    "here, one waits for a check": Season((1, 2), checked=3),
    "part here, the rest on its way": PART,
    "part here, one stopped": replace(PART, stopped=(2,)),
    "part here, off": replace(PART, off=True),
    "part here, from Sonarr unwanted": replace(PART, unmonitored=True),
    "here, off": replace(HERE, off=True),
    "here, from Sonarr unwanted": replace(HERE, unmonitored=True),
    "on its way": Season(),
    "off": Season(off=True),
    "off, none aired yet": Season(airing=True, off=True),
    "from Sonarr unwanted": Season(unmonitored=True),
    "evicted": Season(evicted=True),
}

# What is wanted of episodes 1 to 3 after; whether the stops of the files' copies stay; whether
# an episode listed later is wanted, though nobody follows the show unless the ask does.
ALL, NONE = (1, 2, 3), ()
Result = tuple[tuple[int, ...], bool, bool]

# Of a season alone, by a viewer. The rows an ask leaves as they are say so by being the same for
# everybody, in SAME.
SAME: dict[str, Result] = {
    "here": (ALL, True, True),
    "here, one to air": (ALL, True, True),
    "here, one waits for a check": (ALL, True, True),
    "part here, the rest on its way": (ALL, True, True),
    "here, off": (NONE, True, False),
    "here, from Sonarr unwanted": (NONE, True, False),
    "on its way": (ALL, True, True),
}
VIEWER: dict[str, Result] = SAME | {
    "here, the one to air stopped": (ALL, True, True),
    "part here, one stopped": (ALL, True, True),
    "part here, off": ((2, 3), True, True),
    "part here, from Sonarr unwanted": ((2, 3), True, True),
    "off": (ALL, True, True),
    "off, none aired yet": (ALL, True, True),
    "from Sonarr unwanted": (ALL, True, True),
    "evicted": (ALL, True, True),
}
# An admin's ask for a season that is part here is for all of it: it lifts what was stopped.
ADMIN = VIEWER | {
    "part here, off": (ALL, False, True),
    "part here, from Sonarr unwanted": (ALL, False, True),
}
# An admin's ask for the whole show lifts the stops wherever it changes or goes on with anything.
ADMIN_WHOLE = ADMIN | {
    "here, the one to air stopped": (ALL, False, True),
    "part here, the rest on its way": (ALL, False, True),
    "part here, one stopped": (ALL, False, True),
}
# The link of a season asks for all of it again, as an admin.
ADMIN_LINK = ADMIN | {
    "here, the one to air stopped": (ALL, False, True),
    "part here, the rest on its way": (ALL, False, True),
    "part here, one stopped": (ALL, False, True),
}
# The first episode with no file, alone, on the title page.
EPISODE: dict[str, Result] = {
    "here, the one to air stopped": (ALL, True, True),
    "part here, one stopped": (ALL, True, True),
    "part here, off": ((2,), True, False),
    "part here, from Sonarr unwanted": ((2,), True, False),
    "off": ((1,), True, False),
    "off, none aired yet": ((1,), True, False),
    "from Sonarr unwanted": ((1,), True, False),
}
TABLE = {
    ("sam", "season"): VIEWER,
    ("sam", "whole"): VIEWER,
    ("sam", "whole link"): VIEWER,
    ("sam", "season link"): VIEWER,
    ("alex", "season"): ADMIN,
    ("alex", "whole"): ADMIN_WHOLE,
    ("alex", "whole link"): ADMIN_WHOLE,
    ("alex", "season link"): ADMIN_LINK,
    ("alex", "episode"): EPISODE,
}
CELLS = [
    pytest.param(name, ask, stands, result, id=f"{name}: {ask}, {stands}")
    for (name, ask), results in TABLE.items()
    for stands, result in results.items()
]
#: Nothing of a show like this can be brought by asking for all of it.
NOTHING_TO_BRING = {
    "here",
    "here, one to air",
    "here, one waits for a check",
    "here, off",
    "here, from Sonarr unwanted",
}


@pytest.fixture
def engine(fake, client, conn, tmp_path, monkeypatch) -> LiveEngine:  # noqa: F811
    runner = SimpleNamespace(
        problems=list, press=lambda *a, **k: 1, retry_later=lambda *a, **k: None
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
    return later if season.airing and number == 3 else AIRED


def _add(conn, engine: LiveEngine, number: int, season: Season) -> None:
    for n in ALL:
        episode = store.add_episode(
            conn, 1, number, n, monitored=int(n not in season.stopped),
            air_date_utc=_air(season, n), tmdb_episode_id=number * 100 + n,
        )  # fmt: skip
        if n in season.files:
            store.add_episode_file(conn, episode, f"{number}x{n}.mkv", STAMP)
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
    conn.execute("UPDATE engine_episode_files SET upgrades_stopped = 1")
    conn.commit()


def _ask(conn, engine, app_factory, secret_key, name: str, ask: str) -> int:
    """The status of the answer to *name*'s ask of season 1, or of the show."""
    if ask == "episode":
        first = next(e.episode for e in engine.episodes(SHOW, 1) if not (e.has_file or e.wanted))
        engine.set_episodes_wanted(SHOW, frozenset({first}), True)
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
    more = {"tmdb_episode_id": 104, "season_number": 1, "episode_number": 4, "air_date_utc": AIRED}
    store.refresh_episodes(conn, 1, [*listed, more], STAMP)


@pytest.mark.parametrize(("name", "ask", "stands", "result"), CELLS)
def test_an_ask_brings_what_it_is_for_and_nothing_else(
    engine, conn, app_factory, secret_key, name, ask, stands, result
):
    season = STANDS[stands]
    _add(conn, engine, 1, season)
    whole = "whole" in ask
    if not whole:  # one nobody asked for
        _add(conn, engine, 2, Season((1,), off=not season.unmonitored))
    before = _wanted(engine, 1)

    status = _ask(conn, engine, app_factory, secret_key, name, ask)

    wanted, stops_stay, later = result
    assert _wanted(engine, 1) == wanted
    files = "SELECT upgrades_stopped FROM engine_episode_files WHERE relative_path LIKE '1x%'"
    assert {r[0] for r in conn.execute(files)} <= {int(stops_stay)}
    if whole:
        (follows,) = conn.execute("SELECT monitor_new FROM engine_series").fetchone()
        assert (status, follows) == (
            (409, "none") if stands in NOTHING_TO_BRING else (200, "all")
        ) or (stands in ON_ITS_WAY and follows == "all")
        if status == 409 and follows == "none":
            assert wanted == before
    else:
        assert _wanted(engine, 2) == ()
    _one_more_is_listed(conn)
    assert (4 in _wanted(engine, 1)) is later


ON_ITS_WAY = {"part here, the rest on its way", "on its way"}
