"""What becomes of a finished download that is not what it was fetched for: it goes, its release is
blocked, and the next one is fetched until enough have failed. Nobody is asked."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing import run
from mediaman.domain.engine.importing.run import Folder, Result
from mediaman.domain.engine.library import namesakes, store
from tests.unit.domain.engine.test_dubbed_files import DANISH, _Dubs
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NOW, RIGHT

EPISODE = "Harbour.Lights.S01E01.1080p.WEB-DL.H.264-{}"
PACK = "Harbour.Lights.S01.1080p.WEB-DL.H.264-{}"
DOUBLE = "Harbour.Lights.S01E01E02.1080p.WEB-DL.H.264-{}"
OWN = "Harbour.Lights.S01E02.1080p.WEB-DL.H.264-OWN"

MARKS = [
    pytest.param(("asked", "dubbed"), id="its language"),
    pytest.param(("asked", "lacks"), id="another show's"),
    pytest.param(("again", "taken"), id="taken in doubt"),
]


@pytest.fixture
def show(conn, monkeypatch, tmp_path):
    """A show no other shares its name with, whose guide says that an episode runs an hour."""
    w = _Dubs(conn, monkeypatch, tmp_path)
    w.show_is(original_language="en", runtime_minutes=60)
    yield w
    for runner in w.runners:
        runner.stop()


@pytest.fixture
def two(show):
    """The same with another show of its name."""
    show.add_newer()
    show.lengths(58, 90)
    return show


def _comes(
    show,
    minutes,
    *,
    release="Harbour.Lights.S01E01.1080p.WEB-DL.H.264-ONE",
    file=None,
    size=0,
    there=60,
    **parts,
):
    """A download of *release* finishes; its folder holds nothing of the one before it. Its file is
    as large as that of any other, but for *size*."""
    for old in show.job.iterdir():
        old.unlink()
    name = file or f"{release}.mkv"
    [(n,)] = show.conn.execute("SELECT COUNT(*) FROM engine_grabs")
    tracking = f"t{n}" + ("+" * (60 + size) if size else "")
    parts = {"tracking": tracking, "minutes": minutes, "there": there, **parts}
    return show.download(release, *([name] if isinstance(name, str) else name), **parts)


def _file_of(show, n=1):
    return store.get_episode(show.conn, show.eps[n - 1])["file_id"]


def _there(show, file):
    row = store.get_episode_file(show.conn, file)
    return row is not None and (show.folder(show.old) / row["relative_path"]).exists()


def _blocked(show):
    rows = show.conn.execute("SELECT release_title FROM engine_blocklist").fetchall()
    return {name for (name,) in rows}


def _mark(show, file, mark=("asked", "dubbed")):
    show.set(file, other_show_state=mark[0], other_show_why=mark[1])


# --- A length nobody listed --------------------------------------------------


def test_a_copy_of_the_wrong_length_goes_and_the_next_is_fetched(show):
    done, grab = _comes(show, 29)
    assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
    assert (grab["state"], show.next) == ("failed", [Unit("tv", show.old, 1)])
    assert _blocked(show) == {grab["release_title"]} and "29 of 60 minutes" in grab["last_error"]
    assert show.eps[0] in show.missing()


def test_a_second_release_that_runs_as_long_shows_the_guide_wrong_and_goes_in(show):
    _comes(show, 29)
    done, _ = _comes(show, 30, release=EPISODE.format("TWO"), size=1)
    assert done.result is Result.IMPORTED and _file_of(show) is not None


@pytest.mark.parametrize(
    ("release", "minutes"),
    [
        pytest.param("Harbour Lights S01E01 1080p WEB-DL H 264 ONE", 29, id="the same post again"),
        pytest.param(EPISODE.format("TWO"), 35, id="another length"),
    ],
)
def test_no_other_copy_shows_the_guide_wrong(show, release, minutes):
    _comes(show, 29)
    # The size of what is in it differs all the same.
    assert _comes(show, minutes, release=release, size=1)[0].result is Result.FAILED
    assert _file_of(show) is None


def test_two_groups_copies_of_one_source_vouch_for_one_another_though_nearly_of_a_size(show):
    _comes(show, 29, size=5000)
    done, _ = _comes(show, 29, release=EPISODE.format("TWO"), size=5001)
    assert done.result is Result.IMPORTED


def test_one_groups_two_qualities_of_an_episode_do_not_vouch_for_one_another(show):
    _comes(show, 29, release="Harbour.Lights.S01E01.720p.WEB-DL.H.264-ONE", size=1)
    assert _comes(show, 29, size=2)[0].result is Result.FAILED
    assert failures.lift_refusals(show.conn, ISO) == 0


@pytest.mark.parametrize("size", [5001, 9000], ids=["nearly of a size", "clearly another size"])
def test_a_copy_that_names_no_group_vouches_only_by_a_clearly_different_size(show, size):
    _comes(show, 29, size=5000)
    done, _ = _comes(show, 29, release="Harbour.Lights.S01E01.720p.HDTV.x264", size=size)
    assert done.result is (Result.IMPORTED if size == 9000 else Result.FAILED)


def test_the_very_same_file_under_another_name_shows_nothing(show):
    _comes(show, 29)
    two = "Harbour.Lights.S01E01.720p.HDTV.x264-TWO"
    assert _comes(show, 29, release=two)[0].result is Result.FAILED


def test_lengths_that_agree_tell_nothing_where_another_show_has_the_name(two):
    for group in ("ONE", "TWO", "THREE"):
        done, _ = _comes(two, 29, release=EPISODE.format(group), size=len(group))
        assert done.result is Result.FAILED
    assert _file_of(two) is None


def test_copies_cut_short_beside_a_whole_file_do_not_vouch_for_one_another(show):
    """What the library had showed them to be cut, though it is to be replaced since."""
    whole = show.tagged(1, languages='["en"]')
    for size in (1, 2):
        release = EPISODE.format("ABC"[size])
        _comes(show, 30, release=release, size=size, there=58, origin="upgrade")
    _mark(show, whole)
    assert _comes(show, 30, there=58)[0].result is Result.FAILED
    assert _file_of(show) == whole


def _once_held(show, group, minutes, why="mediaman couldn’t place the video in this download: x"):
    """A download that an earlier version held for a person, and what hands it over again."""
    _, grab = _comes(show, minutes, release=EPISODE.format(group), size=len(group))
    show.conn.execute(
        "UPDATE engine_grabs SET state = 'held', our_fault = 1, last_error = ?, ran = NULL"
        " WHERE id = ?",
        (why, grab["id"]),
    )
    show.conn.commit()
    [file], again = show.job.iterdir(), show.again
    held = file.read_bytes()

    def hand_over():
        for old in show.job.iterdir():
            old.unlink()
        file.write_bytes(held)
        return again()

    return grab["id"], hand_over


def test_what_was_held_before_goes_and_two_that_agree_may_be_fetched_again(show):
    held = [_once_held(show, group, 29) for group in ("ONE", "THREE")]
    assert _blocked(show) == {EPISODE.format("ONE"), EPISODE.format("THREE")}
    assert state.fail_kept(show.conn, ISO) == 2
    for grab, hand_over in held:
        done = hand_over()
        assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
        assert state.get_grab(show.conn, grab)["state"] == "failed"
    assert failures.lift_refusals(show.conn, ISO) == 2
    # Neither is there any more, but each may be fetched, and then goes in.
    assert _blocked(show) == set() and _file_of(show) is None
    assert show.search(EPISODE.format("ONE")) == [EPISODE.format("ONE")]
    assert _comes(show, 29, release=EPISODE.format("ONE"), size=9)[0].result is Result.IMPORTED


@pytest.mark.parametrize(
    "why",
    [
        "The videos’ names don’t say which episode each one is",
        "The video’s name doesn’t say which episode it is",
        "NZBGet kept 1 of the 4 videos: it gave them all one name",
        "It’s being put in its place",
    ],
)
def test_every_hold_for_a_person_ends(show, why):
    grab, _ = _once_held(show, "ONE", 29, why)
    assert state.fail_kept(show.conn, ISO) == 1
    assert state.get_grab(show.conn, grab)["state"] == "failed"


def test_a_download_held_for_a_disk_is_left_as_it_is(show):
    grab, _ = _once_held(show, "ONE", 29, "the root folder /tv is not mounted")
    assert state.fail_kept(show.conn, ISO) == 0
    assert state.get_grab(show.conn, grab)["state"] == "held"


# --- Nothing is fetched without end ------------------------------------------


@pytest.mark.parametrize(
    ("release", "file", "minutes"),
    [
        pytest.param(EPISODE, None, 29, id="length"),
        pytest.param(EPISODE, "Quiet.Orchard.S01E01.mkv", 60, id="name"),
        pytest.param(EPISODE, "Harbour.Lights.S01E03.mkv", 60, id="number"),
        pytest.param(PACK, ["a8f3kq0.mkv", "b77zpl1.mkv"], 60, id="a pack nobody can place"),
    ],
)
def test_eight_refused_downloads_end_the_fetching(show, release, file, minutes):
    """An indexer that never runs out of releases, each refused for the same reason."""
    packs = fetched = 0
    while (not fetched or show.next) and fetched < 30:
        group = f"{chr(65 + fetched)}RP"
        if not show.search(release.format(group)):
            # Of such packs no third is taken: it goes on with single episodes.
            assert release is PACK
            release, file, minutes = EPISODE, None, 29
        fetched += 1
        packs += release is PACK
        episodes = show.eps[:2] if release is PACK else None
        done, _ = _comes(
            show, minutes, release=release.format(group), file=file, episodes=episodes,
            renamed_alike=lambda _job: 0,
        )  # fmt: skip
        assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
    assert fetched == state.FAILURE_CAP and packs in (0, failures.PACKS_UNTOLD)
    [row] = planner.attempts(show.conn).values()
    # By itself it is looked for once a week from then on.
    week = planner.next_search_at(NOW, gave_up_at=NOW, last_searched_at=NOW) - NOW
    assert row["gave_up_at"] is not None and week == timedelta(days=7)


def _fetched_in_ten_rounds(show, copies, reason="backlog", **download):
    """How often each of *copies*, a release and its size, is fetched while both stay on offer."""
    count = 0
    for _ in range(10):
        failures.lift_refusals(show.conn, ISO)
        for release, size in copies:
            if show.search(release, reason=reason):
                count += 1
                done, _ = _comes(show, release=release, size=size, **download)
                assert done.result is Result.FAILED
    return count


def test_one_post_under_two_names_is_fetched_once_under_each(show):
    copies = [(EPISODE.format("ONE"), 0), (EPISODE.format("ONE") + "-Repost", 0)]
    assert _fetched_in_ten_rounds(show, copies, minutes=29) == 2


def test_two_far_longer_copies_are_each_fetched_once_for_a_good_file(show):
    show.set(show.tagged(1, "Harbour.Lights.S01E01.720p.HDTV.x264-OWN", '["en"]'),
             quality_name="HDTV-720p", quality_known=1)  # fmt: skip
    longer = "Harbour.Lights.S01E01.EXTENDED.1080p.WEB-DL.H.264-{}"
    copies = [(longer.format("ONE"), 1), (longer.format("TWO"), 40)]
    assert (
        _fetched_in_ten_rounds(show, copies, "cutoff", minutes=130, there=60, origin="upgrade") == 2
    )


@pytest.mark.parametrize("two", [True, False], ids=["two that agree", "one alone"])
def test_copies_refused_for_a_file_that_is_marked_as_wrong_later_are_freed_if_they_agree(show, two):
    file = show.tagged(1, "Harbour.Lights.S01E01.720p.HDTV.x264-OWN", '["en"]')
    longer = "Harbour.Lights.S01E01.EXTENDED.1080p.WEB-DL.H.264-{}"
    _comes(show, 130, release=longer.format("ONE"), size=1, origin="upgrade")
    if two:
        _comes(show, 131, release=longer.format("TWO"), size=2, origin="upgrade")
    both = _blocked(show)
    assert failures.lift_refusals(show.conn, ISO) == 0 and _blocked(show) == both

    _mark(show, file, ("asked", "lacks"))

    freed = 2 if two else 0
    assert failures.lift_refusals(show.conn, ISO) == freed
    assert _blocked(show) == (set() if freed else both)
    assert failures.lift_refusals(show.conn, ISO) == 0
    if freed:
        assert _comes(show, 130, release=longer.format("ONE"), size=1)[0].result is Result.IMPORTED


def test_a_release_freed_once_for_its_length_is_not_freed_again(show, monkeypatch):
    """Whatever has the two refused though they agree."""
    monkeypatch.setattr(run, "_refused", lambda _conn, _grab: [])
    copies = [(EPISODE.format("ONE"), 1), (EPISODE.format("TWO"), 40)]
    assert _fetched_in_ten_rounds(show, copies, minutes=29) == 4


def test_a_release_in_another_language_is_not_even_fetched_for_a_file_that_is_wrong_for_that(show):
    _mark(show, show.tagged(1))
    assert show.search(DANISH.format(1).replace("GRP", "NEW")) == []


def test_a_dub_on_its_way_already_does_not_take_the_place_of_one_marked_for_its_language(show):
    wrong = show.tagged(1)
    _mark(show, wrong)
    done, _ = _comes(show, 60, release=DANISH.format(1).replace("GRP", "NEW"))
    assert done.result is Result.FAILED and _file_of(show) == wrong


# --- A good file stays -------------------------------------------------------

SHAPES = {
    "pack": (PACK, [f"Harbour.Lights.S01E0{n}.1080p.WEB-DL.H.264-NEW.mkv" for n in (1, 2)], 60),
    "double": (DOUBLE, None, 120),
}


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("origin", ["backlog", "upgrade"])
@pytest.mark.parametrize("quality", ["WEBDL-1080p", "Bluray-2160p"])
@pytest.mark.parametrize("shape", SHAPES)
def test_what_comes_for_a_wrong_file_puts_nothing_over_the_good_one_beside_it(
    show, shape, quality, origin, asked
):
    wrong, good = show.tagged(1), show.tagged(2, OWN, '["en"]')
    show.set(good, quality_name=quality)
    _mark(show, wrong)
    release, files, minutes = SHAPES[shape]
    done, _ = _comes(
        show, minutes, release=release.format("NEW"), file=files, episodes=show.eps[:2],
        origin=origin, asked=asked,
    )  # fmt: skip
    assert _file_of(show, 2) == good and _there(show, good)
    # Of a pack the other episode goes in all the same.
    assert (_file_of(show, 1) != wrong) is (shape == "pack")
    assert (done.result, done.folder) == (
        (Result.IMPORTED if shape == "pack" else Result.FAILED),
        Folder.MAY_GO,
    )


@pytest.mark.parametrize("shape", SHAPES)
def test_a_better_one_by_the_rules_of_the_title_goes_over_both(show, shape):
    wrong, good = show.tagged(1), show.tagged(2, OWN, '["en"]')
    show.set(good, quality_name="HDTV-720p", quality_resolution=720, quality_source="television")
    _mark(show, wrong)
    release, files, minutes = SHAPES[shape]
    _comes(show, minutes, release=release.format("NEW"), file=files, episodes=show.eps[:2])
    assert _file_of(show, 2) not in (None, good) and _file_of(show) not in (None, wrong)


def test_a_file_a_person_keeps_stays(show):
    kept = show.tagged(1)
    _mark(show, kept, ("kept", "dubbed"))
    # Sent for as a better copy, before they said so.
    done, _ = _comes(show, 60, origin="upgrade")
    assert done.result is not Result.IMPORTED and _file_of(show) == kept


# --- What a file being replaced as wrong says --------------------------------


@pytest.mark.parametrize("mark", MARKS)
def test_the_length_of_a_file_being_replaced_as_wrong_says_nothing_of_the_new_copy(two, mark):
    old = two.tagged(1)
    _mark(two, old, mark)
    assert _comes(two, 58, release=RIGHT, there=43)[0].result is Result.IMPORTED
    assert _file_of(two) != old


@pytest.mark.parametrize("mark", MARKS)
def test_a_copy_cut_short_does_not_take_the_place_of_a_longer_wrong_one(two, mark):
    old = two.tagged(1)
    _mark(two, old, mark)
    done, _ = _comes(two, 30, release=RIGHT, there=58)
    assert done.folder is Folder.MAY_GO and _file_of(two) == old


@pytest.mark.parametrize("mark", [None, *MARKS])
def test_files_being_replaced_as_wrong_do_not_tell_how_long_the_show_runs(two, mark):
    """Two files run as the other show's do, though their names say they are this one's."""
    for n, title in ((2, "The.Lamp.Returns"), (3, "The.South.Mole")):
        file = two.tagged(n, f"Harbour.Lights.S01E{n:02d}.{title}.1080p.WEB-GRP")
        if mark:
            _mark(two, file, mark)
    two.conn.execute("UPDATE engine_episode_files SET length_seconds = 5400")
    two.conn.commit()
    [other] = namesakes.namesakes(two.conn, two.old)
    files = namesakes.files_of(two.conn, two.old)
    asked = (two.conn, files, [(1, 1)], other, 5400.0)
    assert namesakes.runs_so_itself(*asked, read=lambda _p: None) is (mark is None)


# --- Wrong files of the library ----------------------------------------------


def _states(show):
    return [show.state_of(_file_of(show, n)) for n in range(1, len(show.eps) + 1)]


@pytest.fixture
def seven(show):
    """Seven files of the show are in a language nobody asked for."""
    show.eps += [
        store.add_episode(show.conn, show.old, 1, n, air_date_utc="2005-02-21")
        for n in range(len(show.eps) + 1, 8)
    ]
    for n in range(1, 8):
        show.set(show.tagged(n), other_show_state="dubbed")
    return show


def _replaced(show, n):
    """The right copy of an episode has come in."""
    show.tagged(n, f"Harbour.Lights.S01E{n:02d}.1080p.WEB-NEW", '["en"]')


def test_five_wrong_files_of_a_show_are_replaced_first_and_the_next_as_those_are_in(seven):
    assert namesakes.replace_wrong(seven.conn) == 5
    assert _states(seven) == ["asked"] * 5 + ["dubbed"] * 2
    assert seven.missing() == set(seven.eps[:5])
    assert namesakes.replace_wrong(seven.conn) == 0
    _replaced(seven, 1)
    assert namesakes.replace_wrong(seven.conn) == 1
    assert _states(seven)[5:] == ["asked", "dubbed"]


def test_what_came_and_is_wrong_again_waits_a_week_and_holds_nothing_up(seven):
    namesakes.replace_wrong(seven.conn, ISO)
    for n in range(1, 6):
        _replaced(seven, n)
    seven.set(_file_of(seven, 3), other_show_state="dubbed")
    assert namesakes.replace_wrong(seven.conn, ISO) == 2
    assert _states(seven)[2] == "dubbed"
    assert namesakes.replace_wrong(seven.conn, (NOW + namesakes.REST).isoformat()) == 1


@pytest.mark.parametrize(
    ("mark", "goes"),
    [("replace", True), ("lacks", True), ("outside", True), ("dubbed", True)]
    + [(doubt, False) for doubt in ("length", "runs", "unsure", "torn", "beside", "double")]
    + [("taken", False), ("kept", False)],
)
def test_only_a_file_surely_wrong_is_replaced_by_itself(show, mark, goes):
    show.set(show.tagged(1), other_show_state=mark)
    assert namesakes.replace_wrong(show.conn) == int(goes)
    assert (show.eps[0] in show.missing()) is goes


def test_what_is_not_wanted_or_was_picked_is_not_replaced(show):
    show.set(show.tagged(1), other_show_state="dubbed")
    show.conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (show.eps[0],))
    show.conn.commit()
    _, grab = _comes(show, 60, release=EPISODE.replace("E01", "E02").format("ONE"),
                     episodes=[show.eps[1]], picked=True)  # fmt: skip
    show.set(_file_of(show, 2), other_show_state="dubbed")
    assert grab["state"] == "imported" and namesakes.replace_wrong(show.conn) == 0


def test_a_file_whose_number_the_guide_dropped_is_not_replaced(show):
    """Nothing is looked for under that number, so it would stay as one being replaced for good."""
    file = show.tagged(1)
    show.set(file, other_show_state="dubbed")
    show.conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ? WHERE id = ?", (ISO, show.eps[0])
    )
    show.conn.commit()
    assert namesakes.replace_wrong(show.conn) == 0
    assert show.state_of(file) == "dubbed"


# --- What a person refused ----------------------------------------------------


def test_a_release_a_person_refused_is_never_taken_for_the_title_again(show):
    name = EPISODE.format("ONE")
    assert show.search(name) == [name]
    state.refuse_file(show.conn, "tv", show.old, name, ISO)
    again = "Harbour Lights S01E01 1080p WEB-DL H 264-ONE"
    assert show.search(name) == [] == show.search(again)
    assert show.search(EPISODE.format("TWO")) != []
