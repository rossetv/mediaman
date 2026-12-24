"""Taking a release: what is refused before anything goes out, the one write that claims
the episodes, fetching from twins, and handing the NZB to a client that may not answer."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from mediaman.domain.engine import config_store, failures, state
from mediaman.domain.engine.api import (
    EngineUnavailable,
    Evicted,
    GrabRefused,
    RejectionKind,
    ReleaseGone,
)
from mediaman.domain.engine.clients.base import (
    DownloadClientError,
    DownloadJob,
    DownloadNoAnswerError,
    DownloadRefusedError,
    JobStatus,
)
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.types import (
    Candidate,
    Episode,
    Reason,
    Refusal,
    Standing,
    TitleContext,
    Unit,
    Verdict,
)
from mediaman.domain.engine.decide.whose import Show, Whose
from mediaman.domain.engine.grab import grabber as grabber_module
from mediaman.domain.engine.grab.grabber import Grabber, LibraryAway, LibraryShut, WaitingFull
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.indexers.newznab import (
    NewznabIndexerError,
    NewznabItem,
    NewznabNotNzbError,
    NewznabRateLimitedError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from tests.helpers.factories import insert_media_item
from tests.helpers.status_store import InMemoryStatusStore

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
NZB = b"<nzb>example</nzb>"
KEY = "not-a-real-key-4242"
PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)


class _Indexer:
    def __init__(self, *answers: bytes | Exception) -> None:
        self.answers = list(answers)
        self.links: list[str] = []

    def fetch_nzb(self, url: str) -> bytes:
        self.links.append(url)
        answer = self.answers.pop(0) if self.answers else NZB
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Client:
    """A download client whose adds answer in turn: a job id, or an error."""

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers)
        self.adds: list[tuple[bytes, str, str, int, str]] = []
        self.jobs: list[DownloadJob] = []
        self.done: list[DownloadJob] = []
        self.lookup_fails = False

    def add_nzb(
        self, content: bytes, name: str, category: str, priority: int, tracking_id: str
    ) -> str:
        self.adds.append((content, name, category, priority, tracking_id))
        answer = self.answers.pop(0) if self.answers else "77"
        if isinstance(answer, Exception):
            raise answer
        return answer

    def queue(self) -> list[DownloadJob]:
        if self.lookup_fails:
            raise DownloadClientError("connection refused")
        return self.jobs

    def history(self) -> list[DownloadJob]:
        return self.done

    def remove(self, job: DownloadJob) -> None:
        if self.lookup_fails:
            raise DownloadClientError("connection refused")
        self.jobs = [j for j in self.jobs if j.tracking_id != job.tracking_id]
        self.done = [j for j in self.done if j.tracking_id != job.tracking_id]

    def has(self, tracking_id: str, client_id: str = "55", *, finished: bool = False) -> None:
        status = JobStatus.COMPLETED if finished else JobStatus.QUEUED
        job = DownloadJob(client_id, tracking_id, "x", status, "mm-tv", 1, 0, finished)
        (self.done if finished else self.jobs).append(job)


class _Target(NamedTuple):
    client: object
    client_id: int | None = None
    categories: dict[str, str] = {"movie": "mm-movies", "tv": "mm-tv", "anime": "mm-anime"}


class World:
    def __init__(self, conn) -> None:  # type: ignore[no-untyped-def]
        self.conn = conn
        self.indexer_ids = [
            int(
                conn.execute(
                    "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                    " VALUES (?, ?, ?, ?)",
                    (name, f"https://{name}.example.invalid", "x", ISO),
                ).lastrowid
            )
            for name in ("alpha", "beta")
        ]
        conn.commit()
        self.series = store.add_series(conn, tmdb_id=11, title="Example Show", now=ISO)
        store.add_season(conn, self.series, 1)
        self.episodes = [store.add_episode(conn, self.series, 1, n) for n in (1, 2)]
        self.movie = store.add_movie(conn, tmdb_id=12, title="Example Film", now=ISO)
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
        self.sources = {i: _Indexer() for i in self.indexer_ids}
        self.client = _Client()
        self.slept: list[float] = []
        self.now = NOW

    def grabber(self, **options) -> Grabber:  # type: ignore[no-untyped-def]
        slots = {
            i: IndexerSlot(id=i, name=f"Indexer {i}", client=s, daily_grab_limit=5)  # type: ignore[arg-type]
            for i, s in self.sources.items()
        }
        pacer = HostPacer(clock=lambda: 0.0, sleep=self.slept.append)
        options = {"pacer": pacer, "clock": lambda: self.now, **options}
        options.setdefault("connect", lambda: self.conn)
        return Grabber(self.client, slots, self.status, **options)

    def tv(self, **changes) -> TitleContext:  # type: ignore[no-untyped-def]
        fields = {
            "unit": Unit("tv", self.series, 1),
            "names": ("Example Show",),
            "profile": PROFILE,
            "merged": PROFILE,
            "episodes": tuple(Episode(e, 1, n) for n, e in enumerate(self.episodes, 1)),
            "wanted": frozenset(self.episodes),
        }
        return TitleContext(**{**fields, **changes})

    def movie_ctx(self) -> TitleContext:
        return TitleContext(
            unit=Unit("movie", self.movie),
            names=("Example Film",),
            profile=PROFILE,
            merged=PROFILE,
            year=2014,
            wanted=frozenset({self.movie}),
        )

    def release(
        self, ctx: TitleContext, *, name: str = "Example.Show.S01E01.1080p.WEB-DL-GRP", on: int = 0
    ) -> Candidate:
        indexer = self.indexer_ids[on]
        item = NewznabItem(
            title=name,
            guid=f"guid-{indexer}-{name}",
            link=f"https://dl.example.invalid/getnzb/{indexer}?apikey={KEY}",
            size=2 * 1024**3,
            pubdate=NOW,
            indexer_id=indexer,
            categories=(),
            grabs=None,
            tvdbid=None,
            imdbid=None,
            tmdbid=None,
            tvmazeid=None,
        )
        return build_candidate(item, ctx)

    def grab_row(self, ref: str):  # type: ignore[no-untyped-def]
        return self.conn.execute(
            "SELECT * FROM engine_grabs WHERE tracking_id = ?", (ref,)
        ).fetchone()

    def grab_row_state(self) -> str:
        return str(self.conn.execute("SELECT state FROM engine_grabs").fetchone()[0])

    def grabs(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0])

    def touched_nothing(self) -> bool:
        return not self.client.adds and not any(s.links for s in self.sources.values())


@pytest.fixture
def world(conn) -> World:  # type: ignore[no-untyped-def]
    return World(conn)


def test_a_grab_is_recorded_then_appended_with_its_category_priority_and_tracking_id(world):
    ctx = world.tv()
    ref = world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.client.adds == [(NZB, "Example.Show.S01E01.1080p.WEB-DL-GRP", "mm-tv", 100, ref)]
    row = world.grab_row(ref)
    assert (row["state"], row["client_job_id"], row["origin"]) == ("queued", "77", "press")
    assert row["indexer_id"] == world.indexer_ids[0]
    assert world.status.get(world.indexer_ids[0]).grab_count == 1


@pytest.mark.parametrize(
    ("origin", "replace_existing", "asked", "priority"),
    [
        ("rss", False, False, 50),
        ("rss", True, False, -50),
        ("backlog", False, False, -50),
        ("upgrade", True, False, -50),
        ("retry", False, False, 0),
        ("press", True, False, 100),
        # What a person waits for goes ahead, whatever brought it: the next release after theirs
        # failed, another copy, the rest of a press.
        ("retry", False, True, 99),
        ("retry", True, True, 99),
        ("backlog", False, True, 99),
    ],
)
def test_the_priority_follows_why_it_was_taken(world, origin, replace_existing, asked, priority):
    ctx = world.tv()
    world.grabber().grab(
        Verdict(world.release(ctx)),
        ctx,
        origin=origin,
        replace_existing=replace_existing,
        asked=asked,
    )
    assert world.client.adds[0][3] == priority


def test_a_replacing_grab_is_stored_as_an_upgrade(world):
    ctx = world.tv()
    ref = world.grabber().grab(
        Verdict(world.release(ctx)), ctx, origin="press", replace_existing=True
    )
    assert world.grab_row(ref)["origin"] == "upgrade"


def _anime_library(conn) -> None:  # type: ignore[no-untyped-def]
    root = store.add_root_folder(conn, "anime", "/media/anime", ISO)
    config_store.set_library_settings(conn, "3", kind="anime", root_folder_id=root)


def test_an_animes_download_goes_with_tv_where_no_anime_library_is_set_up(world):
    anime = world.tv(series_type="anime")
    world.grabber().grab(Verdict(world.release(anime)), anime, origin="press")
    assert [a[2] for a in world.client.adds] == ["mm-tv"]


def test_movies_and_anime_go_to_their_own_categories(world):
    _anime_library(world.conn)
    movie = world.movie_ctx()
    anime = world.tv(series_type="anime")
    g = world.grabber()
    g.grab(
        Verdict(world.release(movie, name="Example.Film.2014.1080p.BluRay-GRP")),
        movie,
        origin="press",
    )
    g.grab(Verdict(world.release(anime)), anime, origin="press")
    assert [a[2] for a in world.client.adds] == ["mm-movies", "mm-anime"]


def test_a_grab_goes_to_the_category_the_client_names_for_its_kind_of_library(world):
    movie, show = world.movie_ctx(), world.tv()
    g = world.grabber(categories={"movie": "films", "tv": "shows", "anime": "cartoons"})
    film = world.release(movie, name="Example.Film.2014.1080p.BluRay-GRP")
    g.grab(Verdict(film), movie, origin="press")
    g.grab(Verdict(world.release(show)), show, origin="press")
    assert [a[2] for a in world.client.adds] == ["films", "shows"]


def test_an_evicted_season_is_refused_before_anything_goes_out(world):
    ctx = world.tv(evicted=frozenset({world.episodes[0]}))
    with pytest.raises(Evicted):
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.touched_nothing() and world.grabs() == 0


@pytest.mark.parametrize("kind", ["series", "movie"])
def test_an_eviction_the_context_has_not_seen_still_refuses(world, kind):
    if kind == "series":
        ctx, release = world.tv(), world.release(world.tv())
        wanted.mark_evicted(world.conn, "series", world.series, 1, ISO)
    else:
        ctx = world.movie_ctx()
        release = world.release(ctx, name="Example.Film.2014.1080p.BluRay-GRP")
        wanted.mark_evicted(world.conn, "movie", world.movie, None, ISO)
    with pytest.raises(Evicted):
        world.grabber().grab(Verdict(release), ctx, origin="rss")
    assert world.touched_nothing() and world.grabs() == 0


_EXISTING = Refusal(RejectionKind.EXISTING_FILE, "no better", Reason.NOT_AN_UPGRADE)
_PROFILE = Refusal(RejectionKind.PROFILE, "wrong quality", Reason.PICTURE)


@pytest.mark.parametrize(
    ("rejections", "replace_existing"),
    [((_EXISTING,), False), ((_EXISTING, _PROFILE), True), ((_PROFILE,), True)],
)
def test_a_release_that_is_not_takeable_is_refused_before_anything_goes_out(
    world, rejections, replace_existing
):
    ctx = world.tv()
    with pytest.raises(GrabRefused):
        world.grabber().grab(
            Verdict(world.release(ctx), rejections),
            ctx,
            origin="press",
            replace_existing=replace_existing,
        )
    assert world.touched_nothing() and world.grabs() == 0


def test_a_release_refused_only_for_the_file_there_is_taken_as_a_replacement(world):
    ctx = world.tv()
    ref = world.grabber().grab(
        Verdict(world.release(ctx), (_EXISTING,)), ctx, origin="upgrade", replace_existing=True
    )
    assert world.grab_row(ref)["state"] == "queued"


def test_a_grab_overlapping_an_active_one_is_refused_without_a_fetch(world):
    ctx = world.tv()
    g = world.grabber()
    g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    pack = world.release(ctx, name="Example.Show.S01.1080p.WEB-DL-GRP")
    with pytest.raises(GrabRefused):
        g.grab(Verdict(pack), ctx, origin="press")
    assert len(world.sources[world.indexer_ids[0]].links) == 1
    assert len(world.client.adds) == 1


def test_the_same_release_can_be_taken_again_after_its_grab_failed(world):
    ctx = world.tv()
    g = world.grabber()
    first = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    state.set_grab_state(world.conn, world.grab_row(first)["id"], "failed", ISO, error="x")
    second = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert second != first and world.grab_row(second)["state"] == "queued"


def test_a_twin_on_another_indexer_is_fetched_when_the_first_is_gone(world):
    ctx = world.tv()
    alpha, beta = world.indexer_ids
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)]
    release = replace(world.release(ctx), fallbacks=(world.release(ctx, on=1),))
    world.grabber().grab(Verdict(release), ctx, origin="press")
    assert len(world.client.adds) == 1
    assert (world.status.get(alpha).grab_count, world.status.get(beta).grab_count) == (0, 1)


def test_two_episodes_of_one_batch_are_fetched_from_two_indexers_on_one_level(world):
    ctx = world.tv()
    grabber = world.grabber()
    served = []
    for number in (1, 2):
        name = f"Example.Show.S01E0{number}.1080p.WEB-DL-GRP"
        twin = world.release(ctx, name=name, on=1)
        post = replace(world.release(ctx, name=name), fallbacks=(twin,))
        ref = grabber.grab(Verdict(post), ctx, origin="press")
        served.append(world.grab_row(ref)["indexer_id"])
    assert served == world.indexer_ids


def test_an_indexer_over_its_daily_grab_limit_is_passed_over_for_a_twin(world):
    ctx = world.tv()
    alpha, beta = world.indexer_ids
    for _ in range(5):
        world.status.record_grab(alpha)
    release = replace(world.release(ctx), fallbacks=(world.release(ctx, on=1),))
    world.grabber().grab(Verdict(release), ctx, origin="press")
    assert not world.sources[alpha].links and world.sources[beta].links


def test_a_release_whose_every_indexer_is_over_its_limit_is_not_recorded(world):
    ctx = world.tv()
    for _ in range(5):
        world.status.record_grab(world.indexer_ids[0])
    with pytest.raises(EngineUnavailable):
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="rss")
    assert world.touched_nothing() and world.grabs() == 0


def test_a_release_no_indexer_has_fails_the_grab_and_frees_its_episodes(world):
    ctx = world.tv()
    world.sources[world.indexer_ids[0]].answers = [NewznabIndexerError("gone", 410)]
    g = world.grabber()
    with pytest.raises(ReleaseGone):
        g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    row = world.conn.execute("SELECT * FROM engine_grabs").fetchone()
    assert (row["state"], row["our_fault"]) == ("failed", 0)
    assert not world.client.adds
    g.grab(Verdict(world.release(ctx)), ctx, origin="press")  # the episode is free again


def test_an_indexer_that_did_not_answer_fails_the_grab_as_ours_and_leaks_no_key(world, caplog):
    ctx = world.tv()
    link = f"https://dl.example.invalid/getnzb/1?apikey={KEY}"
    world.sources[world.indexer_ids[0]].answers = [NewznabIndexerError(f"HTTP 502 {link}", 502)]
    with caplog.at_level("DEBUG"), pytest.raises(EngineUnavailable) as e:
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
    row = world.conn.execute("SELECT * FROM engine_grabs").fetchone()
    assert (row["state"], row["our_fault"]) == ("failed", 1)
    assert KEY not in f"{e.value!r} {e.value.__context__!r} {row['last_error']} {caplog.text}"


def test_no_answer_finds_the_add_in_the_queue_and_does_not_add_twice(world):
    ctx = world.tv()
    client = world.client
    client.answers = [DownloadNoAnswerError("read timeout")]
    original = client.add_nzb

    def add_then_list(*args):  # type: ignore[no-untyped-def]
        client.has(args[4], "91")
        return original(*args)

    client.add_nzb = add_then_list  # type: ignore[method-assign]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert (world.grab_row(ref)["state"], world.grab_row(ref)["client_job_id"]) == ("queued", "91")
    g.resend_waiting()
    assert len(client.adds) == 1


def test_a_waiting_grab_the_client_already_finished_is_found_in_its_history(world):
    ctx = world.tv()
    world.client.answers = [DownloadNoAnswerError("read timeout")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.client.has(ref, "93", finished=True)
    g.resend_waiting()
    assert (world.grab_row(ref)["state"], world.grab_row(ref)["client_job_id"]) == ("queued", "93")
    assert len(world.client.adds) == 1


def test_a_grab_the_client_could_not_take_waits_and_is_sent_again(world):
    ctx = world.tv()
    world.client.answers = [DownloadNoAnswerError("read timeout")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.grab_row(ref)["state"] == "sending"
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "queued"
    assert [a[4] for a in world.client.adds] == [ref, ref]
    assert world.status.get(world.indexer_ids[0]).grab_count == 1


def test_the_hook_is_called_once_the_client_took_the_grab_and_not_when_it_did_not(world):
    ctx = world.tv()
    calls = []
    g = world.grabber(on_sent=lambda: calls.append(world.grab_row_state()))
    world.client.answers = [DownloadNoAnswerError("read timeout")]
    g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert calls == []
    g.resend_waiting()
    assert calls == ["queued"]


def test_a_failing_hook_does_not_undo_the_grab(world):
    ctx = world.tv()

    def boom():
        raise RuntimeError("no")

    ref = world.grabber(on_sent=boom).grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.grab_row(ref)["state"] == "queued"


def test_where_to_send_is_asked_at_each_grab_so_a_swap_is_followed(world):
    ctx = world.tv()
    other = _Client("88")
    current = [world.client]
    g = world.grabber(send_to=lambda: _Target(current[0]))
    g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    current[0] = other
    movie = world.movie_ctx()
    ref = g.grab(
        Verdict(world.release(movie, name="Example.Film.2014.1080p")), movie, origin="press"
    )
    assert len(world.client.adds) == 1
    assert [a[4] for a in other.adds] == [ref]


def test_a_grab_under_way_finishes_with_the_client_it_began_with(world):
    ctx = world.tv()
    current = [world.client]

    class _SavedMeanwhile(_Indexer):
        def fetch_nzb(self, url: str) -> bytes:
            current[0] = _Client("88")
            return super().fetch_nzb(url)

    world.sources = {i: _SavedMeanwhile() for i in world.indexer_ids}
    add = world.client.add_nzb

    def lands_unanswered(*args):
        add(*args)
        world.client.has(args[4])
        raise DownloadNoAnswerError("cut off")

    world.client.add_nzb = lands_unanswered
    g = world.grabber(send_to=lambda: _Target(current[0]))

    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")

    assert [a[4] for a in world.client.adds] == [ref] and current[0].adds == []
    assert world.grab_row(ref)["state"] == "queued"


def test_a_waiting_grab_is_not_sent_again_while_the_client_cannot_say_whether_it_has_it(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.client.lookup_fails = True
    g.resend_waiting()
    assert len(world.client.adds) == 1 and world.grab_row(ref)["state"] == "sending"


def test_a_waiting_grab_that_was_failed_meanwhile_is_dropped(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    state.set_grab_state(world.conn, world.grab_row(ref)["id"], "failed", ISO)
    g.resend_waiting()
    assert len(world.client.adds) == 1


def _cancel(world, ref: str) -> None:  # type: ignore[no-untyped-def]
    state.set_grab_state(world.conn, world.grab_row(ref)["id"], "cancelled", ISO)


def test_a_waiting_grab_cancelled_meanwhile_is_never_sent(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")

    _cancel(world, ref)
    g.resend_waiting()
    g.resend_waiting()

    assert len(world.client.adds) == 1 and world.grab_row(ref)["state"] == "cancelled"


def test_a_cancelled_grab_whose_unanswered_add_landed_is_taken_out_once_the_client_answers(world):
    ctx = world.tv()
    world.client.answers = [DownloadNoAnswerError("read timeout")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    _cancel(world, ref)
    world.client.has(ref)  # the add landed after all
    world.client.lookup_fails = True

    g.resend_waiting()
    assert [j.tracking_id for j in world.client.jobs] == [ref]

    world.client.lookup_fails = False
    g.resend_waiting()
    assert world.client.jobs == [] and len(world.client.adds) == 1


def test_a_grab_cancelled_while_its_add_is_on_the_way_is_taken_back_out(world):
    ctx = world.tv()
    client = world.client
    original = client.add_nzb

    def cancel_then_add(*args):  # type: ignore[no-untyped-def]
        _cancel(world, args[4])
        client.has(args[4], "92")
        return original(*args)

    client.add_nzb = cancel_then_add  # type: ignore[method-assign]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")

    assert world.grab_row(ref)["state"] == "cancelled" and client.jobs == []


def test_a_client_that_refuses_the_nzb_fails_the_grab(world):
    ctx = world.tv()
    world.client.answers = [DownloadRefusedError("refused")]
    with pytest.raises(GrabRefused):
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.conn.execute("SELECT state FROM engine_grabs").fetchone()[0] == "failed"


def test_building_a_grabber_starts_no_thread(world):
    before = set(threading.enumerate())
    world.grabber()
    assert set(threading.enumerate()) == before


def test_a_grab_served_by_a_twin_names_the_twin_it_came_from(world):
    ctx = world.tv()
    beta = world.indexer_ids[1]
    world.sources[world.indexer_ids[0]].answers = [NewznabIndexerError("gone", 404)]
    twin = world.release(ctx, name="Example.Show.S01E01.1080p.WEB.DL-GRP", on=1)
    release = replace(world.release(ctx), fallbacks=(twin,))
    ref = world.grabber().grab(Verdict(release), ctx, origin="press")
    row = world.grab_row(ref)
    assert (row["guid"], row["indexer_id"], row["release_title"]) == (twin.guid, beta, twin.name)
    assert world.client.adds[0][1] == row["release_title"]


def test_a_grab_records_the_download_client_it_was_sent_to(world):
    client_id = int(
        world.conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url) VALUES (?, ?, ?)",
            ("nzbget", "Example client", "http://client.example.invalid"),
        ).lastrowid
    )
    world.conn.commit()
    ctx = world.tv()
    ref = world.grabber(client_id=client_id).grab(Verdict(world.release(ctx)), ctx, origin="rss")
    assert world.grab_row(ref)["client_id"] == client_id


def test_an_add_that_breaks_unexpectedly_waits_and_is_sent_again(world):
    ctx = world.tv()
    world.client.answers = [RuntimeError("unexpected")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    assert world.grab_row(ref)["state"] == "sending"
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "queued"


def test_an_add_that_breaks_unexpectedly_after_landing_is_not_added_twice(world):
    ctx = world.tv()
    client = world.client
    original = client.add_nzb

    def land_then_break(*args):  # type: ignore[no-untyped-def]
        original(*args)
        client.has(args[4], "92")
        raise RuntimeError("unexpected")

    client.add_nzb = land_then_break  # type: ignore[method-assign]
    ref = world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
    row = world.grab_row(ref)
    assert (row["state"], row["client_job_id"], len(client.adds)) == ("queued", "92", 1)


def _moved_on_by_the_watcher(world, answer):  # type: ignore[no-untyped-def]
    """An add on the resend that the watcher, reading the client, moves on before it ends."""
    client = world.client

    def add(content, name, category, priority, tracking_id):  # type: ignore[no-untyped-def]
        grab_id = world.grab_row(tracking_id)["id"]
        state.set_grab_state(world.conn, grab_id, "downloading", ISO, client_job_id="61")
        client.adds.append((content, name, category, priority, tracking_id))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return add


def test_a_resent_grab_the_watcher_moved_on_meanwhile_is_left_where_it_is(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.client.add_nzb = _moved_on_by_the_watcher(world, "61")  # type: ignore[method-assign]
    g.resend_waiting()
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "downloading"
    assert len(world.client.adds) == 2


def test_a_refusal_on_the_resend_does_not_fail_a_grab_the_watcher_saw_downloading(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    refused = DownloadRefusedError("refused")
    world.client.add_nzb = _moved_on_by_the_watcher(world, refused)  # type: ignore[method-assign]
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "downloading"


def test_a_grab_past_the_cap_of_waiting_grabs_is_refused_before_it_is_written_or_fetched(
    world, monkeypatch
):
    monkeypatch.setattr(grabber_module, "WAITING_CAP", 2)
    world.client.answers = [DownloadClientError("connection refused")] * 3
    tv, movie = world.tv(), world.movie_ctx()
    g = world.grabber()
    g.grab(Verdict(world.release(tv)), tv, origin="rss")
    second = world.release(tv, name="Example.Show.S01E02.1080p.WEB-DL-GRP")
    g.grab(Verdict(second), tv, origin="rss")
    fetched = sum(len(s.links) for s in world.sources.values())
    film = world.release(movie, name="Example.Film.2014.1080p.BluRay-GRP")
    with pytest.raises(WaitingFull):
        g.grab(Verdict(film), movie, origin="press")
    assert sum(len(s.links) for s in world.sources.values()) == fetched
    states = world.conn.execute("SELECT state, our_fault FROM engine_grabs ORDER BY id").fetchall()
    assert [tuple(r) for r in states] == [("sending", 0), ("sending", 0)]
    world.client.lookup_fails = True
    g.resend_waiting()  # the ones already waiting keep their places
    states = world.conn.execute("SELECT state FROM engine_grabs ORDER BY id").fetchall()
    assert [r[0] for r in states] == ["sending", "sending"]


def test_a_grab_the_client_holds_is_not_failed_for_waiting_too_long(world, monkeypatch):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.client.has(ref)
    # The client has it, and writing that down keeps failing.
    monkeypatch.setattr(state, "set_grab_state", _always_locked)
    world.now = NOW + grabber_module.WAITING_LIMIT
    g.resend_waiting()
    monkeypatch.undo()
    assert world.grab_row(ref)["state"] == "sending"
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "queued"


def _always_locked(*args, **kwargs):  # type: ignore[no-untyped-def]
    raise sqlite3.OperationalError("database is locked")


def test_a_started_grabber_is_not_started_twice_nor_while_a_stopped_thread_still_runs(world):
    g = world.grabber(resend_interval=0.01)
    g.start()
    try:
        first = g._thread
        g.start()
        assert g._thread is first
        assert sum(t.name == "engine-grab-resend" for t in threading.enumerate()) == 1
        g._stopping.set()  # told to stop, and not yet ended
        with pytest.raises(RuntimeError):
            g.start()
    finally:
        g.stop()


def test_a_grab_the_client_will_not_take_is_failed_as_ours_and_frees_its_episodes(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("it cannot add")] * 2
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.now = NOW + grabber_module.WAITING_LIMIT
    g.resend_waiting()
    row = world.grab_row(ref)
    assert (row["state"], row["our_fault"]) == ("failed", 1)
    g.resend_waiting()
    assert len(world.client.adds) == 2
    g.grab(Verdict(world.release(ctx)), ctx, origin="press")  # the episode is free again


def test_a_grab_at_its_time_limit_is_still_sent_if_the_client_is_back(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.now = NOW + grabber_module.WAITING_LIMIT
    g.resend_waiting()
    assert world.grab_row(ref)["state"] == "queued"


def test_a_stopped_grabber_can_be_started_again_and_sends_waiting_grabs(world, db_path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    sent = threading.Event()
    original = world.client.add_nzb

    def add(*args):  # type: ignore[no-untyped-def]
        answer = original(*args)
        sent.set()
        return answer

    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber(connect=connect, resend_interval=0.01)
    g.start()
    g.stop()
    ctx = world.tv()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    world.client.add_nzb = add  # type: ignore[method-assign]
    g.start()
    try:
        assert sent.wait(5)
    finally:
        g.stop()
    assert not any(t.name == "engine-grab-resend" for t in threading.enumerate())
    assert world.grab_row(ref)["state"] == "queued"


def _breaks_once(monkeypatch, name):  # type: ignore[no-untyped-def]
    real = getattr(state, name)
    calls = []

    def write(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(state, name, write)


def test_a_grab_whose_queued_write_breaks_after_the_add_is_settled_by_the_resend(
    world, monkeypatch
):
    ctx = world.tv()
    client = world.client
    original = client.add_nzb

    def add_and_list(*args):  # type: ignore[no-untyped-def]
        client.has(args[4], "94")
        return original(*args)

    client.add_nzb = add_and_list  # type: ignore[method-assign]
    _breaks_once(monkeypatch, "set_grab_state")
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    g.resend_waiting()
    row = world.grab_row(ref)
    assert (row["state"], row["client_job_id"], len(client.adds)) == ("queued", "94", 1)


def test_a_refused_grab_whose_failure_could_not_be_written_is_failed_by_the_resend(
    world, monkeypatch
):
    ctx = world.tv()
    world.client.answers = [DownloadRefusedError("refused")] * 2
    _breaks_once(monkeypatch, "fail_sending_grab")
    g = world.grabber()
    with pytest.raises(GrabRefused):
        g.grab(Verdict(world.release(ctx)), ctx, origin="press")
    g.resend_waiting()
    assert world.conn.execute("SELECT state FROM engine_grabs").fetchone()[0] == "failed"


def _fetched(world) -> int:
    return sum(len(source.links) for source in world.sources.values())


def _wait_with_client_down(world, g, wait: timedelta) -> None:
    world.client.lookup_fails = True
    ends = world.now + wait
    while world.now < ends:
        world.now += timedelta(minutes=30)
        g.resend_waiting()


def test_a_client_down_for_a_day_gets_the_same_nzb_once_it_answers(world):
    tv, film = world.tv(), world.movie_ctx()
    world.client.answers = [DownloadClientError("connection refused")] * 2
    g = world.grabber()
    refs = [
        g.grab(Verdict(world.release(tv)), tv, origin="backlog"),
        g.grab(Verdict(world.release(film, name="Example.Film-GRP")), film, origin="backlog"),
    ]

    _wait_with_client_down(world, g, timedelta(days=1))
    assert [world.grab_row(ref)["state"] for ref in refs] == ["sending", "sending"]
    # The client is back, but still busy starting: the hour it has to take them begins now.
    world.client.lookup_fails = False
    world.client.answers = [DownloadClientError("starting")] * 2
    g.resend_waiting()
    g.resend_waiting()

    assert [world.grab_row(ref)["state"] for ref in refs] == ["queued", "queued"]
    assert _fetched(world) == 2


def test_an_nzb_too_old_to_be_worth_sending_is_given_up_for_a_client_that_stays_down(world):
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="backlog")

    _wait_with_client_down(world, g, grabber_module.KEPT_FOR + 2 * grabber_module.WAITING_LIMIT)

    assert world.grab_row(ref)["state"] == "failed"


def test_no_nzb_is_fetched_once_those_that_wait_are_too_large_together(world, monkeypatch):
    monkeypatch.setattr(grabber_module, "WAITING_BYTES", len(NZB))
    world.client.answers = [DownloadClientError("connection refused")]
    tv, film = world.tv(), world.movie_ctx()
    g = world.grabber()
    g.grab(Verdict(world.release(tv)), tv, origin="backlog")

    with pytest.raises(WaitingFull):
        g.grab(Verdict(world.release(film, name="Example.Film-GRP")), film, origin="backlog")

    assert _fetched(world) == 1


@pytest.fixture
def library(world, tmp_path):
    """The show's library folder, with nothing in it though a title is recorded there."""
    folder = tmp_path / "tv"
    folder.mkdir()
    root = store.add_root_folder(world.conn, "tv", str(folder), ISO)
    store.set_title_path(world.conn, "series", world.series, root, "Example Show")
    insert_media_item(world.conn, id="t", file_path=f"{folder}/Example Show/s01e03.mkv")
    return folder


