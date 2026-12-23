"""One reading of every source, turned into rates and shares, and the last minute of them.

A rate needs two readings: the CPU of mediaman and of each container is worked out from the
one before. One sampler serves the whole process; a reading younger than *max_age* is handed
out again, so any number of open tabs cost one reading every two seconds.

The sources are read at once, and a reading takes no longer than ``BUDGET``: a source that has
not answered by then is down, and its calls are cut. Whoever asks while a reading is being
taken gets the one before at once. A source that fails, or is too slow, is left alone for a
while, so a dead one cannot slow every reading down.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

import requests

from mediaman.domain.library.activity import cutoff
from mediaman.domain.library.activity.cutoff import Cutoff
from mediaman.domain.library.activity.sources import (
    TIMEOUT,
    ContainerStats,
    DockerProxy,
    DockerUnavailable,
    HostSize,
    NzbgetError,
    PlexActivity,
    PlexResources,
    PlexSession,
    SelfReading,
    own_cores,
    read_nzbget,
    read_self,
)
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexNotConfigured
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, allowed_outbound_hosts
from mediaman.platform.http.retry import failures_expected
from mediaman.shared.settings_reader import ConfigDecryptError, get_string_setting

logger = logging.getLogger(__name__)

LIVE_SECONDS = 60
LIVE_EVERY = 2
# Seconds a reading may take, all sources at once.
BUDGET = 2.2
# How long a source that failed is left alone before it is asked again.
RETRY_AFTER = 10.0
# Sessions of a busy server, and the resource figures, are small; anything bigger is not Plex.
PLEX_MAX_BYTES = 2 * 1024 * 1024
# Containers whose figures are asked for at once.
DOCKER_AT_ONCE = 4
# Seconds the last answer of Plex or NZBGet may stand in for one it then misses; a little over
# the minute between readings while nobody looks.
STANDS = 75.0
# Seconds before the reading's end that Docker stops waiting for its containers.
DOCKER_EARLY = 0.1
# Seconds the server's size, as Docker tells it, is kept before Docker is asked again.
SIZE_EVERY = 300.0


class _TooSlow(Exception):
    pass


def _run_cut[T](cut: Cutoff, deadline: float, fn: Callable[[], T]) -> T:
    """*fn* under *cut*. A call it cuts once the reading's time is up is not logged as a
    failure of its own: the reading tells that source down, once."""
    with failures_expected(lambda: time.monotonic() >= deadline):
        return cut.run(fn)


# What a source may raise when it is down, slow, or answers with something it should not.
# ValueError covers unreadable JSON and XML, defusedxml's refusals among them; RecursionError,
# JSON nested too deep.
_DOWN = (
    _TooSlow,
    PlexError,
    NzbgetError,
    DockerUnavailable,
    SafeHTTPError,
    requests.RequestException,
    ConfigDecryptError,
    ValueError,
    RecursionError,
)

# A point: its time, the line down and up in bytes a second, the host's CPU and memory in
# percent of the server, Plex's memory in percent, and for each app [CPU % of the server,
# memory bytes]. Any figure may be None: not known.
Point = dict[str, object]


@dataclass(slots=True)
class Reading:
    at: float
    point: Point
    sources: dict[str, str]  # plex, nzbget, docker: "ok", "down" or "off"
    sessions: list[PlexSession] = field(default_factory=list)
    # Titles playing on mediaman's own web player and TVs that Plex does not list, each with the
    # library key of its picture, "" where the library has none.
    own: list[tuple[str, str]] = field(default_factory=list)
    cores: int | None = None  # the server's, as Docker tells it
    mem_total: float | None = None  # bytes, as Docker tells it


def _whole(n: float | None) -> float | None:
    return None if n is None else float(round(n))


def _pct(n: float | None) -> float | None:
    return None if n is None else round(n, 2)


def _add(
    apps: dict[str, list[float | None]], app: str, cpu: float | None, mem: float | None
) -> None:
    have = apps.setdefault(app, [None, None])
    if cpu is not None:
        have[0] = (have[0] or 0) + cpu
    if mem is not None:
        have[1] = (have[1] or 0) + mem


def own_playing() -> frozenset[tuple[str, str]]:
    """Each user and Plex rating key of what plays on mediaman's own web player and TVs."""
    # Imported here: the eviction package reads this one's sources, so a top-level import
    # would be a cycle.
    from mediaman.domain.eviction.playing import own_plays

    return frozenset(own_plays())


