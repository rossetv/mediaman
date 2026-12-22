"""The player page's Plex reads: the page a person opens does not wait to learn what follows,
which the player asks for apart, and nothing read once is read again."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library.following import NOT_KNOWN
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import pages
from tests.unit.web.watch.test_watch_pages import NOW, library  # noqa: F401

BASE = "http://plex.invalid:32400"


class _Resp:
    def __init__(self, body: str) -> None:
        self.content = body.encode()
        self.headers = {"Content-Type": "text/xml"}

    def close(self) -> None:
        pass


def _episode(key: str, index: int, season: int, season_key: str) -> str:
    return (
        f'<Video ratingKey="{key}" type="episode" title="Episode {key}" index="{index}" '
        f'parentIndex="{season}" parentRatingKey="{season_key}" grandparentRatingKey="500" '
        f'grandparentTitle="The Long Coast" duration="3000000" librarySectionID="1"/>'
    )


class _CountingPlex:
    """Plex's HTTP answers for show 500 (seasons 501 and 502), counting every read."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.routes = {
            "/library/metadata/511": _episode("511", 1, 1, "501"),
            "/library/metadata/501/children": _episode("511", 1, 1, "501")
            + _episode("512", 2, 1, "501"),
        }

    def get(self, url: str, **_options: object) -> _Resp:
        path = url.removeprefix(BASE)
        self.paths.append(path)
        return _Resp(f"<MediaContainer>{self.routes[path]}</MediaContainer>")


@pytest.fixture
def plex_http(monkeypatch):
    http = _CountingPlex()
    monkeypatch.setattr(
        pages, "PlexWatch", lambda url, token, **_k: PlexWatch(url, token, http=http)
    )
    return http


@pytest.fixture
def play(app_factory, conn, templates_stub, library, plex_http, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pages, "now_utc", lambda: NOW)
    app = app_factory(pages.router, conn=conn, state_extras={"templates": templates_stub})
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    def _get(path: str, *, navigate: bool = False):
        headers = {"Sec-Fetch-Mode": "navigate"} if navigate else {}
        return client.get(path, headers=headers)

    return _get


def test_a_page_that_says_what_follows_reads_the_episode_once(play, plex_http):
    ctx = play("/watch/play/511").json()

    assert (ctx["next_state"], ctx["next"]["href"]) == ("next", "/watch/play/512")
    assert plex_http.paths == ["/library/metadata/511", "/library/metadata/501/children"]


def test_the_page_a_person_opens_does_not_wait_to_learn_what_follows(play, plex_http):
    ctx = play("/watch/play/511", navigate=True).json()

    assert (ctx["next_state"], ctx["next"]) == ("pending", None)
    assert plex_http.paths == ["/library/metadata/511"]


def test_the_player_taking_the_next_page_in_place_does_not_wait_for_what_follows_it(
    play, plex_http
):
    ctx = play("/watch/play/511?next=later").json()

    assert (ctx["next_state"], ctx["next"]) == ("pending", None)
    assert plex_http.paths == ["/library/metadata/511"]


def test_what_follows_is_asked_for_alone(play, plex_http):
    answer = play("/watch/play/511?next=only&from=%2F")

    ctx = answer.json()
    assert (ctx["next"], ctx["next_state"], ctx["show_href"]) == (
        {"href": "/watch/play/512?from=%2F", "label": "S1 · E2 · Episode 512", "show_key": "500"},
        "next",
        "/show/the-long-coast-500/season-1",
    )
    assert "qualities" not in ctx
    assert plex_http.paths == ["/library/metadata/511", "/library/metadata/501/children"]


def test_an_episode_plex_passes_over_is_said_with_what_follows(play, plex_http, monkeypatch):
    monkeypatch.setattr(pages, "missing_after", lambda conn, *asked: repr(asked))
    plex_http.routes["/library/metadata/501/children"] = _episode("511", 1, 1, "501") + _episode(
        "513", 3, 1, "501"
    )

    ctx = play("/watch/play/511?next=only").json()

    said = repr(("500", 1, 1, (1, 3)))
    assert (ctx["missing"], ctx["next"]["missing"]) == (said, said)


def test_a_gap_that_cannot_be_told_yet_is_marked_to_be_asked_again(play, plex_http, monkeypatch):
    monkeypatch.setattr(pages, "missing_after", lambda conn, *asked: NOT_KNOWN)

    ctx = play("/watch/play/511?next=only").json()

    assert (ctx["unsure"], ctx["missing"], "missing" in ctx["next"]) == (True, None, False)


def test_a_film_has_nothing_to_follow_and_nothing_pending(play, plex_http):
    plex_http.routes["/library/metadata/100"] = (
        '<Video ratingKey="100" type="movie" title="Brightwater" duration="6000000" '
        'librarySectionID="1"/>'
    )

    ctx = play("/watch/play/100", navigate=True).json()

    assert (ctx["next_state"], ctx["next"]) == ("end", None)
