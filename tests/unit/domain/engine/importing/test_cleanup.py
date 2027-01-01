"""Cleanup after an import: never a step outside the category's incoming folder."""

from __future__ import annotations

import errno
import os
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadJob,
    DownloadNoAnswerError,
    DownloadNoMatchError,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.cleanup import (
    MIN_TEMP_AGE,
    Grabbed,
    Outcome,
    Sharer,
    remove_history,
    remove_job,
    remove_job_folder,
    remove_jobs,
    sweep_temp,
    writes_direct,
)
from tests.helpers.mountinfo import container_mounts

ROOT = "/downloads/.mediaman-incoming/mm-tv"
NOW = 1_900_000_000.0


@pytest.fixture
def lib(tmp_path):
    library = tmp_path / "library"
    show = library / "Some Show (2020)"
    show.mkdir(parents=True)
    (show / "Some Show - S01E01.mkv").write_bytes(b"media")
    for category in ("mm-tv", "mm-tv-evil"):
        job = library / ".mediaman-incoming" / category / "Some.Show.S01E02"
        (job / "sub").mkdir(parents=True)
        (job / "sub" / "Some.Show.S01E02.mkv").write_bytes(b"new")
    return library


@pytest.fixture
def mapper(lib):
    return PathMapper([("/downloads", str(lib))])


def _media(lib):
    return lib / "Some Show (2020)" / "Some Show - S01E01.mkv"


