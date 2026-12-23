"""An episode's file is a dub nobody asked for and is being replaced, and another show has the same
name: the right copy comes and goes in, though its name does not say whose it is. Searching, taking,
importing and failing are the real ones; only the indexer and the download client are stood in for."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.release.same import release_key
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner
from tests.unit.domain.engine.test_dubbed_files import DANISH, _Dubs, _marked
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NOW

PLAIN = "Harbour.Lights.S01E01.1080p.WEB-DL.H.264-ABC"
#: The one release, posted three times.
POSTS = (PLAIN, PLAIN, f"{PLAIN}-Obfuscated")
#: Neither show's episodes run so, 23 and 55 minutes, so it does not tell whose a video is.
NEITHER = 36
#: How a copy was refused for a dub that was being replaced.
REFUSED = f"{state.MAYBE_OTHER_SHOW}nothing tells it from Harbour Lights (2024), and the episode has a file"


class _Indexer:
    def __init__(self, indexer_id, posts) -> None:
        self.items = [
            NewznabItem(
                title=name, guid=f"post-{n}", link="https://dl.example.invalid/get",
                size=2 * 1024**3 + n * 1024**2, pubdate=NOW - timedelta(hours=3 + n),
                indexer_id=indexer_id, categories=(5040,), grabs=None, tvdbid=None, imdbid=None,
                tmdbid=None, tvmazeid=None,
            )
            for n, name in enumerate(posts)
        ]  # fmt: skip

    def search(self, *_args, **_kw):
        return self.items

    def rss(self, *_args, offset=0, **_kw):
        return self.items[offset:]

    def fetch_nzb(self, _url):
        return b"<nzb>example</nzb>"


class _Client:
    """Every download it is given is there at once."""

    def __init__(self) -> None:
        self.added: list[tuple[str, str]] = []

    def add_nzb(self, _content, name, _category, _priority, tracking_id) -> str:
        self.added.append((tracking_id, name))
        return str(len(self.added))


class _Whole(_Dubs):
    def offer(self, *posts, minutes) -> None:
        """What is on offer from now on, each of whose videos runs *minutes*."""
        [slot] = self.slots()
        self.slot = replace(slot, client=_Indexer(slot.id, posts))
        self.minutes, self.client, self.at, self.done = minutes, _Client(), NOW, 0
        self.grabber = Grabber(
            self.client,
            {slot.id: self.slot},
            self.status,
            connect=lambda: self.conn,
            clock=self.now,
        )
        self.searcher = SearchRunner([self.slot], self.status, self.grabber, clock=self.now)
        self.searcher.start()
        self.runners.append(self.searcher)

    def now(self) -> datetime:
        return self.at

    def _read(self, path):
        what = path.read_bytes().split(b"|")[0]
        return (self.minutes if what == b"new video" else 23) * 60.0

    def _import(self, tracking, name) -> None:
        for old in self.job.iterdir():
            old.unlink()
        (self.job / f"{name}.mkv").write_bytes(f"new video|{tracking}|".encode().ljust(90, b"x"))
        [(grab,)] = self.conn.execute(
            "SELECT id FROM engine_grabs WHERE tracking_id = ?", (tracking,)
        ).fetchall()
        state.set_grab_state(self.conn, grab, "completed", self.at.isoformat())
        job = DownloadJob(
            client_id="1", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
            category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
        )  # fmt: skip
        importer = Importer(
            lambda: self.conn,
            clock=lambda: self.at.isoformat(),
            read=self._read,
            next_release=lambda unit: self.searcher.retry_next(unit, asked=False),
        )
        importer.import_job(job, str(self.job))

    def go_on(self) -> list[str]:
        """Every search that waits runs and every download is imported until nothing more happens.
        Returns the releases that were downloaded."""
        for _ in range(20):
            self.at += timedelta(minutes=1)
            searched = self.searcher.run_next()
            if searched is None and self.done == len(self.client.added):
                break
            for tracking, name in self.client.added[self.done :]:
                self.done += 1
                self.at += timedelta(minutes=1)
                self._import(tracking, name)
        return [name for _, name in self.client.added]

    def fetch(self, *posts, minutes) -> list[str]:
        self.offer(*posts, minutes=minutes)
        search_state.enqueue(self.conn, self.unit, "backlog", ISO)
        return self.go_on()

    def what_is_there(self, n=1) -> str:
        """Whose the episode's file is, by what it holds."""
        file = store.get_episode_file(
            self.conn, store.get_episode(self.conn, self.eps[n - 1])["file_id"]
        )
        return (self.folder(self.old) / file["relative_path"]).read_text().split("|")[0]

    def dub(self, n=1) -> int:
        file = self.tagged(n)
        self.set(file, other_show_state=namesakes.ASKED, other_show_why=namesakes.DUBBED)
        return file

    def refused_before(self, name=PLAIN, *, n=1, post=0, reason=REFUSED, **fields) -> None:
        at = (NOW - timedelta(hours=1) + timedelta(minutes=post)).isoformat()
        grab = state.begin_grab(
            self.conn, tracking_id=f"before-{n}-{post}", kind="tv", title_id=self.old,
            release_title=name, guid=f"post-{post}", now=at,
            **{"origin": "backlog", "episode_ids": [self.eps[n - 1]], **fields},
        )  # fmt: skip
        state.set_grab_state(self.conn, grab, "downloading", at)
        failures.release_failed(self.conn, grab, reason, now=at, next_release=lambda _unit: None)

    def attempts(self):
        row = self.conn.execute(
            "SELECT failures, gave_up_at FROM engine_wanted_attempts WHERE title_id = ?",
            (self.old,),
        ).fetchone()
        return tuple(row)

    def lift(self) -> int:
        return failures.lift_refusals(self.conn, ISO)

    def blocked(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0]


