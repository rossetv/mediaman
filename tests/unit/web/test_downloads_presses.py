"""The presses on a row of Downloads: each acts on the row as it is now, once, and only for
whoever may."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import coming_up, requested, strip, titles
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.downloads.titles import forget_built, reset
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import (
    NO_ROOM,
    AddOutcome,
    EngineError,
    EpisodeRef,
    QueueStatus,
    Release,
    TitleKey,
    TitleStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import asked
from mediaman.web.routes import downloads_act
from mediaman.web.routes.download import submit
from mediaman.web.routes.download._tokens import reset_used_tokens
from mediaman.web.routes.search import download as search_download
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_download_notification
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.node_batch import run_node

LIST_PAGE = Path(__file__).parent / "js" / "downloads_list_harness.js"

FILM, SHOW = TitleKey("movie", 501), TitleKey("tv", 601)


@pytest.fixture
def fake(monkeypatch):
    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        coming_up.forget()
        clear_library_index()
        forget_built()
        reset()
        reset_used_tokens()
        media_requests._reset_download_dedup_for_tests()
        submit._DOWNLOAD_LIMITER_POST.reset()
        downloads_act._done.clear()
        for limiter in (downloads_act._ITEM_ACTION_LIMITER, downloads_act._FORGET_LIMITER):
            limiter.reset()

    clear()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    engine = FakeEngine(now=now_utc() - timedelta(hours=1))
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    aired = date(2025, 1, 1)
    engine.know_show(
        SHOW.tmdb_id, "Salt Road", tvdb_id=901, seasons={1: [aired] * 2, 2: [aired] * 2}
    )
    monkeypatch.setattr(current, "_published", [engine])
    yield engine
    clear()


@pytest.fixture
def client(app_factory, conn):
    # Not create_user: hashing a password takes a second.
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, role, email, created_at)"
        " VALUES (?, 'x', ?, ?, '2026-01-01')",
        [
            (n, r, f"{n}@example.com")
            for n, r in (("alex", "admin"), ("sam", "viewer"), ("maya", "viewer"))
        ],
    )
    conn.commit()
    app = app_factory(downloads_act.router, conn=conn)

    def signed_in(name: str) -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return signed_in


@pytest.fixture
def admin(client):
    return client("alex")


def _release(key: TitleKey, guid: str, *episodes: EpisodeRef, size: int = 4096) -> Release:
    return Release(key, guid, 1, "Indexer A", guid, "WEBDL-1080p", size, 1, episodes=episodes)


def _downloading(engine: FakeEngine, release: Release) -> str:
    engine.offer(release)
    return engine.grab(release)


def _press(client: TestClient, key: str, press: str, **body: object):
    return client.post(f"/api/downloads/{key}/{press}", json=body)


def _keys(reply) -> list[str]:
    assert reply.status_code == 200, reply.text
    return [item["key"] for item in reply.json()["items"]]


def _refused(reply) -> tuple[int, str]:
    return reply.status_code, reply.json()["error"]


def _queued(engine: FakeEngine) -> list[tuple[str, QueueStatus]]:
    return [(q.release_name, q.status) for q in engine.queue()]


def _seasons_still_to_come(engine: FakeEngine) -> set[int]:
    return {e.season for q in engine.queue() for e in q.episodes}


# --- Stop -----------------------------------------------------------------------------------


def test_stop_stops_wanting_a_film_and_a_second_press_is_done_already(fake, admin):
    fake.add_title(FILM)

    assert "movie-501" not in _keys(_press(admin, "movie-501", "stop"))

    assert fake.states([FILM])[FILM].status is TitleStatus.NOT_WANTED
    assert _press(admin, "movie-501", "stop").status_code == 200


def test_stop_of_one_season_leaves_the_others_wanted(fake, admin):
    fake.add_title(SHOW)

    _keys(_press(admin, "tv-601", "stop", seasons=[1]))

    assert _seasons_still_to_come(fake) == {2}


def test_stop_of_a_season_the_row_does_not_list_does_nothing(fake, admin):
    fake.add_title(SHOW)

    assert _refused(_press(admin, "tv-601", "stop", seasons=[7])) == (409, "changed")
    assert _seasons_still_to_come(fake) == {1, 2}


def test_stop_of_a_show_with_nothing_here_stops_following_it(fake, admin):
    fake.add_title(SHOW)

    _keys(_press(admin, "tv-601", "stop", seasons=[1, 2]))
    fake.add_episodes(SHOW.tmdb_id, 3, [date(2025, 2, 1)])

    assert fake.queue() == ()


def test_stop_of_a_show_partly_here_keeps_later_episodes_coming(fake, admin):
    fake.add_title(SHOW)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))

    _keys(_press(admin, "tv-601", "stop", seasons=[1, 2]))
    assert fake.queue() == ()
    fake.add_episodes(SHOW.tmdb_id, 3, [date(2025, 2, 1)])

    assert _seasons_still_to_come(fake) == {3}


def test_stop_of_a_show_that_names_no_season_is_refused(fake, admin):
    fake.add_title(SHOW)

    assert _refused(_press(admin, "tv-601", "stop")) == (409, "changed")
    assert _seasons_still_to_come(fake) == {1, 2}


def test_stop_reaches_what_the_download_program_still_unpacks(fake, admin):
    fake.add_title(FILM)
    fake.unpacking(_downloading(fake, _release(FILM, "one")))

    assert "movie-501" not in _keys(_press(admin, "movie-501", "stop"))

    assert fake.queue() == ()


def _cancel_and_undo(conn, page: TestClient, name: str, key: str) -> dict:
    """*name* presses Stop or Take back on the row *key* of the panel and then Undo: each request
    is made by the page's own script and answered by the app's own route. Returns what the press
    answered."""

    def script(answer: dict) -> list:
        ran = run_node(LIST_PAGE, "undo", json.dumps(row), json.dumps(answer))
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout)

    titles.forget_built()
    seen = titles.glance(conn, "0" * 64, name, admin=name == "alex", panel=True)
    row = next(i for i in seen["rows"] if i["key"] == key)
    ((url, body), *_) = script({})
    reply = page.post(url, json=body)
    assert key not in _keys(reply)
    _, *again = script(reply.json())
    assert again
    for url, body in again:
        asked_again = page.post(url, json=body)
        assert asked_again.status_code == 200, asked_again.text
    return reply.json()


@pytest.fixture
def page(app_factory, conn, client):
    """The app with every route the panel's Cancel and Undo use."""
    app = app_factory(downloads_act.router, manage_api.router, search_download.router, conn=conn)

    def signed_in(name: str) -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return signed_in