@pytest.mark.parametrize("left", ["an empty folder", "nothing, and it was never seen"])
def test_nothing_is_fetched_for_a_library_whose_disk_is_away(world, library, left):
    if left != "an empty folder":
        world.conn.execute("DELETE FROM media_items")
        world.conn.commit()
        library.rmdir()
    ctx = world.tv()

    with pytest.raises(LibraryAway):
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")

    assert (_fetched(world), world.client.adds) == (0, [])
    assert world.conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0] == 0


def test_a_disk_that_is_only_waking_is_not_said_to_be_unconnected(world, library, monkeypatch):
    monkeypatch.setattr(presence._looks, "read_all", lambda folders, read: dict.fromkeys(folders))
    monkeypatch.setattr(presence._looks, "read", lambda folder, read: None)
    now = [100.0]
    monkeypatch.setattr(presence.time, "monotonic", lambda: now[0])
    ctx = world.tv()

    def pick() -> str:
        with pytest.raises(LibraryAway) as refused:
            world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")
        return str(refused.value)

    try:
        assert "isn’t answering yet" in pick() and "isn’t connected" not in pick()
        now[0] += presence.SILENT_S
        assert "isn’t connected" in pick()
    finally:
        presence._silent.clear()


def test_a_waiting_grab_is_sent_only_once_the_disk_of_its_library_is_back(world, library):
    (library / "Example Show").mkdir()
    ctx = world.tv()
    world.client.answers = [DownloadClientError("connection refused")]
    g = world.grabber()
    ref = g.grab(Verdict(world.release(ctx)), ctx, origin="backlog")
    (library / "Example Show").rmdir()

    world.now += timedelta(hours=5)
    g.resend_waiting()
    assert (world.grab_row(ref)["state"], len(world.client.adds)) == ("sending", 1)

    (library / "Example Show").mkdir()
    g.resend_waiting()
    assert (world.grab_row(ref)["state"], _fetched(world)) == ("queued", 1)


