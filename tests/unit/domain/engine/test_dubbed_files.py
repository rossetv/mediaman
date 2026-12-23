"""A file whose release was tagged in languages nobody asked for is asked about, once and with the
rest of its show, and goes for nothing but a copy that is in the right one."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.engine.importing.run import Result, _tracking
from mediaman.domain.engine.importing.select import find_grab
from mediaman.domain.engine.library import dubbed, mixed, moves, namesakes, store
from tests.unit.domain.engine.test_mixed_shows import Home, _videos
from tests.unit.domain.engine.test_shows_of_one_name import RIGHT

DANISH = "Harbour.Lights.S01E{:02d}.DANISH.1080p.WEB.H264-GRP"
GERMAN = "Harbour.Lights.S01E{:02d}.GERMAN.1080p.WEB.H264-GRP"
PLAIN = "Harbour.Lights.S01E{:02d}.1080p.WEB.H264-GRP"


class _Dubs(Home):
    def tagged(self, n, release=DANISH, languages='["da"]', **fields) -> int:
        file = self.video("old", n, release=release.format(n) if release else release)
        self.set(file, languages=languages, **fields)
        return file

    def set(self, file, **fields) -> None:
        self.conn.execute(
            f"UPDATE engine_episode_files SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
            (*fields.values(), file),
        )
        self.conn.commit()

    def show_is(self, **fields) -> None:
        self.conn.execute(
            f"UPDATE engine_series SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
            (*fields.values(), self.old),
        )
        self.conn.commit()

    def asked(self) -> list[list[int]]:
        """The files of each question."""
        dubbed.look_over(self.conn)
        return [line.files for line in namesakes.lines(self.conn) if line.asks]

    def answer(self, file, *, replace) -> None:
        namesakes.settle(self.conn, file, replace=replace)


@pytest.fixture
def show(conn, monkeypatch, tmp_path):
    w = _Dubs(conn, monkeypatch, tmp_path)
    w.show_is(original_language="en")
    yield w
    for runner in w.runners:
        runner.stop()


def test_all_the_files_of_a_show_in_languages_nobody_asked_for_are_one_question(show):
    dubs = [show.tagged(1), show.tagged(2, GERMAN, '["de"]')]
    show.tagged(3, PLAIN, '["unknown"]')
    assert show.asked() == [dubs]
    [line] = namesakes.lines(show.conn)
    assert line.dubbed and namesakes.asks(show.conn, line)
    [said] = namesakes.problems(show.conn)
    assert "Harbour Lights (2005)" in said and "language" in said
    # It is no question of whose they are, which the files would be moved by.
    assert moves.questions(show.conn) == []


@pytest.mark.parametrize(
    ("release", "languages"),
    [
        ("Harbour.Lights.S01E{:02d}.DANISH.ENGLISH.1080p.WEB-GRP", '["da", "en"]'),
        ("Harbour.Lights.S01E{:02d}.GERMAN.DL.1080p.WEB-GRP", '["de", "unknown"]'),
        ("Harbour.Lights.S01E{:02d}.MULTi.1080p.WEB-GRP", '["multi"]'),
        (None, '["da"]'),
        ("", '["da"]'),
        (PLAIN, '["da"]'),
        (DANISH, "[]"),
    ],
    ids=["with its own", "with the first sound", "several", "no name", "empty", "no tag", "none"],
)
def test_a_file_whose_tags_may_name_the_shows_language_or_say_nothing_is_not_asked_about(
    show, release, languages
):
    show.tagged(1, release, languages)
    assert show.asked() == []


@pytest.mark.parametrize("wanted", ["da", "de"])
def test_a_file_in_the_language_that_is_wanted_is_not_asked_about(show, wanted):
    show.tagged(1)
    show.show_is(profile_overrides=f'{{"preferred_language": "{wanted}"}}')
    assert bool(show.asked()) is (wanted != "da")


def test_nothing_is_asked_where_the_shows_own_language_is_not_known(show):
    show.tagged(1)
    show.show_is(original_language=None)
    assert show.asked() == []


def test_a_language_in_the_title_of_the_episode_is_no_tag(show):
    show.tagged(1)
    show.conn.execute(
        "UPDATE engine_episodes SET title = 'The Danish Guest' WHERE id = ?", (show.eps[0],)
    )
    assert show.asked() == []


def test_a_copy_a_person_picked_is_not_asked_about(show):
    show.download(DANISH.format(1), "a.mkv", minutes=23, there=23, picked=True, tracking="pick")
    file = store.get_episode(show.conn, show.eps[0])["file_id"]
    assert store.get_episode_file(show.conn, file)["languages"] == '["da"]'
    assert show.asked() == []


def test_the_question_ends_once_the_language_is_wanted(show):
    file = show.tagged(1)
    assert show.asked() == [[file]]
    show.show_is(profile_overrides='{"preferred_language": "da"}')
    assert show.asked() == []
    assert show.state_of(file) is None


def test_a_file_kept_in_its_language_is_never_asked_about_again(show):
    show.add_newer()
    first, second = show.tagged(1), show.tagged(2)
    show.asked()
    show.answer(first, replace=False)
    show.look_over()
    assert show.asked() == []
    assert (show.state_of(first), show.state_of(second)) == (namesakes.KEPT, namesakes.KEPT)
    # One that comes later is.
    third = show.tagged(3)
    assert show.asked() == [[third]]


def test_a_file_asked_about_is_neither_searched_for_nor_replaced_by_itself(show):
    show.tagged(1)
    show.asked()
    assert show.eps[0] not in show.missing()
    assert show.search(RIGHT) == []


def test_only_a_yes_has_the_right_copy_looked_for_and_no_other_dub_is_taken(show):
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=True)
    assert show.eps[0] in show.missing()
    other = "Harbour.Lights.S01E01.DANISH.2160p.WEB.H265-OTHER"
    assert show.search(other) == []
    assert show.search(other, RIGHT) == [RIGHT]
    # Asked for, it stays the one file there until then, and is not asked about anew.
    assert show.asked() == [] and store.get_episode(show.conn, show.eps[0])["file_id"] == file


def test_the_file_goes_once_the_right_copy_is_in_and_its_subtitles_stay(show):
    show.tagged(1)
    [[file]] = show.asked()
    row = store.get_episode_file(show.conn, file)
    old = show.folder(show.old) / row["relative_path"]
    beside = old.with_suffix(".en.srt")
    beside.write_text("1")
    show.set(file, size_bytes=old.stat().st_size)
    show.answer(file, replace=True)
    done, _ = show.download(RIGHT, "a.mkv", minutes=23, there=23)
    assert done.result is Result.IMPORTED
    now = store.get_episode(show.conn, show.eps[0])["file_id"]
    assert now != file and store.get_episode_file(show.conn, file) is None
    # What is left is the new copy, wherever it was put.
    assert [w.split("|")[0] for w in _videos(show.root)] == ["new video"]
    assert any(
        name.endswith(".en.srt") for *_, names in os.walk(show.folder(show.old)) for name in names
    )
    assert show.asked() == []


def test_a_copy_that_may_be_another_shows_never_takes_the_place_of_a_file_being_replaced(show):
    show.add_newer()
    show.lengths(23, 23)  # both shows run alike: a length tells nothing
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=True)
    silent = "Harbour.Lights.S01E01.1080p.WEB-DL.x264-GRP"
    assert show.search(silent) == []
    done, _ = show.download(silent, "a.mkv", minutes=23, there=23)
    assert done.result is not Result.IMPORTED
    assert store.get_episode(show.conn, show.eps[0])["file_id"] == file
    assert [w.split("|")[0] for w in _videos(show.folder(show.old))] == ["old"]


def test_a_file_replaced_for_its_language_counts_as_a_good_one_until_then(show):
    """Nothing in doubt takes the place of a good file; of one that is another show's it may."""
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=True)
    show.download("x", episodes=[show.eps[0]], tracking="later")
    assert find_grab(show.conn, _tracking("later")).filled == {show.eps[0]}
    show.set(file, other_show_why=namesakes.LACKS)
    assert find_grab(show.conn, _tracking("later")).filled == frozenset()


