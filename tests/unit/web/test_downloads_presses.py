"""The presses on a row of Downloads: each acts on the row as it is now, once, and only for
whoever may."""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import replace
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
    AlreadyImporting,
    EngineError,
    EpisodeRef,
    QueueStatus,
    Release,
    TitleKey,
    TitleStatus,
    UnknownDownload,
)
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.importing.run import not_placed_reason
from mediaman.domain.engine.library import store
from mediaman.domain.engine.library.namesakes import files_of_others
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.eviction import removed
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import asked
from mediaman.web.routes import downloads_act
from mediaman.web.routes.download import reset_used_tokens, submit
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_download_notification, insert_settings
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


def test_stop_is_refused_while_all_of_it_is_being_imported(fake, admin):
    fake.add_title(FILM)
    fake.downloaded(_downloading(fake, _release(FILM, "one")))

    assert _refused(_press(admin, "movie-501", "stop")) == (409, "importing")
    assert fake.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED


def test_stop_of_a_show_that_names_no_season_is_refused(fake, admin):
    fake.add_title(SHOW)

    assert _refused(_press(admin, "tv-601", "stop")) == (409, "changed")
    assert _seasons_still_to_come(fake) == {1, 2}


def test_stop_reaches_what_the_download_program_still_unpacks(fake, admin):
    fake.add_title(FILM)
    fake.unpacking(_downloading(fake, _release(FILM, "one")))

    assert "movie-501" not in _keys(_press(admin, "movie-501", "stop"))

    assert fake.queue() == ()


def _page_stop(conn, key: str, *keep: int) -> dict:
    """The body the panel's Stop sends for the row *key* as the list tells it, made by the page's
    own script; with *keep*, those seasons alone are left ticked in its dialog."""
    listed = titles.answer(conn, "0" * 64, "alex", admin=True)["items"]
    item = next(i for i in listed if i["key"] == key)
    result = run_node(LIST_PAGE, "stopBody", json.dumps(item), json.dumps(keep))
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("followed", "keep", "left"),
    [
        (frozenset({1}), (), set()),
        (frozenset({1, 2}), (), set()),
        (frozenset({1, 2}), (2,), {1}),
    ],
    ids=["one season", "both of two", "one of two"],
)
def test_the_page_s_stop_of_a_show_is_taken_by_the_route(fake, admin, conn, followed, keep, left):
    fake.add_title(SHOW, followed)

    _keys(_press(admin, "tv-601", "stop", **_page_stop(conn, "tv-601", *keep)))

    assert _seasons_still_to_come(fake) == left


def test_the_page_s_stop_of_specials_alone_is_taken_by_the_route(fake, admin, conn):
    fake.know_show(602, "Quiet Mill", tvdb_id=902, seasons={0: [date(2025, 1, 1)]})
    fake.add_title(TitleKey("tv", 602), frozenset({0}))

    _keys(_press(admin, "tv-602", "stop", **_page_stop(conn, "tv-602")))

    assert fake.queue() == ()


def test_the_page_s_stop_of_a_film_is_taken_by_the_route(fake, admin, conn):
    fake.add_title(FILM)

    _keys(_press(admin, "movie-501", "stop", **_page_stop(conn, "movie-501")))

    assert fake.states([FILM])[FILM].status is TitleStatus.NOT_WANTED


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
    assert [b.release_name for b in fake.blocklist(SHOW)] == ["again"]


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


def test_a_copy_of_a_film_stopped_is_offered_again_once_the_film_is_wanted_again(
    fake, admin, conn, app_factory
):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "one")))
    release = _release(FILM, "two")
    fake.offer(release)
    fake.grab(release, replace_existing=True)
    _keys(_press(admin, "movie-501", "stop"))
    assert [b.release_name for b in fake.blocklist(FILM)] == ["two"]

    _want(app_factory, conn, "movie")

    assert fake.blocklist(FILM) == ()


def test_stop_of_another_copy_of_a_film_keeps_the_film_wanted(fake, admin):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "one")))
    release = _release(FILM, "two")
    fake.offer(release)
    fake.grab(release, replace_existing=True)

    _keys(_press(admin, "movie-501", "stop"))

    assert fake.queue() == ()
    assert _still_wanted(fake)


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


# --- Resume, Look now, another copy, Remove ------------------------------------------------


