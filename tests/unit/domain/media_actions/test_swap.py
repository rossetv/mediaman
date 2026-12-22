"""Swapping a title's file for a copy that plays, through Radarr or Sonarr, never leaving the
title with no file."""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from plexapi.exceptions import NotFound

from mediaman.domain.media_actions import swap
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import log_audit

GIB = 1 << 30


def _release(guid: str, title: str, episodes: tuple[int, ...] = (), height: int = 2160) -> dict:
    return {
        "guid": guid,
        "indexerId": 4,
        "title": title,
        "quality": {"quality": {"name": f"WEBDL-{height}p", "resolution": height}},
        "rejected": False,
        "downloadAllowed": True,
        "mappedEpisodeInfo": [{"id": e} for e in episodes],
    }


class FakeRadarr:
    """Radarr holding one film whose file is on disk; it imports as Radarr does, deleting the
    old file before it puts the new one in."""

    def __init__(self, root: Path) -> None:
        self.folder = root / "Film (2020)"
        self.folder.mkdir(parents=True)
        self.old = self.folder / "Film.2160p.DV.mkv"
        self.old.write_bytes(b"old picture")
        self.file: dict | None = {
            "id": 801,
            "path": str(self.old),
            "sceneName": "Film.2160p.DV",
            "size": len(b"old picture"),
        }
        self.releases = [_release("dv", "Film.2160p.DV.x"), _release("hdr", "Film.2160p.HDR10")]
        self.queue: list[dict] = []
        # The commands Radarr lists, as GET /api/v3/command gives them.
        self.commands: list[dict] = []
        # The queue's state of the download, one per look at it, the last kept.
        self.states = ["downloading", "importPending"]
        self.free = 4 * GIB
        self.import_keeps_new = True
        self.next_id = 801
        self.done: list[tuple] = []
        # What was in the safety folder while the import ran.
        self.safe_during_import: list[str] = []
        # The start of the paths on disk, and what Radarr, in a container of its own, calls it.
        self.seen_as = ("", "")

    def _theirs(self, path: str) -> str:
        mine, theirs = self.seen_as
        return theirs + path.removeprefix(mine) if mine else path

    def playing(self) -> Path:
        """The file Plex plays: Radarr's, once it has scanned it."""
        return Path(self.file["path"]) if self.file else self.old

    def get_movie_by_id(self, movie_id):
        movie = {
            "id": movie_id,
            "path": self._theirs(str(self.folder)),
            "hasFile": self.file is not None,
        }
        file = self.file and {**self.file, "path": self._theirs(self.file["path"])}
        return movie | ({"movieFile": file} if file else {})

    def find_releases(self, **ids):
        self.done.append(("search", ids))
        return self.releases

    def grab_release(self, guid, indexer_id):
        self.done.append(("grab", guid))
        title = next(r["title"] for r in self.releases if r["guid"] == guid)
        self.queue = [{"id": 7, "movieId": 55, "title": title, "downloadId": "D1"}]

    def remove_from_queue(self, queue_id):
        self.done.append(("remove", queue_id, self.queue[0]["trackedDownloadState"]))
        self.queue = [e for e in self.queue if e["id"] != queue_id]
        return True

    def get_queue(self):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        for entry in self.queue:
            entry["trackedDownloadState"] = state
        return self.queue

    def manual_import_candidates(self, *, download_id=None, folder=None):
        return [
            {"path": "/downloads/D1/film.mkv", "size": GIB, "quality": {}, "rejections": []},
            {"path": "/downloads/D1/sample.mkv", "size": 1, "rejections": [{"reason": "Sample"}]},
        ]

    def free_space_at(self, path):
        return self.free

    def run_manual_import(self, files, *, import_mode="move"):
        self.done.append(("import", [f["path"] for f in files], files[0]["downloadId"]))
        self.commands.append(
            {
                "name": "ManualImport",
                "status": "completed",
                "queued": swap.now_utc().isoformat(),
                "body": {"files": list(files)},
            }
        )
        safe = self.folder.parent / swap.SAFETY_FOLDER
        self.safe_during_import = sorted(os.listdir(safe)) if safe.exists() else []
        self.old.unlink(missing_ok=True)
        if self.import_keeps_new:
            self.next_id += 1
            new = self.folder / f"Film.{self.next_id}.mkv"
            new.write_bytes(b"a new picture")
            self.file = {"id": self.next_id, "path": str(new), "size": new.stat().st_size}
            self.queue = []
        else:
            self.file = None
        return {"id": 31}

    def get_command(self, command_id):
        return {"id": command_id, "status": "completed"}

    def get_commands(self):
        return self.commands

    def rescan_movie(self, movie_id):
        self.done.append(("rescan", movie_id))
        if self.old.exists():
            self.file = {"id": 803, "path": str(self.old), "size": self.old.stat().st_size}
        else:
            self.file = None

    def find_or_create_tag(self, label):
        return 3

    def add_movie_tag(self, movie_id, tag_id):
        self.done.append(("tag", movie_id, tag_id))

    def refuse_terms_for_movie_tag(self, tag_id, terms, retired=()):
        self.done.append(("refuse", tag_id, tuple(terms), tuple(retired)))


class FakePlex:
    """Plex playing, for each rating key, the file *files* gives for it at that moment."""

    def __init__(self, files: dict | None = None) -> None:
        self.files = files or {}
        self.gone: set[str] = set()
        self.scanned: list[tuple[int, str]] = []
        section = lambda n: SimpleNamespace(  # noqa: E731
            update=lambda path: self.scanned.append((n, path))
        )
        self.server = SimpleNamespace(
            library=SimpleNamespace(sectionByID=section), fetchItem=self._item
        )

    def _item(self, key):
        if str(key) in self.gone:
            raise NotFound(f"no item {key}")
        path = Path(self.files[str(key)]())
        part = SimpleNamespace(file=str(path), size=path.stat().st_size if path.exists() else None)
        return SimpleNamespace(media=[SimpleNamespace(parts=[part])])


@pytest.fixture
def radarr(tmp_path):
    return FakeRadarr(tmp_path / "movies")


@pytest.fixture
def plex(radarr):
    return FakePlex({"401": radarr.playing})


@pytest.fixture
def waits() -> list[float]:
    """The swap's waits, in seconds."""
    return []


