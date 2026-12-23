"""The one list of downloads: a row a title, its one state and time, who is told what, and what
one read of it costs."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.queue.from_engine import engine_queue
from mediaman.domain.downloads.strip import STUCK_AFTER_SEARCHES
from mediaman.domain.engine import current, news_server
from mediaman.domain.engine.api import (
    ANOTHERS,
    MAYBE_ANOTHER,
    NO_ROOM,
    EpisodeRef,
    Event,
    EventKind,
    Health,
    QueueItem,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.problems import Problem
from mediaman.domain.library.catalog import clear_library_index
from mediaman.shared.title_states import TELLING_ORDER
from tests.helpers.factories import insert_media_item, insert_settings

NOW = datetime.now(UTC).replace(microsecond=0)
FILM = TitleKey("movie", 601)
SHOW = TitleKey("tv", 701)
KEY = "0123456789abcdef" * 4
AIRED = date(2024, 1, 1)


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW - timedelta(minutes=5))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    clear_library_index()
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2024)
    engine.know_show(SHOW.tmdb_id, "Small Hours", tvdb_id=71, seasons={1: [AIRED] * 4, 2: [AIRED]})
    yield engine
    clear_library_index()


@pytest.fixture
def people(conn):
    for name, role in (("alex", "admin"), ("mia", "viewer"), ("jo", "viewer")):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at)"
            " VALUES (?, 'x', ?, ?)",
            (name, role, NOW.isoformat()),
        )
    conn.commit()


def _ask(conn, name: str, key: TitleKey, *, ago: int = 60, done: bool = False) -> None:
    conn.execute(
        "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at,"
        " done_at) SELECT id, ?, ?, ?, ? FROM admin_users WHERE username = ?",
        (
            key.kind,
            key.tmdb_id,
            (NOW - timedelta(minutes=ago)).isoformat(),
            NOW.isoformat() if done else None,
            name,
        ),
    )
    conn.commit()


def _listed(conn, user: str = "alex", *, admin: bool = True) -> list[dict]:
    return titles.answer(conn, KEY, user, admin=admin)["items"]


def _one(conn, user: str = "alex", *, admin: bool = True) -> dict:
    (item,) = _listed(conn, user, admin=admin)
    return item


def _release(key: TitleKey, name: str, size: int = 4000, episodes=()) -> Release:
    return Release(
        key=key, guid=name, indexer_id=1, indexer="Indexer A", name=name, quality="1080p",
        size_bytes=size, age_days=1, episodes=tuple(episodes),
    )  # fmt: skip


def _download(fake: FakeEngine, key: TitleKey = FILM, **release) -> str:
    fake.add_title(key, frozenset({1}) if key.kind == "tv" else None)
    fake.offer(_release(key, f"Release.{key.tmdb_id}", **release))
    fake.run_searches()
    (ref,) = [q.ref for q in fake.queue() if q.status is not QueueStatus.SEARCHING]
    return ref


def _searched(times: int):
    def set_up(fake: FakeEngine) -> None:
        fake.add_title(FILM)
        outcome = "none_found" if times else ""
        fake.searched(FILM, times=times, looking=not times, outcome=outcome)

    return set_up


def _moved(to):
    def set_up(fake: FakeEngine) -> None:
        to(fake, _download(fake))

    return set_up


def _coming(fake: FakeEngine) -> None:
    fake.know_movie(
        FILM.tmdb_id, "Ember Coast", year=2027, release_date=NOW.date() + timedelta(days=30)
    )
    fake.add_title(FILM)


def _kept(fake: FakeEngine) -> None:
    ref = _download(fake)
    fake.fail_unplaced(ref)


STATES = {
    "queued": (_moved(lambda f, r: None), "way", ["stop"]),
    "downloading": (
        _moved(lambda f, r: f.progress(r, 1000, bytes_per_second=1)),
        "way",
        ["stop"],
    ),
    "almost_ready": (_moved(lambda f, r: f.downloaded(r)), "way", []),
    "paused": (_moved(lambda f, r: f.pause(r)), "needs", ["resume", "stop"]),
    "needs_attention": (
        _moved(lambda f, r: f.hold(r, "The download is password protected")),
        "needs",
        ["another", "stop"],
    ),
    "searching": (_searched(1), "looking", ["look", "stop"]),
    "stuck": (_searched(STUCK_AFTER_SEARCHES), "looking", ["look", "stop"]),
    "coming": (_coming, "coming", ["stop"]),
    "kept": (_kept, "back", ["remove"]),
}


@pytest.mark.parametrize("state", STATES)
def test_a_title_stands_where_its_one_state_puts_it_with_the_presses_that_work(
    conn, people, fake, state
):
    set_up, group, can = STATES[state]
    set_up(fake)

    # A download kept aside leaves its title searched for too.
    (item,) = [i for i in _listed(conn) if i["state"] == state]

    assert (item["group"], item["can"]) == (group, can)


def _asks(fake: FakeEngine, key=FILM, episodes=(), **more) -> str:
    ref = _download(fake, key, *episodes)
    fake.fail_in_doubt(ref, "Ember.Coast.mkv", "its name says Ember Coast (1998)", **more)
    return ref


def test_a_copy_that_may_be_another_titles_is_the_titles_one_row_and_asks_an_admin(
    conn, people, fake
):
    ref = _asks(fake)

    item = _one(conn)

    assert (item["key"], item["group"], item["state"], item["stuck"]) == (
        "movie-601", "needs", "needs_attention", "doubt",
    )  # fmt: skip
    assert item["kept"] == {
        "download": ref, "file": "Ember.Coast.mkv", "videos": 1, "bytes": 4000,
        "why": "its name says Ember Coast (1998)", "replaces": [], "more": 0, "found": False,
        "stops_pick": False, "pick": "", "evicts": False,
    }  # fmt: skip
    assert item["can"][-2:] == ["use", "remove"] and item["href"]
    # Which one it is about is the question: its year is told though no other has its name.
    assert item["title"] == "Ember Coast (2024)"

    _ask(conn, "mia", FILM)
    seen = _one(conn, "mia", admin=False)
    assert (seen["group"], seen["stuck"], seen["can"]) == ("way", "doubt", ["forget"])
    assert "kept" not in seen


def test_a_release_found_in_doubt_asks_an_admin_and_a_viewer_reads_that_it_is_looked_for(
    conn, people, fake
):
    fake.add_title(FILM)
    ref = fake.find_in_doubt(FILM, "Ember.Coast.1080p", "its name could also mean another")

    item = _one(conn)
    assert (item["group"], item["state"], item["stuck"]) == ("needs", "needs_attention", "doubt")
    assert (item["kept"]["download"], item["kept"]["found"]) == (ref, True)
    assert item["can"][-2:] == ["use", "remove"]

    _ask(conn, "mia", FILM)
    seen = _one(conn, "mia", admin=False)
    assert (seen["group"], seen["state"], seen["told"]) == (
        "looking",
        "searching",
        "unsure_no_space",
    )
    assert seen["can"] == ["forget"] and not {"stuck", "kept"} & seen.keys()


@pytest.mark.parametrize("mode", ["on", "off"])
def test_the_question_says_whether_a_yes_may_remove_titles_by_itself(conn, people, fake, mode):
    insert_settings(conn, eviction_mode=mode)
    fake.add_title(FILM)
    fake.find_in_doubt(FILM, "Ember.Coast.1080p", "its name could also mean another")

    asked = [
        _one(conn),
        titles.one(conn, titles.standing(conn), "movie-601", "alex", admin=True),
    ]
    titles.forget_built()  # read again without what only draws the list
    asked.append(titles.one(conn, titles.standing(conn), "movie-601", "alex", admin=True))

    assert [item["kept"]["evicts"] for item in asked] == [mode == "on"] * 3


def test_a_kept_copy_is_asked_about_while_another_release_waits_for_room(conn, people, fake):
    ref = _asks(fake)
    fake.searched(FILM, outcome="no_space")

    item = _one(conn)
    assert (item["stuck"], item["kept"]["download"]) == ("doubt", ref)
    assert {"use", "remove"} <= set(item["can"])


def test_each_season_in_question_is_asked_about_until_its_own_answer(conn, people, fake):
    fake.add_title(SHOW)
    first = fake.find_in_doubt(SHOW, "One", "", 1)
    second = fake.find_in_doubt(SHOW, "Two", "", 2)
    item = _one(conn)
    assert (item["kept"]["download"], item["kept"]["more"]) == (first, 1)

    fake.answer_found(first, use=True)
    titles.forget_built()
    item = _one(conn)
    assert (item["stuck"], item["kept"]["download"], item["kept"]["more"]) == ("doubt", second, 0)

    fake.answer_found(second, use=True)
    titles.forget_built()
    assert "kept" not in _one(conn)


def test_a_row_that_asks_names_the_season_room_is_still_to_be_made_for(conn, people, fake):
    fake.add_title(SHOW)
    first = fake.find_in_doubt(SHOW, "One", "", 1)
    fake.find_in_doubt(SHOW, "Two", "", 2)
    assert "room_for" not in _one(conn)

    fake.answer_found(first, use=True)
    titles.forget_built()
    assert _one(conn)["room_for"] == "Season 1"
    # A viewer is asked nothing, and makes no room.
    _ask(conn, "mia", SHOW)
    assert "room_for" not in _one(conn, "mia", admin=False)


@pytest.mark.parametrize(
    ("mode", "room", "evicts"), [("on", 10, True), ("on", None, False), ("off", 10, False)]
)
def test_the_question_of_a_download_says_whether_a_yes_may_remove_titles(
    conn, people, fake, mode, room, evicts
):
    insert_settings(conn, eviction_mode=mode)
    _asks(fake)
    fake.make_room(room)
    assert _one(conn)["kept"]["evicts"] is evicts


def test_what_else_of_the_title_moves_or_is_stuck_keeps_its_say(conn, people, fake):
    ref = _asks(fake)
    fake.offer(_release(FILM, "Second"))
    fake.progress(fake.grab(_release(FILM, "Second")), 1000, bytes_per_second=1)
    item = _one(conn)
    assert (item["state"], item["stuck"], item["kept"]["download"]) == ("downloading", "doubt", ref)

    [moving] = fake.queue()
    fake.hold(moving.ref, "The download is password protected")
    item = _one(conn)
    # What stopped comes first, with its own buttons alone.
    assert item["stuck"] == "other" and "kept" not in item and "use" not in item["can"]


def test_a_kept_copy_is_asked_about_while_a_picked_one_waits_for_room(conn, people, fake):
    """Both can be answered now: whose the kept copy is, and what goes for the picked one."""
    ref = _asks(fake)
    fake.make_room(0)
    picked = _release(FILM, "Picked")
    fake.offer(picked)
    waits = fake.grab(picked, replace_existing=True, picked=True, waits=True)

    item = _one(conn)
    assert (item["group"], item["stuck"], item["kept"]["download"]) == ("needs", "doubt", ref)
    assert {"room", "use", "remove"} <= set(item["can"])

    fake.remove_kept(ref)
    titles.forget_built()
    item = _one(conn)
    assert item["stuck"] == "room" and "room" in item["can"] and waits


def test_what_is_still_being_unpacked_reads_almost_ready_and_can_be_stopped(conn, people, fake):
    fake.unpacking(_download(fake))

    item = _one(conn)

    assert (item["state"], item["can"]) == ("almost_ready", ["stop"])


def test_a_held_title_says_how_much_of_it_came(conn, people, fake):
    ref = _download(fake)
    fake.progress(ref, 1000)
    fake.hold(ref, "The download is password protected")

    item = _one(conn)

    assert (item["percent"], item["size"]) == (75, {"done": 3000, "total": 4000})


def test_a_better_copy_that_needs_a_person_is_counted_by_the_chip(conn, people, fake):
    fake.finish(_download(fake))
    better = _release(FILM, "Better")
    fake.offer(better)
    fake.hold(fake._start(better, replace_existing=True), "The download is password protected")

    assert titles.glance(conn, KEY, "alex", admin=True)["chip"]["needs"] == 1


def test_a_viewer_s_chip_asks_nothing_of_them_for_what_only_an_admin_can_fix(conn, people, fake):
    STATES["needs_attention"][0](fake)
    _ask(conn, "mia", FILM)

    assert titles.glance(conn, KEY, "mia", admin=False)["chip"]["needs"] == 0


@pytest.mark.parametrize(("seasons", "several"), [((1,), False), ((1, 2), True)])
def test_the_home_row_is_told_when_its_counts_are_of_one_season_of_several(
    conn, people, fake, seasons, several
):
    fake.add_title(SHOW, frozenset(seasons))
    for season in seasons:
        fake.offer(_release(SHOW, f"S{season}", episodes=[EpisodeRef(season, 1)]))
    fake.run_searches()
    _ask(conn, "mia", SHOW)

    (own,) = titles.glance(conn, KEY, "mia", admin=False)["own"]

    assert own["several"] is several


def test_the_home_row_is_told_where_a_title_not_yet_searched_for_stands(conn, people, fake):
    fake.add_title(FILM)
    _ask(conn, "mia", FILM)

    (own,) = titles.glance(conn, KEY, "mia", admin=False)["own"]

    # by these the card says it is being looked for, not that nothing was found
    assert (own["state"], own["group"], own["told"]) == ("searching", "way", "")


def test_the_chip_follows_what_moves_though_another_episode_of_the_show_is_stuck(
    conn, people, fake
):
    fake.add_title(SHOW, frozenset({1}))
    releases = [_release(SHOW, f"E{n}", episodes=[EpisodeRef(1, n)]) for n in (1, 2)]
    for release in releases:
        fake.offer(release)
    moving, stuck = (fake.grab(release) for release in releases)
    fake.progress(moving, 1000, bytes_per_second=1)
    fake.hold(stuck, "The download is password protected")

    chip = titles.glance(conn, KEY, "alex", admin=True)["chip"]

    # The stuck one has yet to come too, and the two that are looked for: no time for all.
    assert (chip["next"], chip["needs"]) == (
        {"state": "downloading", "percent": 18, "minutes": 16, "soon": 16, "left": None},
        1,
    )


def test_what_a_person_played_is_looked_up_by_the_titles_listed(conn, people):
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    titles._watched(conn, "alex", ["8101", "8102"])
    conn.set_trace_callback(None)
    (plays,) = [sql for sql in seen if "plex_plays" in sql]

    plan = " ".join(str(row[-1]) for row in conn.execute(f"EXPLAIN QUERY PLAN {plays}"))

    assert "rating_key=?" in plan


def test_a_title_not_yet_searched_for_stands_among_what_is_on_its_way(conn, people, fake):
    _searched(0)(fake)

    item = _one(conn)

    assert (item["state"], item["group"], item["looking"]) == ("searching", "way", True)


def _queued(state: str, season: int, number: int = 1, **more) -> QueueItem:
    """One part of SHOW in *state*, as the engine's queue lists it."""
    status = {
        "downloading": QueueStatus.DOWNLOADING,
        "almost_ready": QueueStatus.IMPORTING,
        "needs_attention": QueueStatus.NEEDS_ATTENTION,
        "paused": QueueStatus.PAUSED,
        "queued": QueueStatus.QUEUED,
    }.get(state, QueueStatus.SEARCHING)
    return QueueItem(
        ref=f"{state}-{season}-{number}",
        key=SHOW,
        title="Small Hours",
        status=status,
        episodes=(EpisodeRef(season, number),),
        **{
            "searches": STUCK_AFTER_SEARCHES if state == "stuck" else 1,
            "gave_up": state == "given_up",
        }
        | more,
    )


