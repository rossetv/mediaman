"""Two shows share a name, a British one whose guide gives its episodes numbers alone and an
American one whose guide has titles, and most of what is posted under the name is the American
one's. The British one gets its own, and still gets what does not say whose it is."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import GrabRefused, RejectionKind, TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.importing.run import Result, not_placed_reason
from mediaman.domain.engine.library import namesakes, store, wanted
from mediaman.domain.engine.live import actions
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import wishes

from .test_shows_of_one_name import ISO, NOW, world  # noqa: F401

AMERICAN = ("Nine Cooks Compete", "Midnight Supper: Just the Sole", "Audition Relay", "The Finale")
#: What the British show is tagged with.
TAG = 7911


def _name(n: int, *, said: str = "", what: str = "2160p.WEB-DL.H.265-GRP", show="Cooking.Duel"):
    return ".".join(filter(None, (show, f"S01E{n:02d}", said, what)))


def _uk(n: int, what: str = "1080p.WEB-DL.H.264-GRP") -> str:
    return _name(n, what=what, show="Cooking.Duel.UK")


@pytest.fixture
def duel(world):  # noqa: F811
    """The British show is what is searched for; its season 2 is there too."""
    guide = [f"Episode {n}" for n in range(1, 5)]
    world.old, world.eps = world.show("Cooking Duel", 911, 2005, 45, guide, "2005-02-21")
    world.new, _ = world.show("Cooking Duel (2010)", 912, 2010, 45, AMERICAN, "2010-07-27")
    world.later = store.add_episode(
        world.conn, world.old, 2, 1, title="Episode 1", air_date_utc="2006-02-21"
    )
    store.add_alias(world.conn, "series", world.old, "Cooking Duel UK", "tmdb")
    world.conn.execute("UPDATE engine_series SET original_language = 'en'")
    world.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (world.new,))
    namesakes.link(world.conn)
    world.conn.commit()
    world.unit, world.tags = Unit("tv", world.old, 1), {"tvdbid": TAG}
    return world


# --- What a name leaves open ----------------------------------------------


def test_a_release_that_says_its_country_goes_before_a_better_one_only_tagged_as_the_shows(duel):
    assert duel.search(_name(1), _uk(1)) == [_uk(1)]


def test_of_two_that_do_not_say_the_tagged_one_goes_first(duel, monkeypatch):
    tagged, untagged = _name(1, what="1080p.WEB-DL.H.264-GRP"), _name(1)
    items = type(duel.slots()[0].client)._items
    monkeypatch.setattr(
        type(duel.slots()[0].client),
        "_items",
        lambda self: [
            i if i.title == tagged else i.__class__(**{**vars(i), "tvdbid": None})
            for i in items(self)
        ],
    )
    assert duel.search(untagged, tagged) == [tagged]


def test_a_show_whose_uploads_never_say_its_country_still_gets_every_episode(duel):
    names = [_name(n) for n in range(1, 5)]
    assert sorted(duel.search(*names)) == names


PACK = "Cooking.Duel.S01.2160p.WEB-DL.H.265-GRP"


def test_a_season_in_doubt_brings_the_episodes_nothing_surer_does(duel):
    runner, grabber = duel.runner(PACK, _uk(1))
    search_state.enqueue(duel.conn, duel.unit, "backlog", ISO)
    runner.run_next()
    assert dict(zip(grabber.names, grabber.episodes, strict=True)) == {
        _uk(1): (duel.eps[0],),
        PACK: tuple(duel.eps[1:]),
    }


def test_a_season_in_doubt_brings_what_is_missing_beside_a_file_that_is_there(duel):
    there = duel.file(duel.old, [duel.eps[0]], _uk(1), quality="WEBDL-1080p")
    runner, grabber = duel.runner(PACK)
    search_state.enqueue(duel.conn, duel.unit, "backlog", ISO)
    runner.run_next()
    assert (grabber.names, grabber.episodes) == ([PACK], [tuple(duel.eps[1:])])

    files = [f"Cooking.Duel.S01E0{n}.2160p.WEB-DL.H.265-GRP.mkv" for n in range(1, 5)]
    done, _ = duel.download(PACK, *files, minutes=45, there=45, episodes=duel.eps[1:])
    assert done.result is Result.IMPORTED
    now = [store.get_episode(duel.conn, e)["file_id"] for e in duel.eps]
    assert now[0] == there and None not in now


# --- The feed ---------------------------------------------------------------


def test_the_feed_leaves_what_does_not_say_whose_it_is_to_the_next_search(duel):
    silent = _name(1)
    # Searched just now, for the last of many times: the longest pause there is begins.
    for ago in range(20, -1, -1):
        at = (NOW - timedelta(days=ago)).isoformat()
        job = search_state.enqueue(duel.conn, duel.unit, "backlog", at)
        duel.conn.execute(
            "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?, outcome = 'none_found'"
            " WHERE id = ?",
            (at, at, job),
        )
        duel.conn.commit()
    assert duel.feed(silent) == []
    # The feed asks for no search of its own, however much it brings.
    assert search_state.waiting_units(duel.conn) == set()

    due = planner.due_searches(duel.conn, NOW + timedelta(days=1))
    assert duel.unit in [d.unit for d in due]
    assert duel.search(silent) == [silent]


def test_the_feed_takes_at_once_what_says_whose_it_is(duel):
    assert duel.feed(_name(1), _uk(1)) == [_uk(1)]


def test_the_feed_takes_a_silent_name_that_no_other_show_has(duel):
    alone, _ = duel.show("Quiet Garden", 913, 2015, 45, ("One",), "2015-02-21")
    duel.tags = {"tvdbid": 7913}
    name = "Quiet.Garden.S01E01.1080p.WEB-DL.H.264-GRP"
    assert duel.feed(name) == [name]


# --- A dub ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "taken"),
    [
        ("DANISH", False),
        ("GERMAN.FRENCH", False),
        ("GERMAN.DL", True),
        ("DANISH.ENGLISH", True),
        ("MULTi", True),
    ],
)
def test_a_dub_alone_is_refused_where_another_show_has_the_name(duel, said, taken):
    assert bool(duel.search(_name(1, said=said))) is taken


@pytest.mark.parametrize("wants", ["profile", "original", "nobody knows the original"])
def test_a_dub_the_title_or_its_rules_want_is_taken(duel, wants):
    if wants == "profile":
        duel.conn.execute("UPDATE engine_quality_profiles SET preferred_language = 'da'")
    else:
        code = "da" if wants == "original" else None
        duel.conn.execute("UPDATE engine_series SET original_language = ?", (code,))
    duel.conn.commit()
    assert duel.search(_name(1, said="DANISH")) != []


def test_english_is_foreign_to_no_show_whose_rules_name_no_language(duel):
    duel.conn.execute("UPDATE engine_series SET original_language = 'ja'")
    duel.conn.commit()
    assert duel.search(_name(1, said="ENGLISH")) != []
    assert duel.search(_name(1, said="DANISH")) == []
    duel.conn.execute("UPDATE engine_quality_profiles SET preferred_language = 'de'")
    duel.conn.commit()
    assert duel.search(_name(1, said="ENGLISH")) == []


def test_a_dub_of_a_show_with_a_name_of_its_own_is_taken_as_ever(duel):
    alone, _ = duel.show("Quiet Garden", 913, 2015, 45, ("One",), "2015-02-21")
    duel.conn.execute("UPDATE engine_series SET original_language = 'en'")
    duel.conn.commit()
    duel.unit, duel.tags = Unit("tv", alone, 1), {}
    assert duel.search("Quiet.Garden.S01E01.DANISH.1080p.WEB-DL.H.264-GRP") != []


def test_the_word_of_a_language_in_an_episodes_title_makes_no_dub_of_it(duel):
    duel.conn.execute(
        "UPDATE engine_episodes SET title = 'Dining German' WHERE id = ?", (duel.eps[0],)
    )
    duel.conn.commit()
    assert duel.search(_name(1, said="Dining.German")) != []


# --- Words where the episode's title goes -----------------------------------


@pytest.mark.parametrize(
    ("n", "said", "taken"),
    [
        (1, "Nine.Cooks.Compete.Part.1", False),
        (2, "Midnight.Supper", False),
        (3, "Once.More.Audition.Relay.Part.2", False),
        # Words that are no title of the other's, or that any show may use.
        (1, "Fish.Supper", True),
        (3, "Auditions.3", True),
        (4, "Grand.Final.Part.1", True),
        (2, "Just.for.Fun", True),
        # Another episode's title is not this one's.
        (2, "Nine.Cooks.Compete.Part.1", True),
    ],
)
def test_a_part_of_the_others_title_refuses_a_release_where_the_guide_has_none(
    duel, n, said, taken
):
    assert bool(duel.search(_name(n, said=said))) is taken


@pytest.mark.parametrize("ours", ["TBA", "21 February 2005", None])
def test_a_guide_that_has_only_a_date_or_nothing_has_no_title(duel, ours):
    duel.conn.execute("UPDATE engine_episodes SET title = ? WHERE id = ?", (ours, duel.eps[0]))
    duel.conn.commit()
    assert duel.search(_name(1, said="Nine.Cooks.Compete.Part.1")) == []


def test_a_part_of_the_others_title_refuses_nothing_that_says_or_has_its_own(duel):
    british = _name(1, said="Nine.Cooks.Compete.Part.1", show="Cooking.Duel.UK")
    assert duel.search(british) == [british]
    duel.conn.execute(
        "UPDATE engine_episodes SET title = 'The First Heat' WHERE id = ?", (duel.eps[0],)
    )
    duel.conn.commit()
    silent = _name(1, said="Nine.Cooks.Compete.Part.1")
    assert duel.search(silent) == [silent]


@pytest.mark.parametrize("ours", ["TBA", "Episode 3"])
def test_a_remake_gets_an_episode_its_guide_has_yet_to_name_as_the_old_show_did(duel, ours):
    old = ("The Lost Garden", "A Quiet Storm", "The Hidden Door", "Last Train Home")
    first, _ = duel.show("Old Manor", 921, 2005, 45, old, "2005-02-21")
    remake, _ = duel.show(
        "Old Manor (2024)", 922, 2024, 45, (*old[:2], ours, "Later"), "2024-02-21"
    )
    duel.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (first,))
    namesakes.link(duel.conn)
    duel.conn.commit()
    duel.unit, duel.tags = Unit("tv", remake, 1), {"tvdbid": 7922}
    third = "Old.Manor.S01E03.The.Hidden.Door.1080p.WEB-DL.H.264-GRP"
    assert duel.search(third) == [third]


# --- The release a person had replaced ---------------------------------------


@pytest.mark.parametrize(
    ("size", "taken"),
    [(0, False), (int(1.8 * 1024**3), False), (5 * 1024**3, True), (1024**3, True)],
    ids=["size not known", "a post of the file", "too small to be of it", "far too large"],
)
def test_the_release_of_a_file_a_person_had_replaced_is_not_fetched_again(duel, size, taken):
    # Nothing here fetched the file: it lay in the library.
    wrong, other = _name(1), _name(1, what="1080p.WEB-DL.H.264-OTHER")
    file = duel.file(duel.old, [duel.eps[0]], wrong)
    duel.conn.execute(
        "UPDATE engine_episode_files SET size_bytes = ?, other_show_state = 'unsure',"
        " other_show = 'Cooking Duel (2010)' WHERE id = ?",
        (size, file),
    )
    duel.conn.commit()
    namesakes.settle(duel.conn, file, replace=True)
    assert duel.search(wrong) == ([wrong] if taken else [])
    assert duel.search(wrong, other) == [wrong if taken else other]


def test_another_copy_a_person_asked_for_is_not_the_one_the_library_was_given(duel):
    there, other = _uk(1), _uk(1, "1080p.WEB-DL.H.264-OTHER")
    duel.file(duel.old, [duel.eps[0]], there, quality="WEBDL-1080p")
    runner, grabber = duel.runner(there, other)
    job = runner._queue_retry(duel.unit, NOW, frozenset({duel.eps[0]}), asked=True)
    runner.run_job(job)
    assert grabber.names == [other]


# --- A group that posts the other show -----------------------------------------

BAD, GOOD = "720p.WEB-DL.H.264-ELSE", "720p.WEB-DL.H.264-GRP"


def _held(duel, *numbers, inside="Cooking.Duel.2010.S01E{n:02d}.mkv"):
    """Downloads by the group of BAD, whose file inside names the other show."""
    for n in numbers:
        done, grab = duel.download(
            _name(n, what=BAD), inside.format(n=n), minutes=45, episodes=[duel.eps[n - 1]],
            tracking=f"held-{n}",
        )  # fmt: skip
        (duel.job / inside.format(n=n)).unlink(missing_ok=True)
        yield done, grab


def test_a_group_whose_files_named_another_show_three_times_is_taken_no_more(duel):
    held = _held(duel, 1, 2, 3)
    for _ in range(2):
        assert next(held)[1]["state"] == "held"
    assert duel.search(_name(4, what=BAD)) == [_name(4, what=BAD)]
    assert next(held)[1]["state"] == "held"
    assert duel.search(_name(4, what=BAD)) == []
    assert duel.search(_name(4, what=BAD), _name(4, what=GOOD)) == [_name(4, what=GOOD)]
    # One that says it is the show's is taken, whoever posts it.
    assert duel.search(_uk(4, BAD)) == [_uk(4, BAD)]
    # The other show may have all of them.
    duel.conn.execute("UPDATE engine_series SET monitored = 1")
    duel.conn.commit()
    duel.unit, duel.tags = Unit("tv", duel.new, 1), {"tvdbid": 7912}
    assert duel.search(_name(4, what=BAD)) == [_name(4, what=BAD)]


@pytest.mark.parametrize("marked", [False, True], ids=["proved", "proved, and yet replaced"])
def test_a_group_a_file_of_which_is_the_shows_own_is_not_refused(duel, marked):
    duel.conn.execute(
        "UPDATE engine_episode_files SET release_group = 'ELSE', other_show_state = ? WHERE id = ?",
        ("asked" if marked else None, duel.file(duel.old, [duel.later], _uk(1, BAD))),
    )
    duel.conn.commit()
    assert len(list(_held(duel, 1, 2, 3))) == 3
    assert bool(duel.search(_name(4, what=BAD))) is not marked


def test_downloads_nothing_told_the_show_of_count_against_no_group(duel):
    for done, _ in _held(duel, 1, 2, 3, inside="Cooking.Duel.S01E{n:02d}.mkv"):
        assert done.result is Result.IMPORTED
    marks = duel.conn.execute("SELECT other_show_state FROM engine_episode_files").fetchall()
    assert {row[0] for row in marks} == {namesakes.TAKEN}
    assert duel.search(_name(4, what=BAD)) == [_name(4, what=BAD)]


def test_what_is_under_way_by_such_a_group_is_stopped_and_searched_for_again(duel):
    # The other show has one of that number too.
    store.add_episode(duel.conn, duel.new, 2, 1, title="Pilot", air_date_utc="2011-02-21")
    duel.conn.commit()
    held = _held(duel, 1, 2, 3)
    next(held), next(held)

    def under_way(ref, name, episode, **fields):
        fields = {"unsure": 1, "asked": 1, **fields}
        grab = state.begin_grab(
            duel.conn, tracking_id=ref, kind="tv", title_id=duel.old, release_title=name,
            origin="backlog", now=ISO, episode_ids=[episode], **fields,
        )  # fmt: skip
        state.set_grab_state(duel.conn, grab, "downloading", ISO)
        return grab

    theirs = under_way("one", _name(1, what=BAD).replace("S01", "S02"), duel.later)
    others = under_way("two", _name(4, what=GOOD), duel.eps[3])
    next(held)

    stopped = state.get_grab(duel.conn, theirs)
    assert (stopped["state"], stopped["last_error"]) == ("cancelled", state.LIKE_ANOTHERS)
    assert state.get_grab(duel.conn, others)["state"] == "downloading"
    # Its own season first, then that of what was stopped, still as the person's.
    assert duel.next == [Unit("tv", duel.old, 1), Unit("tv", duel.old, 2)]
    assert state.asked_items(duel.conn, "tv", duel.old, 2) == {duel.later}


@pytest.mark.parametrize("own", ["picked by a person", "says it is the show's"])
def test_what_is_surely_the_shows_goes_on_downloading(duel, own):
    held = _held(duel, 1, 2, 3)
    next(held), next(held)
    grab = state.begin_grab(
        duel.conn, tracking_id="mine", kind="tv", title_id=duel.old, now=ISO, origin="press",
        release_title=_name(4, what=BAD) if own == "picked by a person" else _uk(4, BAD),
        episode_ids=[duel.eps[3]],
        unsure=int(own == "picked by a person"), picked=int(own == "picked by a person"),
    )  # fmt: skip
    state.set_grab_state(duel.conn, grab, "downloading", (NOW + timedelta(minutes=1)).isoformat())
    next(held)
    assert state.get_grab(duel.conn, grab)["state"] == "downloading"


def test_what_says_by_its_title_that_it_is_the_shows_goes_on_downloading(duel):
    duel.conn.execute(
        "UPDATE engine_episodes SET title = 'The First Heat Begins' WHERE id = ?", (duel.later,)
    )
    # The other show's guide has none there, so no more than a sign speaks for this one.
    store.add_episode(duel.conn, duel.new, 2, 1, title="Episode 1", air_date_utc="2011-02-21")
    duel.conn.commit()
    held = _held(duel, 1, 2, 3)
    next(held), next(held)
    grab = _under_way(duel, f"Cooking.Duel.S02E01.The.First.Heat.Begins.{BAD}", duel.later)
    next(held)
    assert state.get_grab(duel.conn, grab)["state"] == "downloading"


@pytest.mark.parametrize("theirs", ["the one held", "the one stopped"])
def test_a_persons_request_stays_theirs_beside_a_download_nobody_asked_for(duel, theirs):
    held = _held(duel, 1, 2)
    next(held), next(held)
    first = _under_way(duel, _name(3, what=BAD), duel.eps[2], asked=int(theirs == "the one held"))
    _under_way(duel, _name(4, what=BAD), duel.eps[3], asked=int(theirs == "the one stopped"))
    failures.release_failed(duel.conn, first, MAYBE, now=ISO, next_release=lambda _unit: None)
    later = (NOW + timedelta(seconds=2)).isoformat()
    state.hold_failed_grab(
        duel.conn, first, later, error=not_placed_reason(1, "its name"), in_doubt=True
    )
    asked = duel.eps[2] if theirs == "the one held" else duel.eps[3]
    assert state.asked_items(duel.conn, "tv", duel.old, 1) == {asked}


def test_downloads_proved_to_be_another_shows_count_against_a_group_too(duel):
    # The show itself runs so much shorter that a length bears out the name inside.
    duel.conn.execute("UPDATE engine_series SET runtime_minutes = 23 WHERE id = ?", (duel.old,))
    duel.conn.commit()
    for _, grab in _held(duel, 1, 2, 3):
        assert grab["state"] == "failed" and grab["last_error"].startswith(state.OTHER_SHOW)
    assert duel.search(_name(4, what=BAD)) == []


def test_one_a_person_says_is_the_shows_never_counts_against_its_group_again(duel):
    held = _held(duel, 1, 2, 3)
    next(held), next(held), next(held)
    assert duel.search(_name(4, what=BAD)) == []
    actions.use_kept(
        duel.conn, "on", "held-3", replace=(), now=NOW, client=None, mapper=PathMapper([])
    )
    assert duel.search(_name(4, what=BAD)) != []
    inside = "Cooking.Duel.2010.S01E03.mkv"
    (duel.job / inside).write_bytes(f"new video|held-3|{inside}|".encode().ljust(90, b"x"))
    assert duel.again().result is Result.IMPORTED

    file = store.get_episode(duel.conn, duel.eps[2])["file_id"]
    assert wanted.file_vanished(duel.conn, "episode", file) == 1
    assert store.get_episode(duel.conn, duel.eps[2])["file_id"] is None
    assert duel.search(_name(4, what=BAD)) != []


def test_a_person_may_pick_a_release_of_such_a_group_and_it_is_left_alone(duel):
    for _ in _held(duel, 1, 2, 3):
        pass
    name = _name(4, what=BAD)
    runner, _ = duel.runner(name)
    [offered] = runner.search_releases(TitleKey("tv", 911), 1)
    [why] = offered.rejections
    assert why.kind is RejectionKind.GROUP and "Cooking Duel (2010)" in why.text
    assert offered.takeable(replace_existing=True, picked=True)
    assert not offered.takeable(replace_existing=True)

    class _Client:
        def add_nzb(self, *_args) -> str:
            return "77"

    slot = runner._indexers[0]
    slot.client.fetch_nzb = lambda _url: b"<nzb>example</nzb>"
    grabber = Grabber(_Client(), {slot.id: slot}, duel.status, connect=lambda: duel.conn)
    verdict, ctx = runner.verdict_for(offered, replace_existing=True)
    with pytest.raises(GrabRefused):
        grabber.grab(verdict, ctx, origin="press", replace_existing=True)
    ref = grabber.grab(verdict, ctx, origin="press", replace_existing=True, picked=True)

    # One more is held; the picked one goes on.
    fifth = store.add_episode(
        duel.conn, duel.old, 1, 5, title="Episode 5", air_date_utc="2005-03-21"
    )
    another = _under_way(duel, _name(5, what=BAD), fifth)
    failures.release_failed(duel.conn, another, MAYBE, now=ISO, next_release=lambda _unit: None)
    [picked] = duel.conn.execute("SELECT * FROM engine_grabs WHERE tracking_id = ?", (ref,))
    assert (picked["state"], picked["picked"]) == ("queued", 1)


# --- Failures that are none of the season's ---------------------------------------

#: Why a download is held whose file names the other show.
MAYBE = f"{state.MAYBE_OTHER_SHOW}{state.NAMES}Cooking Duel (2010), and nothing else tells"


def _under_way(duel, name, episode, **fields):
    grab = state.begin_grab(
        duel.conn, tracking_id=name, kind="tv", title_id=duel.old, release_title=name,
        guid=f"guid-{name}", origin="backlog", now=ISO, episode_ids=[episode],
        **{"unsure": 1, **fields},
    )  # fmt: skip
    state.set_grab_state(duel.conn, grab, "downloading", ISO)
    return grab


def _fails(duel, n, why) -> list[int]:
    grab = _under_way(duel, _name(1, what=f"1080p.WEB-DL.H.264-G{n}"), duel.eps[0])
    return failures.release_failed(duel.conn, grab, why, now=ISO, next_release=lambda _unit: None)


def _is_due(duel, after: timedelta) -> bool:
    return duel.unit in [d.unit for d in planner.due_searches(duel.conn, NOW + after)]


def test_downloads_that_were_another_shows_are_no_failures_of_the_season(duel):
    proved = f"{state.OTHER_SHOW}Cooking Duel (2010), not Cooking Duel (2005)"
    for n in range(state.FAILURE_CAP * 2):
        assert _fails(duel, n, proved if n % 2 else MAYBE) == []
    assert state.given_up_items(duel.conn, "tv", duel.old) == set()
    assert _is_due(duel, timedelta(days=1))
    own = [_fails(duel, 100 + n, "par FAILURE") for n in range(state.FAILURE_CAP)]
    assert own == [[]] * (state.FAILURE_CAP - 1) + [[1]]
    assert state.given_up_items(duel.conn, "tv", duel.old) == set(duel.eps)
    # Later ones of another show's neither lift that nor tell of it again.
    assert _fails(duel, 200, MAYBE) == []
    assert state.given_up_items(duel.conn, "tv", duel.old) == set(duel.eps)


@pytest.mark.parametrize(("own", "back"), [(0, True), (7, True), (8, False)])
def test_a_season_that_gave_up_through_them_alone_comes_back_by_itself(duel, own, back):
    for n in range(8):
        _fails(duel, n, "par FAILURE" if n < own else MAYBE)
    # As an earlier version left it, which counted them all.
    duel.conn.execute("UPDATE engine_wanted_attempts SET failures = 8, gave_up_at = ?", (ISO,))
    duel.conn.commit()
    assert _is_due(duel, timedelta(days=1)) is back
    assert (state.given_up_items(duel.conn, "tv", duel.old) == set()) is back
    if own == 7:
        # It gives up, and is told of, once one more fails by itself.
        assert _fails(duel, 9, "par FAILURE") == [1]
        assert not _is_due(duel, timedelta(days=1))


# --- One wrong copy after another --------------------------------------------------


def _all_taken(duel, names: Iterable[str], inside="Cooking.Duel.2010.S01E01.mkv", minutes=45):
    """What is fetched for the first episode, one after another, until nothing more is, each
    download's file being named *inside*."""
    names, fetched = list(names), []
    while new := [n for n in duel.search(*names) if n not in fetched]:
        fetched.append(new[0])
        duel.download(
            new[0], inside, minutes=minutes, episodes=[duel.eps[0]], tracking=f"w{len(fetched)}"
        )
        (duel.job / inside).unlink(missing_ok=True)
    return fetched