def test_resume_goes_on_with_a_paused_download_once(fake, admin):
    fake.add_title(FILM)
    fake.pause(_downloading(fake, _release(FILM, "one")))

    _keys(_press(admin, "movie-501", "resume"))

    assert _queued(fake)[0][1] is not QueueStatus.PAUSED
    _keys(_press(admin, "movie-501", "resume"))


def test_resume_is_refused_while_the_whole_download_program_is_paused(fake, admin):
    fake.add_title(FILM)
    fake.pause(_downloading(fake, _release(FILM, "one")))
    fake.pause_client()

    assert _refused(_press(admin, "movie-501", "resume")) == (409, "client_paused")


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


@pytest.mark.parametrize(("size", "left"), [(9000, "held"), (2000, "small")])
def test_a_smaller_copy_drops_the_held_one_only_when_there_is_one(fake, admin, size, left):
    fake.add_title(FILM)
    fake.hold(_downloading(fake, _release(FILM, "held")), NO_ROOM)
    fake.offer(_release(FILM, "small" if left == "small" else "bigger", size=size))

    reply = _press(admin, "movie-501", "another", smaller=True)

    assert [name for name, _ in _queued(fake)] == [left]
    if left == "held":
        assert _refused(reply) == (409, "none_smaller")


def test_a_smaller_copy_is_not_looked_for_in_place_of_one_a_person_chose(fake, admin):
    chosen, other = EpisodeRef(1, 1), EpisodeRef(1, 2)
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_downloading(fake, _release(SHOW, "there", chosen)))
    fake.hold(_downloading(fake, _release(SHOW, "held", other)), NO_ROOM)
    fake.make_room(100)
    fake.offer(_release(SHOW, "chosen", chosen))
    fake.grab(_release(SHOW, "chosen", chosen), replace_existing=True, picked=True, waits=True)
    fake.offer(_release(SHOW, "small", other, size=50))
    fake.offer(_release(SHOW, "small too", chosen, size=50))

    assert _press(admin, "tv-601", "another", smaller=True).status_code == 200

    assert {name for name, _ in _queued(fake)} == {"chosen", "small"}


def test_one_row_tells_of_all_the_folders_of_past_downloads_and_clears_them(fake, admin, conn):
    names = [f"Old.Show.S0{n}" for n in range(1, 8)]
    fake.leave_folders(*names, size=700, stays={names[0]: "it is lent", names[1]: "it is lent"})
    key = "past:past-7"

    row = next(
        i for i in titles.answer(conn, "x" * 32, "alex", admin=True)["items"] if i["key"] == key
    )
    assert (row["title"], row["folders"], row["holds"]) == ("7 old downloads", 7, names[:5])
    assert row["stays"] == [{"why": "it is lent", "names": names[:2], "count": 2}]
    assert (row["group"], row["can"], row["size"]["total"]) == ("back", ["remove"], 700)

    reply = _press(admin, "past:past-6", "remove")
    assert _refused(reply) == (409, "changed") and "changed since you looked" in reply.text
    assert fake.past_folders() is not None
    assert key not in _keys(_press(admin, key, "remove"))
    assert fake.past_folders() is None
    _keys(_press(admin, key, "remove"))


def test_remove_drops_a_kept_download_with_its_folder(fake, admin):
    fake.add_title(FILM)
    ref = _downloading(fake, _release(FILM, "one"))
    fake.fail_unplaced(ref)

    assert f"kept:{ref}" not in _keys(_press(admin, f"kept:{ref}", "remove"))

    assert fake.kept_downloads() == ()


def test_remove_drops_every_leftover_the_row_counts_and_none_that_came_since(fake, admin, conn):
    fake.add_title(FILM)

    def leave(name: str) -> str:
        ref = _downloading(fake, _release(FILM, name))
        fake.fail_unplaced(ref)
        titles.forget_built()
        return ref

    leave("one")
    leave("two")
    shown = _leftovers(conn)
    leave("three")
    gone = _press(admin, shown, "remove")
    assert gone.json()["error"] == "gone"
    assert len(fake.kept_downloads()) == 3

    key = _leftovers(conn)
    for _ in range(2):
        _keys(_press(admin, key, "remove"))

    assert fake.kept_downloads() == ()