def _gathered(*queued: QueueItem, **more) -> list[titles.Row]:
    cards = [{"title": q.title, "q": (q,)} for q in queued]
    response = {"hero": None, "queue": cards, "upcoming": []}
    return titles.gather(response, (), more.pop("tried", ()), **more)  # type: ignore[arg-type]


PARTS = [
    "downloading",
    "almost_ready",
    "needs_attention",
    "paused",
    "queued",
    "searching",
    "stuck",
    "given_up",
]


@pytest.mark.parametrize("first", PARTS)
def test_a_show_tells_the_most_telling_state_of_its_parts(first):
    for second in PARTS:
        (row,) = _gathered(_queued(first, 1), _queued(second, 2))
        expected = min(first, second, key=TELLING_ORDER.index)
        if {first, second} == {"almost_ready", "queued"}:
            expected = "downloading"  # more of it is to come
        assert row.item["state"] == expected, second


def test_the_download_that_lands_first_gives_the_time_and_all_of_them_the_percent():
    (row,) = _gathered(
        _queued("downloading", 1, 1, size_bytes=1000, remaining_bytes=900, bytes_per_second=1),
        _queued("downloading", 1, 2, size_bytes=5000, remaining_bytes=120, bytes_per_second=1),
    )

    item = row.item
    # One is at 10 and the other at 97; the size of one would pass for that of both.
    assert (item["percent"], item["minutes"], "size" in item) == (53, 2, False)


