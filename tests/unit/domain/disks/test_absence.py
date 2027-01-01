"""A disk that goes away: what is counted, asked and done, and what a return undoes."""

from __future__ import annotations

import json
import os
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.disks import absence, adding
from mediaman.domain.engine import config_store, placing, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.profiles import quality_named
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing import watcher
from mediaman.domain.engine.importing.run import Importer, ImportResult, mark_root
from mediaman.domain.engine.importing.transfer import transfer
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.library import parted, plex_paths, presence, store, wanted
from mediaman.domain.engine.live import lost
from mediaman.domain.engine.release import quality
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.shared.evicted import NOT_EVICTED, says_files_there, still_evicted
from mediaman.web.repository import watch_library
from tests.helpers.factories import (
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex
from tests.unit.domain.engine.importing.test_watcher import _Client

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = 3600
WEEK = 7 * 24 * HOUR


class World:
    """Two shared disks, Media and Garage, each with a films and a TV folder, in one Plex."""

    def __init__(self, conn, plex: FakeMediaPlex, base: Path) -> None:
        self.conn, self.plex, self.base = conn, plex, base
        self.client = PlexClient(SERVER, TOKEN)
        self.letters: list[tuple[str, str, dict]] = []
        self.roots: dict[tuple[str, str], int] = {}
        self.disks: dict[str, int] = {}
        self.now = NOW
        self.tmdb = 0
        profile = config_store.add_profile(
            conn,
            name="Any",
            kind="movie",
            min_quality="WEBDL-720p",
            cutoff_quality="Bluray-2160p",
            max_quality="Bluray-2160p",
            rank=lambda name: quality.rank("movie", quality_named(name)),
        )
        config_store.set_library_settings(conn, "1", kind="movie", profile_id=profile)
        for name in ("Media", "Garage"):
            self.add_disk(name)
        for library, kind, section in (("1", "movie", "movie"), ("2", "tv", "show")):
            plex.add_section(library, section, [self.folder(n, kind) for n in self.disks])

    def folder(self, disk: str, kind: str = "movie") -> Path:
        return self.base / "disks" / disk / ("films" if kind == "movie" else "tv")

    def add_disk(self, name: str) -> int:
        disk = self.conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, str(self.base / "disks" / name), NOW.isoformat()),
        ).lastrowid
        self.disks[name] = disk
        for library, kind in (("1", "movie"), ("2", "tv")):
            folder = self.folder(name, kind)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / ".mediaman-root").write_text("x")
            self.conn.execute(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1:x')",
                (f"library_seen:{folder}",),
            )
            root = store.add_root_folder(self.conn, kind, str(folder), NOW.isoformat())
            self.conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
                (disk, library, root),
            )
            self.roots[name, kind] = root
        self.conn.commit()
        return disk

    def film(
        self,
        disk: str,
        title: str,
        *,
        kept: bool = False,
        movie: int | None = None,
        quality_name: str = "WEBDL-1080p",
    ) -> tuple[int, int, Path]:
        """A film with a file on *disk*, listed by Plex; its movie id, file id and path."""
        file = self.folder(disk) / title / f"{title}.mkv"
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(title.encode())
        new = movie is None
        if new:
            self.tmdb += 1
            movie = store.add_movie(
                self.conn,
                tmdb_id=self.tmdb,
                title=title,
                now=NOW.isoformat(),
                plex_library_id="1",
                root_folder_id=self.roots[disk, "movie"],
                path=title,
            )
        file_id = store.add_movie_file(
            self.conn,
            movie,
            f"{title}.mkv",
            NOW.isoformat(),
            size_bytes=file.stat().st_size,
            quality_name=quality_name,
            root_folder_id=self.roots[disk, "movie"],
            folder=title,
        )
        self.plex.scan("1")
        if new:
            media_id = self.plex.item_of(str(file)).key
            insert_media_item(
                self.conn,
                id=media_id,
                media_type="movie",
                plex_library_id=1,
                plex_rating_key=media_id,
                file_path=str(file),
            )
            self._matched(media_id)
            if kept:
                insert_scheduled_action(
                    self.conn, media_item_id=media_id, action="protected_forever", token=media_id
                )
        self.conn.commit()
        return movie, file_id, file

    def _matched(self, media_id: str) -> None:
        self.conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (self.tmdb, media_id))

    def season(self, where: list[str]) -> tuple[int, list[int]]:
        """A show's first season, an episode on each disk named in *where*."""
        self.tmdb += 1
        show = store.add_series(
            self.conn,
            tmdb_id=self.tmdb,
            title="Night Ferry",
            now=NOW.isoformat(),
            plex_library_id="2",
            root_folder_id=self.roots[where[0], "tv"],
            path="Night Ferry",
        )
        store.add_season(self.conn, show, 1)
        episodes = []
        for number, disk in enumerate(where, 1):
            episode = store.add_episode(self.conn, show, 1, number)
            name = f"Night Ferry - S01E0{number}.mkv"
            (self.folder(disk, "tv") / "Night Ferry").mkdir(exist_ok=True)
            (self.folder(disk, "tv") / "Night Ferry" / name).write_bytes(b"episode")
            store.add_episode_file(
                self.conn,
                episode,
                name,
                NOW.isoformat(),
                size_bytes=7,
                root_folder_id=self.roots[disk, "tv"],
                folder="Night Ferry",
            )
            episodes.append(episode)
        insert_media_item(
            self.conn,
            id=f"s{show}",
            media_type="tv",
            season_number=1,
            plex_library_id=2,
            file_path=str(self.folder(where[0], "tv") / "Night Ferry"),
        )
        self._matched(f"s{show}")
        self.conn.commit()
        return show, episodes

    def unplug(self, disk: str = "Garage") -> None:
        (self.base / "disks" / disk).rename(self.base / f"away-{disk}")

    def plug(self, disk: str = "Garage") -> None:
        (self.base / f"away-{disk}").rename(self.base / "disks" / disk)

    def look(self, after: timedelta = MINUTE) -> None:
        self.now += after
        absence.look(self.conn, self.client, self.now, secret_key="k")

    def missing_for(self, seconds: int, disk: str = "Garage") -> None:
        """Look as if the disk had been missing for *seconds* of counted time, after the hour
        that comes before the question where that is longer ago."""
        self.look()
        if seconds > HOUR and self.disk(disk)["asked_at"] is None:
            self.missing_for(HOUR, disk)
        self.conn.execute(
            "UPDATE engine_disks SET away_seconds = ? WHERE id = ?",
            (seconds, self.disks[disk]),
        )
        self.conn.commit()
        self.look()

    def disk(self, name: str = "Garage"):
        return self.conn.execute(
            "SELECT * FROM engine_disks WHERE id = ?", (self.disks[name],)
        ).fetchone()

    def one(self, sql: str, *args):
        return self.conn.execute(sql, args).fetchone()