def _deleted_by_hand(world, grabber, ctx, release) -> None:  # type: ignore[no-untyped-def]
    ref = grabber.grab(Verdict(release), ctx, origin="rss")
    assert failures.job_deleted(world.conn, world.grab_row(ref)["id"], now=ISO)


@pytest.mark.parametrize("origin", ["rss", "backlog", "retry"])
def test_a_release_deleted_by_hand_is_not_taken_again_by_itself(world, origin) -> None:  # type: ignore[no-untyped-def]
    grabber, ctx = world.grabber(), world.tv()
    release = world.release(ctx)
    _deleted_by_hand(world, grabber, ctx, release)

    # The same name from another indexer is the same release; asked for or not, it stays away.
    for again in (release, world.release(ctx, on=1)):
        with pytest.raises(GrabRefused, match="deleted by hand"):
            grabber.grab(Verdict(again), ctx, origin=origin, asked=True)

    other = world.release(ctx, name="Example.Show.S01E01.720p.WEB-DL-OTHER")
    assert grabber.grab(Verdict(other), ctx, origin=origin)


def test_a_person_gets_a_release_deleted_by_hand_and_it_is_as_any_other_again(world) -> None:  # type: ignore[no-untyped-def]
    grabber, ctx = world.grabber(), world.tv()
    release = world.release(ctx)
    _deleted_by_hand(world, grabber, ctx, release)

    ref = grabber.grab(Verdict(release), ctx, origin="press")
    state.cancel_grab(world.conn, world.grab_row(ref)["id"], ISO, error="cancelled by request")

    assert grabber.grab(Verdict(release), ctx, origin="backlog")


