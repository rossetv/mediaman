"""An episode's file is a dub nobody asked for and is being replaced, and another show has the same
name: the right copy comes and goes in, though its name does not say whose it is. Searching, taking,
importing and failing are the real ones; only the indexer and the download client are stood in for."""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import pairwise

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import ticker
from mediaman.domain.engine.release.same import release_key
from mediaman.domain.engine.search.context import load_context
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner
from tests.helpers.status_store import InMemoryStatusStore
from tests.unit.domain.engine.test_dubbed_files import DANISH, _Dubs, _marked
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NOW

PLAIN = "Harbour.Lights.S01E01.1080p.WEB-DL.H.264-ABC"
#: The one release, posted three times.
POSTS = (PLAIN, PLAIN, f"{PLAIN}-Obfuscated")
#: Neither show's episodes run so, 23 and 55 minutes, so it does not tell whose a video is.
NEITHER = 36
MINUTE = timedelta(minutes=1)
#: How a copy was refused for a dub that was being replaced.
REFUSED = f"{state.MAYBE_OTHER_SHOW}nothing tells it from Harbour Lights (2024), and the episode has a file"


#: Where a name says it holds the season: "S01", or its first and last episode.
_PACK = re.compile(r"\.S01(E01-E\d+)?\.")


def _size(name) -> int:
    # A season pack at one episode's size is passed over as too small for how long it runs.
    return (4 if _PACK.search(name) else 1) * 2 * 1024**3


