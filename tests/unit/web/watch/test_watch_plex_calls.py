# ruff: noqa: F811
"""How the Watch home talks to Plex: the episodes of Continue watching are read together, and a
Plex that is down is remembered for a few seconds so the next loads do not wait for it."""

from __future__ import annotations

import threading

import pytest

from mediaman.services.media_meta.plex_watch import PlexUnavailable
from mediaman.web.routes.watch import pages
from tests.helpers.factories import insert_media_item
from tests.unit.web.watch.test_watch_pages import (  # noqa: F401
    NOW,
    _play,
    _rows,
    get,
    library,
    plex,
)

# (show, season, episode being resumed, its label), most recently played first.
RESUMES = (
    ("500", "501", "512", "S1 · E2"),
    ("600", "601", "611", "S1 · E1"),
    ("800", "8001", "80012", "S1 · E2"),
    ("810", "8101", "81011", "S1 · E1"),
)


@pytest.fixture
def four_resumes(conn, library, plex):
    for show, season, _episode, _label in RESUMES[2:]:
        plex.add_show(show, f"Show {show}", {1: (season, [f"{show}11", f"{show}12"])})
        insert_media_item(
            conn,
            id=season,
            plex_rating_key=season,
            title=f"Show {show}",
            show_title=f"Show {show}",
            media_type="tv_season",
            season_number=1,
            show_rating_key=show,
            plex_library_id=2,
            added_at=NOW,
        )
    for minutes_ago, (show, season, episode, _label) in enumerate(RESUMES, start=1):
        _play(
            conn,
            "aoife",
            episode,
            position=1200,
            duration=3000,
            item=season,
            show=show,
            minutes_ago=minutes_ago,
        )
    return plex


def _hrefs(row):
    return [c["href"].split("?")[0] for c in row]


class TestContinueWatchingReadsPlexTogether:
    def test_the_episodes_are_read_at_the_same_time(self, get, four_resumes, monkeypatch):
        # Every read waits for the other three: read one after another, the wait runs out.
        gate = threading.Barrier(len(RESUMES), timeout=3)
        read = four_resumes.get_item

        def get_item(key):
            gate.wait()
            return read(key)

        monkeypatch.setattr(four_resumes, "get_item", get_item)

        row = _rows(get("/").json())["Continue watching"]

        assert len(row) == len(RESUMES)

    def test_the_cards_keep_their_order_and_labels(self, get, four_resumes):
        row = _rows(get("/").json())["Continue watching"]

        assert _hrefs(row) == [f"/watch/play/{episode}" for _, _, episode, _ in RESUMES]
        assert [c["subtitle"][:7] for c in row] == [label for _, _, _, label in RESUMES]

    def test_an_episode_gone_from_plex_is_left_out_the_rest_stay(self, get, four_resumes):
        del four_resumes.items["611"]

        row = _rows(get("/").json())["Continue watching"]

        assert _hrefs(row) == ["/watch/play/512", "/watch/play/80012", "/watch/play/81011"]

    def test_a_page_that_fails_leaves_no_episode_read_running(self, get, conn, plex, monkeypatch):
        """A read left running would go on asking Plex after the page that wanted it is gone."""
        monkeypatch.setattr(pages, "_CONTINUE_LIMIT", 1)
        _play(conn, "aoife", "512", position=1200, duration=3000, item="501", show="500")
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=1)
        started, finished = threading.Event(), threading.Event()
        read = plex.get_item
        built = pages._continue_watching

        def get_item(key):
            started.set()
            threading.Event().wait(0.05)
            finished.set()
            return read(key)

        def then_fails(*args):
            built(*args)
            started.wait(5)
            raise RuntimeError("the row broke")

        monkeypatch.setattr(plex, "get_item", get_item)
        monkeypatch.setattr(pages, "_continue_watching", then_fails)

        with pytest.raises(RuntimeError):
            get("/")

        assert finished.is_set()

    def test_a_page_does_not_wait_for_an_episode_read_it_did_not_use(
        self, get, conn, plex, monkeypatch
    ):
        monkeypatch.setattr(pages, "_CONTINUE_LIMIT", 1)
        _play(conn, "aoife", "512", position=1200, duration=3000, item="501", show="500")
        _play(conn, "aoife", "100", position=1200, duration=6000, item="100", minutes_ago=1)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        read = plex.get_item
        built = pages._continue_watching

        def get_item(key):
            started.set()
            release.wait(3)
            finished.set()
            return read(key)

        def once_reading(*args):
            result = built(*args)
            started.wait(5)
            return result

        monkeypatch.setattr(plex, "get_item", get_item)
        monkeypatch.setattr(pages, "_continue_watching", once_reading)

        try:
            row = _rows(get("/").json())["Continue watching"]
            answered_first = not finished.is_set()
        finally:
            release.set()

        assert _hrefs(row) == ["/watch/play/100"]
        assert answered_first


class TestPlexDownIsRemembered:
    def test_the_next_load_does_not_wait_for_a_plex_that_just_failed(
        self,
        get,
        plex,
        monkeypatch,
    ):
        pings = []

        def down():
            pings.append(1)
            raise PlexUnavailable("Plex could not be reached")

        monkeypatch.setattr(plex, "ping", down)

        first, second = get("/").json(), get("/").json()

        assert first["plex_unreachable"] is True and second["plex_unreachable"] is True
        assert len(pings) == 1

    def test_a_read_that_failed_is_remembered_too(self, get, conn, plex, monkeypatch):
        _play(conn, "aoife", "522", position=1200, duration=3000, item="502", show="500")
        plex.error = PlexUnavailable("Plex could not be reached")
        get("/")
        plex.error = None
        reads = []
        read = plex.get_item
        monkeypatch.setattr(plex, "get_item", lambda key: reads.append(key) or read(key))

        ctx = get("/").json()

        assert ctx["plex_unreachable"] is True
        assert reads == []

    def test_a_plex_that_came_back_is_asked_again_once_the_memory_runs_out(
        self,
        get,
        plex,
        monkeypatch,
    ):
        monkeypatch.setattr(pages, "_UNREACHABLE_TTL_S", -1.0)
        pings = []

        def flaky():
            pings.append(1)
            if len(pings) == 1:
                raise PlexUnavailable("Plex could not be reached")

        monkeypatch.setattr(plex, "ping", flaky)

        first, second = get("/").json(), get("/").json()

        assert first["plex_unreachable"] is True
        assert second["plex_unreachable"] is False
        assert len(pings) == 2
