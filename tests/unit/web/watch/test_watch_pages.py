"""The Watch pages: rows, show, movie and player context, built from the library sync,
each person's own progress and a fake Plex; anything outside the scanned libraries is
refused."""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested, strip
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.live import lost as engine_lost
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexError,
    PlexItem,
    PlexItemNotFound,
    PlexMedia,
    PlexSeason,
    PlexShow,
    PlexUnavailable,
)
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.tv import players
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.repository.watch_progress import (
    MarkTarget,
    dismiss,
    mark_watched,
    save_progress,
)
from mediaman.web.routes.dashboard import _data
from mediaman.web.routes.watch import catalog_api, home_rows, list_page, pages
from tests.helpers.assets import loaded_files
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
_WEB = Path(mediaman.__file__).parent / "web"


class FakePlex:
    """Answers like PlexWatch from in-memory items; *error* makes every call raise it."""

    def __init__(self) -> None:
        self.error: PlexError | None = None
        self.items: dict[str, PlexItem] = {}
        self.shows: dict[str, PlexShow] = {}
        self.episodes: dict[str, list[PlexEpisode]] = {}
        self._order: list[tuple[str, PlexEpisode]] = []

    def _check(self) -> None:
        if self.error is not None:
            raise self.error

    def add_movie(self, key: str, title: str, section: str = "1") -> None:
        self.items[key] = PlexItem(
            type="movie",
            rating_key=key,
            title=title,
            summary="A film.",
            year=2019,
            duration_s=6000,
            library_section_id=section,
            thumb=f"/library/metadata/{key}/thumb/1",
        )

    def add_show(
        self, key: str, title: str, seasons: dict[int, tuple[str, list[str]]], section: str = "1"
    ) -> None:
        """*seasons* maps a season number to (season key, episode keys in order)."""
        self.shows[key] = PlexShow(
            rating_key=key,
            title=title,
            summary="A town.",
            year_first=2021,
            year_last=2024,
            genre="Drama",
            library_section_id=section,
            thumb=None,
            seasons=[
                PlexSeason(sk, n, f"Season {n}") for n, (sk, _) in sorted(seasons.items()) if n
            ],
            specials=PlexSeason(seasons[0][0], 0, "Specials") if 0 in seasons else None,
        )
        for number, (season_key, episode_keys) in sorted(seasons.items()):
            self.episodes[season_key] = []
            for index, ep_key in enumerate(episode_keys, start=1):
                episode = PlexEpisode(
                    rating_key=ep_key,
                    index=index,
                    title=f"Episode {ep_key}",
                    duration_s=3000,
                    thumb=f"/library/metadata/{ep_key}/thumb/1",
                    season_index=number,
                )
                self.episodes[season_key].append(episode)
                self._order.append((key, episode))
                self.items[ep_key] = PlexItem(
                    type="episode",
                    rating_key=ep_key,
                    title=episode.title,
                    summary="",
                    year=None,
                    duration_s=3000,
                    library_section_id=section,
                    thumb=episode.thumb,
                    index=index,
                    parent_index=number,
                    parent_rating_key=season_key,
                    grandparent_rating_key=key,
                    grandparent_title=title,
                )

    def ping(self) -> None:
        self._check()

    def get_item(self, key: str) -> PlexItem:
        self._check()
        if key not in self.items:
            raise PlexItemNotFound("Item not found in Plex")
        return self.items[key]

    def get_show(self, key: str, *, answered=None, last: bool = True) -> PlexShow:
        self._check()
        if key not in self.shows:
            raise PlexItemNotFound("Item not found in Plex")
        if answered is not None:
            answered()
        return self.shows[key]

    def with_last_season(self, show: PlexShow) -> PlexShow:
        self._check()
        return show

    def get_season_episodes(self, season_key: str) -> list[PlexEpisode]:
        self._check()
        return list(self.episodes.get(season_key, []))

    def next_episode(self, key: str, _current: PlexItem | None = None) -> PlexEpisode | None:
        self._check()
        for i, (show, episode) in enumerate(self._order):
            if episode.rating_key == key:
                following = self._order[i + 1] if i + 1 < len(self._order) else None
                return following[1] if following and following[0] == show else None
        raise PlexItemNotFound("Item not found in Plex")


@pytest.fixture
def plex(monkeypatch):
    fake = FakePlex()
    fake.add_movie("100", "Brightwater")
    fake.add_movie("101", "Glasshouse")
    fake.add_movie("900", "Hidden Film", section="9")
    fake.add_show("500", "The Long Coast", {1: ("501", ["511", "512"]), 2: ("502", ["521", "522"])})
    fake.add_show("600", "Spirit Lanes", {1: ("601", ["611"])})
    fake.add_show("700", "Hidden Show", {1: ("701", ["711"])}, section="9")
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: fake)
    # An admin's page carries the storage meter, which asks Plex what is playing.
    monkeypatch.setattr(_data, "_sessions", lambda conn, key: lambda: [])
    monkeypatch.setattr(pages, "_next_episode_cache", {})
    monkeypatch.setattr(pages, "_reachable_until", [0.0])
    return fake


@pytest.fixture
def library(conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1", "2"]')
    old = NOW - timedelta(days=200)
    insert_media_item(conn, id="100", plex_rating_key="100", title="Brightwater", added_at=old)
    insert_media_item(
        conn, id="101", plex_rating_key="101", title="Glasshouse", added_at=NOW - timedelta(days=2)
    )
    insert_media_item(
        conn, id="900", plex_rating_key="900", title="Hidden Film", plex_library_id=9, added_at=old
    )
    for season_key, number in (("501", 1), ("502", 2)):
        insert_media_item(
            conn,
            id=season_key,
            plex_rating_key=season_key,
            title="The Long Coast",
            show_title="The Long Coast",
            media_type="tv_season",
            season_number=number,
            show_rating_key="500",
            plex_library_id=2,
            added_at=old,
        )
    insert_media_item(
        conn,
        id="601",
        plex_rating_key="601",
        title="Spirit Lanes",
        show_title="Spirit Lanes",
        media_type="anime_season",
        season_number=1,
        show_rating_key="600",
        plex_library_id=2,
        added_at=old,
    )
    insert_media_item(
        conn,
        id="701",
        plex_rating_key="701",
        title="Hidden Show",
        show_title="Hidden Show",
        media_type="tv_season",
        season_number=1,
        show_rating_key="700",
        plex_library_id=9,
        added_at=old,
    )
    insert_admin_user(conn, username="aoife", role="viewer")
    insert_admin_user(conn, username="cian", role="viewer")
    return conn


def _schedule(conn, media_item_id: str, days: int) -> None:
    insert_scheduled_action(
        conn,
        media_item_id=media_item_id,
        execute_at=(NOW + timedelta(days=days)).isoformat(),
        token=f"tok-{media_item_id}",
    )


def _play(conn, user, key, *, position, duration, item, show=None, minutes_ago=10) -> None:
    save_progress(
        conn,
        username=user,
        rating_key=key,
        media_item_id=item,
        show_rating_key=show,
        position_s=position,
        duration_s=duration,
        played_s=position,
        now=NOW - timedelta(minutes=minutes_ago),
    )


@pytest.fixture
def get(app_factory, conn, templates_stub, library, plex, monkeypatch):
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    app = app_factory(pages.router, conn=conn, state_extras={"templates": templates_stub})

    def _get(path: str, user: str = "aoife"):
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, user))
        return client.get(path)

    return _get


def _ids(conn, *names: str) -> list[int]:
    return [
        conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]
        for name in names
    ]


def _share_a_tv(conn, owner: int, *others: int) -> None:
    """Pair everyone with one TV of *owner*."""
    with conn:
        tv_id = conn.execute(
            "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at)"
            " VALUES (?, 'page', 'Den', 'hash', '2026')",
            (owner,),
        ).lastrowid
        conn.executemany(
            "INSERT OR IGNORE INTO tv_people (tv_id, user_id, paired_at) VALUES (?, ?, '2026')",
            [(tv_id, person) for person in (owner, *others)],
        )


@pytest.fixture
def no_just_added(monkeypatch):
    """With nothing in progress the lead would take these few titles out of New in the library."""
    monkeypatch.setattr(home_rows, "DOCK_ADDED", 0)


def _rows(ctx: dict) -> dict[str, list[dict]]:
    return {row["title"]: row["items"] for row in ctx["rows"]}


def _titles(items: list[dict]) -> list[str]:
    return [i["title"] for i in items]


def _door(get, door: str, user: str = "aoife") -> list[dict]:
    """The cards behind one of the library's doors on the home: its grid."""
    return get(f"/?all={door}", user=user).json()["grid"]["items"]


