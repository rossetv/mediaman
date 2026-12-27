"""mediaman killed part way through putting a download in the library, and started again."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nzbget.rig import Rig, files_of, wait_until
from tests.nzbget.usenet import Post, larger, video

pytestmark = pytest.mark.nzbget

#: A copy this large takes long enough to be cut short.
LARGE = 60 * 1024 * 1024


def test_killed_during_the_copy(rig: Rig):
    ids = rig.usenet.show(221, "Brass Pigeon", 2012, 30, {1: 1})
    name = "Brass.Pigeon.S01E01.1080p.WEB-DL.x264-MADEUP"
    film = larger(video(30), LARGE)
    rig.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": film}))
    rig.get_season(221, "Brass Pigeon", 1)

    def copying() -> bool:
        return any(0 < size < len(film) for size in files_of(rig.tv, "Brass Pigeon").values())

    rig.kill_once(copying)
    assert copying(), "the copy was over before mediaman was"
    rig.app.start()

    rig.is_whole(rig.tv, "Brass Pigeon", name, film)


def test_killed_after_the_rename(rig: Rig):
    ids = rig.usenet.film(121, "Copper Finch", 2012, 90)
    name = "Copper.Finch.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "brown")}))
    rig.get_film(121, "Copper Finch")

    rig.kill_once(lambda: bool(files_of(rig.films, "Copper Finch")))
    print("recorded when killed:", rig.app.recorded("Copper Finch"))
    rig.app.start()

    rig.is_whole(rig.films, "Copper Finch", name, video(90, "brown"))


def test_killed_after_the_record(rig: Rig):
    ids = rig.usenet.film(122, "Velvet Anchor", 2012, 90)
    name = "Velvet.Anchor.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "pink")}))
    rig.get_film(122, "Velvet Anchor")

    rig.kill_once(lambda: rig.app.recorded("Velvet Anchor"))
    print("in NZBGet when killed:", rig.nzbget.has(name))
    rig.app.start()

    rig.is_whole(rig.films, "Velvet Anchor", name, video(90, "pink"))


def test_killed_before_the_job_is_cleared_from_nzbget(rig: Rig):
    ids = rig.usenet.film(123, "Amber Turnip", 2012, 90)
    name = "Amber.Turnip.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "gold")}))
    rig.app.stop()
    # A test may end before mediaman has cleared its job away.
    others = [str(job["NZBID"]) for job in rig.nzbget.call("history")]
    rig.app.start("die-before-clearing", *others)
    rig.get_film(123, "Amber Turnip")

    rig.app.process.wait(60)
    assert rig.app.recorded("Amber Turnip")
    assert rig.nzbget.history(name)
    rig.app.start()

    rig.is_whole(rig.films, "Amber Turnip", name, video(90, "gold"))


def _with_a_first_copy(rig: Rig, tmdb_id: int, title: str) -> tuple[Path, str]:
    """A film that is in, and the name a better copy of it is posted under; where its file is."""
    stem = title.replace(" ", ".")
    return rig.first_film(tmdb_id, title), f"{stem}.2012.1080p.BluRay.x264-MADEUP"


def _post_better(rig: Rig, tmdb_id: int, name: str) -> None:
    rig.post_newer({"imdbid": f"tt{tmdb_id:07d}"}, name, _better())


def _better() -> bytes:
    return larger(video(90, "white"), 5000)


def _is_replaced(rig: Rig, title: str, name: str) -> None:
    wait_until(
        "the better copy alone",
        lambda: list(files_of(rig.films, title).values()) == [len(_better())],
        90,
    )
    rig.is_whole(rig.films, title, name, _better())


@pytest.mark.parametrize("call", ["rename", "renameat2"])
def test_killed_as_a_better_copy_takes_the_name_of_the_first(rig: Rig, call: str):
    """Killed as it asks the system for a rename of, or to, the film's own name: before it is done."""
    tmdb_id, title = {"rename": (124, "Woolly Kettle"), "renameat2": (125, "Silken Barge")}[call]
    path, better = _with_a_first_copy(rig, tmdb_id, title)
    rig.app.stop()
    rig.app.start(
        under=["strace", "-f", "--seccomp-bpf", "-qq", "-o", "/dev/null", "-P", str(path),
               "-e", f"trace={call}", "-e", f"inject={call}:signal=KILL"],
    )  # fmt: skip
    _post_better(rig, tmdb_id, better)

    def is_in() -> bool:
        return files_of(rig.films, title).get(str(path)) == len(_better())

    wait_until("the better copy", lambda: rig.app.process.poll() is not None or is_in(), 90)
    if rig.app.process.poll() is None:
        pytest.skip(f"it takes the name with no {call}")
    print("left when killed:", files_of(rig.films, title))
    rig.app.start()

    _is_replaced(rig, title, better)


def test_killed_after_a_better_copy_took_the_name_of_the_first(rig: Rig):
    path, better = _with_a_first_copy(rig, 126, "Linen Compass")
    _post_better(rig, 126, better)

    # The name is free for a moment, with the old file moved aside.
    rig.kill_once(lambda: files_of(rig.films, "Linen Compass").get(str(path)) == len(_better()))
    print("recorded when killed:", rig.app.recorded("Linen Compass"))
    rig.app.start()

    _is_replaced(rig, "Linen Compass", better)
