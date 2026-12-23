"""One person of the household cancels what they asked for."""

from __future__ import annotations

from typing import Any

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, larger, packed, video

pytestmark = [
    pytest.mark.nzbget,
    pytest.mark.xfail(reason="it is refused as almost here once NZBGet unpacks", strict=False),
]


def _asked(rig: Rig, tmdb_id: int, title: str, status: str) -> tuple[str, str]:
    """A film Bob asked for that is at *status* in NZBGet; its release and the key of its row."""
    ids = rig.usenet.film(tmdb_id, title, 2009, 90)
    name = f"{title.replace(' ', '.')}.2009.1080p.BluRay.x264-MADEUP"
    film = larger(video(90, "tan"), 1_000_000)
    unpacking = status == "UNPACKING"
    if unpacking:
        rig.nzbget.hold.touch()
    files = {f"{name}.7z": packed({f"{name}.mkv": film})}
    rig.usenet.post(Post(name, ids, files, slow=0.0 if unpacking else 1.0))
    rig.get_film(tmdb_id, title, "bob")
    wait_until(f"it to be {status}", lambda: (rig.nzbget.queue(name) or {}).get("Status") == status)
    rig.shows(title, "almost_ready" if unpacking else "downloading")
    row = rig.row(title, "bob")
    assert row is not None
    return name, row["key"]


def _cancel(rig: Rig, key: str) -> dict[str, Any]:
    answer = rig.app.post(f"/api/downloads/{key}/forget", "bob")
    print("forget:", answer[0], {k: v for k, v in answer[1].items() if k != "items"})
    return rig.ok(answer)


def _is_gone(rig: Rig, title: str, name: str) -> None:
    rig.nzbget.hold.unlink(missing_ok=True)
    rig.nothing_left(name)
    assert rig.row(title) is None
    assert rig.row(title, "bob") is None
    assert not [at for at in rig.library(rig.films) if at.startswith(title)]


@pytest.mark.parametrize(
    ("tmdb_id", "title", "status"),
    [(161, "Ruby Ladle", "DOWNLOADING"), (162, "Onyx Kettle", "UNPACKING")],
)
def test_a_cancelled_request_ends_the_download_also_pressed_twice(
    rig: Rig, tmdb_id: int, title: str, status: str
):
    name, key = _asked(rig, tmdb_id, title, status)

    _cancel(rig, key)
    _cancel(rig, key)

    _is_gone(rig, title, name)


@pytest.mark.parametrize(
    ("tmdb_id", "title", "status"),
    [(163, "Jade Trowel", "DOWNLOADING"), (164, "Opal Saddle", "UNPACKING")],
)
def test_a_request_somebody_else_made_too_goes_on_for_them(
    rig: Rig, tmdb_id: int, title: str, status: str
):
    name, key = _asked(rig, tmdb_id, title, status)
    rig.get_film(tmdb_id, title)

    _cancel(rig, key)

    assert rig.row(title, "bob") is None
    rig.nzbget.hold.unlink(missing_ok=True)
    for post in rig.usenet.posts.values():
        post.slow = 0.0
    rig.shows(title, "ready")
    assert rig.usenet.fetched[name] == 1


@pytest.mark.parametrize(
    ("tmdb_id", "title", "status"),
    [(165, "Pearl Hatchet", "DOWNLOADING"), (166, "Coral Bugle", "UNPACKING")],
)
def test_a_film_asked_for_again_right_after_it_was_cancelled_comes(
    rig: Rig, tmdb_id: int, title: str, status: str
):
    name, key = _asked(rig, tmdb_id, title, status)

    _cancel(rig, key)
    rig.get_film(tmdb_id, title, "bob")
    rig.nzbget.hold.unlink(missing_ok=True)
    for post in rig.usenet.posts.values():
        post.slow = 0.0

    rig.shows(title, "ready", 90)
    rig.nothing_left(name)
    held = [at for at in rig.library(rig.films) if at.startswith(title)]
    assert len(held) == 1


def test_a_request_cancelled_once_the_film_is_in_says_so_and_leaves_it(rig: Rig):
    ids = rig.usenet.film(167, "Ivory Spanner", 2009, 90)
    name = "Ivory.Spanner.2009.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "linen")}))
    rig.get_film(167, "Ivory Spanner", "bob")
    wait_until("its file", lambda: any(a.startswith("Ivory") for a in rig.library(rig.films)))

    assert _cancel(rig, "movie-167")["all"] is True

    rig.nothing_left(name)
    assert video(90, "linen") in rig.library(rig.films).values()