def _blocked(world, ctx: TitleContext, release: Candidate) -> bool:  # type: ignore[no-untyped-def]
    return failures.is_blocked(world.conn, ctx, release, failures.BadUploads({}, {}, {}, {}))


@pytest.mark.parametrize("code", [404, 410])
def test_a_release_its_indexer_no_longer_has_is_blocklisted_for_some_days(world, code):
    ctx = world.tv()
    release = world.release(ctx)
    world.sources[world.indexer_ids[0]].answers = [NewznabIndexerError("gone", code)]
    g = world.grabber()
    with pytest.raises(ReleaseGone):
        g.grab(Verdict(release), ctx, origin="press")
    world.now = NOW + timedelta(days=6)
    g.resend_waiting()
    assert _blocked(world, ctx, release)
    world.now = NOW + timedelta(days=8)
    g.resend_waiting()
    assert not _blocked(world, ctx, release)


@pytest.mark.parametrize(
    ("failure", "raised"),
    [
        (NewznabIndexerError("HTTP 502", 502), EngineUnavailable),
        (NewznabIndexerError("no answer", 0), EngineUnavailable),
        (NewznabRateLimitedError("request limit reached", 500), EngineUnavailable),
        (NewznabNotNzbError("not an NZB"), ReleaseGone),  # a passing error page, maybe
    ],
)
def test_only_the_copy_its_indexer_says_is_gone_is_blocklisted(world, failure, raised):
    ctx = world.tv()
    alpha, beta = world.indexer_ids
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)]
    world.sources[beta].answers = [failure]
    release, twin = world.release(ctx), world.release(ctx, on=1)
    with pytest.raises(raised):
        world.grabber().grab(Verdict(replace(release, fallbacks=(twin,))), ctx, origin="press")
    assert _blocked(world, ctx, release) and not _blocked(world, ctx, twin)


