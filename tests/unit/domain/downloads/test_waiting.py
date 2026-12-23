"""What a person waits for, as GET /api/downloads/strip tells it."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Literal, NotRequired, get_args, get_origin, get_type_hints, is_typeddict

import pytest

from mediaman.domain.downloads import titles, waiting
from mediaman.domain.engine.api import NO_ROOM, EpisodeRef, EpisodeState, QueueItem, TitleKey
from tests.unit.domain.downloads.test_titles import (
    AIRED,
    FILM,
    KEY,
    NOW,
    SHOW,
    _ask,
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


def test_an_episode_found_and_in_line_waits_and_is_never_told_as_missing(
    conn, people, fake, monkeypatch
):
    monkeypatch.setattr(waiting, "_in_line", lambda part: part.search is not None)
    fake.add_title(SHOW, frozenset({2}))
    fake.searched(SHOW, 2, times=1, outcome="none_found")

    (row,) = _answer(conn)["rows"]

    assert (row["state"], row["eps"][0]["state"], row["look"], row["next_look"]) == (
        "waiting",
        "waiting",
        False,
        None,
    )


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
    aired = NOW.date() - timedelta(days=1)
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