def test_a_leftover_gone_meanwhile_keeps_none_of_the_others(fake, admin, conn, monkeypatch):
    fake.add_title(FILM)
    refs = []
    for name in ("one", "two", "three"):
        refs.append(_downloading(fake, _release(FILM, name)))
        fake.fail_unplaced(refs[-1])
    remove = fake.remove_kept

    def removes(ref: str) -> bool:
        if ref == refs[0]:
            remove(refs[1])  # by itself, between the look at the list and its turn
        return remove(ref)

    monkeypatch.setattr(fake, "remove_kept", removes)

    assert _press(admin, _leftovers(conn), "remove").status_code == 200

    assert fake.kept_downloads() == ()


def _leftovers(conn) -> str:
    """The key of the one row of leftovers, as an admin's list has it."""
    forget_built()
    rows = titles.built(conn, "0" * 64).rows
    (key,) = [row.item["key"] for row in rows if row.item["state"] == "kept"]
    return key


def _in_doubt(fake, *, key=FILM, name="one", episodes=(), videos=1, **more) -> str:
    ref = _downloading(fake, _release(key, name, *episodes))
    fake.fail_in_doubt(
        ref, f"{name}.mkv", "its name says Ember Coast (1998)", videos=videos, **more
    )
    return ref


def _row(reply, key: str) -> dict:
    assert reply.status_code == 200, reply.text
    return next(i for i in reply.json()["items"] if i["key"] == key)


def test_use_it_takes_the_kept_copy_shown_once(fake, admin):
    fake.add_title(FILM)
    ref = _in_doubt(fake)

    row = _row(_press(admin, "movie-501", "use", download=ref), "movie-501")

    assert (row["state"], row["can"]) == ("almost_ready", [])
    assert _row(_press(admin, "movie-501", "use", download=ref), "movie-501") == row


def test_use_it_replaces_a_copy_only_where_the_page_said_so(fake, admin):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "here")))
    fake.offer(_release(FILM, "two"))
    ref = fake.grab(_release(FILM, "two"), replace_existing=True)
    fake.fail_in_doubt(ref, "two.mkv", "")

    assert _refused(_press(admin, "movie-501", "use", download=ref)) == (409, "changed")
    assert len(fake.kept_downloads()) == 1

    (kept,) = fake.kept_downloads()
    told = list(kept.kept.replaces)
    reply = _press(admin, "movie-501", "use", download=ref, replaces=[*told, 7])
    assert reply.status_code == 200 and fake.kept_downloads() == ()


def test_an_answer_is_for_the_copy_the_page_showed_and_the_next_is_asked_about_then(fake, admin):
    fake.add_title(FILM)
    first, second = _in_doubt(fake), _in_doubt(fake, name="two")

    for press in ("use", "remove"):
        assert _refused(_press(admin, "movie-501", press, download=second)) == (409, "changed")
    assert _refused(_press(admin, "movie-501", "remove")) == (409, "changed")

    row = _row(_press(admin, "movie-501", "remove", download=first), "movie-501")
    assert (row["kept"]["download"], row["kept"]["more"]) == (second, 0)
    # The title is wanted and looked for as before.
    assert (FILM, QueueStatus.SEARCHING) in [(q.key, q.status) for q in fake.queue()]


def test_no_other_copy_is_asked_about_while_the_one_just_chosen_is_put_in_its_place(fake, admin):
    fake.add_title(FILM)
    first, second = _in_doubt(fake), _in_doubt(fake, name="two")

    row = _row(_press(admin, "movie-501", "use", download=first), "movie-501")

    assert row["state"] == "almost_ready" and "kept" not in row and "use" not in row["can"]
    assert _refused(_press(admin, "movie-501", "use", download=second)) == (409, "changed")
    # The page's list may be older than the press: the engine keeps to the first as well.
    with pytest.raises(AlreadyImporting):
        fake.use_kept(second)


def _listed(conn, key: str) -> dict:
    items = titles.answer(conn, "0" * 64, "alex", admin=True)["items"]
    return next(i for i in items if i["key"] == key)


def _others(fake, *has, show="Ember Coast (1998)") -> list[str]:
    """Kept copies of the show's episodes that are of *show*, which has those marked so."""
    return [
        _in_doubt(
            fake, key=SHOW, name=f"{show}-{n}", episodes=(EpisodeRef(1, n),), other=show, has=there
        )
        for n, there in enumerate(has, 1)
    ]