@pytest.mark.parametrize(
    ("from_indexer", "from_client", "raised"),
    [
        (NewznabIndexerError("gone", 404), "77", ReleaseGone),
        (NewznabIndexerError("HTTP 502", 502), "77", EngineUnavailable),
        (NewznabIndexerError("no answer", 0), "77", EngineUnavailable),
        (NZB, DownloadRefusedError("no"), GrabRefused),
    ],
)
def test_a_release_that_never_reached_the_client_does_not_start_the_searches_afresh(
    world, from_indexer, from_client, raised
):
    ctx = world.tv()
    earlier = (NOW - timedelta(hours=1)).isoformat()
    search_state.enqueue(world.conn, ctx.unit, "backlog", earlier)
    world.conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?", (earlier,) * 2
    )
    world.conn.commit()
    world.sources[world.indexer_ids[0]].answers = [from_indexer]
    world.client.answers = [from_client]
    with pytest.raises(raised):
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="backlog")
    assert world.grab_row_state() == "failed"
    assert search_state.search_progress(world.conn, ctx.unit).searches == 1
    assert not world.conn.execute("SELECT 1 FROM engine_wanted_attempts").fetchone()


@pytest.mark.parametrize("by_its_twin", [False, True])
def test_a_release_a_person_chose_before_is_sent_as_picked_and_the_choice_is_then_used_up(
    world, by_its_twin
):
    ctx = world.tv()
    twin = world.release(ctx, on=1)
    release = replace(
        world.release(ctx), whose=Whose(among=(Show("Example Show", 2009),)), fallbacks=(twin,)
    )
    post = (twin if by_its_twin else release).item
    post = (post.indexer_id, post.guid)
    state._set_chosen(
        world.conn,
        ctx.unit.kind,
        ctx.unit.title_id,
        [{"season": 1, "episodes": [], "copies": [post]}],
    )
    world.conn.commit()
    ctx = replace(ctx, chosen=frozenset({post}))

    world.grabber().grab(Verdict(release), ctx, origin="backlog")

    (grab,) = world.conn.execute("SELECT picked, asked, unsure FROM engine_grabs").fetchall()
    assert tuple(grab) == (1, 1, 0)
    assert state.chosen_releases(world.conn, ctx.unit.kind, ctx.unit.title_id) == []


