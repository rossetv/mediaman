"""A test of the whole engine path on one small release: search, grab, download, import, tidy.

The run finds the smallest release of a title the admin names that is under SIZE_CAP, sends it
to NZBGet in its own category, waits for the download, places its video in a fresh folder of
its own outside every library, then removes the NZBGet job, the folder it made and, when it is
plainly the test's own, NZBGet's download folder. A release that cannot be fetched, sent or
finished is cleared away and the next smallest one tried, TRIES in all. What a restart cuts short
is cleared by ``clear_leftovers``.

It writes no database row: whatever it needs from the database is read beforehand and handed
in as a ``Setup``, the indexers are asked with no status store, and the NZB is fetched without
counting a grab. Its state lives in memory only, one run at a time. Step texts are written
here, never taken from an exception or a remote answer, so they hold no address, key or path.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, cast

from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    DownloadLoginError,
    DownloadNoAnswerError,
    DownloadRefusedError,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.specs import faults
from mediaman.domain.engine.decide.types import Candidate
from mediaman.domain.engine.grab.nzb_fetch import NzbSource
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.importing.select import (
    GrabMatch,
    JobTooLarge,
    UnsafeJobPath,
    select_files,
    video_files,
)
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.indexers.newznab import NewznabError, SearchKind
from mediaman.domain.engine.indexers.search import (
    IndexerSlot,
    SearchHit,
    SearchRequest,
    SearchResult,
    search_all,
)
from mediaman.domain.engine.release.parse_movie import normalise_title
from mediaman.domain.engine.release.parse_tv import normalize_title
from mediaman.domain.engine.release.parsed import parse_release, unfit_after
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.platform.http import SafeHTTPError

logger = logging.getLogger(__name__)

#: The NZBGet category every test download goes to.
CATEGORY = "mm-test"
#: What the name of a test run's folder in the data folder starts with.
FOLDER_PREFIX = "engine-test-"
#: The largest release a test may fetch.
SIZE_CAP = 200 * 1024 * 1024
#: A post smaller than this is no video, whatever quality its name gives.
_SMALLEST = 10 * 1024 * 1024
#: How many releases a run tries while each one fails in a way another may not.
TRIES = 3
#: The episodes a show is searched by when its name alone finds nothing small enough.
_EARLY_EPISODES = ((1, 1), (1, 2), (2, 1))
#: Words of a name that make it a sample or subtitles, whatever its size.
_NOT_THE_VIDEO = frozenset({"sample", "srt", "vobsub", "vobsubs", "subtitle", "subtitles"})
#: How long a whole run may take before it gives up.
RUN_TIMEOUT_S = 30 * 60
#: How often NZBGet is asked how the download is going.
POLL_S = 3.0
#: How many finished runs are kept to be read back.
_KEPT = 5

StepState = Literal["pending", "running", "ok", "problem"]
Kind = Literal["movie", "tv"]
#: What became of NZBGet's download folder; "unseen" when mediaman cannot tell.
Folder = Literal["removed", "gone", "left", "unseen"]

FIND, SEND, DOWNLOAD, IMPORT, CLEAN = range(5)
_STEP_NAMES = (
    "Find a small one",
    "Send it to NZBGet",
    "Download it",
    "File it in a test folder",
    "Clear it all away",
)

#: How an upload whose articles are gone is told.
_DAMAGED = "was damaged"

_LOGIN_REFUSED = (
    "NZBGet turned this login away. Check its user name and password in Settings, Downloading."
)

_TRANSFER_WORDS = {
    Failure.NO_ROOM: "There is not enough free space for the test folder.",
    Failure.PERMISSION_DENIED: "mediaman may not read the download or write the test folder.",
    Failure.SOURCE_VANISHED: "The downloaded file went away before it could be imported.",
    Failure.VERIFY_FAILED: "The imported copy did not match the download.",
}


@dataclass(frozen=True)
class Setup:
    """Everything a run needs, read from the settings before it starts."""

    title: str
    kind: Kind
    indexers: Sequence[IndexerSlot]
    client: DownloadClient
    mapper: PathMapper
    #: Folders that hold the owner's media: the test folder may not be in, at or above one,
    #: and a download folder is removed only outside them, bar their incoming folders.
    roots: Sequence[str]
    #: Where the test folder is made, inside a fresh folder of its own.
    work_dir: str


@dataclass
class Step:
    name: str
    state: StepState = "pending"
    text: str = ""


#: Why a run that ended did not work, for the page to put in its own words.
Code = Literal[
    "no_indexer_answered",
    "nothing_small",
    "not_handed_over",
    "nzbget_unreachable",
    "nzbget_refused",
    "news_server",
    "bad_uploads",
    "disk_full",
    "not_moved",
    "not_seen",
    "not_writable",
    "too_long",
    "left_behind",
    "other",
]

_TRANSFER_CODES: dict[Failure, Code] = {
    Failure.NO_ROOM: "disk_full",
    Failure.PERMISSION_DENIED: "not_writable",
    Failure.SOURCE_VANISHED: "not_seen",
}


class _Stop(Exception):
    """A step met a problem its text already says; the run goes on to clean up."""


class _TryNext(Exception):
    """This release failed at *step*, but another may work. *why* ends "The upload ..."."""

    def __init__(
        self,
        step: int,
        why: str,
        advice: str = "Another title may work.",
        *,
        nothing_came: bool = False,
        code: Code = "bad_uploads",
    ) -> None:
        super().__init__(why)
        self.step, self.why, self.advice, self.nothing_came = step, why, advice, nothing_came
        self.code = code


def _why_failed(job: DownloadJob) -> _TryNext:
    said = job.message.split("; ")
    if "unpack PASSWORD" in said:
        return _TryNext(DOWNLOAD, "needs a password")
    if "deleted HEALTH" in said:
        return _TryNext(
            DOWNLOAD,
            _DAMAGED,
            "Dead uploads are common, so another title may work.",
            nothing_came=job.nothing_downloaded,
        )
    if any(part.startswith("par ") for part in said):
        return _TryNext(DOWNLOAD, "could not be repaired")
    if any(part.startswith("unpack ") for part in said):
        return _TryNext(
            DOWNLOAD, "could not be unpacked", "NZBGet's Messages say why; another title may work."
        )
    return _TryNext(DOWNLOAD, "could not be finished")


def _all_failed(failed: Sequence[_TryNext]) -> tuple[Code, str]:
    """What to say when the last release there is to try has failed too."""
    last = failed[-1]
    damaged = all(f.why == _DAMAGED for f in failed)
    # One upload gone is a dead upload; only different ones all gone point at the account.
    if len(failed) > 1 and damaged and all(f.nothing_came for f in failed):
        return "news_server", (
            "Not one article of any upload tried could be downloaded, so your news server account "
            "may be at fault. In NZBGet, look at Messages, and check the server's address, login "
            "and subscription under Settings, News-Servers."
        )
    if len(failed) == 1:
        said = f"The upload {last.why}, and no other small release was found. {last.advice}"
    elif damaged:
        said = f"All {len(failed)} uploads tried were damaged. {last.advice}"
    else:
        said = (
            f"None of the {len(failed)} uploads tried worked; the last one {last.why}. "
            f"{last.advice}"
        )
    return last.code, said


def _real(path: str) -> str:
    return os.path.realpath(path)


def _inside(path: str, root: str) -> bool:
    return os.path.commonpath([path, root]) == root


def _overlaps(path: str, roots: Sequence[str]) -> bool:
    """Whether *path* is a root, inside one, or holds one."""
    real = _real(path)
    for root in roots:
        r = _real(root)
        if _inside(real, r) or _inside(r, real):
            return True
    return False


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"[a-z0-9]+", text.lower()))


def _fits(hit: SearchHit, title: str, kind: Kind) -> bool:
    """Whether the release is of *title* and a video the engine would take of some title."""
    parsed = parse_release(hit.item.title, kind)
    if parsed.unparsed or faults(Candidate(hit.item, hit.priority, parsed)):
        return False
    # Beyond the engine's own rules, which let an episode be titled "Trailer": another small
    # release is as good for a test.
    if (
        parsed.quality == UNKNOWN
        or unfit_after(replace(parsed, series=None), parsed.title)
        or _NOT_THE_VIDEO & (_words(hit.item.title) - _words(parsed.title)).keys()
    ):
        return False
    if parsed.movie is not None:
        names: tuple[str, ...] = (parsed.movie.title, *parsed.movie.alternative_titles)
        normalise: Callable[[str], str] = normalise_title
        year = parsed.movie.year
    elif parsed.series is not None:
        names, normalise, year = (parsed.series.title,), normalize_title, parsed.series.year or 0
    else:
        return False
    offered = {normalise(n) for n in names} - {""}
    if year:
        offered |= {n + str(year) for n in offered}
    return normalise(title) in offered


def pick_releases(hits: Sequence[SearchHit], title: str, kind: Kind) -> list[SearchHit]:
    """Up to TRIES releases of *title* whose size is a video's and under SIZE_CAP, smallest first
    and on a tie the preferred indexer's; no trailer, subtitle pack or the like. A name comes
    once: it is likely the same upload."""
    fit = [
        h
        for h in hits
        if h.item.size and _SMALLEST <= h.item.size <= SIZE_CAP and _fits(h, title, kind)
    ]
    by_name: dict[str, SearchHit] = {}
    for hit in sorted(fit, key=lambda h: (h.item.size or 0, h.priority)):
        by_name.setdefault(hit.item.title.casefold(), hit)
    return list(by_name.values())[:TRIES]


def _sweep_folders(work: str) -> None:
    try:
        names = os.listdir(work)
    except OSError:
        return
    for name in names:
        path = os.path.join(work, name)
        if name.startswith(FOLDER_PREFIX) and not os.path.islink(path) and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            logger.info("the engine test removed a folder an earlier run left")


def _mb(size: int) -> str:
    return f"{max(size, 0) / (1024 * 1024):.0f} MB"


def _found(hit: SearchHit, asked: str, kind: Kind) -> dict[str, object]:
    """The title and episode a release is of, as its name says."""
    parsed = parse_release(hit.item.title, kind)
    season = episode = None
    if parsed.series is not None:
        season = next(iter(parsed.series.seasons), None)
        episode = next(iter(parsed.series.episodes), None)
    return {"title": parsed.title or asked, "season": season, "episode": episode}


def _named(found: dict[str, object], size: int) -> str:
    episode = ""
    if found["season"] is not None:
        episode = f", S{found['season']}"
        if found["episode"] is not None:
            episode += f" E{found['episode']}"
    return f"{found['title']}{episode} ({_mb(size)})"


class TestRun:
    """One run. ``run`` does the work and never raises; ``status`` may be read at any time."""

    __test__ = False  # not a pytest class, despite its name

    def __init__(
        self,
        setup: Setup,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout_s: float = RUN_TIMEOUT_S,
        on_end: Callable[[TestRun], None] | None = None,
    ) -> None:
        self.run_id = uuid.uuid4().hex
        self.setup = setup
        self.steps = [Step(name) for name in _STEP_NAMES]
        self.finished = False
        self._clock = clock
        self._sleep = sleep
        self._ends = clock() + timeout_s
        self._timeout_min = round(timeout_s / 60)
        self._lock = threading.Lock()
        self._tracking = f"{CATEGORY}-{self.run_id}"
        self._sends = 0
        self._sent = False
        self._job: DownloadJob | None = None
        self._folder: str | None = None
        # What cleaning up after every try has to tell.
        self._removed: dict[str, str] = {}
        self._problems: dict[str, None] = {}
        self._notes: dict[str, None] = {}
        self._on_end = on_end
        self._started = clock()
        self._ended: float | None = None
        self._code: Code | None = None
        self._tries = 0
        #: The share of the download that is in, while it comes.
        self._done: float | None = None
        #: What was found: its title, season, episode, size_bytes and indexer.
        self._hit: dict[str, object] | None = None

    # --- what the page reads ---

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "run_id": self.run_id,
                "title": self.setup.title,
                "kind": self.setup.kind,
                "running": not self.finished,
                "steps": [{"name": s.name, "state": s.state, "text": s.text} for s in self.steps],
                "code": self._code if self.finished else None,
                "done": self._done,
                "tries": self._tries,
                "seconds": round((self._ended or self._clock()) - self._started),
                "found": self._hit,
            }

    def _set(self, step: int, state: StepState, text: str = "") -> None:
        with self._lock:
            self.steps[step].state = state
            self.steps[step].text = text

    def _fail(self, step: int, text: str, code: Code = "other") -> _Stop:
        self._set(step, "problem", text)
        with self._lock:
            self._code = self._code or code
        return _Stop()

    def _take(self, hit: SearchHit) -> str:
        """Note *hit* as what was found, and name it."""
        found = _found(hit, self.setup.title, self.setup.kind)
        size = hit.item.size or 0
        indexer = next((i.name for i in self.setup.indexers if i.id == hit.indexer_id), None)
        with self._lock:
            self._hit = {**found, "size_bytes": size, "indexer": indexer}
        return _named(found, size)

    # --- the run ---

    def run(self) -> None:
        try:
            self._try(self._find())
        except _Stop:
            pass
        except Exception:
            logger.exception("the engine test run failed")
            with self._lock:
                self._code = self._code or "other"
                for s in self.steps[:CLEAN]:
                    if s.state == "running":
                        s.state, s.text = (
                            "problem",
                            "Something went wrong. The log has the details.",
                        )
        finally:
            try:
                self._clean()
            except Exception:
                logger.exception("the engine test run could not clean up")
                self._set(CLEAN, "problem", "Cleaning up went wrong. The log has the details.")
            with self._lock:
                if self._code is None and self.steps[CLEAN].state == "problem":
                    self._code = "left_behind"
                self._done = None
                self._ended = self._clock()
                self.finished = True
            if self._on_end is not None:
                try:
                    self._on_end(self)
                except Exception:
                    logger.exception("the end of the engine test run could not be kept")

    def _try(self, hits: list[SearchHit]) -> None:
        failed: list[_TryNext] = []
        for n, hit in enumerate(hits):
            with self._lock:
                self._tries, self._done = n + 1, None
            if failed:
                which = "first" if n == 1 else "second"
                text = f"The {which} upload {failed[-1].why}, trying another: {self._take(hit)}"
                self._set(FIND, "ok", text)
                self._set(DOWNLOAD, "pending")
            try:
                self._send(hit)
                local = self._download()
            except _TryNext as fault:
                failed.append(fault)
                if len(failed) == len(hits):
                    code, said = _all_failed(failed)
                    raise self._fail(fault.step, said, code) from None
                if self._clock() >= self._ends:
                    raise self._fail(
                        fault.step,
                        f"The upload {fault.why}, and there was no time to try another within "
                        f"{self._timeout_min} minutes.",
                        fault.code,
                    ) from None
                if self._sent:
                    self._clean_nzbget()
                    self._sent = False
                continue
            self._import(local)
            return

    def _search(self, request: SearchRequest) -> SearchResult:
        return search_all(list(self.setup.indexers), request, deadline_s=30.0, per_indexer_s=25.0)

    def _find(self) -> list[SearchHit]:
        s = self.setup
        self._set(FIND, "running", "Searching the indexers…")
        work = _real(s.work_dir)
        if any(_inside(work, _real(root)) for root in s.roots):
            raise self._fail(
                FIND,
                "mediaman's data folder is inside a library folder, so the test would write "
                "there. Nothing was searched.",
            )
        with _sweeping:
            _say_not_cleared(self._sweep_leftovers())
        if not s.indexers:
            raise self._fail(
                FIND,
                "No indexer is set up for searching. Add one in Settings, Downloading.",
                "no_indexer_answered",
            )
        kind = SearchKind.MOVIE if s.kind == "movie" else SearchKind.TV
        result = self._search(SearchRequest(kind, query=s.title))
        if not any(o.status == "ok" for o in result.outcomes):
            raise self._fail(
                FIND,
                "No indexer answered the search. Check them in Settings, Downloading.",
                "no_indexer_answered",
            )
        hits = result.hits
        picks = pick_releases(hits, s.title, s.kind)
        if not picks and s.kind == "tv":
            # An indexer answers a bare name with its newest releases only, which may all be large.
            self._set(FIND, "running", "Searching for a few early episodes…")
            for season, episode in _EARLY_EPISODES:
                one = SearchRequest(kind, query=s.title, season=season, episode=episode)
                hits += self._search(one).hits
                picks = pick_releases(hits, s.title, s.kind)
                if len(picks) == TRIES:
                    break
        if not picks:
            raise self._fail(
                FIND,
                f"No release of “{s.title}” under {_mb(SIZE_CAP)} was found. "
                "Try a title with small releases, such as a short TV episode.",
                "nothing_small",
            )
        self._set(FIND, "ok", self._take(picks[0]))
        return picks

    def _send(self, hit: SearchHit) -> None:
        self._set(SEND, "running", "Fetching the release…")
        slot = next(i for i in self.setup.indexers if i.id == hit.indexer_id)
        try:
            nzb = cast(NzbSource, slot.client).fetch_nzb(hit.item.link)
        except (NewznabError, SafeHTTPError, OSError):
            logger.warning("the engine test could not fetch the NZB", exc_info=True)
            raise _TryNext(
                SEND,
                f"was not handed over by {slot.name}",
                "Check the indexer in Settings, Downloading.",
                code="not_handed_over",
            ) from None
        # A name of its own for each try, so a job that could not be removed is not taken for it.
        self._sends += 1
        self._tracking = f"{CATEGORY}-{self.run_id}-{self._sends}"
        try:
            self.setup.client.add_nzb(nzb, hit.item.title, CATEGORY, 0, self._tracking)
        except DownloadNoAnswerError:
            # It may have been added: the download step looks for it either way.
            logger.warning("NZBGet did not confirm the test download", exc_info=True)
        except DownloadRefusedError:
            raise _TryNext(
                SEND, "was refused by NZBGet", "NZBGet's Messages say why.", code="nzbget_refused"
            ) from None
        except DownloadLoginError:
            raise self._fail(SEND, _LOGIN_REFUSED) from None
        except DownloadClientError:
            logger.warning("the engine test could not reach NZBGet", exc_info=True)
            raise self._fail(
                SEND,
                "NZBGet could not be reached. Check it in Settings, Downloading.",
                "nzbget_unreachable",
            ) from None
        self._sent = True
        self._set(SEND, "ok", f"Sent to NZBGet in the {CATEGORY} category.")

    def _find_job(self) -> DownloadJob | None:
        client = self.setup.client
        for job in (*client.history(), *client.queue()):
            if job.tracking_id == self._tracking:
                return job
        return None

    def _download(self) -> str:
        self._set(DOWNLOAD, "running", "Waiting for NZBGet…")
        while True:
            try:
                job = self._find_job()
            except DownloadLoginError:
                raise self._fail(DOWNLOAD, _LOGIN_REFUSED) from None
            except DownloadClientError:
                logger.warning("NZBGet did not answer while the test waited", exc_info=True)
                job = None
                self._set(DOWNLOAD, "running", "NZBGet is not answering. Still trying…")
            if job is not None:
                self._job = job
                if job.total_bytes > SIZE_CAP * 1.25:
                    raise self._fail(DOWNLOAD, "The download is bigger than the release said.")
                if job.in_history:
                    return self._finished(job)
                with self._lock:
                    self._done = job.progress
                self._set(DOWNLOAD, "running", f"Downloading, {job.progress:.0%} done.")
            if self._clock() >= self._ends:
                raise self._fail(
                    DOWNLOAD,
                    f"The download did not finish within {self._timeout_min} minutes.",
                    "too_long",
                )
            self._sleep(POLL_S)

    def _finished(self, job: DownloadJob) -> str:
        if job.status is JobStatus.DELETED:
            raise self._fail(DOWNLOAD, "The download was deleted in NZBGet before it finished.")
        said = job.message.split("; ")
        if "disk full" in said:
            raise self._fail(
                DOWNLOAD,
                "NZBGet ran out of disk space. Free some where it downloads, then run the test "
                "again.",
                "disk_full",
            )
        if job.status is JobStatus.FAILED:
            raise _why_failed(job)
        if any(part.startswith("move ") for part in said):
            raise self._fail(
                DOWNLOAD,
                "NZBGet could not move the download into its folder. Check that disk and the "
                "folder's permissions.",
                "not_moved",
            )
        if not job.output_path:
            raise self._fail(DOWNLOAD, "NZBGet did not say where it put the download.", "not_seen")
        try:
            local = self.setup.mapper.map(job.output_path)
        except ValueError:
            raise self._fail(
                DOWNLOAD, "NZBGet's download folder could not be read.", "not_seen"
            ) from None
        with self._lock:
            self._done = 1.0
        self._set(DOWNLOAD, "ok", f"Downloaded {_mb(job.total_bytes)}.")
        return local

    def _import(self, local: str) -> None:
        self._set(IMPORT, "running", "Placing the video in a test folder…")
        try:
            files = video_files(Path(local))
        except FileNotFoundError:
            raise self._fail(
                IMPORT,
                "mediaman cannot see the download. Check the folder names in Settings, under "
                "Quality & Files.",
                "not_seen",
            ) from None
        except (OSError, JobTooLarge, UnsafeJobPath):
            logger.warning("the engine test could not read the download", exc_info=True)
            raise self._fail(IMPORT, "The download could not be read.", "not_seen") from None
        grab = GrabMatch(0, "movie", 0, "", "test", movie_id=0)
        chosen = select_files(files, grab).chosen
        if not chosen:
            raise self._fail(IMPORT, "The download holds no video to import.")
        try:
            self._folder = tempfile.mkdtemp(prefix=FOLDER_PREFIX, dir=self.setup.work_dir)
        except OSError:
            logger.warning("the engine test folder could not be made", exc_info=True)
            raise self._fail(IMPORT, "The test folder could not be made.", "not_writable") from None
        if _overlaps(self._folder, self.setup.roots):
            raise self._fail(
                IMPORT, "The test folder would be in a library folder, so nothing was imported."
            )
        video = chosen[0].file
        outcome = transfer(
            str(video.path), os.path.join(self._folder, video.path.name), keep_source=True
        )
        if isinstance(outcome, Failed):
            logger.warning("the engine test import failed: %s", outcome.failure)
            raise self._fail(
                IMPORT,
                _TRANSFER_WORDS.get(outcome.failure, "The video could not be imported."),
                _TRANSFER_CODES.get(outcome.failure, "other"),
            )
        self._set(IMPORT, "ok", f"Imported a {_mb(video.size)} video.")

    # --- what a restart left ---

    def _sweep_leftovers(self) -> DownloadClientError | None:
        """Remove the folders and NZBGet jobs of a run a restart cut short: a run lives in
        memory only, so none of those can belong to a run going now but this one's own.
        Returns why NZBGet could not be cleared, None when it was."""
        global _owed
        _sweep_folders(self.setup.work_dir)
        with _registry:
            owned = {r._tracking for r in _runs.values() if not r.finished}
        client = self.setup.client
        try:
            for job in (*client.history(), *client.queue()):
                if job.category == CATEGORY and job.tracking_id not in owned:
                    client.remove(job)
                    if job.in_history and job.output_path:
                        self._remove_download(job)
                    logger.info("the engine test removed an NZBGet job an earlier run left")
        except DownloadClientError as exc:
            return exc
        _owed = None
        return None

    # --- cleaning up ---

    def _clean(self) -> None:
        self._set(CLEAN, "running", "Cleaning up…")
        if self._folder is not None:
            try:
                shutil.rmtree(self._folder)
                self._removed["test"] = "the test folder"
            except FileNotFoundError:
                self._removed["test"] = "the test folder"
            except OSError:
                logger.warning("the engine test folder was not removed", exc_info=True)
                self._problems["The test folder could not be removed."] = None
        if self._sent:
            self._clean_nzbget()
        if self._problems:
            self._set(CLEAN, "problem", " ".join([*self._problems, *self._notes]))
            return
        done = list(self._removed.values())
        said = list(self._notes)
        if done:
            listed = ", ".join(done[:-1]) + (" and " if len(done) > 1 else "") + done[-1]
            said.insert(0, f"Removed {listed}.")
        elif not said:
            said = ["Nothing was left to remove."]
        self._set(CLEAN, "ok", " ".join(said))

    def _clean_nzbget(self) -> None:
        try:
            job = self._find_job()
            if job is not None:
                self.setup.client.remove(job)
                self._removed["job"] = (
                    "the NZBGet jobs" if "job" in self._removed else "the NZBGet job"
                )
        except DownloadClientError as exc:
            logger.warning("the engine test job was not removed", exc_info=True)
            if not isinstance(exc, DownloadLoginError):
                _owe(self._clock())
            self._problems[
                f"The NZBGet job could not be removed; delete it in the {CATEGORY} category."
            ] = None
            return
        if job is None or not job.in_history or not job.output_path:
            return
        folder = self._remove_download(job)
        if folder == "removed":
            self._removed["folder"] = "NZBGet's download folder"
        elif folder == "left":
            self._problems[
                "NZBGet's copy of the download was not removed, as mediaman could not be sure "
                "its folder holds nothing else. Delete it by hand, in NZBGet's download or "
                "intermediate folder."
            ] = None
        elif folder == "unseen":
            self._notes[
                "mediaman cannot see NZBGet's folder for the download, so it cannot tell "
                "whether anything is left there."
            ] = None

    def _remove_download(self, job: DownloadJob) -> Folder:
        """Remove the job's folder only when it is plainly the test's own: a real folder named
        for the job, under SIZE_CAP in all, and in no library but a library's incoming folder."""
        try:
            local = self.setup.mapper.map(cast(str, job.output_path))
        except ValueError:
            return "unseen"
        path = Path(local)
        if not path.is_absolute() or ".." in path.parts:
            return "unseen"
        try:
            os.lstat(local)
        except FileNotFoundError:
            # Surely gone only when what held it is there: else the path may not be mapped.
            return "gone" if os.path.isdir(path.parent) else "unseen"
        except OSError:
            return "unseen"
        # With no library folder known, nothing says the folder is not one.
        if path.name != job.name or not self.setup.roots or path.is_symlink() or not path.is_dir():
            return "left"
        if not self._outside_libraries(local):
            return "left"
        try:
            total = 0
            for folder, _dirs, files in os.walk(local, followlinks=False):
                for name in files:
                    total += os.lstat(os.path.join(folder, name)).st_size
                if total > SIZE_CAP * 1.25:
                    return "left"
            shutil.rmtree(local)
        except OSError:
            logger.warning("the engine test download folder was not removed", exc_info=True)
            return "left" if os.path.lexists(local) else "gone"
        return "removed"

    def _outside_libraries(self, path: str) -> bool:
        real = _real(path)
        for root in self.setup.roots:
            r = _real(root)
            if _inside(r, real):
                return False
            if _inside(real, r) and INCOMING not in Path(os.path.relpath(real, r)).parts[:-1]:
                return False
        return True