@pytest.mark.parametrize(
    ("media", "episodes"),
    [(FILM, ()), (SHOW, (EpisodeRef(1, 1),)), (TitleKey("tv", 602), (EpisodeRef(0, 1),))],
    ids=["a film", "a show", "specials alone"],
)
def test_an_admins_undo_wants_again_what_the_cancel_stopped(fake, page, conn, media, episodes):
    fake.know_show(602, "Quiet Mill", tvdb_id=902, seasons={0: [date(2025, 1, 1)]})
    fake.add_title(media, frozenset(e.season for e in episodes) or None)
    _downloading(fake, _release(media, "one", *episodes))
    before = {(q.key, e.season) for q in fake.queue() for e in q.episodes or (EpisodeRef(0, 0),)}

    said = _cancel_and_undo(conn, page("alex"), "alex", f"{media.kind}-{media.tmdb_id}")

    assert (said["arrived"], said["all"]) == (0, False)
    after = {(q.key, e.season) for q in fake.queue() for e in q.episodes or (EpisodeRef(0, 0),)}
    assert after == before


@pytest.mark.parametrize(
    ("show", "seasons"), [(False, None), (True, [1]), (True, None)], ids=["film", "season", "show"]
)
def test_a_viewers_undo_asks_again_for_the_same(fake, page, conn, show, seasons):
    media = SHOW if show else FILM
    _add(conn, "sam", seasons=seasons, show=show)
    _downloading(fake, _release(media, "one", *([EpisodeRef(1, 1)] if show else [])))
    wanted = _seasons_wanted(fake) if show else None

    _cancel_and_undo(conn, page("sam"), "sam", f"{media.kind}-{media.tmdb_id}")

    assert media.tmdb_id in [r.tmdb_id for r in asked.requests_of(conn, "sam")]
    if show:
        assert _seasons_wanted(fake) == wanted
        assert requested.seasons_of(conn, "sam", SHOW.tmdb_id) == (seasons and frozenset(seasons))
    else:
        assert _wanted(fake)


def test_a_cancel_says_what_had_arrived_and_asks_again_for_the_rest_alone(fake, admin):
    _here(fake, 1)
    _downloading(fake, _release(SHOW, "two", EpisodeRef(1, 2)))

    # As the page still had it: the first was on its way.
    said = _press(admin, "tv-601", "stop", seasons=[1], episodes=[[1, 1], [1, 2]]).json()

    assert (said["arrived"], said["all"]) == (1, False)
    assert said["again"] == [{"season": 1, "episodes": [2]}]


@pytest.mark.parametrize("filed", [False, True], ids=["being put in its place", "in its place"])
def test_a_cancel_that_comes_too_late_says_it_is_all_here(fake, admin, filed):
    fake.advance(timedelta(hours=1))  # it lands now: Plex is yet to list it
    fake.add_title(FILM)
    ref = _downloading(fake, _release(FILM, "one"))
    (fake.finish if filed else fake.downloaded)(ref)

    said = _press(admin, "movie-501", "stop").json()

    assert (said["all"], said["again"]) == (True, [])
    assert fake.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED


def _here(fake: FakeEngine, *numbers: int) -> None:
    """Season 1 is followed, and the episodes *numbers* of it are in the library."""
    fake.add_title(SHOW, frozenset({1}))
    for n in numbers:
        fake.finish(_downloading(fake, _release(SHOW, f"first-{n}", EpisodeRef(1, n))))


@pytest.mark.parametrize("asked_for", [False, True], ids=["a better copy", "another copy"])
def test_stop_of_a_copy_of_what_a_show_has_drops_it_and_keeps_those_wanted(fake, admin, asked_for):
    _here(fake, 1, 2)
    release = _release(SHOW, "again", EpisodeRef(1, 1))
    fake.offer(release)
    if asked_for:
        fake.grab(release, replace_existing=True)
    else:  # nobody asked: the engine took it by itself
        fake._start(release, replace_existing=True)

    key = "tv-601" if asked_for else "tv-601:better"
    _keys(_press(admin, key, "stop", seasons=[1]))

    assert fake.queue() == ()
    assert [(e.has_file, e.wanted) for e in fake.episodes(SHOW, 1)] == [(True, True)] * 2
    assert fake.blocklist(SHOW) == ()


def test_stop_of_a_show_with_a_copy_on_its_way_stops_only_what_is_not_here(fake, admin):
    _here(fake, 1)
    release = _release(SHOW, "again", EpisodeRef(1, 1))
    fake.offer(release)
    fake.grab(release, replace_existing=True)

    _keys(_press(admin, "tv-601", "stop", seasons=[1]))

    assert fake.queue() == ()
    assert [(e.has_file, e.wanted) for e in fake.episodes(SHOW, 1)] == [
        (True, True),
        (False, False),
    ]


def test_stop_of_a_pack_that_also_brings_what_is_missing_refuses_no_release(fake, admin):
    _here(fake, 1)
    pack = _release(SHOW, "pack", EpisodeRef(1, 1), EpisodeRef(1, 2))
    fake.offer(pack)
    fake.grab(pack, replace_existing=True)

    _keys(_press(admin, "tv-601", "stop", seasons=[1]))

    assert fake.queue() == ()
    assert fake.blocklist(SHOW) == ()