def test_a_stuck_part_beside_one_that_moves_leaves_the_state_and_names_the_part():
    (row,) = _gathered(
        _queued("downloading", 1, 1, size_bytes=10, remaining_bytes=5),
        _queued("needs_attention", 1, 2, attention="The copy is locked"),
    )

    item = row.item
    assert (item["state"], item["group"], item["part"], item["why"]) == (
        "downloading",
        "needs",
        "Episode 2",
        "Season 1, episode 2: The copy is locked.",
    )


@pytest.mark.parametrize(
    ("episodes", "season", "episode", "seasons"),
    [
        ([(1, 2)], 1, 2, None),
        ([(1, 1), (1, 2)], 1, None, None),
        ([(0, 1)], 0, 1, None),
        ([(1, 1), (2, 1), (2, 2)], None, None, [{"n": 1, "missing": 1}, {"n": 2, "missing": 2}]),
    ],
)
def test_a_row_says_the_one_season_and_episode_or_how_many_of_each(
    episodes, season, episode, seasons
):
    (row,) = _gathered(*(_queued("queued", s, n) for s, n in episodes))

    item = row.item
    assert (item["season"], item["episode"], item.get("seasons")) == (season, episode, seasons)


@pytest.mark.parametrize(
    ("here", "coming", "season", "seasons"),
    [
        ([(1, 1), (1, 2), (2, 1)], [], None, [{"n": 1, "arrived": 2}, {"n": 2, "arrived": 1}]),
        ([(1, 1), (1, 2)], [], 1, None),
        ([(1, 1)], [(1, 2), (2, 1)], None, [{"n": 1, "missing": 1}, {"n": 2, "missing": 1}]),
        ([(1, 1)], [(1, 2)], 1, None),
    ],
)
def test_a_season_counts_as_missing_only_what_is_not_here(here, coming, season, seasons):
    event = Event(
        1, NOW, EventKind.IMPORTED, "", SHOW, "Small Hours",
        episodes=tuple(EpisodeRef(*e) for e in here),
    )  # fmt: skip

    (row,) = _gathered(*(_queued("queued", s, n) for s, n in coming), arrived=[event])

    assert (row.item["season"], row.item.get("seasons")) == (season, seasons)


@pytest.mark.parametrize("asked", [False, True])
def test_a_season_a_copy_is_replacing_is_not_counted_as_missing(asked):
    queued = [
        _queued("queued", season, n, replaces_existing=True, asked=asked)
        for season, n in ((1, 1), (2, 1), (2, 2))
    ]

    (row,) = _gathered(*queued)

    assert row.item["seasons"] == [{"n": 1, "replacing": 1}, {"n": 2, "replacing": 2}]


def test_of_several_seasons_only_those_that_lack_episodes_say_they_are_missing():
    (row,) = _gathered(
        _queued("queued", 1), _queued("queued", 2, replaces_existing=True, asked=True)
    )

    assert row.item["seasons"] == [{"n": 1, "missing": 1}, {"n": 2, "replacing": 1}]


@pytest.mark.parametrize(("replaces", "counted"), [(True, "replacing"), (False, "missing")])
def test_a_copy_that_waits_for_a_check_counts_what_it_would_replace_as_here(replaces, counted):
    # Any kept copy puts its title to an admin.
    q = _queued("needs_attention", 1, replaces_existing=replaces, kept=object())
    q = replace(q, episodes=(EpisodeRef(1, 1), EpisodeRef(2, 1)))

    rows = titles.gather(
        {"hero": None, "queue": [], "upcoming": []},  # type: ignore[arg-type]
        [{"title": q.title, "q": (q,)}],
        (),
    )

    assert rows[0].item["seasons"] == [{"n": 1, counted: 1}, {"n": 2, counted: 1}]


@pytest.mark.parametrize(
    ("asked", "keys"),
    [
        (False, ["tv-701", "tv-701:better"]),
        (True, ["tv-701"]),
    ],
)
def test_a_better_copy_nobody_asked_for_has_a_row_of_its_own(asked, keys):
    rows = _gathered(
        _queued("searching", 2),
        _queued("downloading", 1, replaces_existing=True, asked=asked),
    )

    assert [r.item["key"] for r in rows] == keys
    assert rows[-1].item["copy"] == ("another" if asked else "better")


@pytest.mark.parametrize(
    ("waiting", "state", "group", "can"),
    [
        (False, "needs_attention", "needs", ["room", "look", "stop"]),
        (True, "waiting_for_space", "way", ["stop"]),
    ],
)
def test_a_copy_found_that_has_no_room_needs_somebody_unless_room_is_on_its_way(
    waiting, state, group, can
):
    q = _queued("searching", 1, attention=NO_ROOM)
    need = {"disk": "Films", "need": 5}

    (row,) = _gathered(q, room={q.ref: (waiting, need)}, makes_room=True)

    item = row.item
    assert (item["state"], item["group"], item["can"], item["room"]) == (state, group, can, need)


@pytest.mark.parametrize(
    ("outcome", "server_down", "told"),
    [
        ("none_taken", False, "maybe_another"),
        ("", False, "maybe_another"),
        ("another", False, "another"),
        ("client_busy", True, "news_server"),
        ("library_away", False, "library_away"),
    ],
)
def test_a_search_whose_find_may_be_another_titles_says_so(outcome, server_down, told):
    q = _queued("searching", 1, attention=MAYBE_ANOTHER, outcome=outcome, looking=True)

    (row,) = _gathered(q, server_down=server_down)

    assert row.item["told"] == told


