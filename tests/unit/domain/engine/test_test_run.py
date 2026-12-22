"""The engine test run: one small release searched, grabbed, downloaded, imported and tidied."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest

from mediaman.domain.engine import test_run
from mediaman.domain.engine.clients.base import DownloadClientError, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import sample
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot, SearchHit
from mediaman.domain.engine.test_run import SIZE_CAP, Setup, TestRun, pick_releases

MB = 1024 * 1024
SECRET = "apikey-0123456789"
SMALL = "Example.Show.S01E01.720p.WEB.h264-GRP"


def _item(title, size, indexer_id=1):
    return NewznabItem(
        title=title,
        guid=title,
        link=f"https://idx.example/get?apikey={SECRET}",
        size=size,
        pubdate=None,
        indexer_id=indexer_id,
        categories=(5000,),
        grabs=None,
        tvdbid=None,
        imdbid=None,
        tmdbid=None,
        tvmazeid=None,
    )


class _Indexer:
    def __init__(self, *items):
        self.items = list(items)

    def search(self, kind, **_kw):
        return self.items

    def fetch_nzb(self, url):
        return b"<nzb></nzb>"


class _Nzbget:
    """Plays NZBGet: a job sent is in the history at once, its folder at *folder*."""

    def __init__(self, folder, *, finish=True, total=40 * MB, status=JobStatus.COMPLETED, dead=()):
        self.folder, self.finish, self.total, self.status = folder, finish, total, status
        #: Release names whose upload is damaged: NZBGet fails them and keeps no folder.
        self.dead = set(dead)
        self.tracking = None
        self.added = []
        self.removed = []

    def add_nzb(self, content, name, category, priority, tracking_id):
        assert category == test_run.CATEGORY
        self.tracking, self.name = tracking_id, name
        self.added.append(name)
        return "7"

    def _job(self, in_history):
        folder, status = Path(self.folder), self.status
        if self.name in self.dead:
            folder, status = folder.parent / f"{self.name}.#7", JobStatus.FAILED
        return DownloadJob(
            client_id="7",
            tracking_id=self.tracking,
            name=self.name if self.name in self.dead else folder.name,
            status=status if in_history else JobStatus.DOWNLOADING,
            category=test_run.CATEGORY,
            total_bytes=self.total,
            remaining_bytes=0 if in_history else self.total,
            in_history=in_history,
            output_path=str(folder) if in_history else None,
        )

    def _gone(self):
        return self.tracking is None or self.tracking in [j.tracking_id for j in self.removed]

    def history(self):
        return [] if self._gone() or not self.finish else [self._job(True)]

    def queue(self):
        return [] if self._gone() or self.finish else [self._job(False)]

    def remove(self, job):
        self.removed.append(job)


@pytest.fixture(autouse=True)
def _no_ffmpeg(monkeypatch):
    # The download's video is a stand-in that ffmpeg would rightly refuse, so none is asked.
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: None)


@pytest.fixture
def download(tmp_path):
    folder = tmp_path / "nzbget" / "mm-test" / SMALL
    folder.mkdir(parents=True)
    (folder / f"{SMALL}.mkv").write_bytes(b"v" * 4096)
    (folder / f"{SMALL}.nfo").write_text("info")
    return folder


@pytest.fixture
def work(tmp_path):
    path = tmp_path / "data"
    path.mkdir()
    return path


def _setup(client, work, *, roots=None, items=None):
    indexer = _Indexer(*(items if items is not None else [_item(SMALL, 50 * MB)]))
    return Setup(
        title="Example Show",
        kind="tv",
        indexers=[IndexerSlot(id=1, name="Example indexer", client=indexer)],
        client=client,
        mapper=PathMapper([]),
        roots=[str(work.parent / "library")] if roots is None else list(roots),
        work_dir=str(work),
    )


def _states(run):
    return [s["state"] for s in run.status()["steps"]]


def _texts(run):
    return " ".join(s["text"] for s in run.status()["steps"])


def _hit(title, size, priority=25):
    return SearchHit(item=_item(title, size), indexer_id=1, priority=priority)


def test_the_picks_are_the_smallest_releases_of_the_title_that_are_under_the_cap():
    hits = [
        _hit("Example.Show.S01E02.1080p.WEB.h264-GRP", 90 * MB),
        _hit(SMALL, 30 * MB),
        _hit("Other.Show.S01E01.720p.WEB.h264-GRP", 5 * MB),
        _hit("Example.Show.S01.2160p.WEB.h264-GRP", SIZE_CAP + 1),
        _hit("Example.Show.S01E03.720p.WEB.h264-GRP", None),
        _hit("Example.Show.S01E04.720p.WEB.h264-GRP", 0),
    ]
    hits.append(_hit(SMALL.lower(), 31 * MB))
    picked = [h.item.title for h in pick_releases(hits, "Example Show", "tv")]
    assert picked == [SMALL, "Example.Show.S01E02.1080p.WEB.h264-GRP"]
    assert pick_releases(hits[3:-1], "Example Show", "tv") == []


def test_a_run_imports_into_its_own_folder_then_removes_the_job_and_every_folder(
    download, work, monkeypatch
):
    client = _Nzbget(download)
    placed = []
    run = TestRun(_setup(client, work))
    original = test_run.transfer

    def spy(src, dest, **kw):
        out = original(src, dest, **kw)
        placed.append(Path(dest))
        assert Path(dest).read_bytes() == b"v" * 4096
        return out

    monkeypatch.setattr(test_run, "transfer", spy)
    run.run()

    assert _states(run) == ["ok"] * 5, _texts(run)
    assert placed and placed[0].parent.parent == work
    assert not placed[0].parent.exists()
    assert [j.in_history for j in client.removed] == [True]
    assert not download.exists()
    assert run.status()["running"] is False


def test_a_download_folder_inside_a_library_is_left_and_said(download, work, tmp_path):
    run = TestRun(_setup(_Nzbget(download), work, roots=[str(tmp_path / "nzbget")]))
    run.run()

    assert download.exists() and (download / f"{SMALL}.mkv").exists()
    assert run.status()["steps"][test_run.CLEAN]["state"] == "problem"


def test_a_download_folder_in_a_library_s_incoming_folder_is_removed(tmp_path, work):
    library = tmp_path / "tv"
    folder = library / ".mediaman-incoming" / "mm-test" / SMALL
    folder.mkdir(parents=True)
    (folder / f"{SMALL}.mkv").write_bytes(b"v" * 10)
    (library / "Kept Show").mkdir()

    run = TestRun(_setup(_Nzbget(folder), work, roots=[str(library)]))
    run.run()

    assert _states(run)[-1] == "ok", _texts(run)
    assert not folder.exists() and (library / "Kept Show").exists()


def test_a_folder_holding_more_than_the_cap_is_never_removed(download, work):
    big = download / "big.bin"
    with big.open("wb") as f:
        f.truncate(SIZE_CAP * 2)
    run = TestRun(_setup(_Nzbget(download), work))
    run.run()

    assert big.exists()


def test_a_data_folder_inside_a_library_stops_the_run_before_anything_is_sent(download, work):
    client = _Nzbget(download)
    run = TestRun(_setup(client, work, roots=[str(work.parent)]))
    run.run()

    assert _states(run)[test_run.FIND] == "problem"
    assert client.tracking is None and list(work.iterdir()) == []


def test_with_no_library_folder_known_the_download_folder_is_left(download, work):
    run = TestRun(_setup(_Nzbget(download), work, roots=[]))
    run.run()

    assert download.exists()
    assert run.status()["steps"][test_run.CLEAN]["state"] == "problem"


def test_a_failed_download_whose_folder_is_gone_cleans_up_without_a_problem(download, work):
    client = _Nzbget(download, dead=[SMALL])
    run = TestRun(_setup(client, work))
    run.run()

    step = run.status()["steps"][test_run.CLEAN]
    assert step == {"name": "Clean up", "state": "ok", "text": "Removed the NZBGet job."}
    assert client.removed


def test_a_folder_mediaman_cannot_see_is_called_neither_there_nor_gone(tmp_path, work):
    run = TestRun(_setup(_Nzbget(tmp_path / "unmapped" / "mm-test" / SMALL), work))
    run.run()

    step = run.status()["steps"][test_run.CLEAN]
    assert step["state"] == "ok" and "cannot tell" in step["text"], step
    assert "Nothing was left" not in step["text"]


def _releases(*sizes):
    return [_item(f"Example.Show.S01E0{n}.720p.WEB.h264-GRP", n * MB) for n in sizes]


def test_a_damaged_upload_is_cleaned_up_and_the_next_release_is_tried(download, work):
    items = _releases(1, 2)
    client = _Nzbget(download, dead=[items[0].title])
    run = TestRun(_setup(client, work, items=items))
    run.run()

    assert _states(run) == ["ok"] * 5, _texts(run)
    assert client.added == [items[0].title, items[1].title]
    assert len({j.tracking_id for j in client.removed}) == 2
    found = run.status()["steps"][test_run.FIND]["text"]
    assert "The first upload was damaged, trying another" in found and items[1].title in found


def test_after_three_damaged_uploads_the_run_says_another_title_may_work(download, work):
    items = _releases(1, 2, 3, 4)
    client = _Nzbget(download, dead=[i.title for i in items])
    run = TestRun(_setup(client, work, items=items))
    run.run()

    assert client.added == [i.title for i in items[:3]]
    assert len(client.removed) == 3
    assert _states(run) == ["ok", "ok", "problem", "pending", "ok"], _texts(run)
    assert "another title may work" in run.status()["steps"][test_run.DOWNLOAD]["text"]


def test_no_other_release_is_sent_once_the_time_is_up(download, work):
    items = _releases(1, 2)
    now = [0.0]

    class _SlowToFail(_Nzbget):
        def add_nzb(self, *a):
            now[0] += 100
            return super().add_nzb(*a)

    client = _SlowToFail(download, dead=[items[0].title])
    run = TestRun(_setup(client, work, items=items), clock=lambda: now[0], timeout_s=60)
    run.run()

    assert client.added == [items[0].title]
    assert "1 minutes" in run.status()["steps"][test_run.DOWNLOAD]["text"]


class _ByEpisode(_Indexer):
    """The newest results for a bare title are all too big; an episode's own are not."""

    def __init__(self, small_at):
        super().__init__()
        self.small_at, self.asked = small_at, []

    def search(self, kind, *, season=None, episode=None, **_kw):
        self.asked.append((season, episode))
        return [_item(SMALL, 50 * MB if (season, episode) == self.small_at else SIZE_CAP * 2)]