def test_the_copies_another_show_has_already_are_cleared_in_one_press_and_no_other(
    fake, admin, conn
):
    fake.add_title(SHOW)
    one, lacked, two = _others(fake, True, False, True)
    row = _listed(conn, "tv-601")
    assert row["kept"]["others"] == {
        "show": "Ember Coast (1998)", "downloads": [one, two], "bytes": 2 * row["kept"]["bytes"],
    }  # fmt: skip
    assert "clear_others" in row["can"] and row["kept"]["more"] == 2

    # What was not shown as one of them stays, whatever is sent.
    reply = _press(admin, "tv-601", "clear-others", downloads=[one, two, lacked])
    assert (reply.json()["removed"], reply.json()["stay"]) == (2, 1)
    row = _row(reply, "tv-601")
    assert row["kept"]["download"] == lacked and "others" not in row["kept"]
    assert _refused(_press(admin, "tv-601", "clear-others", downloads=[one, two])) == (
        409, "changed",
    )  # fmt: skip


def test_a_copy_someone_else_removed_already_is_not_said_to_stay(fake, admin):
    fake.add_title(SHOW)
    refs = _others(fake, True, True, True)
    fake.remove_kept(refs[0])
    reply = _press(admin, "tv-601", "clear-others", downloads=refs)
    assert (reply.json()["removed"], reply.json()["stay"]) == (2, 0)


@pytest.mark.parametrize("press", ["clear-others", "give"])
def test_only_an_admin_answers_for_the_copies_of_another_show(fake, client, press):
    fake.add_title(SHOW)
    refs = _others(fake, True, True)
    body = {"downloads": refs} if press == "clear-others" else {"download": refs[0]}
    assert _press(client("sam"), "tv-601", press, **body).status_code == 403
    assert len(fake.kept_downloads()) == 2


def test_a_copy_that_came_after_the_page_was_drawn_is_not_cleared_with_the_rest(fake, admin):
    fake.add_title(SHOW)
    first, second, later = _others(fake, True, True, True)
    reply = _press(admin, "tv-601", "clear-others", downloads=[first, second])
    assert reply.json()["removed"] == 2
    assert [q.ref for q in fake.kept_downloads()] == [later]


def test_where_none_can_be_cleared_that_is_said_and_all_stay(fake, admin, monkeypatch):
    fake.add_title(SHOW)
    refs = _others(fake, True, True)
    monkeypatch.setattr(fake, "remove_others", lambda _refs: 0)
    reply = _press(admin, "tv-601", "clear-others", downloads=refs)
    assert _refused(reply) == (409, "changed") and "Nothing was removed" in reply.text


def test_copies_of_two_other_shows_are_cleared_a_show_at_a_time_and_one_alone_by_itself(
    fake, admin, conn
):
    fake.add_title(SHOW)
    refs = [
        _in_doubt(fake, key=SHOW, name=str(n), episodes=(EpisodeRef(1, n),), other=show, has=True)
        for n, show in enumerate(("Ember", "Coast", "Coast"), 1)
    ]
    row = _listed(conn, "tv-601")
    assert (row["kept"]["others"]["show"], row["kept"]["others"]["downloads"]) == (
        "Coast",
        refs[1:],
    )
    row = _row(_press(admin, "tv-601", "clear-others", downloads=refs), "tv-601")
    assert row["kept"]["download"] == refs[0]
    assert "others" not in row["kept"] and "clear_others" not in row["can"]
    assert _press(admin, "tv-601", "remove", download=refs[0]).status_code == 200


def test_a_copy_the_other_show_lacks_is_offered_to_it_alone(fake, admin, conn):
    fake.add_title(SHOW)
    [ref] = _others(fake, False)
    row = _listed(conn, "tv-601")
    assert row["kept"]["give"] == {"show": "Ember Coast (1998)", "evicts": False}
    assert {"give", "use", "remove"} <= set(row["can"])

    # Whoever was not told that titles may go for it is asked again.
    fake.make_room(1)
    insert_settings(conn, eviction_mode="on")
    assert _refused(_press(admin, "tv-601", "give", download=ref)) == (409, "changed")
    reply = _press(admin, "tv-601", "give", download=ref, evicts=True)
    assert (reply.status_code, reply.json()["waits"]) == (200, True)
    assert _press(admin, "tv-601", "give", download=ref, evicts=True).status_code == 200


