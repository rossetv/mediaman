"""mediaman killed while a copy goes into a library that holds one already, or a pack, and started
again."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.nzbget.rig import Rig, copying, files_of, read, wait_until
from tests.nzbget.usenet import Post, larger, video

pytestmark = pytest.mark.nzbget

#: With a second for each large read, a copy of this many bytes takes some seconds.
LARGE = 60 * 1024 * 1024


@pytest.mark.parametrize(
    ("tmdb_id", "title", "moment"),
    [
        (301, "Moss Abacus", "in the copy"),
        (302, "Gilded Walrus", "after the record"),
        (303, "Tawny Bellows", "at the delete"),
    ],
    ids=["in the copy", "after the record", "at the delete"],
)
def test_killed_as_a_better_copy_of_another_name_replaces_an_episode(
    rig: Rig, tmdb_id: int, title: str, moment: str
):
    old = rig.first_episode(tmdb_id, title)
    first = old.read_bytes()
    name = f"{title.replace(' ', '.')}.S01E01.1080p.WEB-DL.x264-MADEUP"
    better = larger(video(30, "white"), LARGE if moment == "in the copy" else 5000)
    how = {
        "in the copy": ("slow-copy",),
        "after the record": ("die-before-delete", old.name),
        "at the delete": ("die-after-delete", old.name),
    }[moment]
    rig.app.stop()
    rig.app.start(*how)
    rig.post_newer({"tvdbid": str(tmdb_id), "season": "1"}, name, better)

    if moment == "in the copy":
        rig.kill_once(lambda: copying(rig.tv, title, better))
        assert copying(rig.tv, title, better), "the copy was over before mediaman was"
        assert old.read_bytes() == first
    else:
        rig.app.process.wait(120)
        assert len(better) in [size for _, size in rig.app.recorded(title)]
        assert old.exists() == (moment == "after the record")
    rig.app.start()

    wait_until(
        "the better copy alone",
        lambda: list(files_of(rig.tv, title).values()) == [len(better)],
        120,
    )
    rig.is_whole(rig.tv, title, name, better)


def test_killed_as_another_copy_of_the_same_name_is_copied_over_an_episode(rig: Rig):
    title = "Damp Trellis"
    ids = rig.usenet.show(304, title, 2012, 30, {1: 1})
    copies = {}
    for group, colour in (("MADEUP", "red"), ("INVENTED", "blue")):
        name = f"Damp.Trellis.S01E01.1080p.WEB-DL.x264-{group}"
        copies[name] = larger(video(30, colour), LARGE)
        rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": copies[name]}))
    rig.get_season(304, title, 1)
    rig.shows(title, "ready", 90)
    [path] = map(Path, files_of(rig.tv, title))
    first = path.read_bytes()
    [other] = [name for name, film in copies.items() if film != first]
    wait_until("it to be done with", lambda: all(not rig.nzbget.has(name) for name in copies))
    rig.app.stop()
    rig.app.start("slow-copy")
    rig.ok(rig.app.post(f"/api/watch/another-copy/{304 * 10_000 + 101}"))

    def under_way() -> bool:
        # Before the copy begins the old file leaves its name for a moment, and is put back.
        if not copying(rig.tv, title, copies[other]):
            return False
        assert path.stat().st_size == len(first), "the old file left its name during the copy"
        return True

    rig.kill_once(under_way)
    assert copying(rig.tv, title, copies[other]), "the copy was over before mediaman was"
    assert path.read_bytes() == first
    rig.app.start()

    # Started again, the old file leaves its name for a moment once more.
    wait_until("the other copy", lambda: read(path) == copies[other], 120)
    rig.is_whole(rig.tv, title, other, copies[other])


def test_killed_in_the_second_copy_of_a_season_pack(rig: Rig):
    title = "Crimson Teapot"
    ids = rig.usenet.show(305, title, 2012, 30, {1: 3})
    name = "Crimson.Teapot.S01.1080p.WEB-DL.x264-MADEUP"
    episodes = {
        f"Crimson.Teapot.S01E0{n}.1080p.WEB-DL.mkv": larger(video(30, colour), LARGE // 3)
        for n, colour in ((1, "red"), (2, "green"), (3, "blue"))
    }
    rig.usenet.post(Post(name, {**ids, "season": "1"}, episodes))
    rig.app.stop()
    rig.app.start("slow-copy")
    rig.get_season(305, title, 1)
    shortest = bytes(min(map(len, episodes.values())))

    def one_in_and_one_coming() -> bool:
        whole = any(at.endswith(".mkv") for at in files_of(rig.tv, title))
        return whole and copying(rig.tv, title, shortest)

    rig.kill_once(one_in_and_one_coming)
    assert one_in_and_one_coming(), "the copy was over before mediaman was"
    rig.app.start()

    rig.shows(title, "ready", 120)
    rig.nothing_left(name)
    found = {at: v for at, v in rig.library(rig.tv).items() if at.startswith(title)}
    assert [found[at] for at in sorted(found)] == list(episodes.values())
    assert sorted(size for _, size in rig.app.recorded(title)) == sorted(map(len, found.values()))
    assert len(files_of(rig.tv, title)) == 3
    assert rig.usenet.fetched[name] == 1


def test_killed_after_the_rename_of_a_better_copy_of_an_episode_with_subtitles(rig: Rig):
    title = "Mellow Harrier"
    old = rig.first_episode(306, title)
    subtitles = b"1\n00:00:01,000 --> 00:00:02,000\nMade up.\n"
    old.with_name(f"{old.stem}.en.srt").write_bytes(subtitles)
    name = "Mellow.Harrier.S01E01.1080p.WEB-DL.x264-MADEUP"
    better = larger(video(30, "white"), 5000)
    rig.app.stop()
    rig.app.start("stall-after-rename")
    rig.post_newer({"tvdbid": "306", "season": "1"}, name, better)

    def renamed() -> list[Path]:
        return [
            Path(at)
            for at, size in files_of(rig.tv, title).items()
            if at.endswith(".mkv") and at != str(old) and size == len(better)
        ]

    rig.kill_once(renamed)
    [new] = renamed()
    assert old.exists()
    rig.app.start()

    subtitled = new.with_name(f"{new.stem}.en.srt")
    kept = {str(new): len(better), str(subtitled): len(subtitles)}
    wait_until("the better copy and the subtitles", lambda: files_of(rig.tv, title) == kept, 90)
    assert new.read_bytes() == better
    assert subtitled.read_bytes() == subtitles
    rig.shows(title, "ready")
    rig.nothing_left(name)
    assert rig.app.recorded(title) == [(new.name, len(better))]
    assert rig.usenet.fetched[name] == 1


def test_a_library_unmounted_between_the_rename_and_the_restart_is_waited_for(rig: Rig):
    title = "Frosted Pulley"
    ids = rig.usenet.show(307, title, 2012, 30, {1: 1})
    name = "Frosted.Pulley.S01E01.1080p.WEB-DL.x264-MADEUP"
    film = video(30, "teal")
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": film}))
    rig.app.stop()
    rig.app.start("stall-after-rename")
    rig.get_season(307, title, 1)

    def renamed() -> bool:
        return any(
            at.endswith(".mkv") and size == len(film)
            for at, size in files_of(rig.tv, title).items()
        )

    rig.kill_once(renamed)
    with rig.unmounted(rig.tv):
        rig.app.start()
        time.sleep(15)  # over several of the watcher's rounds
        assert not list(rig.tv.rglob("*.mkv"))
        row = rig.row(title)
        assert row is not None and row["state"] != "ready", row
        assert rig.app.recorded(title) == []
        assert rig.usenet.fetched[name] == 1

    rig.is_whole(rig.tv, title, name, film)