class TestWatchRows:
    def test_rows_come_in_order_with_all_their_items(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _schedule(conn, "502", 2)

        ctx = get("/").json()

        # The library's own rows are links on the home, each to a grid.
        assert [r["title"] for r in ctx["rows"]] == ["Up next", "New in the library"]
        assert [(d["name"], d["count"], d["unit"]) for d in ctx["doors"]] == [
            ("Movies", 2, "films"),
            ("TV", 1, "show"),
            ("Anime", 1, "show"),
        ]
        rows = _rows(ctx)
        assert _titles(_door(get, "movies")) == ["Glasshouse", "Brightwater"]
        assert _titles(rows["New in the library"]) == ["Glasshouse"]
        assert rows["Up next"][0]["href"] == "/watch/play/100?resume=1&from=%2F"
        assert rows["Up next"][0]["minutes_left"] == 80
        assert ctx["watch_error"] is None

    def test_anime_show_is_behind_the_anime_door_only(self, get):
        tv = _door(get, "tv")

        assert _titles(_door(get, "anime")) == ["Spirit Lanes"]
        assert _titles(tv) == ["The Long Coast"]
        assert (tv[0]["href"], tv[0]["ref"]) == ("/show/the-long-coast-500", "show-500")
        assert tv[0]["poster_url"] == "/api/poster/500"

    @pytest.mark.usefixtures("no_just_added")
    def test_nothing_scheduled_for_deletion_is_said_to_be_leaving(self, get, conn):
        _schedule(conn, "502", 2)
        _schedule(conn, "100", 5)

        ctx = get("/").json()

        assert "Leaving soon" not in _rows(ctx)
        cards = [i for row in ctx["rows"] for i in row["items"]]
        assert cards
        for card in cards:
            assert not {"leaving_days", "keep_id"} & card.keys()
            assert "leaving_season" not in card and "leaving_seasons" not in card

    def test_items_outside_scanned_libraries_appear_nowhere(self, get, conn):
        _schedule(conn, "900", 1)
        _play(conn, "aoife", "900", position=1200, duration=6000, item="900")

        ctx = get("/").json()

        titles = {i["title"] for row in ctx["rows"] for i in row["items"]}
        assert "Hidden Film" not in titles
        assert "Hidden Show" not in titles

    def test_one_persons_progress_is_invisible_to_another(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        ctx = get("/", user="cian").json()

        assert "Up next" not in _rows(ctx)
        assert ctx["banner"]["primary"]["label"] == "Play"
        assert ctx["banner"]["title"] == "Glasshouse"
        assert ctx["banner"]["ref"] == "movie-101"

    def test_a_seen_episode_reopened_for_a_moment_is_followed_by_the_next(self, get, conn):
        _play(conn, "aoife", "511", position=3000, duration=3000, item="501", show="500")
        _play(conn, "aoife", "511", position=10, duration=3000, item="501", show="500")

        [card] = _rows(get("/").json())["Up next"]

        assert card["subtitle"] == "S1 · E2"
        assert card["progress_pct"] is None

    def test_finished_episode_is_followed_by_the_next_unwatched_one(self, get, conn):
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")

        cw = _rows(get("/").json())["Up next"]

        assert cw == [
            {
                "kind": "show",
                "title": "The Long Coast",
                "subtitle": "S2 · E1",
                "poster_url": "/api/poster/500",
                "href": "/watch/play/521?from=%2F",
                "ref": None,
                "progress_pct": None,
                "minutes_left": None,
                "watched": False,
                "mark_kind": "episode",
                "mark_key": "521",
                "dismiss_ref": "show-500",
                "together": None,
                "tmdb_ref": None,
                "level": None,
            }
        ]

    @pytest.mark.parametrize("why", ["unreachable", "budget spent"])
    def test_a_season_that_cannot_be_read_is_not_jumped_over(
        self, get, conn, plex, monkeypatch, why
    ):
        plex.add_show(
            "500",
            "The Long Coast",
            {1: ("501", ["511", "512"]), 2: ("502", ["521", "522"]), 3: ("503", ["531"])},
        )
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")
        _mark(conn, "521", season="502", show="500")
        # Season 3 was read a moment ago; season 2, with 522 still unseen, cannot be now.
        kept = (time.monotonic() + 60, plex.episodes["503"])
        pages._next_episode_cache["season:503"] = kept
        if why == "unreachable":

            def fail(_key):
                raise PlexUnavailable("down")

            monkeypatch.setattr(plex, "get_season_episodes", fail)
        else:
            spent = pages._NEXT_EPISODE_COST + pages._SHOW_COST
            monkeypatch.setattr(pages, "_PLEX_LOOKUP_BUDGET", spent)

        assert "Up next" not in _rows(get("/").json())

    def test_a_season_gone_from_plex_is_passed_over(self, get, conn, plex, monkeypatch):
        plex.add_show(
            "500",
            "The Long Coast",
            {1: ("501", ["511", "512"]), 2: ("502", ["521"]), 3: ("503", ["531"])},
        )
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")
        _mark(conn, "521", season="502", show="500")
        real = plex.get_season_episodes

        def gone(key):
            if key == "502":
                raise PlexItemNotFound("Item not found in Plex")
            return real(key)

        monkeypatch.setattr(plex, "get_season_episodes", gone)

        for _ in range(2):  # the second time from the cache
            cw = _rows(get("/").json())["Up next"]
            assert [c["mark_key"] for c in cw] == ["531"]

    def test_a_long_history_of_finished_shows_makes_a_bounded_number_of_plex_calls(
        self, get, conn, plex, monkeypatch
    ):
        calls: list[str] = []
        real = plex.next_episode
        monkeypatch.setattr(plex, "next_episode", lambda key: calls.append(key) or real(key))
        for n in range(60):
            show = str(3000 + n)
            insert_media_item(
                conn,
                id=f"s{n}",
                plex_rating_key=f"s{n}",
                title=f"Show {n}",
                show_title=f"Show {n}",
                media_type="tv_season",
                season_number=1,
                show_rating_key=show,
                plex_library_id=1,
            )
            _play(conn, "aoife", f"e{n}", position=3000, duration=3000, item=f"s{n}", show=show)

        assert get("/").status_code == 200
        assert 0 < len(calls) <= pages._PLEX_LOOKUP_BUDGET

    def test_continue_watching_stops_filling_at_its_cap(self, get, conn):
        for n in range(30):
            _play(conn, "aoife", f"{4000 + n}", position=600, duration=6000, item=f"{4000 + n}")
            insert_media_item(
                conn, id=f"{4000 + n}", plex_rating_key=f"{4000 + n}", title=f"Film {n}"
            )

        cw = _rows(get("/").json())["Up next"]

        assert len(cw) == pages._CONTINUE_LIMIT

    def test_show_with_nothing_left_drops_out(self, get, conn):
        _play(conn, "aoife", "611", position=3000, duration=3000, item="601", show="600")

        assert "Up next" not in _rows(get("/").json())

    def test_banner_resumes_the_latest_episode_in_progress(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=60)
        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        banner = get("/").json()["banner"]

        assert banner["title"] == "The Long Coast"
        assert banner["line"] == 'Season 2 · Episode 2 · "Episode 522" · 30 min left'
        assert banner["primary"] == {
            "label": "Resume",
            "href": "/watch/play/522?resume=1&from=%2F",
        }
        assert banner["episodes_href"] == "/show/the-long-coast-500/season-2"
        assert banner["href"] == "/show/the-long-coast-500"
        assert banner["progress_pct"] == 40
        assert banner["ref"] == "show-500"

    def test_with_nothing_half_watched_the_banner_offers_the_next_episode(self, get, conn):
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")

        ctx = get("/").json()

        banner, [card] = ctx["banner"], _rows(ctx)["Up next"]
        assert (banner["title"], banner["ref"]) == ("The Long Coast", "show-500")
        assert (banner["why"]["kind"], banner["progress_pct"]) == ("resume", None)
        assert banner["line"] == 'Season 2 · Episode 1 · "Episode 521"'
        assert banner["line_short"] == "S2 · E1"
        assert banner["primary"] == {"label": "Play", "href": "/watch/play/521?from=%2F"}
        assert banner["episodes_href"] == "/show/the-long-coast-500/season-2"
        assert (banner["dismiss_ref"], banner["mark_key"]) == ("show-500", "521")
        assert banner["primary"]["href"] == card["href"]
        assert get("/", user="cian").json()["banner"]["title"] == "Glasshouse"

    def test_a_title_watched_together_says_with_whom_on_its_card_and_the_banner(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=60)
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")
        _play(conn, "cian", "512", position=3000, duration=3000, item="501", show="500")
        aoife, cian = _ids(conn, "aoife", "cian")
        _share_a_tv(conn, aoife, cian)
        with conn:
            conn.execute("INSERT INTO watch_together VALUES ('500', ?, ?, '2026')", (aoife, cian))

        ctx = get("/").json()
        show, film = _rows(ctx)["Up next"]
        assert show["together"] == {
            "names": ["cian"],
            "long": "With cian",
            "avatar": show["together"]["avatar"],
        }
        assert show["together"]["avatar"].startswith("/")
        assert film["together"] is None
        assert ctx["banner"]["together"] == show["together"]
        # The other of the two is told the same of the one.
        theirs = get("/", user="cian").json()
        assert _rows(theirs)["Up next"][0]["together"]["names"] == ["aoife"]

    def test_a_film_watched_together_says_so_and_no_longer_once_they_share_no_tv(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        aoife, cian = _ids(conn, "aoife", "cian")
        _share_a_tv(conn, aoife, cian)
        with conn:
            conn.execute("INSERT INTO watch_together VALUES ('100', ?, ?, '2026')", (aoife, cian))

        [card] = _rows(get("/").json())["Up next"]
        assert card["together"]["long"] == "With cian"

        with conn:
            conn.execute("DELETE FROM tv_people WHERE user_id = ?", (cian,))
        ctx = get("/").json()
        assert _rows(ctx)["Up next"][0]["together"] is None
        assert ctx["banner"]["together"] is None

    @pytest.mark.parametrize(
        ("others", "long"),
        [
            (["bran"], "With bran and cian"),
            (["bran", "dara"], "With bran and 2 others"),
        ],
    )
    def test_several_watched_with_are_named_briefly(self, get, conn, others, long):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        for name in others:
            insert_admin_user(conn, username=name, role="viewer")
        ids = _ids(conn, "aoife", "cian", *others)
        _share_a_tv(conn, *ids)
        with conn:
            conn.executemany(
                "INSERT INTO watch_together VALUES ('100', ?, ?, '2026')",
                [(ids[0], other) for other in ids[1:]],
            )

        [card] = _rows(get("/").json())["Up next"]
        assert card["together"]["long"] == long
        assert card["together"]["names"] == sorted(["cian", *others])

    def test_the_banner_stands_for_the_first_card_whichever_kind_it_is(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=60)
        _play(conn, "aoife", "511", position=3000, duration=3000, item="501", show="500")

        ctx = get("/").json()
        banner, cards = ctx["banner"], _rows(ctx)["Up next"]
        assert [c["dismiss_ref"] for c in cards] == ["show-500", "movie-100"]
        assert banner["dismiss_ref"] == "show-500"
        assert banner["primary"] == {"label": "Play", "href": cards[0]["href"]}

        dismiss(conn, "aoife", "500", NOW)
        ctx = get("/").json()
        banner, [card] = ctx["banner"], _rows(ctx)["Up next"]
        assert banner["ref"] == "movie-100"
        assert banner["href"] == "/movie/brightwater-2024-100"
        assert banner["primary"] == {"label": "Resume", "href": card["href"]}

        dismiss(conn, "aoife", "100", NOW)
        banner = get("/").json()["banner"]
        assert banner["why"]["words"].startswith("New in the library · added ")
        assert banner["href"].startswith(("/movie/", "/show/"))
        assert banner["href"].endswith("-" + banner["ref"].partition("-")[2])

    def test_the_banner_uses_the_wide_backdrop_of_its_title(self, get, conn):
        assert get("/").json()["banner"]["backdrop_url"] == "/api/poster/101?kind=art"

        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        assert get("/").json()["banner"]["backdrop_url"] == "/api/poster/500?kind=art"

    def test_the_banner_names_tmdbs_backdrop_to_try_next(self, get, conn):
        banner = get("/").json()["banner"]
        assert banner["next_backdrop_url"] == "/api/poster/101?kind=art&source=tmdb"

        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        banner = get("/").json()["banner"]
        assert banner["next_backdrop_url"] == "/api/poster/500?kind=art&source=tmdb"

    def test_the_banner_carries_the_poster_apart_from_the_backdrop(self, get, conn):
        assert get("/").json()["banner"]["poster_url"] == "/api/poster/101"

        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        assert get("/").json()["banner"]["poster_url"] == "/api/poster/500"

    def test_the_banner_says_continue_watching_for_a_title_in_progress(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        why = get("/").json()["banner"]["why"]
        assert why == {"kind": "resume", "words": "Continue watching · you watched it today"}

    def test_the_newest_title_is_recently_added_only_within_the_rows_window(self, get, conn):
        assert get("/").json()["banner"]["why"]["words"] == "New in the library · added 2 days ago"

        added = (NOW - timedelta(days=pages.RECENT_DAYS + 10)).isoformat()
        conn.execute("UPDATE media_items SET added_at = ? WHERE id = '101'", (added,))
        conn.commit()
        ctx = get("/").json()

        assert "New in the library" not in _rows(ctx)
        assert ctx["banner"]["title"] == "Glasshouse"
        assert ctx["banner"]["why"] == {"kind": "recent", "words": "From your library"}

    def test_plex_not_set_up_still_lists_the_library(self, get, conn):
        conn.execute("DELETE FROM settings WHERE key IN ('plex_url', 'plex_token')")
        conn.commit()

        ctx = get("/").json()

        assert ctx["watch_error"] == "not_set_up"
        assert "movies" in {d["id"] for d in ctx["doors"]}

    def test_plex_unreachable_is_reported_and_rows_still_built(self, get, conn, plex):
        plex.error = PlexUnavailable("Plex could not be reached")
        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        ctx = get("/").json()

        assert ctx["watch_error"] is None
        assert ctx["plex_unreachable"] is True
        assert _rows(ctx)["Up next"][0]["href"].startswith("/watch/play/522?resume=1")
        assert "movies" in {d["id"] for d in ctx["doors"]}

    def test_plex_down_is_reported_even_when_no_episode_needs_it(self, get, conn, plex):
        plex.error = PlexUnavailable("Plex could not be reached")
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        ctx = get("/").json()

        assert ctx["plex_unreachable"] is True
        assert "Up next" in _rows(ctx)

    def test_a_good_reachability_check_is_reused_for_a_while(self, get, plex, monkeypatch):
        pings = []
        monkeypatch.setattr(plex, "ping", lambda: pings.append(1), raising=False)

        first, second = get("/").json(), get("/").json()

        assert first["plex_unreachable"] is False and second["plex_unreachable"] is False
        assert len(pings) == 1

    def test_a_finished_show_is_not_looked_up_again_on_the_next_load(self, get, conn, plex):
        _play(conn, "aoife", "611", position=2900, duration=3000, item="601", show="600")
        lookups = []
        real = plex.next_episode
        plex.next_episode = lambda key: lookups.append(key) or real(key)

        get("/")
        ctx = get("/").json()

        assert len(lookups) == 1
        assert "Up next" not in _rows(ctx)

    def test_in_progress_movie_shows_its_bar_behind_the_movies_door(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        movies = {c["title"]: c for c in _door(get, "movies")}

        assert movies["Brightwater"]["progress_pct"] == 20
        assert movies["Glasshouse"]["progress_pct"] is None

    def test_movie_captions_say_movie_and_use_hours(self, get, conn):
        _play(conn, "aoife", "100", position=6000 - 3120, duration=6000, item="100")
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101", minutes_ago=20)

        cards = _rows(get("/").json())["Up next"]

        assert [c["subtitle"] for c in cards] == ["Movie · 52 min left", "Movie · 1 h 20 min left"]
        assert pages.duration_text(100) == "1 h 40 min"
        assert pages.duration_text(120) == "2 h"

    @pytest.mark.parametrize(
        "origin",
        [
            "//evil.example/x",
            "https://evil.example/",
            "/watch/../admin",
            "/watch/show/5/x",
            "/#title=",
            "/#title=movie-1/x",
            "/#title=tmdb-show-1",
            "/#title=rec-1&x=1",
            "/#title=movie-1&season=2",
            "/#title=show-1&season=",
            "/#x=movie-1",
            "/?q=a%0d%0ab",
            "/?q=a%C2%85b",
            "/?q=a%E2%80%A8b",
            "/?genre=action&x=%00",
            "/?" + "x=1&" * 60,
            "/?genre=action&x=1#title=movie-1&x=1",
            "/?genre=action#x=1",
            "/?genre=action#title=movie-1/x",
            "/?genre=action\n",
            "/watch/?genre=action",
            "/watch/show/5?genre=action",
            "//watch?genre=action",
            "https://evil.example/watch?genre=action",
            "/watch@evil.example/?genre=action",
            "/show/the-long-coast",
            "/show/the-long-coast-500/season-",
            "/show/the-long-coast-500/x",
            "/movie/her-412/season-2",
            "/show//evil.example-1",
            "/settings/users",
            "/storage/x",
            "/person/jane",
        ],
    )
    def test_back_origin_outside_the_allow_list_is_ignored(self, origin):
        assert pages.safe_origin(origin) is None

    @pytest.mark.parametrize(
        "origin",
        [
            "/#title=movie-100",
            "/#title=show-500",
            "/#title=show-500&season=2",
            "/#title=tmdb-tv-7",
            "/#title=rec-3",
            "/#title=pick-3",
            "/?genre=action&type=movie&sort=top_rated&where=library&decade=1990s",
            "/?person=9001#title=movie-100",
            "/?like=show-12#title=movie-100",
            "/?like=tmdb-tv-7",
            "/?q=the+long+coast%26%23#title=show-500",
            "/?all=popular_movies&sort=az",
            "/?view=list&q=a&type=tv&sort=added_desc&page=2&per_page=50",
            "/show/the-long-coast-500",
            "/show/500/season-2",
            "/movie/her-2013-412",
            "/movie/dune-2021-tmdb438631",
            "/show/dark-pick12",
            "/all/popular_movies?sort=az",
            "/genre/action?type=movie&decade=1990s",
            "/person/9001-jane-doe",
            "/search?q=the+long+coast%26%23",
            "/storage/evicted",
            "/storage/films",
        ],
    )
    def test_back_may_return_to_a_title_open_on_the_watch_page(self, get, origin):
        ctx = get(f"/watch/play/511?from={quote(origin, safe='')}").json()

        assert ctx["back_href"] == origin

    def test_a_player_that_cannot_open_still_leads_back_where_the_person_was(
        self, get, plex, monkeypatch
    ):
        def fail(_key):
            raise PlexUnavailable("down")

        monkeypatch.setattr(plex, "get_item", fail)
        origin = quote("/?genre=action", safe="")
        assert get(f"/watch/play/100?from={origin}").json()["back_href"] == "/?genre=action"
        assert get("/watch/play/100?from=//evil.example").json()["back_href"] == "/"

    @pytest.mark.parametrize(
        ("origin", "kept"),
        [
            ("/?x=1", "/"),
            ("/?", "/"),
            (
                "/?genre=action&utm_source=mail#title=movie-1",
                "/?genre=action#title=movie-1",
            ),
            ("/?genre=action&genre=drama", "/?genre=action"),
            ("/?genre=../admin&sort=newest", "/?sort=newest"),
            ("/?person=abc", "/"),
            ("/?person=%D9%A1", "/"),
            ("/?like=pick-3", "/"),
            ("/?like=movie-1x", "/"),
            ("/?all=//evil.example", "/"),
            ("/?view=grid", "/"),
            ("/?decade=1990", "/"),
            ("/?genre", "/"),
            ("/?next=//evil.example&q=a", "/?q=a"),
            ("/?q=" + "a" * 201, "/?q=" + "a" * 200),
            ("/?q=a%C2%A0b%E2%80%8D%E2%80%8B", "/?q=a%C2%A0b%E2%80%8D%E2%80%8B"),
        ],
    )
    def test_what_a_page_does_not_carry_is_left_out_of_the_way_back(self, origin, kept):
        assert pages.safe_origin(origin) == kept

    @pytest.mark.parametrize(
        ("origin", "kept"),
        [
            ("/watch", "/"),
            ("/watch#title=show-500", "/#title=show-500"),
            ("/watch?genre=action&x=1#title=movie-1", "/?genre=action#title=movie-1"),
        ],
    )
    def test_a_way_back_saved_at_watch_s_old_address_leads_to_the_root(self, origin, kept):
        assert pages.safe_origin(origin) == kept

    def test_text_in_a_search_to_go_back_to_stays_text(self):
        assert pages.safe_origin("/?q=<b>//evil.example") == ("/?q=%3Cb%3E%2F%2Fevil.example")

    def test_back_returns_to_where_the_person_came_from(self, get):
        origin = "/watch/show/500?season=2"
        ctx = get(f"/watch/play/511?from={quote(origin, safe='')}").json()

        assert ctx["back_href"] == origin
        assert get("/watch/play/511?from=https%3A%2F%2Fevil.example").json()["back_href"] == (
            "/show/the-long-coast-500/season-1"
        )


def test_a_page_takes_the_role_its_session_check_read_and_asks_again_for_nobody_else(
    library,
):
    asked = SimpleNamespace(state=SimpleNamespace(username="aoife", user_role="admin"))

    assert pages._is_admin(asked, None, "aoife") is True
    assert pages._is_admin(SimpleNamespace(state=SimpleNamespace()), library, "aoife") is False


def _add_movie(conn, key: str, title: str, added_at: str | datetime, **fields) -> None:
    insert_media_item(conn, id=key, plex_rating_key=key, title=title, added_at=added_at, **fields)


def _mark(conn, *keys: str, season: str = "501", show: str | None = "500", user="aoife") -> None:
    mark_watched(conn, user, [MarkTarget(k, season, show, 3000) for k in keys], NOW)


def _count_episodes(conn, **counts: int) -> None:
    for item_id, count in counts.items():
        conn.execute(
            "UPDATE media_items SET episode_count = ? WHERE id = ?", (count, item_id.strip("s"))
        )
    conn.commit()


class TestLibraryRowOrder:
    def test_films_are_newest_first_ties_by_title_and_no_date_last(self, get, conn):
        day = (NOW - timedelta(days=100)).isoformat()
        _add_movie(conn, "103", "Zephyr", day)
        _add_movie(conn, "104", "alder", day)
        _add_movie(conn, "105", "Aaa Undated", "")

        assert _titles(_door(get, "movies")) == [
            "Glasshouse",
            "alder",
            "Zephyr",
            "Brightwater",
            "Aaa Undated",
        ]

    def test_shows_come_by_their_latest_season_as_in_all_titles(self, get, conn, admin):
        for season, show, title, number, days in (
            ("801", "800", "Zebra Street", 1, 300),
            ("802", "800", "Zebra Street", 2, 5),
            ("811", "810", "Badger", 1, 50),
        ):
            insert_media_item(
                conn,
                id=season,
                plex_rating_key=season,
                title=title,
                show_title=title,
                media_type="tv_season",
                season_number=number,
                show_rating_key=show,
                added_at=NOW - timedelta(days=days),
            )

        listed = get("/?all=tv", user=admin).json()["grid"]["items"]

        assert _titles(_door(get, "tv")) == ["Zebra Street", "Badger", "The Long Coast"]
        assert [t for t in _titles(listed) if t != "Hidden Show"] == _titles(_door(get, "tv"))

    @pytest.mark.usefixtures("no_just_added")
    def test_a_long_row_says_where_its_first_page_ends(self, get, conn, monkeypatch):
        monkeypatch.setattr(pages, "ROW_PAGE_SIZE", 1)

        [short] = [r for r in get("/").json()["rows"] if r["title"] == "New in the library"]
        _add_movie(conn, "103", "Zephyr", NOW - timedelta(days=3))
        [long] = [r for r in get("/").json()["rows"] if r["title"] == "New in the library"]

        assert (short["kind"], short["next"]) == ("recent", None)
        assert (long["kind"], long["page_size"]) == ("recent", 1)
        assert long["next"] is not None

    @pytest.mark.usefixtures("no_just_added")
    def test_a_long_row_carries_its_full_count_not_its_first_page(self, get, conn, monkeypatch):
        monkeypatch.setattr(pages, "ROW_PAGE_SIZE", 1)
        _add_movie(conn, "103", "Zephyr", NOW - timedelta(days=3))

        [row] = [r for r in get("/").json()["rows"] if r["title"] == "New in the library"]

        assert (len(row["items"]), row["total"]) == (1, 2)

    def test_the_page_reads_progress_of_only_the_cards_a_row_shows(self, get, conn, monkeypatch):
        monkeypatch.setattr(pages, "ROW_PAGE_SIZE", 2)
        for n in range(6):
            _add_movie(conn, f"2{n}", f"Film {n}", NOW - timedelta(days=60 + n))
        read: list[str] = []
        real = pages.get_progress
        monkeypatch.setattr(
            pages, "get_progress", lambda c, u, keys: real(c, u, read.extend(keys) or keys)
        )

        get("/")

        # Films only behind the Movies door are not read for the home; each read is once.
        assert not {f"2{n}" for n in range(6)} & set(read)
        assert len(read) == len(set(read))

    def test_a_row_opened_as_a_grid_reads_beyond_its_first_page(self, get, conn, monkeypatch):
        monkeypatch.setattr(pages, "ROW_PAGE_SIZE", 1)
        for n in range(3):
            _add_movie(conn, f"2{n}", f"Film {n}", NOW - timedelta(days=60 + n))

        ctx = get("/?all=movies").json()

        assert _titles(ctx["grid"]["items"]) == [
            "Glasshouse",
            "Film 0",
            "Film 1",
            "Film 2",
            "Brightwater",
        ]
        assert ctx["grid"]["total"] == 5
        assert ctx["grid"]["next"] is None

        # Five films and the two shows.
        assert len(get("/?all=library").json()["grid"]["items"]) == 7

    @pytest.mark.usefixtures("no_just_added")
    def test_recently_added_mixes_films_and_shows_newest_first_and_pages(
        self, get, conn, monkeypatch
    ):
        monkeypatch.setattr(pages, "ROW_PAGE_SIZE", 2)
        _add_movie(conn, "103", "Zephyr", NOW - timedelta(days=3))
        added = (NOW - timedelta(days=1)).isoformat()
        conn.execute("UPDATE media_items SET added_at = ? WHERE id = '502'", (added,))
        conn.commit()

        ctx = get("/").json()

        row = next(r for r in ctx["rows"] if r["title"] == "New in the library")
        assert _titles(row["items"]) == ["The Long Coast", "Glasshouse"]
        assert _titles(get("/?all=recent").json()["grid"]["items"]) == [
            "The Long Coast",
            "Glasshouse",
            "Zephyr",
        ]
        assert row["next"] is not None
        assert row["library"] is False
        assert ctx["banner"]["ref"] == "show-500"

    def test_a_film_of_a_known_year_says_it(self, get, conn):
        _add_movie(conn, "103", "Zephyr", NOW, file_path="/films/Zephyr (2026)/Zephyr.mkv")

        assert {c["title"]: c["subtitle"] for c in _door(get, "movies")}["Zephyr"] == "Movie · 2026"

    @pytest.mark.usefixtures("no_just_added")
    def test_the_year_plex_gave_stands_over_the_folders_in_every_row(self, get, conn):
        _add_movie(conn, "103", "Zephyr", NOW, file_path="/films/Zephyr (2026)/Zephyr.mkv")
        _add_movie(conn, "104", "Bare", NOW, file_path="/films/Bare.mkv")
        conn.execute("UPDATE media_items SET year = 1983 WHERE id = '103'")
        conn.commit()

        rows = _rows(get("/").json())

        for cards in (_door(get, "movies"), rows["New in the library"]):
            captions = {c["title"]: c["subtitle"] for c in cards}
            assert captions["Zephyr"] == "Movie · 1983"
            assert captions.get("Bare", "Movie") == "Movie"


class TestMarks:
    def test_a_seen_film_keeps_its_mark_through_a_replay(self, get, conn):
        _play(conn, "aoife", "100", position=6000, duration=6000, item="100", minutes_ago=99)
        _play(conn, "aoife", "100", position=300, duration=6000, item="100")

        mine = {c["title"]: c for c in _door(get, "movies")}
        theirs = {c["title"]: c for c in _door(get, "movies", user="cian")}

        assert (mine["Brightwater"]["watched"], mine["Glasshouse"]["watched"]) == (True, False)
        assert theirs["Brightwater"]["watched"] is False
        assert (mine["Brightwater"]["mark_kind"], mine["Brightwater"]["mark_key"]) == (
            "movie",
            "100",
        )

    def test_a_show_is_marked_once_every_counted_episode_is_seen(self, get, conn):
        _mark(conn, "511", "512")
        _count_episodes(conn, s501=2, s502=2)
        [partly] = _door(get, "tv")
        _mark(conn, "521", "522", "523", season="502")  # one more than the scan counted
        [seen] = _door(get, "tv")

        assert (partly["watched"], partly["subtitle"]) == (False, "TV · 2 seasons · 2 left")
        assert (seen["watched"], seen["subtitle"]) == (True, "TV · 2 seasons")

    def test_a_show_no_scan_has_counted_has_no_mark(self, get, conn):
        _mark(conn, "511", "512")
        _mark(conn, "521", "522", season="502")
        _count_episodes(conn, s501=2)

        [show] = _door(get, "tv")

        assert (show["watched"], show["subtitle"]) == (False, "TV · 2 seasons")

    def test_the_banner_and_its_card_can_be_dismissed(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _play(conn, "aoife", "511", position=900, duration=3000, item="501", show="500")
        dismiss(conn, "aoife", "500", NOW)

        ctx = get("/").json()

        [card] = _rows(ctx)["Up next"]
        assert card["dismiss_ref"] == ctx["banner"]["dismiss_ref"] == "movie-100"
        assert ctx["banner"]["mark_key"] == "100"

    def test_a_banner_of_the_newest_title_has_nothing_to_dismiss(self, get):
        banner = get("/").json()["banner"]
        assert (banner["dismiss_ref"], banner["mark_key"]) == (None, "101")

    def test_the_next_episode_is_found_past_more_than_twenty_seen_ones(self, get, conn, plex):
        season1 = [str(3000 + n) for n in range(1, 31)]
        plex.add_show("300", "Long Run", {1: ("301", season1), 2: ("302", ["3101", "3102"])})
        insert_media_item(
            conn,
            id="301",
            plex_rating_key="301",
            title="Long Run",
            show_title="Long Run",
            media_type="tv_season",
            season_number=1,
            show_rating_key="300",
        )
        _play(conn, "aoife", "3001", position=3000, duration=3000, item="301", show="300")
        _mark(conn, *season1, season="301", show="300")

        [card] = _rows(get("/").json())["Up next"]

        assert (card["subtitle"], card["mark_key"]) == ("S2 · E1", "3101")

    def test_reading_past_seen_episodes_stays_within_the_page_budget(
        self, get, conn, plex, monkeypatch
    ):
        seasons = {n: (str(4000 + n), [str(40000 + n)]) for n in range(1, 120)}
        plex.add_show("400", "Endless", seasons)
        insert_media_item(
            conn,
            id="4001",
            plex_rating_key="4001",
            title="Endless",
            show_title="Endless",
            media_type="tv_season",
            season_number=1,
            show_rating_key="400",
        )
        _play(conn, "aoife", "40001", position=3000, duration=3000, item="4001", show="400")
        _mark(conn, *[e for _, [e] in seasons.values()], season="4001", show="400")
        calls: list[str] = []
        real = plex.get_season_episodes
        monkeypatch.setattr(plex, "get_season_episodes", lambda k: calls.append(k) or real(k))

        assert get("/").status_code == 200

        assert 0 < len(calls) <= pages._PLEX_LOOKUP_BUDGET


@pytest.fixture
def title(app_factory, conn, library, plex, monkeypatch):
    """GET *path* of the title API, as Watch's title page asks it, signed in as *user*."""
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    monkeypatch.setattr(catalog_api, "now_utc", lambda: NOW)
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: None)
    app = app_factory(catalog_api.router, conn=conn)

    def _get(path: str, user: str = "aoife"):
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, user))
        return client.get(path)

    return _get


_PLAY_FROM_TITLE = "from=%2Fshow%2Fthe-long-coast-500"


class TestOldTitleAddresses:
    """A title's own address of before opens Watch's title page."""

    @pytest.fixture
    def old(self, app_factory, conn, library):
        app = app_factory(pages.router, conn=conn)

        def _get(path: str):
            client = TestClient(app, follow_redirects=False)
            client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
            return client.get(path)

        return _get

    @pytest.mark.parametrize(
        ("path", "there"),
        [
            ("/watch/movie/100", "/movie/brightwater-2024-100"),
            ("/watch/show/500", "/show/the-long-coast-500"),
            ("/watch/show/500?season=2", "/show/the-long-coast-500/season-2"),
        ],
    )
    def test_it_opens_the_title_on_watch_and_keeps_its_season(self, old, path, there):
        resp = old(path)

        assert resp.status_code == 301
        assert resp.headers["location"] == there

    @pytest.mark.parametrize("path", ["/watch/movie/abc", "/watch/show/1-2", "/watch/show/abc"])
    def test_an_address_that_names_no_title_is_not_found(self, old, path):
        assert old(path).status_code == 404

    def test_a_season_no_show_has_is_left_off(self, old):
        assert old("/watch/show/500?season=99999").headers["location"] == "/show/the-long-coast-500"

    def test_a_film_evicted_since_opens_its_page_as_evicted(self, old, conn):
        audit_id = log_audit(conn, "100", "evicted", "for:Quiet Engines")
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=4242,
            tvdb_id=None,
            season_number=None,
            title="Brightwater",
        )
        conn.commit()

        resp = old("/watch/movie/100")

        assert resp.status_code == 301
        assert resp.headers["location"] == "/movie/brightwater-tmdb4242"


class TestShowTitle:
    def test_the_main_button_skips_a_first_episode_already_seen(self, title, conn):
        _mark(conn, "511")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Play S1 · E2"

    def test_a_seen_episode_reopened_for_a_moment_gives_way_to_the_next_unseen(self, title, conn):
        _play(conn, "aoife", "511", position=3000, duration=3000, item="501", show="500")
        _play(conn, "aoife", "511", position=10, duration=3000, item="501", show="500")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Play S1 · E2"

    def test_a_seen_episode_being_replayed_is_resumed(self, title, conn):
        _play(conn, "aoife", "511", position=3000, duration=3000, item="501", show="500")
        _play(conn, "aoife", "511", position=900, duration=3000, item="501", show="500")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Resume S1 · E1"

    def test_after_the_last_episode_it_plays_an_earlier_one_never_seen(self, title, conn):
        _play(conn, "aoife", "522", position=3000, duration=3000, item="502", show="500")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Play S1 · E1"

    def test_with_every_episode_seen_it_starts_over(self, title, conn):
        _mark(conn, "511", "512")
        _mark(conn, "521", "522", season="502")
        _count_episodes(conn, s501=2, s502=2)
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Play S1 · E1"

    def test_a_marked_episode_is_never_the_place_to_resume(self, title, conn):
        _play(conn, "aoife", "511", position=900, duration=3000, item="501", show="500")
        _mark(conn, "521", season="502")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Resume S1 · E1"

    def test_a_show_with_only_a_later_episode_marked_begins_at_its_first(self, title, conn):
        _mark(conn, "521", season="502")
        assert title("/api/watch/title/show-500").json()["play"]["label"] == "Play S1 · E1"

    def test_the_next_episode_is_found_past_more_than_twenty_seen_ones(self, title, conn, plex):
        season1 = [str(3000 + n) for n in range(1, 31)]
        plex.add_show("300", "Long Run", {1: ("301", season1), 2: ("302", ["3101", "3102"])})
        insert_media_item(
            conn,
            id="301",
            plex_rating_key="301",
            title="Long Run",
            show_title="Long Run",
            media_type="tv_season",
            season_number=1,
            show_rating_key="300",
        )
        _play(conn, "aoife", "3001", position=3000, duration=3000, item="301", show="300")
        _mark(conn, *season1, season="301", show="300")

        assert title("/api/watch/title/show-300").json()["play"]["label"] == "Play S2 · E1"

    def test_seasons_and_episodes_say_what_is_seen_and_what_to_mark(self, title, conn):
        _mark(conn, "511", "512")
        _mark(conn, "521", season="502")
        _count_episodes(conn, s501=2, s502=2)

        body = title("/api/watch/title/show-500").json()

        assert [(s["key"], s["watched"]) for s in body["seasons"]] == [
            ("501", True),
            ("502", False),
        ]
        assert [(e["key"], e["watched"], e["state"]) for e in body["episodes"]] == [
            ("521", True, "watched"),
            ("522", False, "none"),
        ]
        assert (body["watched"], body["mark_key"]) == (False, "500")

    @staticmethod
    def _open_on_season_2(plex, conn, counts: dict[str, int]) -> None:
        """The title opens on season 2, so season 1's episodes are not read; Plex counts each
        season's episodes as *counts* says."""
        show = plex.shows["500"]
        plex.shows["500"] = replace(
            show, seasons=[replace(s, episode_count=counts[s.rating_key]) for s in show.seasons]
        )
        _play(conn, "aoife", "521", position=1200, duration=3000, item="502", show="500")

    def test_a_season_not_read_nor_counted_by_a_scan_is_watched_once_its_episodes_are(
        self, title, conn, plex
    ):
        self._open_on_season_2(plex, conn, {"501": 2, "502": 2})
        _mark(conn, "511", "512")

        seasons = title("/api/watch/title/show-500").json()["seasons"]

        assert [(s["key"], s["watched"]) for s in seasons] == [("501", True), ("502", False)]

    def test_a_season_not_read_with_an_episode_new_since_the_scan_is_not_watched(
        self, title, conn, plex
    ):
        self._open_on_season_2(plex, conn, {"501": 3, "502": 2})
        _mark(conn, "511", "512")
        _count_episodes(conn, s501=2)

        seasons = title("/api/watch/title/show-500").json()["seasons"]

        assert [(s["key"], s["watched"]) for s in seasons] == [("501", False), ("502", False)]

    def test_a_replay_of_a_seen_episode_keeps_its_mark(self, title, conn):
        for key, replayed in (("511", 10), ("512", 900)):
            _play(conn, "aoife", key, position=3000, duration=3000, item="501", show="500")
            _play(conn, "aoife", key, position=replayed, duration=3000, item="501", show="500")

        episodes = title("/api/watch/title/show-500/season/1").json()["episodes"]

        assert [(e["state"], e["watched"]) for e in episodes] == [
            ("watched", True),
            ("in_progress", True),
        ]

    def test_a_new_episode_unmarks_its_season_before_any_scan(self, title, conn, plex):
        _mark(conn, "521", "522", season="502")
        _count_episodes(conn, s502=1)
        plex.add_show(
            "500", "The Long Coast", {1: ("501", ["511"]), 2: ("502", ["521", "522", "523"])}
        )

        season = title("/api/watch/title/show-500/season/2").json()

        assert season["watched"] is False

    def test_an_episode_plex_has_no_still_for_is_given_no_picture_address(self, title, plex):
        plex.episodes["501"][0] = replace(plex.episodes["501"][0], thumb=None)

        body = title("/api/watch/title/show-500").json()

        assert [e["thumb_url"] for e in body["episodes"]] == [None, "/api/watch/thumb/512?w=360"]

    def test_episode_states_and_resume_of_the_episode_in_progress(self, title, conn):
        _play(
            conn,
            "aoife",
            "511",
            position=3000,
            duration=3000,
            item="501",
            show="500",
            minutes_ago=60,
        )
        _play(conn, "aoife", "512", position=1200, duration=3000, item="501", show="500")

        body = title("/api/watch/title/show-500").json()

        assert (body["play"]["label"], body["play"]["href"]) == (
            "Resume S1 · E2",
            f"/watch/play/512?resume=1&{_PLAY_FROM_TITLE}",
        )
        assert [s["selected"] for s in body["seasons"]] == [True, False]
        assert [e["state"] for e in body["episodes"]] == ["watched", "in_progress"]
        assert body["episodes"][1]["minutes_left"] == 30
        assert body["episodes"][0]["thumb_url"] == "/api/watch/thumb/511?w=360"
        assert (body["year"], body["year_end"], body["season_count"], body["genres"]) == (
            2021,
            2024,
            2,
            ["Drama"],
        )

    def test_after_a_finished_episode_plays_the_next_one_in_its_season(self, title, conn):
        _play(conn, "aoife", "512", position=3000, duration=3000, item="501", show="500")

        body = title("/api/watch/title/show-500").json()

        assert (body["play"]["label"], body["play"]["href"]) == (
            "Play S2 · E1",
            f"/watch/play/521?{_PLAY_FROM_TITLE}",
        )
        assert [s["selected"] for s in body["seasons"]] == [False, True]
        assert [e["state"] for e in body["episodes"]] == ["none", "none"]

    def test_nothing_played_starts_at_the_first_episode(self, title):
        body = title("/api/watch/title/show-500").json()
        season = title("/api/watch/title/show-500/season/2").json()

        assert (body["play"]["label"], body["play"]["href"]) == (
            "Play S1 · E1",
            f"/watch/play/511?{_PLAY_FROM_TITLE}",
        )
        assert [e["number"] for e in season["episodes"]] == [1, 2]
        assert season["episodes"][0]["href"] == f"/watch/play/521?{_PLAY_FROM_TITLE}%2Fseason-2"

    def test_a_season_scheduled_for_deletion_is_not_said_to_leave(self, title, conn):
        _schedule(conn, "502", 3)

        body = title("/api/watch/title/show-500").json()

        assert "leaving" not in body and "leaving_seasons" not in body
        assert not any(s["evicted"] for s in body["now"]["seasons"])

    @pytest.mark.parametrize("key", ["700", "999"])
    def test_show_outside_scanned_libraries_is_refused(self, title, key):
        assert title(f"/api/watch/title/show-{key}").status_code == 404

    def test_plex_unreachable_says_so_with_nothing_to_play(self, title, plex):
        plex.error = PlexUnavailable("Plex could not be reached")

        body = title("/api/watch/title/show-500").json()

        assert (body["title"], body["play"], body["episodes"]) == ("The Long Coast", None, [])
        assert body["plex_error"] == "unreachable"

    def test_a_show_gone_from_plex_says_it_is_gone(self, title, plex):
        del plex.shows["500"]

        assert title("/api/watch/title/show-500").json()["plex_error"] == "gone"

    def test_a_show_plex_answers_for_has_no_error(self, title):
        assert title("/api/watch/title/show-500").json()["plex_error"] is None

    def test_a_show_with_no_episode_to_play_offers_no_play(self, title, plex):
        plex.add_show("500", "The Long Coast", {1: ("501", [])})

        assert title("/api/watch/title/show-500").json()["play"] is None


class TestOpenRow:
    """?all=<row>: the row as a grid."""

    def test_a_row_all_on_the_page_is_drawn_whole(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101")
        ctx = get("/?all=continue").json()
        assert ctx["grid"]["items"] == ctx["rows"][0]["items"]
        assert (ctx["grid"]["title"], ctx["grid"]["total"]) == ("Up next", 2)
        assert ctx["page_data"]["grid"] == {
            "id": "continue",
            "total": 2,
            "next": None,
            "counts": None,
            "fact": None,
            "empty": None,
        }
        sorted_grid = get("/?all=continue&sort=az").json()["grid"]
        assert [i["title"] for i in sorted_grid["items"]] == ["Brightwater", "Glasshouse"]

    def test_a_row_with_nothing_in_it_opens_empty(self, get):
        grid = get("/?all=continue").json()["grid"]
        assert (grid["title"], grid["items"], grid["total"]) == ("Up next", [], 0)

    def test_there_is_no_leaving_soon_row_to_open(self, get, conn):
        _schedule(conn, "100", 2)

        assert get("/?all=leaving").json()["grid"] is None

    def test_a_row_that_loads_later_is_opened_only_where_there_is_one(self, get, conn):
        later = get("/?all=recommended").json()
        assert later["grid"]["loads_later"] is True
        insert_settings(conn, suggestions_enabled="false")
        assert get("/?all=recommended").json()["grid"] is None
        # No TMDB is set up.
        assert get("/?all=trending").json()["grid"] is None

    @pytest.mark.parametrize(
        "query",
        ["all=films", "all=", "all=movies&q=x", "all=movies&genre=a", "all=movies&person=1"],
    )
    def test_an_unknown_row_or_a_search_opens_none(self, get, query):
        assert get(f"/?{query}").json()["grid"] is None


class TestMovieTitle:
    def test_in_progress_movie_offers_resume_with_time_left(self, title, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        body = title("/api/watch/title/movie-100").json()

        assert (body["play"]["label"], body["play"]["minutes_left"]) == ("Resume", 80)
        assert body["play"]["href"].startswith("/watch/play/100?resume=1&")
        assert body["runtime_min"] == 100

    def test_watched_movie_offers_play(self, title, conn):
        _play(conn, "aoife", "100", position=5900, duration=6000, item="100")

        play = title("/api/watch/title/movie-100").json()["play"]

        assert (play["label"], play["href"]) == (
            "Play",
            "/watch/play/100?from=%2Fmovie%2Fbrightwater-2019-100",
        )

    def test_movie_gone_from_plex_has_nothing_to_play(self, title, plex):
        del plex.items["100"]

        body = title("/api/watch/title/movie-100").json()

        assert (body["title"], body["play"], body["plex_error"]) == ("Brightwater", None, "gone")

    def test_movie_plex_cannot_reach_says_so(self, title, plex):
        plex.error = PlexUnavailable("Plex could not be reached")

        assert title("/api/watch/title/movie-100").json()["plex_error"] == "unreachable"

    @pytest.mark.parametrize("key", ["900", "501", "999"])
    def test_movie_outside_scanned_libraries_is_refused(self, title, key):
        assert title(f"/api/watch/title/movie-{key}").status_code == 404


class TestPlayerPage:
    @pytest.mark.parametrize(("key", "state"), [("512", "next"), ("522", "end"), ("100", "end")])
    def test_it_says_whether_another_episode_follows(self, get, key, state):
        ctx = get(f"/watch/play/{key}").json()
        assert (ctx["next_state"], ctx["next"] is not None) == (state, state == "next")

    @pytest.mark.parametrize("error", [PlexUnavailable("down"), PlexItemNotFound("gone")])
    def test_a_next_episode_plex_cannot_give_is_unknown_not_the_end(
        self, get, plex, monkeypatch, error
    ):
        def fail(_key, _current=None):
            raise error

        monkeypatch.setattr(plex, "next_episode", fail)
        ctx = get("/watch/play/512").json()
        assert (ctx["next_state"], ctx["next"]) == ("unknown", None)

    def test_it_offers_the_qualities_plex_says_the_title_has(self, get, plex):
        media = PlexMedia(width=1280, height=720, bitrate_kbps=3500)
        plex.items["100"] = replace(plex.items["100"], media=media)

        offered = get("/watch/play/100").json()["qualities"]

        assert [q["id"] for q in offered] == [
            "original",
            "auto",
            "720p-3000",
            "720p-2000",
            "480p-1500",
        ]

    def test_a_title_without_media_details_has_original_and_the_basic_three(self, get):
        offered = get("/watch/play/100").json()["qualities"]

        assert [q["id"] for q in offered] == ["original", "best", "medium", "low"]

    def test_resume_starts_at_the_saved_position(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        assert get("/watch/play/100?resume=1").json()["start_s"] == 1200

    def test_reloading_the_plain_address_keeps_the_saved_place(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        assert get("/watch/play/100").json()["start_s"] == 1200

    @staticmethod
    def _set_aside(conn, **ids):
        conn.execute(
            "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, watched, updated_at, file_path, pruned_at, season_number,"
            " episode_path, episode_number, tmdb_id, tvdb_id) VALUES ('aoife', 'old', 'old',"
            " 2460, 6000, 0, '2026-11-21T20:00:00', '/f', '2026-12-11T03:00:00', ?, ?, ?, ?, ?)",
            (
                ids.get("season"),
                ids.get("path"),
                ids.get("episode"),
                ids.get("tmdb"),
                ids.get("tvdb"),
            ),
        )
        conn.commit()

    def test_a_film_back_before_the_scan_gives_the_place_back_starts_where_it_was_left(
        self, get, conn
    ):
        conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = '100'")
        self._set_aside(conn, tmdb=11)

        assert get("/watch/play/100").json()["start_s"] == 2460

    def test_a_film_with_progress_of_its_own_ignores_the_place_set_aside(self, get, conn):
        conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = '100'")
        self._set_aside(conn, tmdb=11)
        _play(conn, "aoife", "100", position=5, duration=6000, item="100")

        assert get("/watch/play/100").json()["start_s"] == 0

    def test_an_episode_back_before_the_scan_gives_the_place_back_starts_where_it_was_left(
        self, get, conn
    ):
        conn.execute("UPDATE media_items SET tvdb_id = 5500 WHERE show_rating_key = '500'")
        self._set_aside(conn, tvdb=5500, season=1, path="/e.mkv", episode=2)

        assert get("/watch/play/512").json()["start_s"] == 2460
        assert get("/watch/play/511").json()["start_s"] == 0

    def test_a_title_just_begun_starts_at_zero(self, get, conn):
        _play(conn, "aoife", "100", position=5, duration=6000, item="100")

        assert get("/watch/play/100").json()["start_s"] == 0

    def test_a_finished_title_starts_at_zero_without_resume(self, get, conn):
        _play(conn, "aoife", "100", position=5900, duration=6000, item="100")

        assert get("/watch/play/100").json()["start_s"] == 0

    def test_resume_of_a_watched_item_starts_from_the_beginning(self, get, conn):
        _play(conn, "aoife", "100", position=5900, duration=6000, item="100")

        assert get("/watch/play/100?resume=1").json()["start_s"] == 0

    @pytest.mark.parametrize("position", [5, 1200, 5900])
    def test_the_saved_place_is_told_where_nothing_is_resumed_too(self, get, conn, position):
        _play(conn, "aoife", "100", position=position, duration=6000, item="100")

        assert get("/watch/play/100").json()["place_s"] == position

    def test_it_says_whether_a_tv_of_the_persons_plays_the_title(self, get, conn, monkeypatch):
        playing = players.Players(clock=lambda: 1000.0)
        monkeypatch.setattr(players, "_players", playing)
        (owner,) = conn.execute("SELECT id FROM admin_users WHERE username = 'aoife'").fetchone()
        conn.execute(
            "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at)"
            " VALUES (?, 'page', 'Living room', 'th', '2026-01-01')",
            (owner,),
        )
        conn.commit()
        playing.poll("th", ack=0, active=False, report=None)
        assert get("/watch/play/100").json()["on_tv"] is False

        film = players.Play("aoife", owner, "100", {}, players.Choice(), 0, 0, 0)
        playing.begin("th", film, over=None)

        assert get("/watch/play/100").json()["on_tv"] is True
        assert get("/watch/play/511").json()["on_tv"] is False
        assert get("/watch/play/100", user="cian").json()["on_tv"] is False

    def test_a_title_never_played_or_only_marked_has_no_saved_place(self, get, conn):
        mark_watched(conn, "aoife", [MarkTarget("100", "100", None, 6000)], NOW)

        assert get("/watch/play/100").json()["place_s"] is None
        assert get("/watch/play/100", user="cian").json()["place_s"] is None

    def test_resume_uses_only_the_persons_own_position(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")

        assert get("/watch/play/100?resume=1", user="cian").json()["start_s"] == 0

    def test_episode_has_next_show_link_and_no_season_leaving(self, get, conn):
        _schedule(conn, "501", 4)

        ctx = get("/watch/play/512").json()

        assert ctx["item"]["title"] == "The Long Coast"
        assert ctx["item"]["subtitle"] == "S1 · E2 · Episode 512"
        assert ctx["next"] == {
            "href": "/watch/play/521",
            "label": "S2 · E1 · Episode 521",
            "show_key": "500",
        }
        assert ctx["show_href"] == "/show/the-long-coast-500/season-1"
        assert ctx["item"]["show_key"] == "500"
        assert ctx["back_href"] == "/show/the-long-coast-500/season-1"
        assert "leaving" not in ctx

    def test_next_episode_in_another_season_carries_that_season_as_the_origin(self, get):
        origin = quote("/watch/show/500?season=1", safe="")

        ctx = get(f"/watch/play/512?from={origin}").json()

        assert (
            ctx["next"]["href"]
            == f"/watch/play/521?from={quote('/watch/show/500?season=2', safe='')}"
        )
        assert ctx["back_href"] == "/watch/show/500?season=1"

    def test_next_episode_in_another_season_opens_the_show_on_watch_on_that_season(self, get):
        origin = quote("/#title=show-500&season=1", safe="")

        ctx = get(f"/watch/play/512?from={origin}").json()

        assert ctx["next"]["href"] == "/watch/play/521?from=" + quote(
            "/#title=show-500&season=2", safe=""
        )

    def test_next_episode_in_another_season_returns_to_the_shows_address_on_that_season(self, get):
        origin = quote("/show/the-long-coast-500/season-1", safe="")

        ctx = get(f"/watch/play/512?from={origin}").json()

        assert ctx["next"]["href"] == "/watch/play/521?from=" + quote(
            "/show/the-long-coast-500/season-2", safe=""
        )

    def test_next_episode_keeps_an_origin_that_has_no_season(self, get):
        ctx = get(f"/watch/play/512?from={quote('/', safe='')}").json()

        assert ctx["next"]["href"] == f"/watch/play/521?from={quote('/', safe='')}"

    def test_phone_banner_line_is_the_short_form(self, get, conn):
        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")

        assert get("/").json()["banner"]["line_short"] == "S2 · E2 · 30 min left"

    def test_movie_goes_back_to_its_page(self, get):
        ctx = get("/watch/play/100").json()

        assert ctx["back_href"] == "/movie/brightwater-2019-100"
        assert ctx["next"] is None
        assert ctx["show_href"] is None

    @pytest.mark.parametrize("key", ["900", "711", "abc"])
    def test_item_outside_scanned_libraries_is_refused(self, get, key):
        assert get(f"/watch/play/{key}").status_code == 404

    def test_item_gone_from_plex_has_no_error_code_and_no_player(self, get):
        ctx = get("/watch/play/123456").json()

        assert ctx["watch_error"] is None
        assert "item" not in ctx


def test_gone_and_unreachable_pages_say_so_in_plain_words(
    app_factory, conn, library, plex, monkeypatch
):
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    app = app_factory(
        pages.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_WEB / "templates"))},
    )
    app.mount("/static", StaticFiles(directory=str(_WEB / "static")), name="static")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    # An episode is gone from Plex: the text must not call it a film.
    play = client.get("/watch/play/123456")
    assert play.status_code == 200
    assert "data-plex-unavailable" not in play.text
    assert "This is not in the library any more." in play.text
    page = re.sub(r'<svg class="ico-sprite".*?</svg>', "", play.text, flags=re.S)
    assert "film" not in page.lower()

    plex.error = PlexUnavailable("Plex could not be reached")
    play = client.get("/watch/play/512")
    assert play.status_code == 200
    assert "Can’t reach Plex right now." in play.text
    assert re.search(r'<div [^>]*id="watch-page"[^>]* data-plex-unavailable[ >]', play.text)


def test_pages_render_with_the_real_templates(app_factory, conn, library, plex, monkeypatch):
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    _schedule(conn, "100", 2)
    _play(conn, "aoife", "512", position=1200, duration=3000, item="501", show="500")
    app = app_factory(
        pages.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_WEB / "templates"))},
    )
    app.mount("/static", StaticFiles(directory=str(_WEB / "static")), name="static")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    for path, text in [
        ("/", 'data-row-id="lead"'),
        ("/watch/play/512?resume=1", 'data-start-s="1200'),
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert text in resp.text, path
        assert "plex.invalid" not in resp.text
        assert "Leaving in" not in resp.text, path


def _page(app_factory, conn, monkeypatch, url: str, user: str, *, guard: bool = True):
    """*url* rendered with the real templates behind the viewer guard, signed in as *user*."""
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    app = app_factory(
        pages.router,
        list_page.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_WEB / "templates"))},
    )
    if guard:
        app.add_middleware(ViewerGuardMiddleware)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, user))
    return client.get(url, follow_redirects=False)


