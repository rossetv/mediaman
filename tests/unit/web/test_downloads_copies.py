"""The two answers behind choosing a copy by hand: every copy on offer with why it is not taken,
and the press that takes one. Real routes over the real engine, with a made-up indexer."""

# ruff: noqa: F811 - the tests name the fixtures imported here

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import titles
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Evicted,
    NamesNoEpisode,
    NoRoom,
    PickNotServed,
    TitleKey,
)
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.indexers.newznab import NewznabError
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions import jobs
from mediaman.web import register_security_middleware
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import activity
from mediaman.web.repository.history import Filters, Viewer, history_page, viewer_for
from mediaman.web.routes import downloads_act, downloads_copies
from mediaman.web.routes.history import _build_item
from tests.unit.domain.engine.search.everyday_home import NOW, post
from tests.unit.domain.engine.search.test_by_hand import (  # noqa: F401 - fixtures
    LARGE,
    OTHER,
    PACK,
    WEB,
    _key,
    _live,
    conn,
    home,
)

_LIMITERS = (downloads_copies._LOOK_LIMITER, downloads_act._ITEM_ACTION_LIMITER)


@pytest.fixture(autouse=True)
def fresh():
    def clear():
        _reset_previous_queue()
        clear_library_index()
        titles.reset()
        for limiter in _LIMITERS:
            limiter.reset()

    clear()
    yield
    clear()


@pytest.fixture
def engine(home, conn, monkeypatch):
    """The running engine, made at first ask: it takes the indexers the home has by then."""
    made: list = []

    def running():
        if not made:
            made.append(_live(home))
        return made[0]

    def restart():
        home.close()
        home._parts = None
        made.clear()

    running.restart = restart
    monkeypatch.setattr(current, "engine", running)
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, role, email, created_at)"
        " VALUES (?, 'x', ?, ?, '2026-01-01')",
        [(n, r, f"{n}@example.com") for n, r in (("alex", "admin"), ("sam", "viewer"))],
    )
    # The list would ask the saved client how it does; the grabs go to the home's own stand-in.
    conn.execute("DELETE FROM engine_download_clients")
    conn.commit()
    return running


@pytest.fixture
def client(app_factory, conn, engine):
    app = app_factory(downloads_copies.router, downloads_act.router, conn=conn)
    register_security_middleware(app)

    def signed_in(name: str | None) -> TestClient:
        made = TestClient(app, headers={"origin": "http://testserver"})
        if name:
            made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return signed_in


@pytest.fixture
def admin(client):
    return client("alex")


def _film(home) -> str:
    profile = home.profile("movie", max_quality="Bluray-1080p", dolby_vision_allowed=0)
    return f"movie-{_key(home, 'movie', home.film(profile_id=profile).title_id).tmdb_id}"


def _show(home, episodes=((1, 1), (1, 2))) -> str:
    return f"tv-{_key(home, 'tv', home.show(episodes=episodes)).tmdb_id}"


def _look(who: TestClient, key: str, **scope: int):
    """The copies, as "See the copies" asks for them; with ``again=1`` as "Search again" does."""
    return who.get(f"/api/downloads/{key}/copies", params=scope)


def _take(who: TestClient, key: str, copy_id: str, **scope: int):
    return who.post(f"/api/downloads/{key}/copies", json={"id": copy_id, **scope})


def _copies(reply) -> dict[str, dict]:
    assert reply.status_code == 200, reply.text
    return {c["release"]: c for c in reply.json()["copies"]}


def _refused(reply) -> tuple[int, str]:
    body = reply.json()
    assert body["ok"] is False and body["message"]
    return reply.status_code, body["error"]


