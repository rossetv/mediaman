"""Looking at media files on disks that may not answer."""

from __future__ import annotations

import threading
import time

import pytest

from mediaman.domain.engine.library import on_disk


def test_a_silent_disk_is_given_up_on_and_not_asked_again_until_it_answers(monkeypatch):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.05)
    back, asked, answered = threading.Event(), [], threading.Event()

    def hang(folder):
        asked.append(folder)
        back.wait(10)
        answered.set()
        return "there"

    for _ in range(2):
        with pytest.raises(on_disk.DiskSilent):
            on_disk.look("/media/hung", hang)
    assert asked == ["/media/hung"]

    back.set()
    assert answered.wait(5)
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 5)
    while "/media/hung" in on_disk._silent:
        threading.Event().wait(0.01)
    assert on_disk.look("/media/hung", lambda _: "there") == "there"


def test_folders_on_one_silent_disk_are_waited_for_together(monkeypatch, tmp_path):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)
    back = threading.Event()
    real = on_disk._folder
    monkeypatch.setattr(
        on_disk, "_folder", lambda p: real(p) if p == str(tmp_path) else back.wait(10) and None
    )
    waited: list[float] = []
    wait = on_disk._Look.wait
    monkeypatch.setattr(
        on_disk._Look, "wait", lambda self, seconds: waited.append(seconds) or wait(self, seconds)
    )

    found = on_disk.folders([str(tmp_path), "/media/a", "/media/b", "/media/c"])
    back.set()

    assert list(found) == [str(tmp_path)]
    assert sum(waited[1:]) < 0.4  # the first of the silent ones used up the time


def test_a_file_is_told_by_being_there_and_by_its_size_where_that_is_known(tmp_path):
    (tmp_path / "a.mkv").write_bytes(b"12345")
    here = str(tmp_path / "a.mkv")

    assert on_disk.unusable(str(tmp_path), {here: 5}) == {}
    assert on_disk.unusable(str(tmp_path), {here: 0}) == {}
    assert "another size" in on_disk.unusable(str(tmp_path), {here: 6})[here]
    gone = f"{tmp_path}/b.mkv"
    assert list(on_disk.unusable(str(tmp_path), {here: 5, gone: 5, str(tmp_path): 0})) == [
        gone,
        str(tmp_path),
    ]


def test_a_slow_disk_is_waited_for_as_long_as_it_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)
    monkeypatch.setattr(on_disk, "_size", lambda path: time.sleep(0.06) or 5)
    files = {f"{tmp_path}/{n}.mkv": 5 for n in range(10)}  # three times the wait in all

    assert on_disk.unusable(str(tmp_path), files) == {}


def test_a_disk_that_wakes_after_the_first_look_is_not_silent(tmp_path, monkeypatch):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)
    real, asleep = on_disk._folder, [True]

    def wakes(path):
        if asleep:
            asleep.pop()
            time.sleep(0.3)
        return real(path)

    monkeypatch.setattr(on_disk, "_folder", wakes)
    here, silent = on_disk.folders_and_silent([str(tmp_path), f"{tmp_path}/none"])
    asleep.append(True)
    looked = on_disk.look(str(tmp_path), wakes)

    assert (here, silent) == ({str(tmp_path): True}, set())
    assert looked == (True, True)


def test_a_folder_whose_earlier_look_was_given_up_on_is_waited_for_again(tmp_path, monkeypatch):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)
    back = threading.Event()
    assert on_disk.look_at_all([str(tmp_path)], lambda _: back.wait(10)) == {}
    threading.Timer(0.05, back.set).start()

    assert on_disk.look(str(tmp_path), lambda _: "there") == "there"


def test_a_folder_that_never_answers_is_told_apart_from_one_that_is_not_there(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.05)
    back, real = threading.Event(), on_disk._folder
    monkeypatch.setattr(
        on_disk, "_folder", lambda path: back.wait(10) if path == "/media/hung" else real(path)
    )

    found = on_disk.folders_and_silent([str(tmp_path), "/media/hung", f"{tmp_path}/none"])
    back.set()

    assert found == ({str(tmp_path): True}, {"/media/hung"})


@pytest.mark.parametrize(
    ("missing", "there", "too_many"),
    [(0, 0, False), (1, 0, True), (1, 2, False), (2, 18, True), (2, 19, False)],
)
def test_one_missing_file_is_a_file_gone_and_one_in_ten_a_disk_out(missing, there, too_many):
    assert on_disk.too_many_missing(missing, there) is too_many


def test_an_empty_file_is_not_the_one_listed_whatever_size_is_known(tmp_path):
    (tmp_path / "a.mkv").touch()

    wrong = on_disk.unusable(str(tmp_path), {f"{tmp_path}/a.mkv": 0})

    assert "empty" in wrong[f"{tmp_path}/a.mkv"]