@pytest.fixture
def world(conn, tmp_path, monkeypatch) -> World:
    plex = FakeMediaPlex().install(monkeypatch)
    plex.auto_empty = False
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "disks"))
    monkeypatch.setattr(parted, "plex_sessions", lambda conn, key: [])
    world = World(conn, plex, tmp_path)

    def send(conn, secret_key, what, name, **facts):
        world.letters.append((what, name, facts))

    monkeypatch.setattr(absence.mail, "send", send)
    return world


def _files(world: World) -> list[str]:
    return sorted(str(p.relative_to(world.base)) for p in world.base.rglob("*.mkv"))


def test_an_unplugged_disk_is_asked_about_after_an_hour_and_nothing_happens_to_it(world):
    movie, file_id, _ = world.film("Garage", "Orbit Seven")
    world.unplug()
    before = _files(world)

    world.missing_for(HOUR - 120)
    assert world.letters == []
    world.missing_for(HOUR)

    what, name, facts = world.letters[0]
    assert (what, name) == ("asked", "Garage")
    assert facts["once"] == f"{world.disks['Garage']}:{world.disk()['away_since']}"
    assert facts["on"] - world.now > timedelta(days=6)
    absence.answer(world.conn, world.disks["Garage"], "coming")
    world.missing_for(WEEK + HOUR)

    assert world.disk()["state"] == "in_use"
    assert world.one("SELECT file_id, evicted_at FROM engine_movies")[:] == (file_id, None)
    assert _files(world) == before

    world.plug()
    world.look()
    assert world.disk()["away_since"] is None and world.disk()["answer"] is None


