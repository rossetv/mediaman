"""A made-up server with several disks, for journeys that run the real parts together.

The database, the folders, the minute's tick, the search and grab, the download watcher and
importer, the eviction pass and the library sync are the product's own. Acted are Plex, NZBGet,
the indexer, the mount table, how large each disk is and the clock.

Sizes are scaled down: one "GB" of the product is ``UNIT`` bytes here, so a film of 10 "GB" is
a file of 640 KiB and can be copied and compared for real.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import shutil
import sys
from collections import namedtuple
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import Element, SubElement, tostring

from mediaman.cli import move_title
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.disks import absence, adding, claims, emptying, measuring, moves, rules, tick
from mediaman.domain.downloads import gone, requested, space, titles
from mediaman.domain.engine import config_store, current, health_check, placing
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadJob,
    JobStatus,
    category_folder,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state, specs
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.importing import plex_scan, transfer, watcher
from mediaman.domain.engine.importing.plex_scan import PlexScanner
from mediaman.domain.engine.importing.run import Importer, mark_root
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import places, presence, store
from mediaman.domain.engine.live import ticker, unwritten
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import space as search_space
from mediaman.domain.engine.search import wishes
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.eviction import across, line, preview
from mediaman.domain.eviction import config as eviction_config
from mediaman.domain.eviction import run as eviction
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.library.scanner.runner import run_library_sync
from mediaman.domain.mail import disks as mail
from mediaman.domain.media_actions import lost as asks
from mediaman.domain.media_actions import requests as media_requests
from mediaman.platform import db as database
from mediaman.platform.storage import mounts, speed
from mediaman.shared import time as shared_time
from tests.helpers.factories import insert_scheduled_action, insert_settings
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex
from tests.helpers.grabbers import grabber_for
from tests.helpers.mountinfo import container_mounts
from tests.helpers.status_store import InMemoryStatusStore
from tests.unit.domain.engine.clients.test_nzbget_setup import StandInNzbget, _Clock

#: What one "GB" of the product is here.
UNIT = 1 << 16
KEY = "0123456789abcdef" * 4
KEEP_FREE = 10
NZBGET = "http://nzbget.example.invalid:6789"
#: Later than the files the tests write, so that none of them is from the future.
START = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)

_Usage = namedtuple("_Usage", "total used free")
_Volume = namedtuple("_Volume", "f_bavail f_bfree f_frsize f_blocks f_flag")
_DONE_GRAB = ("imported", "failed", "cancelled")


class _Meta(type(datetime)):
    def __instancecheck__(cls, other):
        return isinstance(other, datetime.__mro__[0])


class Disk:
    def __init__(self, top: Path, name: str, size: int, rate: int) -> None:
        self.name, self.size, self.rate = name, size, rate
        self.path = top / name
        #: Where it is while unplugged.
        self.shelf = top.parent / f"unplugged-{name}"
        #: "GB" taken by files that are not mediaman's.
        self.other: float = 0

    def used(self) -> int:
        files = (os.path.join(d, f) for d, _, names in os.walk(self.path) for f in names)
        return int(self.other * UNIT) + sum(
            os.lstat(f).st_size for f in files if os.path.lexists(f)
        )


class Downloads:
    """NZBGet's queue and history. ``finish`` has what is queued arrive in its category's folder."""

    queue_paused = False

    def __init__(self, world: World) -> None:
        self.world = world
        self.jobs: dict[str, DownloadJob] = {}
        self.sizes: dict[str, int] = {}
        self.sent: list[str] = []

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        self.sent.append(category)
        number = str(len(self.sent))
        self.jobs[tracking_id] = DownloadJob(
            number, tracking_id, name, JobStatus.QUEUED, category, self.sizes.get(name, UNIT),
            self.sizes.get(name, UNIT), False,
        )  # fmt: skip
        return number

    def categories(self) -> list[ClientCategory]:
        options = dict(
            line.decode().split("=", 1)
            for line in self.world.nzbget.file.split(b"\n")
            if b"=" in line and not line.startswith(b"#")
        )
        return [
            ClientCategory(value, options[key.replace(".Name", ".DestDir")])
            for key, value in options.items()
            if key.endswith(".Name")
        ]

    def inter_dir(self) -> str:
        return ""

    def folder_of(self, category: str) -> str:
        found = category_folder(self.categories(), category)
        assert found is not None, f"NZBGet has no category {category}"
        return found

    def finish(self) -> int:
        """Every download that can be written where it goes arrives; how many did."""
        arrived = 0
        for tracking, job in list(self.jobs.items()):
            if job.in_history:
                continue
            top = Path(self.folder_of(job.category))
            # The disk it goes to is out: it waits in the queue.
            if not top.parent.parent.is_dir():
                continue
            folder = top / job.name
            folder.mkdir(parents=True, exist_ok=True)
            for name, size in self.world.files_of_release(job.name):
                with open(folder / name, "wb") as handle:
                    handle.write(name.encode())
                    handle.truncate(size)
            self.jobs[tracking] = DownloadJob(
                job.client_id, tracking, job.name, JobStatus.COMPLETED, job.category,
                job.total_bytes, 0, True, output_path=str(folder), dest_dir=str(folder),
            )  # fmt: skip
            arrived += 1
        return arrived

    def queue(self) -> list[DownloadJob]:
        return [j for j in self.jobs.values() if not j.in_history]

    def history(self) -> list[DownloadJob]:
        return [j for j in self.jobs.values() if j.in_history]

    def remove(self, job: DownloadJob) -> None:
        self.jobs.pop(job.tracking_id, None)

    def resume(self, job) -> None: ...

    def resume_all(self) -> None: ...

    def finish_again(self, job) -> None: ...

    def started_at(self) -> int:
        return 0

    def version(self) -> str:
        return "26.3"

    def downloads_paused(self) -> bool:
        return False

    def spare_room(self) -> int | None:
        return None

    def news_server_fails(self, since) -> bool | None:
        return None


class Indexer:
    """Has one release of each title somebody can ask for."""

    id = 1

    def __init__(self, world: World) -> None:
        self.world = world
        self.posts: dict[str, int] = {}
        self.searches: list[str] = []

    def _posted(self) -> list[NewznabItem]:
        return [
            NewznabItem(
                title=name,
                guid=name,
                link="https://dl.example.invalid/get",
                size=size,
                pubdate=self.world.now - timedelta(days=2),
                indexer_id=self.id,
                categories=(),
                tvdbid=None,
                imdbid=None,
                tmdbid=None,
            )
            for name, size in self.posts.items()
        ]

    def search(self, *args, **kwargs) -> list[NewznabItem]:
        self.searches.append(str(args))
        return self._posted()

    def rss(self, categories=None, *, limit=100, offset=0) -> list[NewznabItem]:
        return []

    def fetch_nzb(self, url: str) -> bytes:
        return b"<nzb>example</nzb>"


class Plex(FakeMediaPlex):
    """The fake with people watching, a server that can be silent and a note of what was asked."""

    def __init__(self) -> None:
        super().__init__()
        #: The rating keys somebody is playing.
        self.watching: set[str] = set()
        #: Folders Plex's folder browser does not find, and what is below them.
        self.hidden: set[str] = set()
        #: The TMDB id Plex matches each film's name to.
        self.guids: dict[str, int] = {}
        #: Whether two items are made one when asked.
        self.joins = True
        #: Changes to a library's folders are answered and not made.
        self.refuses_folders = False

    def _found(self, section, folder, file):
        super()._found(section, folder, file)
        for item in self.items.values():
            holds = any(m.file == file for m in item.media)
            if holds and not item.ids and item.identity[0] in self.guids:
                item.ids = [f"tmdb://{self.guids[item.identity[0]]}"]

    def _group_node(self, group, check):
        node = super()._group_node(group, check)
        if group.identity[0] in self.guids:
            SubElement(node, "Guid", id=f"tmdb://{self.guids[group.identity[0]]}")
        return node

    def join(self, original, new):
        if self.joins:
            super().join(original, new)

    def set_folders(self, section_key, folders):
        if not self.refuses_folders:
            super().set_folders(section_key, folders)

    def _read(self, path, first):
        root = Element("MediaContainer")
        if path.startswith("/services/browse/") and self.hidden:
            above = base64.b64decode(path.rsplit("/", 1)[1]).decode()
            if any(above == f or above.startswith(f + "/") for f in self.hidden):
                return 200, tostring(root)
        if path.endswith("/onDeck"):
            return 200, tostring(root)
        if path != "/status/sessions" or not self.watching:
            return super()._read(path, first)
        for key in self.watching:
            node = SubElement(root, "Video", ratingKey=key, type="movie")
            SubElement(node, "Player", state="playing")
        return 200, tostring(root)

    def asked(self, method: str, part: str) -> list[str]:
        return [url for m, url, _, _ in self.calls if m == method and part in url]


class World:
    """One server. Its libraries are films ("1") and TV ("2")."""

    LIBRARIES = {"movie": ("1", "films"), "tv": ("2", "tv")}

    def __init__(self, conn, tmp_path, monkeypatch, fake_http, fake_response) -> None:
        self.conn = conn
        self.monkeypatch = monkeypatch
        self.tmp = tmp_path
        self.top = tmp_path / "disks"
        self.top.mkdir()
        self.now = START
        self.disks: dict[str, Disk] = {}
        self.letters: list[tuple[str, str]] = []
        self.release_files: dict[str, list[tuple[str, int]]] = {}
        self._tmdb = 0
        self._sent: set[tuple[str, str]] = set()
        self._scale()
        self._clock()
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", KEY)
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path / "data"))
        database.set_connection(conn)
        self._volumes()
        self._outside(fake_http, fake_response)
        insert_settings(
            conn,
            plex_url=SERVER,
            plex_token=TOKEN,
            plex_libraries='["1", "2"]',
            keep_free_gb=str(KEEP_FREE),
            daily_limit_gb="1000",
            eviction_mode="on",
            evict_only_recoverable="false",
        )
        self._engine()
        tick.start()

    # --- What is acted ---

    def _scale(self) -> None:
        patch = self.monkeypatch.setattr
        for module, name in (
            (rules, "_GB"), (moves, "_GB"), (measuring, "_GB"), (emptying, "_GB"),
            (placing, "_GB"), (across, "_GB"), (allowance, "GB"), (line, "GB"), (eviction, "GB"),
            (space, "GB"), (preview, "GB"),
        ):  # fmt: skip
            patch(module, name, UNIT)
        patch(rules, "_FAST", 300)
        patch(eviction_config, "_SLACK", UNIT // 4)
        patch(measuring, "_ROOM", 5 * UNIT)
        patch(measuring, "_LITTLE", UNIT)
        patch(nzbget_setup, "_ROOM_FOR_TEST", UNIT)
        for module in (transfer, unwritten, watcher):
            patch(module, "ROOM_MARGIN", UNIT // 10)
        for module in (specs, search_space, placing, allowance, health_check):
            patch(module, "MIN_FREE_AFTER_BYTES", UNIT // 10)

    def _clock(self) -> None:
        world = self

        class Clock(datetime, metaclass=_Meta):
            @classmethod
            def now(cls, tz=None):
                return world.now if tz is not None else world.now.replace(tzinfo=None)

        self.monkeypatch.setattr(shared_time, "datetime", Clock)
        stand_in = SimpleNamespace(time=lambda: world.now.timestamp())
        self.monkeypatch.setattr(plex_scan, "time", stand_in)

    def _disk_of(self, path) -> Disk | None:
        path = os.path.abspath(os.fsdecode(path))
        return next(
            (
                d
                for d in self.disks.values()
                if path == str(d.path) or path.startswith(f"{d.path}{os.sep}")
            ),
            None,
        )

    def _volumes(self) -> None:
        real_usage, real_statvfs = shutil.disk_usage, os.statvfs

        def sizes(path):
            disk = None if not isinstance(path, str | os.PathLike) else self._disk_of(path)
            if disk is None:
                return None
            os.stat(path)
            total = disk.size * UNIT
            return total, max(total - disk.used(), 0)

        def disk_usage(path):
            found = sizes(path)
            return (
                real_usage(path)
                if found is None
                else _Usage(found[0], found[0] - found[1], found[1])
            )

        def statvfs(path):
            found = sizes(path)
            if found is None:
                return real_statvfs(path)
            return _Volume(found[1] // 512, found[1] // 512, 512, found[0] // 512, 0)

        self.monkeypatch.setattr(shutil, "disk_usage", disk_usage)
        self.monkeypatch.setattr(os, "statvfs", statvfs)
        self.monkeypatch.setattr(
            speed,
            "measure",
            lambda folder, **kwargs: getattr(self._disk_of(folder), "rate", 1),
        )

    def _mount(self) -> None:
        rows = ["21 20 0:31 /host/disks {base}/disks rw - ext4 /dev/sys rw"]
        rows += [
            f"{30 + n} 21 0:{40 + n} /host/{name} {{base}}/disks/{name} rw - ext4 /dev/{name} rw"
            for n, name in enumerate(self.disks)
        ]
        container_mounts(self.monkeypatch, self.tmp, *rows)
        # No disk is offered from a system folder, and Linux keeps a test's folders in /tmp.
        self.monkeypatch.setattr(mounts, "_SYSTEM", ())
        # Leave to delete is given disk by disk, as it is mounted.
        roots = ":".join(str(d.path) for d in self.disks.values())
        self.monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", roots)

    def _outside(self, fake_http, fake_response) -> None:
        self.top = Path(os.path.realpath(self.top))
        config = (
            b"MainDir=/srv/nzbget\nDestDir=${MainDir}/completed\nControlUsername=nzbget\n"
            b"ControlPassword=pw\n"
        )
        self.nzbget = StandInNzbget(fake_http, fake_response, config)
        self.monkeypatch.setattr(nzbget_setup, "time", _Clock())
        self.monkeypatch.setattr(nzbget_setup, "_unsettled", None)
        self.plex = Plex().install(self.monkeypatch)
        from mediaman.platform.http.client import _core

        plex = _core._dispatch

        def dispatch(caller, method, url, **kwargs):
            if url.startswith(NZBGET):
                return fake_http.request(method, url, **kwargs)
            return plex(caller, method, url, **kwargs)

        self.monkeypatch.setattr(_core, "_dispatch", dispatch)
        self.monkeypatch.setattr(mail, "send", self._letter)

    def _letter(self, conn, key, what, name, *, once, **kwargs) -> None:
        if (what, once) not in self._sent:
            self._sent.add((what, once))
            self.letters.append((what, name))

    def _engine(self) -> None:
        conn = self.conn
        self.conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url) VALUES ('nzbget', 'NZBGet', ?)",
            (NZBGET,),
        )
        conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('one', 'https://indexer.example.invalid', 'x', ?)",
            (START.isoformat(),),
        )
        conn.commit()
        self.downloads = Downloads(self)
        self.indexer = Indexer(self)
        clock = lambda: self.now  # noqa: E731
        status = IndexerStatusService(InMemoryStatusStore(), clock=clock)
        slots = {1: IndexerSlot(id=1, name="Indexer", client=self.indexer)}
        self.scanner = PlexScanner(
            lambda: conn, self._plex_for_scans, clock=lambda: self.now.timestamp()
        )
        importer = Importer(
            lambda: conn,
            request_scan=self.scanner.request,
            clock=lambda: self.now.isoformat(),
            read=lambda _path: 6000.0,
            playing=lambda c: playing_now(c, lambda: plex_sessions(c, KEY)),
            trash_stays=self.scanner.trash_stays,
        )

        def hand_over(job, local):
            future: Future = Future()
            future.set_result(importer.import_job(job, local))
            return future

        self.importer = importer
        self.watcher = Watcher(
            lambda: conn,
            lambda: self.downloads,
            PathMapper([]),
            hand_over,
            clock=lambda: self.now.timestamp(),
        )
        grabber = grabber_for(
            self.downloads,
            slots,
            status,
            client_id=1,
            pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _s: None),
            clock=clock,
            connect=lambda: conn,
        )
        self.runner = SearchRunner(
            list(slots.values()), status, grabber, clock=clock, connect=lambda: conn,
            per_indexer_s=1.0, deadline_s=2.0,
        )  # fmt: skip
        self.runner.start()
        parts = RuntimeParts(
            connect=database.get_db,
            runner=self.runner,
            grabber=grabber,
            watcher=self.watcher,
            client_for=lambda: self.downloads,
            mapper=PathMapper([]),
            slots=slots,
        )
        self.monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=clock)])

    def _plex_for_scans(self, conn):
        from mediaman.domain.library.metadata.build import build_plex_from_db

        return build_plex_from_db(conn, KEY)

    def client(self):
        return self._plex_for_scans(self.conn)

    def close(self) -> None:
        tick.stop()
        self.runner.stop()

    # --- The disks ---

    def mount(self, name: str, size: int, rate: int) -> Disk:
        """A disk is plugged into the server; mediaman knows nothing of it yet."""
        disk = self.disks[name] = Disk(self.top, name, size, rate)
        disk.path.mkdir()
        self._mount()
        return disk

    def as_it_was(self, films: str, tv: str) -> None:
        """mediaman as it stands after the update: each library in one folder, on the disk named."""
        profiles = {}
        for kind in ("movie", "tv"):
            cursor = self.conn.execute(
                "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
                " max_quality, min_mb_per_min, max_mb_per_min)"
                " VALUES (?, ?, 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p', 0, 100000)",
                (f"Any {kind}", kind),
            )
            profiles[kind] = cursor.lastrowid
        self.conn.commit()
        for kind, name in (("movie", films), ("tv", tv)):
            library, folder_name = self.LIBRARIES[kind]
            folder = self.disks[name].path / folder_name
            folder.mkdir()
            root = store.add_root_folder(self.conn, kind, str(folder), self.now.isoformat())
            config_store.set_library_settings(
                self.conn, library, kind=kind, profile_id=profiles[kind], root_folder_id=root
            )
            mark_root(str(folder))
            category = f"mm-{'movies' if kind == 'movie' else 'tv'}"
            number = library
            self.nzbget.file += (
                f"Category{number}.Name={category}\n"
                f"Category{number}.DestDir={folder}/.mediaman-incoming/{category}\n"
            ).encode()
            self.plex.add_section(library, "movie" if kind == "movie" else "show", [folder])
        self.nzbget.restart()
        places.ensure_disks(self.conn)
        presence.note_seen(self.conn, mark_root)
        self.run(2)

    def share(self, name: str) -> None:
        adding.share(self.conn, self.disk_id(name))
        self.until_set_up(name)

    def add(self, name: str) -> None:
        adding.begin(self.conn, str(self.disks[name].path), name)
        self.until_set_up(name)

    def until_set_up(self, name: str, minutes: int = 6) -> None:
        for _ in range(minutes):
            self.minute()
        row = self.row(name)
        assert row["state"] == "in_use" and row["shared"], (row["state"], row["setup"])

    def row(self, name: str):
        return self.conn.execute(
            "SELECT * FROM engine_disks WHERE path = ?", (str(self.disks[name].path),)
        ).fetchone()

    def disk_id(self, name: str) -> int:
        return self.row(name)["id"]

    def unplug(self, name: str) -> None:
        self.disks[name].path.rename(self.disks[name].shelf)

    def plug(self, name: str) -> None:
        self.disks[name].shelf.rename(self.disks[name].path)

    def fill(self, name: str, leaving: float = 0) -> None:
        """Other files take all of the disk but *leaving* "GB" beyond what it keeps free."""
        disk = self.disks[name]
        disk.other = 0
        disk.other = max(disk.size - disk.used() // UNIT - KEEP_FREE - leaving, 0)

    def unplug_at_first_block(self, name: str) -> None:
        """The disk is pulled out as the next move's first bytes reach it."""
        real = moves.copy_whole
        pulled: list[bool] = []

        def copy_whole(src, dest, *, progress, stop):
            def pull(done, total):
                if not pulled:
                    pulled.append(True)
                    self.unplug(name)
                progress(done, total)

            return real(src, dest, progress=pull, stop=stop)

        self.monkeypatch.setattr(moves, "copy_whole", copy_whole)

    def stop_the_move_after(self, step: str) -> None:
        """mediaman stops, once, as soon as the mover's *step* is over."""
        real = getattr(moves, step)
        self.stopped = False

        def stopping(*args, **kwargs):
            result = real(*args, **kwargs)
            if not self.stopped and result is not False:
                self.stopped = True
                raise KeyError("mediaman stopped")
            return result

        self.monkeypatch.setattr(moves, step, stopping)

    def alias_for_plex(self, name: str) -> Path:
        """Plex sees the disk only as another folder: the one returned."""
        theirs = self.tmp.resolve() / "plex-sees" / name
        theirs.parent.mkdir(exist_ok=True)
        mine = self.disks[name].path
        theirs.symlink_to(mine)
        self.plex.hidden.add(str(mine))
        return theirs

    def item_of(self, name: str):
        """Plex's item of the film."""
        return next(i for i in self.plex.items.values() if any(name in m.file for m in i.media))

    def move_title_by_hand(self, name: str, disk: str) -> None:
        """``mediaman-move-title``, run while mediaman goes on."""
        waits = SimpleNamespace(sleep=lambda _seconds: self.minute())
        self.monkeypatch.setattr(move_title, "time", waits)
        self.monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(self.tmp))
        self.monkeypatch.setattr(sys, "argv", ["mediaman-move-title", name, "--to", disk])
        move_title.move_title_cli()

    def break_delete_folder(self, name: str) -> None:
        """Opening the disk's folder to delete in it fails as a failing disk does."""
        real, broken = os.open, str(self.disks[name].path)

        def opened(path, flags, *args, **kwargs):
            if path == broken:
                raise OSError(errno.EIO, "Input/output error", path)
            return real(path, flags, *args, **kwargs)

        self.monkeypatch.setattr(os, "open", opened)

    # --- The titles ---

    def files_of_release(self, release: str) -> list[tuple[str, int]]:
        return self.release_files[release]

    def release(self, name: str, size: int, *, season: int | None = None, episodes: int = 0) -> str:
        """The indexer has the film, or the season as a pack, at *size* "GB"."""
        dotted = name.replace(" ", ".")
        if season is None:
            release = f"{dotted}.2019.1080p.WEB-DL.x264-GRP"
            files = [(f"{release}.mkv", size * UNIT)]
        else:
            release = f"{dotted}.S{season:02}.1080p.WEB-DL.x264-GRP"
            files = [
                (f"{dotted}.S{season:02}E{n:02}.1080p.WEB-DL.x264-GRP.mkv", size * UNIT // episodes)
                for n in range(1, episodes + 1)
            ]
        self.release_files[release] = files
        self.downloads.sizes[release] = size * UNIT
        self.indexer.posts[release] = size * UNIT
        return release

    def film(self, name: str, disk: str, size: int = 10) -> int:
        """A film that is in the library already, with its file on *disk*; its movie id."""
        self._tmdb += 1
        root = self.root(disk, "movie")
        file = Path(root.path) / name / f"{name}.mkv"
        file.parent.mkdir()
        with open(file, "wb") as handle:
            handle.write(name.encode())
            handle.truncate(size * UNIT)
        movie = self._movie(name, root.id)
        store.add_movie_file(
            self.conn,
            movie,
            file.name,
            self.now.isoformat(),
            size_bytes=size * UNIT,
            quality_name="WEBDL-1080p",
            root_folder_id=root.id,
            folder=name,
        )
        self.release(name, size)
        self.listed("movie")
        return movie

    def show(
        self, name: str, disk: str, episodes: int = 2, size: int = 10, *, season: int = 1
    ) -> int:
        """A season of a show in the library, on *disk*, its first if not told; its series id."""
        root = self.root(disk, "tv")
        known = self.conn.execute(
            "SELECT id FROM engine_series WHERE title = ?", (name,)
        ).fetchone()
        if known is None:
            self._tmdb += 1
        series = known["id"] if known else self._series(name, root.id)
        if season != 1:
            store.add_season(self.conn, series, season)
        files = []
        for number in range(1, episodes + 1):
            folder = Path(root.path) / name / f"Season {season}"
            file = folder / f"{name} S{season:02}E{number:02}.mkv"
            file.parent.mkdir(parents=True, exist_ok=True)
            with open(file, "wb") as handle:
                handle.write(f"{name} {season} {number}".encode())
                handle.truncate(size * UNIT // episodes)
            episode = self._episode(series, number, season)
            store.add_episode_file(
                self.conn,
                episode,
                f"Season {season}/{file.name}",
                self.now.isoformat(),
                size_bytes=size * UNIT // episodes,
                quality_name="WEBDL-1080p",
                root_folder_id=root.id,
                folder=name,
            )
            files.append(file)
        self.release(name, size, season=season, episodes=episodes)
        self.listed("show")
        return series

    def untouched_for(self, days: float, name: str, season: int | None = None) -> None:
        """The film, or the show's *season*, came *days* ago and nobody has watched it since."""
        at = (self.now - timedelta(days=days)).isoformat()
        folder = f"%/{name}/%" if season is None else f"%/{name}/Season {season}/%"
        for table, kind in (("engine_movie_files", "movie"), ("engine_episode_files", "episode")):
            self.conn.execute(
                f"UPDATE {table} SET added_at = ? WHERE id IN"
                " (SELECT file_id FROM engine_file_places WHERE kind = ? AND path LIKE ?)",
                (at, kind, folder),
            )
        self.conn.commit()
        self.sync()

    def _movie(self, name: str, root: int | None) -> int:
        self.plex.guids[name] = self._tmdb
        movie = store.add_movie(
            self.conn,
            tmdb_id=self._tmdb,
            title=name,
            year=2019,
            now=self.now.isoformat(),
            plex_library_id="1",
            root_folder_id=root,
            path=name,
            profile_id=self._profile("1"),
            monitored=1,
        )
        self.conn.execute("UPDATE engine_movies SET runtime_minutes = 100 WHERE id = ?", (movie,))
        self.conn.commit()
        return movie

    def _series(self, name: str, root: int | None) -> int:
        self.plex.guids[name] = self._tmdb
        series = store.add_series(
            self.conn,
            tmdb_id=self._tmdb,
            title=name,
            now=self.now.isoformat(),
            plex_library_id="2",
            root_folder_id=root,
            path=name,
            profile_id=self._profile("2"),
        )
        store.add_season(self.conn, series, 1)
        return series

    def _episode(self, series: int, number: int, season: int) -> int:
        aired = (START - timedelta(days=400)).isoformat()
        return store.add_episode(self.conn, series, season, number, air_date_utc=aired)

    def _profile(self, library: str) -> int:
        return config_store.get_library_settings(self.conn, library)["profile_id"]

    def listed(self, kind: str) -> None:
        """Plex finds what is new in the library, and mediaman syncs."""
        self.plex.scan("1" if kind == "movie" else "2")
        self.sync()

    def ask_for_film(self, name: str, size: int = 10) -> Unit:
        """Somebody asks for a film mediaman does not have."""
        self._tmdb += 1
        root = config_store.get_library_settings(self.conn, "1")["root_folder_id"]
        movie = self._movie(name, root)
        self.release(name, size)
        unit = Unit("movie", movie)
        self.press(unit)
        return unit

    def look_for_film(self, name: str, *, user: str | None = None, size: int = 10) -> Unit:
        """mediaman looks by itself for a film it does not have; with a *user*, one they asked for
        when no copy of it was to be had."""
        root = config_store.get_library_settings(self.conn, "1")["root_folder_id"]
        self._tmdb += 1
        unit = Unit("movie", self._movie(name, root))
        if user is not None:
            create_user(self.conn, user, "pw", enforce_policy=False)
            requested.record(self.conn, user, "movie", self._tmdb, self.now)
            self.press(unit)
            self.run(1)
        self.release(name, size)
        search_state.enqueue(self.conn, unit, "backlog", self.now.isoformat())
        self._searches()
        return unit

    def take_another_copy(self, name: str, size: int = 10) -> None:
        """An admin picks another copy of a film that is there, from the list of those on offer."""
        first = self.release(name, size)
        other = first.replace("-GRP", "-NEW")
        self.release_files[other] = [(f"{other}.mkv", size * UNIT)]
        self.downloads.sizes[other] = self.indexer.posts[other] = size * UNIT
        engine = current.engine()
        tmdb = self.conn.execute(
            "SELECT tmdb_id FROM engine_movies WHERE title = ?", (name,)
        ).fetchone()[0]
        key = TitleKey("movie", tmdb)
        found = next(r for r in engine.offers(key).releases if r.name == other)
        engine.choose(key, found.id)

    def press(self, unit: Unit) -> None:
        search_state.enqueue(self.conn, unit, "press", self.now.isoformat())
        self._searches()

    def root(self, disk: str, kind: str) -> places.Root:
        found = places.disk(self.conn, self.disk_id(disk))
        return next(r for r in found.roots if r.kind == kind)

    def media_id(self, name: str) -> str:
        row = self.conn.execute(
            "SELECT id FROM media_items WHERE file_path LIKE ? ORDER BY id", (f"%/{name}%",)
        ).fetchone()
        return row["id"]

    def keep(self, name: str) -> None:
        item = self.media_id(name)
        insert_scheduled_action(
            self.conn, media_item_id=item, action="protected_forever", token=item
        )
        self.conn.commit()

    def get_again(self, kind: str, title_id: int, name: str, season: int | None = None,
                  episodes: tuple[int, ...] = ()):  # fmt: skip
        table = "engine_movies" if kind == "movie" else "engine_series"
        tmdb = self.conn.execute(
            f"SELECT tmdb_id FROM {table} WHERE id = ?", (title_id,)
        ).fetchone()[0]
        engine = current.engine()
        result = asks.get_again(
            self.conn,
            engine,
            engine.title_for(kind, tmdb_id=tmdb),
            name=name,
            season=season,
            episodes=episodes,
            played=lambda: (),
            user="viewer",
            secret_key=KEY,
            client_ip=None,
        )
        self._searches()
        return result

    def files(self, name: str) -> list[str]:
        """Where there are video files of the title, as "disk/path", unplugged disks too."""
        found = []
        for disk in self.disks.values():
            for top in (disk.path, disk.shelf):
                for folder, inside, names in os.walk(top):
                    inside[:] = [d for d in inside if d != ".mediaman-incoming"]
                    found += [
                        f"{disk.name}/{os.path.relpath(os.path.join(folder, f), top)}"
                        for f in names
                        if f.endswith(".mkv")
                        and (name in os.path.join(folder, f) or name.replace(" ", ".") in f)
                    ]
        return sorted(found)

    def disks_with(self, name: str) -> list[str]:
        return sorted({f.split("/", 1)[0] for f in self.files(name)})

    def plays(self, name: str) -> bool:
        """Whether Plex has the title and sends a file of it."""
        items = [
            i
            for i in self.plex.items.values()
            if any(name in m.file or name.replace(" ", ".") in m.file for m in i.media)
        ]
        return bool(items) and all(any(os.path.isfile(m.file) for m in i.media) for i in items)

    def ask_again(self, name: str) -> None:
        """A viewer asks for a film that left the library."""
        tmdb = self.conn.execute(
            "SELECT tmdb_id FROM engine_movies WHERE title = ?", (name,)
        ).fetchone()[0]
        media_requests.add_title(
            self.conn, kind="movie", tmdb_id=tmdb, seasons=None, user="viewer", via="web",
            title=name, secret_key=KEY, limited=False,
        )  # fmt: skip
        self._searches()

    def unplayable(self, movie: int) -> bool:
        """Whether the film's page says it can't be played right now."""
        tmdb = self.conn.execute(
            "SELECT tmdb_id FROM engine_movies WHERE id = ?", (movie,)
        ).fetchone()[0]
        return bool(asks.away(self.conn, TitleKey("movie", tmdb)))

    def in_library(self, name: str) -> bool:
        found = self.conn.execute(
            "SELECT 1 FROM media_items WHERE file_path LIKE ?", (f"%/{name}/%",)
        )
        return found.fetchone() is not None

    def evicted(self, movie: int) -> bool:
        row = self.conn.execute("SELECT evicted_at FROM engine_movies WHERE id = ?", (movie,))
        return row.fetchone()[0] is not None

    # --- Time ---

    def _searches(self) -> None:
        while self.runner.run_next() is not None:
            pass

    def sync(self) -> None:
        run_library_sync(self.conn, KEY)

    def minute(self) -> None:
        """One minute of everything mediaman does by itself."""
        self.now += timedelta(minutes=1)
        conn = self.conn
        presence.note_seen(conn, mark_root)
        tick.run(conn, KEY)
        if tick._mover is not None:
            tick._mover.join(20)
            assert not tick._mover.is_alive(), "a move did not end its turn"
        wishes.search_again(conn, self.now, self.runner.take_chosen)
        ticker.queue_due(conn, self.now)
        ticker.search_tick(conn, self.runner, self.now)
        self._searches()
        self.watcher.poll()
        self.scanner.send_due()
        self.sync()
        gone.let_go_lost(conn)
        eviction.run_eviction(conn, KEY)

    def run(self, minutes: int) -> None:
        for _ in range(minutes):
            self.minute()

    def arrive(self, minutes: int = 4) -> int:
        """What is being downloaded arrives, and is filed; how many came."""
        came = self.downloads.finish()
        self.run(minutes)
        return came

    def days(self, count: int) -> None:
        """Let days go by: a few minutes at a time, a few times a day, downloads arriving."""
        for _ in range(count * 4):
            self.now += timedelta(hours=6)
            self.downloads.finish()
            self.run(4)

    def wait_out(self, name: str, seconds: int) -> None:
        """The disk has been missing for *seconds* of counted time (all but the last minutes of
        which are not lived through)."""
        self.run(2)
        self.conn.execute(
            "UPDATE engine_disks SET away_seconds = ? WHERE id = ?",
            (max(seconds - 120, 0), self.disk_id(name)),
        )
        self.conn.commit()
        self.run(4)

    def coming_back(self, name: str) -> None:
        absence.answer(self.conn, self.disk_id(name), "coming")

    def limit(self, gb: int) -> None:
        """No more than *gb* "GB" may be evicted from each disk in a day."""
        self.conn.execute("UPDATE settings SET value = ? WHERE key = 'daily_limit_gb'", (str(gb),))
        self.conn.commit()

    def row_of(self, name: str, *, admin: bool) -> dict:
        """What the Downloads page shows an admin, or a viewer, of the title."""
        titles.forget_built()
        built = titles.built(self.conn, KEY)
        rows = titles.items(self.conn, built, "viewer", admin=admin)
        return next(dict(r) for r in rows if name in r["title"])

    # --- Nothing stands still ---

    def grabs(self) -> list[tuple[str, str]]:
        rows = self.conn.execute("SELECT release_title, state FROM engine_grabs ORDER BY id")
        return [(r["release_title"], r["state"]) for r in rows]

    def headed_for(self) -> list[str]:
        """The disk each download is on its way to."""
        rows = self.conn.execute(
            "SELECT d.name FROM engine_grabs g JOIN engine_grab_places p ON p.grab_id = g.id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id"
            " JOIN engine_disks d ON d.id = r.disk_id"
        )
        return sorted(r["name"] for r in rows)

    def moves(self) -> list:
        return self.conn.execute("SELECT * FROM engine_moves ORDER BY id").fetchall()

    def assert_settled(self) -> None:
        """Nothing waits for good, no title has two copies, and mediaman, the disks and Plex
        agree on where each title is."""
        conn = self.conn
        going = [
            (m["kind"], m["title_id"], m["state"], m["error"])
            for m in self.moves()
            if m["state"] in ("queued", "copying", "copied", "switched")
        ]
        assert not going, f"moves that stand still: {going}"
        under_way = [g for g in self.grabs() if g[1] not in _DONE_GRAB]
        assert not under_way, f"downloads that stand still: {under_way}"
        parted = [dict(r) for r in conn.execute("SELECT * FROM engine_parted_files")]
        for row in conn.execute("SELECT * FROM engine_disks").fetchall():
            steps = json.loads(row["setup"]) if row["setup"] else {}
            assert all(s["state"] == "done" for s in steps.values()), (row["name"], steps)
            assert row["state"] not in ("adding", "emptying"), (row["name"], row["state"])
        recorded = {}
        for table, kind in (("engine_movies", "movie"), ("engine_episodes", "episode")):
            for r in conn.execute(
                f"SELECT t.id, p.path FROM {table} t JOIN engine_file_places p"  # nosec B608
                " ON p.kind = ? AND p.file_id = t.file_id",
                (kind,),
            ):
                recorded[r["path"]] = (kind, r["id"])
        missing = sorted(path for path in recorded if not os.path.isfile(path))
        assert not missing, f"mediaman names files that are not there: {missing}"
        videos = sorted(
            str(disk.path / Path(folder).relative_to(disk.path) / name)
            for disk in self.disks.values()
            for folder, _, names in os.walk(disk.path)
            for name in names
            if name.endswith(".mkv") and ".mediaman-incoming" not in folder
        )
        unknown = sorted(set(videos) - set(recorded))
        assert not unknown, f"copies nobody has on record: {unknown} (parted: {parted})"
        listed = {m.file for i in self.plex.items.values() for m in i.media if not m.deleted}
        assert listed == set(recorded), (
            f"Plex lists and mediaman does not: {sorted(listed - set(recorded))};"
            f" mediaman has and Plex does not: {sorted(set(recorded) - listed)}"
        )
        doubled = [i.title for i in self.plex.items.values() if len(i.media) > 1]
        assert not doubled, f"titles with two copies in Plex: {doubled}"
        shown = {
            r["file_path"]
            for r in conn.execute("SELECT file_path FROM media_items WHERE media_type = 'movie'")
        }
        films = {path for path, (kind, _) in recorded.items() if kind == "movie"}
        assert shown == films, f"the library shows {sorted(shown)}, mediaman has {sorted(films)}"
        held = [
            (kind, title_id)
            for kind, title_id in recorded.values()
            if kind == "movie" and claims.held(conn, "movie", title_id, None)
        ]
        assert not held, f"titles still held: {held}"