def _copies(n: int, group: str = "") -> list[str]:
    return [_name(1, what=f"v{i}x.720p.WEB-DL.x264{group.format(i=i)}") for i in range(n)]


@pytest.mark.parametrize("group", ["", "-GR{i:02d}"], ids=["no group", "a group each"])
def test_after_eight_wrong_copies_a_season_takes_only_what_says_whose_it_is(duel, group):
    assert len(_all_taken(duel, _copies(12, group))) == 8
    silent, by_id_alone = _name(2, what=GOOD), f"BBC.{_uk(3)}"
    assert duel.search(silent) == duel.search(by_id_alone) == duel.feed(by_id_alone) == []
    assert duel.search(_uk(2)) == duel.feed(_uk(2)) == [_uk(2)]
    # It is no failure of the season, which is searched for as ever.
    assert state.given_up_items(duel.conn, "tv", duel.old) == set()
    assert _is_due(duel, timedelta(days=1))
    # Another season has a count of its own.
    store.add_episode(duel.conn, duel.new, 2, 1, title="Pilot", air_date_utc="2011-02-21")
    duel.conn.commit()
    duel.unit = Unit("tv", duel.old, 2)
    second = silent.replace("S01E02", "S02E01")
    assert duel.search(second) == [second]


def test_wrong_copies_by_the_id_alone_end_at_eight_though_no_other_show_shares_the_name(duel):
    show, duel.eps = duel.show("Quiet Garden", 913, 2015, 45, ("One",), "2015-02-21")
    old = "Quiet.Garden.S01E01.1080p.WEB-DL.H.264-OLD"
    file = duel.file(show, duel.eps, old, quality="WEBDL-1080p")
    # A person has it replaced.
    duel.conn.execute(
        "UPDATE engine_episode_files SET other_show_state = 'again', size_bytes = 5 WHERE id = ?",
        (file,),
    )
    duel.conn.commit()
    duel.old, duel.unit, duel.tags = show, Unit("tv", show, 1), {"tvdbid": 7913}
    names = [f"BBC.Quiet.Garden.S01E01.v{i}x.720p.WEB-DL.x264-GR{i:02d}" for i in range(12)]
    # Tagged as the show's, under a name it is not known by, and none runs as it does.
    assert len(_all_taken(duel, names, "BBC.Quiet.Garden.S01E01.mkv", 75)) == 8
    right = "Quiet.Garden.S01E01.720p.WEB-DL.H.264-GRP"
    assert duel.search(right) == [right]


