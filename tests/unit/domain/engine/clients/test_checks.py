from __future__ import annotations

import errno
import os
import time

import pytest

from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClientError,
    DownloadNoAnswerError,
    DownloadNoMatchError,
)
from mediaman.domain.engine.clients.checks import Level, check_nzbget
from mediaman.domain.engine.clients.nzbget import NzbgetSettings


class StubNzbget:
    """Stands in for NzbgetClient: answers from fields, or raises what a field holds."""

    def __init__(self, categories=(), keep_history=7, renames=False):
        self.cats = list(categories)
        self.keep_history = keep_history
        self.renames = renames
        self.broken: dict[str, Exception] = {}
        self.removed = []
        self.appended = []

    def _maybe_fail(self, what):
        if what in self.broken:
            raise self.broken[what]

    def version(self):
        self._maybe_fail("version")
        return "24.3"

    def history(self):
        self._maybe_fail("history")
        return []

    def remove(self, job):
        self.removed.append(job)
        self._maybe_fail("remove")
        raise DownloadNoMatchError("no such job")

    def add_nzb(self, *a, **k):
        self.appended.append(a)

    def settings(self):
        self._maybe_fail("settings")
        return NzbgetSettings(self.keep_history, tuple(self.cats), False, self.renames)


@pytest.fixture
def layout(tmp_path):
    root = tmp_path / "library" / "tv"
    dest = root / ".mediaman-incoming" / "mm-tv"
    dest.mkdir(parents=True)
    return root, dest


def run(client, categories, mappings=()):
    return check_nzbget(client, categories, mappings)


def levels(results):
    return [r.level for r in results]


def texts(results, level):
    return " ".join(r.text for r in results if r.level == level)


def tv_client(dest, **kw):
    return StubNzbget([ClientCategory("mm-tv", str(dest))], **kw)


def leftovers(*folders):
    return [p for f in folders for p in f.rglob(".mediaman-check-*")]


def test_a_category_nzbget_writes_in_capitals_is_the_one_asked_for(layout):
    root, dest = layout
    results = run(StubNzbget([ClientCategory("MM-TV", str(dest))]), {"mm-tv": str(root)})
    assert Level.PROBLEM not in levels(results)


class TestLogin:
    def test_a_full_login_passes_every_right(self):
        results = run(StubNzbget(), {})
        assert all(r.level is Level.OK for r in results[:3])
        assert len(results) == 4  # three rights and the history setting

    def test_a_login_that_cannot_read_history_is_named(self):
        c = StubNzbget()
        c.broken["history"] = DownloadClientError("Access denied")
        problems = texts(run(c, {}), Level.PROBLEM)
        assert "read the history" in problems
        assert "delete from the history" not in problems

    def test_a_login_that_cannot_delete_history_is_named(self):
        c = StubNzbget()
        c.broken["remove"] = DownloadClientError("NZBGet error for 'editqueue': Access denied")
        problems = texts(run(c, {}), Level.PROBLEM)
        assert "delete from the history" in problems
        assert "read the history" not in problems

    def test_an_add_only_login_loses_both_history_rights_but_may_still_append(self):
        c = StubNzbget()
        denied = DownloadClientError("Access denied")
        c.broken.update(history=denied, remove=denied)
        results = run(c, {})
        assert "add downloads" in texts(results, Level.OK)
        problems = texts(results, Level.PROBLEM)
        assert "read the history" in problems and "delete from the history" in problems

    def test_a_delete_probe_that_gets_no_answer_is_not_read_as_a_missing_right(self):
        c = StubNzbget()
        c.broken["remove"] = DownloadNoAnswerError("timed out")
        results = run(c, {})
        problems = texts(results, Level.PROBLEM)
        assert "Could not check" in problems and "timed out" not in problems
        assert "cannot delete" not in problems

    def test_a_login_that_gets_in_nowhere_is_one_problem_not_three(self):
        c = StubNzbget()
        down = DownloadClientError(
            "NZBGet call 'version' failed: no answer from nzb.test/jsonrpc: refused by SSRF guard"
        )
        c.broken.update(version=down, history=down, remove=down, settings=down)
        results = run(c, {"mm-tv": "/library/tv"})
        assert len(results) == 1 and results[0].level is Level.PROBLEM
        assert "reach NZBGet" in results[0].text
        assert not any(w in results[0].text for w in ("HTTP", "SSRF", "jsonrpc", "call '"))

    def test_the_probes_never_add_a_download_and_only_ask_to_delete_an_unused_id(self):
        c = StubNzbget()
        run(c, {})
        assert c.appended == []
        assert len(c.removed) == 1 and c.removed[0].in_history
        assert int(c.removed[0].client_id) > 2**30


class TestCategoriesAndHistory:
    def test_a_missing_category_is_named(self):
        results = run(StubNzbget([ClientCategory("mm-tv", "/x")]), {"mm-movies": "/library"})
        assert "mm-movies" in texts(results, Level.PROBLEM)

    def test_keep_history_zero_is_a_problem(self):
        assert "KeepHistory" in texts(run(StubNzbget(keep_history=0), {}), Level.PROBLEM)

    def test_an_nzbget_that_renames_what_it_unpacks_works_but_wants_care(self):
        results = run(StubNzbget(renames=True), {})
        assert "RenameAfterUnpack" in texts(results, Level.CARE)
        assert Level.PROBLEM not in levels(results)

    def test_an_unreadable_category_list_is_a_problem_and_skips_the_folder_checks(self):
        c = StubNzbget()
        c.broken["settings"] = DownloadClientError("Access denied")
        results = run(c, {"mm-tv": "/library/tv"})
        assert "categories" in texts(results, Level.PROBLEM)
        assert "mm-tv" not in " ".join(r.text for r in results)


