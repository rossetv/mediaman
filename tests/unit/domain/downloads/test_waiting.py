"""What a person waits for, as GET /api/downloads/strip tells it."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Literal, NotRequired, get_args, get_origin, get_type_hints, is_typeddict

import pytest

from mediaman.domain.downloads import requested, titles, waiting
from mediaman.domain.engine.api import (
    NO_ROOM,
    NO_ROOM_CAME,
    NOT_FETCHED,
    Asks,
    EpisodeRef,
    EpisodeState,
    Health,
    QueueItem,
    TitleKey,
)
from mediaman.domain.engine.problems import Problem
from mediaman.shared.format import whole_minutes
from tests.unit.domain.downloads.test_titles import (
    AIRED,
    FILM,
    KEY,
    NOW,
    SHOW,
    _ask,
    _download,
    _gathered,
    _queued,
    _release,
    fake,
    people,
)

__all__ = ["fake", "people"]

FIXTURE = Path(__file__).parents[2] / "web/js/downloads_rows.json"


def _fits(value, told, at: str) -> None:
    """Fail, naming *at*, unless *value* is exactly of the type *told*."""
    if get_origin(told) is NotRequired:
        _fits(value, get_args(told)[0], at)
    elif is_typeddict(told):
        # Read here: the class itself does not see NotRequired in a postponed annotation.
        hints = get_type_hints(told, include_extras=True)
        needed = {name for name, hint in hints.items() if get_origin(hint) is not NotRequired}
        assert needed <= value.keys() <= hints.keys(), f"{at}: {sorted(value)}"
        for name, got in value.items():
            _fits(got, hints[name], f"{at}.{name}")
    elif get_origin(told) is Literal:
        assert value in get_args(told), f"{at}: {value!r}"
    elif get_origin(told) is list:
        for n, got in enumerate(value):
            _fits(got, get_args(told)[0], f"{at}[{n}]")
    elif get_args(told):
        if value is not None:
            _fits(value, get_args(told)[0], at)
    else:
        assert type(value) is told, f"{at}: {value!r}"


def test_the_made_up_answers_hold_every_moment_in_the_shape_the_server_sends():
    moments = json.loads(FIXTURE.read_text())["moments"]

    assert len(moments) == 16
    for name, seen in moments.items():
        assert seen["member"].keys() == {"rows"}, name
        _fits(seen["admin"]["rows"], list[waiting.WaitRow], name)
        _fits(seen["admin"]["quiet"], list[waiting.QuietCopy], name)
        _fits(seen["member"]["rows"], list[waiting.WaitRow], name)
        for row in seen["member"]["rows"]:
            assert (row["who"], row["size"], row["room_bytes"], row["copies"]) == (
                [],
                None,
                None,
                False,
            ), name


def _answer(conn, user: str = "alex", *, admin: bool = True, panel: bool = True) -> dict:
    titles.forget_built()
    return titles.glance(conn, KEY, user, admin=admin, panel=panel)


def _waited(
    conn, *queued: QueueItem, user: str = "alex", admin: bool = True, **more
) -> waiting.Waited:
    """What *user* waits for of a queue of *queued*, which nobody has drawn: no episode names."""
    found = titles.Built({}, tuple(_gathered(*queued, **more)))
    told = titles.items(conn, found, user, admin=admin)
    return waiting.waiting(conn, found, told, user, admin=admin, panel=True)


@pytest.mark.parametrize(("remaining", "minutes"), [(7200, 12), (7201, 13), (7199, 12)])
def test_a_download_has_the_same_minutes_left_wherever_it_is_shown(
    conn, people, fake, remaining, minutes
):
    fake.progress(_download(fake, size=9000), remaining, bytes_per_second=10)
    _ask(conn, "alex", FILM)

    answer = _answer(conn)

    (poster,), (tile,) = answer["rows"], answer["own"]
    opened = titles.answer(conn, KEY, "alex", admin=True)["items"][0]
    said = (whole_minutes(poster["left"]), tile["minutes"], opened["minutes"])
    assert said == (minutes, minutes, minutes)


@pytest.mark.parametrize(("remaining", "minutes"), [(3600, 12), (3601, 13)])
def test_a_show_of_two_downloads_has_the_same_minutes_left_wherever_it_is_shown(
    conn, people, remaining, minutes
):
    parts = [
        _queued("downloading", 1, n, size_bytes=9000, remaining_bytes=left, bytes_per_second=5)
        for n, left in ((1, 3600), (2, remaining))
    ]

    (row,) = _waited(conn, *parts).rows
    (opened,) = _gathered(*parts)

    assert (whole_minutes(row["left"]), opened.item["left"]) == (minutes, minutes)


def test_a_viewers_answer_holds_nothing_of_others_or_of_what_is_an_admins_alone(conn, people, fake):
    other = TitleKey("movie", 602)
    fake.know_movie(other.tmdb_id, "Quiet Harbour", year=2023)
    fake.add_title(FILM)
    fake.add_title(other)
    for key in (FILM, other):
        fake.offer(_release(key, f"Release.{key.tmdb_id}"))
    fake.run_searches()
    for queued in fake.queue():
        fake.progress(queued.ref, 1000, bytes_per_second=10)
    _ask(conn, "mia", FILM)
    _ask(conn, "jo", FILM)
    _ask(conn, "jo", other)

    admin = _answer(conn)
    seen = _answer(conn, "mia", admin=False)

    (row,) = seen["rows"]
    assert (row["who"], row["size"], row["room_bytes"], row["copies"], row["look"]) == (
        [],
        None,
        None,
        False,
        False,
    )
    assert (row["mine"], row["left"], row["press"]) == (True, 100, "forget")
    assert "quiet" not in seen
    told = json.dumps(seen)
    for secret in ('"jo"', "Quiet Harbour", "movie-602", '"size": {'):
        assert secret not in told
    assert next((r["key"], r["who"], r["size"]) for r in admin["rows"]) == (
        "movie-601",
        ["mia", "jo"],
        {"done": 3000, "total": 4000},
    )


def test_a_show_is_one_row_that_tells_what_comes_and_which_episodes_are_not_found(
    conn, people, fake
):
    fake.add_title(SHOW, frozenset({1, 2}))
    release = _release(SHOW, "S1E1", episodes=[EpisodeRef(1, 1)])
    fake.offer(release)
    fake.progress(fake.grab(release), 1000, bytes_per_second=10)
    for season in (1, 2):
        fake.searched(SHOW, season, times=1, due=NOW + timedelta(hours=1))
    _ask(conn, "mia", SHOW)

    answer = _answer(conn, "mia", admin=False)

    (row,) = answer["rows"]
    (own,) = answer["own"]
    assert (row["state"], row["seasons"], row["season"], row["ready"], row["of"]) == (
        "downloading",
        [1, 2],
        None,
        0,
        5,
    )
    states = [(e["season"], e["n"], e["state"]) for e in row["eps"]]
    assert states[:2] == [(1, 1, "arriving"), (1, 2, "missing")]
    assert [s for *_, s in states[2:]] == ["missing"] * 3
    assert row["next_look"] is not None
    # The home row says the very same.
    same = ("state", "percent", "left", "ready", "of", "next_look", "out")
    assert [own[k] for k in same] == [row[k] for k in same]
    assert "eps" not in _answer(conn, "mia", admin=False, panel=False)["rows"][0]


def test_why_episodes_are_missing_is_told_to_an_admin_while_another_one_comes(conn, people, fake):
    fake.add_title(SHOW, frozenset({1, 2}))
    release = _release(SHOW, "S1E1", episodes=[EpisodeRef(1, 1)])
    fake.offer(release)
    fake.progress(fake.grab(release), 1000, bytes_per_second=10)
    fake.searched(SHOW, 2, outcome="none_taken")
    _ask(conn, "mia", SHOW)

    (row,) = _answer(conn)["rows"]
    (seen,) = _answer(conn, "mia", admin=False)["rows"]

    assert (row["state"], row["none"], seen["none"]) == ("downloading", "rules", "")


@pytest.mark.parametrize(
    ("times", "outcome", "state", "none", "episode"),
    [
        (0, "", "finding", "", "waiting"),
        (1, "daily_limit", "looking", "", "waiting"),
        (1, "none_found", "looking", "nothing", "missing"),
        (1, "none_taken", "looking", "rules", "missing"),
        (1, "client_busy", "finding", "", "waiting"),
    ],
)
def test_nothing_is_told_as_not_found_before_a_search_has_ended(
    conn, people, fake, times, outcome, state, none, episode
):
    fake.add_title(SHOW, frozenset({2}))
    fake.searched(SHOW, 2, times=times, looking=not times, outcome=outcome)

    (row,) = _answer(conn)["rows"]

    assert (row["state"], row["none"], row["eps"][0]["state"]) == (state, none, episode)
    assert row.get("found", False) == (outcome == "client_busy")


def test_a_row_is_not_told_as_found_while_part_of_it_is_still_looked_for(conn, people, fake):
    fake.add_title(SHOW, frozenset({1, 2}))
    fake.searched(SHOW, 1, outcome="client_busy")
    fake.searched(SHOW, 2, times=0, looking=True, outcome="")

    (row,) = _answer(conn)["rows"]

    assert (row["state"], "found" in row) == ("finding", False)


@pytest.mark.parametrize(
    ("part", "state"),
    [
        (_queued("needs_attention", 1, attention="The download is password protected"), "getting"),
        (_queued("needs_attention", 1, attention="x", disk_away=True), "hold"),
        (_queued("needs_attention", 1, attention=NO_ROOM), "room"),
        (_queued("paused", 1), "getting"),
        (_queued("queued", 1), "waiting"),
        (_queued("almost_ready", 1), "placing"),
    ],
)
def test_a_download_stands_where_the_list_says(conn, people, part, state):
    (row,) = _waited(conn, part).rows

    assert row["state"] == state


@pytest.mark.parametrize(
    ("more", "waits_for", "quiet"),
    [
        ({"asked": True}, ["person_copy"], []),
        ({"asked": False}, [], ["tv-701:better:copy"]),
        ({"asked": True, "waits": True}, [], ["tv-701:copy"]),
    ],
)
def test_only_a_copy_somebody_asked_for_is_waited_for(conn, people, more, waits_for, quiet):
    state = "almost_ready" if more.get("waits") else "downloading"
    part = _queued(state, 1, replaces_existing=True, **more)
    _ask(conn, "mia", SHOW)

    admin = _waited(conn, part)
    viewer = _waited(conn, part, user="mia", admin=False)

    assert [r["why"] for r in admin.rows] == waits_for
    assert [r["why"] for r in viewer.rows] == waits_for
    assert [(c["key"], c["parts"]) for c in admin.quiet] == [
        (key, [{"season": 1, "n": 1, "name": ""}]) for key in quiet
    ]


def test_an_episode_found_and_in_line_waits_and_is_never_told_as_missing(conn, people, fake):
    fake.add_title(SHOW, frozenset({2}))
    fake.searched(SHOW, 2, outcome="in_line", sought=True)

    (row,) = _answer(conn)["rows"]

    assert (row["state"], row["eps"][0]["state"], row["look"], row["none"]) == (
        "waiting",
        "waiting",
        False,
        "",
    )


def _choose(fake, conn) -> str:
    """A download of an episode that somebody asked for and an admin chose the copy of."""
    _ask(conn, "mia", SHOW)
    fake.add_title(SHOW, frozenset({1}))
    release = _release(SHOW, "Picked", episodes=[EpisodeRef(1, 1)])
    fake.offer(release)
    return fake.choose(SHOW, release.id, 1).ref


def _marks(conn, user: str = "alex", *, admin: bool = True) -> tuple:
    (row,) = _answer(conn, user, admin=admin)["rows"]
    return row["hand"], row["hand_broken"], row.get("hand_unfetched", False)


def test_a_copy_chosen_by_hand_is_marked_while_it_comes_and_for_an_admin_alone(conn, people, fake):
    _choose(fake, conn)

    assert _marks(conn) == (True, False, False)
    assert _marks(conn, "mia", admin=False) == (False, False, False)


def test_a_chosen_copy_that_failed_is_told_as_broken(conn, people, fake):
    fake.fail(_choose(fake, conn), "the files could not be repaired")

    assert _marks(conn) == (False, True, False)


@pytest.mark.parametrize("why", [NO_ROOM_CAME, NOT_FETCHED], ids=["no-room", "not-fetched"])
def test_a_chosen_copy_that_was_never_fetched_is_not_told_as_broken(conn, people, fake, why):
    fake.make_room(0, removable=10**9)
    _choose(fake, conn)

    fake.drop_unfetched(why)

    assert _marks(conn) == (False, False, True)


def test_a_show_of_which_only_another_copy_is_looked_for_names_no_season_and_is_still_read(
    conn, people, fake
):
    found = _waited(conn, tried=[(SHOW, "Small Hours", "looking")])

    assert [(r["seasons"], r["hand"]) for r in found.rows] == [([], False)]


def test_a_title_whose_choice_cannot_be_read_costs_no_other_its_row(
    conn, people, fake, monkeypatch, caplog
):
    def broken(*_):
        raise RuntimeError("cannot be read")

    monkeypatch.setattr(fake, "last_choice", broken)
    part = _queued("downloading", 1)

    rows = [_waited(conn, part).rows for _ in range(2)]

    assert [len(r) for r in rows] == [1, 1]
    assert [r.exc_info[0] for r in caplog.records if r.exc_info] == [RuntimeError]


@pytest.mark.parametrize(
    ("beside", "not_all"),
    [
        ([], False),
        (["downloading"], False),
        (["queued"], False),
        (["searching"], True),
        (["needs_attention"], True),
    ],
    ids=["alone", "both-downloading", "one-waiting", "one-looked-for", "one-held"],
)
def test_a_row_says_when_not_all_of_it_comes_in_the_time_it_gives(
    conn, people, fake, beside, not_all
):
    parts = [_queued("downloading", 1, 1)] + [_queued(state, 1, 2) for state in beside]

    (row,) = _waited(conn, *parts).rows

    assert row.get("not_all", False) == not_all


def _two_ask_a_season_each(conn, fake) -> list[str]:
    """Mia asks for season 1 and jo for season 2, and a download of each is taken."""
    for name, season in (("mia", 1), ("jo", 2)):
        requested.record(
            conn,
            name,
            "tv",
            SHOW.tmdb_id,
            NOW - timedelta(hours=1),
            asked_for=frozenset({season}),
        )
    fake.add_title(SHOW, frozenset({1, 2}))
    refs = []
    for season, episodes in ((1, 4), (2, 1)):
        held = [EpisodeRef(season, n + 1) for n in range(episodes)]
        release = _release(SHOW, f"Season.{season}", episodes=held)
        fake.offer(release)
        refs.append(fake.grab(release))
    return refs


def test_a_viewer_is_told_a_title_they_asked_for_as_it_stands_and_nobody_s_name(conn, people, fake):
    for ref in _two_ask_a_season_each(conn, fake):
        fake.progress(ref, 400, bytes_per_second=1)

    (row,) = _answer(conn, "mia", admin=False)["rows"]
    page = titles.one(conn, titles.built(conn, KEY), "tv-701", "mia", admin=False)

    assert (row["seasons"], row["who"], row["size"]) == ([1, 2], [], None)
    assert page["percent"] == row["percent"]
    assert page["state"] == row["state"]


def test_a_title_told_alone_has_an_admins_facts_as_the_list_does_and_a_viewer_none(
    conn, people, fake
):
    _two_ask_a_season_each(conn, fake)
    found = titles.built(conn, KEY)
    facts = ("indexer", "askers", "failure", "held")

    (row,) = titles.items(conn, found, "alex", admin=True)
    page = titles.one(conn, found, "tv-701", "alex", admin=True)
    viewers = titles.one(conn, found, "tv-701", "mia", admin=False)

    assert {k: page.get(k, "not told") for k in facts} == {k: row[k] for k in facts}
    assert page["askers"]
    assert not set(facts) & set(viewers)


def test_an_open_panel_gets_the_numbers_of_a_season_that_has_landed(conn, people, fake):
    for ref in _two_ask_a_season_each(conn, fake):
        fake.finish(ref)

    def listed(panel: bool) -> dict:
        titles.forget_built()
        told = titles.glance(conn, KEY, "mia", admin=False, of={"tv-701"}, panel=panel)
        return told["listed"]["tv-701"]

    drawn = listed(panel=True)["episodes"]
    assert [(e["season"], e["n"]) for e in drawn] == [(1, 1), (1, 2), (1, 3), (1, 4), (2, 1)]
    # Landed, and Plex is yet to list it.
    assert (set(drawn[0]), drawn[0]["step"]) == (
        {"season", "n", "name", "state", "play", "step"},
        "listing",
    )
    assert "episodes" not in listed(panel=False)


def test_what_waits_its_turn_says_more_than_what_was_only_just_asked_for(conn, people, fake):
    just_asked = _queued("searching", 1, 2, looking=True)

    (row,) = _waited(conn, _queued("queued", 1, 1), just_asked).rows

    assert row["state"] == "waiting"


def test_what_is_not_out_yet_is_listed_only_where_somebody_asked(conn, people, fake):
    fake.know_movie(
        FILM.tmdb_id, "Ember Coast", year=2027, release_date=NOW.date() + timedelta(days=30)
    )
    fake.add_title(FILM)
    assert _answer(conn)["rows"] == []

    _ask(conn, "mia", FILM)

    (row,) = _answer(conn)["rows"]
    assert (row["state"], row["out"], row["copies"]) == (
        "later",
        (NOW.date() + timedelta(days=30)).isoformat(),
        False,
    )


@pytest.mark.parametrize(("days_ago", "why"), [(3, "new_ep"), (0, "asked")])
def test_an_episode_aired_since_the_ask_comes_by_itself(conn, people, fake, days_ago, why):
    show = TitleKey("tv", 702)
    # Two days: the fake engine's clock is behind, and may still be on the day before.
    aired = NOW.date() - timedelta(days=2)
    fake.know_show(show.tmdb_id, "Late Ferry", tvdb_id=72, seasons={1: [aired]})
    fake.add_title(show)
    _ask(conn, "mia", show, ago=days_ago * 24 * 60)

    (row,) = _answer(conn)["rows"]

    assert row["why"] == why


def test_an_episode_stopped_by_hand_is_not_one_that_comes(conn, people, fake):
    fake.add_title(SHOW, frozenset({1}))
    fake.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 2)}), False)

    (row,) = _answer(conn)["rows"]

    assert ([e["n"] for e in row["eps"]], row["of"]) == ([1, 3, 4], 3)


def test_an_episode_that_nothing_brings_is_not_listed_or_counted(conn, people):
    (drawn,) = _gathered(_queued("downloading", 1))
    listed = tuple(
        EpisodeState(EpisodeRef(1, n), "", AIRED, wanted=True, evicted=False, has_file=False)
        for n in (1, 2)
    )
    found = titles.Built({}, (replace(drawn, listed=listed),))

    told = titles.items(conn, found, "alex", admin=True)
    (row,) = waiting.waiting(conn, found, told, "alex", admin=True, panel=True).rows

    assert ([e["n"] for e in row["eps"]], row["of"]) == ([1], 1)


@pytest.mark.parametrize(
    ("first", "second", "told"),
    [
        (("adding", 80), ("unpacking", 40), ("unpacking", 40)),
        (("adding", 80), ("adding", None), ("adding", 80)),
        (("checking", None), ("finishing", None), ("checking", None)),
        (("", None), ("", None), (None, None)),
    ],
)
def test_what_is_put_in_place_says_the_step_that_ends_it_last(conn, people, first, second, told):
    parts = [
        _queued("almost_ready", 1, number, step=step, step_percent=percent)
        for number, (step, percent) in enumerate((first, second), 1)
    ]

    (row,) = _waited(conn, *parts).rows

    assert (row.get("step"), row.get("step_percent")) == told


def test_what_plex_is_yet_to_list_says_it_waits_for_that(conn, people, fake):
    fake.add_title(FILM)
    release = _release(FILM, "Film")
    fake.offer(release)
    ref = fake.grab(release)
    _ask(conn, "alex", FILM)
    fake.finish(ref)

    (row,) = _answer(conn)["rows"]

    assert (row["state"], row["step"]) == ("placing", "listing")


def test_each_episode_on_its_way_says_how_far_it_is_and_which_come_together(conn, people, fake):
    pack = _queued("downloading", 1, 1, size_bytes=4000, remaining_bytes=1000, bytes_per_second=10)
    pack = replace(pack, episodes=(EpisodeRef(1, 1), EpisodeRef(1, 2)))
    last = _queued("almost_ready", 1, 3, size_bytes=4000, step="repairing")

    (drawn,) = _gathered(pack, last)
    listed = tuple(
        EpisodeState(EpisodeRef(1, n), "", AIRED, wanted=True, evicted=False, has_file=False)
        for n in (1, 2, 3)
    )
    found = titles.Built({}, (replace(drawn, listed=listed),))
    items = titles.items(conn, found, "alex", admin=True)
    (row,) = waiting.waiting(conn, found, items, "alex", admin=True, panel=True).rows

    added = {"percent", "left", "batch", "step"}
    told = {e["n"]: {k: e[k] for k in e.keys() & added} for e in row["eps"]}
    assert told == {
        1: {"percent": 75, "left": 100, "batch": 0},
        2: {"percent": 75, "left": 100, "batch": 0},
        3: {"percent": 100, "batch": 1, "step": "repairing"},
    }


_ADMINS_ALONE = {"now", "last_look", "failed", "held_by", "asks"}


@pytest.mark.parametrize(
    ("part", "told"),
    [
        (
            _queued(
                "searching", 1, sought=True, looking=True, outcome="grabbed", last_searched_at=NOW
            ),
            {"now": True, "last_look": NOW.isoformat(), "failed": True},
        ),
        (_queued("searching", 1, sought=True, outcome="none_found"), {}),
        (
            _queued("needs_attention", 1, attention="x", disk_away=True),
            {"held_by": "disk"},
        ),
        (
            _queued(
                "needs_attention",
                1,
                attention="x",
                disk_away=True,
                asks=Asks("TV", "/settings/libraries"),
            ),
            {"held_by": "folder", "asks": {"folder": "TV", "page": "/settings/libraries"}},
        ),
    ],
    ids=["looking", "nothing-to-tell", "disk", "folder"],
)
def test_why_something_stands_is_told_to_an_admin_and_to_a_viewer_of_a_disk_alone(
    conn, people, part, told
):
    _ask(conn, "mia", SHOW)

    (row,) = _waited(conn, part).rows
    (seen,) = _waited(conn, part, user="mia", admin=False).rows

    assert {k: row[k] for k in row.keys() & _ADMINS_ALONE} == told
    assert {k: seen[k] for k in seen.keys() & _ADMINS_ALONE} == (
        told if told == {"held_by": "disk"} else {}
    )


def test_a_better_copy_that_waits_for_whoever_watches_says_so(conn, people):
    here = _queued("almost_ready", 1, 1, replaces_existing=True, waits=True)
    coming = _queued("downloading", 1, 2, replaces_existing=True)

    quiet = _waited(conn, here).quiet
    going = _waited(conn, coming).quiet

    assert [q.get("step") for q in (*quiet, *going)] == ["watched", None]
    # One part here and another on its way: the better file is not here yet.
    assert "step" not in _waited(conn, here, coming).quiet[0]


ADMINS = ("indexer", "askers", "failure", "held")


def _grab(conn, ref: str, *, indexer: int | None = None, state: str = "downloading", **more):
    """The record the live engine keeps of a download."""
    row = {
        "tracking_id": ref,
        "indexer_id": indexer,
        "kind": "movie",
        "title_id": 1,
        "release_title": "Release",
        "origin": "search",
        "state": state,
        "state_since": NOW.isoformat(),
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    } | more
    conn.execute(
        f"INSERT INTO engine_grabs ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
        list(row.values()),
    )
    conn.commit()


def _indexer(conn) -> int:
    made = conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Northgate', 'https://example.com', 'x', ?)",
        (NOW.isoformat(),),
    )
    conn.commit()
    return made.lastrowid


def _film_downloading(fake) -> str:
    fake.add_title(FILM)
    fake.offer(_release(FILM, "Release.601"))
    fake.run_searches()
    (queued,) = fake.queue()
    fake.progress(queued.ref, 1000, bytes_per_second=10)
    return queued.ref


def _told(conn) -> dict:
    (row,) = _answer(conn)["rows"]
    return {key: row[key] for key in ADMINS}


def test_an_admin_is_told_the_indexer_and_who_asked_and_a_viewer_neither(conn, people, fake):
    ref = _film_downloading(fake)
    number = _indexer(conn)
    _grab(conn, ref, indexer=number)
    _ask(conn, "mia", FILM)
    _ask(conn, "jo", FILM)
    ids = dict(conn.execute("SELECT username, id FROM admin_users"))

    assert _told(conn) == {
        "indexer": {"id": number, "name": "Northgate"},
        "askers": [{"id": ids["mia"], "name": "mia"}, {"id": ids["jo"], "name": "jo"}],
        "failure": "",
        "held": None,
    }
    seen = _answer(conn, "mia", admin=False)
    (row,) = seen["rows"]
    assert not set(ADMINS) & row.keys()
    (listed,) = titles.answer(conn, KEY, "mia", admin=False)["items"]
    assert not {*ADMINS, "size"} & listed.keys()
    assert "Northgate" not in json.dumps(seen)


def test_an_older_download_whose_indexer_is_not_held_names_none(conn, people, fake):
    _grab(conn, _film_downloading(fake))

    assert _told(conn)["indexer"] is None


def test_an_admin_is_told_in_words_why_a_download_cannot_go_on(conn, people, fake):
    fake.hold(_film_downloading(fake), "could not unpack the download")

    told = _told(conn)

    assert told["failure"] and told["failure"].endswith(".")
    assert told["failure"] == titles.answer(conn, KEY, "alex", admin=True)["items"][0]["why"]


def test_an_admin_is_told_why_the_last_copy_failed_while_another_is_looked_for(
    conn, people, fake, monkeypatch
):
    fake.add_title(FILM)
    queue = fake.queue
    monkeypatch.setattr(
        fake, "queue", lambda: tuple(replace(q, outcome="grabbed") for q in queue())
    )
    conn.execute(
        "INSERT INTO engine_movies (id, tmdb_id, title, added_at) VALUES (7, ?, 'Ember Coast', ?)",
        (FILM.tmdb_id, NOW.isoformat()),
    )
    _grab(conn, "gone", state="failed", title_id=7, last_error="the archive was incomplete")

    assert _told(conn)["failure"] == "The archive was incomplete."


@pytest.mark.parametrize(("notice", "held"), [("limit", "limit"), ("waiting", "disk")])
def test_a_wait_for_room_says_whether_the_day_s_limit_holds_it(conn, people, fake, notice, held):
    fake.hold(_film_downloading(fake), NO_ROOM)
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, need_bytes)"
        " VALUES ('d1', ?, 'Ember Coast', ?, 100)",
        (notice, f"movie:{FILM.tmdb_id}"),
    )
    conn.commit()

    assert _told(conn)["held"] == held


@pytest.mark.parametrize(
    ("code", "held"), [("nzbget_down", "nzbget"), ("nzbget_full", "disk"), ("no_folders", None)]
)
def test_what_stops_the_queue_says_whether_nzbget_or_a_disk_holds_it(
    conn, people, fake, monkeypatch, code, held
):
    _film_downloading(fake)
    what = "space" if code == "nzbget_full" else None
    problem = Problem(
        "nzbget_paused" if what else code, "stop", "get", "nzbget", "Stopped", what=what
    )
    monkeypatch.setattr(fake, "health", lambda: Health(found=(problem,)))

    assert _told(conn)["held"] == held