def test_stop_of_another_copy_of_a_film_keeps_the_film_wanted(fake, admin):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "one")))
    release = _release(FILM, "two")
    fake.offer(release)
    fake.grab(release, replace_existing=True)

    _keys(_press(admin, "movie-501", "stop"))

    assert fake.queue() == ()
    assert _still_wanted(fake)
    assert fake.blocklist(FILM) == ()


def _still_wanted(engine: FakeEngine) -> bool:
    """Of a film in the library, which reads the same wanted or not."""
    return engine.add_title(FILM).outcome is AddOutcome.ALREADY_TRACKED


@pytest.mark.parametrize("media", [SHOW, FILM], ids=["show", "film"])
def test_the_tools_cancel_of_a_held_copy_keeps_what_is_here_wanted(fake, client, conn, media):
    if media.kind == "tv":
        _here(fake, 1)
        release = _release(SHOW, "again", EpisodeRef(1, 1))
    else:
        fake.add_title(FILM)
        fake.finish(_downloading(fake, _release(FILM, "one")))
        release = _release(FILM, "again")
    fake.offer(release)
    fake.hold(fake.grab(release, replace_existing=True), NO_ROOM)
    queued = jobs.queue(conn, "k" * 64, user="alex", role="admin")["items"]
    (job,) = [item for item in queued if item.get("no_room")]

    jobs.cancel(conn, "k" * 64, job["job_ref"], user="alex", role="admin", via="web")

    assert [q.ref for q in fake.queue() if q.status is not QueueStatus.SEARCHING] == []
    if media.kind == "tv":
        assert fake.episodes(SHOW, 1)[0].wanted
    else:
        assert _still_wanted(fake)


# --- Look now, another copy ----------------------------------------------------------------


def test_look_now_searches_once_however_often_it_is_pressed(fake, admin, monkeypatch):
    fake.add_title(FILM)
    fake.searched(FILM)
    searched = []

    def search_now(key: TitleKey) -> bool:
        searched.append(key)
        fake.searched(key, looking=True)  # as the engine tells it while its search runs
        return True

    monkeypatch.setattr(fake, "search_now", search_now)

    _keys(_press(admin, "movie-501", "look"))
    _keys(_press(admin, "movie-501", "look"))

    assert searched == [FILM]


def test_another_copy_takes_the_place_of_a_stuck_download_once(fake, admin):
    fake.add_title(FILM)
    fake.hold(_downloading(fake, _release(FILM, "one")), "the download is broken")
    fake.offer(_release(FILM, "two"))

    _keys(_press(admin, "movie-501", "another"))

    assert [name for name, _ in _queued(fake)] == ["two"]
    _keys(_press(admin, "movie-501", "another"))
    assert [name for name, _ in _queued(fake)] == ["two"]


@pytest.mark.parametrize("media", [SHOW, FILM], ids=["show", "film"])
def test_stop_ends_a_search_for_another_copy_and_leaves_no_row(fake, admin, conn, media):
    stamp = now_utc().isoformat()
    if media.kind == "tv":
        title = store.add_series(conn, tmdb_id=media.tmdb_id, title="Salt Road", now=stamp)
        episode = store.add_episode(conn, title, 1, 1)
        store.add_episode_file(conn, episode, "S01E01.mkv", stamp)
        held, unit = {"episode_ids": [episode]}, Unit("tv", title, 1)
    else:
        fake.add_title(media)
        fake.finish(_downloading(fake, _release(media, "there")))
        title = store.add_movie(conn, tmdb_id=media.tmdb_id, title="Ember Coast", now=stamp)
        store.add_movie_file(conn, title, "Ember Coast.mkv", stamp)
        held, unit = {"movie_id": title}, Unit("movie", title, None)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind=media.kind, title_id=title, release_title="one",
        origin="upgrade", now=stamp, **held,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    search_state.enqueue(conn, unit, "retry", stamp)
    key = f"{media.kind}-{media.tmdb_id}"

    reply = _press(admin, key, "stop")

    assert reply.status_code == 200, reply.text
    # A film that has just arrived keeps its row for that.
    assert not {item["state"] for item in reply.json()["items"]} & {"searching"}
    assert search_state.claim_next(conn, stamp) is None
    if media.kind == "movie":
        assert _still_wanted(fake)


# --- what any press refuses -----------------------------------------------------------------


def test_a_press_while_the_queue_cannot_be_read_says_so_and_not_that_it_is_gone(
    fake, admin, monkeypatch
):
    fake.add_title(FILM)

    def fail() -> None:
        raise EngineError("down")

    monkeypatch.setattr(fake, "queue", fail)

    assert _refused(_press(admin, "movie-501", "stop")) == (503, "unavailable")


def test_presses_sent_too_often_are_refused_with_how_long_to_wait(fake, admin):
    allowed = downloads_act._ITEM_ACTION_LIMITER._max_attempts
    assert {_press(admin, "movie-9", "look").status_code for _ in range(allowed)} == {404}

    reply = _press(admin, "movie-9", "look")

    assert _refused(reply) == (429, "too_many_requests") and reply.json()["retry_after"] > 0


@pytest.mark.parametrize("press", ["stop", "another", "look"])
def test_only_an_admin_may_press_what_acts_on_the_downloads(fake, client, press):
    fake.add_title(FILM)

    assert _press(client("sam"), "movie-501", press).status_code == 403
    assert fake.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED


# --- What a stopped download still has on the disks ------------------------------------------


