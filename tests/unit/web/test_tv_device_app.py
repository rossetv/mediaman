"""Tests for the TV's own app on the server: its credential, the person chosen on it, its device
routes, and what an older TV page still reads, against a fake Plex."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import defusedxml.ElementTree as ET
import pytest
from fastapi.routing import APIRoute
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth import tv_viewer
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.domain.tv import players
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.csrf import _csrf_route_is_exempt
from mediaman.web.middleware.viewer_guard import _VIEWER_ROUTES
from mediaman.web.repository import track_choices, watch_progress, watch_together
from mediaman.web.repository import tv as repo
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes import tv_app
from mediaman.web.routes._history_view import describe
from mediaman.web.routes.users.sessions import router as sessions_router
from mediaman.web.routes.watch import browse_api, stream_api
from tests.helpers.factories import insert_settings
from tests.unit.web.test_cast import PLEX_URL, TOKEN
from tests.unit.web.test_tv import (  # noqa: F401
    EPISODE,
    MOVIE,
    Killed,
    Tv,
    _command,
    _play,
    _restart,
    _resume,
    _still_showing,
    _tv_of,
    clock,
    kill_as_plex_decides,
    lookups,
    person,
    plex,
)

# Two audio tracks: English, which Plex selects, and French.
MEDIA = """<Media><Part id="7"><Stream id="11" streamType="1"/>
 <Stream id="21" streamType="2" selected="1" languageCode="eng" displayTitle="English"/>
 <Stream id="22" streamType="2" languageCode="fra" displayTitle="French"/>
 <Stream id="31" streamType="3" languageCode="eng" displayTitle="English"/></Part></Media>"""


@pytest.fixture
def app(app_factory, conn, plex, lookups, monkeypatch):
    def metadata(self, key, query=""):
        section = "9" if key[0] == "3" else "1"
        text = EPISODE if key[0] == "5" else MOVIE
        root = ET.fromstring(text.format(key=key, section=section, media=MEDIA))
        return root, root[0]

    monkeypatch.setattr(PlexWatch, "_metadata", metadata)
    for key, value in (("plex_url", PLEX_URL), ("plex_token", TOKEN), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    return app_factory(
        tv_routes.router,
        tv_routes.images,
        stream_api.router,
        sessions_router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def amy(person):
    return person("amy")


@pytest.fixture
def bob(person):
    return person("bob")


class App(Tv):
    """A TV's page that runs the app."""

    def get(self, path, token=None):
        return self.client.get(
            f"/api/tv/device/{path}", headers={"X-TV-Token": token or self.token}
        )

    def choose(self, conn, name) -> None:
        (user_id,) = conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", (name,)
        ).fetchone()
        assert self.post("viewer", {"user_id": user_id}).status_code == 200


@pytest.fixture
def tv(app) -> App:
    # Home's rows are made on threads that outlive a test: a row an earlier test left being
    # made would be joined, and its answer given, by this test's app/row.
    with tv_app._MAKING_LOCK:
        tv_app._MAKING.clear()
    return App(app)


@pytest.fixture
def home(tv, amy, bob, conn):
    """A TV Amy paired and Bob joined, with Amy chosen on it: its id."""
    tv_id = tv.pair(amy)
    tv.pair(bob)
    tv.choose(conn, "amy")
    return tv_id


# ── an older page ──


def test_an_older_pages_poll_reads_all_it_did_and_the_new_fields_too(tv, home, amy):
    _play(amy, home)
    tv.poll("playing", 70)
    # As a tv.js page from before the app sends it.
    answer = tv.post("poll", {"ack": tv.ack, "active": True}).json()
    for field in ("state", "boot", "v", "resume", "id", "name", "owner", "people", "avatars"):
        assert field in answer
    play = answer["play"]
    assert (answer["owner"], play["by"], play["url"] is not None) == ("amy", "amy", True)
    assert (answer["viewer"]["name"], answer["search_asked"], answer["search_text"]) == (
        "amy",
        False,
        None,
    )
    assert [t["id"] for t in play["audio_tracks"]] == ["21", "22"]
    assert play["audio"] == "21" and play["via"] == "phone"


def test_the_poll_tells_whether_the_person_chosen_is_an_admin(tv, home, conn):
    said = []
    for role in ("admin", "viewer"):
        conn.execute("UPDATE admin_users SET role = ? WHERE username = 'amy'", (role,))
        conn.commit()
        said.append(tv.poll()["admin"])
    assert said == [True, False]