@pytest.mark.parametrize(
    ("outcome", "told"),
    [("none_taken", "anothers"), ("", "anothers"), ("daily_limit", "daily_limit")],
)
def test_a_search_that_takes_only_what_says_whose_it_is_says_so(outcome, told):
    (row,) = _gathered(_queued("searching", 1, attention=ANOTHERS, outcome=outcome, searches=1))

    assert row.item["told"] == told


def test_a_search_an_indexer_left_unanswered_says_so():
    (row,) = _gathered(_queued("searching", 1, outcome="unheard", searches=1))

    assert row.item["told"] == "unheard"


def test_a_search_no_title_makes_room_for_says_why_it_waits():
    (row,) = _gathered(_queued("searching", 1, outcome="unsure_no_space", searches=1))

    assert (row.item["told"], row.item["state"]) == ("unsure_no_space", "searching")


def test_a_chosen_copy_that_waits_for_room_can_be_stopped_and_has_no_smaller_one():
    held = _queued(
        "needs_attention", 1, attention=NO_ROOM, replaces_existing=True, asked=True, unfetched=True
    )
    (row,) = _gathered(held, room={held.ref: (False, {"need": 5})}, makes_room=True)

    assert (row.item["copy"], row.item["stuck"]) == ("another", "room")
    assert row.item["can"] == ["room", "stop"]


def test_a_chosen_copy_no_title_goes_for_offers_no_make_room_and_only_waits():
    held = _queued(
        "needs_attention", 1, attention=NO_ROOM, replaces_existing=True, asked=True,
        unfetched=True, costs_none=True,
    )  # fmt: skip
    (row,) = _gathered(held, room={held.ref: (False, {"need": 5})}, makes_room=True)

    item = row.item
    assert (item["state"], item["can"]) == ("waiting_for_space", ["stop"])
    assert "stuck" not in item


@pytest.mark.parametrize("doubted", [True, False])
@pytest.mark.parametrize("marked", [True, False])
def test_make_room_is_offered_where_a_title_may_go_for_any_part(doubted, marked):
    """Of a download that may be another title's, and of what is to replace a file, none may."""
    held = _queued("needs_attention", 1, attention=NO_ROOM)
    found = _queued("searching", 2, attention=NO_ROOM)
    (row,) = _gathered(
        held,
        found,
        makes_room=True,
        doubted={held.ref} if doubted else (),
        costs_none={found.ref} if marked else (),
    )

    assert row.item["stuck"] == "room"
    assert ("room" in row.item["can"]) is not (doubted and marked)


def test_a_better_copy_nobody_asked_for_that_has_no_room_only_waits():
    """No title goes for it, so nothing is wanted of anybody."""
    held = _queued("needs_attention", 1, attention=NO_ROOM, replaces_existing=True)
    (row,) = _gathered(held, room={held.ref: (False, {"need": 5})}, makes_room=True)

    item = row.item
    assert (item["copy"], item["group"], item["state"]) == ("better", "back", "waiting_for_space")
    assert "stuck" not in item and "room" not in item["can"]


def test_the_list_is_ordered_by_where_each_title_stands():
    def film(number: int, status: QueueStatus, **more) -> QueueItem:
        key = TitleKey("movie", number)
        return QueueItem(ref=str(number), key=key, title=f"Film {number}", status=status, **more)

    queued = [
        film(1, QueueStatus.SEARCHING, searches=1, gave_up=True),
        film(2, QueueStatus.SEARCHING, searches=1),
        film(3, QueueStatus.QUEUED, added_at=NOW),
        film(4, QueueStatus.DOWNLOADING, size_bytes=100, remaining_bytes=90),
        film(5, QueueStatus.DOWNLOADING, size_bytes=100, remaining_bytes=60, bytes_per_second=1),
        film(6, QueueStatus.IMPORTING),
        film(7, QueueStatus.NEEDS_ATTENTION, added_at=NOW, attention="Broken"),
        film(8, QueueStatus.NEEDS_ATTENTION, added_at=NOW - timedelta(days=1), attention="Old"),
        film(9, QueueStatus.QUEUED, added_at=NOW - timedelta(hours=1)),
    ]
    arrived = [
        Event(n, NOW - timedelta(hours=h), EventKind.IMPORTED, str(n), TitleKey("movie", n), "F")
        for n, h in ((10, 5), (11, 1))
    ]

    rows = _gathered(*queued, arrived=arrived)

    assert [int(r.item["key"].removeprefix("movie-")) for r in rows] == [
        8, 7, 11, 10, 6, 5, 4, 9, 3, 2, 1,
    ]  # fmt: skip


VIEWER_KEYS = {
    "key", "group", "state", "kind", "title", "href", "poster_url", "percent", "minutes",
    "season", "episode", "ready", "of", "play", "mine", "can",
}  # fmt: skip
#: What a viewer's row may say besides.
VIEWER_MAY = {"stuck", "told", "looking", "since", "day", "arriving", "at", "copy", "episodes"}


@pytest.mark.parametrize("state", [s for s in STATES if s != "kept"])
def test_a_viewer_is_told_nothing_an_admin_alone_uses(conn, people, fake, state):
    STATES[state][0](fake)
    _ask(conn, "mia", FILM)

    item = _one(conn, "mia", admin=False)

    assert VIEWER_KEYS <= set(item) <= VIEWER_KEYS | VIEWER_MAY
    assert item["group"] not in ("needs", "back")
    assert item["can"] == ([] if state == "almost_ready" else ["forget"])


def test_a_viewer_is_told_of_their_own_titles_alone_and_an_admin_who_asked(conn, people, fake):
    _download(fake)
    fake.add_title(SHOW, frozenset({2}))
    _ask(conn, "mia", FILM)
    _ask(conn, "jo", FILM)
    _ask(conn, "jo", SHOW)

    mias = _listed(conn, "mia", admin=False)
    admins = {i["key"]: (i["mine"], i.get("who")) for i in _listed(conn)}

    assert [i["key"] for i in mias] == ["movie-601"]
    assert admins == {"movie-601": (False, ["mia", "jo"]), "tv-701": (False, ["jo"])}
    glance = titles.glance(conn, KEY, "mia", admin=False)
    assert [o["key"] for o in glance["own"]] == ["movie-601"]


def test_a_viewers_stuck_title_stands_on_its_way_and_names_no_reason(conn, people, fake):
    STATES["needs_attention"][0](fake)
    _ask(conn, "mia", FILM)

    item = _one(conn, "mia", admin=False)

    assert (item["group"], item["state"], item["stuck"]) == ("way", "needs_attention", "admin")
    assert "password" not in json.dumps(item)


def test_a_download_held_for_an_absent_disk_is_told_as_that_and_offers_no_other_copy(
    conn, people, fake
):
    ref = _download(fake)
    fake.hold(ref, "the root folder /media/films is not mounted")
    _ask(conn, "mia", FILM)

    admins, viewers = _one(conn), _one(conn, "mia", admin=False)

    assert (admins["stuck"], viewers["stuck"]) == ("disk", "disk")
    assert "connected" in admins["why"] and "another" not in admins["can"]
    assert "/media/films" not in json.dumps(viewers)


def _in_plex(conn, key: str, **fields) -> None:
    insert_settings(conn, plex_libraries=json.dumps(["1"]))
    insert_media_item(conn, id=key, plex_rating_key=key, plex_library_id=1, **fields)
    clear_library_index()


def _arrived(conn, fake: FakeEngine) -> None:
    fake.finish(_download(fake))
    conn.execute("DELETE FROM user_download_requests")
    _ask(conn, "mia", FILM, done=True)


