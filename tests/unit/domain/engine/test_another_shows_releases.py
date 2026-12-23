"""Two shows share a name, a British one whose guide gives its episodes numbers alone and an
American one whose guide has titles, and most of what is posted under the name is the American
one's. The British one gets its own, and still gets what does not say whose it is."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Result
from mediaman.domain.engine.library import namesakes, store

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
    assert (stopped["state"], stopped["last_error"]) == ("cancelled", state.ANOTHERS_GROUP)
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
        release_title=_name(4, what=BAD), episode_ids=[duel.eps[3]],
        unsure=int(own == "picked by a person"), picked=int(own == "picked by a person"),
    )  # fmt: skip
    state.set_grab_state(duel.conn, grab, "downloading", (NOW + timedelta(minutes=1)).isoformat())
    next(held)
    assert state.get_grab(duel.conn, grab)["state"] == "downloading"
