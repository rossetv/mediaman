"""The films' disk full, and emptied again."""

from __future__ import annotations

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, packed, video

pytestmark = pytest.mark.nzbget


def _wants_room(rig: Rig, title: str) -> bool:
    row = rig.row(title)
    return row is not None and (row["state"] == "waiting_for_space" or row.get("stuck") == "room")


def test_a_film_asked_for_with_the_disk_full_comes_once_there_is_room(rig: Rig):
    ids = rig.usenet.film(131, "Silent Button", 2011, 90)
    name = "Silent.Button.2011.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "lime")}))
    with rig.full(rig.films):
        rig.get_film(131, "Silent Button")
        wait_until("it to say so", lambda: _wants_room(rig, "Silent Button"))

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
    with rig.full(rig.films):
        rig.nzbget.hold.unlink()
        wait_until("NZBGet to be done", lambda: rig.nzbget.history(name))
        wait_until("it to say so", lambda: _wants_room(rig, "Hollow Spoon"))

    rig.shows("Hollow Spoon", "ready", 120)
    rig.nothing_left(name)
    assert [v for at, v in rig.library(rig.films).items() if at.startswith("Hollow Spoon")] == [
        video(90, "cyan")
    ]
    assert rig.usenet.fetched[name] == 1