# ── the credential ──

_ROUTES = [
    ("get", "me", None),
    ("post", "viewer", {"user_id": 1}),
    ("post", "play", {"rating_key": "101"}),
    ("post", "tracks", {"play_id": "x", "audio": "22"}),
    ("post", "settings", {"auto_skip": False}),
    ("post", "search-ask", {"on": True}),
]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_a_token_that_names_no_tv_gets_the_one_refusal_from_every_device_route(
    home, amy, method, path, body
):
    # The session of one of the TV's people opens none of them: the token alone counts.
    client = amy
    for token in ("", "short", "a" * 43):
        headers = {"X-TV-Token": token} if token else {}
        if method == "get":
            resp = client.get(f"/api/tv/device/{path}", headers=headers)
        else:
            resp = client.post(f"/api/tv/device/{path}", json=body, headers=headers)
        assert (resp.status_code, resp.json()["error"]) == (404, "not_found")


def test_a_pictures_address_needs_its_key_whoever_asks(tv, home, amy, app):
    url = _img(tv, app, "plex", "101")
    for wrong in (url.partition("?")[0], url[:-1] + ("0" if url[-1] != "0" else "1")):
        assert amy.get(wrong).json()["error"] == "not_found"


def test_nobody_chosen_is_told_apart_from_unpaired(tv, amy):
    tv.pair(amy)
    resp = tv.post("play", {"rating_key": "101"})
    assert (resp.status_code, resp.json()["error"]) == (409, "no_viewer")
    assert tv.get("me").json()["viewer"] is None


def test_someone_not_paired_with_the_tv_cannot_be_chosen(tv, home, conn, person):
    person("eve")
    (eve,) = conn.execute("SELECT id FROM admin_users WHERE username = 'eve'").fetchone()
    resp = tv.post("viewer", {"user_id": eve})
    assert (resp.status_code, resp.json()["error"]) == (409, "viewer_gone")
    assert tv.get("me").json()["viewer"]["name"] == "amy"


def test_me_lists_the_people_and_who_is_chosen(tv, home):
    me = tv.get("me").json()
    assert [p["name"] for p in me["people"]] == ["amy", "bob"]
    assert me["viewer"]["name"] == "amy"
    assert me["capabilities"]["ai"] is False


def test_a_chosen_person_who_leaves_the_tv_is_gone_on_the_next_request_and_the_tv_stays(
    tv, home, amy, conn
):
    assert amy.delete(f"/api/tvs/{home}").status_code == 200
    resp = tv.post("settings", {"auto_skip": False})
    assert (resp.status_code, resp.json()["error"]) == (409, "viewer_gone")
    answer = tv.poll()
    assert (answer["state"], answer["viewer"]) == ("ready", None)
    tv.choose(conn, "bob")
    assert tv.post("settings", {"auto_skip": False}).status_code == 200


def test_a_chosen_person_removed_while_the_tv_was_off_for_long_is_still_told_as_gone(
    tv, home, person, monkeypatch, plex, clock
):
    admin = person("ann", role="admin")
    clock.now += 2 * 3600
    _restart(monkeypatch, plex, clock)
    assert admin.delete(f"/api/tvs/{home}/people/amy").status_code == 200
    clock.now += 2 * 3600
    resp = tv.post("settings", {"auto_skip": False})
    assert (resp.status_code, resp.json()["error"]) == (409, "viewer_gone")


def test_a_person_unpaired_by_a_trigger_stops_being_chosen(tv, home, conn):
    conn.execute(
        "DELETE FROM tv_people WHERE user_id = (SELECT id FROM admin_users WHERE username = 'amy')"
    )
    conn.commit()
    (viewer_id,) = conn.execute("SELECT viewer_id FROM tvs WHERE id = ?", (home,)).fetchone()
    assert viewer_id is None