def test_a_look_lists_what_fits_first_and_each_reason_and_the_press_fetches_that_copy(home, admin):
    key = _film(home)
    home.indexer(post(LARGE, gb=12), post(WEB, hours=48))

    reply = _look(admin, key)

    body = reply.json()
    assert {k: v for k, v in body.items() if k != "copies"} == {
        "ok": True, "title": "Example Film", "year": 2019, "kind": "film", "season": None,
        "episode": None, "next_look": NOW.isoformat(), "coming": [], "unheard": [], "left_out": 0,
    }  # fmt: skip
    first, large = body["copies"]
    assert first == {
        "id": first["id"], "release": WEB, "picture": "1080p", "source": "web download",
        "dolby_vision": False, "size_bytes": int(1.5 * 1024**3), "age_days": 2, "languages": [],
        "indexer": "Indexer 1", "pack": False, "episodes": [], "ref": None, "fits": True,
        "why_not": [], "waits_for_room": False, "can_choose": True, "takes": [], "replaces": False,
    }  # fmt: skip
    assert (large["release"], large["fits"], large["can_choose"]) == (LARGE, False, True)
    assert (large["picture"], large["source"], large["dolby_vision"]) == ("2160p", "Blu-ray", True)
    assert [(w["code"], w["short"]) for w in large["why_not"]] == [
        ("picture", "Quality"),
        ("dolby_vision", "Dolby Vision"),
    ]
    assert home.client.sent == []

    took = _take(admin, key, large["id"])

    assert took.status_code == 200, took.text
    chosen = took.json()["chosen"]
    assert (chosen["release"], chosen["waits_for_room"]) == (LARGE, False)
    assert [item["key"] for item in took.json()["items"]] == [key]
    assert home.client.sent == [LARGE]
    after = _look(admin, key).json()
    assert after["coming"] == [{"release": LARGE, "ref": chosen["ref"], "waits_for_room": False}]
    assert {c["release"]: c["ref"] for c in after["copies"]} == {LARGE: chosen["ref"], WEB: None}


def test_the_same_copy_twice_is_one_download_and_another_is_refused(home, admin):
    key = _film(home)
    home.indexer(post(WEB), post(OTHER))
    copies = _copies(_look(admin, key))

    first, second = (_take(admin, key, copies[WEB]["id"]) for _ in range(2))
    other = _take(admin, key, copies[OTHER]["id"])

    assert first.json()["chosen"] == second.json()["chosen"]
    assert home.client.sent == [WEB]
    assert _refused(other) == (409, "already_coming")
    assert (other.json()["release"], other.json()["ref"]) == (WEB, first.json()["chosen"]["ref"])


def test_a_copy_with_no_room_yet_is_said_to_wait_and_one_without_any_is_refused(
    home, admin, engine, monkeypatch
):
    key = _film(home)
    home.indexer(post(WEB))
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 0)
    most = [10**15]
    monkeypatch.setattr(allowance, "room_after_removals", lambda *_args: lambda _slots: most[0])

    (listed,) = _copies(_look(admin, key)).values()
    took = _take(admin, key, listed["id"])

    assert (listed["fits"], listed["waits_for_room"], listed["can_choose"]) == (True, True, True)
    ref = took.json()["chosen"]["ref"]
    assert took.json()["chosen"]["waits_for_room"] is True
    after = _look(admin, key).json()
    assert after["coming"] == [{"release": WEB, "ref": ref, "waits_for_room": True}]
    assert after["copies"][0]["ref"] == ref

    most[0] = -1
    home.indexer(post(OTHER))
    engine.restart()
    refused = _copies(_look(admin, key))[OTHER]

    assert [w["code"] for w in refused["why_not"]] == ["no_room"]
    assert (refused["can_choose"], refused["waits_for_room"]) == (False, False)
    assert _refused(_take(admin, key, refused["id"])) == (409, "no_room")


def test_a_show_is_listed_and_chosen_by_season_and_episode(home, admin):
    key = _show(home)
    one = "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"
    two = "Example.Show.S01E02.1080p.WEB-DL.H.264-GRP"
    home.indexer(post(one), post(two), post(PACK, gb=3))

    copies = _copies(_look(admin, key, season=1, episode=2))

    assert set(copies) == {two, PACK}
    assert (copies[PACK]["pack"], copies[two]["pack"]) == (True, False)
    assert copies[two]["episodes"] == [{"season": 1, "number": 2}]
    took = _take(admin, key, copies[two]["id"], season=1, episode=2)
    assert took.status_code == 200, took.text
    assert home.client.sent == [two]
    assert [c["release"] for c in _look(admin, key, season=1, episode=2).json()["coming"]] == [two]
    assert _look(admin, key, season=1, episode=1).json()["coming"] == []


