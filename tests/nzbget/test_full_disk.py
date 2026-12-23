"""The films' disk full, and emptied again."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, packed, video

pytestmark = pytest.mark.nzbget


@contextmanager
def full(rig: Rig) -> Iterator[None]:
    """The films' disk with nothing free but a few pages."""
    ballast = rig.films / "ballast"
    with ballast.open("wb") as file:
        os.posix_fallocate(file.fileno(), 0, shutil.disk_usage(rig.films).free - 16384)
    try:
        yield
    finally:
        ballast.unlink(missing_ok=True)


def test_a_film_asked_for_with_the_disk_full_comes_once_there_is_room(rig: Rig):
    ids = rig.usenet.film(131, "Silent Button", 2011, 90)
    name = "Silent.Button.2011.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "lime")}))
    with full(rig):
        rig.get_film(131, "Silent Button")
        rig.shows("Silent Button", "waiting_for_space")

    rig.shows("Silent Button", "ready", 90)
    rig.nothing_left(name)
    assert rig.usenet.fetched[name] == 1


def test_a_film_whose_disk_fills_as_it_is_unpacked_goes_on_once_there_is_room(rig: Rig):
    ids = rig.usenet.film(132, "Hollow Spoon", 2011, 90)
    name = "Hollow.Spoon.2011.1080p.BluRay.x264-MADEUP"
    files = {f"{name}.7z": packed({f"{name}.mkv": video(90, "cyan")})}
    rig.usenet.post(Post(name, ids, files))
    rig.nzbget.hold.touch()
    rig.get_film(132, "Hollow Spoon")
    wait_until("it to unpack", lambda: (rig.nzbget.queue(name) or {}).get("Status") == "UNPACKING")
    with full(rig):
        rig.nzbget.hold.unlink()
        wait_until("NZBGet to be done", lambda: rig.nzbget.history(name))
        rig.shows("Hollow Spoon", "waiting_for_space")

    rig.shows("Hollow Spoon", "ready", 120)
    rig.nothing_left(name)
    assert [v for at, v in rig.library(rig.films).items() if at.startswith("Hollow Spoon")] == [
        video(90, "cyan")
    ]
    assert rig.usenet.fetched[name] == 1
