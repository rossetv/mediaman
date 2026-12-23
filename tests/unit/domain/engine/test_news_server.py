"""A news server account that lapsed: no release is blamed, little is sent, and it all goes on
by itself. Driven through the download watcher, which sees it."""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import news_server, state
from mediaman.domain.engine.clients.base import DownloadClientError, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.search_state import claim_next, enqueue, waiting_units
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.watcher import MISSING, STALL_SECONDS, TIDY_SECONDS, Watcher
from mediaman.domain.engine.library import store

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
NOW = START.isoformat()


class _World:
    """The watcher over a client whose jobs a test sets, with a clock it steps."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.now = START
        self.jobs: dict[str, DownloadJob] = {}
        #: What the client's log says of its news server: None when it cannot be read.
        self.refuses: bool | None = False
        self.log_reads: list[float] = []
        self.retried: list[Unit] = []
        self.restart()

    def restart(self) -> None:
        self.watcher = Watcher(
            lambda: self.conn, lambda: self, PathMapper([]), lambda _job, _path: Future(),
            next_release=self.retried.append, clock=lambda: self.now.timestamp(),
        )  # fmt: skip

    # What the watcher asks of the client.
    def queue(self):
        return [j for j in self.jobs.values() if not j.in_history]

    def history(self):
        return [j for j in self.jobs.values() if j.in_history]

    def categories(self):
        return []

    def inter_dir(self):
        return "/dl/inter"

    def remove(self, job):
        self.jobs.pop(job.tracking_id)

    def news_server_fails(self, since):
        self.log_reads.append(since)
        if self.refuses is None:
            raise DownloadClientError("no answer")
        return self.refuses

    # What a test does.
    def send(self, title: str, release: str = "One") -> int:
        """Send *release* of the film *title*, whose job then waits in the client's queue."""
        number = sum(map(ord, title))
        film = self.conn.execute(
            "SELECT id FROM engine_movies WHERE tmdb_id = ?", (number,)
        ).fetchone()
        film_id = film[0] if film else store.add_movie(
            self.conn, tmdb_id=number, title=title, now=self.now.isoformat()
        )  # fmt: skip
        ref = f"{title}-{release}-{len(self.jobs)}-{self.now.timestamp()}"
        grab = state.begin_grab(
            self.conn, tracking_id=ref, kind="movie", title_id=film_id,
            release_title=f"{title}.{release}", guid=f"{title}-{release}", origin="press",
            now=self.now.isoformat(), movie_id=film_id,
        )  # fmt: skip
        state.set_grab_state(
            self.conn, grab, "queued", self.now.isoformat(), client_job_id=str(grab)
        )
        self.jobs[ref] = DownloadJob(
            client_id=str(grab), tracking_id=ref, name=ref, status=JobStatus.DOWNLOADING,
            category="mm-movies", total_bytes=100, remaining_bytes=100, in_history=False,
        )  # fmt: skip
        return grab

    def dies(self, title: str, release: str = "One") -> int:
        """*release* is sent and fails with not one of its articles there."""
        grab = self.send(title, release)
        self.poll(60)
        self.fails(grab)
        return grab

    def fails(self, grab: int) -> None:
        ref = state.get_grab(self.conn, grab)["tracking_id"]
        self.jobs[ref] = replace(
            self.jobs[ref], status=JobStatus.FAILED, remaining_bytes=0, in_history=True,
            message="deleted HEALTH", nothing_downloaded=True, articles_failed=40,
        )  # fmt: skip
        self.poll(60)

    def gets_an_article(self) -> None:
        for got in (0, 1):
            self.jobs["other"] = DownloadJob(
                client_id="900", tracking_id=None, name="other", status=JobStatus.DOWNLOADING,
                category="", total_bytes=100, remaining_bytes=100 - got, in_history=False,
                articles_got=got,
            )  # fmt: skip
            self.poll(5)
        del self.jobs["other"]

    def poll(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.watcher.poll()

    # What came of it.
    def blocked(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT release_title FROM engine_blocklist")}

    def failures(self) -> int:
        return self.conn.execute(
            "SELECT COALESCE(SUM(failures), 0) FROM engine_wanted_attempts"
        ).fetchone()[0]

    def told(self) -> bool:
        return news_server.problems(self.conn) != ()

    def may_send(self) -> bool:
        return news_server.may_send(self.conn, self.now)


@pytest.fixture
def world(conn):
    return _World(conn)


def _unit(world, grab) -> Unit:
    return Unit("movie", state.get_grab(world.conn, grab)["title_id"], None)


def test_two_titles_with_no_article_got_blame_the_account_and_not_the_second_release(world):
    world.dies("Alpha")
    assert not world.told() and world.may_send() and world.failures() == 1

    second = world.dies("Beta")

    assert world.told() and not world.may_send()
    assert state.get_grab(world.conn, second)["our_fault"] == 1
    assert world.failures() == 1  # only the first one's, from before it was known


def test_once_an_article_gets_through_nothing_is_blocked_or_counted_and_all_is_searched_again(
    world,
):
    first, second = world.dies("Alpha"), world.dies("Beta")
    world.send("Gamma")

    world.gets_an_article()

    assert not world.told() and world.may_send()
    assert world.blocked() == set() and world.failures() == 0
    assert waiting_units(world.conn) == {_unit(world, first), _unit(world, second)}


def test_a_search_whose_find_could_not_be_sent_meanwhile_runs_again_once_an_article_gets_through(
    world,
):
    news_server.stalled(world.conn, now=NOW)
    films = {}
    for number, outcome in enumerate(("client_busy", "none_found"), start=1):
        film = store.add_movie(world.conn, tmdb_id=number, title=outcome, now=NOW)
        films[outcome] = Unit("movie", film, None)
        job = enqueue(world.conn, films[outcome], "press", NOW)
        claim_next(world.conn, NOW)
        state.finish_search_job(world.conn, job, outcome, NOW)

    news_server.got_through(world.conn, now=NOW)

    assert waiting_units(world.conn) == {films["client_busy"]}


def test_a_season_whose_find_could_not_be_sent_is_searched_again_beside_a_copy_kept_for_it(world):
    news_server.stalled(world.conn, now=NOW)
    show = store.add_series(world.conn, tmdb_id=1, title="Alpha", now=NOW)
    job = enqueue(world.conn, Unit("tv", show, 1), "press", NOW)
    claim_next(world.conn, NOW)
    state.finish_search_job(world.conn, job, "client_busy", NOW)
    # One a person chose for an episode there waits for room: it is kept beside the searches.
    world.conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, created_at,"
        " finished_at, outcome) VALUES ('tv', ?, 1, 'chosen', ?, ?, 'no_space')",
        (show, NOW, NOW),
    )
    world.conn.commit()

    news_server.got_through(world.conn, now=NOW)

    assert waiting_units(world.conn) == {Unit("tv", show, 1)}


def test_looked_at_again_what_was_set_aside_is_tried_and_the_fault_can_come_back(world):
    first, second = world.dies("Alpha"), world.dies("Beta")

    news_server.look_again(world.conn, now=world.now.isoformat())

    assert not world.told() and world.may_send() and world.blocked() == set()
    assert waiting_units(world.conn) == {_unit(world, first), _unit(world, second)}
    # Nothing got through, so the same releases dying again still tell of the account.
    world.dies("Alpha")
    world.dies("Beta")
    assert world.told()


@pytest.mark.parametrize("tried_first", [False, True], ids=["at once", "after a try"])
def test_looked_at_again_an_account_still_broken_is_found_out_every_time(world, tried_first):
    hours = news_server.GIVE_BACK_AFTER.total_seconds() + TIDY_SECONDS
    world.dies("Alpha")
    world.dies("Beta")
    if tried_first:
        # Given back after hours with nothing tried, and dead again.
        world.poll(hours)
        world.dies("Alpha")
        world.dies("Beta")

    for _ in range(3):
        world.poll(hours)
        news_server.look_again(world.conn, now=world.now.isoformat())
        world.restart()
        assert not world.told()

        world.dies("Alpha")
        world.dies("Beta")

        # The first to fail is blamed until the second shows why, as when an account lapses.
        assert world.told() and world.failures() == 1

    world.send("Gamma")
    world.gets_an_article()
    assert world.blocked() == set() and world.failures() == 0


def test_an_account_mended_and_looked_at_stays_well_and_a_dead_release_is_given_up(world):
    world.dies("Alpha")
    world.dies("Beta")
    news_server.look_again(world.conn, now=world.now.isoformat())
    world.restart()
    world.send("Gamma")
    world.gets_an_article()
    assert not world.told() and world.blocked() == set() and world.failures() == 0

    world.dies("Alpha")
    world.dies("Beta")

    assert not world.told()
    assert world.blocked() == {"Alpha.One", "Beta.One"} and world.failures() == 2


def test_a_download_that_finished_between_two_looks_shows_the_account_is_well(world):
    world.dies("Alpha")
    world.dies("Beta")
    ref = state.get_grab(world.conn, world.send("Gamma"))["tracking_id"]
    world.jobs[ref] = replace(world.jobs[ref], status=JobStatus.COMPLETED, in_history=True)
    world.poll(5)
    assert not world.told() and world.blocked() == set()


def test_a_give_up_the_account_brought_about_is_taken_back(world):
    for n in range(state.FAILURE_CAP):
        first = world.dies("Alpha", f"Copy{n}")
    gave_up = "SELECT COUNT(*) FROM engine_wanted_attempts WHERE gave_up_at IS NOT NULL"
    assert world.conn.execute(gave_up).fetchone()[0] == 1
    world.dies("Beta")
    world.send("Gamma")
    world.gets_an_article()
    assert world.conn.execute(gave_up).fetchone()[0] == 0
    assert _unit(world, first) in waiting_units(world.conn)


@pytest.mark.parametrize("log", [False, None], ids=["names no fault", "cannot be read"])
def test_dead_uploads_of_one_title_are_each_blamed_while_the_log(world, log):
    world.refuses = log
    world.dies("Alpha", "One")
    world.dies("Alpha", "Two")
    assert not world.told()
    assert world.blocked() == {"Alpha.One", "Alpha.Two"} and world.failures() == 2


def test_dead_uploads_of_two_titles_are_each_blamed_when_an_article_came_in_between(world):
    world.dies("Alpha")
    world.send("Gamma")
    world.gets_an_article()
    world.dies("Beta")
    assert not world.told()
    assert world.blocked() == {"Alpha.One", "Beta.One"} and world.failures() == 2


def test_a_restart_forgets_neither_the_first_failure_nor_that_the_account_is_at_fault(world):
    world.dies("Alpha")
    world.restart()
    world.dies("Beta")
    assert world.told()
    world.restart()
    world.dies("Gamma")
    assert world.failures() == 1 and not world.may_send()


def test_one_title_alone_blames_the_account_once_the_log_names_a_server_that_fails(world):
    world.refuses = True
    world.dies("Alpha", "One")
    assert world.log_reads == [] and not world.told()
    for copy in ("Two", "Three"):
        world.dies("Alpha", copy)
    assert world.told() and world.failures() == 1 and len(world.log_reads) == 1
    world.send("Gamma")
    world.gets_an_article()
    assert world.blocked() == set() and world.failures() == 0


def test_dead_uploads_of_two_titles_days_apart_are_each_blamed(world):
    world.dies("Alpha")
    world.poll(3 * 86400)
    world.dies("Beta")
    assert not world.told() and world.may_send()
    assert world.blocked() == {"Alpha.One", "Beta.One"} and world.failures() == 2


@pytest.mark.parametrize("log", [False, True], ids=["names no fault", "names a fault"])
def test_what_was_given_back_blames_nothing_until_an_article_got_through_whatever_the_log(
    world, log
):
    world.refuses = log
    world.dies("Alpha")
    world.dies("Beta")
    for _ in range(2):
        world.poll(news_server.GIVE_BACK_AFTER.total_seconds() + TIDY_SECONDS)
        assert world.blocked() == set()
        world.dies("Alpha")
        world.dies("Beta")
        assert world.told() and world.failures() == 0

    world.send("Gamma")
    world.gets_an_article()
    world.dies("Alpha")

    assert not world.told()
    assert world.blocked() == {"Alpha.One"} and world.failures() == 1


def _held(world, title: str) -> int:
    """A download the client stopped listing."""
    grab = world.send(title)
    now = world.now.isoformat()
    state.set_grab_state(world.conn, grab, "downloading", now)
    state.set_grab_state(world.conn, grab, "held", now, error=MISSING, our_fault=True)
    return grab


def test_a_held_download_that_comes_back_failed_while_the_account_is_at_fault_is_not_blamed(world):
    world.dies("Alpha")
    world.dies("Beta")
    grab = _held(world, "Gamma")
    world.fails(grab)
    assert state.get_grab(world.conn, grab)["our_fault"] == 1 and world.failures() == 1


def test_a_held_download_that_comes_back_finished_shows_the_account_is_well(world):
    world.dies("Alpha")
    world.dies("Beta")
    ref = state.get_grab(world.conn, _held(world, "Gamma"))["tracking_id"]
    world.jobs[ref] = replace(world.jobs[ref], status=JobStatus.COMPLETED, in_history=True)
    world.poll(60)
    assert not world.told()


def test_a_clock_set_back_stops_neither_the_tries_nor_the_judging(world):
    world.dies("Alpha")
    world.dies("Beta")
    world.now -= timedelta(days=30)
    assert world.may_send()
    world.poll(60)
    assert world.blocked() == set()  # given back, as after hours with nothing tried

    world.send("Gamma")
    world.gets_an_article()
    world.refuses = True
    world.poll(1)
    world.now -= timedelta(days=30)
    world.poll(1)
    assert not world.told()
    world.poll(STALL_SECONDS)
    assert world.told()


def test_a_release_that_is_dead_again_with_the_account_well_is_blamed(world):
    world.dies("Alpha")
    world.dies("Beta")
    world.send("Gamma")
    world.gets_an_article()

    world.dies("Alpha")
    world.dies("Beta")

    assert not world.told()
    assert world.blocked() == {"Alpha.One", "Beta.One"} and world.failures() == 2


def test_meanwhile_one_download_is_tried_an_hour_and_a_day_apart_while_one_is_there(world):
    world.dies("Alpha")
    world.dies("Beta")
    world.now += news_server.TRY_EVERY - timedelta(seconds=1)
    assert not world.may_send()
    world.now += timedelta(seconds=1)
    assert world.may_send()

    world.send("Gamma")
    world.now += news_server.TRY_EVERY
    assert not world.may_send()
    world.now += news_server.TRY_BESIDE
    assert world.may_send()


def test_with_nothing_left_to_try_what_was_set_aside_is_tried_again(world):
    world.dies("Alpha")
    world.dies("Beta")
    assert world.blocked() == {"Alpha.One", "Beta.One"}
    world.poll(news_server.GIVE_BACK_AFTER.total_seconds() + TIDY_SECONDS)
    assert world.blocked() == set() and len(waiting_units(world.conn)) == 2
    assert world.told()  # nothing got through yet


def test_a_queue_that_stands_still_while_the_server_refuses_tells_the_admin_and_blocks_nothing(
    world,
):
    world.refuses = True
    grab = world.send("Alpha")
    world.poll(1)
    world.poll(STALL_SECONDS - 1)
    assert not world.told() and world.log_reads == []

    world.poll(1)

    assert world.told() and not world.may_send()
    assert world.blocked() == set() and world.failures() == 0
    assert state.get_grab(world.conn, grab)["state"] == "downloading"
    world.gets_an_article()
    assert not world.told() and world.may_send()


def test_the_log_is_read_no_more_than_once_in_ten_minutes_of_standing_still(world):
    world.send("Alpha")
    for _ in range(25):
        world.poll(60)
    assert len(world.log_reads) == 2 and not world.told()


@pytest.mark.parametrize(
    "rounds",
    [
        [{"remaining_bytes": 90}, {"remaining_bytes": 80}, {"remaining_bytes": 70}],
        [{"client_paused": True}] * 3,
        [{"remaining_bytes": 0}] * 3,
    ],
    ids=["it moves", "the client is paused", "only unpacking is left"],
)
def test_the_log_is_not_read_for_a_queue_nothing_keeps_from_downloading(world, rounds):
    world.send("Alpha")
    ((ref, job),) = world.jobs.items()
    for fields in rounds:
        world.jobs[ref] = replace(job, **fields)
        world.poll(STALL_SECONDS)
    assert world.log_reads == []