def test_the_next_look_is_told_while_the_title_is_looked_for(home, admin, engine):
    key = _film(home)
    home.indexer()
    home.search_due()
    (row,) = engine().queue()

    said = _look(admin, key).json()

    assert row.next_search_at is not None
    assert datetime.fromisoformat(said["next_look"]) == row.next_search_at


def test_sources_not_heard_are_named_and_all_of_them_used_up_is_an_outage(home, admin, engine):
    key = _film(home)
    silent = home.indexer()
    home.indexer()
    silent.error = OSError("down")

    body = _look(admin, key).json()

    assert (body["copies"], body["unheard"]) == ([], [{"name": "Indexer 1", "why": "no_answer"}])

    home.slots.clear()
    spent = home.indexer(post(WEB), daily_query_limit=1)
    home.status.begin_query(spent.id, query_limit=1, grab_limit=None)
    engine.restart()
    reply = _look(admin, key)

    assert _refused(reply) == (503, "day_used")
    assert reply.json()["again_at"].endswith("T00:00:00+00:00")


def test_no_source_answering_is_said_to_be_that(home, admin):
    key = _film(home)
    home.indexer().error = OSError("down")

    assert _refused(_look(admin, key)) == (503, "no_answer")


@pytest.mark.parametrize(
    ("kind", "scope", "expected"),
    [
        ("film", {"season": 1}, (422, "bad_scope")),
        ("show", {}, (422, "bad_scope")),
        ("show", {"episode": 1}, (422, "bad_scope")),
        ("other", {}, (422, "bad_scope")),
        ("unknown", {}, (404, "not_tracked")),
        ("show", {"season": 7}, (404, "no_such_episode")),
        ("show", {"season": 1, "episode": 9}, (404, "no_such_episode")),
    ],
)
def test_a_title_or_part_that_is_not_there_is_refused_by_both(home, admin, kind, scope, expected):
    key = {"film": lambda: _film(home), "show": lambda: _show(home)}.get(
        kind, lambda: {"other": "film-1", "unknown": "movie-4040"}[kind]
    )()

    assert _refused(_look(admin, key, **scope)) == expected
    assert _refused(_take(admin, key, "0" * 16, **scope)) == expected


def test_an_id_that_was_never_listed_asks_for_nothing(home, admin):
    key = _film(home)
    home.indexer(post(WEB))

    assert _refused(_take(admin, key, "0" * 16)) == (409, "search_again")
    assert home.client.sent == []


def test_a_copy_the_rules_that_bend_for_nobody_refuse_cannot_be_chosen(home, admin):
    key = _show(home, ((1, 1),))
    home.indexer(post("Example.Show.S01E01.1080p.WEB-DL.sample.H.264-GRP", gb=0.01))
    (listed,) = _copies(_look(admin, key, season=1, episode=1)).values()

    reply = _take(admin, key, listed["id"], season=1, episode=1)

    assert listed["can_choose"] is False
    assert _refused(reply) == (409, "cannot_choose")
    assert home.client.sent == []


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (NoRoom(), (409, "no_room")),
        (NamesNoEpisode("its names say no episode"), (409, "cannot_choose")),
        (Evicted("x was evicted"), (409, "removed")),
        (PickNotServed("Harbor did not hand over that copy."), (503, "unavailable")),
        (RuntimeError("https://h.example.invalid/?apikey=SECRETKEY"), (503, "unavailable")),
    ],
)
def test_each_way_a_press_fails_has_its_code(admin, home, engine, monkeypatch, raised, expected):
    def fail(*_args, **_kwargs):
        raise raised

    key = _film(home)
    monkeypatch.setattr(engine(), "choose", fail)

    reply = _take(admin, key, "0" * 16)

    assert _refused(reply) == expected
    assert "SECRETKEY" not in reply.text


def test_no_address_or_key_of_an_indexer_is_in_an_answer_or_a_log_line(home, admin, caplog):
    caplog.set_level(logging.DEBUG, logger="mediaman")
    key = _film(home)
    indexer = home.indexer(post(WEB))
    address = "https://dl.example.invalid/get?apikey=SECRETKEY"
    posted = indexer._posted
    indexer._posted = lambda: [replace(i, guid=address + i.title, link=address) for i in posted()]
    indexer.nzb_error = NewznabError(f"refused: {address}")

    looked = _look(admin, key)
    (listed,) = _copies(looked).values()
    failed = _take(admin, key, listed["id"])
    indexer.error = OSError(address)
    home.now = NOW + timedelta(days=1)
    silent = _look(admin, key)

    assert _refused(failed) == (503, "unavailable")
    assert "SECRETKEY" not in looked.text + failed.text + silent.text + caplog.text
    # A post's guid is often a web address: neither it nor the link to the NZB is sent out.
    assert "dl.example.invalid" not in looked.text + silent.text