@pytest.mark.parametrize("alone", [True, False], ids=["a name of its own", "a shared name"])
def test_copies_left_as_the_file_there_stays_make_no_season_wary(duel, alone):
    show, episode = duel.old, duel.eps[0]
    silent = _name(1, what=GOOD)
    if alone:
        show, [episode] = duel.show("Quiet Garden", 913, 2015, 45, ("One",), "2015-02-21")
        duel.unit, duel.tags = Unit("tv", show, 1), {"tvdbid": 7913}
        silent = "BBC.Quiet.Garden.S01E01.1080p.WEB-DL.H.264-GRP"
    for n in range(9):
        grab = state.begin_grab(
            duel.conn, tracking_id=f"s{n}", kind="tv", title_id=show, guid=f"s{n}", origin="backlog",
            release_title=f"{silent}{n}", now=ISO, episode_ids=[episode],
        )  # fmt: skip
        state.set_grab_state(duel.conn, grab, "downloading", ISO)
        why = f"{state.MAYBE_OTHER_SHOW}{state.FILE_STAYS}it is better than what was fetched"
        failures.release_failed(duel.conn, grab, why, now=ISO, next_release=lambda _unit: None)
    assert duel.search(silent) == [silent]


def test_eight_wrong_seasons_are_enough_for_the_one_episode_missing(duel):
    for episode in duel.eps[:3]:
        duel.file(duel.old, [episode], _uk(1), name=f"{episode}.mkv", quality="WEBDL-1080p")
    names = [f"Cooking.Duel.S01.v{i}x.1080p.WEB-DL.x264-GR{i:02d}" for i in range(12)]
    fetched = []
    while new := [n for n in duel.search(*names) if n not in fetched]:
        fetched.append(new[0])
        inside = [f"Cooking.Duel.2010.S01E{n:02d}.mkv" for n in range(1, 5)]
        duel.download(
            new[0], *inside, minutes=45, there=45, episodes=duel.eps[3:],
            tracking=f"p{len(fetched)}",
        )  # fmt: skip
        for name in inside:
            (duel.job / name).unlink(missing_ok=True)
    assert len(fetched) == 8