def _say_not_cleared(failed: DownloadClientError | None) -> None:
    if failed is not None:
        logger.warning(
            "the engine test could not clear NZBGet of earlier jobs: %s", type(failed).__name__
        )


# --- the one run at a time ---

_runs: dict[str, TestRun] = {}
_registry = threading.Lock()
# Held while leftovers are cleared, so no run sends a job that the clearing would take for one.
_sweeping = threading.Lock()
# A job a run sent and could not remove, or one a restart may have left while NZBGet did not
# answer: when to try again, and how long was waited for that try, in seconds of the run's
# clock. None when nothing is owed.
_owed: tuple[float, float] | None = None
#: The first wait before such a job is tried again, and the longest.
_RETRY_FIRST_S = 60.0
_RETRY_MOST_S = 3600.0


def _owe(now: float) -> None:
    global _owed
    if _owed is None:
        _owed = (now + _RETRY_FIRST_S, _RETRY_FIRST_S)


def cleanup_due(now: float | None = None) -> bool:
    """Whether a job a run left in NZBGet is to be tried again at *now*."""
    return _owed is not None and (time.monotonic() if now is None else now) >= _owed[0]


def retry_cleanup(
    work_dir: str,
    client: DownloadClient,
    mapper: PathMapper,
    roots: Sequence[str],
    *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Try again to remove what a run left in NZBGet, unless a run is going. Each failure
    doubles the wait, up to an hour, and says nothing: the first was logged. A refused login
    is not tried again by itself, as trying would only fail the same way."""
    global _owed
    with _sweeping:
        if current() is not None:
            return
        run = TestRun(Setup("", "movie", (), client, mapper, roots, work_dir))
        try:
            failed: Exception | None = run._sweep_leftovers()
        # rationale: whatever goes wrong waits its turn like a silent NZBGet.
        except Exception as exc:
            failed = exc
        if isinstance(failed, DownloadLoginError):
            _owed = None
            logger.warning(
                "NZBGet turned the login away, so a test's job is left for you to delete"
            )
        elif failed is not None and _owed is not None:
            wait = min(_owed[1] * 2, _RETRY_MOST_S)
            _owed = (clock() + wait, wait)


def clear_leftovers(
    work_dir: str, client: DownloadClient | None, mapper: PathMapper, roots: Sequence[str]
) -> None:
    """Remove what a run cut short by a restart left, unless a run is going. With no *client*
    only the test folders go. Never raises."""
    try:
        with _sweeping:
            if current() is not None:
                return
            if client is None:
                _sweep_folders(work_dir)
            else:
                run = TestRun(Setup("", "movie", (), client, mapper, roots, work_dir))
                failed = run._sweep_leftovers()
                _say_not_cleared(failed)
                # NZBGet may only be starting: what a restart left is looked for again.
                if failed is not None and not isinstance(failed, DownloadLoginError):
                    _owe(time.monotonic())
    except Exception:
        logger.warning("the engine test could not clear what an earlier run left", exc_info=True)


def current() -> TestRun | None:
    """The run still going, if any."""
    with _registry:
        return next((r for r in _runs.values() if not r.finished), None)


def get(run_id: str) -> TestRun | None:
    with _registry:
        return _runs.get(run_id)


def start(setup: Setup, on_end: Callable[[TestRun], None] | None = None) -> tuple[TestRun, bool]:
    """Start a run on *setup* in a thread of its own unless one is going: ``(run, True)``
    when started, else ``(the run going, False)``. *on_end* is called on that thread once the
    run is over."""
    with _registry:
        going = next((r for r in _runs.values() if not r.finished), None)
        if going is not None:
            return going, False
        finished = [k for k, r in _runs.items() if r.finished]
        for old in finished[: max(0, len(finished) - _KEPT + 1)]:
            del _runs[old]
        run = TestRun(setup, on_end=on_end)
        _runs[run.run_id] = run
    threading.Thread(target=run.run, name="engine-test-run", daemon=True).start()
    return run, True