def _film_in_plex(conn) -> None:
    _in_plex(conn, "9001", title="Ember Coast", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = '9001'", (FILM.tmdb_id,))
    conn.commit()
    clear_library_index()


def test_what_arrived_is_ready_to_play_until_its_asker_begins_it(conn, people, fake):
    _arrived(conn, fake)
    _film_in_plex(conn)

    item = _one(conn, "mia", admin=False)
    assert (item["state"], item["group"], item["play"]) == (
        "ready",
        "ready",
        "/watch/play/9001?resume=1",
    )
    assert [i["state"] for i in _listed(conn)] == ["ready"]

    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, position_s, updated_at)"
        " VALUES ('mia', '9001', 90, ?)",
        (NOW.isoformat(),),
    )
    conn.commit()

    assert _listed(conn, "mia", admin=False) == []


def test_what_arrived_that_plex_does_not_list_yet_is_almost_ready(conn, people, fake):
    _arrived(conn, fake)

    item = _one(conn, "mia", admin=False)

    assert (item["state"], item["group"], item["arriving"], item["play"], item["can"]) == (
        "almost_ready",
        "way",
        True,
        None,
        [],
    )


def test_what_arrived_that_nobody_asked_for_is_not_listed(conn, people, fake):
    _arrived(conn, fake)
    conn.execute("DELETE FROM user_download_requests")
    conn.commit()
    _film_in_plex(conn)

    assert _listed(conn) == []


def test_a_show_coming_in_tells_each_episode_and_plays_the_first_not_watched(conn, people, fake):
    episodes = [EpisodeRef(1, n) for n in range(1, 5)]
    fake.add_title(SHOW, frozenset({1}))
    for number in (1, 2):
        fake.offer(_release(SHOW, f"E0{number}", episodes=[episodes[number - 1]]))
    fake.offer(_release(SHOW, "E03", episodes=[episodes[2]]))
    fake.run_searches()
    refs = {q.episodes[0].number: q.ref for q in fake.queue() if q.release_name}
    fake.finish(refs[1])
    fake.finish(refs[2])
    fake.progress(refs[3], 1000, bytes_per_second=10)
    _in_plex(
        conn,
        "8100",
        title="Small Hours",
        media_type="season",
        show_title="Small Hours",
        season_number=1,
        show_rating_key="8000",
    )
    listed = [{"key": f"810{n}", "number": n} for n in (1, 2)]
    conn.execute(
        "UPDATE media_items SET episode_keys = ?, tmdb_id = ? WHERE id = '8100'",
        (json.dumps(listed), SHOW.tmdb_id),
    )
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, watched, updated_at)"
        " VALUES ('alex', '8101', 1, ?)",
        (NOW.isoformat(),),
    )
    conn.commit()
    clear_library_index()

    item = _one(conn)

    assert (item["ready"], item["of"], item["play"]) == (2, 4, "/watch/play/8102?resume=1")
    assert [e["state"] for e in item["episodes"]] == ["ready", "ready", "moving", "waits"]
    own = titles.glance(conn, KEY, "alex", admin=True)["chip"]
    # Two of four have landed, and three quarters of the third; the last is looked for.
    assert own["next"] == {
        "state": "downloading", "percent": 68, "minutes": 1, "soon": 1, "left": None,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("admin", "outage"),
    [(True, "off"), (False, "unavailable")],
)
def test_with_downloads_off_the_list_is_empty_and_says_so(
    conn, people, fake, monkeypatch, admin, outage
):
    _download(fake)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    body = titles.answer(conn, KEY, "alex", admin=admin)

    assert (body["outage"], body["items"]) == (outage, [])


def test_a_download_program_that_turns_the_login_away_is_an_outage_of_the_list(
    conn, people, fake, monkeypatch
):
    _download(fake)
    refused = Problem("nzbget_login", "stop", "get", "nzbget", "The login is turned away.")
    monkeypatch.setattr(fake, "health", lambda: Health((refused.text,), (refused,)))

    assert titles.answer(conn, KEY, "alex", admin=True)["outage"] == "client"


def test_a_news_server_that_gives_nothing_is_named_as_why_the_list_stands_still(
    conn, people, fake, monkeypatch
):
    _download(fake)
    away = Problem("nzbget_news_server", "stop", "get", "nzbget", news_server.PROBLEM)
    monkeypatch.setattr(fake, "health", lambda: Health((away.text,), (away,)))

    assert titles.answer(conn, KEY, "alex", admin=True)["outage"] == "news_server"


def _troubled(fake, monkeypatch, *found) -> None:
    monkeypatch.setattr(fake, "health", lambda: Health(tuple(p.text for p in found), found))


NO_INDEXER = Problem("indexers_off", "stop", "find", "indexer", "None is on.")
NO_FOLDER = Problem("folder_missing", "stop", "file", "folder", "A folder is gone.")


def test_with_only_nothing_new_to_be_found_what_is_on_its_way_carries_on(
    conn, people, fake, monkeypatch
):
    _download(fake)
    _troubled(
        fake,
        monkeypatch,
        NO_INDEXER,
        Problem("indexer_key", "warn", "find", "indexer", "One refused its key."),
        Problem("no_tmdb", "setup", "find", "tmdb", "No key for TMDB."),
    )

    admin = titles.answer(conn, KEY, "alex", admin=True)
    viewer = titles.answer(conn, KEY, "sam", admin=False)

    assert (admin["stops"], admin["outage"]) == (["indexers_off"], None)
    assert (viewer["stops"], viewer["outage"]) == (["find"], None)
    # The button in the header is told the same, to draw it in the list's own colour.
    chip = titles.glance(conn, KEY, "alex", admin=True)["chip"]
    assert (chip["outage"], chip["stops"]) == (None, ["indexers_off"])
    chip = titles.glance(conn, KEY, "sam", admin=False)["chip"]
    assert (chip["outage"], chip["stops"]) == (None, ["find"])


def test_where_nothing_can_be_filed_no_time_to_go_is_told(conn, people, fake, monkeypatch):
    fake.progress(_download(fake), 1000, bytes_per_second=1)
    _troubled(fake, monkeypatch, NO_INDEXER, NO_FOLDER)

    admin = titles.answer(conn, KEY, "alex", admin=True)
    viewer = titles.answer(conn, KEY, "sam", admin=False)

    assert (admin["stops"], admin["outage"]) == (["indexers_off", "folder_missing"], "filing")
    assert (viewer["stops"], viewer["outage"]) == ([], "filing")
    # NZBGet goes on fetching: the share still shows, only no time until it can be watched.
    [item] = admin["items"]
    assert (item["state"], item["minutes"]) == ("downloading", None) and item["percent"] is not None
    assert titles.glance(conn, KEY, "alex", admin=True)["chip"]["outage"] == "filing"


def test_one_build_serves_every_read_until_something_is_done(conn, people, fake, monkeypatch):
    monkeypatch.setattr(titles, "HOLD_S", 60.0)
    _download(fake)
    assert len(_listed(conn)) == 1
    fake.add_title(SHOW, frozenset({2}))

    assert len(_listed(conn)) == 1
    titles.forget_built()
    assert len(_listed(conn)) == 2


def test_a_long_list_costs_no_more_statements_than_a_short_one(conn, people, fake):
    def statements(count: int) -> int:
        for n in range(1000, 1000 + count):
            fake.know_movie(n, f"Film {n}", year=2024)
            fake.add_title(TitleKey("movie", n))
            _ask(conn, "mia", TitleKey("movie", n))
        _listed(conn)
        # The build is what costs: one held would be read without it.
        titles.forget_built()
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        assert len(_listed(conn)) >= count
        conn.set_trace_callback(None)
        return len(seen)

    assert statements(20) >= statements(180)


