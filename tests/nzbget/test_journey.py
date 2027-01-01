"""From asking to watching, with nothing faked between mediaman, NZBGet and the disk."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, larger, packed, video

pytestmark = pytest.mark.nzbget


def in_library(rig: Rig, film: bytes) -> bool:
    return film in rig.library(rig.films).values()


def unpacking(rig: Rig, title: str) -> int | None:
    """How far Downloads says the title is unpacked."""
    rows = rig.ok(rig.app.get("/api/downloads/strip?panel=1"))["rows"]
    row = next((r for r in rows if r["title"] == title), {})
    return row.get("step_percent") if row.get("step") == "unpacking" else None


def test_a_film_asked_for_is_fetched_unpacked_and_put_in_the_library(rig: Rig):
    ids = rig.usenet.film(101, "Quiet Kettle", 2019, 90)
    name = "Quiet.Kettle.2019.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.7z": packed({f"{name}.mkv": video(90)})}))

    rig.get_film(101, "Quiet Kettle")

    rig.shows("Quiet Kettle", "ready")
    assert in_library(rig, video(90))
    rig.nothing_left(name)
    assert rig.usenet.fetched[name] == 1


def test_a_season_asked_for_comes_as_one_pack_with_each_episode_in_its_place(rig: Rig):
    ids = rig.usenet.show(201, "Tin Harbour", 2018, 30, {1: 3})
    name = "Tin.Harbour.S01.1080p.WEB-DL.x264-MADEUP"
    episodes = {
        f"Tin.Harbour.S01E0{n}.1080p.WEB-DL.mkv": video(30, c)
        for n, c in ((1, "red"), (2, "green"), (3, "blue"))
    }
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.7z": packed(episodes)}))

    rig.get_season(201, "Tin Harbour", 1)

    rig.shows("Tin Harbour", "ready")
    found = {at: v for at, v in rig.library(rig.tv).items() if at.startswith("Tin Harbour")}
    assert sorted(found.values()) == sorted(episodes.values())
    assert [at[at.index("S01E") :][:6] for at in sorted(found)] == ["S01E01", "S01E02", "S01E03"]
    assert rig.usenet.fetched[name] == 1


def test_a_better_copy_posted_later_takes_the_place_of_the_first(rig: Rig):
    ids = rig.usenet.film(102, "Slow Lantern", 2017, 90)
    first, better = video(90, "gray"), video(90, "white")
    name = "Slow.Lantern.2017.720p.WEB-DL.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": first}))
    rig.get_film(102, "Slow Lantern")
    rig.shows("Slow Lantern", "ready")
    assert in_library(rig, first)

    name = "Slow.Lantern.2017.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": better}, posted=datetime.now(UTC)))

    wait_until("the better copy", lambda: in_library(rig, better))
    wait_until("the first copy to go", lambda: not in_library(rig, first))
    assert rig.usenet.fetched[name] == 1


def test_a_copy_of_the_wrong_length_is_dropped_and_another_fetched(rig: Rig):
    ids = rig.usenet.film(103, "Glass Orchard", 2016, 90)
    wrong, right = video(45, "red"), video(90, "teal")
    bad = "Glass.Orchard.2016.1080p.BluRay.x264-MADEUP"
    good = "Glass.Orchard.2016.720p.WEB-DL.x264-MADEUP"
    rig.usenet.post(Post(bad, ids, {f"{bad}.mkv": wrong}))
    rig.usenet.post(Post(good, ids, {f"{good}.mkv": right}))

    rig.get_film(103, "Glass Orchard")

    wait_until("the right copy", lambda: in_library(rig, right), 90)
    assert not in_library(rig, wrong)
    rig.nothing_left(bad)
    assert rig.usenet.fetched[bad] == 1


def test_a_download_with_missing_articles_fails_and_the_next_release_is_fetched(rig: Rig):
    ids = rig.usenet.film(104, "Paper Comet", 2015, 90)
    bad = "Paper.Comet.2015.1080p.BluRay.x264-MADEUP"
    good = "Paper.Comet.2015.720p.WEB-DL.x264-MADEUP"
    broken = {f"{bad}.7z": packed({f"{bad}.mkv": video(90, "red")})}
    rig.usenet.post(Post(bad, ids, broken, missing_every=2))
    rig.usenet.post(Post(good, ids, {f"{good}.mkv": video(90, "olive")}))

    rig.get_film(104, "Paper Comet")

    wait_until("the good copy", lambda: in_library(rig, video(90, "olive")), 90)
    rig.nothing_left(bad)
    assert rig.usenet.fetched == rig.usenet.fetched | {bad: 1, good: 1}


def test_a_download_that_lacks_a_little_and_cannot_be_repaired_gives_way_to_the_next(rig: Rig):
    # NZBGet finishes this one, with nothing to repair or unpack, and leaves it where it downloaded it.
    ids = rig.usenet.film(106, "Copper Thistle", 2015, 90)
    bad = "Copper.Thistle.2015.1080p.BluRay.x264-MADEUP"
    good = "Copper.Thistle.2015.720p.WEB-DL.x264-MADEUP"
    film = larger(video(90, "crimson"), 1_000_000)
    # Slow enough not to come again in the moment NZBGet takes it back to delete its files.
    rig.usenet.post(Post(bad, ids, {f"{bad}.mkv": film}, missing_every=20, slow=0.05))
    rig.usenet.post(Post(good, ids, {f"{good}.mkv": video(90, "khaki")}))

    rig.get_film(106, "Copper Thistle")

    wait_until("the good copy", lambda: in_library(rig, video(90, "khaki")), 90)
    assert rig.app.grab_reason(bad) == "health FAILURE"
    rig.nothing_left(bad)
    assert sum(at.startswith("Copper Thistle") for at in rig.library(rig.films)) == 1
    assert rig.usenet.fetched == rig.usenet.fetched | {bad: 1, good: 1}


def test_a_download_nzbget_was_stopped_in_the_middle_of_unpacking_is_not_fetched_again(rig: Rig):
    ids = rig.usenet.film(105, "Rusty Almanac", 2015, 90)
    name = "Rusty.Almanac.2015.1080p.BluRay.x264-MADEUP"
    film = video(90, "beige")
    rig.usenet.post(Post(name, ids, {f"{name}.7z": packed({f"{name}.mkv": film})}))
    # NZBGet reads how far an unpacker is from a percentage after a backspace.
    rig.nzbget.hold.write_bytes(b"\b 40%")
    rig.get_film(105, "Rusty Almanac")
    wait_until("it to unpack", lambda: (rig.nzbget.queue(name) or {}).get("Status") == "UNPACKING")
    wait_until("the step to be told", lambda: unpacking(rig, "Rusty Almanac") == 40)
    assert rig.nzbget.queue(name)["PostStageProgress"] == 400

    rig.nzbget.stop()
    rig.nzbget.hold.unlink()
    rig.nzbget.start()

    rig.shows("Rusty Almanac", "ready")
    assert in_library(rig, film)
    rig.nothing_left(name)
    assert rig.usenet.fetched[name] == 1