def _own_titles(
    conn: sqlite3.Connection, plays: frozenset[tuple[str, str]]
) -> list[tuple[str, str]]:
    """One title for each person and name: a show by its name, not each season or episode, so
    one person on two episodes is one. A key no library row has is still somebody watching."""
    names: dict[tuple[str, str], str] = {}  # (user, name) -> the key of its picture
    unknown = 0
    for user, key in sorted(plays):
        row = conn.execute(
            "SELECT COALESCE(show_title, title) AS name, COALESCE(show_rating_key, id) AS art"
            " FROM media_items WHERE id = ?"
            " OR EXISTS (SELECT 1 FROM json_each(media_items.episode_keys) e"
            " WHERE CAST(json_extract(e.value, '$.key') AS TEXT) = ?) LIMIT 1",
            (key, key),
        ).fetchone()
        if row is not None and row["name"]:
            names[user, str(row["name"])] = str(row["art"])
        else:
            unknown += 1
    titled = sorted((name, art) for (_, name), art in names.items())
    return titled + [("A title", "")] * unknown


def _read_plex(
    url: str, token: str, hosts: frozenset[str], session: requests.Session
) -> tuple[PlexResources, list[PlexSession]]:
    plex = PlexActivity(
        url,
        token,
        http=SafeHTTPClient(
            session=session,
            default_timeout=TIMEOUT,
            default_max_bytes=PLEX_MAX_BYTES,
            allowed_hosts=hosts,
        ),
    )
    return plex.resources(), plex.sessions()


def _read_docker(
    proxy: DockerProxy, cut: Cutoff, deadline: float, *, ask_info: bool
) -> tuple[list[ContainerStats], HostSize | None]:
    """The figures of every container but mediaman's, read a few at once, and when *ask_info*
    the host's size from /info alongside (None when the proxy refuses it or is late). Raises
    _TooSlow when the containers are not all in by *deadline*."""
    pool = ThreadPoolExecutor(max_workers=DOCKER_AT_ONCE + 1, thread_name_prefix="activity-docker")
    try:
        info = pool.submit(_run_cut, cut, deadline, proxy.info) if ask_info else None
        wanted = [(cid, app) for cid, app in proxy.containers() if app != "mediaman"]
        futures = [
            pool.submit(_run_cut, cut, deadline, lambda c=c, a=a: proxy.stats(c, a))
            for c, a in wanted
        ]
        done, late = wait(futures, timeout=max(0.0, deadline - time.monotonic()))
        if late:
            raise _TooSlow(f"{len(late)} of {len(futures)} containers did not answer in time")
        size = None
        if info is not None:
            wait([info], timeout=max(0.0, deadline - time.monotonic()))
            if info.done() and info.exception() is None:
                size = info.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [f.result() for f in futures], size


def _size_from(info: HostSize | None, stats: list[ContainerStats]) -> HostSize | None:
    """The host's size from /info, each figure it lacks from the containers' own: every one
    sees the host's CPUs, and the one with the most memory allowed the host's memory, unless
    every container is capped."""
    cores = info.cores if info else None
    mem = info.mem if info else None
    if cores is None:
        cores = max((s.cpus for s in stats if s.cpus is not None), default=None)
    if mem is None:
        mem = max((s.limit for s in stats if s.limit is not None), default=None)
    return HostSize(cores, mem) if cores is not None or mem is not None else None