@pytest.mark.parametrize(("name", "status"), [("sam", 403), (None, 401)])
def test_only_an_admin_may_look_or_choose(home, client, name, status):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    who = client(name)

    assert _look(who, key).status_code == status
    assert _take(who, key, "0" * 16).status_code == status
    assert indexer.searched == 0


def test_a_press_from_another_site_is_refused(home, admin):
    key = _film(home)
    home.indexer(post(WEB))
    (listed,) = _copies(_look(admin, key)).values()

    reply = admin.post(
        f"/api/downloads/{key}/copies",
        json={"id": listed["id"]},
        headers={"origin": "https://elsewhere.example.invalid"},
    )

    assert reply.status_code == 403
    assert home.client.sent == []


@pytest.mark.parametrize(
    ("limiter", "press"),
    [
        (downloads_copies._LOOK_LIMITER, _look),
        (downloads_act._ITEM_ACTION_LIMITER, lambda who, key: _take(who, key, "0" * 16)),
    ],
)
def test_presses_sent_too_often_are_refused_with_how_long_to_wait(home, admin, limiter, press):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    for _ in range(limiter._max_attempts):
        limiter.check("alex")

    reply = press(admin, key)

    assert _refused(reply) == (429, "too_many_requests")
    assert reply.json()["retry_after"] > 0
    assert indexer.searched == 0


@pytest.mark.parametrize("posts", [(WEB, LARGE), ()], ids=["copies", "none"])
def test_a_list_opened_again_soon_asks_no_source_and_search_again_does(home, admin, posts):
    key = _film(home)
    indexer = home.indexer(*map(post, posts))
    first = _copies(_look(admin, key))
    asked = indexer.searched
    home.now += timedelta(minutes=9)

    again = _copies(_look(admin, key))

    assert (again, indexer.searched) == (first, asked)
    assert asked > 0

    indexer.posts.append(post(OTHER))
    found = _copies(_look(admin, key, again=1))

    assert set(found) == {*posts, OTHER}
    assert indexer.searched > asked
    # What the new look found is what the next opening shows.
    asked = indexer.searched
    assert (_copies(_look(admin, key)), indexer.searched) == (found, asked)


def test_a_list_opened_again_later_is_looked_for_anew(home, admin):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    _look(admin, key)
    indexer.posts.append(post(OTHER))
    home.now += timedelta(minutes=10)

    assert set(_copies(_look(admin, key))) == {WEB, OTHER}


def test_a_list_opened_again_is_judged_by_the_rules_the_room_and_the_files_of_now(
    home, admin, conn, monkeypatch
):
    key = _film(home)
    indexer = home.indexer(post(WEB), post(OTHER))
    before = _copies(_look(admin, key))
    asked = indexer.searched
    film = conn.execute("SELECT id FROM engine_movies").fetchone()[0]
    store.add_movie_file(conn, film, "x.mkv", NOW.isoformat(), quality_name="HDTV-720p")
    conn.execute("UPDATE engine_quality_profiles SET max_quality = 'WEBDL-1080p'")
    conn.commit()
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 0)
    monkeypatch.setattr(allowance, "room_after_removals", lambda *_args: lambda _slots: 10**15)

    after = _copies(_look(admin, key))

    def told(of):
        return {n: (c["fits"], c["waits_for_room"], c["replaces"]) for n, c in of.items()}

    assert told(before) == {WEB: (True, False, False), OTHER: (True, False, False)}
    assert told(after) == {WEB: (True, True, True), OTHER: (False, True, True)}
    assert indexer.searched == asked


def test_twenty_seasons_opened_one_after_the_other_and_again_meet_no_limit(home, admin):
    key = _show(home, tuple((season, 1) for season in range(1, 21)))
    indexer = home.indexer(post(PACK, gb=3))

    first = [_look(admin, key, season=n) for n in range(1, 21)]
    asked = indexer.searched
    second = [_look(admin, key, season=n) for n in range(1, 21)]

    assert {r.status_code for r in first + second} == {200}
    assert [r.json() for r in first] == [r.json() for r in second]
    assert [bool(r.json()["copies"]) for r in first] == [True] + [False] * 19
    assert indexer.searched == asked


