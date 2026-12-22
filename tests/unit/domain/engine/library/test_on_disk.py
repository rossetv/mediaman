"""Looking at media files on disks that may not answer."""

from __future__ import annotations

import threading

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