@pytest.mark.parametrize("asks", ["found", "kept", "kept in place of a file"])
def test_a_title_stopped_asks_about_no_copy_any_more(fake, admin, asks):
    fake.add_title(FILM)
    if asks == "kept in place of a file":
        fake.finish(_downloading(fake, _release(FILM, "here")))
        for name in ("one", "two"):
            fake.offer(_release(FILM, name))
            ref = fake.grab(_release(FILM, name), replace_existing=True)
            if name == "one":
                fake.fail_in_doubt(ref, "one.mkv", "")
    elif asks == "found":
        fake.find_in_doubt(FILM, "one", "")
    else:
        _in_doubt(fake)

    rows = _press(admin, "movie-501", "stop").json()["items"]

    assert not any("kept" in row or row["state"] == "kept" for row in rows)
    assert fake.kept_downloads() == ()


def test_a_season_stopped_leaves_the_question_about_another(fake, admin):
    fake.add_title(SHOW, frozenset({1, 2}))
    _in_doubt(fake, key=SHOW, episodes=(EpisodeRef(1, 1),))
    ref = _in_doubt(fake, key=SHOW, name="two", episodes=(EpisodeRef(2, 1),))
    reply = _press(admin, "tv-601", "stop", seasons=[1])
    assert reply.status_code == 200, reply.text
    assert [kept.ref for kept in fake.kept_downloads()] == [ref]


@pytest.mark.parametrize("found", [True, False], ids=["found", "downloaded"])
def test_a_yes_is_asked_again_where_titles_may_go_for_it_by_now(fake, admin, conn, found):
    """Eviction was off as the page was loaded, and is on by the time of the press."""
    fake.add_title(FILM)
    ref = fake.find_in_doubt(FILM, "one", "") if found else _in_doubt(fake)
    fake.make_room(1)
    insert_settings(conn, eviction_mode="on")

    assert _refused(_press(admin, "movie-501", "use", download=ref, evicts=False)) == (
        409,
        "changed",
    )
    # A page left open over the update can only be loaded again.
    old = _press(admin, "movie-501", "use", download=ref)
    assert _refused(old) == (409, "changed") and old.json()["evicts"] is True
    assert "Reload this page" in old.json()["message"]
    asked = next(q.kept for q in (*fake.queue(), *fake.kept_downloads()) if q.kept is not None)
    assert asked.ref == ref, "nothing was done"

    assert _press(admin, "movie-501", "use", download=ref, evicts=True).status_code == 200


@pytest.mark.parametrize("room", [None, 1])
def test_a_yes_answers_whether_the_copy_waits_for_room(fake, admin, room):
    fake.add_title(FILM)
    ref = _in_doubt(fake)
    fake.make_room(room)
    reply = _press(admin, "movie-501", "use", download=ref)
    assert (reply.status_code, reply.json()["waits"]) == (200, room is not None)
    row = _row(reply, "movie-501")
    assert (row["state"], row.get("stuck")) == (
        ("almost_ready", None) if room is None else ("needs_attention", "room")
    )


def test_a_copy_nothing_of_which_could_be_placed_can_only_be_removed(fake, admin):
    fake.add_title(FILM)
    ref = _in_doubt(fake, videos=0)
    assert _refused(_press(admin, "movie-501", "use", download=ref)) == (409, "changed")
    assert _press(admin, "movie-501", "remove", download=ref).status_code == 200


def test_use_it_of_a_release_only_found_picks_it_and_remove_refuses_it(fake, admin):
    fake.add_title(FILM)
    ref = fake.find_in_doubt(FILM, "one", "its name could also mean another")
    row = _row(_press(admin, "movie-501", "use", download=ref), "movie-501")
    assert (row["state"], row["stuck"]) == ("needs_attention", "room") and "kept" not in row
    _keys(_press(admin, "movie-501", "use", download=ref))

    ref = fake.find_in_doubt(FILM, "two", "")
    row = _row(_press(admin, "movie-501", "remove", download=ref), "movie-501")
    assert row["looking"] and [b.release_name for b in fake.blocklist(FILM)] == ["two"]
    _keys(_press(admin, "movie-501", "remove", download=ref))
    assert [b.release_name for b in fake.blocklist(FILM)] == ["two"]


@pytest.mark.parametrize("press", ["use", "remove"])
def test_a_release_gone_as_its_admin_answers_is_said_to_be(fake, admin, monkeypatch, press):
    fake.add_title(FILM)
    ref = fake.find_in_doubt(FILM, "one", "")

    def gone(ref, *, use):
        raise UnknownDownload(ref)

    monkeypatch.setattr(fake, "answer_found", gone)
    reply = _press(admin, "movie-501", press, download=ref)
    assert _refused(reply) == (409, "changed")
    assert "mediaman goes on looking" in reply.text