def test_a_tv_unused_for_half_a_year_is_refused_and_unpaired(tv, home, conn):
    conn.execute("UPDATE tvs SET last_seen_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (home,))
    conn.commit()

    for resp in (tv.get("me"), tv.post("poll", {"ack": 0, "active": True})):
        assert (resp.status_code, resp.json()["error"]) == (404, "not_found")
    assert conn.execute("SELECT COUNT(*) FROM tvs WHERE id = ?", (home,)).fetchone()[0] == 0


def test_a_tv_unpaired_for_being_unused_says_so_in_history(tv, home, conn):
    conn.execute("UPDATE tvs SET last_seen_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (home,))
    conn.commit()
    (name,) = conn.execute("SELECT name FROM tvs WHERE id = ?", (home,)).fetchone()

    tv.get("me")

    rows = conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action = 'sec:tv.unpaired'"
    ).fetchall()
    assert len(rows) == 1
    detail = json.loads(rows[0]["detail"][rows[0]["detail"].index("{") :])
    assert detail == {"device": name, "user": "amy", "reason": "Not used for 180 days"}


@pytest.mark.parametrize(
    ("last_seen", "kept"),
    [
        ("2026-06-20T12:00:00+00:00", True),
        ("2026-06-16T12:00:00+00:00", False),
        (None, True),
    ],
)
def test_a_token_lasts_180_days_from_when_the_tv_was_last_seen(tv, home, conn, last_seen, kept):
    conn.execute("UPDATE tvs SET last_seen_at = ? WHERE id = ?", (last_seen, home))
    conn.commit()
    (token_hash,) = conn.execute("SELECT token_hash FROM tvs WHERE id = ?", (home,)).fetchone()
    noon = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    assert (repo.find_by_token(conn, token_hash, noon) is not None) is kept


def test_every_device_write_is_a_post_the_csrf_check_lets_through_by_name():
    routes = [*tv_routes.router.routes, *tv_routes.images.routes, *tv_app.router.routes]
    device = [r for r in routes if isinstance(r, APIRoute) and "/api/tv/device/" in r.path]
    writes = [(m, r.path) for r in device for m in r.methods if m not in ("GET", "HEAD")]
    assert writes and all(method == "POST" for method, _ in writes)
    assert [path for method, path in writes if not _csrf_route_is_exempt(method, path)] == []
    assert not _csrf_route_is_exempt("POST", "/api/tv/device/play/extra")


def _depends_on(route: APIRoute, call) -> bool:
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is call:
            return True
        stack.extend(dep.dependencies)
    return False


def test_every_device_route_acts_as_the_tv_alone_or_has_a_twin_a_viewer_may_reach():
    routes = [*tv_routes.router.routes, *tv_routes.images.routes, *tv_app.router.routes]
    unlisted, as_person_untwinned = [], []
    for route in routes:
        if not isinstance(route, APIRoute) or "/api/tv/device/" not in route.path:
            continue
        for method in route.methods:
            pair = (method, route.path)
            if pair not in tv_viewer.TV_ONLY and pair not in tv_viewer.VIEWER_TWINS:
                unlisted.append(pair)
            if _depends_on(route, tv_viewer.device_viewer) and pair not in tv_viewer.VIEWER_TWINS:
                as_person_untwinned.append(pair)
    assert (unlisted, as_person_untwinned) == ([], [])
    twins = [twin for each in tv_viewer.VIEWER_TWINS.values() for twin in each]
    assert [twin for twin in twins if twin not in _VIEWER_ROUTES] == []


# ── playing from the TV ──


def test_a_title_picked_on_the_tv_plays_as_the_chosen_person_and_is_logged(
    tv, home, amy, bob, conn
):
    resp = tv.post("play", {"rating_key": "101"})
    assert resp.status_code == 200, resp.text
    play = tv.poll()["play"]
    assert (play["by"], play["via"], tv.kinds) == ("amy", "tv", ["load"])
    shown = _tv_of(bob, home)["play"]
    assert (shown["started_by"], shown["via"]) == ("amy", "tv")
    (logged,) = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'sec:tv.app.play' AND actor = 'amy'"
    ).fetchone()
    assert logged == 1


def test_a_title_picked_on_the_tv_asks_nobody_and_saves_for_whoever_watches_it_too(
    tv, home, amy, bob, conn
):
    # From an earlier night: no phone is in a hand to ask, and none is needed.
    (bob_id,) = conn.execute("SELECT id FROM admin_users WHERE username = 'bob'").fetchone()
    assert watch_together.add(conn, home, "amy", bob_id, "101", now_utc())
    tv.post("play", {"rating_key": "101"})
    play = _tv_of(amy, home)["play"]
    assert (play["asks"], play["together"]) == (False, ["bob"])
    tv.poll("playing", 70, 70)
    _command(amy, home, "stop")
    places = {name: row.position_s for name in ("amy", "bob") for row in [_progress(conn, name)]}
    assert places == {"amy": 70, "bob": 70}