@pytest.fixture
def others_file(fake, conn, tmp_path, monkeypatch) -> int:
    """The live engine, with the show's first season: the file of its first episode is another
    show's and is to be replaced, the second's is its own; the show's id."""
    stamp = now_utc().isoformat()
    show = store.add_series(conn, tmdb_id=SHOW.tmdb_id, title="Salt Road", now=stamp)
    root = store.add_root_folder(conn, "tv", str(tmp_path), stamp)
    store.set_title_path(conn, "series", show, root, "Salt Road")
    for number in (1, 2):
        episode = store.add_episode(
            conn, show, 1, number, monitored=1, air_date_utc="2025-01-01T00:00:00+00:00"
        )
        store.add_episode_file(conn, episode, f"e{number}.mkv", stamp, quality_name="Remux-2160p")
    conn.execute("UPDATE engine_episode_files SET other_show_state = 'asked' WHERE id = 1")
    conn.commit()
    runner = SimpleNamespace(
        problems=list,
        press=lambda *a, **k: 1,
        retry_later=lambda *a, **k: None,
        waited_for=frozenset,
    )
    parts = RuntimeParts(
        mode="on", connect=lambda: downloads_act.get_db(), runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    return show


def test_a_press_the_engine_refused_says_so_past_a_proxy_and_the_log_says_why(
    fake, admin, monkeypatch, caplog
):
    fake.add_title(FILM)
    fake.hold(_downloading(fake, _release(FILM, "one")), "The download is password protected")

    def refuses(*_a, **_k):
        raise EngineError("the shelf is wet")

    monkeypatch.setattr(fake, "retry", refuses)

    reply = _press(admin, "movie-501", "another")

    # A proxy puts a page of its own in place of a 502 or a 504, and the reason is lost.
    assert _refused(reply) == (503, "failed")
    assert "the shelf is wet" in reply.json()["message"]
    [line] = [r.getMessage() for r in caplog.records if "press_failed" in r.getMessage()]
    assert "the shelf is wet" in line and "another" in line


def _grabbed(conn, show: int, number: int, origin: str) -> int:
    stamp = now_utc().isoformat()
    grab = state.begin_grab(
        conn, tracking_id=f"t{number}", kind="tv", title_id=show, release_title=f"Rel.{number}",
        origin=origin, now=stamp, episode_ids=[number], asked=1,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", stamp)
    conn.commit()
    return grab


def _wants(conn) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM engine_episodes WHERE monitored = 1")]


# --- Cancel request -------------------------------------------------------------------------


def _looked(conn, name: str) -> dict[str, dict]:
    titles.forget_built()
    seen = titles.glance(conn, "0" * 64, name, admin=name == "alex")
    return {row["key"]: row for row in seen["rows"]}


@pytest.mark.parametrize("found_nothing", [False, True], ids=["never searched", "found nothing"])
@pytest.mark.parametrize("name", ["alex", "sam"])
@pytest.mark.parametrize(
    ("show", "seasons"), [(False, None), (True, [1]), (True, None)], ids=["film", "season", "show"]
)
def test_stop_looking_ends_it_at_the_press_and_undo_looks_for_the_same_again(
    fake, page, conn, name, show, seasons, found_nothing
):
    media = SHOW if show else FILM
    key = f"{media.kind}-{media.tmdb_id}"
    _add(conn, name, seasons=seasons, show=show)
    if found_nothing:
        for season in [1, 2] if show else [None]:
            fake.searched(media, season)
    before = _looked(conn, name)[key]
    assert before["press"] == ("stop" if name == "alex" else "forget")
    wanted = _seasons_wanted(fake) if show else None

    said = _cancel_and_undo(conn, page(name), name, key)

    assert (said["arrived"], said["all"]) == (0, False)
    assert _looked(conn, name)[key]["seasons"] == before["seasons"]
    if show:
        assert _seasons_wanted(fake) == wanted


def test_a_member_stops_looking_for_their_own_alone(fake, page, conn):
    _add(conn, "sam")
    _add(conn, "maya")
    _add(conn, "maya", show=True)
    assert set(_looked(conn, "sam")) == {"movie-501"}

    _keys(_press(page("sam"), "movie-501", "forget"))

    assert _looked(conn, "sam") == {}
    assert set(_looked(conn, "maya")) == {"movie-501", "tv-601"}


def _get(page: TestClient, key: str) -> int:
    kind, tmdb_id = key.split("-")
    ask = {"media_type": kind, "tmdb_id": int(tmdb_id), "title": "Asked"}
    if kind == "tv":
        ask["search_seasons"] = [1]
    return page.post("/api/search/download", json=ask).status_code


@pytest.mark.parametrize(
    ("name", "key", "by"),
    [
        ("sam", "movie-501", "forget"), ("sam", "tv-601", "forget"),
        ("alex", "movie-501", "stop"), ("alex", "tv-601", "stop"),
        ("alex", "movie-501", "the title's page"),
    ],
)  # fmt: skip
def test_what_was_just_asked_for_and_cancelled_can_be_asked_for_again_at_once(
    fake, page, conn, name, key, by
):
    person = page(name)
    assert _get(person, key) == 200
    # Two quick presses of Get are one.
    assert _get(person, key) == 429

    if by == "the title's page":
        off = person.post(f"/api/watch/manage/tmdb-{key}/wanted", json={"wanted": False})
        assert off.status_code == 200, off.text
    else:
        _keys(_press(person, key, by, **({"seasons": [1]} if key == "tv-601" else {})))

    assert _get(person, key) == 200
    assert int(key.split("-")[1]) in [r.tmdb_id for r in asked.requests_of(conn, name)]


def _asked(conn, name: str, *, started: bool) -> None:
    requested.record(conn, name, "movie", FILM.tmdb_id, now_utc(), started=started)
    insert_download_notification(
        conn,
        title="Ember Coast",
        tmdb_id=FILM.tmdb_id,
        username=name,
        email=f"{name}@example.com",
        created_at=now_utc(),
    )


def _mails_owed(conn) -> list[str]:
    rows = conn.execute("SELECT email FROM download_notifications WHERE notified = 0 ORDER BY id")
    return [r[0] for r in rows]


def _wanted(engine: FakeEngine) -> bool:
    return engine.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED


def test_a_cancelled_request_stops_what_it_started_and_no_mail_follows(fake, client, conn):
    fake.add_title(FILM)
    _asked(conn, "sam", started=True)

    assert "movie-501" not in _keys(_press(client("sam"), "movie-501", "forget"))

    assert not _wanted(fake)
    assert _mails_owed(conn) == []
    assert asked.requests_of(conn, "sam") == []


def _add(conn, name: str, *, seasons: list[int] | None = None, show: bool = False) -> None:
    """*name* asks for the film, or the show's *seasons*, as the app does."""
    media_requests.add_title(
        conn, kind="tv" if show else "movie", tmdb_id=(SHOW if show else FILM).tmdb_id,
        seasons=SeasonPicks(search_seasons=seasons), user=name, via="web",
        title="Salt Road" if show else "Ember Coast", secret_key="k" * 64, limited=False,
    )  # fmt: skip


def _link(conn, secret_key: str, name: str, *, show: bool = False) -> str:
    """A download link of the film, or the whole show, as a mail to *name* carries it."""
    (uid,) = conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()
    return "/download/" + generate_download_token(
        user_id=uid, action="download", title="Salt Road" if show else "Ember Coast",
        media_type="tv" if show else "movie", tmdb_id=(SHOW if show else FILM).tmdb_id,
        recommendation_id=None, secret_key=secret_key,
    )  # fmt: skip


@pytest.mark.parametrize("by", ["the app", "an emailed link"])
def test_asking_again_after_cancelling_lists_it_again_and_owes_the_mail(
    fake, client, conn, app_factory, secret_key, by
):
    _add(conn, "sam")
    _add(conn, "maya")
    _keys(_press(client("sam"), "movie-501", "forget"))
    assert asked.requests_of(conn, "sam") == []

    if by == "the app":
        _add(conn, "sam")
    else:
        TestClient(app_factory(submit.router, conn=conn)).post(_link(conn, secret_key, "sam"))

    assert [r.tmdb_id for r in asked.requests_of(conn, "sam")] == [FILM.tmdb_id]
    assert _mails_owed(conn) == ["maya@example.com", "sam@example.com"]


def _ask_season_2(conn, by: str, name: str) -> None:
    if by == "the app":
        _add(conn, name, seasons=[2], show=True)
    else:
        media_requests.redownload(
            conn, media_requests.ItemRef(title="Salt Road", tvdb_id=901, season_number=2),
            user=name, role="admin", via="web", secret_key="k" * 64,
        )  # fmt: skip


def _seasons_wanted(engine: FakeEngine) -> set[int]:
    return {s.number for s in engine.states([SHOW])[SHOW].seasons if s.wanted}


@pytest.mark.parametrize("by", ["the app", "a re-download"])
def test_a_cancelled_season_of_a_followed_show_stops_and_the_household_s_goes_on(
    fake, client, conn, by
):
    fake.add_title(SHOW, frozenset({1}))
    _ask_season_2(conn, by, "alex")
    assert _seasons_wanted(fake) == {1, 2}

    _keys(_press(client("alex"), "tv-601", "forget"))

    assert _seasons_wanted(fake) == {1}
    assert _seasons_still_to_come(fake) == {1}


def test_a_request_cancelled_while_it_unpacks_ends_it_at_the_first_press(fake, client, conn):
    _add(conn, "sam")
    fake.unpacking(_downloading(fake, _release(FILM, "one")))
    titles.forget_built()
    (row,) = titles.glance(conn, "0" * 64, "sam", admin=False)["rows"]
    assert row["press"] == "forget"

    first = _press(client("sam"), "movie-501", "forget")
    second = _press(client("sam"), "movie-501", "forget")

    for reply in (first, second):
        assert "movie-501" not in _keys(reply)
        assert (reply.json()["arrived"], reply.json()["all"]) == (0, False)
    assert fake.queue() == () and not _wanted(fake)
    assert _mails_owed(conn) == []


@pytest.mark.parametrize("filed", [False, True], ids=["being put in its place", "in its place"])
def test_a_request_cancelled_too_late_ends_and_the_film_stays(fake, client, conn, filed):
    fake.advance(timedelta(hours=1))  # it lands now: Plex is yet to list it
    _add(conn, "sam")
    ref = _downloading(fake, _release(FILM, "one"))
    (fake.finish if filed else fake.downloaded)(ref)

    for _ in range(2):
        reply = _press(client("sam"), "movie-501", "forget")
        _keys(reply)
        assert (reply.json()["all"], reply.json()["again"]) == (True, [])

    assert asked.requests_of(conn, "sam") == [] and _mails_owed(conn) == []
    assert _wanted(fake)


def test_a_request_cancelled_while_it_unpacks_leaves_it_to_the_other_who_waits(fake, client, conn):
    _add(conn, "sam")
    _add(conn, "maya")
    fake.unpacking(_downloading(fake, _release(FILM, "one")))

    assert "movie-501" not in _keys(_press(client("sam"), "movie-501", "forget"))

    assert [q.key for q in fake.queue()] == [FILM] and _wanted(fake)
    assert _mails_owed(conn) == ["maya@example.com"]


def test_a_season_s_request_cancelled_as_part_is_filed_says_what_arrived(fake, client, conn):
    _add(conn, "sam", seasons=[1], show=True)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))
    fake.unpacking(_downloading(fake, _release(SHOW, "two", EpisodeRef(1, 2))))

    reply = _press(client("sam"), "tv-601", "forget", episodes=[[1, 1], [1, 2]])

    _keys(reply)
    said = reply.json()
    assert (said["arrived"], said["all"]) == (1, False)
    assert said["again"] == [{"search_seasons": [1]}]
    assert fake.queue() == ()