class _Indexer:
    def __init__(self, indexer_id, posts) -> None:
        self.items = [
            NewznabItem(
                title=name, guid=f"post-{n}", link="https://dl.example.invalid/get",
                size=_size(name) + n * 1024**2, pubdate=NOW - timedelta(hours=3 + n),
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
        """What is on offer from now on, each of whose videos runs *minutes*, or as long as a dict
        of them says."""
        [slot] = self.slots()
        self.slot = replace(slot, client=_Indexer(slot.id, posts))
        self.minutes, self.client, self.at, self.done = minutes, _Client(), NOW, 0
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=self.now)
        self.steps, self.took, self.times = [], {}, {"search": 0}
        self.grabber = Grabber(
            self.client,
            {slot.id: self.slot},
            self.status,
            connect=lambda: self.conn,
            clock=self.now,
            pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _s: None),
        )
        self.searcher = SearchRunner([self.slot], self.status, self.grabber, clock=self.now)
        self.searcher.start()
        self.runners.append(self.searcher)

    def now(self) -> datetime:
        return self.at

    def _read(self, path):
        what, whose, *_ = path.read_text().split("|")
        if what != "new video":
            return 23 * 60.0
        return (self.minutes[whose] if isinstance(self.minutes, dict) else self.minutes) * 60.0

    def _import(self, tracking, name) -> None:
        for old in self.job.iterdir():
            old.unlink()
        inside = [name]
        if pack := _PACK.search(name):
            inside = [name.replace(pack[0], f".S01E{n:02d}.") for n in range(1, len(self.eps) + 1)]
        for file in inside:
            (self.job / f"{file}.mkv").write_bytes(f"new video|{name}|".encode().ljust(150, b"x"))
        [(grab,)] = self.conn.execute(
            "SELECT id FROM engine_grabs WHERE tracking_id = ?", (tracking,)
        ).fetchall()
        if state.get_grab(self.conn, grab)["state"] == "cancelled":
            return  # stopped for others of its group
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
        for _ in range(60):
            self.at += timedelta(minutes=1)
            searched = self.searcher.run_next()
            if searched is None and self.done == len(self.client.added):
                break
            for tracking, name in self.client.added[self.done :]:
                self.done += 1
                self.at += timedelta(minutes=1)
                self._import(tracking, name)
        return [name for _, name in self.client.added]

    def turn(self) -> None:
        """What the engine does before it queues searches."""
        failures.recount_give_ups(self.conn, self.at.isoformat())
        namesakes.replace_wrong(self.conn, self.at.isoformat())
        failures.lift_refusals(self.conn, self.at.isoformat())

    def tick(self) -> None:
        self._step("turn", self.turn)
        self._step("queue", lambda: ticker.queue_due(self.conn, self.at))

    def go_on_once(self) -> int:
        """Searches run until none waits, then what is under way is imported, one after another.
        Returns how many were under way at most."""
        most = 0
        while self._step("search", self.searcher.run_next) or self.done < len(self.client.added):
            [(under_way,)] = self.conn.execute(
                "SELECT COUNT(*) FROM engine_grab_items WHERE active = 1"
            ).fetchall()
            most = max(most, under_way)
            if self.done < len(self.client.added):
                self.done += 1
                sent = self.client.added[self.done - 1]
                self._step(sent[1], lambda sent=sent: self._import(*sent))
        return most

    def _step(self, what, do):
        """*do*, timed and kept among the steps; no show is to need this many."""
        began = time.perf_counter()
        came = do()
        took = time.perf_counter() - began
        if came or what != "search":
            self.steps.append((str(self.at), what, came))
        kind = what if what in ("search", "turn", "queue") else "import"
        self.took[kind] = self.took.get(kind, 0) + took
        self.times[kind] = self.times.get(kind, 0) + 1
        if len(self.client.added) > 400:
            raise AssertionError(self.table())
        return came

    def table(self) -> str:
        names = [name for _, name in self.client.added]
        each = Counter(re.findall(r"S\d+E\d+", name)[0] for name in names)
        [(marked,)] = self.conn.execute(
            f"SELECT COUNT(*) FROM ({namesakes.NOT_THERE_SQL})"
        ).fetchall()
        took = {k: (self.times[k], round(t / self.times[k], 4)) for k, t in self.took.items()}
        lines = [
            f"TABLE {self.at}: downloads {len(names)}, most for one {each.most_common(1)},"
            f" releases more than once {[n for n, c in Counter(names).items() if c > 1]},"
            f" marked {marked}, times and seconds each {took}",
            f"  searches that asked an indexer, by season and day: {self.asked()}",
            *(f"  TURNED DOWN {tuple(row)}" for row in self.turned_down()),
            *(f"  STEP {step}" for step in self.steps[-20:]),
        ]
        return "\n".join(lines)

    def asked(self) -> dict:
        """How many searches of each season asked an indexer on each day."""
        return Counter(
            (season, started[:10])
            for season, started in self.conn.execute(
                "SELECT season_number, started_at FROM engine_search_jobs"
                " WHERE outcome IN ('grabbed', 'grab_failed', 'none_found', 'none_taken')"
            )
        )

    def turned_down(self):
        return self.conn.execute(
            "SELECT COALESCE(c.rejection, 'taken'), COUNT(*), MIN(c.release_title)"
            " FROM engine_release_candidates c GROUP BY 1 ORDER BY 2 DESC LIMIT 12"
        ).fetchall()

    def play(self, days, comes=lambda: False) -> int:
        """The engine goes on for so many *days*, or until what is waited for *comes*. Returns how
        many days that took."""
        self.most_failures = 0
        for look in range(4 * days):
            self.at += timedelta(hours=6)
            self.tick()
            while self.searcher.run_next() or self.done < len(self.client.added):
                if self.done < len(self.client.added):
                    self.done += 1
                    self._import(*self.client.added[self.done - 1])
                    [(failed,)] = self.conn.execute(
                        "SELECT COALESCE(MAX(failures), 0) FROM engine_wanted_attempts"
                    ).fetchall()
                    self.most_failures = max(self.most_failures, failed)
            if comes():
                return look // 4 + 1
        return days

    def came(self, n=1) -> bool:
        file = store.get_episode(self.conn, self.eps[n - 1])["file_id"]
        return file is not None and self.what_is_there(n) == "new video"

    def is_new(self, at) -> bool:
        """Whether the file of the season and number *at* is one that was downloaded."""
        file = store.get_episode(self.conn, self.ids[at])["file_id"]
        if file is None:
            return False
        path = store.get_episode_file(self.conn, file)["relative_path"]
        return (self.folder(self.old) / path).read_text().startswith("new video")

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

    def dub(self, n=1, file=None) -> int:
        file = file or self.tagged(n)
        self.set(file, other_show_state=namesakes.ASKED, other_show_why=namesakes.DUBBED)
        return file

    def refused_before(self, name=PLAIN, *, n=1, post=0, reason=REFUSED, **fields) -> None:
        at = (NOW - timedelta(days=9) + timedelta(minutes=post)).isoformat()
        grab = state.begin_grab(
            self.conn, tracking_id=f"before-{n}-{post}", kind="tv", title_id=self.old,
            release_title=name, guid=f"post-{post}", now=at,
            **{"origin": "backlog", "episode_ids": self.eps[n - 1 : n], **fields},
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


@pytest.mark.parametrize(("size", "blocked"), [(2 * 1024**3 + 1024, True), (3 * 1024**3, False)])
def test_without_a_group_only_a_post_of_about_the_size_is_the_same_release(show, size, blocked):
    name = "Harbour.Lights.S01E01.1080p.WEB-DL"
    state.add_blocklist(
        show.conn, "tv", show.old, name, ISO, guid="else", size_bytes=2 * 1024**3,
        reason=f"{state.OTHER_SHOW}Harbour Lights (2024), not Harbour Lights (2005)",
    )  # fmt: skip
    show.offer(name, minutes=23)
    [item] = show.slot.client.items
    ctx = load_context(show.conn, show.unit, NOW)
    bad = failures.bad_uploads(show.conn, "tv", show.old)
    candidate = build_candidate(replace(item, size=size), ctx)
    assert failures.is_blocked(show.conn, ctx, candidate, bad) is blocked


# --- What was refused for the dub ---------------------------------------------


@pytest.mark.parametrize("before", [3, state.FAILURE_CAP], ids=["three", "given up"])
def test_what_was_refused_for_a_dub_comes_after_a_start_and_a_second_start_lifts_nothing(
    show, before
):
    file = show.tagged(1)
    for post in range(before):
        show.refused_before(post=post)
    show.dub(file=file)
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
    show.dub(file=file)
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
    file = show.tagged(1)
    show.refused_before(reason=reason)
    show.refused_before(post=1)
    show.dub(file=file)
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


def test_what_was_refused_for_a_file_that_is_gone_since_comes_and_is_lifted_once(show):
    file = show.video("old", 1)
    show.refused_before()
    assert show.lift() == 0
    show.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (file,))
    show.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (file,))
    show.conn.commit()
    show.offer(*POSTS, minutes=55)
    assert show.lift() == 1
    # It proves to be the other show's, and stays refused for that.
    assert show.go_on() == [PLAIN]
    assert show.lift() == 0
    assert show.go_on() == [PLAIN]