def _progress(conn, name):
    return watch_progress.get_progress(conn, name, ["101"])["101"]


def test_history_says_what_was_played_from_which_tv(tv, home, conn):
    tv.post("play", {"rating_key": "101"})
    row = conn.execute(
        "SELECT id, action, detail, actor, created_at FROM audit_log"
        " WHERE action = 'sec:tv.app.play'"
    ).fetchone()
    view = describe(
        event_id=row["id"],
        action=row["action"],
        action_label="security",
        detail=row["detail"],
        actor=row["actor"],
        created_at=row["created_at"],
        is_security=True,
        title="",
        media_item_id="",
        plex_rating_key=None,
        space_impact="",
    )
    assert view.summary == "Film from TV"


def test_the_tv_asks_before_it_plays_over_what_someone_else_watches(tv, home, bob):
    _play(bob, home)
    tv.poll("playing", 70)
    resp = tv.post("play", {"rating_key": "102"})
    assert (resp.status_code, resp.json()["error"], resp.json()["by"]) == (409, "in_use", "bob")
    assert tv.post("play", {"rating_key": "102", "confirm": True}).status_code == 200
    assert tv.poll()["play"]["by"] == "amy"


def test_a_play_whose_person_was_unpaired_as_it_started_is_stopped(tv, home, plex):
    def amy_leaves():
        # Plex is asked from another thread, with a connection of its own.
        with tv_routes.get_db() as conn:
            conn.execute(
                "DELETE FROM tv_people"
                " WHERE user_id = (SELECT id FROM admin_users WHERE username = 'amy')"
            )

    plex.on_start = amy_leaves
    tv.poll()
    resp = tv.post("play", {"rating_key": "101"})
    assert (resp.status_code, resp.json()["error"]) == (409, "viewer_gone")
    assert tv.poll()["play"] is None


def test_unpairing_a_token_that_names_no_tv_is_limited_like_every_refusal(tv, monkeypatch):
    monkeypatch.setattr(tv_viewer, "FAILURE_LIMITER", RateLimiter(max_attempts=1))
    assert tv.post("unpair", token="a" * 43).status_code == 200
    resp = tv.post("unpair", token="a" * 43)
    assert resp.status_code == 429 and resp.headers["Retry-After"]