def test_a_request_cancelled_as_a_copy_comes_counts_no_file_that_was_here_as_arrived(
    fake, client, conn
):
    _add(conn, "sam", seasons=[1], show=True)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))
    copy = _release(SHOW, "again", EpisodeRef(1, 1))
    fake.offer(copy)
    fake.grab(copy, replace_existing=True)

    reply = _press(client("sam"), "tv-601", "forget", episodes=[[1, 1]])

    _keys(reply)
    assert (reply.json()["arrived"], reply.json()["all"]) == (0, False)


def test_an_admin_s_want_of_one_season_takes_over_that_season_alone(
    fake, client, conn, app_factory
):
    _add(conn, "sam", show=True)
    _want(app_factory, conn, "show", season=1)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _seasons_wanted(fake) == {1}


def test_a_cancelled_title_leaves_the_remembered_home_row_at_once(fake, client, conn):
    _add(conn, "sam")
    reader = client("sam")
    asked.remember_shown(conn, "sam", [], {}, ["movie-501", "movie-7"])

    _keys(_press(reader, "movie-501", "forget"))

    assert asked.row_keys("sam") == ("movie-7",)


def test_a_season_two_people_asked_for_stops_only_when_both_have_cancelled(fake, client, conn):
    fake.add_title(SHOW, frozenset({1}))
    _add(conn, "sam", seasons=[2], show=True)
    _add(conn, "maya", seasons=[2], show=True)

    _keys(_press(client("sam"), "tv-601", "forget"))
    assert _seasons_wanted(fake) == {1, 2}

    _keys(_press(client("maya"), "tv-601", "forget"))
    assert _seasons_wanted(fake) == {1}