@pytest.fixture
def admin(conn):
    insert_admin_user(conn, username="orla")
    return "orla"


class TestWatchShell:
    def test_the_old_list_view_leads_to_all_titles(self, get, admin):
        old = "/?view=list&type=kept&sort=size_desc"
        (own,) = get(old, user=admin).history
        assert (own.status_code, own.headers["location"]) == (
            302,
            "/all/library?type=kept&sort=size",
        )
        # A viewer has neither that filter nor that order.
        assert get(old).history[0].headers["location"] == "/all/library"
        assert get("/?view=list&type=tv&sort=name_asc").history[0].headers["location"] == (
            "/all/library?type=tv&sort=az"
        )
        assert get("/?view=list&q=dune").history[0].headers["location"] == "/search?q=dune"
        assert get("/?view=other", user=admin).json()["grid"] is None

    def test_the_search_is_trimmed_and_cut_to_a_sane_length(self, get):
        assert get("/?q=%20%20glass%20").json()["q"] == "glass"
        assert len(get("/?q=" + "a" * 5000).json()["q"]) == 200

    @pytest.mark.usefixtures("no_just_added")
    def test_library_rows_are_marked_to_sit_under_their_divider(self, get):
        rows = get("/").json()["rows"]

        assert {r["title"]: r["library"] for r in rows} == {"New in the library": False}

    def test_page_data_says_whether_tmdb_is_set_up_and_links_settings_for_admins(
        self, get, conn, admin
    ):
        assert get("/").json()["page_data"]["tmdb_configured"] is False
        insert_settings(conn, tmdb_read_token="tok")

        viewer, owner = (
            get("/").json()["page_data"],
            get("/", user=admin).json()["page_data"],
        )

        assert viewer["tmdb_configured"] is True
        assert viewer["settings_tmdb_href"] is None
        assert owner["settings_tmdb_href"] == "/settings/connections/tmdb"

    def test_page_data_says_which_kinds_of_title_can_be_downloaded(self, get, conn):
        assert get("/").json()["page_data"]["can_download"] == {"movie": False, "show": False}

    def test_with_the_engine_on_both_kinds_can_be_downloaded_with_no_arr_set_up(
        self, get, monkeypatch
    ):
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

        assert get("/").json()["page_data"]["can_download"] == {"movie": True, "show": True}