@pytest.fixture(autouse=True)
def _services(monkeypatch, radarr, plex, tmp_path, waits):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))

    def wait(seconds):
        waits.append(seconds)
        assert len(waits) < 50, "the swap waited on with nothing changing"

    monkeypatch.setattr(swap, "_sleep", wait)
    monkeypatch.setattr(swap, "build_radarr_from_db", lambda conn, secret: radarr)
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: plex)


def _press(conn, key="401", *, dolby_vision=True, service="radarr", arr_id=55, episode_id=None):
    return swap.press(
        conn,
        swap.Pressed(
            rating_key=key,
            username="alice",
            name="Film",
            media_id=key,
            section_id="1",
            service=service,
            arr_id=arr_id,
            episode_id=episode_id,
            height=2160,
            dolby_vision=dolby_vision,
        ),
    )


def _swapped(conn, key="401"):
    _press(conn, key)
    swap.run(conn, "secret", key)
    return swap.load(conn, key)


def test_the_copy_is_grabbed_and_imported_by_hand_with_the_old_file_kept_until_then(
    conn, radarr, plex
):
    done = _swapped(conn)

    assert done.step == "done" and done.done_count == 1
    assert ("grab", "hdr") in radarr.done
    assert ("import", ["/downloads/D1/film.mkv"], "D1") in radarr.done
    # The old file was held by its safety link while the service replaced it.
    assert radarr.safe_during_import == ["radarr-801-Film.2160p.DV.mkv"]
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []
    assert plex.scanned == [(1, str(radarr.folder))]


def test_a_title_the_import_leaves_with_no_file_gets_its_old_file_back(conn, radarr):
    radarr.import_keeps_new = False

    after = _swapped(conn)

    assert radarr.old.read_bytes() == b"old picture"
    assert ("rescan", 55) in radarr.done
    assert after.step == "retry" and after.done_count == 0
    assert "old copy is still there" in after.reason


def test_without_room_for_the_copy_nothing_is_imported(conn, radarr):
    radarr.free = GIB + GIB // 2

    after = _swapped(conn)

    assert after.step == "retry" and "room" in after.reason
    assert not any(d[0] == "import" for d in radarr.done)
    assert radarr.old.exists()


def test_room_is_judged_by_what_is_available_not_by_what_is_free(conn, radarr, monkeypatch):
    seen = []

    def available(conn, secret_key, paths, **kwargs):
        seen.append(paths)
        return GIB // 2

    monkeypatch.setattr(swap, "available_on", available)
    radarr.free = 100 * GIB

    after = _swapped(conn)

    assert after.step == "retry" and "room" in after.reason
    assert not any(d[0] == "import" for d in radarr.done)
    assert str(radarr.old.parent) in seen[0]


def test_room_the_evictor_would_make_counts_though_little_is_free(conn, radarr, monkeypatch):
    monkeypatch.setattr(swap, "available_on", lambda *a, **k: 100 * GIB)
    radarr.free = 1

    assert _swapped(conn).step == "done"


def test_where_the_disk_is_on_no_library_the_services_free_space_is_judged(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap, "available_on", lambda *a, **k: None)
    radarr.free = GIB + GIB // 2

    assert _swapped(conn).step == "retry"


def _no_link(src, dst):
    raise OSError(18, "Invalid cross-device link")


def test_the_swap_goes_on_with_the_room_check_alone_where_no_hard_link_can_be_made(
    conn, radarr, monkeypatch, caplog
):
    monkeypatch.setattr(swap.os, "link", _no_link)

    assert _swapped(conn).step == "done"
    assert radarr.safe_during_import == []
    assert "no safety link" in caplog.text and "cross-device" in caplog.text


def test_the_swap_uses_mediamans_own_paths_where_radarr_names_them_another_way(
    conn, tmp_path, monkeypatch, plex
):
    radarr = FakeRadarr(tmp_path / "data" / "movies")
    # Radarr has the library at /movies; mediaman and Plex have it at <tmp>/data/movies.
    radarr.seen_as = (str(tmp_path / "data"), "")
    monkeypatch.setattr(swap, "build_radarr_from_db", lambda conn, secret: radarr)
    plex.files["401"] = radarr.playing

    assert _swapped(conn).step == "done"
    assert radarr.safe_during_import == ["radarr-801-Film.2160p.DV.mkv"]
    # Plex is asked to scan the folder by its own name for it.
    assert plex.scanned == [(1, str(radarr.folder))]


def test_no_safety_link_is_made_outside_the_folders_mediaman_may_delete_from(
    conn, radarr, monkeypatch, tmp_path, caplog
):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(elsewhere))

    assert _swapped(conn).step == "done"
    assert radarr.safe_during_import == []
    assert not (radarr.folder.parent / swap.SAFETY_FOLDER).exists()
    assert "MEDIAMAN_DELETE_ROOTS" in caplog.text


def test_a_title_left_with_no_file_and_no_link_to_put_back_says_so_and_logs_an_error(
    conn, radarr, monkeypatch, caplog
):
    radarr.import_keeps_new = False
    monkeypatch.setattr(swap.os, "link", _no_link)

    after = _swapped(conn)

    assert after.step == "retry" and "no file now" in after.reason
    assert "still there" not in after.reason
    assert any(r.levelname == "ERROR" and "no file now" in r.getMessage() for r in caplog.records)


def test_the_old_file_is_not_put_back_outside_the_folders_mediaman_may_delete_from(
    conn, radarr, monkeypatch, tmp_path
):
    radarr.import_keeps_new = False
    imported = radarr.run_manual_import

    def roots_changed(files, *, import_mode="move"):
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
        return imported(files, import_mode=import_mode)

    radarr.run_manual_import = roots_changed
    (tmp_path / "elsewhere").mkdir()

    after = _swapped(conn)

    assert not radarr.old.exists() and "no file now" in after.reason
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == ["radarr-801-Film.2160p.DV.mkv"]


def test_a_title_that_never_had_a_file_is_not_told_its_old_copy_is_there(conn, radarr):
    radarr.file = None
    radarr.import_keeps_new = False

    after = _swapped(conn)

    assert after.step == "retry" and "old copy" not in after.reason


class Crash(Exception):
    """mediaman stopping where it stands."""