@pytest.mark.parametrize("small_at", [(1, 2), (9, 9)])
def test_a_show_with_nothing_small_by_its_title_is_searched_by_a_few_early_episodes(
    download, work, small_at
):
    indexer = _ByEpisode(small_at)
    client = _Nzbget(download)
    setup = replace(_setup(client, work), indexers=[IndexerSlot(id=1, name="x", client=indexer)])
    run = TestRun(setup)
    run.run()

    assert indexer.asked[0] == (None, None) and len(indexer.asked) <= 4
    assert client.added == ([SMALL] if small_at == (1, 2) else []), _texts(run)


def test_a_download_that_never_finishes_times_out_and_is_removed_from_the_queue(download, work):
    now = [0.0]
    client = _Nzbget(download, finish=False)
    run = TestRun(
        _setup(client, work),
        clock=lambda: now[0],
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        timeout_s=60,
    )
    run.run()

    step = run.status()["steps"][test_run.DOWNLOAD]
    assert step["state"] == "problem" and "1 minutes" in step["text"]
    assert [j.in_history for j in client.removed] == [False]
    assert _states(run)[test_run.IMPORT] == "pending"


def test_a_job_bigger_than_the_cap_is_stopped_and_removed(download, work):
    now = [0.0]
    client = _Nzbget(download, finish=False, total=SIZE_CAP * 3)
    run = TestRun(
        _setup(client, work),
        clock=lambda: now[0],
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        timeout_s=60,
    )
    run.run()

    step = run.status()["steps"][test_run.DOWNLOAD]
    assert step["state"] == "problem" and "bigger" in step["text"]
    assert client.removed