def test_asking_for_a_season_the_household_follows_and_cancelling_leaves_it(fake, client, conn):
    fake.add_title(SHOW, frozenset({1}))
    _add(conn, "sam", seasons=[1], show=True)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _seasons_wanted(fake) == {1}


@pytest.mark.parametrize(("admin_wants", "left"), [(2, {1, 2}), (1, {1})])
def test_a_season_an_admin_wants_is_not_stopped_by_a_cancelled_ask(
    fake, client, conn, app_factory, admin_wants, left
):
    fake.add_title(SHOW, frozenset({1}))
    _add(conn, "sam", seasons=[2], show=True)
    _want(app_factory, conn, "show", season=admin_wants)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _seasons_wanted(fake) == left


def test_a_film_an_admin_wants_is_not_stopped_by_a_cancelled_ask(fake, client, conn, app_factory):
    _add(conn, "sam")
    _want(app_factory, conn, "movie")

    _keys(_press(client("sam"), "movie-501", "forget"))

    assert _wanted(fake)


def _want(app_factory, conn, kind: str, *, season: int | None = None) -> None:
    """The admin alex presses Want on the title page."""
    page = TestClient(app_factory(manage_api.router, conn=conn))
    page.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "alex"))
    ref = f"tmdb-{'tv' if kind == 'show' else 'movie'}-{(SHOW if kind == 'show' else FILM).tmdb_id}"
    reply = page.post(f"/api/watch/manage/{ref}/wanted", json={"wanted": True, "season": season})
    assert reply.status_code == 200, reply.text


@pytest.mark.parametrize("seasons", [[1], None], ids=["a season", "the whole show"])
def test_a_cancel_never_drops_a_copy_taking_the_place_of_what_is_here(fake, client, conn, seasons):
    _add(conn, "sam", seasons=seasons, show=True)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))
    release = _release(SHOW, "again", EpisodeRef(1, 1))
    fake.offer(release)
    fake.grab(release, replace_existing=True)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert [q.release_name for q in fake.queue() if q.release_name] == ["again"]
    assert [e.wanted for e in fake.episodes(SHOW, 1)] == [True, False]


def test_the_title_goes_on_while_another_asked_and_stops_when_they_cancel_too(fake, client, conn):
    fake.add_title(FILM)
    _asked(conn, "sam", started=True)
    _asked(conn, "maya", started=False)

    _keys(_press(client("sam"), "movie-501", "forget"))
    assert _wanted(fake) and _mails_owed(conn) == ["maya@example.com"]

    _keys(_press(client("maya"), "movie-501", "forget"))
    assert not _wanted(fake)


def test_a_mail_still_owed_to_a_stranger_keeps_the_title_going(fake, client, conn):
    fake.add_title(FILM)
    _asked(conn, "sam", started=True)
    insert_download_notification(
        conn,
        title="Ember Coast",
        tmdb_id=FILM.tmdb_id,
        email="stranger@example.com",
        created_at=now_utc(),
    )

    _keys(_press(client("sam"), "movie-501", "forget"))

    assert _wanted(fake)
    assert _mails_owed(conn) == ["stranger@example.com"]


@pytest.mark.parametrize("by", ["the app", "an emailed link"])
@pytest.mark.parametrize("before", [{1}, set()], ids=["one wanted before", "all of it stopped"])
def test_a_cancelled_ask_for_all_of_a_tracked_show_stops_the_seasons_it_added(
    fake, client, conn, app_factory, secret_key, by, before
):
    fake.add_title(SHOW, frozenset({1}))
    if not before:
        fake.set_wanted(SHOW, False)
    if by == "the app":
        _add(conn, "sam", show=True)
    else:
        link = _link(conn, secret_key, "sam", show=True)
        TestClient(app_factory(submit.router, conn=conn)).post(link)
    assert _seasons_wanted(fake) == {1, 2}

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _still_looked_for(fake) == before


def test_a_cancelled_request_stops_what_is_to_replace_another_shows_file_but_no_copy(
    others_file, client, conn
):
    right = _grabbed(conn, others_file, 1, "backlog")
    copy = _grabbed(conn, others_file, 2, "upgrade")
    requested.record(
        conn, "sam", "tv", SHOW.tmdb_id, now_utc(),
        started=True, seasons=frozenset({1}), asked_for=frozenset({1}),
    )  # fmt: skip

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert state.get_grab(conn, right)["state"] == "cancelled"
    assert state.get_grab(conn, copy)["state"] == "downloading"