def test_clear_takes_away_the_row_of_a_finished_try_for_another_copy(fake, admin, conn):
    stamp = now_utc().isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="one",
        origin="upgrade", now=stamp, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'none_taken')",
        (movie, stamp, stamp),
    )
    conn.commit()

    assert "movie-501:tried" not in _keys(_press(admin, "movie-501:tried", "clear"))

    _keys(_press(admin, "movie-501:tried", "clear"))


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
    assert not {item["state"] for item in reply.json()["items"]} & {"searching", "tried"}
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
    assert {_press(admin, "movie-9", "resume").status_code for _ in range(allowed)} == {404}

    reply = _press(admin, "movie-9", "resume")

    assert _refused(reply) == (429, "too_many_requests") and reply.json()["retry_after"] > 0


@pytest.mark.parametrize("press", ["stop", "another", "resume", "look", "clear", "remove", "use"])
def test_only_an_admin_may_press_what_acts_on_the_downloads(fake, client, press):
    fake.add_title(FILM)

    assert _press(client("sam"), "movie-501", press).status_code == 403
    assert fake.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED


# --- What a stopped download still has on the disks ------------------------------------------


@pytest.mark.parametrize(
    ("press", "by"),
    [
        ("stop", "alex"),
        ("stop of a better copy", "alex"),
        ("another", "alex"),
        ("remove", "alex"),
        ("forget", "sam"),
    ],
)
def test_the_room_of_what_a_press_stops_is_waited_for_at_once(
    fake, client, conn, monkeypatch, tmp_path, press, by
):
    """No pass of the evictor and no restart may come between."""
    stamp = now_utc().isoformat()
    film = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    root = store.add_root_folder(conn, "movie", str(tmp_path), stamp)
    store.set_title_path(conn, "movie", film, root, "Ember Coast (2025)")
    if "better" in press:
        store.record_movie_file(conn, film, "old.mkv", stamp, size_bytes=1)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=film, movie_id=film,
        release_title="Ember.Coast.2025", now=stamp, size_bytes=4096, asked=1,
        origin="upgrade" if "better" in press else "press",
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", stamp)
    if press in ("another", "remove"):
        reason = not_placed_reason(9) if press == "remove" else "NZBGet said no"
        state.set_grab_state(conn, grab, "held", stamp, error=reason, our_fault=True)
    if by != "alex":
        _asked(conn, by, started=True)
    removed.save_there(conn, {"ref-1": {"/media/films": (3, 2)}, "ref-2": {"/media/films": (1, 0)}})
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

    key = "kept:ref-1" if press == "remove" else "movie-501"
    # With no download client to tell of it either.
    assert _press(client(by), key, press.split()[0]).status_code == 200

    assert state.get_grab(conn, grab)["state"] == "cancelled"
    [waited] = removed.removals(conn)
    assert (waited.held_for, waited.bytes) == ("ref-1", 5)
    assert removed.read_there(conn) == {"ref-2": {"/media/films": (1, 0)}}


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


class _Client:
    """A download client with folders of its own under *root*, and what was asked of it."""

    def __init__(self, root: Path):
        self.root, self.jobs, self.told, self.wakes = root, [], [], 0
        #: Until it is set, whoever asks waits.
        self.answers = threading.Event()

    def _asked(self, what: str) -> None:
        self.told.append(what)
        self.answers.wait(3)

    def queue(self):
        self._asked("queue")
        return [j for j in self.jobs if not j.in_history]

    def history(self):
        self._asked("history")
        return [j for j in self.jobs if j.in_history]

    def categories(self):
        self._asked("categories")
        return [ClientCategory("tv", "/downloads/tv")]

    def inter_dir(self):
        self._asked("inter_dir")
        return "/unfinished"

    def downloads_paused(self):
        return False  # the list asks this, for no longer than a moment

    def remove(self, job):
        self._asked("remove")

    def resume(self, job):
        self._asked("resume")

    def finished(self, ref: str, name: str) -> Path:
        """A finished job, with a video in the folder the client names after it."""
        video = self.root / name / f"{ref}.mkv"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"x")
        self.jobs.append(
            DownloadJob(
                client_id=f"c-{ref}", tracking_id=ref, name=name, category="tv", in_history=True,
                status=JobStatus.COMPLETED, total_bytes=9, remaining_bytes=0,
                output_path=f"/downloads/tv/{name}",
            )
        )  # fmt: skip
        return video.parent


