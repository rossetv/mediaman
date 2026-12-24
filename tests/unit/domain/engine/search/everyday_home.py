"""A made-up home for the everyday jobs: the engine's own searches, feed, grabber and failure
handling over a real database, with stand-ins only for the indexers and the download client."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner
from tests.helpers.grabbers import grabber_for

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=400)


class Post(NamedTuple):
    name: str
    #: Posted this long before the jobs begin; a negative age is a post still to come.
    age: timedelta
    gb: float


def post(name: str, *, hours: float = 3, gb: float = 1.5) -> Post:
    return Post(name, timedelta(hours=hours), gb)


class Indexer:
    """Answers every search and feed read with what it has posted by now."""

    def __init__(self, home: Home, posts: tuple[Post, ...]) -> None:
        self.home = home
        self.posts = list(posts)
        self.id = 0
        self.error: Exception | None = None
        #: What a fetch of one of its NZBs fails with.
        self.nzb_error: Exception | None = None
        self.hang: threading.Event | None = None
        self.searched = 0

    def _posted(self) -> list[NewznabItem]:
        if self.hang is not None:
            self.hang.wait(10)
        if self.error is not None:
            raise self.error
        return [
            NewznabItem(
                title=p.name,
                guid=f"{self.id}-{p.name}-{p.age.total_seconds():.0f}",
                link="https://dl.example.invalid/get",
                size=int(p.gb * 1024**3),
                pubdate=NOW - p.age,
                indexer_id=self.id,
                categories=(),
                grabs=None,
                tvdbid=None,
                imdbid=None,
                tmdbid=None,
                tvmazeid=None,
            )
            for p in sorted(self.posts, key=lambda p: p.age)
            if NOW - p.age <= self.home.now
        ]

    def search(self, *_args: Any, **_kwargs: Any) -> list[NewznabItem]:
        self.searched += 1
        return self._posted()

    def rss(self, categories=None, *, limit=100, offset=0) -> list[NewznabItem]:
        return self._posted()[offset : offset + limit]

    def fetch_nzb(self, url: str) -> bytes:
        if self.nzb_error is not None:
            raise self.nzb_error
        return b"<nzb>example</nzb>"


class Client:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.down = False

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        if self.down:
            raise DownloadClientError("no answer")
        self.sent.append(name)
        return str(len(self.sent))

    def queue(self) -> list:
        return []

    def history(self) -> list:
        return []


class Home:
    def __init__(self, conn, monkeypatch, disk: Path) -> None:
        self.conn = conn
        #: Upgrades are sent only to a disk known to have room.
        monkeypatch.setattr(unwritten, "free_on", lambda _folder: 500 * 1024**3)
        monkeypatch.setattr(unwritten, "_usage", lambda _path: (10**15, 500 * 1024**3))
        self.now = NOW
        self.client = Client()
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=self.clock)
        self.indexers: list[Indexer] = []
        self.slots: dict[int, IndexerSlot] = {}
        self._titles = 0
        self._parts: tuple[SearchRunner, RssLoop, Grabber] | None = None
        conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url)"
            " VALUES ('nzbget', 'client', 'http://nzbget.example.invalid')"
        )
        for kind in ("tv", "movie"):
            (disk / kind).mkdir()
            (disk / kind / "here").touch()
        self._roots = {
            kind: store.add_root_folder(conn, kind, str(disk / kind), NOW.isoformat())
            for kind in ("tv", "movie")
        }
        conn.commit()

    def clock(self) -> datetime:
        return self.now

    def close(self) -> None:
        if self._parts is not None:
            self._parts[0].stop()

    # --- What the home holds ---

    def profile(self, kind: str, cutoff: str = "WEBDL-1080p", **columns: Any) -> int:
        top = "Bluray-2160p" if "2160" in cutoff else "Bluray-1080p"
        values = {
            "name": f"Profile {self._next()}",
            "kind": kind,
            "min_quality": "HDTV-720p",
            "cutoff_quality": cutoff,
            "max_quality": top,
            **columns,
        }
        marks = ", ".join("?" for _ in values)
        sql = f"INSERT INTO engine_quality_profiles ({', '.join(values)}) VALUES ({marks})"
        found = int(self.conn.execute(sql, tuple(values.values())).lastrowid)
        self.conn.commit()
        return found

    def _next(self) -> int:
        self._titles += 1
        return self._titles

    def show(
        self,
        title: str = "Example Show",
        episodes: tuple[tuple[int, int], ...] = ((1, 1),),
        *,
        aired: datetime = LONG_AGO,
        have: dict[int, str] | None = None,
        episode: dict[str, Any] | None = None,
        **fields: Any,
    ) -> int:
        """A show and its episodes; *have* maps an episode's number to its file's release name."""
        fields.setdefault("profile_id", self.profile("tv"))
        number_ = self._next()
        series = store.add_series(
            self.conn,
            tmdb_id=900 + number_,
            title=title,
            now=NOW.isoformat(),
            root_folder_id=self._roots["tv"],
            path=f"{title} {number_}",
            **fields,
        )
        for season, number in episodes:
            values = {"air_date_utc": aired.isoformat(), **(episode or {})}
            found = store.add_episode(self.conn, series, season, number, **values)
            if release := (have or {}).get(number):
                store.add_episode_file(
                    self.conn,
                    found,
                    f"Season {season}/{release}.mkv",
                    NOW.isoformat(),
                    **_file(release),
                )
        return series

    def film(
        self,
        title: str = "Example Film",
        year: int = 2019,
        *,
        have: str | None = None,
        **fields: Any,
    ) -> Unit:
        fields.setdefault("profile_id", self.profile("movie"))
        number = self._next()
        film = store.add_movie(
            self.conn,
            tmdb_id=900 + number,
            title=title,
            now=NOW.isoformat(),
            year=year,
            root_folder_id=self._roots["movie"],
            path=f"{title} {number}",
            **fields,
        )
        if have:
            store.add_movie_file(self.conn, film, f"{have}.mkv", NOW.isoformat(), **_file(have))
        return Unit("movie", film)

    def indexer(self, *posts: Post, **slot: Any) -> Indexer:
        found = Indexer(self, posts)
        found.id = int(
            self.conn.execute(
                "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                " VALUES (?, ?, 'x', ?)",
                (
                    f"indexer-{len(self.indexers)}",
                    f"https://{len(self.indexers)}.example.invalid",
                    NOW.isoformat(),
                ),
            ).lastrowid
        )
        self.conn.commit()
        self.indexers.append(found)
        self.slots[found.id] = IndexerSlot(
            id=found.id, name=f"Indexer {len(self.indexers)}", client=found, **slot
        )
        return found

    # --- The engine ---

    @property
    def parts(self) -> tuple[SearchRunner, RssLoop, Grabber]:
        if self._parts is None:
            pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
            grabber = grabber_for(
                self.client,
                self.slots,
                self.status,
                pacer=pacer,
                clock=self.clock,
                connect=lambda: self.conn,
            )
            runner = SearchRunner(
                list(self.slots.values()),
                self.status,
                grabber,
                clock=self.clock,
                connect=lambda: self.conn,
                per_indexer_s=1.0,
                deadline_s=2.0,
            )
            feed = RssLoop(
                self.slots, self.status, grabber, connect=lambda: self.conn, clock=self.clock
            )
            runner.start()
            self._parts = runner, feed, grabber
        return self._parts

    def press(self, unit: Unit) -> None:
        job = search_state.enqueue(self.conn, unit, "press", self.now.isoformat())
        self.parts[0].run_job(job)
        self.run_waiting()

    def poll(self) -> None:
        self.parts[1].poll()
        self.run_waiting()

    def run_waiting(self) -> None:
        while self.parts[0].run_next() is not None:
            pass

    def search_due(self) -> int:
        """Queue and run what the planner says is due now; how many searches that was."""
        due = planner.due_searches(self.conn, self.now)
        for one in due:
            search_state.enqueue(self.conn, one.unit, one.reason, self.now.isoformat())
        self.run_waiting()
        return len(due)

    def pass_time(self, span: timedelta, step: timedelta = timedelta(hours=1)) -> int:
        """Let *span* go by, searching as the planner says; how many searches were made."""
        end, made = self.now + span, 0
        while self.now < end:
            made += self.search_due()
            self.now += step
        return made

    def arrive(self, most: int = 1) -> int:
        """The oldest downloads under way, *most* at once, come and are filed, and then the
        waiting searches run; how many came."""
        grabs = self.conn.execute(
            "SELECT id, release_title FROM engine_grabs"
            " WHERE state IN ('sending', 'queued', 'downloading') ORDER BY id LIMIT ?",
            (most,),
        ).fetchall()
        for grab in grabs:
            self.now += timedelta(minutes=1)
            now, name = self.now.isoformat(), grab["release_title"]
            for step in ("downloading", "completed", "importing"):
                state.set_grab_state(self.conn, grab["id"], step, now)
            for (episode,) in self.conn.execute(
                "SELECT episode_id FROM engine_grab_items WHERE grab_id = ?", (grab["id"],)
            ).fetchall():
                path = f"{name} {episode}.mkv"
                store.add_episode_file(self.conn, episode, path, now, **_file(name))
            state.set_grab_state(self.conn, grab["id"], "imported", now)
        self.conn.commit()
        self.run_waiting()
        return len(grabs)

    def fail(self, reason: str = "the download failed") -> None:
        """The download sent last comes to nothing, as the watcher or the importer reports it."""
        grab = self.conn.execute(
            "SELECT id FROM engine_grabs WHERE release_title = ? ORDER BY id DESC",
            (self.client.sent[-1],),
        ).fetchone()["id"]
        state.set_grab_state(self.conn, grab, "downloading", self.now.isoformat())
        failures.release_failed(
            self.conn,
            grab,
            reason,
            now=self.now.isoformat(),
            next_release=lambda unit: self.parts[0].retry_next(unit, asked=False),
        )
        self.run_waiting()


def _file(release: str) -> dict[str, Any]:
    """The columns a file imported from *release* is stored with."""
    resolution = next(r for r in ("2160p", "1080p", "720p") if r in release)
    source = "HDTV" if "HDTV" in release else "Bluray" if "BluRay" in release else "WEBDL"
    return {
        "release_title": release,
        "release_group": release.rsplit("-", 1)[-1],
        "quality_name": f"{source}-{resolution}",
        "quality_known": 1,
        "size_bytes": 2 * 1024**3,
    }