def test_a_title_no_request_started_is_never_stopped(fake, client, conn):
    fake.add_title(SHOW)
    requested.record(conn, "sam", "tv", SHOW.tmdb_id, now_utc())

    assert "tv-601" not in _keys(_press(client("sam"), "tv-601", "forget"))

    assert _seasons_still_to_come(fake) == {1, 2}


def test_cancelling_another_s_request_answers_as_a_title_that_is_not_there(fake, client, conn):
    fake.add_title(FILM)
    _asked(conn, "maya", started=True)
    sam = client("sam")

    theirs = _press(sam, "movie-501", "forget")
    made_up = _press(sam, "movie-999", "forget")

    assert (theirs.status_code, theirs.json()) == (made_up.status_code, made_up.json())
    assert theirs.status_code == 404 and _wanted(fake)
    assert _mails_owed(conn) == ["maya@example.com"]


# --- the last to want a whole show ----------------------------------------------------------

# Season 3 is one the metadata source adds after the cancel.
NEXT_SEASON = [date(2025, 2, 1)]


def _part_arrives(fake: FakeEngine, *numbers: int) -> None:
    """These episodes of season 1 arrive; one of season 2 is still to air."""
    fake.add_episodes(SHOW.tmdb_id, 2, [date.today() + timedelta(days=3)])
    for number in numbers:
        fake.finish(_downloading(fake, _release(SHOW, f"e{number}", EpisodeRef(1, number))))


def _still_looked_for(fake: FakeEngine) -> set[int]:
    """The seasons with an episode, aired or not, that is wanted and not here."""
    return {e.episode.season for e in fake.episodes(SHOW) if e.wanted and not e.has_file}


def _followed(fake: FakeEngine) -> bool:
    fake.add_episodes(SHOW.tmdb_id, 3, NEXT_SEASON)
    return 3 in _still_looked_for(fake)


@pytest.mark.parametrize("arrived", [(1, 2), (1, 2, 3)], ids=["part here", "only unaired left"])
def test_the_last_to_cancel_a_whole_show_ends_its_following(fake, client, conn, arrived):
    if 3 in arrived:
        fake.add_episodes(SHOW.tmdb_id, 1, [date(2025, 1, 1)])
    _add(conn, "sam", show=True)
    _part_arrives(fake, *arrived)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert len(fake.files_of(SHOW)) == len(arrived)
    assert not _followed(fake) and _still_looked_for(fake) == set()


@pytest.mark.parametrize("by", ["the app", "an emailed link"])
@pytest.mark.parametrize("wanted", [{1}, {1, 2}], ids=["some of it wanted", "all of it wanted"])
@pytest.mark.parametrize("followed", [False, True])
def test_a_cancelled_ask_for_all_of_a_tracked_show_ends_the_following_it_began_alone(
    fake, client, conn, app_factory, secret_key, by, wanted, followed
):
    fake.add_title(SHOW, frozenset(wanted), follow=followed)
    if by == "the app":
        _add(conn, "sam", show=True)
    else:
        link = _link(conn, secret_key, "sam", show=True)
        TestClient(app_factory(submit.router, conn=conn)).post(link)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _still_looked_for(fake) == wanted
    assert _followed(fake) is followed


@pytest.mark.parametrize("ask_held", [True, False], ids=["the app", "a recommendation"])
def test_an_ask_for_a_show_that_is_all_here_begins_no_following(fake, client, conn, ask_held):
    fake.add_title(SHOW, frozenset({1, 2}))
    for season in (1, 2):
        both = EpisodeRef(season, 1), EpisodeRef(season, 2)
        fake.finish(_downloading(fake, _release(SHOW, f"s{season}", *both)))

    said = media_requests.add_title(
        conn, kind="tv", tmdb_id=SHOW.tmdb_id, seasons=None, user="sam", via="web",
        title="Salt Road", secret_key="k" * 64, limited=False, ask_held=ask_held,
    )  # fmt: skip

    assert said.outcome == "already_there" and not said.ok
    assert not _followed(fake)
    # Nothing is left that a press could not end.
    _press(client("sam"), "tv-601", "forget")
    assert _still_looked_for(fake) == set()


@pytest.mark.parametrize("by", ["whole show", "season", "whole show link"])
def test_a_viewer_who_asks_for_what_an_admin_switched_off_has_nothing_replaced(
    others_file, client, conn, app_factory, secret_key, by
):
    client("sam")
    conn.execute("UPDATE engine_episode_files SET other_show_state = NULL")
    store.add_episode(conn, others_file, 1, 3, air_date_utc="2025-01-01T00:00:00+00:00")
    conn.commit()
    current.engine().set_wanted(SHOW, False)

    if "link" in by:
        link = _link(conn, secret_key, "sam", show=True)
        reply = TestClient(app_factory(submit.router, conn=conn)).post(link)
        assert reply.json()["ok"], reply.text
    else:
        _add(conn, "sam", show=True, seasons=[1] if by == "season" else None)

    assert _wants(conn) == [1, 2, 3]
    stops = conn.execute("SELECT upgrades_stopped FROM engine_episode_files").fetchall()
    assert [s[0] for s in stops] == [1, 1]


def test_a_following_begun_for_two_who_asked_for_the_whole_show_ends_with_the_last(
    fake, client, conn
):
    fake.add_title(SHOW, frozenset({1}))
    _add(conn, "sam", show=True)
    _add(conn, "maya", show=True)

    _keys(_press(client("sam"), "tv-601", "forget"))
    assert _followed(fake) and _still_looked_for(fake) == {1, 2, 3}

    _keys(_press(client("maya"), "tv-601", "forget"))
    fake.add_episodes(SHOW.tmdb_id, 4, NEXT_SEASON)
    assert _still_looked_for(fake) == {1}