def _sleeps_of_a_grab_behind_one_waiting(world, ctx, release, **grab) -> list[float]:
    """The sleeps at the release's host, the clock still, of an automatic fetch waiting for the
    turn after this one and of a grab that comes while it waits."""

    def sleep(seconds: float) -> None:
        world.slept.append(seconds)
        if len(world.slept) == 1:
            grabber.grab(Verdict(release), ctx, **grab)

    pacer = HostPacer(clock=lambda: 0.0, sleep=sleep)
    grabber = world.grabber(pacer=pacer)
    pacer.wait("dl.example.invalid")
    pacer.wait("dl.example.invalid")
    return world.slept


@pytest.mark.parametrize(("origin", "asked"), [("press", False), ("retry", True)])
def test_a_grab_a_person_waits_for_is_fetched_before_a_waiting_automatic_one(world, origin, asked):
    ctx = world.tv()
    release = world.release(ctx)

    slept = _sleeps_of_a_grab_behind_one_waiting(world, ctx, release, origin=origin, asked=asked)

    assert slept == [2.0, 2.0, 2.0]


def test_a_feeds_grab_of_a_release_a_person_chose_before_waits_its_turn(world):
    ctx = world.tv()
    release = world.release(ctx)
    ctx = replace(ctx, chosen=frozenset({(release.indexer_id, release.guid)}))

    slept = _sleeps_of_a_grab_behind_one_waiting(world, ctx, release, origin="rss")

    assert slept == [2.0, 4.0]