def test_a_restart_after_the_import_was_sent_still_lets_the_safety_link_go(conn, radarr):
    imported = radarr.run_manual_import

    def then_crash(files, *, import_mode="move"):
        imported(files, import_mode=import_mode)
        raise Crash

    radarr.run_manual_import = then_crash
    _press(conn)
    with pytest.raises(Crash):
        swap.run(conn, "secret", "401")

    swap.run(conn, "secret", "401")

    assert swap.load(conn, "401").step == "done"
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []


def test_a_press_keeps_the_safety_link_a_swap_holds(conn):
    _press(conn)
    conn.execute("UPDATE title_swaps SET step = 'retry', safety_link = '/m/.mediaman-swap/x'")

    pressed, _ = _press(conn)

    assert pressed.safety_link == "/m/.mediaman-swap/x"


def _made(conn, link, original, key="401"):
    """The link noted as made for *original* by the swap of *key*, as a swap notes it before
    making it."""
    conn.execute(
        "INSERT INTO title_swap_links (link, original, made_at, rating_key)"
        " VALUES (?, ?, '2026-12-01', ?)",
        (str(link), str(original), key),
    )


def _links(radarr, conn):
    """A safety folder holding a spare link to the old file, one a swap holds, and one whose
    library file is not known."""
    safe = radarr.folder.parent / swap.SAFETY_FOLDER
    safe.mkdir()
    for name in ("spare", "held", "unknown"):
        os.link(radarr.old, safe / name)
    _made(conn, safe / "spare", radarr.old)
    _press(conn)
    conn.execute("UPDATE title_swaps SET step = 'done', safety_link = ?", (str(safe / "held"),))
    return safe


def test_the_daily_look_removes_a_spare_link_to_the_library_file_and_keeps_unknown_ones(
    conn, radarr, caplog
):
    safe = _links(radarr, conn)

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "unknown"]
    assert radarr.old.read_bytes() == b"old picture"
    assert "not known" in caplog.text


def test_the_daily_look_leaves_a_spare_link_alone_while_the_swap_of_its_file_runs(
    conn, radarr, monkeypatch
):
    safe = _links(radarr, conn)
    conn.execute("UPDATE title_swaps SET old_path = ?", (str(radarr.old),))
    # Noted by the swap, and not made yet.
    _made(conn, safe / "making", radarr.old)
    monkeypatch.setattr(swap, "_running", {"401"})

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "spare", "unknown"]
    noted = conn.execute("SELECT link FROM title_swap_links").fetchall()
    assert str(safe / "making") in {row["link"] for row in noted}


def test_the_daily_look_settles_spare_links_while_another_titles_swap_runs(
    conn, radarr, monkeypatch
):
    safe = _links(radarr, conn)
    monkeypatch.setattr(swap, "_running", {"402"})

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "unknown"]


def _spare_of_gone_file(conn, radarr, monkeypatch, key="401"):
    """A spare link to the old file, noted as made by the swap of *key*, whose library name
    went; the daily look settles links and carries no swap on."""
    monkeypatch.setattr(swap, "run", lambda *args, **kwargs: None)
    safe = radarr.folder.parent / swap.SAFETY_FOLDER
    safe.mkdir()
    os.link(radarr.old, safe / "spare")
    _made(conn, safe / "spare", radarr.old, key)
    radarr.old.unlink()
    return safe


def test_a_spare_link_is_put_back_where_its_library_file_is_gone_though_a_seed_shares_it(
    conn, radarr, tmp_path, monkeypatch
):
    # The old file is a hard link of a download still seeding; the library's name went.
    seeding = tmp_path / "downloads" / "Film.2160p.DV.mkv"
    seeding.parent.mkdir()
    os.link(radarr.old, seeding)
    _press(conn)
    safe = _spare_of_gone_file(conn, radarr, monkeypatch)

    swap.look_again(conn, "secret")

    assert radarr.old.read_bytes() == b"old picture"
    assert os.listdir(safe) == []


def _replaced(conn, radarr):
    conn.execute("UPDATE title_swaps SET step = 'done'")


def _deleted(conn, radarr):
    with conn:
        log_audit(conn, "401", "deleted", "Deleted: Film [rk:401]")


def _evicted(conn, radarr):
    with conn:
        log_audit(conn, "401", "evicted", "Evicted: Film [rk:401]")


@pytest.mark.parametrize(
    "ended", [_replaced, _deleted, _evicted], ids=["replaced", "deleted", "evicted"]
)
def test_a_spare_link_is_removed_not_put_back_where_the_old_file_is_not_to_come_back(
    conn, radarr, monkeypatch, ended
):
    _press(conn)
    safe = _spare_of_gone_file(conn, radarr, monkeypatch)
    ended(conn, radarr)

    swap.look_again(conn, "secret")

    assert not radarr.old.exists()
    assert os.listdir(safe) == []


def test_a_spare_link_no_swap_is_known_to_have_made_is_not_put_back(
    conn, radarr, monkeypatch, caplog
):
    safe = _spare_of_gone_file(conn, radarr, monkeypatch, key="999")

    swap.look_again(conn, "secret")

    assert not radarr.old.exists()
    assert os.listdir(safe) == ["spare"]
    assert "no swap is known to have made it" in caplog.text


def test_a_spare_link_to_a_file_no_longer_at_its_library_path_is_left(conn, radarr, caplog):
    safe = radarr.folder.parent / swap.SAFETY_FOLDER
    safe.mkdir()
    os.link(radarr.old, safe / "spare")
    _made(conn, safe / "spare", radarr.old)
    radarr.old.unlink()
    radarr.old.write_bytes(b"another picture")

    swap.look_again(conn, "secret")

    assert os.listdir(safe) == ["spare"]
    assert "left for a person" in caplog.text


def test_a_failed_download_leaves_the_old_file_and_is_tried_again_daily(conn, radarr):
    radarr.states = ["downloading", "failed"]

    after = _swapped(conn)

    assert after.step == "retry" and "download failed" in after.reason
    assert radarr.old.exists() and radarr.file["id"] == 801
    radarr.states = ["importPending"]
    swap.run(conn, "secret", "401")
    # The release that failed is not grabbed again.
    assert swap.load(conn, "401").step == "waiting"


def test_no_copy_found_waits_and_the_daily_look_swaps_one_in_without_a_new_press(
    conn, radarr, monkeypatch
):
    radarr.releases = [_release("dv", "Film.2160p.DV.x")]
    assert _swapped(conn).step == "waiting"

    radarr.releases.append(_release("hdr", "Film.2160p.HDR10"))
    monkeypatch.setattr(swap, "_follow", lambda secret, key: swap._carry_on(conn, secret, key))
    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "done"