def test_a_look_a_source_did_not_answer_is_made_anew(home, admin):
    key = _film(home)
    home.indexer(post(WEB))
    silent = home.indexer(post(OTHER))
    silent.error = OSError("down")
    assert _look(admin, key).json()["unheard"] == [{"name": "Indexer 2", "why": "no_answer"}]
    silent.error = None
    # Past the rest a failed indexer is given.
    home.now += timedelta(minutes=9)

    body = _look(admin, key)

    assert set(_copies(body)) == {WEB, OTHER}
    assert body.json()["unheard"] == []


def test_a_look_that_lacks_only_a_source_used_up_for_the_day_is_shown_again(home, admin):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    spent = home.indexer(post(OTHER), daily_query_limit=1)
    home.status.begin_query(spent.id, query_limit=1, grab_limit=None)
    first = _look(admin, key).json()
    asked = indexer.searched

    assert first["unheard"] == [{"name": "Indexer 2", "why": "day_used"}]
    assert (_look(admin, key).json(), indexer.searched) == (first, asked)


def test_an_indexer_taken_away_takes_its_copies_from_the_list(home, admin):
    key = _film(home)
    stays, goes = home.indexer(post(WEB)), home.indexer(post(OTHER))
    before = _copies(_look(admin, key))
    asked = stays.searched
    # They are read again every few minutes, mostly unchanged.
    home.parts[0].set_indexers(list(home.slots.values()))
    assert (_copies(_look(admin, key)), stays.searched) == (before, asked)

    home.parts[0].set_indexers([home.slots[stays.id]])

    assert (set(before), set(_copies(_look(admin, key)))) == ({WEB, OTHER}, {WEB})
    assert goes.searched == asked


def test_that_there_was_no_copy_is_not_said_again_once_one_is_on_its_way(home, admin, conn):
    key = _film(home)
    indexer = home.indexer()
    assert _copies(_look(admin, key)) == {}
    indexer.posts.append(post(WEB))
    home.press(Unit("movie", conn.execute("SELECT id FROM engine_movies").fetchone()[0]))
    assert home.client.sent == [WEB]

    body = _look(admin, key).json()

    assert [c["release"] for c in body["copies"]] == [c["release"] for c in body["coming"]] == [WEB]


def test_once_a_copy_turns_out_to_be_gone_the_next_look_asks_anew(home, admin):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    _look(admin, key)
    asked = indexer.searched

    assert _refused(_take(admin, key, "0" * 16)) == (409, "search_again")

    _look(admin, key)
    assert indexer.searched > asked


def test_the_copies_left_out_of_a_long_list_are_first_those_that_cannot_be_chosen(
    home, admin, monkeypatch
):
    monkeypatch.setattr(downloads_copies, "_MOST", 1)
    key = _show(home, ((1, 1),))
    sample = "Example.Show.S01E01.1080p.WEB-DL.sample.H.264-GRP"
    refused = "Example.Show.S01E01.480p.WEB-DL.H.264-GRP"
    home.indexer(post(sample, gb=0.01), post(refused))

    body = _look(admin, key, season=1).json()

    assert ([c["release"] for c in body["copies"]], body["left_out"]) == ([refused], 1)


def test_a_chosen_copy_is_on_record_and_so_is_its_failing(home, conn, engine, admin):
    key = _film(home)
    home.indexer(post(WEB), post(OTHER, hours=48))
    took = _take(admin, key, _copies(_look(admin, key))[OTHER]["id"])
    assert took.status_code == 200, took.text
    title = TitleKey("movie", int(key.removeprefix("movie-")))

    def lines():
        viewer = Viewer(1, "alex", "2026-01-01", is_admin=True)
        days = activity.days(conn, viewer, NOW, UTC)
        return {(line.before, line.more) for day in days for line in day.lines}

    assert ("You chose a copy of", OTHER) in lines()
    history = history_page(conn, viewer_for(conn, "alex"), Filters(action="downloads"))
    (told,) = [_build_item(entry)["detail"] for entry in history.entries]
    assert OTHER in told and "[ref" not in told
    choice = engine().last_choice(title)
    assert (choice.release, choice.here, choice.no_good) == (OTHER, False, "")

    home.fail("the files could not be repaired")

    assert home.client.sent == [OTHER, WEB]
    assert engine().last_choice(title).no_good == "the files could not be repaired"
    failed = f"{OTHER}: the files could not be repaired"
    assert ("The chosen copy of", failed) in lines()