def test_plays_from_one_tv_are_limited(tv, home, monkeypatch):
    monkeypatch.setattr(
        tv_viewer, "PLAYS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    tv.poll()
    assert tv.post("play", {"rating_key": "101"}).status_code == 200
    resp = tv.post("play", {"rating_key": "101"})
    assert resp.status_code == 429 and resp.headers["Retry-After"]


# ── the TV's own check ──

_CHECK = {"viewport": [1920, 1080], "dpr": 1, "poll_ms": 640, "home_ms": 2210, "errors": 0}


def test_a_tvs_own_check_of_its_load_is_logged_once_with_what_it_decodes(tv, home, caplog):
    caplog.set_level(logging.INFO, logger=tv_routes.__name__)
    tv.poll(decodes={"h264_level": 42, "hevc_mp4": True})
    assert tv.post("check", _CHECK).status_code == 200
    (line,) = [r.getMessage() for r in caplog.records if "tv.check" in r.getMessage()]
    assert f"tv={home}" in line and '"home_ms":2210' in line and '"h264_level":42' in line


def test_a_check_is_refused_from_an_unknown_tv_or_with_more_than_it_may_say(tv, home):
    assert tv.post("check", _CHECK, token="a" * 43).status_code == 404
    assert tv.post("check", {**_CHECK, "title": "Dune"}).status_code == 422
    assert tv.post("check", {**_CHECK, "home_ms": -1}).status_code == 422
    assert tv.post("check", {**_CHECK, "pad": "x" * 5000}).status_code == 422


def test_checks_from_one_tv_are_limited(tv, home, monkeypatch):
    monkeypatch.setattr(tv_routes, "_CHECK_LIMITER", RateLimiter(max_attempts=1))
    assert tv.post("check", _CHECK).status_code == 200
    resp = tv.post("check", _CHECK)
    assert resp.status_code == 429 and resp.headers["Retry-After"]


def test_audio_changed_on_ones_own_title_is_kept_for_it(tv, home, plex, conn):
    tv.post("play", {"rating_key": "101"})
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code == 200
    play = tv.poll()["play"]
    assert (play["start_s"], play["audio"], plex.decision()["audioStreamID"]) == (70, "22", "22")
    assert track_choices.get_choice(conn, "amy", "101").audio_id == "22"


def test_audio_changed_on_someone_elses_title_plays_for_that_play_alone(tv, home, bob, conn):
    _play(bob, home)
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code == 200
    play = tv.poll()["play"]
    assert (play["by"], play["audio"]) == ("bob", "22")
    assert track_choices.get_choice(conn, "bob", "101") is None
    assert track_choices.get_choice(conn, "amy", "101") is None


def test_an_audio_plex_refuses_plays_on_from_the_same_place_and_is_not_kept(tv, home, plex, conn):
    tv.post("play", {"rating_key": "101"})
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    plex.knows_tracks = False
    resp = tv.post("tracks", {"play_id": play_id, "audio": "22"})
    assert (resp.status_code, resp.json()["error"], resp.json()["kept"]) == (
        409,
        "track_unavailable",
        True,
    )
    play = tv.poll()["play"]
    assert (play["play_id"], play["state"], play["start_s"], play["audio"]) == (
        resp.json()["play_id"],
        "loading",
        70,
        "21",
    )
    assert track_choices.get_choice(conn, "amy", "101") is None


def test_try_again_after_a_refused_audio_that_could_not_go_back_plays_the_audio_it_had(
    tv, home, plex, conn
):
    tv.post("play", {"rating_key": "101"})
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    plex.knows_tracks, plex.reads_fail = False, True
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code != 200
    assert tv.poll()["play"]["state"] == "failed"
    plex.reads_fail = False
    assert tv.ask("again").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"], play["audio"]) == ("loading", 70, "21")
    assert track_choices.get_choice(conn, "amy", "101") is None


@pytest.mark.parametrize("told", ["ticket of the change", "old play still showing"])
def test_a_restart_during_an_audio_change_goes_on_with_the_audio_that_played(
    tv, home, plex, monkeypatch, clock, told
):
    tv.post("play", {"rating_key": "101"})
    old = tv.poll("playing", 70)["play"]["play_id"]
    killing = kill_as_plex_decides(monkeypatch, plex, clock, tv)
    with pytest.raises(Killed):
        tv.post("tracks", {"play_id": old, "audio": "22"})
    if told == "ticket of the change":
        assert tv.poll()["play"] is None
        assert _resume(tv, killing["answer"]["resume"], position_s=75).status_code == 200
        play = tv.poll()["play"]
    else:
        play = _still_showing(tv, old, position_s=75)["play"]
    assert (play["start_s"], play["audio"]) == (75, "21")
    assert plex.decision()["audioStreamID"] == "21"


def test_a_change_that_started_is_what_a_later_restart_goes_on_with(
    tv, home, plex, monkeypatch, clock
):
    tv.post("play", {"rating_key": "101", "audio": "21"})
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code == 200
    # Before the TV has polled since.
    changed = players.get_players().current(tv_routes.hash_token(tv.token)).id
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, changed, position_s=85)["play"]["audio"] == "22"


def test_a_restart_whose_tracks_plex_now_refuses_goes_on_with_the_persons_usual_ones(
    tv, home, plex, monkeypatch, clock, caplog
):
    caplog.set_level(logging.INFO, logger=tv_routes.__name__)
    tv.post("play", {"rating_key": "101", "audio": "22"})
    ticket = tv.poll("playing", 900)["resume"]
    _restart(monkeypatch, plex, clock)
    plex.knows_tracks = False
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"], play["audio"]) == ("loading", 905, "21")
    assert "Plex refused the tracks it played in" in caplog.text


def test_a_server_resume_whose_tracks_plex_now_refuses_goes_on_with_the_usual_ones(
    tv, home, plex, monkeypatch, clock
):
    tv.post("play", {"rating_key": "101", "audio": "22"})
    lost = tv.poll("playing", 900)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    plex.knows_tracks = False
    play = _still_showing(tv, lost, position_s=905)["play"]
    assert (play["state"], play["audio"]) == ("loading", "21")