class _Rounds:
    """The watcher, as far as a press needs it: it read the queue just now, and can be woken."""

    def __init__(self, client: _Client):
        self.client = client

    def last_read(self):
        return [j for j in self.client.jobs if not j.in_history], now_utc().timestamp()

    def last_failed_read(self):
        return None

    def speeds(self):
        return {}

    def refused(self):
        return []

    def disk_missing(self, _conn, _ref):
        return None

    def wake(self):
        self.client.wakes += 1


@pytest.fixture
def copies(fake, conn, tmp_path, monkeypatch) -> _Client:
    """The live engine, with three finished copies of one episode, a to c, each kept for a person;
    a and b were posted under one name, so they are in one folder."""
    stamp = now_utc().isoformat()
    show = store.add_series(conn, tmdb_id=SHOW.tmdb_id, title="Salt Road", now=stamp)
    root = store.add_root_folder(conn, "tv", str(tmp_path), stamp)
    store.set_title_path(conn, "series", show, root, "Salt Road")
    episode = store.add_episode(
        conn, show, 1, 1, monitored=1, air_date_utc="2025-01-01T00:00:00+00:00"
    )
    conn.commit()
    made = _Client(tmp_path / ".mediaman-incoming" / "tv")
    for ref, name in (("a", "Salt.Road.GRP"), ("b", "Salt.Road.GRP"), ("c", "Salt.Road.TWO")):
        grab = state.begin_grab(
            conn, tracking_id=ref, kind="tv", title_id=show, release_title=name, origin="backlog",
            now=stamp, episode_ids=[episode],
        )  # fmt: skip
        state.set_grab_state(conn, grab, "downloading", stamp)
        why = not_placed_reason(9, "it runs 29 of 60 minutes")
        state.set_grab_state(conn, grab, "failed", stamp, error="it holds no such video")
        file = json.dumps({"file": f"{ref}.mkv", "videos": 1, "bytes": 9})
        state.hold_failed_grab(conn, grab, stamp, error=why, in_doubt=True, kept_file=file)
        made.finished(ref, name)
    runner = SimpleNamespace(
        problems=list,
        press=lambda *a, **k: 1,
        retry_later=lambda *a, **k: None,
        waited_for=frozenset,
    )
    parts = RuntimeParts(
        mode="on", connect=lambda: downloads_act.get_db(), runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=_Rounds(made), workers=None, client_for=lambda: made, slots={},  # type: ignore[arg-type]
        mapper=PathMapper([("/downloads", str(tmp_path / ".mediaman-incoming"))]),
    )  # fmt: skip
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    return made


def _states(conn) -> dict[str, str]:
    return dict(conn.execute("SELECT tracking_id, state FROM engine_grabs").fetchall())


def _lose(copies: _Client, lost: str) -> None:
    """What became of the copies in the download client since they were kept."""
    if lost == "no job":
        copies.jobs.clear()
    elif lost == "no job and no folder":
        copies.jobs.clear()
        shutil.rmtree(copies.root)
    elif lost == "paused":
        copies.jobs = [
            replace(j, in_history=False, status=JobStatus.PAUSED, output_path=None)
            for j in copies.jobs
        ]


_LOST = ["nothing", "no job", "no job and no folder", "paused"]


@pytest.mark.parametrize("lost", _LOST)
def test_each_of_several_kept_copies_of_an_episode_is_removed_whatever_the_client_has_of_it(
    copies, admin, conn, lost
):
    _lose(copies, lost)

    for ref, then in (("a", "b"), ("b", "c")):
        row = _row(_press(admin, "tv-601", "remove", download=ref), "tv-601")
        assert (row["kept"]["download"], _states(conn)[ref]) == (then, "cancelled")
    reply = _press(admin, "tv-601", "remove", download="c")

    assert reply.status_code == 200 and set(_states(conn).values()) == {"cancelled"}
    # What a slow or silent client is asked, the watcher asks.
    assert copies.told == [] and copies.wakes == 3


@pytest.mark.parametrize("lost", _LOST)
@pytest.mark.parametrize("ref", ["a", "b", "c"])
def test_the_kept_copy_asked_about_is_used_whatever_the_client_has_of_it(
    copies, admin, conn, lost, ref
):
    for before in "abc"[: "abc".index(ref)]:
        _press(admin, "tv-601", "remove", download=before)
    _lose(copies, lost)

    reply = _press(admin, "tv-601", "use", download=ref)

    assert reply.status_code == 200, reply.text
    [used] = conn.execute("SELECT used FROM engine_grabs WHERE tracking_id = ?", (ref,)).fetchone()
    assert used == 1