@pytest.mark.parametrize("as_admin", [False, True])
def test_the_root_is_the_watch_page_for_a_viewer_and_an_admin(
    app_factory, conn, library, plex, monkeypatch, admin, as_admin
):
    resp = _page(app_factory, conn, monkeypatch, "/", admin if as_admin else "aoife")

    assert resp.status_code == 200
    assert 'id="watch-page"' in resp.text


def test_what_was_asked_for_new_in_the_library_and_watch_next_stand_in_that_order(
    app_factory, conn, library, plex, monkeypatch
):
    insert_settings(conn, tmdb_read_token="tok")
    _play(conn, "aoife", "100", position=900, duration=3600, item="100")
    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    asked = html.index('id="watch-asked"')
    recent = html.index('aria-label="New in the library"')
    movies = html.index('href="/?all=movies" data-row-open="movies"')
    watch_next = html.index('id="watch-next"')
    assert asked < recent < watch_next
    assert asked < movies < watch_next
    assert json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])[
        "up_next"
    ] == ["movie-100"]


def _asked(conn, username: str) -> None:
    insert_download_notification(
        conn, title="Glasshouse", tmdb_id=None, username=username, email="a@example.com"
    )
    conn.execute("UPDATE download_notifications SET tmdb_id = 11")
    conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = '101'")
    conn.commit()
    catalog.clear_library_index()


