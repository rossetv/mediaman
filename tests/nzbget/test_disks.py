"""A disk added beside the libraries', with a real NZBGet given its folders, and pulled out as
something is downloaded for it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.nzbget.rig import SpareDiskRig, files_of, wait_until
from tests.nzbget.usenet import Post, larger, video

pytestmark = pytest.mark.nzbget


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SpareDiskRig]:
    # A rig of its own: a disk added stays, and would take other tests' titles.
    made = SpareDiskRig(tmp_path_factory.mktemp("disks"))
    try:
        made.set_up()
        yield made
    finally:
        made.close()
        print(made.app.log.read_text())


@pytest.fixture(scope="module")
def garage(rig: SpareDiskRig) -> int:
    """The disk, added as an admin adds one; its id."""
    added = rig.app.post("/api/disks", path=str(rig.garage), name="Garage")
    disk = int(rig.ok(added)["id"])
    last: dict[str, object] = {}

    def ready() -> object:
        last.update(rig.ok(rig.app.get(f"/api/disks/{disk}/setup")))
        return last["ready"]

    try:
        wait_until("the disk to be set up", ready, 180)
    except AssertionError as exc:
        raise AssertionError(f"{exc}; it stands at {last}") from None
    wait_until("the disks to be measured", rig.all_measured, 180)
    return disk


def state_of(rig: SpareDiskRig, disk: int) -> str | None:
    listed = rig.ok(rig.app.get("/api/disks"))["disks"]
    return next((d["state"] for d in listed if d["id"] == disk), None)


def test_a_disk_added_gets_categories_in_nzbget_and_the_next_film(rig: SpareDiskRig, garage: int):
    options = {o["Name"]: o["Value"] for o in rig.nzbget.call("config")}
    led_to = [
        Path(value)
        for name, value in options.items()
        if name.startswith("Category") and name.endswith(".DestDir")
    ]
    made = [dest.parent.parent for dest in led_to if dest.is_relative_to(rig.garage)]
    assert sorted(made) == [rig.garage / "films", rig.garage / "tv"]

    ids = rig.usenet.film(141, "Copper Weathervane", 2014, 90)
    name = "Copper.Weathervane.2014.1080p.BluRay.x264-MADEUP"
    film = video(90, "maroon")
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": film}))
    with rig.full(rig.films):
        rig.get_film(141, "Copper Weathervane")
        rig.shows("Copper Weathervane", "ready", 90)

    assert list(rig.library(rig.garage / "films").values()) == [film]
    assert not files_of(rig.films, "Copper Weathervane")
    rig.nothing_left(name)


def test_a_disk_pulled_out_during_a_download_only_makes_it_wait(rig: SpareDiskRig, garage: int):
    ids = rig.usenet.film(142, "Velvet Compass", 2013, 90)
    name = "Velvet.Compass.2013.1080p.BluRay.x264-MADEUP"
    film = larger(video(90, "plum"), 1_000_000)
    post = rig.usenet.post(Post(name, ids, {f"{name}.mkv": film}, slow=1.0))
    with rig.full(rig.films):
        rig.get_film(142, "Velvet Compass")
        wait_until(
            "it to download",
            lambda: (rig.nzbget.queue(name) or {}).get("Status") == "DOWNLOADING",
        )
        rig.nzbget.call("pausedownload")

    with rig.unplugged():
        wait_until("mediaman to see the disk gone", lambda: state_of(rig, garage) == "away")
        post.slow = 0.0
        rig.nzbget.call("resumedownload")
        wait_until("the download to be held", lambda: rig.app.grab_state(name) == "held", 90)
        assert rig.nzbget.history(name)["MoveStatus"] == "FAILURE"
        assert rig.app.recorded("Velvet Compass") == []
        assert not files_of(rig.films, "Velvet Compass")

    rig.shows("Velvet Compass", "ready", 180)
    assert film in rig.library(rig.garage / "films").values()
    assert not files_of(rig.films, "Velvet Compass")
    rig.nothing_left(name)
    assert rig.usenet.fetched[name] == 1