def test_a_person_who_asks_again_lifts_it(duel):
    assert len(_all_taken(duel, _copies(8))) == 8
    silent = _name(2, what=GOOD)
    assert duel.search(silent) == []
    runner, grabber = duel.runner(silent)
    runner._clock = lambda: NOW + timedelta(minutes=1)
    runner.press(duel.unit)
    until = time.monotonic() + 5
    while not grabber.names and time.monotonic() < until:
        time.sleep(0.01)
    assert grabber.names == [silent]
    assert duel.search(silent) == [silent]


@pytest.mark.parametrize("wrong", [7, 8])
def test_an_admin_who_says_no_to_copies_neither_lifts_it_nor_adds_to_it(duel, wrong):
    for _ in _held(duel, 1, 2):
        pass
    for n in range(wrong - 2):
        _fails(duel, n, MAYBE)
    found = _name(3, what="720p.WEB-DL.H.264-FOUND")
    job = search_state.enqueue(duel.conn, duel.unit, "backlog", ISO)
    duel.conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?,"
        " outcome = 'unsure_no_space'",
        (ISO, ISO),
    )
    duel.conn.commit()
    lacked = json.dumps([{"kind": "room", "reason": "no_space", "text": ""}])
    parsed = {"unsure": True, "episode_ids": [duel.eps[2]]}
    release = {"guid": f"guid-{found}", "release_title": found, "size_bytes": 5, "rank": 0}
    later = (NOW + timedelta(days=1)).isoformat()
    state.record_candidates(
        duel.conn, job, [release | {"rejection": lacked, "parsed": parsed}], later
    )
    silent = _name(4, what=GOOD)
    runner, grabber = duel.runner(silent)
    parts = RuntimeParts(
        mode="on", connect=lambda: duel.conn, runner=runner, grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: NOW + timedelta(minutes=1))
    [asked] = wishes.in_question(duel.conn, NOW)

    engine.answer_found(asked.ref, use=False)
    for ref in ("held-1", "held-2"):
        engine.remove_kept(ref)

    until = time.monotonic() + 5
    ended = "SELECT outcome FROM engine_search_jobs WHERE reason = 'press' AND finished_at NOTNULL"
    while not (done := duel.conn.execute(ended).fetchall()) and time.monotonic() < until:
        time.sleep(0.01)
    assert done, "the search it starts has ended"
    taken = [] if wrong == 8 else [silent]
    assert grabber.names == taken
    assert duel.search(silent) == taken