def test_a_failed_download_is_a_problem_and_nothing_is_imported(download, work):
    run = TestRun(_setup(_Nzbget(download, status=JobStatus.FAILED), work))
    run.run()

    assert _states(run)[test_run.DOWNLOAD : test_run.CLEAN] == ["problem", "pending"]


def test_no_release_under_the_cap_stops_before_anything_is_sent(download, work):
    client = _Nzbget(download)
    run = TestRun(_setup(client, work, items=[_item(SMALL, SIZE_CAP * 2)]))
    run.run()

    assert _states(run) == ["problem", "pending", "pending", "pending", "ok"]
    assert client.tracking is None


def test_a_step_text_never_holds_an_exception_s_address_or_key(download, work):
    class _Broken(_Nzbget):
        def history(self):
            if self.tracking is not None and not self.removed:
                raise RuntimeError(f"boom at https://nzbget.example/?apikey={SECRET}")
            return []

        def queue(self):
            raise DownloadClientError(f"refused at https://nzbget.example/ {SECRET}")

    run = TestRun(_setup(_Broken(download), work))
    run.run()

    text = _texts(run)
    assert "problem" in _states(run)
    assert SECRET not in text and "https://" not in text and "boom" not in text


def test_only_one_run_goes_at_a_time(download, work, monkeypatch):
    monkeypatch.setattr(test_run, "_runs", {})
    gate = threading.Event()

    class _Slow(_Indexer):
        def search(self, kind, **_kw):
            gate.wait(5)
            return []

    setup = _setup(_Nzbget(download), work)
    slow = Setup(**{**setup.__dict__, "indexers": [IndexerSlot(id=1, name="x", client=_Slow())]})
    first, started = test_run.start(slow)
    try:
        again, started_again = test_run.start(setup)
        assert started and not started_again and again is first
        assert test_run.current() is first
    finally:
        gate.set()