def test_a_title_is_replaced_twice_and_no_more_and_looks_that_find_nothing_do_not_count(
    conn, radarr
):
    radarr.releases = []
    assert _swapped(conn).step == "waiting"
    for guid in ("a", "b"):
        radarr.releases = [_release(guid, f"Film.2160p.{guid}")]
        radarr.states = ["importPending"]
        radarr.old = Path(radarr.file["path"])
        assert _swapped(conn).step == "done"

    pressed, started = _press(conn)

    assert pressed.step == "limit" and not started
    assert pressed.reason and "twice" in pressed.reason


def test_a_press_while_the_swap_is_under_way_starts_nothing(conn):
    _press(conn)

    again, started = _press(conn, "402")

    assert (again.rating_key, again.step, started) == ("401", "looking", False)


def _replaced_twice_long_ago(conn, key="402"):
    conn.execute(
        "UPDATE title_swaps SET step = 'done', done_count = 2, updated_at = '2000-01-01'"
        " WHERE rating_key = ?",
        (key,),
    )


def test_a_press_waits_behind_a_swap_of_the_same_film_that_is_tried_again_daily(conn, radarr):
    radarr.releases = []
    assert _swapped(conn).step == "waiting"

    shown, started = _press(conn, "402")

    assert (shown.rating_key, shown.step, started) == ("401", "waiting", False)
    assert swap.shown(conn, swap.load(conn, "402")).rating_key == "401"


def test_a_swap_whose_film_reached_the_limit_since_its_press_looks_for_nothing(conn, radarr):
    _press(conn)
    _press(conn, "402")
    _replaced_twice_long_ago(conn)

    swap.run(conn, "secret", "401")

    assert swap.load(conn, "401").step == "limit"
    assert radarr.done == []


def test_a_film_that_reached_the_limit_while_its_copy_came_down_is_not_replaced(conn, radarr):
    _press(conn)
    _press(conn, "402")
    queue = radarr.get_queue

    def meanwhile():
        _replaced_twice_long_ago(conn)
        return queue()

    radarr.get_queue = meanwhile

    swap.run(conn, "secret", "401")

    assert swap.load(conn, "401").step == "limit"
    assert not any(d[0] == "import" for d in radarr.done)
    assert radarr.old.exists()


def _replaced_since_the_press(conn, key="402"):
    conn.execute(
        "UPDATE title_swaps SET step = 'done', done_count = 1, updated_at = '2999-01-01'"
        " WHERE rating_key = ?",
        (key,),
    )


@pytest.mark.parametrize(
    "stopped", [_replaced_twice_long_ago, _replaced_since_the_press], ids=["limit", "replaced"]
)
def test_a_swap_stopped_by_another_of_its_film_takes_its_copy_off_the_queue(conn, radarr, stopped):
    _press(conn)
    _press(conn, "402")
    queue = radarr.get_queue

    def meanwhile():
        stopped(conn)
        return queue()

    radarr.get_queue = meanwhile

    swap.run(conn, "secret", "401")

    assert any(d[:2] == ("remove", 7) for d in radarr.done) and radarr.queue == []
    assert radarr.old.exists()
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []


def test_a_dolby_vision_swap_marks_the_title_to_refuse_dolby_vision(conn, radarr):
    _swapped(conn)

    assert ("tag", 55, 3) in radarr.done
    refused = next(d for d in radarr.done if d[0] == "refuse")
    assert refused[1] == 3 and refused[2] == swap.REFUSED_TERMS
    # The plain terms an earlier build wrote are taken out of the profile.
    assert {"DV", "Dolby Vision"} <= set(refused[3])


def test_the_refused_term_names_dolby_vision_and_nothing_else():
    (term,) = swap.REFUSED_TERMS
    # As Radarr and Sonarr read a term: a regular expression between slashes, flags after.
    body, flags = term[1:].rsplit("/", 1)
    pattern = re.compile(body, re.IGNORECASE if "i" in flags else 0)

    for name in ("Film.2160p.DV.HDR10", "Film.DoVi.x265", "Film.2160p.Dolby.Vision", "Film dv"):
        assert pattern.search(name), name
    for name in ("Film.1985.DVDRip", "Adventure.Time.S01", "Film.DVD9", "Film.HDR10"):
        assert not pattern.search(name), name


def test_another_failure_takes_the_first_other_release_and_marks_nothing(conn, radarr):
    radarr.releases = [_release("dv", "Film.2160p.DV"), _release("dv2", "Film.2160p.DV.Other")]
    _press(conn, dolby_vision=False)
    swap.run(conn, "secret", "401")

    # The release of the file there now is passed over.
    assert ("grab", "dv2") in radarr.done
    assert not any(d[0] in ("tag", "refuse") for d in radarr.done)


def test_a_press_on_a_copy_radarr_does_not_manage_replaces_nothing(conn, radarr, plex, tmp_path):
    # A second copy, in a 4K library Radarr does not manage, named as Radarr's file.
    other = tmp_path / "movies-4k" / "Film (2020)" / radarr.old.name
    other.parent.mkdir(parents=True)
    other.write_bytes(b"a bigger picture")
    radarr.file["size"] = radarr.old.stat().st_size
    plex.files["401"] = lambda: other

    after = _swapped(conn)

    assert after.step == "not_in_arr" and "isn’t Radarr’s file" in after.reason
    assert not any(d[0] == "grab" for d in radarr.done)


def test_a_film_radarr_no_longer_has_cannot_be_swapped(conn, radarr):
    def gone(movie_id):
        raise SafeHTTPError(404, "not found", "http://radarr.test/api/v3/movie/55")

    radarr.get_movie_by_id = gone

    after = _swapped(conn)

    assert after.step == "not_in_arr" and "Radarr" in after.reason


def _radarr_gone(radarr, monkeypatch, plex, tmp_path):
    def gone(movie_id):
        raise SafeHTTPError(404, "not found", "http://radarr.test/api/v3/movie/55")

    radarr.get_movie_by_id = gone


def _radarr_not_set_up(radarr, monkeypatch, plex, tmp_path):
    monkeypatch.setattr(swap, "build_radarr_from_db", lambda conn, secret: None)