def test_a_release_a_person_chose_before_takes_no_files_place(world):
    ctx = world.tv()
    release = replace(world.release(ctx), whose=Whose(among=(Show("Example Show", 2009),)))
    slot = release.episode_ids[0]
    ctx = replace(
        ctx,
        chosen=frozenset({(release.indexer_id, release.guid)}),
        standings={slot: Standing(q.HDTV_720P, left_alone=True)},
    )
    with pytest.raises(GrabRefused, match="another title"):
        world.grabber().grab(Verdict(release), ctx, origin="retry", replace_existing=True)


def test_picking_a_release_found_gone_says_it_is_gone_and_asks_no_indexer(world):
    ctx = world.tv()
    release = world.release(ctx)
    alpha = world.indexer_ids[0]
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)]
    g = world.grabber()
    with pytest.raises(ReleaseGone):
        g.grab(Verdict(release), ctx, origin="press")
    listed = Refusal(RejectionKind.BLOCKLISTED, "blocklisted", Reason.BLOCKLISTED)
    with pytest.raises(ReleaseGone, match="the release is gone"):
        g.grab(Verdict(release, (listed,)), ctx, origin="press")
    assert len(world.sources[alpha].links) == 1


def _three_titles(world) -> list[tuple[TitleContext, Candidate]]:  # type: ignore[no-untyped-def]
    """A release of each of three titles: the show and two films."""
    film = world.movie_ctx()
    other = store.add_movie(world.conn, tmdb_id=13, title="Other Film", now=ISO)
    second = replace(
        film, unit=Unit("movie", other), names=("Other Film",), wanted=frozenset({other})
    )
    return [
        (world.tv(), world.release(world.tv())),
        (film, world.release(film, name="Example.Film.2014.1080p.BluRay.x264-GRP")),
        (second, world.release(second, name="Other.Film.2014.1080p.BluRay.x264-GRP")),
    ]