@pytest.fixture
def show(conn, monkeypatch, tmp_path):
    w = _Whole(conn, monkeypatch, tmp_path)
    w.add_newer()
    w.conn.execute("UPDATE engine_series SET original_language = 'en'")
    # Of the season only the first episode is wanted.
    w.conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE series_id = ? AND id != ?",
        (w.old, w.eps[0]),
    )
    w.conn.commit()
    yield w
    for runner in w.runners:
        runner.stop()


# --- The right copy ---------------------------------------------------------


def test_the_right_copy_takes_the_place_of_a_dub_after_one_download(show):
    show.tagged(1)
    assert len(_marked(show)) == 1
    assert namesakes.replace_wrong(show.conn) == 1
    assert show.fetch(*POSTS, minutes=NEITHER) == [PLAIN]
    assert show.what_is_there() == "new video"
    assert show.blocked() == 0


def test_a_dub_never_takes_the_place_of_another(show):
    show.dub()
    assert show.fetch(DANISH.format(1), minutes=23) == []
    # Nor does one that came all the same.
    show.download(DANISH.format(1), "a.mkv", minutes=23, there=23)
    assert show.what_is_there() == "old"


def test_a_copy_that_runs_as_the_other_shows_episode_is_refused_for_a_dub_too(show):
    show.dub()
    assert show.fetch(PLAIN, minutes=55) == [PLAIN]
    assert show.what_is_there() == "old"


@pytest.mark.parametrize(
    "mark",
    [
        {},
        {"other_show_why": namesakes.DUBBED},
        {"other_show_state": namesakes.KEPT, "other_show_why": namesakes.DUBBED},
    ],
    ids=["a good one", "a dub nobody has replaced", "one a person keeps"],
)
def test_a_copy_nothing_tells_of_never_goes_in_for_a_file_that_counts(show, mark):
    show.set(show.video("old", 1), quality_name="HDTV-720p", **mark)
    show.download(PLAIN, "a.mkv", minutes=NEITHER, there=23, origin="upgrade")
    assert show.what_is_there() == "old"
    assert show.lift() == 0


# --- The same release again --------------------------------------------------


def test_a_release_that_was_the_other_shows_is_fetched_once_whoever_posts_it(show):
    show.dub()
    assert show.fetch(*POSTS, minutes=55) == [PLAIN]
    # Nor does the feed take it.
    slots, status = {show.slot.id: show.slot}, show.status
    RssLoop(slots, status, show.grabber, connect=lambda: show.conn, clock=show.now).poll()
    assert len(show.client.added) == 1