def test_a_show_the_library_holds_under_another_name_has_the_library_s_poster(conn, people, fake):
    fake.add_title(SHOW, frozenset({1}))
    _in_plex(
        conn,
        "8100",
        title="Season 1",
        media_type="tv_season",
        show_title="The Small Hours Chronicles",
        season_number=1,
        show_rating_key="77",
    )
    conn.execute("UPDATE media_items SET tvdb_id = 71 WHERE id = '8100'")
    conn.commit()
    clear_library_index()

    assert _one(conn)["poster_url"].startswith("/api/poster/77?")


def test_what_was_deleted_since_it_arrived_is_not_listed(conn, people, fake):
    _arrived(conn, fake)
    fake.forget_files(FILM)

    assert _listed(conn) == []


def test_two_films_of_one_name_are_told_apart_by_their_years_the_kept_one_too(conn, people, fake):
    other = TitleKey("movie", 602)
    fake.know_movie(other.tmdb_id, "Ember Coast", year=1998)
    _kept(fake)
    fake.add_title(other)

    named = {(i["state"], i["title"]) for i in _listed(conn)}

    assert named >= {("kept", "Ember Coast (2024)"), ("searching", "Ember Coast (1998)")}


@pytest.mark.parametrize(("outcome", "told"), [("", "turn"), ("another", "turn")])
def test_a_search_still_waiting_its_turn_is_not_said_to_be_looking(outcome, told):
    (row,) = _gathered(_queued("searching", 1, searches=0, looking=False, outcome=outcome))

    assert (row.item["looking"], row.item["group"], row.item["told"]) == (False, "way", told)


def test_a_copy_that_was_found_and_failed_is_not_said_to_be_out_nowhere():
    (row,) = _gathered(_queued("searching", 1, searches=1, looking=False, outcome="grabbed"))

    assert row.item["told"] == "failed"


def test_a_search_waiting_its_turn_is_listed_as_not_looking_on_every_page(conn, fake):
    fake.add_title(FILM)
    fake.searched(FILM, times=2, looking=False, outcome="none_found")

    (item,) = engine_queue(fake, NOW)[0]

    assert item["looking"] is False


# --- a show with many downloads at once --------------------------------------------------------

BUSY = TitleKey("tv", 702)


def _busy(fake: FakeEngine, episodes: int = 6) -> list[str]:
    """A show each of whose *episodes* downloads by itself; their refs."""
    fake.know_show(BUSY.tmdb_id, "Lantern Row", tvdb_id=72, seasons={1: [AIRED] * episodes})
    fake.add_title(BUSY)
    releases = [
        _release(BUSY, f"E{n}", episodes=[EpisodeRef(1, n)]) for n in range(1, episodes + 1)
    ]
    for release in releases:
        fake.offer(release)
    return [fake.grab(release) for release in releases]


def _busy_row(conn) -> dict:
    titles.forget_built()
    return next(i for i in _listed(conn) if i["key"] == "tv-702")


@pytest.mark.parametrize("rest", ["queued", "downloading", "almost_ready"])
def test_a_show_with_held_copies_needs_somebody_whatever_the_rest_of_it_is_at(
    conn, people, fake, rest
):
    held, other, *moving = _busy(fake)
    for ref in (held, other):
        fake.fail_in_doubt(ref, f"{ref}.mkv", "its name says another country")
    if rest == "downloading":
        fake.progress(moving[0], 1000, bytes_per_second=1)
    elif rest == "almost_ready":
        fake.downloaded(moving[0])

    row = _busy_row(conn)

    assert (row["group"], row["stuck"], row["kept"]["download"]) == ("needs", "doubt", held)
    # What else is on its way is told beside the question.
    assert row["coming"] == 4


def test_the_copy_just_chosen_goes_in_before_another_of_the_same_episode_is_asked_about(
    conn, people, fake
):
    first, *_ = _busy(fake, 1)
    fake.fail_in_doubt(first, "a.mkv", "its name says another country")
    second = _release(BUSY, "Second", episodes=[EpisodeRef(1, 1)])
    fake.offer(second)
    fake.downloaded(fake.grab(second))

    row = _busy_row(conn)

    assert (row["group"], "kept" in row) == ("way", False)


def test_a_shows_progress_only_grows_as_its_downloads_land(conn, people, fake):
    refs = _busy(fake)
    seen = [_busy_row(conn)["percent"]]
    for n, ref in enumerate(refs):
        for left in (3000, 1000):
            fake.progress(ref, left, bytes_per_second=1)
            seen.append(_busy_row(conn)["percent"])
        fake.downloaded(ref)
        seen.append(_busy_row(conn)["percent"])
        if n == 2:  # one that is held for a person has come as well
            fake.fail_in_doubt(ref, "c.mkv", "its name says another country")
        else:
            fake.finish(ref)
        if ref != refs[-1]:
            seen.append(_busy_row(conn)["percent"])

    assert seen == sorted(seen)
    # The one held is looked for again, so it is not all there yet.
    assert (seen[0], seen[1], seen[-1]) == (0, 4, 99)


def test_an_episode_that_came_on_another_day_is_no_part_of_todays_progress():
    before = Event(
        1, NOW - timedelta(hours=20), EventKind.IMPORTED, "", SHOW, "Small Hours",
        episodes=(EpisodeRef(1, 1),),
    )  # fmt: skip
    coming = _queued("downloading", 1, 2, size_bytes=100, remaining_bytes=90, added_at=NOW)

    (row,) = _gathered(coming, arrived=[before])

    assert row.item["percent"] == 10


def test_what_landed_days_ago_still_counts_in_a_go_that_takes_days(conn, people, fake):
    refs = _busy(fake, 7)
    for ref in refs[:6]:
        fake.finish(ref)
        fake.advance(timedelta(hours=5))
    # The one that is left was taken only now, more than a day after the first came.
    fake._grabs[refs[6]].added_at = fake._now
    fake._now, shift = NOW, fake._now - NOW
    fake._events = [replace(e, at=e.at - shift) for e in fake._events]
    fake._grabs[refs[6]].added_at -= shift

    assert _busy_row(conn)["percent"] == 600 // 7


def test_the_time_left_of_a_show_is_until_the_last_of_it_and_the_next_one_has_its_own():
    (row,) = _gathered(
        _queued("downloading", 1, 1, size_bytes=600, remaining_bytes=600, bytes_per_second=1),
        *(_queued("queued", 1, n, size_bytes=6000, remaining_bytes=6000) for n in (2, 3)),
    )

    assert (row.item["minutes"], row.item["left"]) == (10, 210)


def test_the_header_gives_the_time_until_all_of_a_show_is_in(conn, people, fake):
    first, *_ = _busy(fake)
    fake.progress(first, 600, bytes_per_second=10)

    chip = titles.glance(conn, KEY, "alex", admin=True)["chip"]

    # 600 of the first, and five of 4000: not the one minute of the first.
    assert chip["next"]["left"] == 34


def test_a_show_with_more_to_come_is_not_nearly_there():
    (row,) = _gathered(_queued("almost_ready", 1, 1), _queued("queued", 1, 2))

    assert (row.item["state"], row.item["percent"]) == ("downloading", 50)


def test_the_home_card_fills_as_far_as_the_list_says(conn, people, fake):
    _ask(conn, "mia", BUSY)
    first, second, *_ = _busy(fake, 4)
    fake.finish(first)
    fake.progress(second, 2000, bytes_per_second=1)
    titles.forget_built()

    (own,) = titles.glance(conn, KEY, "mia", admin=False)["own"]

    assert (own["percent"], own["fill"]) == (37, 37)