def test_try_again_after_tracks_plex_refused_plays_the_persons_usual_ones(tv, home, plex):
    tv.post("play", {"rating_key": "101", "audio": "22"})
    tv.poll("playing", 70)
    plex.knows_tracks = False
    assert tv.ask("again").status_code == 409
    assert tv.poll()["play"]["error"] == "track_unavailable"
    assert tv.ask("again").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"], play["audio"]) == ("loading", 70, "21")


def test_a_phones_subtitles_keep_the_audio_picked_on_the_tv_for_someone_elses_play(
    tv, home, bob, plex
):
    _play(bob, home)
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code == 200
    tv.poll("playing", 80)
    assert _command(bob, home, "subtitles", subtitle="31").status_code == 200
    play = tv.poll()["play"]
    assert (play["audio"], play["subtitle"], plex.decision()["audioStreamID"]) == ("22", "31", "22")


def test_a_phones_audio_change_which_asks_for_the_subtitles_that_play_plays_the_persons_audio(
    tv, home, bob, plex
):
    _play(bob, home)
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "audio": "22"}).status_code == 200
    tv.poll("playing", 80)
    assert _command(bob, home, "subtitles", subtitle=None).status_code == 200
    assert tv.poll()["play"]["audio"] == "21"


def test_a_phone_can_name_the_audio_to_change_to_and_the_subtitles_are_its_persons(
    tv, home, amy, plex
):
    tv.post("play", {"rating_key": "101", "subtitle": "31"})
    tv.poll("playing", 70)
    assert _command(amy, home, "subtitles", subtitle=None, audio="22").status_code == 200
    play = tv.poll()["play"]
    assert (play["start_s"], play["audio"], plex.decision()["audioStreamID"]) == (70, "22", "22")
    assert plex.decision().get("subtitleStreamID") != "31"


def test_the_next_episode_does_not_ask_for_the_lasts_audio_track(tv, home, plex):
    tv.post("play", {"rating_key": "501", "audio": "22"})
    play_id = tv.poll("playing", 70)["play"]["play_id"]
    assert tv.post("ask", {"play_id": play_id, "what": "next"}).status_code == 200
    assert "audioStreamID" not in plex.decision() or plex.decision()["audioStreamID"] == "21"


def test_a_title_started_on_the_tv_in_another_audio_comes_back_the_same_after_a_restart(
    tv,
    home,
    bob,
    monkeypatch,
    plex,
    clock,
    caplog,
):
    caplog.set_level(logging.INFO, logger=tv_routes.__name__)
    assert tv.post("play", {"rating_key": "101", "audio": "22"}).status_code == 200
    lost = tv.poll("playing", 900)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    play = _still_showing(tv, lost, position_s=905)["play"]
    assert (play["by"], play["start_s"], play["via"], play["audio"]) == ("amy", 905, "tv", "22")
    assert plex.decision()["audioStreamID"] == "22"
    assert _tv_of(bob, home)["play"]["started_by"] == "amy"
    assert f"tv {home}: server resume of 101 at 905s for amy" in caplog.text


def test_the_tv_sets_the_chosen_persons_playback_settings(tv, home, conn):
    resp = tv.post("settings", {"auto_skip": False})
    assert resp.json() == {
        "ok": True,
        "hdr_surround": True,
        "auto_skip": False,
        "reduce_loud": False,
        "loud_available": False,
    }
    assert track_choices.skips_on_tv(conn, "amy") is False
    assert tv.post("settings", {"auto_skip": "no"}).status_code == 422


def test_reduce_loud_sounds_changed_on_the_tv_starts_what_plays_again_only_when_it_changes(
    tv, home
):
    tv.post("play", {"rating_key": "101"})
    was = tv.poll("playing", 300)["play"]["play_id"]
    tv.post("settings", {"reduce_loud": False})
    assert tv.poll()["play"]["play_id"] == was
    tv.post("settings", {"reduce_loud": True})
    play = tv.poll()["play"]
    # No leveller here: a levelled stream is one that cannot be levelled.
    assert (play["play_id"] != was, play["start_s"], play["loud"]) == (True, 300, "unavailable")