@pytest.mark.parametrize(
    "other",
    [
        PLAIN.replace("ABC", "XYZ"),
        PLAIN.replace("1080p", "720p"),
        PLAIN.replace("WEB-DL", "BluRay"),
        PLAIN.replace("S01E01", "2005.S01E01"),
    ],
    ids=["group", "quality", "source", "the show's own year"],
)
def test_another_release_is_fetched_after_one_that_was_the_other_shows(show, other):
    show.dub()
    show.refused_before(
        reason=f"{state.OTHER_SHOW}Harbour Lights (2024), not Harbour Lights (2005)"
    )
    show.offer(PLAIN, other, minutes=23)
    search_state.enqueue(show.conn, show.unit, "backlog", ISO)
    assert show.go_on() == [other]


def test_a_posters_tail_makes_no_other_release():
    one = release_key(PLAIN)
    assert {release_key(PLAIN + tail) for tail in ("-xpost", "-AsRequested", "-Obfuscated")} == {
        one
    }


# --- What was refused for the dub ---------------------------------------------


@pytest.mark.parametrize("before", [3, state.FAILURE_CAP], ids=["three", "given up"])
def test_what_was_refused_for_a_dub_comes_after_a_start_and_a_second_start_lifts_nothing(
    show, before
):
    show.dub()
    for post in range(before):
        show.refused_before(post=post)
    assert (show.attempts()[1] is not None) == (before == state.FAILURE_CAP)
    show.offer(*POSTS, minutes=NEITHER)
    assert show.lift() == before
    assert show.attempts() == (0, None)
    assert show.lift() == 0
    assert show.go_on() == [PLAIN]
    assert show.what_is_there() == "new video"
    assert show.lift() == 0


def test_a_lifted_release_that_is_refused_again_stays_refused(show):
    show.dub()
    show.refused_before()
    show.offer(*POSTS, minutes=55)
    assert show.lift() == 1
    assert show.go_on() == [PLAIN]
    assert show.lift() == 0
    assert show.go_on() == [PLAIN]


def test_a_refusal_is_lifted_only_once_its_file_is_replaced(show):
    file = show.tagged(1)
    show.refused_before()
    assert show.lift() == 0
    show.set(file, other_show_state=namesakes.ASKED, other_show_why=namesakes.DUBBED)
    assert show.lift() == 1


def test_a_refusal_for_a_good_file_beside_the_dub_is_not_lifted(show):
    """The download for both would be refused for that one again."""
    show.dub()
    show.video("old", 2)
    show.refused_before(episode_ids=show.eps[:2])
    assert show.lift() == 0


@pytest.mark.parametrize(
    "reason",
    [
        state.REFUSED,
        f"{state.MAYBE_OTHER_SHOW}it runs 55 minutes, and the file there 23",
        f"{state.MAYBE_OTHER_SHOW}{state.FILE_STAYS}a person keeps it",
        f"{failures.NOTHING_TO_IMPORT}: it runs 55 minutes, not the 23 listed",
        failures.NOT_A_VIDEO,
    ],
)
def test_no_other_refusal_is_lifted(show, reason):
    show.dub()
    show.refused_before(reason=reason)
    show.refused_before(post=1)
    assert show.lift() == 1
    assert show.attempts()[0] == 1
    assert [r[0] for r in show.conn.execute("SELECT reason FROM engine_blocklist")] == [reason]


def test_failures_set_back_since_are_not_taken_off_twice(show):
    show.dub()
    show.refused_before()
    state.reset_attempts(show.conn, "tv", show.old, ISO, season_number=1)
    state.record_failure(show.conn, "tv", show.old, ISO, season_number=1)
    assert show.lift() == 1
    assert show.attempts()[0] == 1


def test_only_what_is_being_replaced_is_lifted_and_that_is_a_few_files_at_a_time(show):
    show.conn.execute("UPDATE engine_episodes SET monitored = 1")
    for n in range(5, 21):
        show.eps.append(
            store.add_episode(
                show.conn, show.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-21"
            )
        )
    for n in range(1, 21):
        show.tagged(n)
        name = PLAIN.replace("E01", f"E{n:02d}")
        show.refused_before(name, n=n, post=n, origin="upgrade")
    assert len(_marked(show)) == 20
    for _start in range(3):
        namesakes.replace_wrong(show.conn)
        show.lift()
        assert show.blocked() == 20 - namesakes.AT_ONCE
    waiting = show.conn.execute(
        "SELECT kind, title_id, season_number FROM engine_search_jobs WHERE started_at IS NULL"
    ).fetchall()
    assert [Unit(*row) for row in waiting] == [show.unit]