def test_what_a_person_asked_for_comes_after_continue_watching_and_before_the_rest(
    app_factory, conn, library, plex, monkeypatch
):
    _asked(conn, "aoife")
    _play(conn, "aoife", "100", position=900, duration=3600, item="100")
    _schedule(conn, "101", 4)
    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    places = [
        html.index(part)
        for part in (
            'aria-label="Up next"',
            'id="watch-asked"',
            'class="asked-skel"',
            'data-row-open="movies"',
        )
    ]
    assert places == sorted(places)
    files = loaded_files(html)
    assert (
        files.index("js/watch/browse.js")
        < files.index("js/watch/asked.js")
        < files.index("js/watch.js")
    )


@pytest.mark.parametrize("user", ["orla", "aoife"])
def test_what_is_downloading_comes_with_the_page_as_a_line_of_what_was_asked_for(
    app_factory, conn, library, plex, monkeypatch, admin, user
):
    """It is the same for an admin and a viewer, of what they asked for."""
    _play(conn, user, "100", position=900, duration=3600, item="100")
    for tmdb_id in (1, 2):
        requested.record(conn, user, "movie", tmdb_id, datetime.now(UTC) - timedelta(days=1))
    item = strip.StripItem(
        key="radarr::1", title="Dune", kind="movie", state="downloading", percent=42, tmdb_id=1
    )
    ready = strip.StripItem(
        key="radarr::2", title="Sicario", kind="movie", state="ready", ready_seconds=50,
        tmdb_id=2, ref="tmdb-movie-2", finished_at=time.time(),
    )  # fmt: skip
    held = strip.Shared()
    held.get(lambda _before: strip.Strip((item, ready)))
    monkeypatch.setattr(strip, "shared", held)

    html = _page(app_factory, conn, monkeypatch, "/", user).text

    # No row of its own on the home: the row of what was asked for says what is on its way.
    assert 'id="watch-downloading"' not in html
    assert html.index('data-row-id="lead"') < html.index('id="watch-asked"')
    data = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])
    assert [i["title"] for i in data["downloading"]["items"]] == ["Dune", "Sicario"]
    assert data["downloading"]["summary"]["percent"] == 42
    assert data["downloading"]["items"][1]["watched"] is False
    assert {"js/watch/downloading.js", "js/downloading.js", "css/_watch_downloading.css"} <= set(
        loaded_files(html)
    )


