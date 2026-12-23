"""A file whose release was tagged in languages nobody asked for is marked as such, and goes for
nothing but a copy that is in the right one."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Result, _tracking
from mediaman.domain.engine.importing.select import find_grab
from mediaman.domain.engine.library import dubbed, namesakes, store
from tests.unit.domain.engine.test_mixed_shows import Home, _videos
from tests.unit.domain.engine.test_shows_of_one_name import ISO, RIGHT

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


def _marked(show) -> list[int]:
    """The files of the show a look finds to be in the wrong language."""
    dubbed.look_over(show.conn)
    rows = show.conn.execute(
        "SELECT id FROM engine_episode_files WHERE other_show_state = ?", (namesakes.DUBBED,)
    )
    return [file for (file,) in rows]


@pytest.fixture
def show(conn, monkeypatch, tmp_path):
    w = _Dubs(conn, monkeypatch, tmp_path)
    w.show_is(original_language="en")
    yield w
    for runner in w.runners:
        runner.stop()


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
def test_a_file_whose_tags_may_name_the_shows_language_or_say_nothing_is_not_marked(
    show, release, languages
):
    show.tagged(1, release, languages)
    assert _marked(show) == []


@pytest.mark.parametrize("wanted", ["da", "de"])
def test_a_file_in_the_language_that_is_wanted_is_not_marked(show, wanted):
    show.tagged(1)
    show.show_is(profile_overrides=f'{{"preferred_language": "{wanted}"}}')
    assert bool(_marked(show)) is (wanted != "da")


def test_nothing_is_marked_where_the_shows_own_language_is_not_known(show):
    show.tagged(1)
    show.show_is(original_language=None)
    assert _marked(show) == []


def test_a_language_in_the_title_of_the_episode_is_no_tag(show):
    show.tagged(1)
    show.conn.execute(
        "UPDATE engine_episodes SET title = 'The Danish Guest' WHERE id = ?", (show.eps[0],)
    )
    assert _marked(show) == []


def test_a_copy_a_person_picked_is_not_marked(show):
    show.download(DANISH.format(1), "a.mkv", minutes=23, there=23, picked=True, tracking="pick")
    file = store.get_episode(show.conn, show.eps[0])["file_id"]
    assert store.get_episode_file(show.conn, file)["languages"] == '["da"]'
    assert _marked(show) == []


def test_the_mark_goes_once_the_language_is_wanted(show):
    file = show.tagged(1)
    assert _marked(show) == [file]
    show.show_is(profile_overrides='{"preferred_language": "da"}')
    assert _marked(show) == []
    assert show.state_of(file) is None


def test_the_file_goes_once_the_right_copy_is_in_and_its_subtitles_stay(show):
    show.tagged(1)
    [file] = _marked(show)
    row = store.get_episode_file(show.conn, file)
    old = show.folder(show.old) / row["relative_path"]
    beside = old.with_suffix(".en.srt")
    beside.write_text("1")
    show.set(file, size_bytes=old.stat().st_size)
    namesakes.replace_wrong(show.conn)
    done, _ = show.download(RIGHT, "a.mkv", minutes=23, there=23)
    assert done.result is Result.IMPORTED
    now = store.get_episode(show.conn, show.eps[0])["file_id"]
    assert now != file and store.get_episode_file(show.conn, file) is None
    # What is left is the new copy, wherever it was put.
    assert [w.split("|")[0] for w in _videos(show.root)] == ["new video"]
    assert any(
        name.endswith(".en.srt") for *_, names in os.walk(show.folder(show.old)) for name in names
    )


def test_a_copy_that_may_be_another_shows_is_not_looked_for_but_goes_in_for_a_file_being_replaced(
    show,
):
    show.add_newer()
    show.lengths(23, 23)  # both shows run alike: a length tells nothing
    show.tagged(1)
    [file] = _marked(show)
    namesakes.replace_wrong(show.conn)
    silent = "Harbour.Lights.S01E01.1080p.WEB-DL.x264-GRP"
    assert show.search(silent) == []
    done, _ = show.download(silent, "a.mkv", minutes=23, there=23)
    assert done.result is Result.IMPORTED
    assert store.get_episode(show.conn, show.eps[0])["file_id"] != file


@pytest.mark.parametrize("why", [namesakes.DUBBED, namesakes.LACKS])
def test_a_file_counts_as_none_once_it_is_being_replaced_whatever_for(show, why):
    show.tagged(1)
    [file] = _marked(show)
    show.download("x", episodes=[show.eps[0]], tracking="later")
    assert find_grab(show.conn, _tracking("later")).filled == {show.eps[0]}
    namesakes.replace_wrong(show.conn)
    show.set(file, other_show_why=why)
    assert find_grab(show.conn, _tracking("later")).filled == frozenset()


@pytest.mark.parametrize("newer", [55, 23], ids=["told by length", "runs alike"])
def test_the_mark_stays_through_a_look_at_whose_the_files_are(show, newer):
    show.add_newer()
    show.lengths(23, newer)
    file = show.tagged(1)
    _marked(show)
    show.look_over()
    assert show.state_of(file) == namesakes.DUBBED


def test_a_look_that_finds_nothing_new_writes_nothing(show):
    show.tagged(1)
    assert dubbed.look_over(show.conn) == 1
    before = show.conn.total_changes
    assert dubbed.look_over(show.conn) == 0
    assert show.conn.total_changes == before


def test_a_file_of_a_bare_dub_is_not_marked(show):
    show.tagged(1, "Harbour.Lights.S01E{:02d}.DUBBED.1080p.WEB.H264-GRP", '["en"]')
    show.show_is(original_language="ja", profile_overrides='{"preferred_language": "de"}')
    assert _marked(show) == []


@pytest.mark.parametrize("outcome", ["none_taken", search_state.ALL_LEFT_OUT])
def test_a_search_that_took_nothing_says_that_the_right_copy_is_not_offered(show, outcome):
    job = search_state.enqueue(show.conn, Unit("tv", show.old, 1), "backlog", ISO)
    show.conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (ISO, job))
    show.conn.commit()
    state.finish_search_job(show.conn, job, outcome, ISO)

    rows = [{"episode": show.eps[0], "season": 1}]

    assert namesakes._is_over(show.conn, show.old, rows, ISO, {})
