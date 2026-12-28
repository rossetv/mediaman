"""What NZBGet does of itself, or a person does in it, while mediaman only watches."""

from __future__ import annotations

import base64
import shutil
import time

import pytest

from tests.nzbget.rig import Rig, wait_until
from tests.nzbget.usenet import Post, larger, nzb, packed, video, with_repair_files

pytestmark = pytest.mark.nzbget


def _under_way(rig: Rig, tmdb_id: int, title: str, *, copies: int = 1) -> tuple[list[str], bytes]:
    """A film whose first copy is downloading, slowly enough to be seen at it until _hurry; the
    names of its copies, and the film."""
    ids = rig.usenet.film(tmdb_id, title, 2010, 90)
    film = larger(video(90, "salmon"), 1_000_000)
    names = []
    for tag in ("1080p.BluRay", "720p.WEB-DL")[:copies]:
        name = f"{title.replace(' ', '.')}.2010.{tag}.x264-MADEUP"
        rig.usenet.post(Post(name, ids, {f"{name}.7z": packed({f"{name}.mkv": film})}, slow=1.0))
        names.append(name)
    rig.get_film(tmdb_id, title)
    rig.shows(title, "downloading")
    wait_until("some of it", lambda: (rig.nzbget.queue(names[0]) or {}).get("SuccessArticles"))
    return names, film


def _hurry(rig: Rig) -> None:
    for post in rig.usenet.posts.values():
        post.slow = 0.0


def _arrives(rig: Rig, title: str, name: str, film: bytes, *, fetched: int = 1) -> None:
    rig.shows(title, "ready", 90)
    held = [v for at, v in rig.library(rig.films).items() if at.startswith(title)]
    assert held == [film]
    rig.nothing_left(name)
    assert rig.usenet.fetched[name] == fetched


def test_a_job_deleted_in_nzbget_with_no_trace_is_fetched_again(rig: Rig):
    [name], film = _under_way(rig, 141, "Marble Oar")
    rig.nzbget.edit("GroupFinalDelete", rig.nzbget.queue(name))
    _hurry(rig)

    _arrives(rig, "Marble Oar", name, film, fetched=2)


def test_a_job_paused_in_nzbget_goes_on(rig: Rig):
    [name], film = _under_way(rig, 142, "Cobalt Ferry")
    rig.nzbget.edit("GroupPause", rig.nzbget.queue(name))
    _hurry(rig)

    _arrives(rig, "Cobalt Ferry", name, film)


def test_a_job_with_nothing_but_spare_repair_files_left_goes_on(rig: Rig):
    # NZBGet begins to unpack as a file comes in, at no other time: a job whose spare repair files
    # are paused once the rest is here stands still, as one does that it was stopped at just then.
    ids = rig.usenet.film(150, "Olive Rudder", 2010, 90)
    name = "Olive.Rudder.2010.1080p.BluRay.x264-MADEUP"
    film = larger(video(90, "olive"), 1_000_000)
    files = with_repair_files(f"{name}.7z", packed({f"{name}.mkv": film}))
    post = rig.usenet.post(Post(name, ids, files, slow=0.5))
    rig.get_film(150, "Olive Rudder")
    wait_until("it to be fetched", lambda: (rig.nzbget.queue(name) or {}).get("SuccessArticles"))
    rig.nzbget.edit("GroupResume", rig.nzbget.queue(name))

    def only_spares() -> bool:
        job = rig.nzbget.queue(name)
        return bool(job) and job["RemainingFileCount"] == job["RemainingParCount"]

    wait_until("all but the repair files", only_spares)
    rig.nzbget.edit("GroupPauseExtraPars", rig.nzbget.queue(name))
    print("stands still:", rig.nzbget.queue(name))
    post.slow = 0.0

    _arrives(rig, "Olive Rudder", name, film)


def test_a_paused_queue_stays_paused_and_goes_on_once_resumed(rig: Rig):
    [name], film = _under_way(rig, 143, "Woven Cannon")
    rig.nzbget.call("pausedownload")
    _hurry(rig)
    time.sleep(15)
    assert rig.nzbget.call("status")["DownloadPaused"]
    assert rig.nzbget.queue(name)
    rig.nzbget.call("resumedownload")

    _arrives(rig, "Woven Cannon", name, film)


@pytest.mark.parametrize(
    "free",
    [
        100 * 1024**2,  # it pauses under 250 MB, with room still for what is on its way
        pytest.param(
            16384,
            marks=pytest.mark.xfail(reason="what it could not write is held against the release"),
        ),
    ],
    ids=["nearly full", "full"],
)
def test_a_queue_nzbget_paused_for_a_full_disk_goes_on_once_there_is_room(rig: Rig, free: int):
    tmdb_id, title = (144, "Plaid Lantern") if free > 16384 else (151, "Chalk Anvil")
    [name], film = _under_way(rig, tmdb_id, title)
    pauses = _low_disk_lines(rig)
    with rig.full(rig.folder / "downloads", free=free):
        wait_until("NZBGet to pause", lambda: rig.nzbget.call("status")["DownloadPaused"], 30)
        _hurry(rig)
        time.sleep(10)
    _arrives(rig, title, name, film)
    assert _low_disk_lines(rig) <= pauses + 2  # paused once, for each of its two folders


def test_a_disk_pause_ends_though_mediaman_was_started_anew(rig: Rig):
    [name], film = _under_way(rig, 152, "Pewter Swan")
    with rig.full(rig.folder / "downloads", free=100 * 1024**2):
        wait_until("NZBGet to pause", lambda: rig.nzbget.call("status")["DownloadPaused"], 30)
        time.sleep(8)  # mediaman has seen it
        rig.app.kill()
        _hurry(rig)
    rig.app.start()

    _arrives(rig, "Pewter Swan", name, film)