@pytest.mark.parametrize("error", [PlexUnavailable("down"), PlexItemNotFound("gone")])
def test_a_player_that_cannot_open_has_one_way_back_to_where_the_person_was(
    app_factory, conn, library, plex, monkeypatch, error
):
    def fail(_key):
        raise error

    monkeypatch.setattr(plex, "get_item", fail)
    origin = quote("/?genre=action", safe="")

    html = _page(app_factory, conn, monkeypatch, f"/watch/play/100?from={origin}", "aoife").text

    backs = re.findall(r'<a class="[^"]*back[^"]*" href="([^"]*)"', html)
    assert backs == ["/?genre=action"]


def test_the_home_holds_no_room_for_a_downloading_row(
    app_factory, conn, library, plex, monkeypatch
):
    """What is on its way is a line of the row of what was asked for, which keeps its own room."""
    items = tuple(
        strip.StripItem(
            key=f"radarr::{n}", title=t, kind="movie", state="downloading", tmdb_id=n + 1
        )
        for n, t in enumerate(("Dune", "Sicario", "Arrival"))
    )
    held = strip.Shared()
    held.get(lambda _before: strip.Strip(items))
    monkeypatch.setattr(strip, "shared", held)
    for tmdb_id in (1, 3):
        requested.record(conn, "aoife", "movie", tmdb_id, NOW)

    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert 'id="watch-downloading"' not in html
    assert "dlx-skel" not in html