def test_reduce_loud_sounds_changed_on_the_tv_answers_before_what_plays_starts_again(
    tv, home, conn, monkeypatch
):
    def restart_breaks(request, username):
        raise RuntimeError("restart")

    monkeypatch.setattr(tv_routes, "restart_for_loud", restart_breaks)
    # A restart that fails within the request turns the answer into a 500.
    tv.client = TestClient(tv.client.app, raise_server_exceptions=False)

    resp = tv.post("settings", {"reduce_loud": True})

    assert resp.status_code == 200
    assert resp.json()["reduce_loud"] is True


def test_an_empty_settings_post_changes_nothing_and_returns_the_current_values(tv, home, conn):
    tv.post("settings", {"auto_skip": False})
    resp = tv.post("settings", {})
    assert resp.json() == {
        "ok": True,
        "hdr_surround": True,
        "auto_skip": False,
        "reduce_loud": False,
        "loud_available": False,
    }
    assert track_choices.skips_on_tv(conn, "amy") is False


# ── type on your phone ──


def test_what_a_phone_types_reaches_the_tv_while_it_asks(tv, home, bob, clock):
    resp = bob.post(f"/api/tvs/{home}/search", json={"text": "dune"})
    assert (resp.status_code, resp.json()["error"]) == (409, "not_asked")
    tv.post("search-ask", {"on": True})
    assert _tv_of(bob, home)["search_asked"] is True
    assert bob.post(f"/api/tvs/{home}/search", json={"text": "dune"}).status_code == 200
    answer = tv.poll()
    assert (answer["search_asked"], answer["search_text"], answer["poll_ms"]) == (
        True,
        "dune",
        1000,
    )
    tv.post("search-ask", {"on": False})
    assert (tv.poll()["search_text"], tv.poll()["poll_ms"]) == (None, 1000)
    clock.now += 11
    assert (tv.poll()["search_text"], tv.poll()["poll_ms"]) == (None, 3000)


def test_a_phone_sees_the_words_typed_for_the_ask_so_far(tv, home, bob, clock):
    tv.post("search-ask", {"on": True})
    bob.post(f"/api/tvs/{home}/search", json={"text": "dune"})
    assert _tv_of(bob, home)["search_text"] == "dune"
    clock.now += 121
    assert _tv_of(bob, home)["search_text"] == ""


def test_the_phone_box_starts_with_the_words_typed_on_the_tv(tv, home, bob):
    tv.post("search-ask", {"on": True, "text": "the bl"})
    assert _tv_of(bob, home)["search_text"] == "the bl"
    assert tv.poll()["search_text"] == "the bl"
    resp = tv.post("search-ask", {"on": True, "text": "x" * 201})
    assert resp.status_code == 422


def test_words_typed_on_the_tv_while_it_asks_reach_its_phones_and_never_ask_anew(tv, home, bob):
    resp = tv.post("search-ask", {"on": True, "text": "dune", "typed": True})
    assert (resp.status_code, _tv_of(bob, home)["search_asked"]) == (409, False)
    tv.post("search-ask", {"on": True, "text": "du"})

    assert tv.post("search-ask", {"on": True, "text": "dune", "typed": True}).status_code == 200

    assert _tv_of(bob, home)["search_text"] == "dune"


def test_asking_phones_to_type_runs_out(tv, home, bob, clock):
    tv.post("search-ask", {"on": True})
    clock.now += 121
    assert tv.poll()["search_asked"] is False
    assert bob.post(f"/api/tvs/{home}/search", json={"text": "dune"}).status_code == 409


def test_only_the_tvs_people_type_into_it_and_only_so_much(tv, home, bob, person):
    tv.post("search-ask", {"on": True})
    assert bob.post(f"/api/tvs/{home}/search", json={"text": "x" * 201}).status_code == 422
    assert bob.post(f"/api/tvs/{home}/search", json={"text": "a\x00b"}).status_code == 422
    eve = person("eve")
    assert eve.post(f"/api/tvs/{home}/search", json={"text": "dune"}).status_code == 404


# ── pictures ──


def _img(tv, app, kind, ref, token_hash=None):
    held = repo.find_by_token(tv_routes.get_db(), token_hash or tv_routes.hash_token(tv.token))
    secret = app.state.config.secret_key
    key = tv_viewer.img_key(secret, held.token_hash, kind, ref)
    return f"/api/tv/device/img/{held.id}/{kind}/{ref}?k={key}"