@pytest.fixture
def eight(show):
    """A season of eight files, for each of which the right copy was refused."""
    show.conn.execute("UPDATE engine_episodes SET monitored = 1")
    show.conn.commit()
    for n in range(5, 9):
        show.eps.append(
            store.add_episode(
                show.conn, show.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-21"
            )
        )
    show.names = [PLAIN.replace("E01", f"E{n:02d}") for n in range(1, 9)]
    for n, name in enumerate(show.names, 1):
        show.refused_before(name, n=n, post=n, origin="upgrade")
    return show


def test_eight_dubs_go_five_at_a_time_for_one_download_each(eight):
    for n in range(1, 9):
        eight.tagged(n)
    assert len(_marked(eight)) == 8
    eight.offer(*eight.names, minutes=NEITHER)
    for new, came in ((5, 5), (3, 8)):
        assert namesakes.replace_wrong(eight.conn) == new
        # As after a start in the middle of it.
        assert namesakes.replace_wrong(eight.conn) == 0
        assert (eight.lift(), eight.lift()) == (new, 0)
        assert sorted(eight.go_on()) == eight.names[:came]
    assert {eight.what_is_there(n) for n in range(1, 9)} == {"new video"}
    assert eight.blocked() == 0


def test_an_episode_is_left_after_three_wrong_copies_and_only_a_new_post_is_tried(show):
    show.dub()
    wrong = [PLAIN.replace("ABC", f"WR{n}") for n in range(6)]
    show.offer(*wrong, minutes=55)
    show.turn()
    assert len(show.go_on()) == namesakes.TRIES
    # What is offered already is not taken by a later search, and what is posted since is.
    late = PLAIN.replace("ABC", "LATE")
    show.slot.client.items += [
        replace(show.slot.client.items[0], title=late, guid="late", pubdate=show.at + MINUTE)
    ]
    show.at += 2 * MINUTE
    show.minutes = {late: 23}
    search_state.enqueue(show.conn, show.unit, "backlog", show.at.isoformat())
    assert show.go_on()[namesakes.TRIES :] == [late]
    assert show.what_is_there() == "new video"