def _here(fake: FakeEngine, *numbers: int) -> None:
    """Files of BUSY that came by another way, while the download of each goes on."""
    for number in numbers:
        release = _release(BUSY, f"Here{number}", episodes=[EpisodeRef(1, number)])
        fake._import(fake._grabs.pop(fake._start(release, replace_existing=False)))


def test_episodes_that_are_there_already_are_not_told_as_missing(conn, people, fake):
    fake.know_show(BUSY.tmdb_id, "Lantern Row", tvdb_id=72, seasons={1: [AIRED] * 3, 2: [AIRED]})
    fake.add_title(BUSY)
    for n, episodes in ((1, [(1, 1), (1, 2), (1, 3)]), (2, [(2, 1)])):
        pack = _release(BUSY, f"Pack{n}", episodes=[EpisodeRef(*e) for e in episodes])
        fake.offer(pack)
        fake.grab(pack)
    _here(fake, 1, 2)
    assert _busy_row(conn)["seasons"] == [{"n": 1, "missing": 1}, {"n": 2, "missing": 1}]

    _here(fake, 3)
    assert _busy_row(conn)["seasons"] == [{"n": 1, "replacing": 3}, {"n": 2, "missing": 1}]


def test_a_show_whose_every_download_replaces_what_is_there_is_another_copy(conn, people, fake):
    _busy(fake, 2)
    _here(fake, 1, 2)

    row = _busy_row(conn)

    assert (row["copy"], row["group"]) == ("another", "way")


def test_a_show_that_lacks_episodes_too_is_not_told_as_another_copy():
    (row,) = _gathered(
        _queued("downloading", 1, 1),
        _queued("downloading", 1, 2, replaces_existing=True, asked=True),
    )

    assert "copy" not in row.item


def _leftover(ref: str, key: TitleKey = SHOW, size: int = 0) -> dict:
    q = replace(_queued("needs_attention", 1), ref=ref, key=key, size_bytes=size)
    return {"title": "Small Hours", "q": (q,)}


def test_the_leftovers_of_a_title_are_one_row_that_counts_them():
    empty = {"hero": None, "queue": [], "upcoming": []}
    cards = [_leftover("a", size=3), _leftover("b", size=4), _leftover("c", FILM)]

    rows = titles.gather(empty, cards, ())  # type: ignore[arg-type]

    told = {r.item["title"] + r.item["kind"]: r for r in rows}
    assert len(rows) == 2
    several, one = told["Small Hoursshow"], told["Small Hoursfilm"]
    assert (several.item["leftovers"], several.item["size"]["total"]) == (2, 7)
    assert [q.ref for q in several.downloads] == ["a", "b"]
    assert "leftovers" not in one.item

    # A press meant for those shown finds no row once there is another.
    more = titles.gather(empty, [*cards, _leftover("d")], ())  # type: ignore[arg-type]
    assert several.item["key"] not in {r.item["key"] for r in more}


def _asked_copy(fake: FakeEngine, number: int) -> str:
    """Another copy a person asked for of an episode of BUSY that is there."""
    release = _release(BUSY, f"Copy{number}", episodes=[EpisodeRef(1, number)])
    return fake._start(release, replace_existing=True, asked=True)


def _figures(conn, fake: FakeEngine) -> dict[str, int | None]:
    """How far BUSY is, as each place that draws it is told."""
    from mediaman.web.routes.watch import title_now

    titles.forget_built()
    row = next(i for i in _listed(conn) if i["key"] == "tv-702")
    glance = titles.glance(conn, KEY, "alex", admin=True)
    (own,) = [o for o in glance["own"] if o["key"] == "tv-702"]
    now = title_now.build(conn, KEY, "alex", "tmdb-tv-702")
    found = {"row": row["percent"], "poster": own["fill"], "title page": now["item"]["percent"]}
    if part := now["seasons"][0]["part"]:
        found["its season"] = part["percent"]
    if (following := glance["chip"]["next"]) and following["state"] == row["state"]:
        found["chip"] = following["percent"]
    return found