def test_the_file_that_came_from_a_chosen_copy_is_known_as_chosen_by_hand(
    home, conn, engine, admin
):
    key = _show(home)
    one = "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"
    home.indexer(post(one))
    took = _take(admin, key, _copies(_look(admin, key, season=1))[one]["id"], season=1)
    assert took.status_code == 200, took.text
    title = TitleKey("tv", int(key.removeprefix("tv-")))
    (grab,) = conn.execute("SELECT id FROM engine_grabs").fetchone()
    episode = conn.execute("SELECT id FROM engine_episodes WHERE episode_number = 1").fetchone()
    file = store.add_episode_file(
        conn, episode["id"], "1.mkv", NOW.isoformat(), imported_from_grab_id=grab
    )
    assert file

    assert engine().last_choice(title, 1).here
    assert engine().last_choice(title, 1, 1).here
    assert engine().last_choice(title, 1, 2) is None
    assert engine().last_choice(title, 2) is None


def test_each_copy_says_what_it_would_fetch_and_replace_and_so_does_the_press(home, admin):
    have = {1: "Example.Show.S01E01.720p.HDTV.H.264-GRP"}
    key = f"tv-{_key(home, 'tv', home.show(episodes=((1, 1), (1, 2)), have=have)).tmdb_id}"
    one = "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"
    worse = "Example.Show.S01.720p.HDTV.H.264-GRP"
    home.indexer(post(one), post(PACK, gb=3), post(worse, gb=3))
    first, second = ({"season": 1, "number": n} for n in (1, 2))

    copies = _copies(_look(admin, key, season=1))

    said = {name: (c["takes"], c["replaces"]) for name, c in copies.items()}
    assert said == {
        one: ([first], [first]),
        PACK: ([first, second], [first]),
        worse: ([second], []),
    }
    for _ in range(2):
        chosen = _take(admin, key, copies[PACK]["id"], season=1).json()["chosen"]
        assert (chosen["takes"], chosen["replaces"]) == ([first, second], [first])


def test_a_films_copy_says_whether_it_replaces_the_file_there(home, admin):
    profile = home.profile("movie")
    film = home.film(have="Example.Film.2019.720p.WEB-DL.H.264-GRP", profile_id=profile)
    key = f"movie-{_key(home, 'movie', film.title_id).tmdb_id}"
    home.indexer(post(WEB))

    (listed,) = _copies(_look(admin, key)).values()
    chosen = _take(admin, key, listed["id"]).json()["chosen"]

    assert (listed["takes"], listed["replaces"]) == ([], True)
    assert (chosen["takes"], chosen["replaces"]) == ([], True)


@pytest.mark.parametrize("waits", [False, True], ids=["downloading", "waiting for room"])
def test_a_stop_of_a_copy_chosen_by_hand_is_one_line_in_activity(
    home, conn, engine, admin, monkeypatch, waits
):
    # The presses on a row hold the engine's getter by name.
    monkeypatch.setattr(jobs, "running_engine", engine)
    key = _film(home)
    home.indexer(post(WEB))
    if waits:
        monkeypatch.setattr(unwritten, "free_on", lambda _folder: 0)
        monkeypatch.setattr(allowance, "room_after_removals", lambda *_a: lambda _slots: 10**15)
    (copy,) = _copies(_look(admin, key)).values()
    took = _take(admin, key, copy["id"])
    assert took.json()["chosen"]["waits_for_room"] is waits

    stopped = admin.post(f"/api/downloads/{key}/stop", json={})

    assert stopped.status_code == 200, stopped.text
    days = activity.days(conn, viewer_for(conn, "alex"), datetime.now(UTC), UTC)
    assert sorted(line.before for day in days for line in day.lines) == [
        "You cancelled",
        "You chose a copy of",
    ]
