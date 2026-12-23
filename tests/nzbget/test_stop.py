"""Stopping a film, and asking for another copy of one that is in."""

from __future__ import annotations

import time

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, larger, packed, video

pytestmark = pytest.mark.nzbget


@pytest.mark.parametrize(
    ("tmdb_id", "title", "unpacking"), [(111, "Tidy Moth", False), (112, "Lost Ladder", True)]
)
def test_a_stopped_film_leaves_nzbget_and_the_disk_and_does_not_come_back(
    rig: Rig, tmdb_id: int, title: str, unpacking: bool
):
    ids = rig.usenet.film(tmdb_id, title, 2014, 90)
    name = f"{title.replace(' ', '.')}.2014.1080p.BluRay.x264-MADEUP"
    film = larger(video(90, "maroon"), 1_000_000)
    files = {f"{name}.7z": packed({f"{name}.mkv": film})}
    rig.usenet.post(Post(name, ids, files, slow=0 if unpacking else 1.0))
    if unpacking:
        rig.nzbget.hold.touch()
    rig.get_film(tmdb_id, title)
    wait_until(
        "it to be under way",
        lambda: (
            (rig.nzbget.queue(name) or {}).get("Status")
            == ("UNPACKING" if unpacking else "DOWNLOADING")
        ),
    )
    rig.shows(title, "almost_ready" if unpacking else "downloading")

    rig.ok(rig.press(title, "stop"))
    rig.nzbget.hold.unlink(missing_ok=True)

    rig.nothing_left(name)
    time.sleep(12)  # over two reads of the feed
    assert rig.row(title) is None
    assert rig.usenet.fetched[name] == 1
    assert not [at for at in rig.library(rig.films) if at.startswith(title)]


@pytest.mark.xfail(reason="it is taken for almost here, though it is only unpacked", strict=True)
def test_a_request_cancelled_as_the_film_is_unpacked_ends_it(rig: Rig):
    ids = rig.usenet.film(115, "Knitted Drum", 2014, 90)
    name = "Knitted.Drum.2014.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.7z": packed({f"{name}.mkv": video(90, "tan")})}))
    rig.nzbget.hold.touch()
    rig.get_film(115, "Knitted Drum")
    wait_until("it to unpack", lambda: (rig.nzbget.queue(name) or {}).get("Status") == "UNPACKING")
    rig.shows("Knitted Drum", "almost_ready")

    rig.ok(rig.press("Knitted Drum", "forget"))
    rig.nzbget.hold.unlink()

    rig.nothing_left(name)
    assert rig.row("Knitted Drum") is None
    assert not [at for at in rig.library(rig.films) if at.startswith("Knitted Drum")]


def test_another_copy_of_a_film_takes_its_place_and_the_first_does_not_come_back(rig: Rig):
    ids = rig.usenet.film(113, "Blue Thimble", 2013, 90)
    first, other = video(90, "purple"), video(90, "orange")
    names = [f"Blue.Thimble.2013.1080p.{source}.x264-MADEUP" for source in ("BluRay", "WEB-DL")]
    for name, film in zip(names, (first, other), strict=True):
        rig.usenet.post(Post(name, ids, {f"{name}.mkv": film}))
    rig.get_film(113, "Blue Thimble")
    rig.shows("Blue Thimble", "ready")
    assert first in rig.library(rig.films).values()

    rig.ok(rig.app.post("/api/watch/another-copy/113"))

    def held() -> list[bytes]:
        return [v for at, v in rig.library(rig.films).items() if at.startswith("Blue Thimble")]

    wait_until("the other copy alone", lambda: held() == [other])
    time.sleep(12)  # over two reads of the feed, and a look for better copies
    assert held() == [other]
    assert [rig.usenet.fetched[name] for name in names] == [1, 1]
    rig.nothing_left(names[1])


def test_two_copies_refused_one_after_the_other_never_come_back(rig: Rig):
    ids = rig.usenet.film(114, "Cedar Whistle", 2013, 90)
    copies = {}
    for source, colour in (("BluRay", "khaki"), ("WEB-DL", "plum"), ("WEBRip", "coral")):
        name = f"Cedar.Whistle.2013.1080p.{source}.x264-MADEUP"
        copies[name] = video(90, colour)
        rig.usenet.post(Post(name, ids, {f"{name}.mkv": copies[name]}))
    rig.get_film(114, "Cedar Whistle")
    rig.shows("Cedar Whistle", "ready")
    seen = []
    for _ in range(3):
        [now] = [v for at, v in rig.library(rig.films).items() if at.startswith("Cedar Whistle")]
        assert now not in seen
        seen.append(now)
        if len(seen) == 3:
            break
        rig.ok(rig.app.post("/api/watch/another-copy/114"))

        def replaced(old: bytes = now) -> bool:
            held = [v for at, v in rig.library(rig.films).items() if at.startswith("Cedar Whistle")]
            return len(held) == 1 and held != [old]

        wait_until("another copy", replaced)
        wait_until(
            "the swap to end",
            lambda: rig.app.get("/api/watch/another-copy/114")[1].get("step") == "done",
        )
    assert max(rig.usenet.fetched[name] for name in copies) == 1