def test_what_a_season_waits_for_in_doubt_is_stopped_with_its_eighth_wrong_copy(duel):
    for n in range(7):
        _fails(duel, n, MAYBE)
    queued = [
        _under_way(duel, _name(2, what=GOOD), duel.eps[1]),
        _under_way(duel, _name(3, what=GOOD), duel.eps[2], picked=1),
        _under_way(duel, _uk(4), duel.eps[3], unsure=0),
    ]
    _fails(duel, 7, MAYBE)
    states = [state.get_grab(duel.conn, grab)["state"] for grab in queued]
    assert states == ["cancelled", "downloading", "downloading"]


@pytest.mark.parametrize("how", ["its names contradict", "how long it runs"])
def test_every_reason_that_names_the_other_show_counts_against_a_group(duel, how):
    inside, minutes = "Cooking.Duel.2005.S01E01.Nine.Cooks.Compete.mkv", 45
    if how == "how long it runs":
        # The other show has the name as an alias alone, so a length leaves it open.
        inside, minutes = "Cooking.Duel.S01E01.mkv", 60
        store.add_alias(duel.conn, "series", duel.new, "Cooking Duel", "tmdb")
        duel.conn.execute(
            "UPDATE engine_series SET title = 'Kitchen Trial', runtime_minutes = 60 WHERE id = ?",
            (duel.new,),
        )
        duel.conn.execute("UPDATE engine_series SET runtime_minutes = 23 WHERE id = ?", (duel.old,))
        namesakes.link(duel.conn)
        duel.conn.commit()
    assert len(_all_taken(duel, _copies(6, "-ELSE"), inside, minutes)) == 3