def _plex_plays_another_file(radarr, monkeypatch, plex, tmp_path):
    other = tmp_path / "movies-4k" / radarr.old.name
    other.parent.mkdir()
    other.write_bytes(b"a bigger picture")
    plex.files["401"] = lambda: other


@pytest.mark.parametrize(
    "cause",
    [_radarr_gone, _radarr_not_set_up, _plex_plays_another_file],
    ids=["radarr no longer has it", "radarr no longer set up", "plex plays another file"],
)
def test_a_swap_that_ends_as_not_swappable_lets_go_of_the_link_it_holds(
    conn, radarr, plex, monkeypatch, tmp_path, cause
):
    # A copy that did not come down in a day: the link to the old file is held.
    monkeypatch.setattr(swap, "_DOWNLOAD_FOR", swap.timedelta(0))
    radarr.states = ["downloading"]
    assert _swapped(conn).safety_link is not None
    conn.execute("UPDATE title_swaps SET download_id = NULL")
    cause(radarr, monkeypatch, plex, tmp_path)

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and after.safety_link is None
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []
    assert radarr.old.read_bytes() == b"old picture"


# ── Nothing leaves a title with no file ──


def _imports_itself_and_loses_it(radarr):
    """Radarr taking the download in itself as an upgrade once it is down: it deletes the old
    file, then fails to move the new one in."""
    queue = radarr.get_queue

    def imported():
        entries = queue()
        if entries and entries[0]["trackedDownloadState"] == "importPending":
            radarr.old.unlink()
            radarr.file = None
            radarr.queue = []
            return []
        return entries

    radarr.get_queue = imported


def test_a_copy_radarr_takes_in_itself_and_loses_leaves_the_old_file_put_back(conn, radarr):
    _imports_itself_and_loses_it(radarr)

    after = _swapped(conn)

    assert radarr.old.read_bytes() == b"old picture"
    assert ("rescan", 55) in radarr.done
    assert after.step == "retry" and "still there" in after.reason