def test_a_week_without_an_answer_keeps_the_kept_wanted_and_lets_the_others_leave(world):
    kept = [world.film("Garage", f"Kept {n}", kept=True)[0] for n in range(2)]
    others = [world.film("Garage", f"Other {n}")[0] for n in range(3)]
    stays = world.film("Media", "Elsewhere")[1]
    world.unplug()

    world.missing_for(WEEK)

    disk = world.disk()
    assert disk["state"] == "gone"
    rows = {r["id"]: r for r in world.conn.execute("SELECT * FROM engine_movies")}
    for movie in kept:
        assert rows[movie]["file_id"] is None and rows[movie]["evicted_at"] is None
        assert rows[movie]["monitored"] == 1
    for movie in others:
        assert rows[movie]["file_id"] is None and rows[movie]["evicted_at"]
        assert not rows[movie]["monitored"]
    assert world.one("SELECT file_id FROM engine_movies WHERE title = 'Elsewhere'")[0] == stays
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 5
    audited = world.conn.execute(
        "SELECT a.detail FROM audit_log a JOIN deleted_media d ON d.audit_id = a.id"
        " WHERE a.action = 'evicted'"
    ).fetchall()
    assert [r[0] for r in audited] == ["disk_gone"] * 3
    what, _, facts = world.letters[-1]
    assert what == "gone" and (facts["kept"], facts["partly"], facts["others"]) == (2, 0, 3)


def test_a_season_partly_elsewhere_is_not_evicted_and_stays_wanted(world):
    show, (here, there) = world.season(["Media", "Garage"])
    assert absence.would_leave(world.conn, world.disks["Garage"]) == (0, 1, 0)
    world.unplug()

    world.missing_for(WEEK)

    assert world.one("SELECT evicted_at FROM engine_seasons")[0] is None
    assert world.one("SELECT file_id FROM engine_episodes WHERE id = ?", here)[0] is not None
    assert world.one("SELECT file_id, monitored FROM engine_episodes WHERE id = ?", there)[:] == (
        None,
        1,
    )


def test_a_season_all_on_the_disk_leaves_as_an_evicted_one(world):
    world.season(["Garage", "Garage"])
    world.unplug()

    world.missing_for(WEEK)

    assert world.one("SELECT evicted_at FROM engine_seasons")[0]
    assert world.one("SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NOT NULL")[0] == 0


def test_a_disk_back_from_the_dead_brings_its_titles_back(world):
    movie, file_id, _ = world.film("Garage", "Orbit Seven")
    show, (episode,) = world.season(["Garage"])
    world.unplug()
    world.missing_for(WEEK)

    world.plug()
    world.look()

    assert world.disk()["state"] == "in_use" and world.disk()["back_at"]
    assert world.one("SELECT file_id, evicted_at, monitored FROM engine_movies")[:] == (
        file_id,
        None,
        1,
    )
    assert world.one("SELECT evicted_at, monitored FROM engine_seasons")[:] == (None, 1)
    assert world.one("SELECT file_id FROM engine_episodes")[0] is not None
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 0


def _listed(world: World) -> set[str]:
    """The titles the library lists."""
    rows = world.conn.execute(f"SELECT media_type FROM media_items WHERE {NOT_EVICTED}")
    return {r["media_type"] for r in rows}


def test_a_title_back_under_the_same_plex_key_is_listed_and_playable_at_once(world):
    world.film("Garage", "Orbit Seven")
    world.season(["Garage"])
    world.unplug()
    world.missing_for(WEEK)
    assert _listed(world) == set()

    world.plug()
    world.look()

    assert _listed(world) == {"movie", "tv"}
    assert watch_library.evicted_titles(world.conn, ["1", "2"]) == []
    assert not still_evicted(world.conn, movie=True, tmdb_id=1)
    removed = (
        "(SELECT MAX(a.created_at) FROM audit_log a"
        " WHERE a.media_item_id = media_items.id AND a.action = 'evicted')"
    )
    there = world.conn.execute(
        f"SELECT COUNT(*) FROM media_items WHERE {says_files_there('media_items', removed)}",
        {"now": world.now.isoformat()},
    ).fetchone()[0]
    assert there == 2


def test_a_title_asked_for_again_before_its_disk_returned_is_listed_too(world):
    movie = world.film("Garage", "Orbit Seven")[0]
    world.unplug()
    world.missing_for(WEEK)
    wanted.redownload(world.conn, "movie", movie, now=NOW.isoformat())
    world.film("Media", "Orbit Seven", movie=movie)

    world.plug()
    world.look()

    assert _listed(world) == {"movie"}


def test_a_gone_disk_plex_finds_again_after_losing_it_is_said_to_be_back(world, monkeypatch):
    world.film("Garage", "Orbit Seven")
    world.unplug()
    world.missing_for(WEEK)
    found = iter([True, False, True])
    monkeypatch.setattr(world.client, "finds_folder", lambda path: next(found))

    seen = []
    for _ in range(3):
        world.look()
        seen.append(world.disk()["plex_sees"])

    # Finding it before it was ever lost may be Plex's memory, so that does not count.
    assert seen == [None, 0, 1]