def test_the_length_of_a_file_being_replaced_for_its_language_still_tells_the_shows(show):
    """The guide says 23 minutes and is wrong: the file there runs 45, as the new copy does."""
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=True)
    done, _ = show.download("The.Lamplighters.S01E01.1080p.WEB-GRP", "a.mkv", minutes=45, there=45)
    assert done.result is Result.IMPORTED


def test_a_yes_is_asked_again_where_another_file_is_wanted_since(show):
    show.tagged(1)
    show.tagged(2)
    wanted = "UPDATE engine_episodes SET monitored = ? WHERE id = ?"
    show.conn.execute(wanted, (0, show.eps[1]))
    show.conn.commit()
    [[first, second]] = show.asked()
    [line] = namesakes.lines(show.conn)
    show.conn.execute(wanted, (1, show.eps[1]))
    show.conn.commit()
    with pytest.raises(namesakes.Changed):
        namesakes.settle(show.conn, first, replace=True, shown=line.shown)
    assert show.state_of(first) == show.state_of(second) == namesakes.DUBBED
    [line] = namesakes.lines(show.conn)
    namesakes.settle(show.conn, first, replace=True, shown=line.shown)
    assert show.state_of(second) == namesakes.ASKED


def test_keep_takes_a_replacement_back_and_the_question_with_it(show):
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=True)
    [line] = namesakes.lines(show.conn)
    assert line.dubbed and not line.asks
    show.answer(file, replace=False)
    assert show.asked() == [[file]]