def test_a_person_who_asks_again_has_the_same_posts_tried_again(show):
    show.dub()
    show.offer(*(PLAIN.replace("ABC", f"WR{n}") for n in range(6)), minutes=55)
    show.turn()
    assert len(show.go_on()) == 3
    with state.own_transaction(show.conn):
        state.count_anew(show.conn, show.old, 1, show.at.isoformat())
    search_state.enqueue(show.conn, show.unit, "backlog", show.at.isoformat())
    assert len(show.go_on()) == 6


def test_a_give_up_that_dead_posts_made_is_taken_back_once_and_one_that_was_earned_is_not(show):
    for post in range(state.FAILURE_CAP):
        show.refused_before(f"{PLAIN}{post}", post=post, reason="deleted HEALTH; par FAILURE")
    film = store.add_movie(show.conn, tmdb_id=77, title="Quiet Orchard", now=ISO)
    for post in range(state.FAILURE_CAP):
        grab = state.begin_grab(
            show.conn, tracking_id=f"film-{post}", kind="movie", title_id=film, origin="backlog",
            release_title=f"Quiet.Orchard.{post}", now=ISO, movie_id=film,
        )  # fmt: skip
        state.set_grab_state(show.conn, grab, "downloading", ISO)
        failures.release_failed(
            show.conn, grab, failures.NOT_A_VIDEO, now=ISO, next_release=lambda _unit: None
        )
    assert failures.recount_give_ups(show.conn, ISO) == 1
    assert show.attempts() == (0, None)
    assert state.given_up_items(show.conn, "movie", film) == {film}
    show.conn.execute("UPDATE engine_wanted_attempts SET gave_up_at = ?", (ISO,))
    show.conn.commit()
    assert failures.recount_give_ups(show.conn, ISO) == 0


# --- A whole show of wrong files ------------------------------------------------


def _whole_show(show, seasons, marked):
    """*seasons* of seven, in each more wrong copies than a season was once allowed, and *marked*
    files that were all being replaced at once. The last episode of all has no file, and one season
    gave up over dead posts."""
    show.conn.execute("UPDATE engine_episodes SET monitored = 1")
    show.conn.commit()
    ids = {(1, n): e for n, e in enumerate(show.eps, 1)}
    for s in range(1, seasons + 1):
        for n in range(1, 8):
            if (s, n) not in ids:
                ids[s, n] = store.add_episode(
                    show.conn, show.old, s, n, title=f"Tide {s} {n}", air_date_utc="2005-03-21"
                )
                store.add_episode(
                    show.conn, show.new, s, n, title=f"Wave {s} {n}", air_date_utc="2024-03-21"
                )
    show.ids, at = ids, sorted(ids)
    for i, (s, n) in enumerate(at[:-1]):
        file = show.video("old", n, season=s)
        if i < marked:
            mark = ("asked", "lacks") if i % 3 else ("again", "taken")
            show.set(file, other_show_state=mark[0], other_show_why=mark[1])
    why = f"{state.MAYBE_OTHER_SHOW}it runs 55 minutes, as Harbour Lights (2024) does"
    post = 1000  # none of what is on offer
    for s in range(1, seasons + 1):
        for k in range(12):
            post += 1
            show.refused_before(
                f"Harbour.Lights.S{s:02d}E{k % 7 + 1:02d}.720p.WEB.H264-B{s}X{k}",
                n=s, post=post, reason=why, origin="upgrade", episode_ids=[ids[s, k % 7 + 1]],
            )  # fmt: skip
    for k in range(state.FAILURE_CAP):
        show.refused_before(
            f"Harbour.Lights.S02E01.720p.WEB.H264-D{k}", post=2000 + k, reason="deleted HEALTH",
            episode_ids=[ids[2, 1]],
        )  # fmt: skip
    show.refused_before(
        f"Harbour.Lights.S{seasons:02d}E07.1080p.WEB.H264-NIL", post=3000,
        reason=failures.NOTHING_TO_IMPORT, episode_ids=[ids[at[-1]]],
    )  # fmt: skip
    return at[:marked], at[-1]