def test_time_mediaman_was_off_does_not_count(world):
    world.film("Garage", "Orbit Seven")
    world.unplug()
    world.look()

    world.look(timedelta(days=8))
    world.look()

    assert world.disk()["state"] == "in_use"
    assert world.disk()["away_seconds"] < HOUR


def test_nothing_is_counted_while_every_disk_is_away(world):
    world.film("Garage", "Orbit Seven")
    world.unplug("Garage")
    world.unplug("Media")

    world.look()
    world.look()

    assert world.disk()["away_seconds"] == 0 and world.disk("Media")["away_seconds"] == 0
    assert world.letters == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens any folder")
def test_a_disk_mediaman_may_not_open_is_not_missing(world):
    world.film("Garage", "Orbit Seven")
    folders = [world.folder("Garage", "movie"), world.folder("Garage", "tv")]
    for folder in folders:
        folder.chmod(0)
    try:
        world.look()
    finally:
        for folder in folders:
            folder.chmod(0o755)

    assert world.disk()["away_since"] is None


def test_a_disk_plex_still_reads_is_not_counted(world, monkeypatch):
    world.film("Garage", "Orbit Seven")
    world.unplug()
    monkeypatch.setattr(world.client, "reads", lambda key, path: True)

    world.look()
    world.look()
    assert world.disk()["away_seconds"] == 0
    world.missing_for(WEEK)

    assert world.disk()["plex_sees"] == 1 and world.disk()["state"] == "in_use"
    assert world.letters == []


def test_with_no_other_disk_for_its_libraries_it_is_waited_for(world):
    world.film("Garage", "Orbit Seven")
    world.conn.execute(
        "UPDATE engine_disks SET state = 'emptying' WHERE id = ?", (world.disks["Media"],)
    )
    world.unplug()

    world.missing_for(WEEK)

    assert world.disk()["state"] == "in_use" and world.letters == []
    with pytest.raises(absence.Refused):
        absence.count_as_gone(world.conn, world.disks["Garage"], by="person")


def _asked(world: World) -> list[datetime]:
    """The date each question so far named."""
    return [facts["on"] for what, _, facts in world.letters if what == "asked"]


def _library_of(world: World, disk: str, library: str) -> None:
    """Films on *disk* belong to *library*."""
    world.conn.execute(
        "UPDATE engine_root_folders SET plex_library_id = ? WHERE id = ?",
        (library, world.roots[disk, "movie"]),
    )
    world.conn.commit()


def test_a_disk_nobody_could_be_asked_about_has_a_whole_week_once_somebody_can(world):
    world.film("Garage", "Orbit Seven")
    _library_of(world, "Media", "9")
    world.unplug()
    world.missing_for(8 * 24 * HOUR)
    assert world.letters == [] and world.disk()["asked_at"] is None

    _library_of(world, "Media", "1")
    world.look()

    assert world.disk()["state"] == "in_use" and world.disk()["asked_at"]
    assert _asked(world) == [world.now + timedelta(days=7)]
    world.missing_for(WEEK - 120)
    assert world.disk()["state"] == "in_use"
    world.look()
    assert world.disk()["state"] == "gone"


def test_the_week_stands_still_while_no_other_disk_can_take_its_titles(world):
    world.film("Garage", "Orbit Seven")
    world.unplug()
    world.missing_for(24 * HOUR)
    counted = world.disk()["away_seconds"]

    _library_of(world, "Media", "9")
    for _ in range(3):
        world.look()
    assert world.disk()["away_seconds"] == counted
    _library_of(world, "Media", "1")
    world.look()

    assert world.disk()["away_seconds"] == counted + 60


def test_a_disk_that_is_there_cannot_be_counted_as_gone(world):
    world.film("Garage", "Orbit Seven")

    with pytest.raises(absence.Refused):
        absence.count_as_gone(world.conn, world.disks["Garage"], by="person")


def test_a_disk_back_since_the_last_look_does_not_count_as_gone(world):
    movie, file_id, _ = world.film("Garage", "Orbit Seven")
    world.unplug()
    world.look()
    world.plug()

    with pytest.raises(absence.Refused):
        absence.count_as_gone(world.conn, world.disks["Garage"], by="person")

    assert world.disk()["state"] == "in_use"
    assert world.one("SELECT file_id FROM engine_movies WHERE id = ?", movie)[0] == file_id