def test_a_file_that_is_another_shows_is_asked_about_as_that_alone(show):
    show.add_newer()
    theirs, dub = show.video("new", 1, release=DANISH.format(1)), show.tagged(2)
    show.set(theirs, languages='["da"]')
    # Whichever look comes first, how long it runs has the last word.
    dubbed.look_over(show.conn)
    show.look_over()
    assert show.asked() == [[theirs], [dub]]
    [about, language] = namesakes.lines(show.conn)
    assert (about.dubbed, language.dubbed) == (False, True)
    # On the card of whose the files are, the dub is this show's.
    asked = mixed.look(show.conn, about)
    assert (asked.count(mixed.THEIRS), asked.count(mixed.OURS)) == (1, 1)


@pytest.mark.parametrize("newer", [55, 23], ids=["told by length", "runs alike"])
def test_the_question_stands_beside_that_of_whose_the_files_are(show, newer):
    show.add_newer()
    show.lengths(23, newer)
    file = show.tagged(1)
    show.asked()
    show.look_over()
    assert show.state_of(file) == namesakes.DUBBED


def test_to_keep_a_dub_lets_go_no_download_that_waits_for_a_person(show):
    show.add_newer()
    show.lengths(23, 23)
    show.download(
        "Harbour.Lights.2024.S01E01.1080p.WEB-GRP", "a.mkv", minutes=23, there=23, tracking="held"
    )
    held = show.conn.execute("SELECT id FROM engine_grabs WHERE in_doubt = 1").fetchall()
    assert len(held) == 1
    show.tagged(1)
    [[file]] = show.asked()
    show.answer(file, replace=False)
    assert (
        show.conn.execute("SELECT state FROM engine_grabs WHERE in_doubt = 1").fetchone()[0]
        == "held"
    )


def test_a_look_that_finds_nothing_new_writes_nothing(show):
    show.tagged(1)
    assert dubbed.look_over(show.conn) == 1
    before = show.conn.total_changes
    assert dubbed.look_over(show.conn) == 0
    assert show.conn.total_changes == before