@pytest.mark.parametrize(("seasons", "marked"), [(2, 10), (3, 20)])
def test_a_show_of_wrong_files_gets_every_right_copy_five_at_a_time(show, seasons, marked):
    """A right copy is on offer for a third of them, behind a wrong one for half of those, four wrong
    ones for a third and none for the rest."""
    files, missing = _whole_show(show, seasons, marked)
    last = f"Harbour.Lights.S{missing[0]:02d}E{missing[1]:02d}.1080p.WEB.H264-GOOD"
    minutes, right, both, wrong = {last: 23}, {missing}, 0, 0
    for i, (s, n) in enumerate(files):
        name = f"Harbour.Lights.S{s:02d}E{n:02d}"
        if i % 3 == 0:
            right.add((s, n))
            minutes[f"{name}.1080p.WEB.H264-GOOD"] = 23
            if i % 6 == 0:
                both += 1
                minutes[f"{name}.2160p.WEB.H265-ONE{i}"] = 55
        elif i % 3 == 1:
            wrong += 1
            minutes |= {f"{name}.1080p.WEB.H264-W{i}X{k}": 55 for k in range(4)}
    show.offer(*minutes, minutes=minutes)

    most, here = 0, set()
    for look in range(12 * 4):
        show.at += 120 * MINUTE
        show.tick()
        most = max(most, show.go_on_once())
        here = {at for at in show.ids if show.is_new(at)}
        if look % 12 == 11 or here >= right:
            print(
                f"DAY {look // 12 + 1}: right {len(here)} of {len(right)}; {show.table()}",
                flush=True,
            )
        if here >= right:
            break

    each = Counter(re.findall(r"S\d+E\d+", name)[0] for _, name in show.client.added)
    assert here == right, show.table()
    assert most <= namesakes.AT_ONCE + 1, show.table()  # one is the episode with no file
    assert max(each.values()) <= namesakes.TRIES, show.table()
    assert len(show.client.added) <= len(right) + both + wrong * namesakes.TRIES, show.table()


# --- Rounds -----------------------------------------------------------------------


def _wrong(name, count) -> dict:
    """So many wrong copies, each of a group of its own and better than the right one."""
    return {name.replace("1080p", "2160p").replace("ABC", f"WR{k}"): 55 for k in range(count)}


PACK = PLAIN.replace("S01E01", "S01")


def _season(show, files) -> None:
    """Both shows have so many episodes, and all of the older one's are wanted."""
    show.conn.execute("UPDATE engine_episodes SET monitored = 1 WHERE series_id = ?", (show.old,))
    show.conn.commit()
    for n in range(len(show.eps) + 1, files + 1):
        show.eps.append(
            store.add_episode(
                show.conn, show.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-21"
            )
        )
        store.add_episode(show.conn, show.new, 1, n, title=f"Wave {n}", air_date_utc="2024-03-21")


def test_three_wrong_packs_of_a_season_are_fetched_a_week_and_the_right_one_behind_them_comes(show):
    _season(show, 12)
    for n in range(1, 13):
        show.dub(n)
    offered = {**_wrong(PACK, 7), PACK: 23}
    show.offer(*offered, minutes=offered)
    show.play(6)
    assert len(show.client.added) == namesakes.TRIES
    show.play(16, comes=show.came)
    assert all(show.came(n) for n in range(1, 13))
    assert len(show.client.added) == 8


def test_wrong_upgrades_of_long_ago_open_a_season_to_no_more_packs(show):
    """They were for an episode with a good file, and the wrong packs since for the others alone."""
    _season(show, 4)
    since = (NOW - timedelta(days=90)).isoformat()
    show.set(show.video("old", 1), quality_name="HDTV-720p", added_at=since)
    for n in range(2, 5):
        show.set(show.dub(n), added_at=since)
    why = f"{state.MAYBE_OTHER_SHOW}it runs 55 minutes, as Harbour Lights (2024) does"
    day = 24 * 60
    for k in range(namesakes.TRIES):
        show.refused_before(f"{PLAIN}{k}", post=k - 50 * day, reason=why, origin="upgrade")
        show.refused_before(f"{PACK}{k}", post=k + 8 * day, reason=why, episode_ids=show.eps[1:])
    show.offer(PACK, minutes=55)
    [item] = show.slot.client.items
    ctx = load_context(show.conn, show.unit, NOW)
    bad = failures.bad_uploads(show.conn, "tv", show.old)

    def refused(posted) -> bool:
        pack = build_candidate(replace(item, pubdate=posted), ctx)
        return failures.is_blocked(show.conn, ctx, pack, bad)

    assert refused(NOW - timedelta(days=2)) and not refused(NOW)


def test_a_season_named_by_its_first_and_last_episode_counts_as_a_pack(show):
    _season(show, 12)
    for n in range(1, 13):
        show.dub(n)
    offered = _wrong(PACK.replace("S01", "S01E01-E12"), 10)
    show.offer(*offered, minutes=offered)
    show.play(4)
    assert len(show.client.added) == namesakes.TRIES