def test_a_download_on_its_way_to_a_gone_disk_is_cancelled(world):
    movie = world.film("Media", "Orbit Seven")[0]
    grab = world.conn.execute(
        "INSERT INTO engine_grabs (kind, title_id, root_folder_id, release_title, state,"
        " created_at, updated_at, state_since, origin, tracking_id) VALUES ('movie', ?, ?,"
        " 'Orbit.Seven', 'downloading', ?, ?, ?, 'request', 't1')",
        (movie, world.roots["Garage", "movie"], *[NOW.isoformat()] * 3),
    ).lastrowid
    world.conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, ?, 1)",
        (grab, movie),
    )
    world.conn.commit()
    world.unplug()

    world.missing_for(WEEK)

    assert world.one("SELECT state FROM engine_grabs")[0] == "cancelled"


def test_a_gone_disk_is_taken_off_once_plex_has_let_go_of_its_folders(world):
    movie = world.film("Garage", "Orbit Seven")[0]
    world.unplug()
    world.missing_for(WEEK)
    disk = world.disks["Garage"]

    with pytest.raises(absence.Refused, match="still in Plex"):
        absence.take_off(world.conn, world.client, disk)
    world.client.set_folders("1", [str(world.folder("Media"))])
    world.client.set_folders("2", [str(world.folder("Media", "tv"))])
    absence.take_off(world.conn, world.client, disk)

    assert world.one("SELECT COUNT(*) FROM engine_disks")[0] == 1
    assert world.one("SELECT COUNT(*) FROM engine_movie_files")[0] == 0
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 0
    assert (
        world.one("SELECT root_folder_id FROM engine_movies WHERE id = ?", movie)[0]
        == (world.roots["Media", "movie"])
    )
    world.plug()
    world.add_disk("Garage")
    world.look()
    assert world.disk()["state"] == "in_use"


def test_a_silent_plex_stops_taking_off(world, monkeypatch):
    world.film("Garage", "Orbit Seven")
    world.unplug()
    world.missing_for(WEEK)

    def silent(section):
        raise ConnectionError

    monkeypatch.setattr(world.client, "folders", silent)

    with pytest.raises(absence.Refused, match="isn’t answering"):
        absence.take_off(world.conn, world.client, world.disks["Garage"])


def test_an_empty_disk_that_is_unplugged_leaves_the_list_without_a_question(world):
    world.conn.execute(
        "UPDATE engine_disks SET state = 'empty' WHERE id = ?", (world.disks["Garage"],)
    )
    world.client.set_folders("1", [str(world.folder("Media"))])
    world.client.set_folders("2", [str(world.folder("Media", "tv"))])
    world.unplug()

    world.look()

    assert world.disk() is None and world.letters == []


class Downloads:
    """The world with a download client, followed by the real watcher and importer."""

    def __init__(self, world: World, **importer) -> None:
        self.world, self.client = world, _Client()
        conn = world.conn
        self.categories = []
        for disk in world.disks:
            category = f"mm-{disk.lower()}"
            conn.execute(
                "UPDATE engine_root_folders SET category = ? WHERE id = ?",
                (category, world.roots[disk, "movie"]),
            )
            self.categories.append(
                ClientCategory(category, f"/d/{disk}/films/.mediaman-incoming/{category}")
            )
        conn.commit()
        presence.note_seen(conn, mark_root)
        self.client.categories = lambda: self.categories
        self.client.remove = self.client.finished.remove
        self.importer = Importer(
            lambda: conn, read=lambda _p: 6000.0, next_release=lambda *_: None, **importer
        )
        self.clock = [NOW.timestamp()]
        self.watcher = Watcher(
            lambda: conn,
            lambda: self.client,
            PathMapper([("/d", str(world.base / "disks"))]),
            self.hand_over,
            clock=lambda: self.clock[0],
        )

    def hand_over(self, job, local_path):
        future: Future[ImportResult] = Future()
        future.set_result(self.importer.import_job(job, local_path))
        return future

    def finished(self, disk: str, movie: int, title: str) -> tuple[int, Path]:
        """A download of *movie* that the client has finished in the incoming folder of *disk*."""
        world, tracking = self.world, f"t-{disk}"
        category = f"mm-{disk.lower()}"
        folder = world.folder(disk) / ".mediaman-incoming" / category / f"{title} {disk}"
        folder.mkdir(parents=True)
        (folder / f"{title}.mkv").write_bytes(b"the new copy")
        grab = state.begin_grab(
            world.conn,
            tracking_id=tracking,
            kind="movie",
            title_id=movie,
            movie_id=movie,
            release_title=f"{title} {disk}",
            origin="press",
            now=NOW.isoformat(),
            root_folder_id=world.roots[disk, "movie"],
        )
        state.set_grab_state(world.conn, grab, "downloading", NOW.isoformat())
        self.client.finished.append(
            DownloadJob(
                client_id=str(grab),
                tracking_id=tracking,
                name=f"{title} {disk}",
                status=JobStatus.COMPLETED,
                category=category,
                total_bytes=12,
                remaining_bytes=0,
                in_history=True,
                output_path=f"/d/{disk}/films/.mediaman-incoming/{category}/{folder.name}",
            )
        )
        return grab, folder

    def rounds(self, count: int = 2) -> None:
        for _ in range(count):
            self.clock[0] += watcher.HISTORY_SECONDS
            self.watcher.poll()

    def state(self, grab: int) -> str:
        return state.get_grab(self.world.conn, grab)["state"]