@pytest.mark.parametrize("noted", [True, False], ids=["an ask", "an ask from before"])
def test_a_whole_show_goes_on_until_the_last_who_asked_for_all_of_it_cancels(
    fake, client, conn, noted
):
    _add(conn, "sam", show=True)
    _add(conn, "maya", show=True)
    if not noted:
        conn.execute("UPDATE user_download_requests SET asked_seasons = NULL")
    _part_arrives(fake, 1)

    _keys(_press(client("sam"), "tv-601", "forget"))
    assert _still_looked_for(fake) == {1, 2}

    _keys(_press(client("maya"), "tv-601", "forget"))
    assert not _followed(fake) and _still_looked_for(fake) == set()


def test_a_season_another_asked_for_stays_when_the_whole_show_is_cancelled(fake, client, conn):
    _add(conn, "sam", show=True)
    _add(conn, "maya", seasons=[2], show=True)
    _part_arrives(fake, 1)

    _keys(_press(client("sam"), "tv-601", "forget"))
    assert _still_looked_for(fake) == {2}

    _keys(_press(client("maya"), "tv-601", "forget"))
    assert not _followed(fake) and _still_looked_for(fake) == set()


def test_a_season_a_stranger_is_still_owed_a_mail_of_stays(fake, client, conn):
    _add(conn, "sam", show=True)
    insert_download_notification(
        conn, title="Salt Road", media_type="tv", tmdb_id=SHOW.tmdb_id, season_number=2,
        email="stranger@example.com", created_at=now_utc(),
    )  # fmt: skip

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _still_looked_for(fake) == {2} and not _followed(fake)


def test_a_season_an_admin_wants_stays_while_the_rest_of_the_show_ends(
    fake, client, conn, app_factory
):
    _add(conn, "sam", show=True)
    _want(app_factory, conn, "show", season=2)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _still_looked_for(fake) == {2}
    assert not _followed(fake)


@pytest.mark.parametrize("how", ["asked for it", "pressed Want"])
def test_an_admin_s_want_of_one_season_leaves_their_want_of_the_whole_show(
    fake, client, conn, app_factory, how
):
    _add(conn, "sam", show=True)
    if how == "asked for it":
        _add(conn, "alex", show=True)
    else:
        _want(app_factory, conn, "show")
    _want(app_factory, conn, "show", season=1)

    _keys(_press(client("sam"), "tv-601", "forget"))

    assert _still_looked_for(fake) == {1, 2}
    assert _followed(fake)


@pytest.mark.parametrize("meanwhile", ["another cancelled", "an admin wanted a season"])
def test_a_season_announced_before_the_last_cancel_ends_with_the_rest(
    fake, client, conn, app_factory, meanwhile
):
    _add(conn, "sam", show=True)
    _add(conn, "maya", show=True)
    if meanwhile == "another cancelled":
        _keys(_press(client("sam"), "tv-601", "forget"))
        last, left = "maya", set()
    else:
        _want(app_factory, conn, "show", season=2)
        _keys(_press(client("sam"), "tv-601", "forget"))
        last, left = "maya", {2}
    fake.add_episodes(SHOW.tmdb_id, 3, NEXT_SEASON)
    _part_arrives(fake, 1)

    _keys(_press(client(last), "tv-601", "forget"))

    assert _still_looked_for(fake) == left


# --- which ask started a title --------------------------------------------------------------


def _started(conn) -> list[int]:
    return [r[0] for r in conn.execute("SELECT started FROM user_download_requests")]


@pytest.mark.parametrize(("there", "started"), [(False, 1), (True, 0)])
def test_an_ask_is_noted_as_having_started_a_title_only_where_it_did(
    fake, client, conn, there, started
):
    if there:
        fake.add_title(FILM)

    media_requests.add_title(
        conn, kind="movie", tmdb_id=FILM.tmdb_id, seasons=None, user="sam", via="web",
        title="Ember Coast", secret_key="k" * 64, limited=False,
    )  # fmt: skip

    assert _started(conn) == [started]


@pytest.mark.parametrize(("there", "started"), [(False, 1), (True, 0)])
def test_an_emailed_link_is_noted_the_same_way(
    fake, client, conn, app_factory, secret_key, there, started
):
    if there:
        fake.add_title(FILM)
    token = generate_download_token(
        email="sam@example.com", action="download", title="Ember Coast", media_type="movie",
        tmdb_id=FILM.tmdb_id, recommendation_id=None, secret_key=secret_key,
    )  # fmt: skip

    TestClient(app_factory(submit.router, conn=conn)).post(f"/download/{token}")

    assert _started(conn) == [started]


@pytest.mark.parametrize("by", ["the app", "an emailed link"])
def test_a_new_ask_is_on_the_list_at_once(
    fake, client, conn, app_factory, secret_key, by, monkeypatch
):
    monkeypatch.setattr(titles, "HOLD_S", 60.0)

    def listed() -> list[str]:
        answer = titles.answer(conn, secret_key, "alex", admin=True)
        return [item["key"] for item in answer["items"]]

    assert listed() == []

    if by == "the app":
        media_requests.add_title(
            conn, kind="movie", tmdb_id=FILM.tmdb_id, seasons=None, user="sam", via="web",
            title="Ember Coast", secret_key=secret_key, limited=False,
        )  # fmt: skip
    else:
        token = generate_download_token(
            email="sam@example.com", action="download", title="Ember Coast", media_type="movie",
            tmdb_id=FILM.tmdb_id, recommendation_id=None, secret_key=secret_key,
        )  # fmt: skip
        TestClient(app_factory(submit.router, conn=conn)).post(f"/download/{token}")

    assert listed() == ["movie-501"]


def test_a_finished_request_is_kept_a_day_so_what_is_ready_is_still_the_asker_s(client, conn):
    at = now_utc()
    requested.record(conn, "sam", "movie", FILM.tmdb_id, at - timedelta(hours=1))
    requested.settle(conn, [], at)

    requested.settle(conn, [], at + timedelta(hours=23))
    assert len(_started(conn)) == 1
    requested.settle(conn, [], at + timedelta(hours=25))
    assert _started(conn) == []