def test_an_indexer_with_nothing_of_several_titles_is_rested_and_loses_no_release(world):
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: world.now)
    alpha = world.indexer_ids[0]
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)] * 3
    g, titles = world.grabber(), _three_titles(world)
    for ctx, release in titles:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    assert world.status.is_blocked(alpha)
    assert all(_blocked(world, ctx, release) for ctx, release in titles)
    world.now = NOW + timedelta(hours=2)
    ctx = world.tv()
    other = world.release(ctx, name="Example.Show.S01E02.1080p.WEB-DL-GRP")
    g.grab(Verdict(other), ctx, origin="backlog")  # it serves again: the fault was its own
    assert not any(_blocked(world, ctx, release) for ctx, release in titles)


def test_gone_releases_with_a_fetch_between_them_rest_no_indexer(world):
    alpha = world.indexer_ids[0]
    gone = NewznabIndexerError("gone", 404)
    world.sources[alpha].answers = [gone, gone, NZB, gone]
    g, titles = world.grabber(), _three_titles(world)
    for ctx, release in titles[:2]:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    ctx = world.tv()
    fetched = world.release(ctx, name="Example.Show.S01E02.1080p.WEB-DL-GRP")
    g.grab(Verdict(fetched), ctx, origin="backlog")
    with pytest.raises(ReleaseGone):
        g.grab(Verdict(titles[2][1]), titles[2][0], origin="backlog")
    assert not world.status.is_blocked(alpha)
    assert all(_blocked(world, ctx, release) for ctx, release in titles)


def _copies(world, ctx: TitleContext, count: int) -> list[Candidate]:  # type: ignore[no-untyped-def]
    """Releases of one title, best first."""
    return [world.release(ctx, name=f"Example.Show.S01E01.1080p.WEB-DL-G{n}") for n in range(count)]


def test_one_title_does_not_rest_a_rested_indexer_again_and_reaches_its_live_release(world):
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: world.now)
    alpha = world.indexer_ids[0]
    gone = NewznabIndexerError("gone", 404)
    world.sources[alpha].answers = [gone] * 6 + [NZB]
    g, titles = world.grabber(), _three_titles(world)
    for ctx, release in titles:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    world.now = NOW + timedelta(days=1)
    ctx = world.tv()
    *dead, live = _copies(world, ctx, 4)
    for release in dead:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    g.grab(Verdict(live), ctx, origin="backlog")
    assert not world.status.is_blocked(alpha)


def test_gone_releases_of_titles_hours_apart_rest_no_indexer(world):
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: world.now)
    alpha = world.indexer_ids[0]
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)] * 3
    g = world.grabber()
    for n, (ctx, release) in enumerate(_three_titles(world)):
        world.now = NOW + timedelta(hours=2 * n)
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    assert not world.status.is_blocked(alpha)


def test_what_a_rested_indexer_said_is_gone_stays_blocklisted_for_the_full_week(world):
    alpha = world.indexer_ids[0]
    world.sources[alpha].answers = [NewznabIndexerError("gone", 404)] * 3
    g, titles = world.grabber(), _three_titles(world)
    for ctx, release in titles:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    world.now = NOW + timedelta(days=6)
    g.resend_waiting()
    assert all(_blocked(world, ctx, release) for ctx, release in titles)
    world.now = NOW + timedelta(days=8)
    g.resend_waiting()
    assert not any(_blocked(world, ctx, release) for ctx, release in titles)


def test_an_indexer_is_not_asked_for_a_titles_whole_list_of_gone_releases(world):
    alpha = world.indexer_ids[0]
    source = world.sources[alpha]
    source.answers = [NewznabIndexerError("gone", 404)] * 6
    g, ctx = world.grabber(), world.tv()
    releases = _copies(world, ctx, 7)
    for release in releases[:5]:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    for release in releases[5:]:
        with pytest.raises(EngineUnavailable):
            g.grab(Verdict(release), ctx, origin="backlog")
    assert len(source.links) == 5 and not _blocked(world, ctx, releases[5])
    world.now = NOW + timedelta(hours=2)
    with pytest.raises(ReleaseGone):
        g.grab(Verdict(releases[5]), ctx, origin="backlog")


def test_a_release_a_person_picked_is_asked_for_however_many_of_the_title_are_gone(world):
    alpha = world.indexer_ids[0]
    source = world.sources[alpha]
    source.answers = [NewznabIndexerError("gone", 404)] * 5
    g, ctx = world.grabber(), world.tv()
    *dead, picked = _copies(world, ctx, 6)
    for release in dead:
        with pytest.raises(ReleaseGone):
            g.grab(Verdict(release), ctx, origin="backlog")
    runner = SimpleNamespace(verdict_for=lambda _release, **_: (Verdict(picked), ctx))
    engine = LiveEngine(
        SimpleNamespace(mode="on", connect=lambda: world.conn, grabber=g, runner=runner)
    )  # type: ignore[arg-type]
    engine.grab(object(), picked=True)  # type: ignore[arg-type]
    assert len(source.links) == 6 and len(world.client.adds) == 1


def test_nothing_is_taken_for_a_folder_that_takes_no_writing_and_the_refusal_says_so(
    world, library
):
    world.conn.execute("DELETE FROM media_items")
    world.conn.commit()
    presence.choose(world.conn, lambda _: False, [str(library)])
    ctx = world.tv()

    with pytest.raises(LibraryShut) as refused:
        world.grabber().grab(Verdict(world.release(ctx)), ctx, origin="press")

    assert refused.value.asks.folder == "TV"