def test_a_persons_pause_stays_though_the_disk_was_nearly_full(rig: Rig):
    [name], film = _under_way(rig, 153, "Hazel Gondola")
    rig.nzbget.call("pausedownload")
    with rig.full(rig.folder / "downloads", free=100 * 1024**2):
        time.sleep(10)
    _hurry(rig)
    time.sleep(15)
    assert rig.nzbget.call("status")["DownloadPaused"]
    rig.nzbget.call("resumedownload")

    _arrives(rig, "Hazel Gondola", name, film)


def _low_disk_lines(rig: Rig) -> int:
    log = rig.nzbget.call("log", 0, 1000)
    return sum(entry["Text"].startswith("Low disk space") for entry in log)


def test_a_release_nzbget_has_had_before_downloads_all_the_same(rig: Rig):
    assert "yes" in [o["Value"] for o in rig.nzbget.call("config") if o["Name"] == "DupeCheck"]
    [name], film = _under_way(rig, 145, "Tin Orchid")
    rig.ok(rig.press("Tin Orchid", "stop"))
    _hurry(rig)
    rig.nothing_left(name)
    rig.nzbget.call(
        "append", f"{name}.nzb", _nzb_of(rig, name), "", 0, False, False, "", 0, "SCORE", []
    )
    wait_until("NZBGet to have had it", lambda: rig.nzbget.history(name))
    rig.get_film(145, "Tin Orchid")

    rig.shows("Tin Orchid", "ready", 90)
    assert film in rig.library(rig.films).values()


def _nzb_of(rig: Rig, name: str) -> str:
    [(number, post)] = [(n, p) for n, p in rig.usenet.posts.items() if p.name == name]
    return base64.b64encode(nzb(number, post)).decode()


def test_nzbget_stopped_for_a_while_fails_and_blocks_nothing(rig: Rig):
    [name], film = _under_way(rig, 146, "Suede Beacon")
    rig.nzbget.stop()
    time.sleep(20)
    assert rig.row("Suede Beacon")
    _hurry(rig)
    rig.nzbget.start()

    _arrives(rig, "Suede Beacon", name, film)


def test_a_download_folder_that_cannot_be_read_for_a_while_fails_and_blocks_nothing(rig: Rig):
    rig.nzbget.hold.touch()
    ids = rig.usenet.film(147, "Quartz Mitten", 2010, 90)
    name, film = "Quartz.Mitten.2010.1080p.BluRay.x264-MADEUP", video(90, "sienna")
    rig.usenet.post(Post(name, ids, {f"{name}.7z": packed({f"{name}.mkv": film})}))
    rig.get_film(147, "Quartz Mitten")
    wait_until("it to unpack", lambda: (rig.nzbget.queue(name) or {}).get("Status") == "UNPACKING")
    rig.app.stop()
    rig.nzbget.hold.unlink()
    wait_until("NZBGet to be done", lambda: rig.nzbget.history(name))
    folder = rig.films / ".mediaman-incoming" / "mm-movies" / name
    folder.chmod(0)
    rig.app.start()
    time.sleep(15)
    print("while unreadable:", rig.row("Quartz Mitten"))
    folder.chmod(0o755)

    _arrives(rig, "Quartz Mitten", name, film)


def test_good_files_are_imported_though_a_script_of_nzbgets_failed(rig: Rig):
    script = rig.nzbget.config / "scripts" / "Broken"
    script.mkdir(parents=True)
    (script / "manifest.json").write_text(_MANIFEST)
    (script / "main.sh").write_text("#!/bin/sh\nexit 94\n")
    (script / "main.sh").chmod(0o755)
    rig.nzbget.configure(ScriptDir="/config/scripts", Extensions="Broken")
    try:
        [name], film = _under_way(rig, 148, "Birch Trumpet")
        _hurry(rig)
        wait_until("NZBGet to be done", lambda: rig.nzbget.history(name))
        print("script:", (rig.nzbget.history(name) or {}).get("Status"))
        _arrives(rig, "Birch Trumpet", name, film)
    finally:
        rig.nzbget.configure(Extensions="")
        shutil.rmtree(script)


_MANIFEST = """{"main": "main.sh", "name": "Broken", "homepage": "", "kind": "POST-PROCESSING",
"displayName": "Broken", "version": "1.0", "author": "nobody", "license": "GPL", "about": "Fails",
"queueEvents": "", "requirements": [], "description": ["Fails"], "options": [], "commands": [],
"taskTime": ""}"""


def test_a_job_nzbget_paused_for_its_health_fails_and_the_next_release_arrives(rig: Rig):
    rig.nzbget.configure(HealthCheck="pause")
    try:
        ids = rig.usenet.film(149, "Felt Harpoon", 2010, 90)
        film = larger(video(90, "salmon"), 1_000_000)
        bad, good = (f"Felt.Harpoon.2010.{t}.x264-MADEUP" for t in ("1080p.BluRay", "720p.WEB-DL"))
        rig.usenet.post(
            Post(bad, ids, {f"{bad}.7z": packed({f"{bad}.mkv": film})}, missing_every=2, slow=0.1)
        )
        rig.usenet.post(Post(good, ids, {f"{good}.mkv": film}))
        rig.get_film(149, "Felt Harpoon")
        time.sleep(12)
        assert rig.usenet.fetched[bad] == 1

        _arrives(rig, "Felt Harpoon", good, film)
        rig.nothing_left(bad)
    finally:
        rig.nzbget.configure(HealthCheck="park")