def test_without_room_for_the_release_nothing_is_grabbed(conn, radarr):
    radarr.releases = [_release("hdr", "Film.2160p.HDR10") | {"size": 3 * GIB + GIB // 2}]

    after = _swapped(conn)

    assert after.step == "retry" and "room" in after.reason
    assert not any(d[0] == "grab" for d in radarr.done)


def test_a_restart_before_the_import_command_is_saved_still_puts_the_old_file_back(conn, radarr):
    radarr.import_keeps_new = False
    imported = radarr.run_manual_import

    def then_crash(files, *, import_mode="move"):
        imported(files, import_mode=import_mode)
        raise Crash

    radarr.run_manual_import = then_crash
    _press(conn)
    with pytest.raises(Crash):
        swap.run(conn, "secret", "401")
    radarr.run_manual_import = imported

    swap.run(conn, "secret", "401")

    assert radarr.old.read_bytes() == b"old picture"


def _timed_out(files, *, import_mode="move"):
    raise requests.Timeout("no answer")


def _restarted(files, *, import_mode="move"):
    raise Crash


@pytest.mark.parametrize("unanswered", [_timed_out, _restarted], ids=["timed out", "restarted"])
def test_an_import_radarr_queued_with_no_answer_back_keeps_the_old_file_safe_until_it_ends(
    conn, radarr, monkeypatch, unanswered
):
    monkeypatch.setattr(swap, "_IMPORT_FOR", swap.timedelta(0))
    monkeypatch.setattr(swap, "_LISTED_WITHIN", swap.timedelta(0))
    radarr.import_keeps_new = False
    imported = radarr.run_manual_import
    queued = []

    def queue_it(files, *, import_mode="move"):
        queued.append(files)
        radarr.commands = [
            {
                "name": "ManualImport",
                "status": "queued",
                "queued": swap.now_utc().isoformat(),
                "body": {"files": list(files)},
            }
        ]
        unanswered(files, import_mode=import_mode)

    radarr.run_manual_import = queue_it
    _press(conn)
    try:
        swap.run(conn, "secret", "401")
    except Crash:
        swap.run(conn, "secret", "401")

    waiting = swap.load(conn, "401")
    assert (waiting.step, waiting.sent) == ("replacing", "import")
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == ["radarr-801-Film.2160p.DV.mkv"]
    # The import runs at last: it deletes the old file and fails to put the new one in.
    imported(queued[0])
    radarr.commands[0]["status"] = "completed"

    swap.run(conn, "secret", "401")

    assert radarr.old.read_bytes() == b"old picture"
    assert len(queued) == 1


def test_an_import_radarr_does_not_list_yet_is_not_settled_by_the_old_file(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap, "_IMPORT_FOR", swap.timedelta(0))
    radarr.run_manual_import = _timed_out
    _press(conn)
    # The swap last changed long before its import is sent, as a daily look's retry has it.
    conn.execute("UPDATE title_swaps SET updated_at = '2000-01-01T00:00:00+00:00'")

    swap.run(conn, "secret", "401")

    waiting = swap.load(conn, "401")

    assert (waiting.step, waiting.sent) == ("replacing", "import")
    assert waiting.safety_link is not None and os.path.exists(waiting.safety_link)


def test_an_earlier_import_of_the_download_that_ended_is_not_taken_for_the_one_sent(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap, "_IMPORT_FOR", swap.timedelta(0))
    radarr.run_manual_import = _timed_out
    radarr.commands = [
        {
            "name": "ManualImport",
            "status": "failed",
            "queued": (swap.now_utc() - swap.timedelta(minutes=3)).isoformat(),
            "body": {"files": [{"downloadId": "D1"}]},
        }
    ]

    waiting = _swapped(conn)

    assert (waiting.step, waiting.sent) == ("replacing", "import")
    assert waiting.safety_link is not None and os.path.exists(waiting.safety_link)


def test_an_import_radarr_never_listed_is_settled_by_the_titles_file_once_it_would_be(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap, "_LISTED_WITHIN", swap.timedelta(0))
    radarr.run_manual_import = _timed_out

    after = _swapped(conn)

    assert after.step == "retry" and "still there" in after.reason
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []


def test_an_import_radarr_no_longer_knows_is_settled_by_the_titles_file(conn, radarr):
    radarr.import_keeps_new = False

    def trimmed(command_id):
        raise SafeHTTPError(404, "not found", "http://radarr.test/api/v3/command/31")

    radarr.get_command = trimmed

    after = _swapped(conn)

    assert radarr.old.read_bytes() == b"old picture"
    assert after.step == "retry" and after.safety_link is None


def test_an_import_still_running_after_the_wait_keeps_the_old_file_safe_until_it_ends(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap, "_IMPORT_FOR", swap.timedelta(0))
    radarr.import_keeps_new = False
    imported = radarr.run_manual_import
    queued = []
    radarr.run_manual_import = lambda files, *, import_mode="move": (
        queued.append(files) or {"id": 31}
    )
    radarr.get_command = lambda command_id: {"status": "started"}

    waiting = _swapped(conn)

    assert (waiting.step, waiting.sent) == ("replacing", "import")
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == ["radarr-801-Film.2160p.DV.mkv"]
    # The import runs at last: it deletes the old file and fails to put the new one in.
    imported(queued[0])
    radarr.get_command = lambda command_id: {"status": "failed"}

    swap.run(conn, "secret", "401")

    assert radarr.old.read_bytes() == b"old picture"
    assert len(queued) == 1


def test_an_old_file_radarr_still_lists_after_a_failed_import_is_put_back(conn, radarr):
    def failed(files, *, import_mode="move"):
        radarr.old.unlink()  # Radarr's record of the file stays
        return {"id": 31}

    radarr.run_manual_import = failed
    radarr.get_command = lambda command_id: {"status": "failed"}

    after = _swapped(conn)

    assert radarr.old.read_bytes() == b"old picture"
    assert after.step == "retry" and "still there" in after.reason


def test_a_download_that_fails_after_radarr_took_the_old_file_says_the_title_has_none(
    conn, radarr, monkeypatch
):
    monkeypatch.setattr(swap.os, "link", _no_link)
    radarr.states = ["downloading", "failed"]
    queue = radarr.get_queue

    def took_it():
        entries = queue()
        if entries and entries[0]["trackedDownloadState"] == "failed":
            radarr.old.unlink()
            radarr.file = None
        return entries

    radarr.get_queue = took_it

    after = _swapped(conn)

    assert after.step == "retry" and "still there" not in after.reason
    assert "no file now" in after.reason


def test_the_old_copy_is_not_said_to_be_there_once_radarr_took_it_away(conn, radarr, monkeypatch):
    monkeypatch.setattr(swap.os, "link", _no_link)
    monkeypatch.setattr(swap, "_DOWNLOAD_FOR", swap.timedelta(0))
    radarr.states = ["importing"]
    _press(conn)
    swap.run(conn, "secret", "401")
    # Radarr is still importing it when the day is up, and has deleted the old file.
    radarr.old.unlink()
    radarr.file = None

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "retry" and "still there" not in after.reason


def test_a_mark_radarr_did_not_take_is_tried_again_on_the_daily_look(conn, radarr):
    tag = radarr.add_movie_tag

    def down(movie_id, tag_id):
        raise requests.ConnectionError("Radarr is down")

    radarr.add_movie_tag = down
    assert _swapped(conn).step == "done"
    radarr.add_movie_tag = tag

    swap.look_again(conn, "secret")

    assert ("tag", 55, 3) in radarr.done and any(d[0] == "refuse" for d in radarr.done)
    assert [d[0] for d in radarr.done].count("search") == 1
    assert not swap.load(conn, "401").mark_pending


# ── What the daily look leaves alone ──


def test_the_daily_look_does_not_fetch_again_a_film_whose_file_was_deleted(conn, radarr):
    radarr.releases = []
    assert _swapped(conn).step == "waiting"
    radarr.old.unlink()
    radarr.file = None
    radarr.releases = [_release("hdr", "Film.2160p.HDR10")]

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and "removed" in after.reason
    assert not any(d[0] == "grab" for d in radarr.done)


def test_the_daily_look_does_not_fetch_again_a_film_plex_no_longer_has(conn, radarr, plex):
    radarr.releases = []
    assert _swapped(conn).step == "waiting"
    plex.gone.add("401")
    radarr.releases = [_release("hdr", "Film.2160p.HDR10")]

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and "removed" in after.reason
    assert not any(d[0] == "grab" for d in radarr.done)


def test_a_film_whose_file_changed_since_the_press_is_left_with_it_and_not_counted(conn, radarr):
    radarr.releases = []
    assert _swapped(conn).step == "waiting"
    other = radarr.folder / "Film.Remux.mkv"
    other.write_bytes(b"a picture someone else put in")
    radarr.file = {"id": 900, "path": str(other), "size": other.stat().st_size}
    radarr.releases = [_release("hdr", "Film.2160p.HDR10")]

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "done" and after.done_count == 0
    assert "different copy" in after.reason
    assert not any(d[0] == "grab" for d in radarr.done)


def test_the_daily_look_carries_swaps_on_one_at_a_time_in_its_own_thread(conn, monkeypatch):
    _press(conn, "401")
    _press(conn, "402", arr_id=56)
    ran = []
    monkeypatch.setattr(
        swap,
        "run",
        lambda conn, secret, key, **_: ran.append(
            (key, threading.current_thread(), set(swap._running))
        ),
    )

    swap.look_again(conn, "secret")

    here = threading.current_thread()
    assert sorted(ran, key=lambda r: r[0]) == [("401", here, {"401"}), ("402", here, {"402"})]


def test_the_daily_look_hands_a_grabbed_copy_to_its_follower_and_searches_the_next_title(
    conn, radarr, plex, monkeypatch, waits
):
    radarr.releases = []
    plex.files["402"] = radarr.playing
    for key, film in (("401", 55), ("402", 56)):
        _press(conn, key, arr_id=film)
        swap.run(conn, "secret", key)
    radarr.releases = [_release("hdr", "Film.2160p.HDR10")]
    radarr.states = ["downloading"]  # the first copy never comes down
    followed = []
    monkeypatch.setattr(swap, "_follow", lambda secret, key: followed.append(key))

    swap.look_again(conn, "secret")

    searched = [d[1]["movieId"] for d in radarr.done if d[0] == "search"]
    assert searched[-2:] == [55, 56]
    assert swap._DOWNLOAD_EVERY_S not in waits
    assert sorted(followed) == ["401", "402"]


def test_a_release_radarr_refused_is_not_picked_again(conn, radarr):
    grab = radarr.grab_release

    def refuse(guid, indexer_id):
        radarr.done.append(("grab", guid))
        raise SafeHTTPError(400, "rejected", "http://radarr.test/api/v3/release")

    radarr.grab_release = refuse
    assert _swapped(conn).step == "retry"
    radarr.grab_release = grab

    swap.run(conn, "secret", "401")

    assert [d for d in radarr.done if d[0] == "grab"] == [("grab", "hdr")]
    assert swap.load(conn, "401").step == "waiting"


def test_a_press_after_there_was_no_room_goes_on_with_the_copy_already_down(conn, radarr):
    radarr.free = GIB + GIB // 2
    assert _swapped(conn).step == "retry"
    radarr.free = 4 * GIB

    after = _swapped(conn)

    assert after.step == "done"
    assert [d[0] for d in radarr.done].count("grab") == 1


def test_a_swap_waiting_for_room_holds_no_link_and_makes_a_fresh_one_when_it_tries_again(
    conn, radarr
):
    radarr.free = GIB + GIB // 2

    waiting = _swapped(conn)

    assert waiting.step == "retry" and waiting.safety_link is None
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []
    radarr.free = 4 * GIB
    swap.run(conn, "secret", "401")
    assert swap.load(conn, "401").step == "done"
    assert radarr.safe_during_import == ["radarr-801-Film.2160p.DV.mkv"]


def _deleted_by_mediaman(conn, radarr, *, still_listed=False):
    """mediaman's scheduled deletion removing the film, as it notes it."""
    radarr.old.unlink(missing_ok=True)
    if not still_listed:
        radarr.file = None
    with conn:
        log_audit(conn, "401", "deleted", "Deleted: Film [rk:401]")


def test_a_film_mediaman_deletes_while_its_copy_comes_down_is_not_put_back(conn, radarr):
    queue = radarr.get_queue

    def deleted_meanwhile():
        entries = queue()
        if entries and entries[0]["trackedDownloadState"] == "importPending":
            _deleted_by_mediaman(conn, radarr)
        return entries

    radarr.get_queue = deleted_meanwhile

    after = _swapped(conn)

    assert not radarr.old.exists()
    assert after.step == "not_in_arr" and "removed" in after.reason
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []


def test_a_film_mediaman_deletes_that_radarr_still_lists_is_not_put_back(conn, radarr):
    radarr.states = ["downloading", "failed"]
    queue = radarr.get_queue

    def deleted_meanwhile():
        entries = queue()
        if entries and entries[0]["trackedDownloadState"] == "failed":
            _deleted_by_mediaman(conn, radarr, still_listed=True)
        return entries

    radarr.get_queue = deleted_meanwhile

    after = _swapped(conn)

    assert not radarr.old.exists() and after.safety_link is None
    assert os.listdir(radarr.folder.parent / swap.SAFETY_FOLDER) == []


def _deleted_while_downloading(conn, radarr):
    radarr.states = ["downloading"]
    queue = radarr.get_queue

    def deleted_meanwhile():
        entries = queue()
        if entries and radarr.old.exists():
            _deleted_by_mediaman(conn, radarr)
        return entries

    radarr.get_queue = deleted_meanwhile


def test_a_film_mediaman_deletes_while_its_copy_downloads_has_the_download_taken_off_the_queue(
    conn, radarr
):
    _deleted_while_downloading(conn, radarr)

    after = _swapped(conn)

    assert after.step == "not_in_arr" and "removed" in after.reason
    assert ("remove", 7, "downloading") in radarr.done and radarr.queue == []


def test_a_download_that_cannot_be_taken_off_the_queue_still_ends_the_swap(conn, radarr, caplog):
    _deleted_while_downloading(conn, radarr)

    def unreachable(queue_id):
        raise requests.ConnectionError("no route")

    radarr.remove_from_queue = unreachable

    after = _swapped(conn)

    assert after.step == "not_in_arr" and after.safety_link is None
    assert "could not be taken off the queue" in caplog.text


# ── Done once Plex has it ──


def test_the_swap_is_done_only_once_plex_has_the_new_file(conn, radarr, plex):
    # Plex still has the old file at its first two looks after the import.
    behind: list[str] = []

    def playing():
        if radarr.file and radarr.file["id"] != 801 and len(behind) < 2:
            behind.append(swap.load(conn, "401").step)
            return radarr.old
        return radarr.playing()

    plex.files["401"] = playing

    assert _swapped(conn).step == "done"
    assert behind == ["replacing", "replacing"]


def test_a_swap_whose_new_file_plex_never_shows_is_done_after_ten_minutes(
    conn, radarr, plex, waits, caplog
):
    plex.files["401"] = lambda: radarr.old

    assert _swapped(conn).step == "done"
    assert waits.count(swap._PLEX_EVERY_S) * swap._PLEX_EVERY_S == 600
    assert "after ten minutes" in caplog.text


class FakeSonarr:
    """A series whose episodes 9001 and 9002 share one file, and 9003 has its own."""

    def __init__(self, root: Path) -> None:
        self.folder = root / "Show"
        (self.folder / "Season 01").mkdir(parents=True)
        self.both = self.folder / "Season 01" / "Show.S01E07E08.mkv"
        self.both.write_bytes(b"old")
        self.releases: dict[int, list[dict]] = {}
        self.queue: list[dict] = []
        self.done: list[tuple] = []
        self.file_id = 701

    def get_episodes(self, series_id):
        both = {"hasFile": True, "episodeFileId": self.file_id}
        return [
            {"id": 9001, "seasonNumber": 1, "episodeNumber": 7, **both},
            {"id": 9002, "seasonNumber": 1, "episodeNumber": 8, **both},
            {
                "id": 9003,
                "seasonNumber": 1,
                "episodeNumber": 9,
                "hasFile": True,
                "episodeFileId": 703,
            },
        ]

    def get_episode_files(self, series_id):
        return [{"id": self.file_id, "path": str(self.both)}, {"id": 703, "path": "/x/e9.mkv"}]

    def get_series_by_id(self, series_id):
        return {"id": series_id, "path": str(self.folder)}

    def find_releases(self, **ids):
        self.done.append(("search", ids))
        return self.releases.get(ids.get("episodeId"), [])

    def grab_release(self, guid, indexer_id):
        self.done.append(("grab", guid))
        self.queue = [
            {"episodeId": 9001, "title": "Show.S01", "downloadId": "S1", "status": "completed"}
        ]

    def get_queue(self):
        return self.queue

    def manual_import_candidates(self, *, download_id=None, folder=None):
        return [
            {"path": "/dl/e0708.mkv", "size": 5, "episodes": [{"id": 9001}, {"id": 9002}]},
            {"path": "/dl/e09.mkv", "size": 5, "episodes": [{"id": 9003}]},
        ]

    def free_space_at(self, path):
        return 4 * GIB

    def run_manual_import(self, files, *, import_mode="move"):
        self.done.append(("import", [(f["path"], tuple(f["episodeIds"])) for f in files]))
        self.file_id = 702
        return {"id": 32}

    def get_command(self, command_id):
        return {"status": "completed"}

    def find_or_create_tag(self, label):
        return 3

    def add_series_tag(self, series_id, tag_id):
        self.done.append(("tag", series_id, tag_id))

    def refuse_terms_for_series_tag(self, tag_id, terms, retired=()):
        self.done.append(("refuse", tag_id))


def test_a_file_of_two_episodes_is_replaced_as_a_whole_and_no_other_episode_is_touched(
    conn, tmp_path, monkeypatch, plex
):
    sonarr = FakeSonarr(tmp_path / "tv")
    monkeypatch.setattr(swap, "build_sonarr_from_db", lambda conn, secret: sonarr)
    plex.files["201"] = lambda: sonarr.both
    sonarr.releases[9001] = [
        _release("one", "Show.S01E07", (9001,)),
        _release("both", "Show.S01E07E08", (9001, 9002)),
    ]
    _press(conn, "201", service="sonarr", arr_id=77, episode_id=9001)

    swap.run(conn, "secret", "201")

    assert sonarr.done[0] == ("search", {"episodeId": 9001})
    assert ("grab", "both") in sonarr.done
    assert ("import", [("/dl/e0708.mkv", (9001, 9002))]) in sonarr.done
    assert swap.load(conn, "201").step == "done"


def test_two_episodes_of_one_file_pressed_apart_have_it_grabbed_and_replaced_once(
    conn, tmp_path, monkeypatch, plex
):
    sonarr = FakeSonarr(tmp_path / "tv")
    monkeypatch.setattr(swap, "build_sonarr_from_db", lambda conn, secret: sonarr)
    for key in ("201", "202"):
        plex.files[key] = lambda: sonarr.both
    both = [_release("both", "Show.S01E07E08", (9001, 9002))]
    sonarr.releases = {9001: both, 9002: both}
    # Pressed before either is looked at, so neither knows yet that one file holds both.
    _press(conn, "201", service="sonarr", arr_id=77, episode_id=9001)
    _press(conn, "202", service="sonarr", arr_id=77, episode_id=9002)

    for key in ("202", "201", "202"):
        swap.run(conn, "secret", key)

    assert [d[0] for d in sonarr.done].count("grab") == 1
    assert [d[0] for d in sonarr.done].count("import") == 1
    first, second = swap.load(conn, "201"), swap.load(conn, "202")
    assert (first.step, second.step) == ("done", "done")
    assert first.done_count + second.done_count == 1


@pytest.mark.parametrize(
    "release",
    [
        _release("pack", "Show.S01", (9003,)) | {"fullSeason": True},
        _release("bare", "Show.S01E09"),
    ],
    ids=["season pack", "maps no episode"],
)
def test_an_episode_is_not_swapped_for_a_release_that_does_not_hold_just_it(
    conn, tmp_path, monkeypatch, plex, release
):
    sonarr = FakeSonarr(tmp_path / "tv")
    monkeypatch.setattr(swap, "build_sonarr_from_db", lambda conn, secret: sonarr)
    plex.files["203"] = lambda: "/x/e9.mkv"
    sonarr.releases[9003] = [release]
    _press(conn, "203", service="sonarr", arr_id=77, episode_id=9003)

    swap.run(conn, "secret", "203")

    assert not any(d[0] == "grab" for d in sonarr.done)
    assert swap.load(conn, "203").step == "waiting"


def test_a_copy_the_daily_look_grabs_for_someone_idle_leaves_them_idle(conn, radarr, monkeypatch):
    from datetime import timedelta

    from mediaman.domain.library.activity.last_active import last_active, mark_active
    from mediaman.shared.time import now_utc
    from tests.helpers.factories import insert_media_item

    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at)"
        " VALUES ('alice', 'x', '2026-01-01')"
    )
    conn.commit()
    away = now_utc() - timedelta(days=20)
    mark_active(conn, "alice", away)
    insert_media_item(conn, id="401", title="Film", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '401'")
    conn.commit()
    # A title another test left claimed would not be looked at.
    monkeypatch.setattr(swap, "_running", set())
    radarr.releases = [_release("dv", "Film.2160p.DV.x")]
    assert _swapped(conn).step == "waiting"

    radarr.releases.append(_release("hdr", "Film.2160p.HDR10"))
    monkeypatch.setattr(swap, "_follow", lambda secret, key: swap._carry_on(conn, secret, key))
    swap.look_again(conn, "secret")

    asked = conn.execute("SELECT tmdb_id FROM user_download_requests").fetchall()
    assert [r[0] for r in asked] == [77]
    assert last_active(conn, "alice") == away.isoformat()


def _rekeyed(conn):
    """The rows carry the engine's ids: switched on once, and not yet turned back."""
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('arr_rekeyed_at', 'x')")
    conn.commit()


def test_a_swap_whose_rows_carry_the_engines_ids_sends_nothing_to_the_arr(conn, radarr):
    _press(conn)
    _rekeyed(conn)

    swap.run(conn, "secret", "401")

    assert radarr.done == []
    assert swap.load(conn, "401").step == "looking"


def test_the_daily_look_holds_off_while_the_rows_carry_the_engines_ids(conn, radarr, monkeypatch):
    safe = _links(radarr, conn)
    conn.execute("UPDATE title_swaps SET step = 'waiting'")
    _rekeyed(conn)
    monkeypatch.setattr(swap, "_running", set())

    swap.look_again(conn, "secret")

    assert radarr.done == []
    assert sorted(os.listdir(safe)) == ["held", "spare", "unknown"]