def test_a_job_folder_inside_its_category_is_removed_with_its_files(lib, mapper):
    result = remove_job_folder(
        "/downloads/.mediaman-incoming/mm-tv/Some.Show.S01E02", category_root=ROOT, mapper=mapper
    )

    assert result.outcome is Outcome.REMOVED
    assert not (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02").exists()
    assert (lib / ".mediaman-incoming" / "mm-tv").is_dir()
    assert _media(lib).exists()


def test_a_job_folder_that_is_a_mount_of_another_disk_is_refused_though_the_device_id_is_one(
    lib, mapper, tmp_path, monkeypatch
):
    container_mounts(
        monkeypatch,
        tmp_path,
        "31 20 0:52 /Volumes/Disk2/Downloads "
        "{base}/library/.mediaman-incoming/mm-tv/Some.Show.S01E02 rw - virtiofs share rw",
    )

    result = remove_job_folder(
        "/downloads/.mediaman-incoming/mm-tv/Some.Show.S01E02", category_root=ROOT, mapper=mapper
    )

    assert result.outcome is Outcome.REFUSED
    assert (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02" / "sub").is_dir()


@pytest.mark.parametrize(
    "path",
    [
        ROOT,
        f"{ROOT}/.",
        "/downloads/.mediaman-incoming",
        "/downloads",
        "/downloads/Some Show (2020)",
        f"{ROOT}/../../Some Show (2020)",
        "/downloads/.mediaman-incoming/mm-tv-evil/Some.Show.S01E02",
        "",
    ],
)
def test_a_path_not_strictly_inside_the_category_is_refused(lib, mapper, path):
    result = remove_job_folder(path, category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert _media(lib).exists()
    for category in ("mm-tv", "mm-tv-evil"):
        assert (lib / ".mediaman-incoming" / category / "Some.Show.S01E02" / "sub").is_dir()


def test_a_relative_path_is_refused_wherever_the_process_stands(lib, mapper, monkeypatch):
    category = lib / ".mediaman-incoming" / "mm-tv"
    monkeypatch.chdir(category)

    result = remove_job_folder("Some.Show.S01E02", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert (category / "Some.Show.S01E02").is_dir()


def test_a_mapping_that_ends_in_dot_dot_is_refused(lib):
    job = lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02"
    mapper = PathMapper([("/downloads/odd", f"{job}/..")])

    result = remove_job_folder("/downloads/odd", category_root=str(job.parent), mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert job.is_dir()


def test_a_category_mapped_onto_the_library_is_refused(lib, mapper):
    result = remove_job_folder(
        "/downloads/Some Show (2020)", category_root="/downloads", mapper=mapper
    )

    assert result.outcome is Outcome.REFUSED
    assert _media(lib).exists()


def test_an_incoming_folder_that_links_into_the_library_is_refused(tmp_path, lib):
    other = tmp_path / "other"
    other.mkdir()
    (other / ".mediaman-incoming").symlink_to(lib.parent)
    mapper = PathMapper([("/downloads", str(other))])

    result = remove_job_folder(
        "/downloads/.mediaman-incoming/library/Some Show (2020)",
        category_root="/downloads/.mediaman-incoming/library",
        mapper=mapper,
    )

    assert result.outcome is Outcome.REFUSED
    assert _media(lib).exists()


def test_a_job_path_that_is_a_symlink_is_refused(lib, mapper):
    (lib / ".mediaman-incoming" / "mm-tv" / "Linked").symlink_to(lib / "Some Show (2020)")

    result = remove_job_folder(f"{ROOT}/Linked", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert (lib / ".mediaman-incoming" / "mm-tv" / "Linked").is_symlink()
    assert _media(lib).exists()


def test_a_symlink_on_the_way_down_is_not_followed_out(lib, mapper):
    (lib / ".mediaman-incoming" / "mm-tv" / "up").symlink_to(lib)

    result = remove_job_folder(f"{ROOT}/up/Some Show (2020)", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert _media(lib).exists()


def test_a_symlink_inside_the_job_folder_loses_nothing_it_points_at(lib, mapper):
    job = lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02"
    (job / "sub" / "show").symlink_to(lib / "Some Show (2020)")

    result = remove_job_folder(f"{ROOT}/Some.Show.S01E02", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REMOVED
    assert not job.exists()
    assert _media(lib).exists()


def test_a_nested_job_folder_is_removed(lib, mapper):
    result = remove_job_folder(f"{ROOT}/Some.Show.S01E02/sub", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REMOVED
    assert not (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02" / "sub").exists()
    assert (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02").is_dir()


def test_a_file_in_place_of_the_job_folder_is_refused(lib, mapper):
    loose = lib / ".mediaman-incoming" / "mm-tv" / "loose.mkv"
    loose.write_bytes(b"x")

    result = remove_job_folder(f"{ROOT}/loose.mkv", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.REFUSED
    assert loose.exists()


def test_a_job_folder_already_removed_is_reported_gone(lib, mapper):
    result = remove_job_folder(f"{ROOT}/Never.There", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.ALREADY_GONE


def test_a_category_folder_that_is_not_there_is_not_reported_gone(tmp_path):
    mapper = PathMapper([("/downloads", str(tmp_path / "unmounted"))])

    result = remove_job_folder(f"{ROOT}/Some.Show.S01E02", category_root=ROOT, mapper=mapper)

    assert result.outcome is Outcome.FAILED


# === Client history ===


class _Client:
    def __init__(self, error=None):
        self.removed = []
        self.discarded = []
        self.error = error

    def remove(self, job):
        if self.error:
            raise self.error
        self.removed.append(job)

    def discard(self, job):
        self.discarded.append(job)

    def inter_dir(self):
        return "/downloads/intermediate"


_JOB = DownloadJob("7", "track-1", "Some.Show.S01E02", JobStatus.COMPLETED, "mm-tv", 1, 0, True)


def test_history_is_kept_until_the_import_is_recorded():
    client = _Client()

    assert remove_history(client, _JOB, recorded=False).outcome is Outcome.KEPT
    assert client.removed == []
    assert remove_history(client, _JOB, recorded=True).outcome is Outcome.REMOVED
    assert client.removed == [_JOB]


def test_history_the_client_no_longer_has_counts_as_gone():
    client = _Client(DownloadNoMatchError("nothing matched"))

    assert remove_history(client, _JOB, recorded=True).outcome is Outcome.ALREADY_GONE


def test_history_with_no_answer_is_a_failure_not_a_removal():
    client = _Client(DownloadNoAnswerError("timed out"))

    assert remove_history(client, _JOB, recorded=True).outcome is Outcome.FAILED


def _failed_job(path, **kw):
    fields = {
        "client_id": "7", "tracking_id": "t", "in_history": True, "output_path": path,
        "removal_deletes_files": True, "status": JobStatus.FAILED,
    }  # fmt: skip
    return DownloadJob(
        name="x", category="mm-tv", total_bytes=1, remaining_bytes=0,
        **{**fields, **kw},
    )  # fmt: skip


def test_a_failed_job_the_client_left_in_its_own_folder_is_deleted_by_the_client(lib, mapper):
    client = _Client()
    job = _failed_job("/downloads/intermediate/Some.Show.S01E02.#7")

    done = remove_job(client, job, category_root=ROOT, mapper=mapper, sharer=lambda: Sharer.NOBODY)

    assert done.outcome is Outcome.REMOVED and client.removed == [job]


def test_a_job_whose_files_the_client_would_leave_in_its_own_folder_goes_with_them(lib, mapper):
    client, path = _Client(), "/downloads/intermediate/Some.Show.S01E02.#7"
    job = _failed_job(path, dest_dir=path, removal_deletes_files=False)

    done = remove_job(client, job, category_root=ROOT, mapper=mapper, sharer=lambda: Sharer.NOBODY)

    assert done.outcome is Outcome.REMOVED
    assert client.discarded == [job] and client.removed == []


@pytest.mark.parametrize(
    ("path", "deletes"),
    [
        # Its files are there, but the folder that would go is another.
        ("/downloads/intermediate/Some.Show.S01E02.#7", False),
        ("/downloads/intermediate/Some.Show.S01E02.#8", True),
        ("/downloads/intermediate/..#7", True),
        ("/downloads/Some Show (2020)", True),
        ("/downloads/Some Show (2020)/Some.Show.S01E02.#7", True),
    ],
    ids=["files elsewhere", "another job", "climbs out", "library", "library, own name"],
)
def test_the_client_is_never_asked_to_delete_a_folder_that_is_not_surely_the_jobs_own(
    lib, mapper, path, deletes
):
    client = _Client()
    job = _failed_job(path, dest_dir="/downloads/Some Show (2020)", removal_deletes_files=deletes)

    done = remove_job(client, job, category_root=ROOT, mapper=mapper, sharer=lambda: Sharer.NOBODY)

    assert done.outcome is Outcome.REFUSED and client.removed == client.discarded == []
    assert _media(lib).exists()


@pytest.mark.parametrize("deletes", [False, True])
def test_jobs_removed_together_spare_a_folder_another_job_shares(lib, mapper, deletes):
    path = f"{ROOT}/Some.Show.S01E02"
    mine = _failed_job(path, removal_deletes_files=deletes)
    other = _failed_job(path.lower(), client_id="8", tracking_id=None)
    client = _Client()
    client.queue = list
    client.history = lambda: [mine, other]
    client.categories = lambda: [ClientCategory("mm-tv", ROOT)]

    done = remove_jobs(client, ["t"], mapper=mapper)

    assert (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02").is_dir()
    # An entry NZBGet would delete the folder with has to stay too.
    assert client.removed == ([] if deletes else [mine])
    assert done["t"].outcome is (Outcome.KEPT if deletes else Outcome.REMOVED)


@pytest.mark.parametrize("known_by", ["mediaman", "the queue", "the queue, in capitals"])
def test_a_folder_another_download_may_wait_in_stays_though_the_client_changed_its_name(
    lib, mapper, known_by
):
    folder = lib / ".mediaman-incoming" / "mm-tv" / "One_ Another"
    folder.mkdir()
    client = _Client()
    # The client moves its files there now.
    moving = replace(
        _failed_job(None), client_id="8", tracking_id=None, name="One: Another", in_history=False,
        status=JobStatus.DOWNLOADING, remaining_bytes=0,
        category="MM-TV" if "capitals" in known_by else "mm-tv",
    )  # fmt: skip
    client.queue = lambda: [] if known_by == "mediaman" else [moving]
    client.history = lambda: [_failed_job(f"{ROOT}/One_ Another", removal_deletes_files=False)]
    client.categories = lambda: [ClientCategory("mm-tv", ROOT)]

    waits = [Grabbed("One: Another", "waits", "held")] if known_by == "mediaman" else []
    done = remove_jobs(client, ["t"], mapper=mapper, titles=waits)

    assert folder.is_dir() and done["t"].outcome is Outcome.KEPT


@pytest.mark.parametrize(
    ("place", "fields"),
    [
        ("/moved/mm-tv/One_ Another", {}),
        (f"{ROOT}/Elsewhere", {"status": JobStatus.DELETED}),
        (f"{ROOT}/Elsewhere", {"duplicate": True}),
    ],
    ids=["the same folder by another path", "deleted", "sent twice"],
)
def test_a_history_that_does_not_surely_place_a_download_elsewhere_leaves_the_folder(
    lib, mapper, place, fields
):
    folder = lib / ".mediaman-incoming" / "mm-tv" / "One_ Another"
    folder.mkdir()
    client = _Client()
    client.queue = list
    client.history = lambda: [
        _failed_job(f"{ROOT}/One_ Another", removal_deletes_files=False),
        replace(_failed_job(place), client_id="8", tracking_id="waits", **fields),
    ]
    client.categories = lambda: [ClientCategory("mm-tv", ROOT)]

    waits = [Grabbed("One: Another", "waits", "held")]
    done = remove_jobs(client, ["t"], mapper=mapper, titles=waits)

    assert folder.is_dir() and done["t"].outcome is Outcome.KEPT


def test_the_last_of_the_jobs_that_share_a_folder_takes_it_along(lib, mapper):
    path = f"{ROOT}/Some.Show.S01E02"
    fields = {"removal_deletes_files": False}
    both = [_failed_job(path, client_id=n, tracking_id=n, **fields) for n in ("1", "2")]
    # One deleted by hand has nothing left in the folder.
    gone = _failed_job(path, client_id="3", tracking_id=None, status=JobStatus.DELETED)
    client = _Client()
    client.queue = list
    client.history = lambda: [*both, gone]
    client.categories = lambda: [ClientCategory("mm-tv", ROOT)]

    remove_jobs(client, ["1", "2"], mapper=mapper)

    assert not (lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02").exists()
    assert sorted(job.client_id for job in client.removed) == ["1", "2"]


# === Temp files ===


def _temp(folder, age):
    fd, path = tempfile.mkstemp(prefix=".mediaman-part-", dir=folder)
    os.close(fd)
    os.utime(path, (NOW - age, NOW - age))
    return os.path.basename(path)


def test_only_old_temp_files_are_swept(tmp_path):
    old = _temp(tmp_path, MIN_TEMP_AGE + 60)
    fresh = _temp(tmp_path, 60)
    future = _temp(tmp_path, -3600)

    removed = sweep_temp(str(tmp_path), NOW, MIN_TEMP_AGE)

    assert removed == [old]
    assert sorted(os.listdir(tmp_path)) == sorted([fresh, future])


def test_a_sweep_leaves_lookalikes_links_and_folders(tmp_path):
    media = tmp_path / "Some Show - S01E01.mkv"
    media.write_bytes(b"media")
    names = [".mediaman-part-abc", ".mediaman-part-abcdefghi", "x.mediaman-part-abcdefgh"]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / ".mediaman-part-linkxxxx").symlink_to(media)
    (tmp_path / ".mediaman-part-folderxx").mkdir()
    for name in [*names, media.name, ".mediaman-part-linkxxxx", ".mediaman-part-folderxx"]:
        os.utime(tmp_path / name, (NOW - 10 * MIN_TEMP_AGE,) * 2, follow_symlinks=False)

    assert sweep_temp(str(tmp_path), NOW, MIN_TEMP_AGE) == []
    assert len(os.listdir(tmp_path)) == 6
    assert media.read_bytes() == b"media"


def test_a_sweep_refuses_a_threshold_a_running_copy_could_fall_under(tmp_path):
    with pytest.raises(ValueError):
        sweep_temp(str(tmp_path), NOW, 60)


def test_a_job_folder_that_cannot_be_read_counts_as_one_the_client_may_write_into(
    mapper, monkeypatch
):
    def is_dir(path, **_kw):
        raise OSError(errno.EIO, "Input/output error", str(path))

    monkeypatch.setattr(Path, "is_dir", is_dir)
    job = replace(_JOB, output_path=f"{ROOT}/Some.Show.S01E02")
    assert writes_direct(_Client(), job, mapper)


def _unpack_failed(number, **kw):
    """As NZBGet lists a failed unpacking: a folder of the job's own, and the one of its name."""
    return _failed_job(
        f"{ROOT}/Some.Show.S01E02", client_id=number, tracking_id=number,
        dest_dir=f"/downloads/intermediate/Some.Show.S01E02.#{number}", **kw,
    )  # fmt: skip


@pytest.mark.parametrize("imported", [False, True], ids=["two failed", "and one imported"])
def test_failed_jobs_of_one_name_go_and_the_last_takes_the_folder(lib, mapper, imported):
    jobs = [_unpack_failed("7"), _unpack_failed("8")]
    if imported:
        jobs.append(_unpack_failed("9", removal_deletes_files=False, status=JobStatus.COMPLETED))
    folder = lib / ".mediaman-incoming" / "mm-tv" / "Some.Show.S01E02"
    client = _Client()
    client.queue = list
    client.history = lambda: [job for job in jobs if job not in client.removed]
    client.categories = lambda: [ClientCategory("mm-tv", ROOT)]

    for job in jobs:
        assert folder.is_dir()
        done = remove_jobs(client, [job.tracking_id], mapper=mapper)
        assert done[job.tracking_id].outcome is Outcome.REMOVED

    assert client.removed == jobs and not folder.exists()


@pytest.mark.parametrize(
    ("inter", "dest"),
    [
        ("", "/downloads/intermediate/Some.Show.S01E02.#7"),
        ("/downloads/intermediate", f"{ROOT}/Some.Show.S01E02"),
        ("/downloads/intermediate", "/downloads/intermediate/Some.Show.S01E02.#8"),
    ],
    ids=["no InterDir", "the category folder", "another job's number"],
)
def test_a_shared_folders_entry_stays_unless_the_client_surely_deletes_only_the_jobs_own(
    lib, mapper, inter, dest
):
    client = _Client()
    client.inter_dir = lambda: inter
    job = replace(_unpack_failed("7"), dest_dir=dest)

    done = remove_job(
        client, job, category_root=ROOT, mapper=mapper, sharer=lambda: Sharer.FINISHED
    )

    assert done.outcome is Outcome.KEPT and client.removed == []