@pytest.mark.parametrize("how", ["got again", "counted as gone"])
def test_a_download_that_waits_for_a_missing_disk_is_let_go_and_never_placed(world, how):
    movie = world.film("Garage", "Orbit Seven", kept=True)[0]
    downloads = Downloads(world)
    waiting, folder = downloads.finished("Garage", movie, "Orbit Seven")
    world.unplug()
    downloads.rounds()
    assert downloads.state(waiting) == "held"

    if how == "counted as gone":
        world.missing_for(WEEK)
    else:
        key = TitleKey("movie", 1)
        world.look()
        assert lost.only_stalled(world.conn, key)
        assert lost.let_go_away(world.conn, key, lost.away(world.conn, key)) is None
        lost.drop_stalled(world.conn, key, frozenset({None}))

    assert downloads.state(waiting) == "cancelled"
    assert world.one("SELECT COUNT(*) FROM engine_blocklist")[0] == 0
    assert world.one("SELECT COALESCE(SUM(failures), 0) FROM engine_wanted_attempts")[0] == 0
    [root] = placing.shared_roots(world.conn, Unit("movie", movie))
    assert root.id == world.roots["Media", "movie"]
    anew, _ = downloads.finished("Media", movie, "Orbit Seven")
    downloads.rounds()
    assert downloads.state(anew) == "imported"

    world.plug()
    downloads.rounds()
    world.look()

    assert downloads.state(waiting) == "cancelled" and not folder.exists()
    assert downloads.client.finished == []
    assert _files(world) == [
        "disks/Garage/films/Orbit Seven/Orbit Seven.mkv",
        "disks/Media/films/Orbit Seven/Orbit Seven.mkv",
    ]
    # The copy that came back is the second one, which goes as any second copy does.
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 1


def test_a_download_let_go_while_the_importer_plans_it_is_not_placed(world):
    movie = _new_film(world)

    def read(_path):
        assert state.cancel_for_missing_disk(world.conn, grab, NOW.isoformat(), error="away")
        return 6000.0

    downloads = Downloads(world)
    downloads.importer._read = read
    grab, _folder = downloads.finished("Garage", movie, "Low Water")

    downloads.rounds()

    assert downloads.state(grab) == "cancelled"
    assert _files(world) == []


def test_a_download_being_placed_on_a_disk_that_is_there_is_not_let_go(world):
    movie = _new_film(world)
    presses = []

    def move(src, target, **how):
        presses.append(lost.drop_stalled(world.conn, TitleKey("movie", 90), frozenset({None})))
        return transfer(src, target, **how)

    downloads = Downloads(world, move=move)
    grab, _folder = downloads.finished("Garage", movie, "Low Water")

    downloads.rounds()

    assert presses and downloads.state(grab) == "imported"


def test_an_import_that_runs_as_its_download_is_let_go_of_records_its_file(world):
    movie = _new_film(world)

    def move(src, target, **how):
        placed = transfer(src, target, **how)
        assert state.cancel_for_missing_disk(world.conn, grab, NOW.isoformat(), error="away")
        return placed

    downloads = Downloads(world, move=move)
    grab, _folder = downloads.finished("Garage", movie, "Low Water")

    downloads.rounds()

    [placed] = _files(world)
    path = world.one(
        "SELECT p.path FROM engine_movies m JOIN engine_file_places p"
        " ON p.kind = 'movie' AND p.file_id = m.file_id WHERE m.id = ?",
        movie,
    )[0]
    assert path == str(world.base / placed)