def test_every_place_gives_one_figure_of_a_mixed_show_and_it_never_falls(
    conn, people, fake, monkeypatch
):
    """Two replaced, three new, one paused, one held for a person and one searched for."""
    monkeypatch.setattr("mediaman.domain.library.catalog.held_details", lambda *_a: None)
    fake.know_show(BUSY.tmdb_id, "Lantern Row", tvdb_id=72, seasons={1: [AIRED] * 8})
    fake.add_title(BUSY)
    _ask(conn, "alex", BUSY)
    _here(fake, 1, 2)
    # Those came long before.
    fake._events = [replace(e, at=e.at - timedelta(days=2)) for e in fake._events]
    # The one searched for has been for so long that it is told as stuck.
    fake.searched(BUSY, 1, times=STUCK_AFTER_SEARCHES)
    copies = [_asked_copy(fake, n) for n in (1, 2)]
    new = []
    for n in (3, 4, 5, 6, 7):
        release = _release(BUSY, f"E{n}", episodes=[EpisodeRef(1, n)])
        fake.offer(release)
        new.append(fake.grab(release))
    *new, paused, held = new
    fake.progress(paused, 3000)
    fake.pause(paused)
    walked = [_figures(conn, fake)]

    def step(change) -> None:
        change()
        walked.append(_figures(conn, fake))

    fake.progress(held, 2000)
    step(lambda: fake.fail_in_doubt(held, "h.mkv", "its name says another country"))
    # The last copy to replace one lands while new ones are still to come.
    for ref in (new[0], *copies, *new[1:]):
        step(partial(fake.progress, ref, 2000, bytes_per_second=1))
        step(partial(fake.downloaded, ref))
        step(partial(fake.finish, ref))
    late = _release(BUSY, "E8", episodes=[EpisodeRef(1, 8)])
    fake.offer(late)
    grabbed: list[str] = []
    step(lambda: grabbed.append(fake.grab(late)))
    step(lambda: fake.progress(grabbed[0], 1000, bytes_per_second=1))
    step(lambda: fake.resume(paused))
    step(lambda: fake.progress(paused, 1000, bytes_per_second=1))
    step(lambda: fake.finish(grabbed[0]))

    for told in walked:
        assert len(set(told.values())) == 1, told
    assert {"row", "poster", "title page", "its season", "chip"} <= walked[1].keys() | walked[
        2
    ].keys()
    seen = [told["row"] for told in walked]
    assert seen == sorted(seen)
    # Seven of eight are in or wait for a word, and three quarters of the last.
    assert (seen[0], seen[-1]) == (3, 775 // 8)


def test_what_nobody_asked_to_have_replaced_is_no_part_of_a_shows_progress():
    def landed(n: int, ref: str) -> Event:
        return Event(
            n, NOW - timedelta(minutes=n), EventKind.IMPORTED, ref, SHOW, "Small Hours",
            episodes=(EpisodeRef(1, n),), replaced=True,
        )  # fmt: skip

    coming = _queued("downloading", 1, 9, size_bytes=100, remaining_bytes=90, added_at=NOW)
    better = _queued("downloading", 1, 8, replaces_existing=True, added_at=NOW)

    rows = _gathered(
        coming, better, landed=[landed(1, "asked"), landed(2, "unasked")], betters={"unasked"}
    )

    percents = {r.item["key"]: r.item["percent"] for r in rows}
    # One landed of the two each; the better copy has fetched nothing yet.
    assert percents == {"tv-701": 55, "tv-701:better": 50}


def test_a_better_copy_nobody_asked_for_is_known_by_its_download_after_it_landed(conn):
    at = NOW.isoformat()
    conn.executemany(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, asked,"
        " state, state_since, created_at, updated_at) VALUES (?, 'tv', 1, 'r', ?, ?, ?, ?, ?, ?)",
        [
            (ref, origin, asked, state, at, at, at)
            for ref, origin, asked, state in (
                ("better", "upgrade", 0, "imported"),
                ("asked", "upgrade", 1, "imported"),
                ("new", "backlog", 0, "imported"),
                ("coming", "upgrade", 0, "downloading"),
            )
        ],
    )

    assert titles._unasked(conn, NOW - timedelta(days=1)) == {"better"}
    assert titles._unasked(conn, NOW + timedelta(days=1)) == set()


@pytest.mark.parametrize("state", ["paused", "needs_attention", "searching"])
def test_no_time_is_given_for_all_of_a_show_while_a_part_of_it_stands_still(state):
    moving = _queued("downloading", 1, 1, size_bytes=600, remaining_bytes=600, bytes_per_second=1)
    waits = _queued("queued", 1, 2, size_bytes=600, remaining_bytes=600)

    (whole,) = _gathered(moving, waits)
    (row,) = _gathered(moving, waits, _queued(state, 1, 3))

    assert whole.item["left"] == 20
    assert (row.item["minutes"], row.item.get("left")) == (10, None)


def test_a_held_copy_whose_episode_is_looked_for_too_takes_no_time_from_the_rest(
    conn, people, fake
):
    held, first, *_ = _busy(fake)
    fake.fail_in_doubt(held, "a.mkv", "its name says another country")
    fake.progress(first, 600, bytes_per_second=10)

    row = _busy_row(conn)

    # The engine goes on looking for the episode, but a copy of it is in.
    assert any(q.status is QueueStatus.SEARCHING for q in fake.queue())
    assert (row["kept"]["download"], row["left"]) == (held, 27)


@pytest.mark.parametrize("state", ["searching", "stuck", "given_up"])
def test_a_show_is_not_all_there_while_a_part_of_it_is_still_looked_for(state):
    landed = Event(
        1, NOW, EventKind.IMPORTED, "", SHOW, "Small Hours",
        episodes=tuple(EpisodeRef(1, n) for n in range(1, 4)),
    )  # fmt: skip
    last = _queued("downloading", 1, 4, size_bytes=100, remaining_bytes=0, bytes_per_second=1)

    (row,) = _gathered(last, _queued(state, 2), landed=[landed])

    assert (row.item["percent"], row.item["left"]) == (80, None)
    # Found, it starts at nothing done, which it counted as before.
    (row,) = _gathered(last, _queued("queued", 2), landed=[landed])
    assert row.item["percent"] == 80


def test_a_show_is_not_all_there_while_another_copy_of_a_held_one_is_looked_for(conn, people, fake):
    held, last = _busy(fake, 2)
    fake.fail_in_doubt(held, "a.mkv", "its name says another country")
    fake.downloaded(last)

    assert _busy_row(conn)["percent"] == 99


def test_the_chip_says_when_the_very_next_one_of_any_title_lands(conn, people, fake):
    first, *_ = _busy(fake)
    fake.progress(first, 120, bytes_per_second=1)  # the next of a show that takes hours
    fake.add_title(FILM)
    film = _release(FILM, "Film")
    fake.offer(film)
    fake.progress(fake.grab(film), 1200, bytes_per_second=1)
    titles.forget_built()

    following = titles.glance(conn, KEY, "alex", admin=True)["chip"]["next"]

    assert (following["minutes"], following["soon"], "left" in following) == (20, 2, False)


def test_a_held_show_names_the_part_of_it_that_is_paused(conn, people, fake):
    held, paused, another, *_ = _busy(fake)
    fake.fail_in_doubt(held, "a.mkv", "its name says another country")
    assert "paused" not in _busy_row(conn)

    fake.pause(paused)
    assert _busy_row(conn)["paused"] == "Episode 2"

    # Not all of the season: the others go on.
    fake.pause(another)
    assert _busy_row(conn)["paused"] == "2 episodes"


def test_a_paused_download_with_nothing_left_to_fetch_is_told_as_downloaded(conn, people, fake):
    held, paused, *_ = _busy(fake, 2)
    fake.fail_in_doubt(held, "a.mkv", "its name says another country")
    fake.pause(paused)
    assert "fetched" not in _busy_row(conn)

    fake.progress(paused, 0)
    fake.pause(paused)

    row = _busy_row(conn)
    # The held one's episode is still looked for, so not all of the show is in.
    assert (row["fetched"], row["percent"], "resume" in row["can"]) == (True, 99, True)


def test_the_chip_tells_when_the_next_one_lands_and_when_all_are_in(conn, people, fake):
    first, *_ = _busy(fake)
    fake.progress(first, 600, bytes_per_second=10)
    titles.forget_built()

    following = titles.glance(conn, KEY, "alex", admin=True)["chip"]["next"]

    assert (following["minutes"], following["left"]) == (1, 34)


def test_an_episode_still_looked_for_counts_as_none_of_it_done(conn, people, fake):
    fake.know_show(BUSY.tmdb_id, "Lantern Row", tvdb_id=72, seasons={1: [AIRED] * 2})
    fake.add_title(BUSY)
    one, two = (_release(BUSY, f"E{n}", episodes=[EpisodeRef(1, n)]) for n in (1, 2))
    fake.offer(one)
    fake.progress(fake.grab(one), 400, bytes_per_second=1)
    before = _busy_row(conn)["percent"]

    fake.offer(two)
    fake.grab(two)

    assert (before, _busy_row(conn)["percent"]) == (45, 45)


def test_a_paused_episode_leaves_the_question_about_a_held_copy(conn, people, fake):
    held, paused, *_ = _busy(fake)
    fake.fail_in_doubt(held, "a.mkv", "its name says another country")
    fake.pause(paused)

    row = _busy_row(conn)

    assert (row["stuck"], row["kept"]["download"]) == ("doubt", held)
    assert {"use", "remove", "resume"} <= set(row["can"])


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        (
            "it runs 54 minutes, so it may hold two episodes",
            "Season 1, episode 2 runs 54 minutes, so it may hold two episodes.",
        ),
        ("its length is not known", "Season 1, episode 2: its length is not known."),
        ("The copy is locked", "Season 1, episode 2: The copy is locked."),
    ],
)
def test_why_a_part_of_a_show_is_stuck_is_a_sentence_that_names_the_episode(
    conn, people, fake, reason, said
):
    first, second, *_ = _busy(fake)
    fake.hold(second, reason)

    row = _busy_row(conn)
    part = titles.parts(titles.built(conn, KEY), "tv-702")[1]

    assert (row["why"], part["why"]) == (said, said)


def test_why_a_film_is_stuck_is_a_sentence(conn, people, fake):
    fake.hold(_download(fake), "it runs 54 minutes, and may be another film")

    assert _one(conn)["why"] == "The video runs 54 minutes, and may be another film."


def test_two_sets_of_leftovers_never_share_a_key():
    empty = {"hero": None, "queue": [], "upcoming": []}

    def key(*refs: str) -> str:
        (row,) = titles.gather(empty, [_leftover(ref) for ref in refs], ())  # type: ignore[arg-type]
        return row.item["key"]

    # The last and the count of both are the same.
    assert key("a", "c") != key("b", "c")
    assert key("a", "c") == key("a", "c")


def test_a_show_of_many_episodes_costs_no_more_statements_than_one_of_few(conn, people, fake):
    def statements(episodes: int) -> int:
        _busy(fake, episodes)
        _busy_row(conn)
        titles.forget_built()
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        _listed(conn)
        conn.set_trace_callback(None)
        return len(seen)

    few = statements(2)
    fake._grabs.clear()
    assert statements(400) == few