class TestImportFolders:
    def test_a_folder_inside_the_root_is_renamed_into_and_left_clean(self, layout):
        root, dest = layout
        results = run(tv_client(dest), {"mm-tv": str(root)})
        assert Level.OK in levels(results[-1:]) and results[-1].level is Level.OK
        assert leftovers(root, dest) == []

    def test_the_remote_path_is_mapped_before_it_is_tried(self, layout):
        root, dest = layout
        client = tv_client("/incoming/mm-tv")
        mappings = [("/incoming", str(dest.parent))]
        assert run(client, {"mm-tv": str(root)}, mappings)[-1].level is Level.OK

    def test_a_rename_across_disks_is_slower_not_a_failure(self, layout, monkeypatch):
        root, dest = layout

        def exdev(*_a):
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        monkeypatch.setattr(os, "rename", exdev)
        last = run(tv_client(dest), {"mm-tv": str(root)})[-1]
        assert last.level is Level.SLOWER and "copied" in last.text
        assert leftovers(root, dest) == []

    def test_another_rename_failure_is_a_problem_and_cleans_up(self, layout, monkeypatch):
        root, dest = layout

        def refuse(*_a):
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr(os, "rename", refuse)
        last = run(tv_client(dest), {"mm-tv": str(root)})[-1]
        assert last.level is Level.PROBLEM
        assert leftovers(root, dest) == []

    def test_a_missing_output_folder_outside_every_root_is_a_problem(self, layout, tmp_path):
        root, _ = layout
        client = tv_client(tmp_path / "elsewhere" / "mm-tv")
        last = run(client, {"mm-tv": str(root)})[-1]
        assert last.level is Level.PROBLEM and "does not exist" in last.text
        assert not (tmp_path / "elsewhere").exists()

    def test_a_missing_output_folder_inside_a_root_is_created(self, layout):
        root, dest = layout
        fresh = root / ".mediaman-incoming" / "mm-new"
        last = run(tv_client(fresh), {"mm-tv": str(root)})[-1]
        assert last.level is Level.OK and fresh.is_dir()

    def test_an_output_folder_that_cannot_be_created_is_a_problem(self, layout, monkeypatch):
        root, dest = layout

        def deny(*_a, **_k):
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr(os, "makedirs", deny)
        last = run(tv_client(root / "fresh"), {"mm-tv": str(root)})[-1]
        assert last.level is Level.PROBLEM and "create" in last.text

    def test_stale_probes_are_removed_and_fresh_or_other_files_are_kept(self, layout):
        root, dest = layout
        old = time.time() - 3600
        stale_file = dest / ".mediaman-check-abcd1234"
        stale_dir = root / ".mediaman-check-wxyz5678"
        fresh = dest / ".mediaman-check-fresh123"
        other = dest / ".mediaman-check-keep.txt"
        stale_file.write_bytes(b"x")
        stale_dir.mkdir()
        (stale_dir / "inner").write_bytes(b"x")
        fresh.write_bytes(b"x")
        other.write_bytes(b"x")
        for p in (stale_file, stale_dir, other):
            os.utime(p, (old, old))
        run(tv_client(dest), {"mm-tv": str(root)})
        assert not stale_file.exists() and not stale_dir.exists()
        assert fresh.exists() and other.exists()

    def test_a_missing_root_folder_is_a_problem(self, layout, tmp_path):
        _, dest = layout
        last = run(tv_client(dest), {"mm-tv": str(tmp_path / "gone")})[-1]
        assert last.level is Level.PROBLEM

    def test_a_folder_mediaman_cannot_write_is_a_problem(self, layout, monkeypatch):
        root, dest = layout

        def deny(*_a, **_k):
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr("tempfile.mkstemp", deny)
        last = run(tv_client(dest), {"mm-tv": str(root)})[-1]
        assert last.level is Level.PROBLEM and "write" in last.text

    def test_a_remote_path_with_dot_dot_is_a_problem(self, layout):
        root, _ = layout
        client = tv_client("/incoming/../etc")
        last = run(client, {"mm-tv": str(root)}, [("/incoming", "/mnt")])[-1]
        assert last.level is Level.PROBLEM


class TestWithTheRealClient:
    def test_a_login_allowed_to_delete_passes_over_the_wire(self, fake_http, fake_response):
        from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig

        answers = {"version": "24.3", "history": [], "editqueue": False, "config": []}
        fake_http.handler(
            lambda method, url, **kw: fake_response(
                json_data={"result": answers[kw["json"]["method"]]}
            )
        )
        client = NzbgetClient(NzbgetConfig("http://nzbget.example.invalid:6789", "u", "pw"))
        results = run(client, {})
        assert "delete from the history" in texts(results, Level.OK)
        assert "cannot" not in texts(results, Level.PROBLEM)


class TestSeveralRoots:
    def test_every_root_a_category_leads_to_is_checked_and_a_missing_one_is_named(self, layout):
        root, dest = layout
        gone = root.parent / "gone"
        results = run(tv_client(dest), {"mm-tv": [str(root), str(gone)]})
        assert str(gone) in texts(results, Level.PROBLEM)
        assert str(root) in " ".join(r.text for r in results if r.level is Level.OK)