def test_a_title_being_moved_is_not_let_go_of(world):
    movie, file_id, _ = world.film("Garage", "Orbit Seven")
    world.unplug()
    world.look()
    key = TitleKey("movie", 1)
    unplayable = lost.away(world.conn, key)
    assert unplayable
    world.conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('movie', ?, ?, ?, 'room', 'copying', ?)",
        (movie, world.disks["Garage"], world.disks["Media"], NOW.isoformat()),
    )
    world.conn.commit()

    assert lost.let_go_away(world.conn, key, unplayable) is lost.Kept.BUSY

    assert world.one("SELECT file_id FROM engine_movies WHERE id = ?", movie)[0] == file_id


def _new_film(world: World) -> int:
    movie = store.add_movie(
        world.conn,
        tmdb_id=90,
        title="Low Water",
        year=2020,
        now=NOW.isoformat(),
        plex_library_id="1",
        root_folder_id=world.roots["Garage", "movie"],
        path="Low Water",
    )
    world.conn.commit()
    return movie


def test_a_disk_does_not_count_as_gone_while_the_other_for_its_libraries_is_away_too(world):
    world.add_disk("Archive")
    world.conn.execute(
        "UPDATE engine_root_folders SET plex_library_id = '9' WHERE disk_id = ?",
        (world.disks["Archive"],),
    )
    world.conn.commit()
    world.film("Garage", "Orbit Seven")
    world.unplug("Media")
    world.unplug()

    world.missing_for(WEEK)

    assert world.disk()["state"] == "in_use" and world.disk("Media")["state"] == "in_use"
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 0

    world.plug("Media")
    world.look()

    assert world.disk()["state"] == "gone"


@pytest.mark.parametrize("how", ["got again", "counted as gone"])
def test_a_season_whose_disk_goes_part_way_through_its_import_is_let_go(world, how):
    show, [elsewhere] = world.season(["Media"])
    episodes = [store.add_episode(world.conn, show, 1, n) for n in (2, 3, 4)]
    world.conn.commit()
    placed = []

    def move(src, target, **kw):
        if placed:
            world.unplug()
        placed.append(target)
        return transfer(src, target, **kw)

    downloads = Downloads(world, move=move)
    category = "mm-tv-garage"
    world.conn.execute(
        "UPDATE engine_root_folders SET category = ? WHERE id = ?",
        (category, world.roots["Garage", "tv"]),
    )
    world.conn.commit()
    downloads.categories.append(
        ClientCategory(category, f"/d/Garage/tv/.mediaman-incoming/{category}")
    )
    folder = world.folder("Garage", "tv") / ".mediaman-incoming" / category / "Night.Ferry.S01"
    folder.mkdir(parents=True)
    for number in (2, 3, 4):
        (folder / f"Night.Ferry.S01E0{number}.1080p.WEB-DL.mkv").write_bytes(b"episode")
    grab = state.begin_grab(
        world.conn,
        tracking_id="t-season",
        kind="tv",
        title_id=show,
        episode_ids=episodes,
        release_title="Night.Ferry.S01",
        origin="press",
        now=NOW.isoformat(),
        root_folder_id=world.roots["Garage", "tv"],
    )
    state.set_grab_state(world.conn, grab, "downloading", NOW.isoformat())
    downloads.client.finished.append(
        DownloadJob(
            client_id=str(grab),
            tracking_id="t-season",
            name="Night.Ferry.S01",
            status=JobStatus.COMPLETED,
            category=category,
            total_bytes=21,
            remaining_bytes=0,
            in_history=True,
            output_path=f"/d/Garage/tv/.mediaman-incoming/{category}/Night.Ferry.S01",
        )
    )
    downloads.rounds()
    assert downloads.state(grab) == "held"
    assert _files_of(world, episodes) == [True, False, False]

    if how == "counted as gone":
        world.missing_for(WEEK)
    else:
        key = TitleKey("tv", world.tmdb)
        world.look()
        unplayable = lost.away(world.conn, key)
        assert lost.let_go_away(world.conn, key, unplayable) is None
        lost.drop_stalled(world.conn, key, unplayable)

    assert downloads.state(grab) == "cancelled"
    assert _files_of(world, episodes) == [False, False, False]
    assert _files_of(world, [elsewhere]) == [True]
    assert world.one("SELECT COUNT(*) FROM engine_blocklist")[0] == 0
    assert world.one("SELECT COALESCE(SUM(failures), 0) FROM engine_wanted_attempts")[0] == 0
    state.begin_grab(
        world.conn,
        tracking_id="t-anew",
        kind="tv",
        title_id=show,
        episode_ids=episodes,
        release_title="Night.Ferry.S01.again",
        origin="press",
        now=NOW.isoformat(),
        root_folder_id=world.roots["Media", "tv"],
    )

    world.plug()
    # A file that may be in place is seen to by the tidy, once its disk is back.
    downloads.clock[0] += watcher.TIDY_SECONDS
    downloads.rounds()
    world.look()

    assert downloads.state(grab) == "cancelled" and not folder.exists()
    on_garage = sorted(p.name for p in world.folder("Garage", "tv").rglob("*.mkv"))
    assert len(on_garage) == 1 and "S01E02" in on_garage[0]


