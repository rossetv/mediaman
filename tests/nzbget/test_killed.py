"""mediaman killed part way through putting a download in the library, and started again."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.nzbget.rig import Rig
from tests.nzbget.usenet import Post, larger, video

pytestmark = pytest.mark.nzbget

#: A copy this large takes long enough to be cut short.
LARGE = 60 * 1024 * 1024


def _files_of(library: Path, title: str) -> dict[str, int]:
    """Every file under the title's folder, whatever it is, with its size."""
    found = {}
    for folder in library.glob(f"{title}*"):
        for at, _, names in os.walk(folder):
            for name in names:
                try:
                    found[os.path.join(at, name)] = os.stat(os.path.join(at, name)).st_size
                except FileNotFoundError:
                    continue
    return found


def _kill_once(rig: Rig, there: Callable[[], bool]) -> None:
    ends = time.monotonic() + 60
    while not there():
        assert time.monotonic() < ends, "the moment to kill it never came"
    rig.app.kill()


def _is_whole(rig: Rig, library: Path, title: str, name: str, film: bytes) -> None:
    """The title is in, once, by the disk, the database, NZBGet and the page."""
    rig.shows(title, "ready", 90)
    rig.nothing_left(name)
    assert list(rig.library(library).items()) and [
        v for at, v in rig.library(library).items() if at.startswith(title)
    ] == [film]
    assert len(_files_of(library, title)) == 1
    assert rig.app.recorded(title)
    assert rig.usenet.fetched[name] == 1


def test_killed_during_the_copy(rig: Rig):
    ids = rig.usenet.show(221, "Brass Pigeon", 2012, 30, {1: 1})
    name = "Brass.Pigeon.S01E01.1080p.WEB-DL.x264-MADEUP"
    film = larger(video(30), LARGE)
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": film}))
    rig.get_season(221, "Brass Pigeon", 1)

    def copying() -> bool:
        return any(0 < size < len(film) for size in _files_of(rig.tv, "Brass Pigeon").values())

    _kill_once(rig, copying)
    assert copying(), "the copy was over before mediaman was"
    rig.app.start()

    _is_whole(rig, rig.tv, "Brass Pigeon", name, film)


def test_killed_after_the_rename(rig: Rig):
    ids = rig.usenet.film(121, "Copper Finch", 2012, 90)
    name = "Copper.Finch.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "brown")}))
    rig.get_film(121, "Copper Finch")

    _kill_once(rig, lambda: bool(_files_of(rig.films, "Copper Finch")))
    print("recorded when killed:", rig.app.recorded("Copper Finch"))
    rig.app.start()

    _is_whole(rig, rig.films, "Copper Finch", name, video(90, "brown"))


def test_killed_after_the_record(rig: Rig):
    ids = rig.usenet.film(122, "Velvet Anchor", 2012, 90)
    name = "Velvet.Anchor.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "pink")}))
    rig.get_film(122, "Velvet Anchor")

    _kill_once(rig, lambda: rig.app.recorded("Velvet Anchor"))
    print("in NZBGet when killed:", rig.nzbget.has(name))
    rig.app.start()

    _is_whole(rig, rig.films, "Velvet Anchor", name, video(90, "pink"))


def test_killed_before_the_job_is_cleared_from_nzbget(rig: Rig):
    ids = rig.usenet.film(123, "Amber Turnip", 2012, 90)
    name = "Amber.Turnip.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "gold")}))
    rig.app.stop()
    rig.app.start("die-before-clearing")
    rig.get_film(123, "Amber Turnip")

    rig.app.process.wait(60)
    assert rig.app.recorded("Amber Turnip")
    assert rig.nzbget.history(name)
    rig.app.start()

    _is_whole(rig, rig.films, "Amber Turnip", name, video(90, "gold"))
