"""What gets in the way of a file going into a library: a full disk, a file of someone else's,
a person who removes or stops the title, and a viewer."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.nzbget.rig import Rig, copying, files_of, wait_until
from tests.nzbget.usenet import Post, larger, video

pytestmark = pytest.mark.nzbget

#: With a second for each large read, a copy of this many bytes takes some seconds.
LARGE = 60 * 1024 * 1024


def test_a_show_library_that_fills_as_an_episode_is_copied_takes_it_once_there_is_room(rig: Rig):
    title = "Burlap Meteor"
    ids = rig.usenet.show(308, title, 2012, 30, {1: 1})
    name = "Burlap.Meteor.S01E01.1080p.WEB-DL.x264-MADEUP"
    film = larger(video(30), LARGE)
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": film}))
    rig.app.stop()
    rig.app.start("slow-copy")
    rig.get_season(308, title, 1)
    wait_until("the copy", lambda: copying(rig.tv, title, film), 90)

    with rig.full(rig.tv):
        wait_until("it to say so", lambda: rig.wants_room(title), 90)
        assert files_of(rig.tv, title) == {}
        assert rig.app.recorded(title) == []

    rig.is_whole(rig.tv, title, name, film)


@pytest.mark.parametrize(
    ("tmdb_id", "title", "when"),
    [(309, "Nimble Gargoyle", "downloading"), (310, "Sable Accordion", "copying")],
    ids=["while it downloads", "while it is copied"],
)
def test_a_file_of_someone_elses_at_the_name_of_an_episode_is_not_replaced(
    rig: Rig, tmdb_id: int, title: str, when: str
):
    ids = {**rig.usenet.show(tmdb_id, title, 2012, 30, {1: 2}), "season": "1"}
    stem = title.replace(" ", ".")
    first, second = (f"{stem}.S01E0{n}.1080p.WEB-DL.x264-MADEUP" for n in (1, 2))
    rig.usenet.post(Post(first, ids, {f"{first}.mkv": video(30, "gray")}))
    rig.get_season(tmdb_id, title, 1)
    wait_until("the first episode", lambda: files_of(rig.tv, title), 90)
    rig.nothing_left(first)
    [path] = files_of(rig.tv, title)
    # The second episode's name, by the first's.
    target = Path(path.replace("S01E01 - Part 1", "S01E02 - Part 2"))
    assert str(target) != path

    film = larger(video(30, "blue"), LARGE if when == "copying" else 1_000_000)
    stranger = bytes(len(film))  # of the same size, so that only what is in it tells them apart
    if when == "copying":
        rig.app.stop()
        rig.app.start("slow-copy")
    post = rig.post_newer(ids, second, film)
    if when == "copying":
        wait_until("the copy", lambda: copying(rig.tv, title, film), 90)
    else:
        post.slow = 1.0
        wait_until("it to be downloading", lambda: rig.nzbget.queue(second), 90)
    target.write_bytes(stranger)
    post.slow = 0.0

    wait_until("it to say so", lambda: (rig.row(title) or {}).get("stuck") == "other", 90)
    assert target.read_bytes() == stranger
    target.unlink()

    wait_until("the episode", lambda: target.exists() and target.read_bytes() == film, 120)
    rig.nothing_left(second)
    assert len(rig.app.recorded(title)) == 2
    assert rig.usenet.fetched[second] == 1


def test_a_title_removed_while_a_better_copy_is_copied_stays_removed(rig: Rig):
    title, season = "Pallid Snorkel", 311 * 100 + 1
    rig.first_episode(311, title)
    wait_until("the library to have read it", lambda: rig.app.has_item(season), 90)
    name = "Pallid.Snorkel.S01E01.1080p.WEB-DL.x264-MADEUP"
    better = larger(video(30, "white"), 2 * LARGE)  # the removal has to fit into its copy
    rig.app.stop()
    rig.app.start("slow-copy")
    rig.post_newer({"tvdbid": "311", "season": "1"}, name, better)
    wait_until("the copy", lambda: copying(rig.tv, title, better), 90)

    rig.ok(rig.app.post(f"/api/media/{season}/delete", whole_show=True, ends_following=True))
    assert copying(rig.tv, title, better), "the copy was over before the title was removed"

    rig.nothing_left(name, 90)
    wait_until("nothing of it in the library", lambda: not files_of(rig.tv, title))
    time.sleep(12)  # over two reads of the feed
    assert files_of(rig.tv, title) == {}
    assert rig.usenet.fetched[name] == 1


def test_a_stop_pressed_while_an_episode_is_copied_stops_nothing(rig: Rig):
    title = "Dusty Bellpull"
    ids = rig.usenet.show(312, title, 2012, 30, {1: 1})
    name = "Dusty.Bellpull.S01E01.1080p.WEB-DL.x264-MADEUP"
    film = larger(video(30), LARGE)
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": film}))
    rig.app.stop()
    rig.app.start("slow-copy")
    rig.get_season(312, title, 1)
    # As a page drawn before the copy began has it.
    key = wait_until("its row", lambda: (rig.row(title) or {}).get("key"))
    wait_until("the copy", lambda: copying(rig.tv, title, film), 90)

    status, said = rig.app.post(f"/api/downloads/{key}/stop")
    assert status == 200, said
    assert copying(rig.tv, title, film), "the copy was over before the press"

    rig.is_whole(rig.tv, title, name, film)


def test_a_film_someone_is_watching_is_replaced_only_once_they_stop(rig: Rig):
    title = "Wicker Zeppelin"
    old = rig.first_film(313, title)
    first = old.read_bytes()
    wait_until("the library to have read it", lambda: rig.app.has_item(313), 90)
    name = "Wicker.Zeppelin.2012.1080p.BluRay.x264-MADEUP"
    better = larger(video(90, "white"), 5000)
    rig.plex.watching.add(313)
    rig.post_newer({"imdbid": "tt0000313"}, name, better)

    wait_until("NZBGet to be done", lambda: rig.nzbget.history(name), 90)

    def held_back() -> bool:
        # Taken up to be put in, and still a person's to stop: nothing of it has moved. A copy
        # nobody asked for has a row of its own, beside the one of the copy that is here.
        rows = rig.ok(rig.app.get("/api/downloads"))["items"]
        return rig.app.grab_state(name) == "importing" and any(
            row["title"].partition(" (")[0] == title
            and row["state"] == "almost_ready"
            and "stop" in row["can"]
            for row in rows
        )

    wait_until("it to be held back", held_back, 90)
    time.sleep(10)  # over several looks at who is watching
    assert held_back()
    assert files_of(rig.films, title) == {str(old): len(first)}
    assert old.read_bytes() == first
    assert rig.usenet.fetched[name] == 1
    rig.plex.watching.clear()

    wait_until(
        "the better copy alone",
        lambda: list(files_of(rig.films, title).values()) == [len(better)],
        90,
    )
    rig.is_whole(rig.films, title, name, better)