def test_the_place_of_what_was_asked_for_is_held_only_for_whoever_asked(
    app_factory, conn, library, plex, monkeypatch
):
    _asked(conn, "aoife")
    html = _page(app_factory, conn, monkeypatch, "/", "cian").text

    assert 'id="watch-asked"' in html
    assert "asked-skel" not in html


def test_no_place_is_held_for_what_stands_in_continue_watching(
    app_factory, conn, library, plex, monkeypatch
):
    _asked(conn, "aoife")
    _play(conn, "aoife", "101", position=900, duration=3600, item="101")
    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert 'data-watch-dismiss="movie-101"' in html
    assert 'id="watch-asked"' in html
    assert "asked-skel" not in html


def test_no_place_is_held_for_a_film_asked_for_that_stands_in_up_next_as_just_arrived(
    app_factory, conn, library, plex, monkeypatch
):
    _asked(conn, "aoife")
    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    page_data = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])
    assert "movie-101" in page_data["up_next"]
    assert 'id="watch-asked"' in html
    assert "asked-skel" not in html


def test_no_place_is_held_for_a_title_in_a_library_that_is_not_ticked(
    app_factory, conn, library, plex, monkeypatch
):
    insert_download_notification(
        conn, title="Hidden Film", tmdb_id=22, username="aoife", email="a@example.com"
    )
    conn.execute("UPDATE media_items SET tmdb_id = 22 WHERE id = '900'")
    conn.commit()

    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert "asked-skel" not in html


def test_a_place_is_held_for_a_season_still_to_come_of_a_show_that_just_arrived(
    app_factory, conn, library, plex, monkeypatch
):
    insert_download_notification(
        conn, title="The Long Coast", tmdb_id=77, media_type="tv", season_number=3,
        username="aoife", email="a@example.com",
    )  # fmt: skip
    conn.execute(
        "UPDATE media_items SET tmdb_id = 77, added_at = ? WHERE id = '502'",
        ((NOW - timedelta(days=1)).isoformat(),),
    )
    conn.commit()
    catalog.clear_library_index()

    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    page_data = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])
    assert "show-500" in page_data["up_next"] and page_data["just_added"]
    assert "asked-skel" in html


