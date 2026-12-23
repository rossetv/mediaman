"""mediaman killed part way through putting a download in the library, and started again."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.nzbget.rig import Rig, wait_until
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
    held = [v for at, v in rig.library(library).items() if at.startswith(title)]
    assert held == [film]
    [(path, size)] = _files_of(library, title).items()
    assert rig.app.recorded(title) == [(os.path.basename(path), size)]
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


def _with_a_first_copy(rig: Rig, tmdb_id: int, title: str) -> tuple[Path, str]:
    """A film that is in, and a better copy of it for the indexer to post; where its file is."""
    ids = rig.usenet.film(tmdb_id, title, 2012, 90)
    stem = title.replace(" ", ".")
    first, better = f"{stem}.2012.720p.WEB-DL.x264-MADEUP", f"{stem}.2012.1080p.BluRay.x264-MADEUP"
    rig.usenet.post(Post(first, ids, {f"{first}.mkv": video(90, "gray")}))
    rig.get_film(tmdb_id, title)
    rig.shows(title, "ready")
    rig.nothing_left(first)
    [path] = _files_of(rig.films, title)
    return Path(path), better


def _post_better(rig: Rig, tmdb_id: int, name: str) -> None:
    ids = {"imdbid": f"tt{tmdb_id:07d}"}
    rig.usenet.post(Post(name, ids, {f"{name}.mkv": _better()}, posted=datetime.now(UTC)))


def _better() -> bytes:
    return larger(video(90, "white"), 5000)


def _is_replaced(rig: Rig, title: str, name: str) -> None:
    wait_until(
        "the better copy alone",
        lambda: list(_files_of(rig.films, title).values()) == [len(_better())],
        90,
    )
    _is_whole(rig, rig.films, title, name, _better())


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
        return _files_of(rig.films, title).get(str(path)) == len(_better())

    wait_until("the better copy", lambda: rig.app.process.poll() is not None or is_in(), 90)
    if rig.app.process.poll() is None:
        pytest.skip(f"it takes the name with no {call}")
    print("left when killed:", _files_of(rig.films, title))
    rig.app.start()

    _is_replaced(rig, title, better)


def test_killed_after_a_better_copy_took_the_name_of_the_first(rig: Rig):
    path, better = _with_a_first_copy(rig, 126, "Linen Compass")
    _post_better(rig, 126, better)

    # The name is free for a moment, with the old file moved aside.
    _kill_once(rig, lambda: _files_of(rig.films, "Linen Compass").get(str(path)) == len(_better()))
    print("recorded when killed:", rig.app.recorded("Linen Compass"))
    rig.app.start()

    _is_replaced(rig, "Linen Compass", better)