def test_a_second_remove_of_a_copy_is_done_already_and_takes_no_other(copies, admin, conn):
    for _ in range(2):
        row = _row(_press(admin, "tv-601", "remove", download="a"), "tv-601")

    assert row["kept"]["download"] == "b"
    assert _states(conn) == {"a": "cancelled", "b": "held", "c": "held"}

    _press(admin, "tv-601", "use", download="b")
    # One that is used by now was not removed, and is not said to be.
    assert _refused(_press(admin, "tv-601", "remove", download="b")) == (409, "changed")


@pytest.mark.parametrize("press", ["stop", "another", "resume"])
def test_no_press_waits_for_a_download_client_that_does_not_answer(copies, admin, conn, press):
    conn.execute("UPDATE engine_grabs SET state = 'cancelled' WHERE tracking_id != 'a'")
    if press == "another":
        conn.execute("UPDATE engine_grabs SET last_error = 'NZBGet said no', in_doubt = 0")
    else:
        conn.execute("UPDATE engine_grabs SET state = 'downloading' WHERE tracking_id = 'a'")
        conn.execute("UPDATE engine_grab_items SET active = grab_id = 1")
    conn.commit()
    copies.jobs = [replace(copies.jobs[0], in_history=False, status=JobStatus.PAUSED)]

    reply = _press(admin, "tv-601", press, **({"seasons": [1]} if press == "stop" else {}))

    assert reply.status_code == 200, reply.text
    # It has not answered yet, and resuming is all that was asked of it, by itself.
    assert not copies.answers.is_set() and copies.told in ([], ["queue"])
    assert copies.told == [] or press == "resume"
    if press != "resume":
        assert _states(conn)["a"] == "cancelled"
    copies.answers.set()


@pytest.mark.parametrize("press", ["use", "remove"])
def test_a_press_the_engine_refused_says_so_past_a_proxy_and_the_log_says_why(
    fake, admin, monkeypatch, caplog, press
):
    fake.add_title(FILM)
    ref = _in_doubt(fake)

    def refuses(*_a, **_k):
        raise EngineError("the shelf is wet")

    monkeypatch.setattr(fake, f"{press}_kept", refuses)

    reply = _press(admin, "movie-501", press, download=ref)

    # A proxy puts a page of its own in place of a 502 or a 504, and the reason is lost.
    assert _refused(reply) == (503, "failed")
    assert "the shelf is wet" in reply.json()["message"]
    [line] = [r.getMessage() for r in caplog.records if "press_failed" in r.getMessage()]
    assert "the shelf is wet" in line and press in line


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


@pytest.mark.parametrize("coming", [False, True], ids=["looked for", "downloading"])
def test_stop_of_what_is_to_replace_another_shows_file_wants_it_no_more(
    others_file, admin, conn, coming
):
    grab = _grabbed(conn, others_file, 1, "backlog") if coming else None

    _keys(_press(admin, "tv-601", "stop", seasons=[1]))

    assert _wants(conn) == [2]
    [said] = files_of_others(conn)
    assert not said["wanted"]
    assert grab is None or state.get_grab(conn, grab)["state"] == "cancelled"


# --- Cancel request -------------------------------------------------------------------------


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


def test_a_cancel_while_it_unpacks_says_it_is_almost_ready(fake, client, conn):
    _add(conn, "sam")
    fake.unpacking(_downloading(fake, _release(FILM, "one")))

    reply = _press(client("sam"), "movie-501", "forget")

    assert _refused(reply) == (409, "changed")
    assert "almost ready" in reply.json()["message"]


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


def test_a_cancelled_request_ends_the_following_though_a_video_of_the_show_is_kept(
    fake, client, conn
):
    _add(conn, "sam", show=True)
    fake.fail_unplaced(_downloading(fake, _release(SHOW, "e1", EpisodeRef(1, 1))))

    _keys(_press(client("sam"), "tv-601", "forget"))

    # What is kept is of season 1, which stays wanted for it.
    assert len(fake.kept_downloads()) == 1
    assert _still_looked_for(fake) == {1} and not _followed(fake)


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