def test_the_right_copy_of_a_season_named_by_its_first_and_last_episode_comes(show):
    _season(show, 12)
    for n in range(1, 13):
        show.dub(n)
    right = PACK.replace("S01", "S01E01-E12")
    assert show.fetch(right, minutes=23) == [right]
    assert all(show.came(n) for n in range(1, 13))


def test_an_episode_whose_file_went_is_not_shut_by_the_wrong_copies_it_had(show):
    file = show.dub()
    offered = {**_wrong(PLAIN, 9), PLAIN: 23}
    show.offer(*offered, minutes=offered)
    show.play(16)
    assert len(show.client.added) == 9 and not show.came()
    path = store.get_episode_file(show.conn, file)["relative_path"]
    (show.folder(show.old) / path).unlink()
    show.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (file,))
    show.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (file,))
    show.conn.commit()
    show.play(9, comes=show.came)
    assert show.came()


def test_wrong_packs_for_a_missing_episode_beside_marked_files_count_and_its_own_copy_comes(show):
    _season(show, 4)
    for n in range(2, 5):
        show.dub(n)
    offered = {**_wrong(PACK, 9), PLAIN: 23}
    show.offer(*offered, minutes=offered)
    show.play(9, comes=show.came)
    assert show.came()
    wrong = [name for _, name in show.client.added if name != PLAIN]
    assert 1 <= len(wrong) <= 2 * namesakes.TRIES
    assert show.most_failures == min(len(wrong), namesakes.TRIES)


def test_an_episode_that_gave_up_still_gets_the_right_copy_a_week_later_and_one_mail(show):
    offered = {**_wrong(PLAIN, 8), PLAIN: 23}
    show.offer(*offered, minutes=offered)
    show.play(6)
    assert len(show.client.added) == state.FAILURE_CAP and show.attempts()[1] is not None
    show.play(9, comes=show.came)
    assert show.came()
    [(told,)] = show.conn.execute("SELECT COUNT(*) FROM engine_events WHERE kind = 'gave_up'")
    assert told == 1


def test_a_season_that_gave_up_over_a_missing_episode_still_gets_its_wrong_files_replaced(show):
    _season(show, 6)
    for n in range(2, 7):
        show.dub(n)
    right = {PLAIN.replace("E01", f"E{n:02d}"): 23 for n in range(2, 7)}
    offered = {**_wrong(PLAIN, 12), **{n.replace("S01E01", "S01"): 55 for n in _wrong(PLAIN, 3)}}
    show.offer(*offered, minutes=offered)
    show.play(6)
    assert show.attempts()[1] is not None
    # The right copies are posted only now, as those of a season that has given up.
    show.minutes |= right
    show.slot.client.items += [
        replace(show.slot.client.items[0], title=name, guid=name, pubdate=show.at + MINUTE)
        for name in right
    ]
    show.play(8, comes=lambda: all(show.came(n) for n in range(2, 7)))
    assert all(show.came(n) for n in range(2, 7))


def test_a_missing_episode_waits_no_longer_than_a_week_whatever_its_season_does(show):
    _season(show, 7)
    offered = {**_wrong(PLAIN, 10), PLAIN: 23}
    for n in range(2, 8):
        show.dub(n)
        offered |= _wrong(PLAIN.replace("E01", f"E{n:02d}"), 12)
    show.offer(*offered, minutes=offered)
    tries = []

    def looks() -> bool:
        mine = sum("S01E01" in name for _, name in show.client.added)
        if mine > len(tries):
            tries.extend([show.at] * (mine - len(tries)))
        return show.came()

    show.play(30, comes=looks)
    assert show.came()
    gaps = [b - a for a, b in pairwise(tries)]
    assert max(gaps) <= namesakes.REST + timedelta(hours=6)


def test_a_press_opens_a_season_without_files_to_packs_again(show):
    _season(show, 4)
    offered = _wrong(PACK, 9)
    show.offer(*offered, minutes=offered)
    show.play(3)
    assert len(show.client.added) == namesakes.TRIES
    # What a press does before its search.
    with state.own_transaction(show.conn):
        state.count_anew(show.conn, show.old, 1, show.at.isoformat())
    search_state.enqueue(show.conn, show.unit, "press", show.at.isoformat())
    show.go_on()
    assert len(show.client.added) == 2 * namesakes.TRIES