def test_a_doubt_that_names_no_show_counts_against_no_group(duel):
    for n in range(4):
        state.add_blocklist(
            duel.conn, "tv", duel.old, _name(n + 1, what=BAD), ISO,
            reason=f"{state.MAYBE_OTHER_SHOW}a person has it replaced",
        )  # fmt: skip
    assert failures.groups_of_others(duel.conn, duel.old) == {}


def test_clearing_the_blocked_releases_starts_the_counts_again(duel):
    for n in range(8):
        _fails(duel, n, MAYBE)
    # As an earlier version left it, which counted them all.
    duel.conn.execute("UPDATE engine_wanted_attempts SET failures = 8, gave_up_at = ?", (ISO,))
    duel.conn.commit()
    silent = _name(2, what=GOOD)
    assert duel.search(silent) == []

    actions.unblock(duel.conn, "on", TitleKey("tv", 911), None, now=NOW + timedelta(minutes=1))

    assert state.given_up_items(duel.conn, "tv", duel.old) == set()
    assert _is_due(duel, timedelta(days=1))
    assert duel.search(silent) == [silent]
    assert _fails(duel, 50, "par FAILURE") == []


def test_clearing_what_was_no_other_shows_leaves_a_season_given_up(duel):
    for n in range(8):
        _fails(duel, n, "par FAILURE")
    actions.unblock(duel.conn, "on", TitleKey("tv", 911), None, now=NOW + timedelta(minutes=1))
    assert state.given_up_items(duel.conn, "tv", duel.old) == set(duel.eps)