class Sampler:
    def __init__(
        self,
        *,
        read_own: Callable[[], SelfReading] = read_self,
        cores: Callable[[], int] = own_cores,
        budget: float = BUDGET,
        playing: Callable[[], frozenset[tuple[str, str]]] = own_playing,
    ) -> None:
        self._playing = playing
        # The plays, and their titles.
        self._titled: tuple[frozenset[tuple[str, str]], list[tuple[str, str]]] | None = None
        self._lock = threading.Lock()  # held while a reading is taken
        self._state = threading.Lock()  # held only to hand over a reading
        self._read_own = read_own
        self._cores = cores
        self._budget = budget
        self._last: Reading | None = None
        self._own: tuple[float, SelfReading] | None = None
        self._containers: dict[str, ContainerStats] = {}
        self._info: HostSize | None = None  # the last /info answer; None when refused
        self._info_at = float("-inf")  # when /info was last answered or refused
        self._size: tuple[float, HostSize] | None = None  # when it was last known, and it
        self._resting: dict[str, float] = {}  # source -> when it may be asked again
        # By source, its last answer and when it came; and those that have missed one since.
        self._answers: dict[str, tuple[float, object]] = {}
        self._missed: set[str] = set()
        self.live: deque[Point] = deque(maxlen=LIVE_SECONDS // LIVE_EVERY + 2)

    def read(
        self,
        conn: sqlite3.Connection,
        secret_key: str,
        *,
        max_age: float = 1.5,
        now: float | None = None,
    ) -> Reading:
        """The newest reading, taken now unless one younger than *max_age* seconds exists or
        one is being taken; only the very first reading is waited for."""
        at = time.time() if now is None else now
        last = self._last
        if last is not None and 0 <= at - last.at < max_age:
            return last
        if not self._lock.acquire(blocking=last is None):
            return last  # type: ignore[return-value]  # blocking when there is none
        try:
            last = self._last
            if last is not None and 0 <= at - last.at < max_age:
                return last
            reading = self._take(conn, secret_key, at)
            with self._state:
                self._last = reading
                self.live.append(reading.point)
                while self.live and at - float(self.live[0]["at"]) > LIVE_SECONDS + LIVE_EVERY:  # type: ignore[arg-type]
                    self.live.popleft()
            return reading
        finally:
            self._lock.release()

    def ask_again(self, source: str) -> None:
        """Ask *source* at the next reading, and take no reading from before this for it."""
        self._resting.pop(source, None)
        self._answers.pop(source, None)
        self._last = None

    @property
    def mem_total(self) -> float | None:
        """The server's memory in bytes, as last told by Docker; None while it is not known."""
        return self._size[1].mem if self._size else None

    def recent(self) -> list[Point]:
        """The last minute of readings, oldest first."""
        with self._state:
            return list(self.live)

    def _resting_now(self, source: str, at: float) -> bool:
        return at < self._resting.get(source, 0)

    def _failed(self, source: str, at: float, why: BaseException) -> str:
        self._resting[source] = at + RETRY_AFTER
        # Only _TooSlow's own words are logged: another error's may hold an address or a token.
        detail = f" ({why})" if isinstance(why, _TooSlow) and str(why) else ""
        logger.warning(
            "activity.source_down source=%s why=%s%s", source, type(why).__name__, detail
        )
        return "down"

    def _take(self, conn: sqlite3.Connection, secret_key: str, at: float) -> Reading:
        deadline = time.monotonic() + self._budget
        hosts = allowed_outbound_hosts(conn)
        sources: dict[str, str] = {}
        jobs: dict[str, Callable[[], object]] = {}
        cut = Cutoff()

        plex_url = get_string_setting(conn, "plex_url")
        if not plex_url:
            sources["plex"] = "off"
        elif self._resting_now("plex", at):
            sources["plex"] = "down"
        else:
            try:
                token = get_string_setting(conn, "plex_token", secret_key=secret_key)
            except ConfigDecryptError as exc:
                sources["plex"] = self._failed("plex", at, exc)
            else:
                jobs["plex"] = lambda: _read_plex(plex_url, token, hosts, cutoff.session())

        from mediaman.domain.downloads.build import build_nzbget_from_db

        try:
            client = build_nzbget_from_db(
                conn, secret_key, timeout=TIMEOUT, session=cutoff.session()
            )
        except ConfigDecryptError:
            client = None
        if client is None:
            sources["nzbget"] = "off"
        elif self._resting_now("nzbget", at):
            sources["nzbget"] = "down"
        else:
            jobs["nzbget"] = lambda: read_nzbget(client)

        docker_url = get_string_setting(conn, "docker_proxy_url")
        ask_info = not 0 <= at - self._info_at < SIZE_EVERY
        if not docker_url:
            sources["docker"] = "off"
            self._containers = {}
            self._size = None
        elif self._resting_now("docker", at):
            sources["docker"] = "down"
        else:
            # Built in the job: an address it cannot read is that source down, as any failure.
            # It stops a moment before the reading does, so it can say which containers were late.
            jobs["docker"] = lambda: _read_docker(
                DockerProxy(docker_url, allowed_hosts=hosts, session=cutoff.session()),
                cut,
                deadline - DOCKER_EARLY,
                ask_info=ask_info,
            )

        got = self._gather(jobs, cut, deadline, sources, at)
        for source in ("plex", "nzbget"):
            if source in jobs:
                self._second_chance(source, got, sources, at)

        resources: PlexResources | None = None
        sessions: list[PlexSession] = []
        if "plex" in got:
            resources, sessions = got["plex"]  # type: ignore[misc]

        stats: list[ContainerStats] | None = None
        if "docker" in got:
            docker: tuple[list[ContainerStats], HostSize | None] = got["docker"]  # type: ignore[assignment]
            stats = docker[0]
            if ask_info:
                self._info, self._info_at = docker[1], at
            size = _size_from(self._info, stats)
            if size is not None:
                self._size = (at, size)
        server = self._size[1] if self._size and 0 <= at - self._size[0] < SIZE_EVERY else None

        cores = self._cores()
        # A share of mediaman's own machine is one of the server when Docker tells its size.
        # Docker's own shares are already of the server.
        scale = cores / server.cores if server and server.cores else 1.0
        apps: dict[str, list[float | None]] = {}
        own = self._read_own()
        own_cpu = None
        rx = tx = None
        if self._own is not None:
            was_at, was = self._own
            span = at - was_at
            if span > 0:
                own_cpu = max(0.0, (own.cpu_seconds - was.cpu_seconds) / (span * cores) * 100)
                own_cpu *= scale
                if (
                    own.rx is not None
                    and was.rx is not None
                    and own.tx is not None
                    and was.tx is not None
                ):
                    rx = max(0.0, (own.rx - was.rx) / span)
                    tx = max(0.0, (own.tx - was.tx) / span)
        self._own = (at, own)
        _add(apps, "mediaman", own_cpu, own.mem)

        plex_gave_cpu = resources is not None and resources.plex_cpu is not None
        if resources is not None:
            # Plex gives its memory only as a share of the server: it is kept as one.
            _add(apps, "plex", resources.plex_cpu, None)

        if stats is not None:
            seen: dict[str, ContainerStats] = {}
            for one in stats:
                seen[one.cid] = one
                was_stats = self._containers.get(one.cid)
                cpu = None
                if was_stats is not None:
                    system = one.system_total - was_stats.system_total
                    if system > 0:
                        cpu = max(0.0, (one.cpu_total - was_stats.cpu_total) / system * 100)
                # Plex is read from Plex itself while it gives its own CPU.
                if one.app and not (one.app == "plex" and plex_gave_cpu):
                    _add(apps, one.app, cpu, one.mem)
            self._containers = seen
        elif docker_url:
            self._containers = {}

        listed = {s.rating_key for s in sessions}
        playing = frozenset(self._playing())
        # Plex lists some of these itself: they are not shown, or watched, twice.
        unlisted = frozenset(p for p in playing if p[1] not in listed)
        if self._titled is None or self._titled[0] != unlisted:
            self._titled = (unlisted, _own_titles(conn, unlisted))
        own_titles = self._titled[1]
        plex_rate = sum(s.rate for s in sessions) if sources["plex"] == "ok" else None
        # What mediaman sends on to its own viewers is watching, not "posters and searches".
        streamed = tx if unlisted and tx is not None else None
        watched = [v for v in (plex_rate, streamed) if v is not None]
        watching = sum(watched) if watched else None
        mm = None
        if rx is not None:
            # With a viewer on mediaman's own player, Plex listed or not, what went out is
            # the stream: the rest is what mediaman took in beyond it.
            mm = max(0.0, rx - tx) if playing and tx is not None else rx + (tx or 0)
        downloading: float | None = got.get("nzbget")  # type: ignore[assignment]
        parts_down = [v for v in (downloading, rx) if v is not None]
        parts_up = [v for v in (plex_rate, tx) if v is not None]
        point: Point = {
            "at": round(at, 1),
            "down": _whole(sum(parts_down) if parts_down else None),
            "up": _whole(sum(parts_up) if parts_up else None),
            "dl": _whole(downloading),
            "watch": _whole(watching),
            "mm": _whole(mm),
            "cpu": _pct(resources.host_cpu if resources else None),
            "mem_pct": _pct(resources.host_mem if resources else None),
            "plex_mem_pct": _pct(resources.plex_mem if resources else None),
            "apps": {k: [_pct(cpu), _whole(mem)] for k, (cpu, mem) in apps.items()},
        }
        return Reading(
            at=at,
            point=point,
            sources=sources,
            sessions=sessions,
            own=own_titles,
            cores=server.cores if server else None,
            mem_total=server.mem if server else None,
        )

    def _second_chance(
        self, source: str, got: dict[str, object], sources: dict[str, str], at: float
    ) -> None:
        """Pass over one slow answer of *source*: its last stands in, and it is asked again at the
        next reading. Only a second miss in a row says that it is away."""
        if source in got:
            self._answers[source] = (at, got[source])
            self._missed.discard(source)
        elif sources[source] == "down":
            last = self._answers.get(source)
            if source not in self._missed and last and at - last[0] <= STANDS:
                got[source] = last[1]
                sources[source] = "ok"
                del self._resting[source]
            self._missed.add(source)

    def _gather(
        self,
        jobs: dict[str, Callable[[], object]],
        cut: Cutoff,
        deadline: float,
        sources: dict[str, str],
        at: float,
    ) -> dict[str, object]:
        """Run *jobs* at once until *deadline*; what each answered, by source. Each source's
        state goes into *sources*: ok, off, or down when it failed or was not done in time."""
        if not jobs:
            return {}
        pool = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="activity")
        futures: dict[str, Future[object]] = {
            k: pool.submit(_run_cut, cut, deadline, fn) for k, fn in jobs.items()
        }
        try:
            wait(futures.values(), timeout=max(0.0, deadline - time.monotonic()))
        finally:
            # Calls still waiting are cut, so their threads end now rather than when the
            # source is done trickling.
            cut.cut()
            pool.shutdown(wait=False, cancel_futures=True)
        got: dict[str, object] = {}
        for source, future in futures.items():
            if not future.done():
                sources[source] = self._failed(source, at, _TooSlow("no answer in time"))
                continue
            exc = future.exception()
            if exc is None:
                got[source] = future.result()
                sources[source] = "ok"
            elif isinstance(exc, PlexNotConfigured):
                sources[source] = "off"
            elif isinstance(exc, _DOWN):
                sources[source] = self._failed(source, at, exc)
            else:
                raise exc
        return got


SAMPLER = Sampler()