def _files_of(world: World, episodes: list[int]) -> list[bool]:
    return [
        world.one("SELECT file_id FROM engine_episodes WHERE id = ?", e)[0] is not None
        for e in episodes
    ]


def _gone_with_its_tv_folder_the_librarys_own(world: World, listed: Path) -> None:
    """Garage counts as gone; its TV folder is the one TV is set up with, and Plex lists *listed*
    alone for TV."""
    profile = config_store.get_library_settings(world.conn, "1")["profile_id"]
    config_store.set_library_settings(
        world.conn,
        "2",
        kind="tv",
        profile_id=profile,
        root_folder_id=world.roots["Garage", "tv"],
    )
    world.film("Garage", "Orbit Seven")
    world.unplug()
    world.missing_for(WEEK)
    world.client.set_folders("1", [str(world.folder("Media"))])
    world.client.set_folders("2", [str(listed)])
    stored = {"1": [str(world.folder("Media"))], "2": [str(listed)]}
    insert_settings(world.conn, setup_plex_locations=json.dumps(stored))


def test_a_gone_folder_is_not_read_as_the_folder_of_its_name_on_another_disk(world):
    _gone_with_its_tv_folder_the_librarys_own(world, world.folder("Media", "tv"))
    gone = str(world.folder("Garage", "tv"))

    assert plex_paths.ToPlex(lambda: world.conn).map(gone) == gone


def test_a_folder_of_plexs_own_does_not_hold_a_dead_disk_on_the_list(world):
    world.conn.execute(
        "UPDATE engine_root_folders SET plex_path = path WHERE disk_id = ?",
        (world.disks["Garage"],),
    )
    _gone_with_its_tv_folder_the_librarys_own(world, world.base / "elsewhere" / "tv")

    absence.take_off(world.conn, world.client, world.disks["Garage"])

    assert world.disk() is None


def test_asking_about_one_title_looks_at_no_folder_but_its_own(world, monkeypatch):
    movie = world.film("Garage", "Orbit Seven")[0]
    world.season(["Garage"])
    grab = state.begin_grab(
        world.conn,
        tracking_id="t",
        kind="movie",
        title_id=movie,
        movie_id=movie,
        release_title="Orbit Seven",
        origin="press",
        now=NOW.isoformat(),
        root_folder_id=world.roots["Garage", "movie"],
    )
    state.set_grab_state(world.conn, grab, "downloading", NOW.isoformat())
    world.unplug()
    looked: list[str] = []
    look = presence.look
    monkeypatch.setattr(presence, "look", lambda folder: (looked.append(folder), look(folder))[1])
    films, shows = str(world.folder("Garage")), str(world.folder("Garage", "tv"))
    film, show = TitleKey("movie", 1), TitleKey("tv", 2)

    for ask, found, folders in (
        (lambda: lost.away(world.conn, film), {None}, [films]),
        (lambda: lost.away(world.conn, show), {EpisodeRef(1, 1)}, [shows]),
        (lambda: lost.stalled(world.conn, film), {grab: {None}}, [films]),
        (lambda: lost.away_titles(world.conn), {("movie", 1), ("tv", 2)}, [films, shows]),
    ):
        looked.clear()
        assert ask() == found
        assert sorted(looked) == folders


def test_a_gone_disk_that_comes_back_is_set_up_for_a_library_ticked_meanwhile(world):
    world.unplug()
    world.missing_for(WEEK)
    assert world.disk()["state"] == "gone"
    config_store.set_library_settings(world.conn, "3", kind="movie")
    world.conn.commit()

    world.plug()
    world.look()

    assert world.disks["Garage"] in adding.unended(world.conn)