class _LeftoverNzbget(_Nzbget):
    """NZBGet still holding jobs of the test category from before a restart."""

    def __init__(self, folder):
        super().__init__(folder)
        self.left = [
            self._stale("mm-test-old", test_run.CATEGORY, True),
            self._stale("mm-test-older", test_run.CATEGORY, False),
            self._stale("some-grab", "tv", True),
        ]

    def _stale(self, tracking, category, in_history):
        return DownloadJob(
            client_id=tracking,
            tracking_id=tracking,
            name=tracking,
            status=JobStatus.COMPLETED,
            category=category,
            total_bytes=1,
            remaining_bytes=0,
            in_history=in_history,
            output_path=None,
        )

    def history(self):
        return [j for j in self.left if j.in_history and j not in self.removed]

    def queue(self):
        return [j for j in self.left if not j.in_history and j not in self.removed]


def test_a_run_clears_the_test_folders_and_jobs_a_restart_left_before_it_searches(
    download, work, tmp_path
):
    (work / "engine-test-old" / "inner").mkdir(parents=True)
    (work / "engine-test-old" / "inner" / "video.mkv").write_bytes(b"v")
    (work / "engine-testing").mkdir()
    (work / "engine-test-file").write_text("not a folder")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "keep.txt").write_text("mine")
    (work / "engine-test-link").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    client = _LeftoverNzbget(download)

    run = TestRun(_setup(client, work, items=[]))
    run.run()

    assert sorted(p.name for p in work.iterdir()) == [
        "engine-test-file",
        "engine-test-link",
        "engine-testing",
    ]
    assert (tmp_path / "elsewhere" / "keep.txt").read_text() == "mine"
    assert sorted(j.tracking_id for j in client.removed) == ["mm-test-old", "mm-test-older"]


def test_a_run_removes_the_download_folder_an_earlier_run_left_in_nzbget_s_history(
    download, work, tmp_path
):
    client = _LeftoverNzbget(download)
    stale = client.left[0]
    client.left[0] = replace(stale, name=download.name, output_path=str(download))
    other = tmp_path / "nzbget" / "mm-test" / "not-the-job-name"
    other.mkdir()
    client.left[1] = replace(client.left[1], in_history=True, output_path=str(other))

    TestRun(_setup(client, work, items=[])).run()

    assert not download.exists()
    assert other.exists()


def test_an_nzbget_that_cannot_be_asked_for_leftovers_does_not_stop_the_run(download, work):
    class _Down(_LeftoverNzbget):
        def history(self):
            raise DownloadClientError("down")

    run = TestRun(_setup(_Down(download), work, items=[]))
    run.run()

    assert "No release" in _texts(run)


def test_a_leftover_folder_that_cannot_be_read_does_not_stop_the_run(
    download, work, tmp_path, monkeypatch
):
    client = _LeftoverNzbget(download)
    client.left[0] = replace(client.left[0], name=download.name, output_path=str(download))

    def vanishing(*_a, **_k):
        raise FileNotFoundError("gone mid-walk")

    monkeypatch.setattr("mediaman.domain.engine.test_run.os.walk", vanishing)

    run = TestRun(_setup(client, work, items=[]))
    run.run()

    assert "No release" in _texts(run)
    assert len(client.removed) == 2