def test_a_picture_is_served_to_its_tv_under_its_own_address_and_kept_a_day(
    tv, home, app, monkeypatch
):
    monkeypatch.setattr(PlexWatch, "fetch_image", lambda self, path: (b"jpeg", "image/jpeg"))
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    url = _img(tv, app, "plex", "101")
    resp = tv.client.get(url)
    assert (resp.status_code, resp.content) == (200, b"jpeg")
    assert resp.headers["Cache-Control"] == "public, max-age=86400, s-maxage=86400"
    assert tv.client.get(url.replace("/101?", "/102?")).status_code == 404
    assert tv.client.get(url.replace("/plex/", "/tmdb-w342/")).status_code == 404


def _with_thumb(get_item):
    def get(self, rating_key, **kwargs):
        item = get_item(self, rating_key, **kwargs)
        object.__setattr__(item, "thumb", "/library/metadata/1/thumb")
        return item

    return get


def test_a_pictures_address_dies_as_the_tv_is_paired_anew(tv, home, app, amy):
    url = _img(tv, app, "plex", "101")
    assert amy.delete(f"/api/tvs/{home}?everyone=0").status_code == 200
    tv.post("unpair")
    assert tv.client.get(url).json()["error"] == "not_found"


def test_a_pictures_address_dies_as_the_person_chosen_on_the_tv_leaves_it(
    tv, home, app, amy, monkeypatch
):
    monkeypatch.setattr(PlexWatch, "fetch_image", lambda self, path: (b"jpeg", "image/jpeg"))
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    url = _img(tv, app, "plex", "101")
    assert tv.client.get(url).status_code == 200
    assert amy.delete(f"/api/tvs/{home}?everyone=0").status_code == 200
    assert tv.client.get(url).json()["error"] == "not_found"


def test_a_tvs_posters_never_use_up_its_owners_phone_poster_limit(
    tv, home, app, monkeypatch, tmp_path
):
    monkeypatch.setattr(disk_cache, "_root", disk_cache._root)
    disk_cache.init(tmp_path)
    monkeypatch.setattr(PlexWatch, "fetch_image", lambda self, path: (b"jpeg", "image/jpeg"))
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    while browse_api._THUMB_LIMITER.check("amy"):
        pass
    assert tv.client.get(_img(tv, app, "plex", "101")).status_code == 200


def test_a_picture_plex_does_not_have_is_a_plain_404(tv, home, app):
    resp = tv.client.get(_img(tv, app, "plex", "999"))
    assert resp.status_code == 404 and not resp.content


# ── signing out everywhere ──


def test_signing_out_everywhere_unpairs_the_person_from_every_tv(app, tv, home, amy, bob, conn):
    alone = App(app)
    alone.pair(amy)
    grant_recent_reauth(conn, amy.cookies[HOST_SESSION_COOKIE], "amy")
    assert amy.post("/api/users/sessions/revoke-others").status_code == 200
    assert repo.people(conn, home) == ["bob"]
    assert repo.owned(conn, "amy") == []
    assert alone.post("poll").status_code == 404
    assert tv.post("settings", {"auto_skip": False}).json()["error"] == "viewer_gone"


def _told(tv) -> tuple[bool, bool, bool]:
    told = players.get_players().decodes(tv_routes.hash_token(tv.token))
    return told.hdr, told.eac3, told.ac3


def test_a_tv_switched_off_hdr_and_surround_is_sent_neither_whatever_its_page_says(tv, home):
    rich = {"hevc_ts": True, "main10": True, "hdr": True, "eac3": True, "ac3": True}
    tv.poll(decodes=rich)
    assert tv.poll()["hdr_surround"] is True

    resp = tv.post("settings", {"hdr_surround": False})

    assert (resp.status_code, resp.json()["hdr_surround"]) == (200, False)
    # At once, before the TV tells again; and as an older page goes on telling it all.
    assert _told(tv) == (False, False, False)
    assert tv.poll(decodes=rich)["hdr_surround"] is False
    assert _told(tv) == (False, False, False)
    tv.post("settings", {"hdr_surround": True})
    tv.poll(decodes=rich)
    assert _told(tv) == (True, True, True)


def test_a_claude_key_alone_offers_the_ai_when_claude_is_chosen(tv, home, conn):
    insert_settings(conn, ai_provider="anthropic", anthropic_api_key="sk-ant")
    assert tv.get("me").json()["capabilities"]["ai"] is True