def test_the_place_for_a_season_still_to_come_of_a_show_that_just_arrived_fits_its_scores(
    app_factory, conn, library, plex, monkeypatch
):
    engine = FakeEngine(now=NOW)
    engine.know_show(77, "The Long Coast", tvdb_id=7700, seasons={3: [NOW.date() + timedelta(9)]})
    engine.add_title(TitleKey("tv", 77), frozenset({3}))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    insert_download_notification(
        conn, title="The Long Coast", tmdb_id=77, media_type="tv", season_number=3,
        username="aoife", email="a@example.com",
    )  # fmt: skip
    conn.execute(
        "UPDATE media_items SET tmdb_id = 77, added_at = ? WHERE id = '502'",
        ((NOW - timedelta(days=1)).isoformat(),),
    )
    conn.execute(
        "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
        " fetched_at) VALUES (77, 'tv', NULL, '85%', NULL, '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    catalog.clear_library_index()

    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert 'class="asked-skel is-scored"' in html


def test_the_row_of_what_was_asked_for_opens_as_a_grid(get):
    ctx = get("/?all=asked").json()

    assert (ctx["grid"]["title"], ctx["grid"]["loads_later"]) == ("You asked for", True)
    assert ctx["page_data"]["grid"]["id"] == "asked"


def test_plex_not_set_up_keeps_the_search_and_discover_but_not_the_rows(
    app_factory, conn, library, plex, monkeypatch
):
    conn.execute("DELETE FROM settings WHERE key IN ('plex_url', 'plex_token')")
    insert_settings(conn, tmdb_read_token="tok")

    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert "Plex isn’t set up yet." in html
    assert 'id="watch-search"' in html
    assert 'data-wn-filter="trending"' in html
    assert 'data-row-open="movies"' not in html
    assert "Your library" not in html


@pytest.mark.parametrize("set_up", [True, False])
def test_an_admin_can_go_to_the_titles_the_scans_found_where_watch_can_show_none(
    app_factory, conn, plex, monkeypatch, admin, set_up
):
    insert_media_item(conn, id="900", plex_rating_key="900", title="Hidden Film", plex_library_id=9)
    insert_settings(conn, plex_libraries='["1"]')
    if set_up:
        insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")

    html = _page(app_factory, conn, monkeypatch, "/", admin).text

    link = re.search(
        r'<a class="lib-link watch-all-link" href="/\?all=library"[^>]*>(.*?)</a>', html
    )
    assert link
    assert link[1] == "All titles<small>1</small>"
    assert "Your library is empty" not in html
    insert_media_item(conn, id="901", plex_rating_key="901", title="Other", plex_library_id=9)
    assert 'aria-label="All titles, 2"' in _page(app_factory, conn, monkeypatch, "/", admin).text
    insert_admin_user(conn, username="aoife", role="viewer")
    assert "watch-all-link" not in _page(app_factory, conn, monkeypatch, "/", "aoife").text


def test_an_admin_s_all_titles_is_drawn_in_place_of_the_rows(
    app_factory, conn, library, plex, monkeypatch, admin
):
    rows = _page(app_factory, conn, monkeypatch, "/", admin).text
    listed = _page(app_factory, conn, monkeypatch, "/?all=library&type=movies", admin).text

    assert 'href="/?all=library" data-row-open="library"' in rows
    assert not re.search(r'id="watch-browse"[^>]*hidden', rows)
    assert re.search(r'id="watch-browse"[^>]*hidden', listed)
    assert re.search(r'class="fpill on"[^>]*data-grid-filter="movies" aria-current="true"', listed)
    assert "data-admin=" in listed
    assert "on disk" in listed
    assert 'data-grid-filter="kept"' in listed and 'data-grid-filter="evicted"' in listed
    assert 'data-grid-filter="stale"' not in listed


def test_a_viewer_s_all_titles_has_no_admin_wording_even_when_asked_for_the_list(
    app_factory, conn, library, plex, monkeypatch
):
    _schedule(conn, "100", 2)

    html = _page(app_factory, conn, monkeypatch, "/?all=library&type=kept&sort=size", "aoife").text

    assert 'data-grid-filter="movies"' in html and 'data-grid-filter="evicted"' in html
    for leak in ("data-admin", "watch/admin.js", "on disk", 'data-grid-filter="kept"'):
        assert leak not in html
    for word in ("Delete", "Size", "Deletion", "/settings"):
        assert word not in html


def test_the_old_list_fragment_is_for_admins_only(
    app_factory, conn, library, plex, monkeypatch, admin
):
    # Without the guard in front, so the route's own check is what refuses.
    viewer = _page(app_factory, conn, monkeypatch, "/watch/list", "aoife", guard=False)
    owner = _page(app_factory, conn, monkeypatch, "/watch/list", admin)

    assert (viewer.status_code, viewer.headers["location"]) == (303, "/")
    assert (owner.status_code, owner.headers["location"]) == (302, "/all/library")


def test_a_shows_held_tmdb_id_is_read_without_listing_the_library(conn, monkeypatch):
    insert_media_item(
        conn, id="501", plex_rating_key="501", media_type="tv_season", show_rating_key="500"
    )
    conn.execute("UPDATE media_items SET tmdb_id = 4242 WHERE id = '501'")
    conn.commit()
    monkeypatch.setattr(
        pages.catalog, "library_ids", lambda _c: pytest.fail("the whole library was read")
    )
    show = SimpleNamespace(key="500", tvdb_id=None)

    assert pages.held_show_tmdb_id(conn, show) == 4242


def _came(conn, *, hours_ago: float, asked_days_ago: float = 2) -> None:
    """Glasshouse came into the library *hours_ago*, which aoife asked for before that."""
    conn.execute(
        "UPDATE media_items SET tmdb_id = 11, added_at = ? WHERE id = '101'",
        ((NOW - timedelta(hours=hours_ago)).isoformat(),),
    )
    conn.commit()
    catalog.clear_library_index()
    insert_download_notification(
        conn,
        title="Glasshouse",
        tmdb_id=11,
        username="aoife",
        email="a@example.com",
        created_at=NOW - timedelta(days=asked_days_ago),
    )


class TestHomeLead:
    """The picture that leads the home, and Up next at its foot."""

    def test_a_film_only_opened_or_left_a_month_is_not_up_next(self, get, conn):
        _play(conn, "aoife", "100", position=30, duration=6000, item="100")
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101", minutes_ago=31 * 1440)

        assert "Up next" not in _rows(get("/").json())

    def test_a_film_left_under_a_month_stays_up_next(self, get, conn):
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101", minutes_ago=29 * 1440)

        assert _titles(_rows(get("/").json())["Up next"]) == ["Glasshouse"]

    def test_a_show_left_three_weeks_is_not_up_next(self, get, conn):
        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")
        assert "Up next" in _rows(get("/").json())

        _play(
            conn,
            "aoife",
            "522",
            position=1200,
            duration=3000,
            item="502",
            show="500",
            minutes_ago=22 * 1440,
        )

        assert "Up next" not in _rows(get("/").json())

    def test_what_just_came_for_the_person_leads_over_what_they_watched_today(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _came(conn, hours_ago=3)

        banner = get("/").json()["banner"]

        assert (banner["ref"], banner["why"]["kind"]) == ("movie-101", "arrived")
        assert banner["why"]["words"] == "You asked for this · arrived today"

    @pytest.mark.parametrize(
        ("here", "said", "earlier"),
        [
            (3, "3 of 6 episodes are here", False),
            (6, "arrived today", False),
            # The card goes by the newest ask, though an older one is what came in.
            (3, "3 of 6 episodes are here", True),
        ],
    )
    def test_a_season_only_part_of_which_came_leads_with_how_much_of_it_is_here(
        self, get, conn, monkeypatch, here, said, earlier
    ):
        show = TitleKey("tv", 77)
        engine = FakeEngine(now=NOW - timedelta(days=1))
        engine.know_show(77, "The Long Coast", tvdb_id=7700, seasons={2: [date(2024, 1, 1)] * 6})
        engine.add_title(show, frozenset({2}))
        for n in range(1, here + 1):
            episode = Release(
                show, f"E{n}", 1, "Indexer A", f"E{n}", "WEBDL-1080p", 5, 1,
                episodes=(EpisodeRef(2, n),),
            )  # fmt: skip
            engine.offer(episode)
            engine.finish(engine.grab(episode))
        if earlier:
            engine.set_wanted(show, False, frozenset({2}))
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setattr(current, "_published", [engine])
        conn.execute(
            "UPDATE media_items SET tmdb_id = 77, added_at = ? WHERE id = '502'",
            ((NOW - timedelta(hours=3)).isoformat(),),
        )
        conn.commit()
        catalog.clear_library_index()
        insert_download_notification(
            conn, title="The Long Coast", tmdb_id=77, media_type="tv", season_number=2,
            username="aoife", email="a@example.com",
            created_at=NOW - (timedelta(hours=1) if earlier else timedelta(days=1)),
        )  # fmt: skip
        if earlier:
            insert_download_notification(
                conn, title="The Long Coast", tmdb_id=77, media_type="tv", username="aoife",
                email="a@example.com", created_at=NOW - timedelta(days=1),
            )  # fmt: skip

        banner = get("/").json()["banner"]

        assert banner["ref"] == "show-500"
        assert banner["why"]["words"] == f"You asked for this · {said}"

    def test_what_was_watched_today_leads_over_what_came_two_days_ago(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _came(conn, hours_ago=48, asked_days_ago=3)

        assert get("/").json()["banner"]["ref"] == "movie-100"

    def test_what_came_two_days_ago_leads_over_what_was_watched_before_today(self, get, conn):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=3 * 1440)
        _came(conn, hours_ago=48, asked_days_ago=3)

        banner = get("/").json()["banner"]

        assert (banner["ref"], banner["why"]["kind"]) == ("movie-101", "arrived")

    def test_a_title_in_the_library_before_it_was_asked_for_never_leads_as_arrived(self, get, conn):
        _came(conn, hours_ago=3, asked_days_ago=0.01)

        assert get("/").json()["banner"]["why"]["kind"] != "arrived"

    def test_up_next_stands_at_the_lead_s_foot_and_with_none_what_just_came(self, get, conn):
        idle = get("/").json()
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101", minutes_ago=99)
        busy = get("/").json()

        assert idle["dock_title"] == "Just added"
        assert [d["ref"] for d in idle["dock"]] == ["movie-101"]
        assert busy["dock_title"] == "Up next"
        assert [d["ref"] for d in busy["dock"]] == ["movie-100", "movie-101"]
        assert busy["dock"][0]["why"]["kind"] == "resume"

    def test_the_title_in_the_just_added_dock_that_leads_is_marked_current(
        self, app_factory, conn, library, plex, monkeypatch
    ):
        html = _page(app_factory, conn, monkeypatch, "/", "aoife").text
        dock = html.split("data-lead-dock", 1)[1]
        anchors = re.findall(r'<a class="watch-lead__go"[^>]*>', dock)

        assert anchors
        assert [('aria-current="true"' in a) for a in anchors] == [True] + [False] * (
            len(anchors) - 1
        )

    def test_an_up_next_dock_card_links_to_its_play_and_says_so(
        self, app_factory, conn, library, plex, monkeypatch
    ):
        _play(conn, "aoife", "101", position=1200, duration=6000, item="101")

        html = _page(app_factory, conn, monkeypatch, "/", "aoife").text
        dock = html.split("data-lead-dock", 1)[1].split("<template", 1)[0]
        card = re.search(r'<article class="watch-card watch-lead__th"[^>]*>', dock)[0]
        link = re.search(r'<a class="watch-lead__go"[^>]*>', dock)[0]

        play = "/watch/play/101?resume=1&amp;from=%2F"
        assert f'href="{play}"' in link and f'data-play="{play}"' in link
        assert re.search(r'aria-label="Resume Glasshouse, [^"]* left"', link)
        assert re.search(r'data-said="Glasshouse, [^"]* left"', link)
        assert 'data-lead-dismiss="movie-101"' in card
        assert "data-dismiss-ref" not in card and "data-mark" not in card
        button = re.search(r'<button type="button" class="watch-lead__show"[^>]*>', dock)[0]
        assert 'aria-label="Glasshouse, in the lead"' in button
        assert re.search(r'data-hls="/static/vendor/hls/hls\.min\.js\?v=[^"]*"', html)
        assert re.search(r'data-hls-worker="/static/vendor/hls/hls\.worker\.js\?v=[^"]*"', html)

    def test_a_just_added_dock_card_stays_an_ordinary_card(
        self, app_factory, conn, library, plex, monkeypatch
    ):
        html = _page(app_factory, conn, monkeypatch, "/", "aoife").text
        dock = html.split("data-lead-dock", 1)[1].split("<template", 1)[0]
        link = re.search(r'<a class="watch-lead__go"[^>]*>', dock)[0]

        assert "data-play" not in link and "data-lead-dismiss" not in dock
        assert "watch-lead__show" not in dock
        assert re.search(r'href="/(?!watch/play)[^"]*"', link)
        assert re.search(r'aria-label="Glasshouse(, [^"]*)?"', link)
        assert "in the lead" not in link

    def test_the_page_carries_the_check_in_invitation_for_this_person(self, get, conn, monkeypatch):
        from mediaman.web.routes import taste as taste_routes

        asked = []
        monkeypatch.setattr(
            taste_routes,
            "taste_invite",
            lambda c, user_id, key: (
                asked.append(user_id) or {"state": "unknown", "auto_open": False}
            ),
        )

        data = get("/").json()["page_data"]

        assert data["taste_invite"] == {"state": "unknown", "auto_open": False}
        assert len(asked) == 1


@pytest.mark.parametrize("as_admin", [False, True])
def test_only_an_admin_s_home_has_the_storage_meter_and_keep(
    app_factory, conn, library, plex, monkeypatch, admin, as_admin
):
    html = _page(app_factory, conn, monkeypatch, "/", admin if as_admin else "aoife").text

    assert ('data-space-open="storage"' in html) is as_admin
    assert ("watch-admin.js" in html) is as_admin


def test_an_empty_home_asks_for_libraries_only_while_none_is_ticked(
    app_factory, conn, plex, monkeypatch, admin
):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    assert "Pick the libraries" in _page(app_factory, conn, monkeypatch, "/", admin).text
    insert_settings(conn, plex_libraries='["1"]')
    assert "Pick the libraries" not in _page(app_factory, conn, monkeypatch, "/", admin).text


@pytest.mark.parametrize(("rt", "marked"), [("85%", True), (None, False)])
def test_the_asked_row_s_place_is_as_tall_as_its_cards_with_or_without_scores(
    app_factory, conn, library, plex, monkeypatch, rt, marked
):
    _asked(conn, "aoife")
    _play(conn, "aoife", "100", position=900, duration=3600, item="100")
    if rt:
        conn.execute(
            "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
            " fetched_at) VALUES (11, 'movie', NULL, ?, NULL, '2026-01-01T00:00:00+00:00')",
            (rt,),
        )
        conn.commit()
    html = _page(app_factory, conn, monkeypatch, "/", "aoife").text

    assert ('class="asked-skel is-scored"' in html) is marked
    assert 'class="asked-skel' in html


class TestDiskAddresses:
    @pytest.fixture
    def disk_id(self, conn):
        with conn:
            made = conn.execute(
                "INSERT INTO engine_disks (name, path, state, added_at)"
                " VALUES ('Garage', '/disks/garage', 'in_use', '2026-12-01T00:00:00+00:00')"
            )
        return made.lastrowid

    def test_each_opens_its_page_when_loaded_anew(self, get, disk_id):
        paths = ["/storage/add", "/storage/add/what", "/storage/add/ready"]
        for path in [*paths, f"/storage/disk/{disk_id}"]:
            assert get(path).status_code == 200, path

    @pytest.mark.parametrize(
        "path", ["/storage/add/other", "/storage/disk/999", "/storage/disk/abc"]
    )
    def test_a_disk_or_a_step_that_does_not_exist_is_not_found(self, get, path):
        assert get(path).status_code == 404


class TestHomeWhileADiskIsAway:
    """What can't be read now leads to its title's page, which says so, and never to the player."""

    SAID = "This can’t be played right now."

    @pytest.fixture
    def unplugged(self, conn, library, monkeypatch):
        """Call with the films and the episodes, as (season, number), that are away."""
        conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id IN ('100', '101')")
        conn.execute("UPDATE media_items SET tmdb_id = 22 WHERE show_rating_key = '500'")
        conn.commit()

        def _unplug(films=(), episodes=()):
            def away(_conn, key):
                if key.kind == "movie":
                    return frozenset({None} if key.tmdb_id in films else ())
                gone = episodes if key.tmdb_id == 22 else ()
                return frozenset(EpisodeRef(*e) for e in gone)

            monkeypatch.setattr(engine_lost, "away", away)
            monkeypatch.setattr(
                engine_lost, "away_titles", lambda _c: {("movie", i) for i in films}
            )

        return _unplug

    def test_a_film_half_watched_opens_its_page_instead_of_playing(self, get, conn, unplugged):
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100")
        unplugged(films={11})

        ctx = get("/").json()

        banner, [card] = ctx["banner"], _rows(ctx)["Up next"]
        assert banner["primary"] == {
            "label": "Details",
            "href": "/movie/brightwater-2024-100",
            "away": True,
        }
        assert (banner["line"], banner["line_short"]) == (self.SAID, self.SAID)
        assert card["href"] == "/movie/brightwater-2024-100"
        assert "/watch/play/" not in json.dumps([banner, card])

    @pytest.mark.parametrize("position", [3000, 1200], ids=["finished", "half watched"])
    def test_of_a_show_the_episode_itself_decides(self, get, conn, unplugged, position):
        key, item = ("512", "501") if position == 3000 else ("521", "502")
        _play(conn, "aoife", key, position=position, duration=3000, item=item, show="500")

        unplugged(episodes={(1, 1), (1, 2)})
        assert "/watch/play/521" in get("/").json()["banner"]["primary"]["href"]

        unplugged(episodes={(2, 1)})
        banner = get("/").json()["banner"]
        assert banner["primary"] == {
            "label": "Details",
            "href": "/show/the-long-coast-500/season-2",
            "away": True,
        }
        assert banner["line"] == f"S2 · E1 · {self.SAID}"

    def test_a_film_just_added_is_not_offered_to_play(self, get, unplugged):
        unplugged(films={11})

        ctx = get("/").json()

        assert ctx["banner"]["primary"]["away"] is True
        assert "/watch/play/" not in json.dumps(ctx["banner"])

    def test_the_next_episode_of_a_play_is_not_offered(self, get, unplugged):
        unplugged(episodes={(2, 1)})

        ctx = get("/watch/play/512").json()

        assert (ctx["next_state"], ctx["next"]) == ("unknown", None)
