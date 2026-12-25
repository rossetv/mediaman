"""Tests for TVs paired with a code: pairing, the TV's polls, the remote, against a fake Plex."""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from types import SimpleNamespace

import defusedxml.ElementTree as ET
import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
from PIL import Image
from starlette.responses import Response

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import (
    create_user,
    delete_user,
    get_user_role,
    set_must_change_password,
)
from mediaman.domain.auth.session_store import (
    create_session,
    destroy_all_sessions_for,
    destroy_session,
)
from mediaman.domain.avatars import drawn, files
from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_stream import (
    IDLE_TIMEOUT_SECONDS,
    TV_IDLE_TIMEOUT_SECONDS,
    StreamGone,
    StreamManager,
)
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexItemNotFound,
    PlexUnavailable,
    PlexWatch,
)
from mediaman.domain.tv import codes, players
from mediaman.domain.tv.cast import tickets
from mediaman.domain.tv.cast.tickets import TICKET_SECONDS, TicketStore
from mediaman.domain.tv.codes import CODE_SECONDS, PairingCodes
from mediaman.domain.tv.players import HOLD_SECONDS, Players
from mediaman.platform.crypto import generate_tv_resume_ticket, validate_tv_resume_ticket
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import limiters
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import avatars, track_choices
from mediaman.web.repository import tv as repo
from mediaman.web.repository.track_choices import Defaults, set_defaults
from mediaman.web.repository.watch_progress import get_progress, save_progress
from mediaman.web.routes import poster
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes import tv_page as tv_page_routes
from mediaman.web.routes.watch import stream_api, tracks_api
from tests.unit.domain.avatars import photos
from tests.unit.web.test_cast import PLEX_URL, TOKEN, Clock, FakePlex

# Keys from 500 are episodes, from 300 in a library mediaman does not scan.
MOVIE = """<MediaContainer librarySectionID="{section}"><Video type="movie" ratingKey="{key}"
 title="Film" year="2024" duration="6000000">{media}</Video></MediaContainer>"""
EPISODE = """<MediaContainer librarySectionID="1"><Video type="episode" ratingKey="{key}"
 title="The Knife" grandparentTitle="Orchard" grandparentRatingKey="9" parentRatingKey="8"
 parentIndex="1" index="4" duration="2880000">{media}</Video></MediaContainer>"""
MEDIA = """<Media><Part id="7"><Stream id="11" streamType="1"/>
 <Stream id="21" streamType="2" selected="1" displayTitle="English"/>
 <Stream id="31" streamType="3" displayTitle="English"/></Part></Media>"""


#: A phone and a TV on one home network, and a public address that is not on it.
PHONE_AT = ("192.168.1.20", 50000)
TV_AT = ("192.168.1.30", 50000)
ELSEWHERE = ("9.9.9.9", 50000)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def plex(monkeypatch, clock) -> FakePlex:
    fake = FakePlex()
    monkeypatch.setattr(
        plex_stream,
        "resolve_safe_outbound_url",
        lambda url, **kwargs: (True, "plex-lan.example.test", ("203.0.113.5",)),
    )
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=fake, clock=clock)
    monkeypatch.setattr(plex_stream, "_manager", manager)
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock))
    monkeypatch.setattr(codes, "_codes", PairingCodes(clock=clock))
    monkeypatch.setattr(players, "_players", Players(clock=clock))

    def metadata(self, key, query=""):
        if key[0] not in "135":
            raise PlexItemNotFound("Item not found in Plex")
        section = "9" if key[0] == "3" else "1"
        text = EPISODE if key[0] == "5" else MOVIE
        root = ET.fromstring(text.format(key=key, section=section, media=MEDIA))
        return root, root[0]

    def next_episode(self, key):
        if int(key) >= 505:
            return None
        return PlexEpisode(str(int(key) + 1), 5, "Windfall", 2880, None, season_index=1)

    def previous_episode(self, key, current=None):
        if int(key) <= 501:
            return None
        return PlexEpisode(str(int(key) - 1), 3, "Seeds", 2880, None, season_index=1)

    monkeypatch.setattr(PlexWatch, "_metadata", metadata)
    monkeypatch.setattr(PlexWatch, "next_episode", next_episode)
    monkeypatch.setattr(PlexWatch, "previous_episode", previous_episode)
    return fake


class Inline(ThreadPoolExecutor):
    """Looks up at once, so that a test sees what follows."""

    def submit(self, fn, /, *args, **kwargs):
        done = super().submit(fn, *args, **kwargs)
        wait([done])
        return done


@pytest.fixture
def lookups(monkeypatch):
    with Inline(max_workers=1) as executor:
        monkeypatch.setattr(tv_routes, "_LOOKUPS", executor)
        yield


@pytest.fixture
def manager(plex) -> StreamManager:
    return plex_stream.get_stream_manager()


@pytest.fixture
def app(app_factory, conn, plex, lookups):
    for key, value in (
        ("plex_url", PLEX_URL),
        ("plex_token", TOKEN),
        ("plex_libraries", '["1"]'),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    return app_factory(
        tv_routes.router,
        stream_api.router,
        tracks_api.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def person(app, conn):
    def sign_in(name: str, role: str = "viewer") -> TestClient:
        if get_user_role(conn, name) is None:
            # A real password takes long to hash.
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, created_at, role)"
                " VALUES (?, 'x', '2026-01-01', ?)",
                (name, role),
            )
            conn.commit()
        client = TestClient(app, client=PHONE_AT)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return client

    return sign_in


@pytest.fixture
def amy(person):
    return person("amy")


@pytest.fixture
def bob(person):
    return person("bob")


class Tv:
    """A TV's page: what it holds, and the calls it makes."""

    def __init__(self, app, at=TV_AT) -> None:
        self.client = TestClient(app, client=at)
        self.token = "new"
        self.ack = 0

    def post(self, path, body=None, token=None):
        headers = {"X-TV-Token": token or self.token}
        return self.client.post(f"/api/tv/device/{path}", json=body or {}, headers=headers)

    def code(self) -> tuple[str, str]:
        asked = self.post("code").json()
        return asked["code"], asked["token"]

    def pair(self, person, **body) -> int:
        code, token = self.code()
        resp = person.post("/api/tvs/pair", json={"code": code, **body})
        assert resp.status_code == 200, resp.text
        # A TV someone joined goes on under the token it holds.
        if self.post("poll", token=token).json()["state"] == "joined":
            self.poll()
        else:
            self.token = token
        return resp.json()["tv"]["id"]

    def poll(self, state=None, position_s=0.0, played_s=0.0, **body) -> dict:
        if state is not None:
            playing = self.poll()["play"]["play_id"]
            body["report"] = {
                "play_id": playing,
                "state": state,
                "position_s": position_s,
                "played_s": played_s,
            }
        resp = self.post("poll", {"ack": self.ack, **body})
        assert resp.status_code == 200, resp.text
        answer = resp.json()
        self.ack = max([self.ack, *(c["id"] for c in answer["commands"])])
        self.kinds = [c["kind"] for c in answer["commands"]]
        return answer

    def ask(self, what, **body):
        playing = self.poll()["play"]["play_id"]
        return self.post("ask", {"play_id": playing, "what": what, **body})


@pytest.fixture
def tv(app) -> Tv:
    return Tv(app)


@pytest.fixture
def home(tv, amy):
    """Amy's TV: its id."""
    return tv.pair(amy)


def _play(person, tv_id, rating_key="101", **body):
    return person.post(f"/api/tvs/{tv_id}/play", json={"rating_key": rating_key, **body})


def _command(person, tv_id, kind, **body):
    return person.post(f"/api/tvs/{tv_id}/commands", json={"kind": kind, **body})


def _tv_of(person, tv_id) -> dict:
    resp = person.get(f"/api/tvs/{tv_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()["tv"]


def _stream_of(tv_token) -> tuple[str, str]:
    _, stream_id, user = players.get_players().stream(tv_routes.hash_token(tv_token))
    return stream_id, user


def _lives(manager, stream_id, user="amy") -> bool:
    try:
        manager.peek(stream_id, user)
    except StreamGone:
        return False
    return True


# ── pairing ──


def test_a_tv_is_paired_by_the_code_it_shows(tv, amy):
    code, token = tv.code()
    assert re.fullmatch("[0-9]{6}", code)
    pending = tv.post("poll", token=token).json()
    assert (pending["state"], pending["expires_in_s"]) == ("pairing", CODE_SECONDS)
    resp = amy.post(
        "/api/tvs/pair", json={"code": f"{code[:3]} {code[3:]}", "name": " Living  room"}
    )
    assert resp.json()["tv"]["name"] == "Living room"
    ready = tv.post("poll", token=token).json()
    assert (ready["state"], ready["name"], ready["owner"]) == ("ready", "Living room", "amy")
    assert [t["name"] for t in amy.get("/api/tvs").json()["tvs"]] == ["Living room"]


def test_a_code_pairs_once_and_not_after_five_minutes(tv, app, amy, bob, clock):
    code, _ = tv.code()
    assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 200
    late, token = Tv(app).code()
    clock.now += CODE_SECONDS
    for used in (code, late, "000", "x" * 6, "٠٠٠٠٠٠"):
        resp = bob.post("/api/tvs/pair", json={"code": used})
        assert (resp.status_code, resp.json()) == (404, {"ok": False, "error": "wrong_code"})
    assert tv.post("poll", token=token).status_code == 404


def test_a_code_the_tv_backs_out_of_no_longer_pairs(tv, home, bob):
    code, pending = tv.code()
    assert tv.post("code/drop", token=pending).json() == {"ok": True}
    resp = bob.post("/api/tvs/pair", json={"code": code})
    assert (resp.status_code, resp.json()) == (404, {"ok": False, "error": "wrong_code"})
    assert tv.post("poll", token=pending).status_code == 404


def test_only_the_token_given_with_a_code_drops_it(tv, app, home, bob):
    code, _ = tv.code()
    _, someone_else = Tv(app).code()
    for token in (tv.token, someone_else, "new"):
        assert tv.post("code/drop", token=token).status_code == 200
    assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200


def test_pairing_needs_a_session(tv):
    code, _ = tv.code()
    assert tv.client.post("/api/tvs/pair", json={"code": code}).status_code == 401


def test_a_person_cannot_go_on_guessing_codes(tv, amy, bob, app):
    for _ in range(10):
        assert amy.post("/api/tvs/pair", json={"code": "x"}).status_code == 404
    code, _ = tv.code()
    refused = amy.post("/api/tvs/pair", json={"code": code})
    assert (refused.status_code, refused.json()["error"]) == (429, "too_many_tries")
    assert int(refused.headers["retry-after"]) > 0
    assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200


def test_an_address_cannot_go_on_guessing_codes_under_many_names(person):
    for n in range(3):
        guesser = person(f"p{n}")
        for _ in range(10):
            guesser.post("/api/tvs/pair", json={"code": "x"})
    assert person("another").post("/api/tvs/pair", json={"code": "x"}).status_code == 429


def test_nobody_can_go_on_guessing_codes_from_many_addresses(person, monkeypatch):
    addresses = (f"203.{n // 250}.{n % 250}.1" for n in range(10_000))
    monkeypatch.setattr(tv_routes, "get_client_ip", lambda request: next(addresses))
    for n in range(10):
        guesser = person(f"p{n}")
        for _ in range(10):
            assert guesser.post("/api/tvs/pair", json={"code": "x"}).status_code == 404
    assert person("another").post("/api/tvs/pair", json={"code": "x"}).status_code == 429


def test_the_server_wide_wrong_code_limit_is_written_to_history_once(person, conn, monkeypatch):
    addresses = (f"203.{n // 250}.{n % 250}.1" for n in range(10_000))
    monkeypatch.setattr(tv_routes, "get_client_ip", lambda request: next(addresses))
    for n in range(10):
        guesser = person(f"p{n}")
        for _ in range(10):
            guesser.post("/api/tvs/pair", json={"code": "x"})
    for n in range(3):
        assert person(f"q{n}").post("/api/tvs/pair", json={"code": "x"}).status_code == 429
    rows = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:tv.pairing_locked'")
    assert len(rows.fetchall()) == 1


def test_the_server_wide_limit_tripping_again_after_it_cleared_is_written_again(
    person, conn, monkeypatch
):
    addresses = (f"203.{n // 250}.{n % 250}.1" for n in range(10_000))
    monkeypatch.setattr(tv_routes, "get_client_ip", lambda request: next(addresses))
    clock = [1000.0]
    monkeypatch.setattr(limiters, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def fill(prefix: str) -> None:
        for n in range(10):
            guesser = person(f"{prefix}{n}")
            for _ in range(10):
                guesser.post("/api/tvs/pair", json={"code": "x"})

    def refused(name: str) -> bool:
        return person(name).post("/api/tvs/pair", json={"code": "x"}).status_code == 429

    fill("a")
    # The first trip is met late, so its History line outlasts the wrong codes that caused it.
    clock[0] += 250
    assert refused("a-first")
    clock[0] += 60
    fill("b")
    assert refused("b-second")
    rows = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:tv.pairing_locked'")
    assert len(rows.fetchall()) == 2


def test_right_codes_count_towards_no_limit(app, amy):
    for _ in range(12):
        tv = Tv(app)
        tv_id = tv.pair(amy)
        assert amy.delete(f"/api/tvs/{tv_id}").status_code == 200


def test_an_address_cannot_go_on_asking_for_codes(tv):
    for _ in range(30):
        assert tv.post("code").status_code == 200
    assert tv.post("code").status_code == 429


def test_a_second_person_who_pairs_joins_without_unpairing_or_stopping_the_first(
    tv, home, amy, bob, manager
):
    _play(amy, home)
    tv.poll("playing", 70)
    stream_id, _ = _stream_of(tv.token)
    code, token = tv.code()
    resp = bob.post("/api/tvs/pair", json={"code": code, "name": "Bob's"})
    shown = resp.json()["tv"]
    assert (shown["id"], shown["name"], shown["people"]) == (home, "TV", ["amy", "bob"])
    assert tv.post("poll", token=token).json()["state"] == "joined"
    ready = tv.poll()
    assert (ready["owner"], ready["people"], ready["play"]["state"]) == (
        "amy",
        ["amy", "bob"],
        "playing",
    )
    assert _lives(manager, stream_id)
    for person in (amy, bob):
        assert [t["id"] for t in person.get("/api/tvs").json()["tvs"]] == [home]


def test_a_tv_that_holds_its_people_and_its_plays_details_is_sent_only_what_changed(
    tv, home, amy, bob
):
    _play(amy, home)
    full = tv.poll("playing", 70)
    marks = full["held"]
    again = tv.poll("playing", 71, held=marks)
    assert not {"name", "people", "avatars", "viewer"} & again.keys()
    # The play's own details stay with the TV; what moves each second comes every time.
    assert "title" not in again["play"] and "url" not in again["play"]
    assert again["play"]["play_id"] == full["play"]["play_id"]
    assert again["play"]["state"] == "playing"
    # A page from before it kept them says nothing, and is sent them every time.
    assert tv.poll("playing", 72)["people"] == ["amy"]
    code, token = tv.code()
    assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200
    tv.post("poll", token=token)
    joined = tv.poll("playing", 73, held=marks)
    assert joined["people"] == ["amy", "bob"] and "title" not in joined["play"]


def test_a_poll_from_a_newer_page_with_fields_this_server_does_not_know_is_still_answered(
    tv, home, amy
):
    _play(amy, home)
    playing = tv.poll()["play"]["play_id"]
    report = {"play_id": playing, "state": "playing", "position_s": 5, "later": 1}
    answer = tv.poll(report=report, held={"resume": "", "later": "x"}, later=True)
    assert answer["play"]["play_id"] == playing


def test_a_persons_own_tv_is_paired_again_without_a_question_under_its_name(tv, amy):
    tv.pair(amy, name="Bedroom")
    tv_id = tv.pair(amy)
    assert [(t["id"], t["name"]) for t in amy.get("/api/tvs").json()["tvs"]] == [(tv_id, "Bedroom")]


def test_a_film_started_as_someone_joins_the_tv_plays_on_it(tv, home, amy, bob, plex):
    code, token = tv.code()

    def join():
        plex.on_start = lambda: None
        assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200
        tv.post("poll", token=token)

    plex.on_start = join
    assert _play(amy, home).status_code == 200
    assert tv.poll()["play"]["by"] == "amy"


def test_a_persons_own_tv_paired_again_by_them_alone_is_paired_anew(tv, home, amy, plex):
    _play(amy, home)
    old = tv.token
    tv.pair(amy)
    assert tv.token != old
    assert tv.post("poll", token=old).status_code == 404
    assert tv.poll()["play"] is None


@pytest.mark.parametrize("name", ["", "  ", "x" * 41, "a\x07b"])
def test_a_name_nobody_could_read_is_refused(home, amy, name):
    assert amy.patch(f"/api/tvs/{home}", json={"name": name}).status_code == 422


def test_a_person_has_only_so_many_tvs(app, amy, monkeypatch):
    monkeypatch.setattr(tv_routes.repo, "MAX_TVS_PER_PERSON", 1)
    Tv(app).pair(amy)
    code, _ = Tv(app).code()
    assert amy.post("/api/tvs/pair", json={"code": code}).json()["error"] == "too_many_tvs"


def test_someone_who_must_change_their_password_pairs_nothing(tv, amy, conn):
    set_must_change_password(conn, "amy", True)
    code, token = tv.code()
    assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 404
    assert tv.post("poll", token=token).status_code == 404


def test_a_tv_that_polls_while_its_pairing_is_stored_still_waits(tv, amy, bob, monkeypatch):
    code, token = tv.code()
    store, seen = repo.pair, []

    def polled_first(conn, **kwargs):
        seen.append(tv.post("poll", token=token).json()["state"])
        seen.append(bob.post("/api/tvs/pair", json={"code": code}).status_code)
        return store(conn, **kwargs)

    monkeypatch.setattr(repo, "pair", polled_first)
    assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 200
    assert seen == ["pairing", 404]
    assert tv.post("poll", token=token).json()["owner"] == "amy"


def test_a_tv_paired_between_a_polls_two_looks_is_ready(tv, amy, monkeypatch):
    code, token = tv.code()
    find = repo.find_by_token

    def paired_after(conn, token_hash):
        found = find(conn, token_hash)
        monkeypatch.setattr(repo, "find_by_token", find)
        assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 200
        return found

    monkeypatch.setattr(repo, "find_by_token", paired_after)
    ready = tv.post("poll", token=token)
    assert (ready.status_code, ready.json().get("owner")) == (200, "amy")


def test_a_code_whose_pairing_could_not_be_stored_can_be_entered_again(tv, amy, monkeypatch):
    code, token = tv.code()
    store = repo.pair

    def locked(conn, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repo, "pair", locked)
    with pytest.raises(sqlite3.OperationalError):
        amy.post("/api/tvs/pair", json={"code": code})
    assert tv.post("poll", token=token).json()["state"] == "pairing"
    monkeypatch.setattr(repo, "pair", store)
    assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 200
    assert tv.post("poll", token=token).json()["state"] == "ready"


def test_a_code_stays_good_where_the_person_has_too_many_tvs_by_then(tv, amy, bob, monkeypatch):
    code, _ = tv.code()
    store = repo.pair

    def too_many(conn, **kwargs):
        raise repo.TooManyTvs

    monkeypatch.setattr(repo, "pair", too_many)
    assert amy.post("/api/tvs/pair", json={"code": code}).json()["error"] == "too_many_tvs"
    monkeypatch.setattr(repo, "pair", store)
    assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200


def test_a_pairing_that_cannot_be_read_back_is_not_stored(tv, amy, conn, monkeypatch):
    code, token = tv.code()

    def unreadable(conn, tv_id):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(repo, "find", unreadable)
        with pytest.raises(sqlite3.OperationalError):
            amy.post("/api/tvs/pair", json={"code": code})
    assert tv.post("poll", token=token).json()["state"] == "pairing"
    assert amy.post("/api/tvs/pair", json={"code": code}).status_code == 200
    (held,) = conn.execute("SELECT COUNT(*) FROM tvs").fetchone()
    assert held == 1


def test_pairing_needs_a_session_that_is_there_when_it_is_stored(tv, amy, conn):
    destroy_session(conn, amy.cookies[HOST_SESSION_COOKIE])
    with pytest.raises(repo.SessionEnded):
        repo.pair(
            conn,
            username="amy",
            session_hash=tv_routes.hash_token(amy.cookies[HOST_SESSION_COOKIE]),
            token_hash="hash",
            name=None,
            again=None,
            ip="",
            now=tv_routes.now_utc(),
        )
    assert repo.every(conn) == []


def test_pairing_needs_a_session_of_the_person_it_is_stored_for(tv, amy, bob, conn):
    with pytest.raises(repo.SessionEnded):
        repo.pair(
            conn,
            username="amy",
            session_hash=tv_routes.hash_token(bob.cookies[HOST_SESSION_COOKIE]),
            token_hash="hash",
            name=None,
            again=None,
            ip="",
            now=tv_routes.now_utc(),
        )


def test_a_code_stays_good_where_the_session_ended_before_it_was_stored(tv, amy, bob, monkeypatch):
    code, _ = tv.code()
    store = repo.pair

    def ended(conn, **kwargs):
        raise repo.SessionEnded

    monkeypatch.setattr(repo, "pair", ended)
    refused = amy.post("/api/tvs/pair", json={"code": code})
    assert (refused.status_code, refused.json()) == (401, {"detail": "Not authenticated"})
    monkeypatch.setattr(repo, "pair", store)
    assert bob.post("/api/tvs/pair", json={"code": code}).status_code == 200


def test_what_a_body_asks_for_is_done_for_a_session_that_is_still_there(app, tv, home, amy, conn):
    """Whatever was known of the session before the body had come."""
    _play(amy, home)
    play_id = tv.poll()["play"]["play_id"]
    app.dependency_overrides[get_current_user] = lambda: "amy"
    code, _ = tv.code()
    destroy_session(conn, amy.cookies[HOST_SESSION_COOKIE])
    for answer in (
        amy.post("/api/tvs/pair", json={"code": code}),
        _play(amy, home, "102"),
        _command(amy, home, "stop"),
        _command(amy, home, "again"),
        amy.patch(f"/api/tvs/{home}", json={"name": "Den"}),
    ):
        assert (answer.status_code, answer.json()) == (401, {"detail": "Not authenticated"})
    ready = tv.poll()
    assert (ready["play"]["play_id"], ready["name"]) == (play_id, "TV")


def test_signing_out_everywhere_while_a_film_starts_leaves_nothing_on(
    tv, home, amy, manager, monkeypatch
):
    read = PlexWatch._metadata

    def sign_out(self, key, query=""):
        monkeypatch.setattr(PlexWatch, "_metadata", read)
        destroy_all_sessions_for(get_db(), "amy")
        tv_routes.end_plays_of("amy")
        return read(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", sign_out)
    assert _play(amy, home).status_code == 401
    assert tv.poll()["play"] is None
    assert not manager._streams


def test_a_film_that_signing_out_everywhere_ended_as_it_began_is_refused_as_signed_out(
    tv, home, amy, manager, monkeypatch
):
    looks = repo.has_session

    def ended_first(conn, username, session_hash):
        monkeypatch.setattr(repo, "has_session", looks)
        destroy_all_sessions_for(conn, username)
        tv_routes.end_plays_of(username)
        return looks(conn, username, session_hash)

    monkeypatch.setattr(repo, "has_session", ended_first)
    refused = _play(amy, home)
    assert (refused.status_code, refused.json()) == (401, {"detail": "Not authenticated"})
    assert tv.poll()["play"] is None
    assert not manager._streams


def test_a_film_another_start_replaced_as_the_session_ended_is_refused_as_signed_out(
    tv, home, amy, conn, monkeypatch
):
    looks = repo.has_session

    def replaced_first(conn, username, session_hash):
        monkeypatch.setattr(repo, "has_session", looks)
        assert _play(amy, home, "102").status_code == 200
        return False

    monkeypatch.setattr(repo, "has_session", replaced_first)
    assert _play(amy, home).status_code == 401
    assert _tv_of(amy, home)["play"]["rating_key"] == "102"


def test_a_tv_that_passed_to_another_meanwhile_keeps_its_name(tv, home, amy, bob, conn, person):
    was = repo.find(conn, home)
    tv.pair(bob)
    assert amy.delete(f"/api/tvs/{home}").status_code == 200
    assert not repo.rename(conn, was, "Mine", username="amy")
    root = person("root", role="admin")
    assert not repo.rename(conn, was, "Root's", username="root")
    assert root.get("/api/tvs/all").json()["tvs"][0]["name"] == "TV"


def test_somebody_who_is_no_admin_by_then_renames_no_tv_of_anothers(home, bob, person, conn):
    held = repo.find(conn, home)
    person("root", role="admin")
    assert repo.rename(conn, held, "Den", username="root")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'root'")
    conn.commit()
    assert not repo.rename(conn, held, "Attic", username="root")
    assert repo.find(conn, home).name == "Den"


def test_a_tv_paired_anew_meanwhile_is_neither_paired_over_nor_removed(tv, home, amy, bob, conn):
    was = repo.find(conn, home)
    tv.pair(amy)
    now = repo.find(conn, home)
    assert not repo.remove(conn, was, actor="root", ip="")
    taken = repo.pair(
        conn,
        username="bob",
        session_hash=tv_routes.hash_token(bob.cookies[HOST_SESSION_COOKIE]),
        token_hash="other",
        name=None,
        again=was,
        ip="",
        now=tv_routes.now_utc(),
    )
    assert taken is None
    assert repo.find(conn, home) == now


def test_the_audit_log_says_which_tv_and_whose(tv, amy, bob, person, conn):
    home = tv.pair(amy, name="Den")
    tv.pair(bob, name="Attic")
    _play(amy, home)
    _play(bob, home, "102", confirm=True)
    root = person("root", role="admin")
    root.delete(f"/api/tvs/{home}/people/amy")
    root.delete(f"/api/tvs/{home}")
    rows = conn.execute("SELECT action, actor FROM audit_log ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [
        ("sec:tv.paired", "amy"),
        ("sec:tv.joined", "bob"),
        ("sec:tv.play_replaced", "bob"),
        ("sec:tv.left", "root"),
        ("sec:tv.unpaired", "root"),
    ]
    details = [r[0] for r in conn.execute("SELECT detail FROM audit_log ORDER BY id")]
    assert [json.loads(d[d.index("{") :]) for d in details] == [
        {"device": "Den", "user": "amy"},
        {"device": "Den", "user": "bob"},
        {"device": "Den", "user": "amy"},
        {"device": "Den", "user": "amy"},
        {"device": "Den", "user": "bob"},
    ]


# ── pairing from another network ──


@pytest.fixture
def mails(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(
        tv_routes, "mail_tv_paired", lambda user, **said: sent.append({"to": user, **said})
    )
    return sent


@pytest.fixture
def far(app) -> Tv:
    return Tv(app, at=ELSEWHERE)


def _send(person, code, route="pair", **body) -> tuple[int, dict]:
    path = "/api/tvs/pair" if route == "pair" else f"/api/tvs/pair/{route}"
    resp = person.post(path, json={"code": code, **body})
    return resp.status_code, resp.json()


def _shown(tv, token) -> str | None:
    return tv.post("poll", token=token).json()["match"]


def _other_than(number: str) -> str:
    return "11" if number != "11" else "12"


def test_on_one_network_a_code_alone_pairs_and_no_number_is_shown(tv, amy, mails):
    code, token = tv.code()
    assert _shown(tv, token) is None
    assert _send(amy, code, "open") == (
        200,
        {"ok": True, "match_needed": False, "expires_in_s": 300},
    )
    assert _shown(tv, token) is None
    assert _send(amy, code, match="47")[0] == 200
    assert [(m["to"], m["elsewhere"]) for m in mails] == [("amy", False)]


def test_from_another_network_a_code_alone_pairs_nothing(far, amy, conn, mails):
    code, token = far.code()
    assert _shown(far, token) is None
    status, said = _send(amy, code)
    assert (status, said["error"], said["expires_in_s"]) == (409, "match_needed", 300)
    assert repo.find_by_token(conn, tv_routes.hash_token(token)) is None
    assert re.fullmatch("[1-9][0-9]", _shown(far, token))
    assert mails == []


def test_the_number_the_tv_shows_pairs_it_and_the_phone_is_never_told_it(far, amy, mails):
    code, token = far.code()
    status, opened = _send(amy, code, "open")
    assert (status, opened) == (200, {"ok": True, "match_needed": True, "expires_in_s": 300})
    number = _shown(far, token)
    assert _send(amy, code, "open")[1] == opened
    assert _shown(far, token) == number
    status, paired = _send(amy, code, match=number)
    assert status == 200
    assert far.post("poll", token=token).json()["state"] == "ready"
    assert [(m["to"], m["elsewhere"], str(m["came_from"].address)) for m in mails] == [
        ("amy", True, "9.9.9.9")
    ]


@pytest.mark.parametrize("sent", ["another", "4", "abc", "\u0664\u0667", ""])
def test_a_wrong_number_pairs_nothing_and_ends_the_code(far, amy, mails, sent):
    code, token = far.code()
    _send(amy, code, "open")
    number = _shown(far, token)
    match = _other_than(number) if sent == "another" else sent
    assert _send(amy, code, match=match) == (409, {"ok": False, "error": "wrong_match"})
    ended = far.post("poll", token=token)
    assert (ended.status_code, ended.json()["why"]) == (404, "wrong")
    assert _send(amy, code, match=number)[0] == 404
    assert mails == []


def test_a_number_sent_before_the_tv_has_shown_one_is_wrong(far, amy):
    code, _ = far.code()
    assert _send(amy, code, match="47")[1]["error"] == "wrong_match"
    assert _send(amy, code)[0] == 404


def test_a_code_that_has_a_number_needs_it_from_the_tvs_own_network_too(tv, amy):
    code, token = tv.code()
    away = TestClient(amy.app, client=ELSEWHERE, cookies=amy.cookies)
    assert _send(away, code, "open")[1]["match_needed"] is True
    number = _shown(tv, token)
    assert _send(amy, code, "open")[1]["match_needed"] is True
    assert _send(amy, code)[1]["error"] == "match_needed"
    assert _send(amy, code, match=number)[0] == 200


def test_a_code_stopped_on_the_phone_pairs_nothing(far, amy, mails):
    code, token = far.code()
    assert _send(amy, code, "stop") == (200, {"ok": True})
    ended = far.post("poll", token=token)
    assert (ended.status_code, ended.json()["why"]) == (404, "stopped")
    assert _send(amy, code)[0] == 404
    assert mails == []


def test_a_number_runs_out_with_its_code(far, amy, clock):
    code, token = far.code()
    _send(amy, code, "open")
    number = _shown(far, token)
    clock.now += CODE_SECONDS
    assert _send(amy, code, match=number)[1]["error"] == "wrong_code"
    assert "why" not in far.post("poll", token=token).json()


@pytest.mark.parametrize("route", ["open", "stop"])
def test_unknown_codes_opened_or_stopped_count_as_guesses(tv, amy, route):
    for _ in range(10):
        assert _send(amy, "x", route)[1]["error"] == "wrong_code"
    code, _ = tv.code()
    assert _send(amy, code, route)[1]["error"] == "too_many_tries"
    assert _send(amy, code)[1]["error"] == "too_many_tries"


def test_a_wrong_number_counts_as_a_guess_and_asking_for_one_does_not(app, amy):
    for _ in range(12):
        assert _send(amy, Tv(app, at=ELSEWHERE).code()[0])[1]["error"] == "match_needed"
    for _ in range(10):
        assert _send(amy, Tv(app, at=ELSEWHERE).code()[0], match="x")[1]["error"] == "wrong_match"
    assert _send(amy, Tv(app).code()[0])[1]["error"] == "too_many_tries"


def test_opening_a_code_says_there_are_too_many_tvs_before_a_number_is_asked(
    app, far, amy, monkeypatch
):
    monkeypatch.setattr(tv_routes.repo, "MAX_TVS_PER_PERSON", 1)
    Tv(app).pair(amy)
    code, token = far.code()
    assert _send(amy, code, "open")[1]["error"] == "too_many_tvs"
    assert _shown(far, token) is None


def test_each_person_who_joins_a_tv_is_told_and_pairing_it_again_tells_nobody(tv, amy, bob, mails):
    tv.pair(amy)
    tv.pair(amy)
    tv.pair(bob)
    assert [m["to"] for m in mails] == ["amy", "bob"]


def test_the_mail_hears_of_the_name_given_after_pairing_while_the_tv_is_still_theirs(
    tv, amy, mails
):
    paired = tv.pair(amy)
    name = mails[0]["name"]
    assert name() is None
    assert amy.patch(f"/api/tvs/{paired}", json={"name": "Den"}).status_code == 200
    assert name() == "Den"
    assert amy.delete(f"/api/tvs/{paired}").status_code == 200
    assert name() is None


def test_the_mail_has_at_once_a_name_the_tv_was_paired_or_joined_with(tv, amy, bob, mails):
    tv.pair(amy, name="Den")
    tv.pair(bob)
    assert [m["name"]() for m in mails] == ["Den", "Den"]


def test_a_tv_already_paired_stays_paired_from_anywhere(tv, home):
    tv.client = TestClient(tv.client.app, client=ELSEWHERE)
    assert tv.poll()["state"] == "ready"


# ── one TV, several people ──


@pytest.fixture
def shared(tv, home, bob):
    """Amy's TV, which Bob joined: its id."""
    tv.pair(bob)
    return home


def test_either_person_steers_what_the_other_started(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70)
    assert _command(bob, shared, "pause").status_code == 200
    assert _command(bob, shared, "seek", position_s=300).status_code == 200
    tv.poll()
    assert tv.kinds == ["pause", "seek"]
    tv.poll("paused", 300)
    hers, his = _tv_of(amy, shared)["play"], _tv_of(bob, shared)["play"]
    assert (hers["by"], hers["mine"], hers["paused_by"]) == ("amy", True, "bob")
    assert (his["by"], his["mine"], his["paused_by"]) == ("amy", False, None)
    assert _command(bob, shared, "stop").status_code == 200
    assert tv.poll()["play"] is None
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 300
    assert get_progress(conn, "bob", ["101"]) == {}


def test_whoever_started_a_film_is_told_who_else_stopped_it_and_nobody_else(tv, shared, amy, bob):
    _play(amy, shared)
    tv.poll("playing", 70)
    _command(bob, shared, "stop")
    assert _tv_of(amy, shared)["last"]["stopped_by"] == "bob"
    assert _tv_of(bob, shared)["last"]["stopped_by"] is None
    _play(amy, shared)
    tv.poll("playing", 70)
    _command(amy, shared, "stop")
    assert _tv_of(amy, shared)["last"]["stopped_by"] is None


def test_both_people_steer_at_the_same_moment(tv, shared, amy, bob):
    _play(amy, shared)
    tv.poll("playing", 70)
    with ThreadPoolExecutor(2) as pool:
        asked = [
            pool.submit(_command, amy, shared, "volume", level=0.5),
            pool.submit(_command, bob, shared, "seek", position_s=200),
        ]
    assert [a.result().status_code for a in asked] == [200, 200]
    tv.poll()
    assert sorted(tv.kinds) == ["seek", "volume"]


def test_who_paused_it_is_forgotten_once_it_plays_again(tv, shared, amy, bob):
    _play(amy, shared)
    tv.poll("playing", 70)
    _command(bob, shared, "pause")
    tv.poll("paused", 70)
    tv.poll("playing", 70)
    tv.poll("paused", 75)
    assert _tv_of(amy, shared)["play"]["paused_by"] is None


def test_the_next_episode_the_other_asks_for_goes_on_as_the_starters(tv, shared, amy, bob):
    _play(amy, shared, "501")
    assert _command(bob, shared, "next").status_code == 200
    play = _tv_of(bob, shared)["play"]
    assert (play["rating_key"], play["by"]) == ("502", "amy")
    assert _stream_of(tv.token)[1] == "amy"


def test_starting_over_the_others_film_asks_first_by_name(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70)
    asked = _play(bob, shared, "102")
    assert (asked.status_code, asked.json()) == (
        409,
        {
            "ok": False,
            "error": "in_use",
            "playing": True,
            "by": "amy",
            "title": "Film",
            "together": [],
        },
    )
    assert _tv_of(bob, shared)["play"]["rating_key"] == "101"
    assert _play(bob, shared, "102", confirm=True).status_code == 200
    play = _tv_of(bob, shared)["play"]
    assert (play["rating_key"], play["by"], play["mine"]) == ("102", "bob", True)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 70
    assert _tv_of(amy, shared)["play"]["mine"] is False


def test_starting_over_ones_own_film_asks_nothing(tv, shared, amy):
    _play(amy, shared)
    tv.poll("playing", 70)
    assert _play(amy, shared, "102").status_code == 200


@pytest.mark.parametrize(("starter", "plays_on"), [("amy", True), ("bob", False)])
def test_a_person_who_unpairs_leaves_the_others_the_tv_and_ends_only_their_own_film(
    tv, shared, amy, bob, starter, plays_on
):
    _play({"amy": amy, "bob": bob}[starter], shared)
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    assert (tv.poll()["play"] is not None) == plays_on
    assert tv.poll()["people"] == ["amy"]
    assert bob.get(f"/api/tvs/{shared}").status_code == 410
    assert _tv_of(amy, shared)["people"] == ["amy"]


def test_the_tv_unpairs_itself_for_everyone(tv, shared, amy, bob):
    assert tv.post("unpair").status_code == 200
    assert amy.get("/api/tvs").json()["tvs"] == bob.get("/api/tvs").json()["tvs"] == []


def test_an_admin_unpairs_one_person_and_only_an_admin_may(tv, shared, amy, bob, person):
    root = person("root", role="admin")
    assert amy.delete(f"/api/tvs/{shared}/people/bob").status_code == 403
    assert root.delete(f"/api/tvs/{shared}/people/carol").status_code == 404
    assert root.delete(f"/api/tvs/{shared}/people/bob").status_code == 200
    (listed,) = root.get("/api/tvs/all").json()["tvs"]
    assert listed["people"] == ["amy"]
    assert tv.poll()["people"] == ["amy"]
    assert root.delete(f"/api/tvs/{shared}/people/amy").status_code == 200
    assert tv.post("poll").status_code == 404


@pytest.mark.parametrize("end", ["must_change", "removed"])
def test_a_password_change_or_removal_unpairs_only_that_person(tv, shared, amy, bob, conn, end):
    _play(bob, shared)
    if end == "must_change":
        set_must_change_password(conn, "amy", True)
    else:
        create_user(conn, "root", "password1234", enforce_policy=False)
        (user_id,) = conn.execute("SELECT id FROM admin_users WHERE username='amy'").fetchone()
        assert delete_user(conn, user_id, "root")
    ready = tv.poll()
    assert (ready["owner"], ready["people"], ready["play"]["by"]) == ("bob", ["bob"], "bob")


@pytest.mark.parametrize("what", ["next", "again", "subtitles"])
def test_the_film_of_someone_no_longer_paired_goes_on_for_nobody(tv, shared, amy, bob, conn, what):
    _play(amy, shared, "501")
    tv.poll("playing", 70)
    conn.execute("UPDATE admin_users SET password_hash = 'other' WHERE username = 'amy'")
    conn.commit()
    asked = _command(bob, shared, what, subtitle="off")
    assert asked.status_code == 409
    assert tv.poll()["play"] is None


def test_a_viewer_leaves_a_shared_tv_and_cannot_unpair_it_for_everyone(tv, shared, amy, bob):
    assert bob.delete(f"/api/tvs/{shared}?everyone=1").status_code == 403
    assert tv.poll()["people"] == ["amy", "bob"]


def test_a_viewer_whose_second_leave_races_another_does_not_unpair_the_tv(
    tv, shared, amy, bob, conn, monkeypatch
):
    stale = repo.find(conn, shared)
    assert stale is not None
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    # The racing request read the TV while Bob was still one of its people.
    monkeypatch.setattr(tv_routes, "_own_or_admins", lambda _username, _tv_id: stale)

    assert bob.delete(f"/api/tvs/{shared}").status_code == 200

    assert repo.find(conn, shared) is not None
    assert repo.people(conn, shared) == ["amy"]


def test_an_admin_unpairs_a_shared_tv_for_everyone(tv, shared, amy, bob, person):
    root = person("root", role="admin")
    assert root.delete(f"/api/tvs/{shared}?everyone=1").status_code == 200
    assert tv.post("poll").status_code == 404


def test_the_others_are_told_who_stopped_a_film_even_their_own(tv, shared, amy, bob):
    _play(amy, shared)
    tv.poll("playing", 70)
    _command(amy, shared, "stop")
    assert _tv_of(bob, shared)["last"]["stopped_by"] == "amy"


def test_leaving_while_ones_film_plays_counts_as_stopping_it(tv, shared, amy, bob):
    _play(bob, shared)
    tv.poll("playing", 70)
    bob.delete(f"/api/tvs/{shared}")
    assert _tv_of(amy, shared)["last"]["stopped_by"] == "bob"


def test_who_stopped_started_or_removed_is_said_in_these_fields(tv, shared, amy, bob, person):
    _play(amy, shared)
    tv.poll("playing", 70)
    _play(bob, shared, "102", confirm=True)
    hers, his = _tv_of(amy, shared)["play"], _tv_of(bob, shared)["play"]
    assert (hers["started_by"], hers["replaced"]) == ("bob", {"title": "Film", "place_kept": True})
    assert (his["started_by"], his["replaced"]) == (None, None)
    tv.poll("playing", 10)
    _command(amy, shared, "stop")
    hers, his = _tv_of(amy, shared)["last"], _tv_of(bob, shared)["last"]
    assert (hers["stopped_by"], hers["mine"], his["stopped_by"], his["mine"]) == (
        None,
        False,
        "amy",
        True,
    )
    _play(bob, shared)
    root = person("root", role="admin")
    root.delete(f"/api/tvs/{shared}/people/bob")
    removed = bob.get(f"/api/tvs/{shared}")
    assert (removed.status_code, removed.json()) == (
        410,
        {
            "ok": False,
            "error": "removed",
            "reason": "removed",
            "by": "root",
            "tv": "TV",
            "stopped": "Film",
        },
    )
    assert _tv_of(amy, shared)["last"]["stopped_by"] == "root"
    tv.pair(bob)
    bob.delete(f"/api/tvs/{shared}")
    left = bob.post(f"/api/tvs/{shared}/commands", json={"kind": "stop"})
    assert (left.status_code, left.json()) == (
        410,
        {"ok": False, "error": "left", "reason": "left", "by": None, "tv": "TV", "stopped": None},
    )


# ── what ends a pairing ──


def _unpair(amy, tv, conn, tv_id):
    assert amy.delete(f"/api/tvs/{tv_id}").status_code == 200


def _tv_unpairs(amy, tv, conn, tv_id):
    assert tv.post("unpair").status_code == 200


def _user_removed(amy, tv, conn, tv_id):
    create_user(conn, "root", "password1234", enforce_policy=False)
    (user_id,) = conn.execute("SELECT id FROM admin_users WHERE username='amy'").fetchone()
    assert delete_user(conn, user_id, "root")


def _must_change(amy, tv, conn, tv_id):
    set_must_change_password(conn, "amy", True)
    set_must_change_password(conn, "amy", False)


@pytest.mark.parametrize("end", [_unpair, _tv_unpairs, _user_removed, _must_change])
def test_a_tv_that_is_no_longer_paired_is_answered_as_a_stranger(tv, home, amy, conn, manager, end):
    _play(amy, home)
    stream_id, _ = _stream_of(tv.token)
    end(amy, tv, conn, home)
    stranger = tv.post("poll", token="x" * 43)
    assert stranger.status_code == 404
    for path, body in (("poll", {}), ("ask", {"play_id": "x", "what": "stop"})):
        refused = tv.post(path, body)
        assert (refused.status_code, refused.content) == (404, stranger.content)
        assert refused.headers == stranger.headers
    manager.reap()
    assert not _lives(manager, stream_id)


def test_the_phones_sign_out_leaves_the_tv_playing_and_signing_out_everywhere_ends_it(
    tv, home, amy, conn, manager
):
    _play(amy, home)
    stream_id, _ = _stream_of(tv.token)
    destroy_session(conn, amy.cookies[HOST_SESSION_COOKIE])
    manager.reap()
    assert tv.poll("playing", 70)["play"]["state"] == "playing"
    assert _lives(manager, stream_id)
    tv_routes.end_plays_of("amy")
    answer = tv.poll()
    assert (answer["state"], answer["play"]) == ("ready", None)
    assert not _lives(manager, stream_id)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 70


# ── the TV's token and what it opens ──


def test_a_tvs_token_is_no_session(tv, home, app):
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, tv.token)
    assert client.get("/api/tvs").status_code == 401
    headers = {"X-TV-Token": tv.token, "Authorization": f"Bearer {tv.token}"}
    assert TestClient(app).get(f"/api/tvs/{home}", headers=headers).status_code == 401
    assert TestClient(app).post("/api/watch/stream", headers=headers).status_code == 401


def test_a_session_is_no_tvs_token(home, amy):
    assert amy.post("/api/tv/device/poll", json={}).status_code == 404
    assert amy.post("/api/tv/device/code", json={}).status_code == 404


def test_neither_the_token_nor_the_code_is_in_the_database_or_the_log(tv, amy, conn, caplog):
    caplog.set_level(logging.DEBUG)
    code, token = tv.code()
    amy.post("/api/tvs/pair", json={"code": code})
    tv.token = token
    tv.poll()
    tv_id = amy.get("/api/tvs").json()["tvs"][0]["id"]
    _play(amy, tv_id)
    url = tv.poll()["play"]["url"]
    for kept in ("\n".join(conn.iterdump()), caplog.text):
        assert token not in kept
        assert url.split("/")[3] not in kept
    assert code not in "\n".join(conn.iterdump())


def test_an_address_that_goes_on_failing_is_turned_away_and_a_paired_tv_is_not(tv, home):
    for _ in range(60):
        assert tv.post("poll", token="x" * 43).status_code == 404
    assert tv.post("poll", token="x" * 43).status_code == 429
    assert tv.post("poll").status_code == 200


def test_a_tv_that_polls_without_pause_is_held_back(tv, home):
    _, waiting = tv.code()
    for _ in range(149):
        assert tv.post("poll").status_code == 200
        assert tv.post("poll", token=waiting).status_code == 200
    assert tv.post("poll", token=waiting).status_code == 200
    assert tv.post("poll").status_code == 429
    assert tv.post("poll", token=waiting).status_code == 429


def test_a_body_larger_than_any_there_is_is_refused(tv, home):
    padded = '{"ack": 0' + " " * 17000 + "}"
    headers = {"X-TV-Token": tv.token}
    resp = tv.client.post("/api/tv/device/poll", content=padded, headers=headers)
    assert resp.status_code == 422


@pytest.mark.parametrize("failing", ["save", "end"])
def test_one_play_that_cannot_be_ended_well_keeps_no_other_from_it(
    app, tv, home, amy, bob, manager, conn, monkeypatch, caplog, failing
):
    other = Tv(app)
    other_id = other.pair(bob)
    for who, page, tv_id in ((amy, tv, home), (bob, other, other_id)):
        _play(who, tv_id)
        page.poll("playing", 70)
    (mine, _), (others, _) = _stream_of(tv.token), _stream_of(other.token)
    save, end = tv_routes._save, manager.end

    def broken_save(stream, user, *place):
        if user == "amy":
            raise KeyError("broken")
        return save(stream, user, *place)

    def broken_end(stream_id, user):
        if user == "amy":
            raise RuntimeError("broken")
        end(stream_id, user)

    if failing == "save":
        monkeypatch.setattr(tv_routes, "_save", broken_save)
    else:
        monkeypatch.setattr(manager, "end", broken_end)
    players.get_players().end_plays_of("amy")
    players.get_players().end_plays_of("bob")
    tv_routes._carry_out(players.get_players())
    assert not _lives(manager, others, "bob")
    assert get_progress(conn, "bob", ["101"])["101"].position_s == 70
    if failing == "save":
        assert not _lives(manager, mine)
    assert "tv: could not" in caplog.text


# ── whose a TV is ──


def _made_again(conn, name):
    conn.execute("DELETE FROM admin_users WHERE username = ?", (name,))
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES (?, 'x', '2026-01-01', 'viewer')",
        (name,),
    )
    conn.commit()


def test_a_person_made_again_under_a_name_is_told_nothing_of_the_earlier_one(
    tv, home, amy, person, conn
):
    _play(amy, home)
    tv.poll("playing", 70)
    amy.delete(f"/api/tvs/{home}")
    assert amy.get(f"/api/tvs/{home}").status_code == 410
    _made_again(conn, "amy")
    answer = person("amy").get(f"/api/tvs/{home}")
    assert (answer.status_code, answer.json()) == (404, {"ok": False, "error": "not_found"})


def test_a_place_left_by_an_earlier_person_of_the_name_is_not_the_later_ones(
    tv, home, amy, manager, conn
):
    _play(amy, home)
    tv.poll("playing", 70)
    _made_again(conn, "amy")
    manager.reap()
    assert get_progress(conn, "amy", ["101"]) == {}


def test_another_persons_tv_is_as_one_that_never_was(home, bob):
    for tv_id in (home, 999):
        answers = [
            bob.get(f"/api/tvs/{tv_id}"),
            bob.patch(f"/api/tvs/{tv_id}", json={"name": "Mine"}),
            bob.delete(f"/api/tvs/{tv_id}"),
            _play(bob, tv_id),
            _command(bob, tv_id, "stop"),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [
            (404, {"ok": False, "error": "not_found"})
        ] * len(answers)


def test_an_admin_sees_renames_and_removes_every_tv_but_plays_on_none(
    tv, home, amy, bob, person, conn
):
    root = person("root", role="admin")
    _play(amy, home)
    (listed,) = root.get("/api/tvs/all").json()["tvs"]
    assert (listed["owner"], listed["playing"], listed["on"]) == ("amy", True, True)
    assert "Film" not in root.get("/api/tvs/all").text
    assert bob.get("/api/tvs/all").status_code == 403
    assert root.get(f"/api/tvs/{home}").status_code == 404
    assert _play(root, home).status_code == 404
    assert _command(root, home, "stop").status_code == 404
    assert root.patch(f"/api/tvs/{home}", json={"name": "Den"}).status_code == 200
    assert amy.get("/api/tvs").json()["tvs"][0]["name"] == "Den"
    assert root.delete(f"/api/tvs/{home}").status_code == 200
    assert tv.post("poll").status_code == 404
    assert amy.get(f"/api/tvs/{home}").json()["error"] == "unpaired"


def test_an_id_no_tv_can_have_is_refused(home, amy):
    for tv_id in ("0", "-1", "9" * 30, "x"):
        assert amy.get(f"/api/tvs/{tv_id}").status_code == 422


# ── playing ──


def test_the_tv_is_given_the_owners_stream_and_the_remote_is_not_given_the_ticket(
    tv, home, amy, manager
):
    resp = _play(amy, home, "501", position_s=120)
    assert resp.status_code == 200, resp.text
    play = tv.poll()["play"]
    assert play["url"].startswith("/api/cast/")
    assert (play["title"], play["season"], play["episode"], play["episode_title"]) == (
        "Orchard",
        1,
        4,
        "The Knife",
    )
    assert (play["start_s"], play["duration_s"]) == (120, 2880)
    assert play["next"] == {"rating_key": "502", "season": 1, "episode": 5, "title": "Windfall"}
    stream_id, user = _stream_of(tv.token)
    assert user == "amy"
    assert _lives(manager, stream_id)
    ticket = play["url"].split("/")[3]
    for text in (resp.text, amy.get("/api/tvs").text, amy.get(f"/api/tvs/{home}").text):
        assert ticket not in text
    shown = _tv_of(amy, home)
    assert (shown["play"]["subtitle"], shown["play"]["subtitle_tracks"][0]["id"]) == (None, "31")
    # The remote shows which audio plays, as it does the subtitles.
    assert shown["play"]["audio"] == shown["play"]["audio_tracks"][0]["id"]


@pytest.mark.parametrize(("key", "show_ref"), [("501", "show-9"), ("101", None)])
def test_an_episodes_play_names_its_show_and_a_films_names_none(tv, home, amy, key, show_ref):
    assert _play(amy, home, key).status_code == 200
    assert tv.poll()["play"]["show_ref"] == show_ref


def test_a_title_goes_on_from_the_place_the_person_left_it(tv, home, amy, conn):
    save_progress(
        conn,
        username="amy",
        rating_key="101",
        media_item_id="101",
        show_rating_key=None,
        position_s=600,
        duration_s=6000,
        played_s=0,
        now=tv_routes.now_utc(),
    )
    _play(amy, home)
    assert tv.poll()["play"]["start_s"] == 600


@pytest.mark.parametrize("key", ["301", "201"])
def test_only_what_the_person_could_watch_plays(tv, home, amy, key):
    _play(amy, home)
    tv.poll("playing", 70)
    assert _play(amy, home, key).status_code == 404
    assert tv.poll()["play"]["state"] == "playing", "a start that was refused stops nothing"


def test_nothing_starts_on_a_tv_that_does_not_answer(tv, home, amy, clock, plex):
    clock.now += 11
    resp = _play(amy, home)
    assert (resp.status_code, resp.json()["error"]) == (409, "tv_off")
    assert plex.calls == []


def test_a_tv_counts_among_the_three_screens(tv, home, amy):
    for key in ("102", "103", "104"):
        amy.post("/api/watch/stream", json={"rating_key": key, "quality": "best"})
    resp = _play(amy, home)
    assert (resp.status_code, resp.json()["error"]) == (429, "too_many_streams")
    play = tv.poll()["play"]
    assert (play["state"], play["error"]) == ("failed", "too_many_streams")


def test_what_plays_on_the_tv_makes_room_for_what_plays_next(tv, home, amy, manager):
    for key in ("102", "103"):
        amy.post("/api/watch/stream", json={"rating_key": key, "quality": "best"})
    _play(amy, home)
    first, _ = _stream_of(tv.token)
    assert _play(amy, home, "105").status_code == 200
    assert not _lives(manager, first)


def test_a_file_plex_cannot_play_is_told_to_both_as_such(tv, home, amy, plex):
    plex.refusal = 'generalDecisionCode="2000" transcodeDecisionCode="2003"'
    resp = _play(amy, home)
    assert (resp.status_code, resp.json()["error"]) == (422, "unplayable")
    assert tv.poll()["play"]["error"] == "unplayable"


def test_a_start_plex_fails_is_told_to_both(tv, home, amy, plex):
    plex.reads_fail = True
    resp = _play(amy, home)
    assert (resp.status_code, resp.json()["error"]) == (502, "unreachable")
    assert tv.poll()["play"]["error"] == "unreachable"
    plex.reads_fail = False
    assert tv.ask("again").status_code == 200
    assert tv.poll()["play"]["state"] == "loading"


def test_the_place_is_saved_as_the_persons_own(tv, home, amy, conn, clock):
    _play(amy, home)
    clock.now += 11
    tv.poll()
    tv.poll("playing", 400, 10)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 400
    tv.poll("paused", 405, 15)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 405
    tv.poll("playing", 410, 20)
    _command(amy, home, "stop")
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 410


def test_a_stop_from_the_tv_saves_where_the_tv_stopped_not_its_last_poll(tv, home, amy, conn):
    _play(amy, home)
    playing = tv.poll()["play"]["play_id"]
    tv.poll("playing", 27, 27)
    # Stopped between polls, past where a title offers Resume.
    report = {"play_id": playing, "state": "paused", "position_s": 31, "played_s": 31}
    assert tv.ask("stop", report=report).status_code == 200
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 31


def test_a_stop_of_mediaman_keeps_the_place_of_what_plays(tv, home, amy, conn):
    _play(amy, home, position_s=200)
    tv.poll("playing", 207, 7)
    assert get_progress(conn, "amy", ["101"]) == {}
    tv_routes.save_places()
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 207


def test_a_place_that_cannot_be_saved_in_time_does_not_hold_a_stop(tv, home, amy, monkeypatch):
    _play(amy, home)
    tv.poll("playing", 70)
    entered, told, waited = threading.Event(), threading.Event(), []

    def hangs(*args):
        entered.set()
        waited.append(told.wait(10))

    monkeypatch.setattr(tv_routes, "_save", hangs)
    tv_routes.save_places(budget=0.01)
    # Back before the save it began has ended, however slowly that thread came to it.
    assert entered.wait(10) and waited == []
    told.set()


def test_both_screens_can_tell_that_mediaman_restarted(tv, home, amy, monkeypatch, clock):
    _play(amy, home)
    before = tv.poll()["boot"]
    assert tv.poll()["boot"] == _tv_of(amy, home)["boot"] == before
    monkeypatch.setattr(players, "_players", Players(clock=clock))
    after = tv.poll()
    assert (after["play"], after["boot"] != before) == (None, True)
    assert _tv_of(amy, home)["boot"] == after["boot"]


def _start_anew(monkeypatch, plex, clock) -> None:
    """A new run of mediaman on the same database: nothing held in memory, and Plex tidied as a
    start does."""
    monkeypatch.setattr(players, "_players", Players(clock=clock))
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock))
    fresh = StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock)
    monkeypatch.setattr(plex_stream, "_manager", fresh)
    fresh.put_back_held()
    fresh.tidy_orphans()


def _restart(monkeypatch, plex, clock) -> None:
    """mediaman stops as a deploy stops it, saving places and ending streams, and starts anew."""
    tv_routes.save_places()
    plex_stream.get_stream_manager().stop_all()
    _start_anew(monkeypatch, plex, clock)


class Killed(Exception):
    """mediaman stopped dead, as by SIGKILL."""


def kill_as_plex_decides(monkeypatch, plex, clock, tv) -> dict:
    """At the next start, mediaman is killed as Plex decides on it, the TV having polled
    meanwhile: what the TV was last told, under "answer", once it has happened."""
    told: dict = {}
    real = tv_routes._start_cast

    def killed(*args, **kwargs):
        told["answer"] = tv.poll()
        monkeypatch.setattr(tv_routes, "_start_cast", real)
        _start_anew(monkeypatch, plex, clock)
        raise Killed

    monkeypatch.setattr(tv_routes, "_start_cast", killed)
    return told


def _resume(tv, ticket, **body):
    return tv.post("ask", {"play_id": "gone", "what": "resume", "ticket": ticket, **body})


def test_after_a_restart_the_tv_goes_on_with_the_same_title_where_it_got_to(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, position_s=200)
    ticket = tv.poll("playing", 900, 700)["resume"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _resume(tv, ticket, position_s=903).status_code == 200
    play = tv.poll()["play"]
    assert (play["by"], play["start_s"], play["paused"]) == ("amy", 903, False)
    assert play["url"] and _tv_of(amy, home)["play"]["rating_key"] == "101"


def test_a_tv_that_holds_its_ticket_is_sent_it_again_only_as_the_play_moves_on(
    tv, home, amy, clock
):
    _play(amy, home, position_s=200)
    first = tv.poll("playing", 200, 0)
    mark = first["held"]["resume"]
    held = tv.poll("playing", 201, 1, held={"resume": mark})
    assert "resume" not in held and held["held"]["resume"] == mark
    # A page from before it kept its ticket says nothing of it, and is sent it every time.
    assert tv.poll("playing", 202, 2)["resume"]
    # A jump, a pause, or time going by is a ticket of its own.
    assert tv.poll("playing", 290, 3, held={"resume": mark})["resume"]
    mark = tv.poll("playing", 290, 3)["held"]["resume"]
    assert tv.poll("paused", 290, 3, held={"resume": mark})["resume"]
    mark = tv.poll("paused", 290, 3)["held"]["resume"]
    clock.now += 31
    assert tv.poll("paused", 290, 3, held={"resume": mark})["resume"]


def test_a_ticket_held_through_polls_that_left_it_out_picks_up_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, position_s=200)
    answer = tv.poll("playing", 900, 700)
    ticket, mark = answer["resume"], answer["held"]["resume"]
    for second in range(1, 15):
        clock.now += 1
        assert "resume" not in tv.poll("playing", 900 + second, 700, held={"resume": mark})
    _restart(monkeypatch, plex, clock)
    assert tv.poll(held={"resume": mark})["play"] is None
    assert _resume(tv, ticket, position_s=914).status_code == 200
    play = tv.poll()["play"]
    assert (play["by"], play["start_s"], play["paused"]) == ("amy", 914, False)


def test_a_tv_paused_as_mediaman_restarted_comes_back_paused(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("paused", 500)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=500, paused=True).status_code == 200
    assert tv.poll()["play"]["paused"] is True


def test_with_no_place_from_the_tv_it_goes_on_from_the_place_saved_at_the_stop(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, position_s=200)
    ticket = tv.poll("playing", 640, 440)["resume"]
    tv_routes.save_places()
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket).status_code == 200
    assert tv.poll()["play"]["start_s"] == 640


def test_nothing_starts_again_over_what_was_started_since_the_restart(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    _play(amy, home, "102")
    assert _resume(tv, ticket).status_code == 409
    assert _tv_of(amy, home)["play"]["rating_key"] == "102"
    _command(amy, home, "stop")
    assert _resume(tv, ticket).status_code == 409
    assert tv.poll()["play"] is None


def test_a_ticket_past_its_time_starts_nothing(tv, home, amy, monkeypatch, plex, clock):
    monkeypatch.setattr(tv_routes, "_RESUME_SECONDS", -1)
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket).status_code == 409
    assert tv.poll()["play"] is None


def test_a_tv_can_have_only_what_a_person_still_paired_started_on_it_again(
    tv, shared, amy, bob, app, person, monkeypatch, plex, clock
):
    _play(bob, shared)
    ticket = tv.poll("playing", 300)["resume"]
    other = Tv(app)
    other.pair(bob)
    body, sig = ticket.split(".")
    state = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    state["st"]["rating_key"] = "102"
    forged = base64.urlsafe_b64encode(json.dumps(state).encode()).decode().rstrip("=")
    _restart(monkeypatch, plex, clock)
    tv.poll()
    other.poll()
    assert _resume(tv, f"{forged}.{sig}").status_code == 409
    assert _resume(other, ticket).status_code == 409
    assert _resume(tv, "").status_code == 409
    person("root", role="admin").delete(f"/api/tvs/{shared}/people/bob")
    assert _resume(tv, ticket).status_code == 409
    assert tv.poll()["play"] is None and other.poll()["play"] is None


def test_a_tv_that_answers_again_after_its_play_was_dropped_goes_on_and_one_stopped_does_not(
    tv, home, amy, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    clock.now += HOLD_SECONDS + 1
    assert tv.poll()["play"] is None
    assert _resume(tv, ticket, position_s=310).status_code == 200
    ticket = tv.poll("playing", 320)["resume"]
    _command(amy, home, "stop")
    assert _resume(tv, ticket).status_code == 409


def test_only_the_last_play_begun_on_the_tv_and_never_ended_goes_on_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    stopped = tv.poll("playing", 300)["resume"]
    _command(amy, home, "stop")
    _play(amy, home, "102")
    replaced = tv.poll("playing", 400)["resume"]
    _play(amy, home, "103")
    latest = tv.poll("playing", 500)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, stopped).status_code == 409
    assert _resume(tv, replaced).status_code == 409
    assert _resume(tv, latest).status_code == 200


def test_a_ticket_that_names_no_play_starts_nothing_after_a_restart(
    tv, home, amy, conn, secret_key, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    state = dict(validate_tv_resume_ticket(ticket, secret_key)["st"])
    del state["play_id"]
    older = generate_tv_resume_ticket(state=state, ttl_s=600, secret_key=secret_key)
    conn.execute("UPDATE tvs SET resume_play_id = NULL")
    conn.commit()
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, older).status_code == 409


def test_a_film_that_ended_by_itself_does_not_go_on_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 5990)["resume"]
    tv.poll("ended", 6000)
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket).status_code == 409


def test_a_play_stopped_before_the_restart_does_not_go_on(tv, home, amy, monkeypatch, plex, clock):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    _command(amy, home, "stop")
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket).status_code == 409


def test_the_tv_goes_on_no_further_than_a_minute_past_where_it_last_said_it_was(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=5000).status_code == 200
    # The ticket was taken moments ago: a moment's more play is allowed for.
    assert tv.poll()["play"]["start_s"] == pytest.approx(360, abs=1)


def test_a_ticket_held_a_while_before_a_55_second_outage_goes_on_from_where_the_tv_got_to(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    issued = tv_routes.now_utc()
    # The TV played on 25 s under that ticket, then 55 s with mediaman away.
    monkeypatch.setattr(tv_routes, "now_utc", lambda: issued + timedelta(seconds=80))
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=380).status_code == 200
    assert tv.poll()["play"]["start_s"] == 380


def test_nothing_goes_on_where_its_person_now_plays_it_on_another_tv(
    tv, home, amy, app, monkeypatch, plex, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    other = Tv(app)
    den = other.pair(amy)
    other.poll()
    assert _play(amy, den).status_code == 200
    assert _resume(tv, ticket).status_code == 409


def test_a_person_removed_and_made_anew_under_the_same_name_has_nothing_go_on(
    tv, shared, bob, person, conn, monkeypatch, plex, clock
):
    _play(bob, shared)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    create_user(conn, "root", "password1234", enforce_policy=False)
    (old,) = conn.execute("SELECT id FROM admin_users WHERE username='bob'").fetchone()
    assert delete_user(conn, old, "root")
    tv.pair(person("bob"))
    tv.poll()
    assert _resume(tv, ticket).status_code == 409


def test_in_the_same_run_only_the_dropped_persons_dropped_title_goes_on(
    tv, shared, amy, bob, clock
):
    _play(bob, shared)
    bobs = tv.poll("playing", 300)["resume"]
    assert _play(amy, shared, "102", confirm=True).status_code == 200
    other_title = tv.poll("playing", 300)["resume"]
    assert _play(amy, shared).status_code == 200
    tv.poll("playing", 300)
    clock.now += HOLD_SECONDS + 1
    assert tv.poll()["play"] is None
    assert _resume(tv, bobs).status_code == 409
    assert _resume(tv, other_title).status_code == 409


def _still_showing(tv, play_id, state="playing", position_s=0.0) -> dict:
    """A poll of a page that shows the play, which mediaman may have lost, as a page of any age
    sends it."""
    report = {"play_id": play_id, "state": state, "position_s": position_s, "played_s": 60}
    resp = tv.post("poll", {"ack": tv.ack, "report": report, "decodes": {}})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_the_server_waits_to_be_told_what_the_tv_decodes_before_it_starts_it_again(
    tv, home, amy, monkeypatch, plex, clock
):
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    report = {"play_id": lost, "state": "playing", "position_s": 905, "played_s": 60}
    untold = {"ack": tv.ack, "report": report, "held": {}}
    assert tv.post("poll", untold).json()["play"] is None
    assert _still_showing(tv, lost, position_s=905)["play"]["start_s"] == 905


def test_a_page_that_never_says_what_it_decodes_is_started_again_on_its_one_report(
    tv, home, amy, monkeypatch, plex, clock
):
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    report = {"play_id": lost, "state": "playing", "position_s": 905, "played_s": 60}
    # Told of nothing to play, such a page lets its film go and reports it no more.
    polls = [{"ack": tv.ack, "report": report}] + [{"ack": tv.ack, "active": False}] * 2
    plays = [tv.post("poll", body).json()["play"] for body in polls]
    assert next(p for p in plays if p is not None)["start_s"] == 905


def _playing_then_restart(tv, home, amy, monkeypatch, plex, clock, at=900.0, **body) -> str:
    _play(amy, home, **body)
    play_id = tv.poll("playing", at)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    return play_id


def test_after_a_restart_the_server_starts_the_tv_again_as_it_was_with_nothing_pressed(
    tv, shared, amy, bob, monkeypatch, plex, clock, caplog
):
    caplog.set_level(logging.INFO, logger=tv_routes.__name__)
    lost = _playing_then_restart(
        tv, shared, bob, monkeypatch, plex, clock, quality="low", subtitle="31"
    )
    play = _still_showing(tv, lost, position_s=905)["play"]
    assert (play["by"], play["start_s"], play["paused"]) == ("bob", 905, False)
    assert play["url"] and play["play_id"] != lost
    shown = _tv_of(amy, shared)["play"]
    assert (shown["rating_key"], shown["quality"], shown["subtitle"]) == ("101", "low", "31")
    assert f"tv {shared}: server resume of 101 at 905s for bob" in caplog.text


@pytest.mark.parametrize("how", ["server", "ticket"])
def test_an_episode_started_again_after_a_restart_plays_on_into_the_next(
    tv, home, amy, monkeypatch, plex, clock, how
):
    # The players' clock counts from the host's boot, hours before mediaman's.
    clock.now += 10 * 3600
    tv.poll()
    assert _play(amy, home, "501").status_code == 200
    ticket = tv.poll("playing", 900)["resume"]
    lost = tv.poll()["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    if how == "server":
        _still_showing(tv, lost, position_s=905)
    else:
        tv.poll()
        assert _resume(tv, ticket, position_s=905).status_code == 200
    assert tv.poll("ended", 2880)["play"]["state"] == "upnext"


def test_a_tv_paused_as_mediaman_restarted_is_started_again_paused(
    tv, home, amy, monkeypatch, plex, clock
):
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    assert _still_showing(tv, lost, "paused", 900)["play"]["paused"] is True


def test_with_no_place_from_the_tv_the_server_goes_on_from_where_it_was_last_told(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home)
    lost = tv.poll("playing", 900)["play"]["play_id"]
    clock.now += 6
    _still_showing(tv, lost, position_s=1500)
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, "loading", 0)["play"]["start_s"] == 1500


def test_the_server_starts_the_tv_no_further_than_a_minute_past_its_last_word(
    tv, home, amy, monkeypatch, plex, clock
):
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=5000)["play"]["start_s"] == 960


def _kept(tv, conn) -> dict | None:
    return repo.resume_state(conn, tv_routes.hash_token(tv.token))


def test_the_server_starts_nothing_again_that_was_stopped_before_the_restart(
    tv, home, amy, conn, monkeypatch, plex, clock
):
    _play(amy, home)
    lost = tv.poll("playing", 900)["play"]["play_id"]
    assert _kept(tv, conn)["place"] == 900
    _command(amy, home, "stop")
    assert _kept(tv, conn) is None
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=905)["play"] is None


def test_the_server_starts_nothing_again_that_ended(tv, home, amy, conn, monkeypatch, plex, clock):
    _play(amy, home)
    lost = tv.poll("playing", 5990)["play"]["play_id"]
    assert _kept(tv, conn)["place"] == 5990
    tv.poll("ended", 6000)
    assert _kept(tv, conn) is None
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, "ended", 6000)["play"] is None


def test_the_title_ending_as_mediaman_restarted_starts_nothing_again(
    tv, home, amy, monkeypatch, plex, clock, caplog
):
    caplog.set_level(logging.INFO, logger=tv_routes.__name__)
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock, at=5990)
    assert _still_showing(tv, lost, "ended", 6000)["play"] is None
    assert f"tv {home}: no server resume: the title ended" in caplog.text


def test_the_server_starts_nothing_over_what_someone_started_since_the_restart(
    tv, shared, amy, bob, conn, monkeypatch, plex, clock
):
    lost = _playing_then_restart(tv, shared, bob, monkeypatch, plex, clock)
    tv.poll()
    assert _play(amy, shared, "102").status_code == 200
    assert (_kept(tv, conn)["user"], _kept(tv, conn)["rating_key"]) == ("amy", "102")
    assert _still_showing(tv, lost, position_s=905)["play"]["by"] == "amy"
    _command(amy, shared, "stop")
    assert _still_showing(tv, lost, position_s=905)["play"] is None


def test_the_server_starts_nothing_again_long_after_the_tv_last_told_of_it(
    tv, home, amy, monkeypatch, plex, clock
):
    monkeypatch.setattr(tv_routes, "_SERVER_RESUME_SECONDS", -1)
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=905)["play"] is None


@pytest.mark.parametrize("how", ["server", "ticket"])
def test_a_lost_play_starts_once_and_a_pick_up_asked_after_is_told_it_goes_on(
    tv, home, amy, monkeypatch, plex, clock, how
):
    _play(amy, home)
    ticket = tv.poll("playing", 900)["resume"]
    lost = tv.poll()["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    if how == "server":
        _still_showing(tv, lost, position_s=905)
    else:
        tv.poll()
        assert _resume(tv, ticket, position_s=905).status_code == 200
    started = tv.poll()["play"]["play_id"]
    # Sent before the TV was told of the start, it is not refused: the TV would give up.
    assert _resume(tv, ticket, position_s=905).status_code == 200
    assert _still_showing(tv, lost, position_s=905)["play"]["play_id"] == started


def _plex_down(monkeypatch, *, at: str = "item") -> dict:
    """Plex fails, before a start has begun on the TV ("item") or after ("stream"), until "down"
    is set False."""
    plex_is = {"down": True}
    working_item, working_start = PlexWatch._metadata, StreamManager.start

    def item(self, key, query=""):
        if plex_is["down"]:
            raise PlexUnavailable("down")
        return working_item(self, key, query)

    def start(self, *args, **kwargs):
        if plex_is["down"]:
            raise PlexUnavailable("down")
        return working_start(self, *args, **kwargs)

    if at == "item":
        monkeypatch.setattr(PlexWatch, "_metadata", item)
    else:
        monkeypatch.setattr(StreamManager, "start", start)
    return plex_is


def _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock) -> tuple[str, str]:
    _play(amy, home)
    ticket = tv.poll("playing", 900)["resume"]
    lost = tv.poll()["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    return lost, ticket


def test_a_server_resume_plex_fails_after_it_began_leaves_no_error_and_goes_on_once_plex_answers(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    plex_is = _plex_down(monkeypatch, at="stream")
    assert _still_showing(tv, lost, position_s=905)["play"] is None
    assert tv.poll()["play"] is None
    # The TV's own pick-up, asked at once, is told to ask again.
    waiting = _resume(tv, ticket, position_s=905)
    assert waiting.status_code == 503 and int(waiting.headers["Retry-After"]) >= 1
    plex_is["down"] = False
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    play = tv.poll()["play"]
    assert (play["by"], play["start_s"], play["state"], bool(play["url"])) == (
        "amy",
        905,
        "loading",
        True,
    )


def test_a_pick_up_plex_fails_is_tried_again_further_apart_until_plex_answers(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    plex_is = _plex_down(monkeypatch)
    assert _still_showing(tv, lost, position_s=905)["play"] is None
    for _ in range(5):
        clock.now += 61
        tv.poll()
        assert _resume(tv, ticket, position_s=905).status_code == 502
        # Asked again at once, it is told to wait rather than refused.
        assert _resume(tv, ticket, position_s=905).status_code == 503
    plex_is["down"] = False
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    assert tv.poll()["play"]["start_s"] == 905


@pytest.mark.parametrize(("after", "status"), [(1799, 200), (1801, 409)])
def test_a_pick_up_plex_keeps_failing_is_given_up_half_an_hour_after_the_first_try(
    tv, home, amy, monkeypatch, plex, clock, after, status
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    plex_is = _plex_down(monkeypatch)
    assert _still_showing(tv, lost, position_s=905)["play"] is None
    plex_is["down"] = False
    clock.now += after
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == status
    assert (tv.poll()["play"] is not None) == (status == 200)


@pytest.mark.parametrize(
    ("how", "paused"), [("countdown", False), ("still", True), ("press", True)]
)
def test_a_restart_at_an_episodes_end_goes_on_with_the_next_episode(
    tv, home, amy, monkeypatch, plex, clock, how, paused
):
    if how == "still":
        monkeypatch.setattr(players, "ASK_AFTER_SECONDS", 0)
    assert _play(amy, home, "501", autoplay=how != "press").status_code == 200
    tv.poll("playing", 2870)
    over = tv.poll("ended", 2880)
    assert over["play"]["state"] == ("still" if how == "still" else "upnext")
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _resume(tv, over["resume"], position_s=2880).status_code == 200
    play = tv.poll()["play"]
    assert (play["rating_key"], play["start_s"], play["paused"]) == ("502", 0, paused)


def test_an_up_next_cancelled_before_a_restart_starts_nothing_after_it(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, "501")
    tv.poll("playing", 2870)
    ticket = tv.poll("ended", 2880)["resume"]
    assert _command(amy, home, "cancel").status_code == 200
    assert tv.poll()["resume"] is None
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket).status_code == 409


def test_a_phone_that_slept_through_the_film_starts_it_on_the_tv_from_the_saved_place(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, position_s=300)
    clock.now += 11
    tv.poll("playing", 1500, 1200)
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _play(amy, home, position_s=310).status_code == 200
    assert tv.poll()["play"]["start_s"] == 1500
    assert _play(amy, home, position_s=0).status_code == 200
    assert tv.poll()["play"]["start_s"] == 0


def test_no_ticket_is_given_for_a_title_that_is_over(tv, home, amy):
    _play(amy, home)
    assert tv.poll("playing", 300)["resume"]
    assert tv.poll("ended", 6000)["resume"] is None


def test_a_tv_cannot_claim_to_have_played_for_longer_than_it_has(tv, home, amy, conn, clock):
    _play(amy, home)
    clock.now += 11
    tv.poll("paused", 400, 3000)
    row = conn.execute("SELECT credited_at FROM watch_progress").fetchone()
    assert row["credited_at"] is None


def test_a_paused_tv_keeps_its_stream_while_it_answers(tv, home, amy, manager, clock):
    _play(amy, home)
    tv.poll("paused", 400)
    stream_id, _ = _stream_of(tv.token)
    for _ in range(int(TV_IDLE_TIMEOUT_SECONDS / 100) + 1):
        clock.now += 100
        tv_routes._POLL_LIMITER.reset()
        tv.poll("paused", 400)
        manager.reap()
    assert _lives(manager, stream_id)


def test_a_tv_away_too_long_loses_its_stream_and_keeps_the_place(
    tv, home, amy, manager, clock, conn
):
    _play(amy, home)
    tv.poll("playing", 70)
    stream_id, _ = _stream_of(tv.token)
    clock.now += HOLD_SECONDS
    manager.reap()
    assert _lives(manager, stream_id)
    clock.now += 1
    manager.reap()
    assert not _lives(manager, stream_id)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 70
    assert _tv_of(amy, home)["last"]["reason"] == "lost"


def test_a_stream_that_ended_under_the_tv_is_asked_for_again_from_its_place(tv, home, amy, manager):
    _play(amy, home)
    tv.poll("playing", 70)
    manager.end(*_stream_of(tv.token))
    tv.poll()
    assert tv.poll()["play"]["error"] == "gone"
    assert tv.ask("again").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"]) == ("loading", 70)


def test_a_paused_tv_takes_one_stream_more_by_itself_and_then_ends(tv, home, amy, manager, conn):
    _play(amy, home)
    tv.poll("paused", 70)
    manager.end(*_stream_of(tv.token))
    tv.poll()
    assert tv.ask("again", paused=True).status_code == 200
    play = tv.poll()["play"]
    assert (play["paused"], play["start_s"]) == (True, 70)
    tv.poll("paused", 70)
    manager.end(*_stream_of(tv.token))
    tv.poll()
    assert tv.poll()["play"] is None
    last = _tv_of(amy, home)["last"]
    assert (last["reason"], last["position_s"]) == ("still", 70)
    assert get_progress(conn, "amy", ["101"])["101"].position_s == 70


def test_a_paused_tv_played_on_since_takes_a_stream_again(tv, home, amy, manager):
    _play(amy, home)
    for place in (70, 90):
        tv.poll("paused", place)
        manager.end(*_stream_of(tv.token))
        tv.poll()
        assert tv.ask("again", paused=True).status_code == 200
        assert tv.poll("playing", place + 1)["play"]["paused"] is False


def test_a_stream_taken_again_by_itself_is_no_sign_of_anybody(tv, home, amy, clock, manager):
    _play(amy, home, "501")
    for _ in range(73):
        clock.now += 100
        tv_routes._POLL_LIMITER.reset()
        tv.poll("playing", 70)
    manager.end(*_stream_of(tv.token))
    tv.poll()
    assert tv.ask("again").status_code == 200
    assert tv.poll("ended", 2880)["play"]["state"] == "still"


def test_the_title_played_elsewhere_leaves_the_tv_and_is_not_taken_back(tv, home, amy, clock):
    _play(amy, home)
    play_id = tv.poll()["play"]["play_id"]
    clock.now += 5
    body = {"rating_key": "101", "quality": "best", "page": "phone-page"}
    assert amy.post("/api/watch/stream", json=body).status_code == 200
    assert tv.post("ask", {"play_id": play_id, "what": "again"}).status_code == 410
    assert tv.poll()["play"] is None
    assert _tv_of(amy, home)["last"]["reason"] == "moved"


def test_the_tvs_poll_learns_that_the_title_plays_elsewhere(tv, home, amy):
    _play(amy, home)
    amy.post("/api/watch/stream", json={"rating_key": "101", "quality": "best"})
    assert tv.poll()["play"] is None
    assert _tv_of(amy, home)["last"]["reason"] == "moved"


def test_a_place_past_the_end_is_the_end(tv, home, amy):
    _play(amy, home, "501", position_s=9000)
    assert tv.poll()["play"]["start_s"] == 2880


def test_a_film_that_is_over_plays_again_from_the_start_and_restarts_for_nothing_else(
    tv, home, amy
):
    _play(amy, home)
    tv.poll("ended", 6000)
    assert _command(amy, home, "quality", quality="low").json()["error"] == "not_playing"
    assert _command(amy, home, "again").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"]) == ("loading", 0)


# ── the remote ──


def test_the_remotes_commands_reach_the_tv_in_order_and_are_acknowledged(tv, home, amy):
    _play(amy, home)
    tv.poll("playing", 70)
    tv.poll()
    for kind, body in (
        ("pause", {}),
        ("seek", {"position_s": 300}),
        ("volume", {"level": 0.4}),
        ("mute", {"muted": True}),
    ):
        last = _command(amy, home, kind, **body)
        assert last.status_code == 200, last.text
    commands = tv.post("poll", {"ack": tv.ack}).json()["commands"]
    assert [(c["kind"], c.get("position_s"), c.get("level"), c.get("muted")) for c in commands] == [
        ("pause", None, None, None),
        ("seek", 300, None, None),
        ("volume", None, 0.4, None),
        ("mute", None, None, True),
    ]
    tv.poll()
    tv.poll()
    assert _tv_of(amy, home)["acked"] == last.json()["id"]


@pytest.mark.parametrize("kind", ["seek", "volume", "mute", "quality", "subtitles"])
def test_a_command_without_what_it_is_about_is_refused(tv, home, amy, kind):
    _play(amy, home)
    assert _command(amy, home, kind).status_code == 422


@pytest.mark.parametrize("position", ["NaN", "Infinity", "-1"])
def test_a_place_that_is_no_time_is_refused(tv, home, amy, position):
    _play(amy, home)
    raw = f'{{"kind": "seek", "position_s": {position}}}'
    resp = amy.post(
        f"/api/tvs/{home}/commands", content=raw, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    raw = f'{{"kind": "volume", "level": {position}}}'
    assert (
        amy.post(
            f"/api/tvs/{home}/commands", content=raw, headers={"Content-Type": "application/json"}
        ).status_code
        == 422
    )
    raw = f'{{"report": {{"play_id": "x", "state": "playing", "position_s": {position}}}}}'
    resp = tv.client.post(
        "/api/tv/device/poll",
        content=raw,
        headers={"Content-Type": "application/json", "X-TV-Token": tv.token},
    )
    assert resp.status_code == 422


def test_subtitles_and_quality_restart_the_picture_where_it_is(tv, home, amy, plex):
    _play(amy, home)
    first = tv.poll("playing", 70)["play"]
    assert _command(amy, home, "subtitles", subtitle="31").status_code == 200
    play = tv.poll()["play"]
    assert play["play_id"] != first["play_id"]
    assert (play["start_s"], tv.kinds) == (70, ["load"])
    assert plex.decision()["subtitleStreamID"] == "31"
    assert _command(amy, home, "quality", quality="low").status_code == 200
    assert plex.decision()["subtitleStreamID"] == "31", "the subtitles stay"
    assert _tv_of(amy, home)["play"]["quality"] == "low"


def test_subtitles_plex_refuses_leave_the_film_playing_on_from_the_same_place(tv, home, amy, plex):
    _play(amy, home)
    tv.poll("paused", 70)
    plex.subtitle_decision = "transcode"
    resp = _command(amy, home, "subtitles", subtitle="31")
    assert (resp.status_code, resp.json()["error"]) == (409, "track_unavailable")
    play = tv.poll()["play"]
    assert (play["state"], play["start_s"], play["paused"], play["subtitle"]) == (
        "loading",
        70,
        True,
        None,
    )


@pytest.mark.parametrize("kind", ["subtitles", "quality"])
def test_a_restart_during_a_phones_change_goes_on_as_it_played(
    tv, home, amy, plex, monkeypatch, clock, kind
):
    _play(amy, home)
    tv.poll("playing", 70)
    killing = kill_as_plex_decides(monkeypatch, plex, clock, tv)
    change = {"subtitle": "31"} if kind == "subtitles" else {"quality": "low"}
    with pytest.raises(Killed):
        _command(amy, home, kind, **change)
    tv.poll()
    assert _resume(tv, killing["answer"]["resume"], position_s=75).status_code == 200
    assert tv.poll()["play"]["start_s"] == 75
    shown = _tv_of(amy, home)["play"]
    assert (shown["subtitle"], shown["quality"]) == (None, "original")


def test_only_a_change_made_while_paused_is_loaded_paused(tv, home, amy, clock):
    def started_paused(begin) -> bool:
        assert begin.status_code == 200, begin.text
        return tv.poll()["play"]["paused"]

    assert not started_paused(_play(amy, home))
    tv.poll("paused", 70)
    assert not started_paused(_play(amy, home)), "the title asked for anew"
    tv.poll("paused", 70)
    assert started_paused(_command(amy, home, "quality", quality="low"))
    assert started_paused(_command(amy, home, "subtitles", subtitle="off")), "nor loaded since"
    tv.poll("paused", 70)
    assert not started_paused(_command(amy, home, "again"))
    tv.poll("playing", 70)
    assert not started_paused(_command(amy, home, "quality", quality="auto"))


def test_a_film_played_on_since_is_not_loaded_paused_by_a_page_opened_again(tv, home, amy):
    _play(amy, home)
    tv.poll("paused", 70)
    _command(amy, home, "quality", quality="low")
    assert tv.poll("playing", 80)["play"]["paused"] is False


def test_the_next_episode_is_not_asked_for_in_the_lasts_subtitle_track(tv, home, amy, plex):
    _play(amy, home, "501", subtitle="31")
    assert _command(amy, home, "next").status_code == 200
    assert "subtitleStreamID" not in plex.decision()
    _command(amy, home, "subtitles", subtitle="off")
    _command(amy, home, "next")
    assert plex.decision()["subtitles"] == "none"


def test_of_two_starts_the_later_plays(tv, home, amy, plex, manager):
    def press_another():
        plex.on_start = lambda: None
        assert _play(amy, home, "102").status_code == 200

    plex.on_start = press_another
    assert _play(amy, home, "101").json()["error"] == "superseded"
    assert _tv_of(amy, home)["play"]["rating_key"] == "102"
    stream_id, _ = _stream_of(tv.token)
    assert list(manager._streams) == [stream_id]


def test_a_stream_ends_when_its_ticket_would(tv, home, amy, manager, clock):
    _play(amy, home)
    stream_id, _ = _stream_of(tv.token)
    until = clock.now + TICKET_SECONDS
    while clock.now < until - 100:
        clock.now += 100
        tv_routes._POLL_LIMITER.reset()
        tv.poll()
    manager.reap()
    assert _lives(manager, stream_id)
    clock.now += 100
    manager.reap()
    assert not _lives(manager, stream_id)


def test_the_next_episode_begins_by_itself_once_the_countdown_is_over(tv, home, amy, clock):
    _play(amy, home, "501")
    assert tv.poll("ended", 2880)["play"]["state"] == "upnext"
    assert tv.ask("auto").status_code == 409
    clock.now += 10
    assert tv.ask("auto").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["next"]["rating_key"]) == ("loading", "503")
    assert tv.ask("auto").status_code == 409


def test_the_remote_goes_on_to_the_next_episode_and_after_the_last_is_told(tv, home, amy):
    _play(amy, home, "504")
    assert _command(amy, home, "next").status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "505"
    assert _command(amy, home, "next").json()["error"] == "no_next"
    assert tv.poll("ended", 2880)["play"]["state"] == "ended"


def test_the_remote_is_told_the_episode_before_and_none_before_the_first_or_for_a_film(
    tv, home, amy
):
    _play(amy, home, "503")
    previous = _tv_of(amy, home)["play"]["previous"]
    assert previous == {"rating_key": "502", "season": 1, "episode": 3, "title": "Seeds"}
    _play(amy, home, "501")
    assert _tv_of(amy, home)["play"]["previous"] is None
    _play(amy, home, "101")
    assert _tv_of(amy, home)["play"]["previous"] is None


def test_the_episode_before_is_none_where_plex_could_not_say(tv, home, amy, monkeypatch):
    def fails(self, key, current=None):
        raise PlexUnavailable("no")

    monkeypatch.setattr(PlexWatch, "previous_episode", fails)
    assert _play(amy, home, "503").status_code == 200
    play = _tv_of(amy, home)["play"]
    assert (play["previous"], play["next"]["rating_key"]) == (None, "504")


def test_starting_the_episode_before_keeps_the_place_left_and_not_its_subtitle_track(
    tv, home, amy, conn, plex
):
    _play(amy, home, "503", subtitle="31")
    tv.poll("playing", 600, 600)
    previous = _tv_of(amy, home)["play"]["previous"]["rating_key"]
    assert _play(amy, home, previous, position_s=0).status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "502"
    assert tv.poll()["play"]["start_s"] == 0
    assert get_progress(conn, "amy", ["503"])["503"].position_s == 600
    assert "subtitleStreamID" not in plex.decision()


def test_what_follows_is_asked_for_again_where_plex_could_not_say(
    tv, home, amy, monkeypatch, clock
):
    answers = PlexWatch.next_episode

    def fails(self, key):
        raise PlexUnavailable("no")

    monkeypatch.setattr(PlexWatch, "next_episode", fails)
    _play(amy, home, "501")
    play = tv.poll("ended", 2880)["play"]
    assert play["state"] == "upnext"
    assert play["next"] == {"season": None, "episode": None, "title": None}
    clock.now += 10
    assert tv.ask("auto").status_code == 502
    monkeypatch.setattr(PlexWatch, "next_episode", answers)
    assert tv.ask("auto").status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "502"


def test_a_plex_slow_to_say_what_follows_holds_neither_the_start_nor_for_long_the_next(
    tv, home, amy, monkeypatch, clock
):
    answers, told = PlexWatch.next_episode, threading.Event()

    def slow(self, key):
        told.wait(10)
        return answers(self, key)

    monkeypatch.setattr(PlexWatch, "next_episode", slow)
    monkeypatch.setattr(tv_routes, "_LOOKUP_WAIT_S", 0.01)
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(tv_routes, "_LOOKUPS", executor)
        assert _play(amy, home, "501").status_code == 200
        play = tv.poll()["play"]
        assert (play["state"], play["next"]["season"]) == ("loading", None)
        assert _command(amy, home, "next").status_code == 502
        told.set()
    assert tv.poll()["play"]["next"]["rating_key"] == "502"


def test_a_play_over_what_no_longer_plays_is_refused_and_one_without_is_not(tv, home, amy):
    _play(amy, home)
    old = tv.poll()["play"]["play_id"]
    _play(amy, home, "102")
    refused = _play(amy, home, "103", over=old)
    assert (refused.status_code, refused.json()["error"]) == (409, "stale")
    assert _tv_of(amy, home)["play"]["rating_key"] == "102"
    now = tv.poll()["play"]["play_id"]
    assert _play(amy, home, "103", over=now).status_code == 200
    assert _play(amy, home, "104").status_code == 200


@pytest.mark.parametrize("since", ["playing", "stopped"])
def test_a_play_after_a_stop_is_refused_once_anything_has_started_since(tv, home, amy, since):
    _play(amy, home)
    stopped = tv.poll()["play"]["play_id"]
    assert _command(amy, home, "stop").status_code == 200
    _play(amy, home, "102")
    if since == "stopped":
        assert _command(amy, home, "stop").status_code == 200
    refused = _play(amy, home, "101", after=stopped)
    assert (refused.status_code, refused.json()["error"]) == (409, "stale")


def test_a_play_after_a_stop_starts_while_nothing_has_started_since(tv, home, amy):
    _play(amy, home)
    stopped = tv.poll()["play"]["play_id"]
    assert _command(amy, home, "stop").status_code == 200
    tv.poll()
    assert _play(amy, home, "101", after=stopped).status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "101"


def test_either_screen_answers_still_watching(tv, home, amy, clock):
    _play(amy, home, "501")
    for _ in range(3):
        assert tv.poll("ended", 2880)["play"]["state"] == "upnext"
        clock.now += 10
        assert tv.ask("auto").status_code == 200
    assert tv.poll("ended", 2880)["play"]["state"] == "still"
    assert tv.ask("auto").status_code == 409
    assert _command(amy, home, "next").status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "505"


def test_a_command_about_what_no_longer_plays_is_refused(tv, home, amy):
    _play(amy, home)
    old = tv.poll()["play"]["play_id"]
    _play(amy, home, "102")
    for kind in ("pause", "stop", "again"):
        assert _command(amy, home, kind, play_id=old).json()["error"] == "stale"
    assert tv.post("ask", {"play_id": old, "what": "stop"}).status_code == 409
    assert tv.poll()["play"] is not None


def test_a_stop_gives_the_place_back_and_works_with_the_tv_away(tv, home, amy, manager, clock):
    _play(amy, home)
    tv.poll("playing", 70)
    stream_id, _ = _stream_of(tv.token)
    clock.now += 60
    assert _command(amy, home, "pause").json()["error"] == "tv_off"
    stopped = _command(amy, home, "stop").json()["tv"]
    assert (stopped["play"], stopped["last"]["position_s"]) == (None, 70)
    assert not _lives(manager, stream_id)


def test_a_stream_nobody_reads_at_all_still_ends(tv, home, amy, manager, clock):
    """Once the TV's page is gone from the list, nothing keeps it alive."""
    _play(amy, home)
    stream_id, _ = _stream_of(tv.token)
    clock.now += IDLE_TIMEOUT_SECONDS + 1
    manager.reap()
    assert not _lives(manager, stream_id)


def test_the_art_of_what_plays_is_there_while_it_plays(tv, home, amy, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(poster, "_get_cache_dir", lambda data_dir: tmp_path)
    monkeypatch.setattr(poster, "_fetch_plex_art", lambda conn, key, base, token: None)

    def thumb(request, rating_key, username):
        asked.append((rating_key, username))
        return tv_routes.respond_ok()

    monkeypatch.setattr(tv_routes, "api_watch_thumb", thumb)
    _play(amy, home)
    art = tv.poll()["play"]["art_url"]
    assert tv.client.get(art).status_code == 200
    assert asked == [("101", "amy")]
    _command(amy, home, "stop")
    assert tv.client.get(art).status_code == 404


@pytest.mark.parametrize(
    ("rating_key", "has_art", "shown"),
    [("101", True, b"wide"), ("101", False, b"thumb"), ("501", True, b"thumb")],
)
def test_a_films_art_is_its_wide_backdrop_and_an_episodes_its_own_picture(
    tv, home, amy, monkeypatch, tmp_path, rating_key, has_art, shown
):
    monkeypatch.setattr(poster, "_get_cache_dir", lambda data_dir: tmp_path)
    monkeypatch.setattr(
        poster,
        "_fetch_plex_art",
        lambda conn, key, base, token: (b"wide", "image/jpeg") if has_art else None,
    )
    monkeypatch.setattr(
        tv_routes,
        "api_watch_thumb",
        lambda request, rating_key, username: Response(content=b"thumb", media_type="image/jpeg"),
    )
    _play(amy, home, rating_key)
    resp = tv.client.get(tv.poll()["play"]["art_url"])
    assert (resp.status_code, resp.content) == (200, shown)


def test_an_episode_plex_gives_no_number_shows_its_own_picture_not_a_backdrop(
    tv, home, amy, monkeypatch, tmp_path
):
    working = PlexWatch._metadata

    def unnumbered(self, key, query=""):
        root = ET.fromstring(EPISODE.replace(' index="4"', "").format(key=key, media=MEDIA))
        return (root, root[0]) if key == "509" else working(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", unnumbered)
    monkeypatch.setattr(poster, "_get_cache_dir", lambda data_dir: tmp_path)
    monkeypatch.setattr(poster, "_fetch_plex_art", lambda *args: (b"wide", "image/jpeg"))
    monkeypatch.setattr(
        tv_routes,
        "api_watch_thumb",
        lambda request, rating_key, username: Response(content=b"thumb", media_type="image/jpeg"),
    )
    _play(amy, home, "509")
    assert tv.client.get(tv.poll()["play"]["art_url"]).content == b"thumb"


@pytest.mark.parametrize("door", ["/api/tvs?near=1", "/api/tvs/{id}"])
def test_an_idle_tv_polls_each_second_while_a_phone_has_it_open(tv, home, amy, clock, door):
    assert tv.poll()["poll_ms"] == 3000
    assert amy.get(door.format(id=home)).status_code == 200
    assert tv.poll()["poll_ms"] == 1000
    clock.now += 11
    assert tv.poll()["poll_ms"] == 3000


def test_a_tv_playing_on_with_no_phone_near_polls_less_often_until_one_opens_it(
    tv, home, amy, clock
):
    assert _play(amy, home).status_code == 200
    clock.now += 11
    assert tv.poll("playing", position_s=5.0)["poll_ms"] == 3000
    assert tv.poll("paused", position_s=5.0)["poll_ms"] == 3000
    assert amy.get(f"/api/tvs/{home}").status_code == 200
    assert tv.poll("playing", position_s=6.0)["poll_ms"] == 1000


@pytest.mark.parametrize("sent", ["play", "command"])
def test_a_tv_polls_each_second_while_a_phone_steers_it(tv, home, amy, clock, sent):
    assert _play(amy, home).status_code == 200
    clock.now += 11
    assert tv.poll("playing", position_s=5.0)["poll_ms"] == 3000

    if sent == "play":
        assert _play(amy, home, "102").status_code == 200
    else:
        assert _command(amy, home, "pause").status_code == 200
        tv.poll()

    assert tv.poll("paused", position_s=5.0)["poll_ms"] == 1000


def test_a_tv_with_a_command_waiting_polls_again_soon(tv, home, amy):
    assert _play(amy, home).status_code == 200
    tv.poll("playing", position_s=5.0)
    assert _command(amy, home, "pause").status_code == 200

    answer = tv.post("poll", {"ack": tv.ack}).json()

    assert ([c["kind"] for c in answer["commands"]], answer["poll_ms"]) == (["pause"], 1000)


def test_the_list_of_tvs_every_page_reads_leaves_an_idle_tv_polling_at_its_usual_pace(
    tv, home, amy
):
    tv.poll()
    assert amy.get("/api/tvs").status_code == 200
    assert tv.poll()["poll_ms"] == 3000


def test_subtitles_cleared_on_a_tv_go_back_to_the_persons_own_choice(
    tv, home, amy, plex, conn, monkeypatch
):
    polish = MEDIA.replace('id="31" streamType="3"', 'id="31" streamType="3" languageCode="pol"')
    monkeypatch.setitem(globals(), "MEDIA", polish)
    set_defaults(conn, "amy", Defaults(subtitle_lang="pl"))
    _play(amy, home, "501")
    assert plex.decision()["subtitleStreamID"] == "31"
    _command(amy, home, "subtitles", subtitle="off")
    assert plex.decision()["subtitles"] == "none"
    assert _command(amy, home, "subtitles", subtitle=None).status_code == 200
    assert plex.decision()["subtitleStreamID"] == "31"
    # Nor is "off" carried on to the next episode once cleared.
    _command(amy, home, "next")
    assert plex.decision()["subtitles"] == "burn"


# ── the people's pictures ──


def _photo(conn, name: str) -> bytes:
    data = photos.png()
    user_id = avatars.find_user_id(conn, name)
    avatars.set_upload(conn, user_id, files.write(files.folder(conn), data))
    return data


def test_the_tv_shows_each_persons_picture_a_photo_under_a_name_only_it_was_told(
    tv, home, amy, bob, conn
):
    tv.pair(bob)
    data = _photo(conn, "amy")
    shown = tv.poll()["avatars"]
    bobs = drawn.url(drawn.default_choice(avatars.find_user_id(conn, "bob")))
    assert set(shown) == {"amy", "bob"} and shown["bob"] == bobs
    # The TV has no session: the photo comes to it by the name it was told alone.
    assert shown["amy"].startswith(f"/api/tv/device/avatar/{home}/")
    # The TV is sent a sized copy of the picture, not the stored bytes.
    sent = tv.client.get(shown["amy"])
    assert sent.status_code == 200 and sent.headers["content-type"] in ("image/jpeg", "image/png")
    with (
        Image.open(io.BytesIO(sent.content)) as shown_picture,
        Image.open(io.BytesIO(data)) as kept,
    ):
        assert shown_picture.size[0] == shown_picture.size[1] <= min(kept.size)
        assert shown_picture.convert("RGB").getpixel((0, 0)) == pytest.approx(
            kept.convert("RGB").getpixel((0, 0)), abs=12
        )
    path, query = shown["amy"].split("?")
    for wrong in (path[:-1] + "x", path[:-1], f"{path}0", path.rsplit("/", 1)[0] + "/1"):
        assert tv.client.get(f"{wrong}?{query}").status_code == 404
    assert tv.client.get(shown["amy"].replace(f"/{home}/", f"/{home + 1}/")).status_code == 404


def test_a_tvs_photo_name_tells_neither_who_the_person_is_nor_where_their_photo_is_kept(
    tv, home, amy, conn
):
    _photo(conn, "amy")
    url = tv.poll()["avatars"]["amy"]
    path, query = url.split("?")
    kept = avatars.get_avatar(conn, avatars.find_user_id(conn, "amy"))
    assert path.rsplit("/", 1)[1] != str(kept.user_id)
    assert query == f"v={kept.version}" and kept.file_name is not None
    assert kept.file_name[:6] not in url


def test_a_tvs_photo_name_ends_as_it_is_paired_anew(tv, home, amy, conn):
    _photo(conn, "amy")
    url = tv.poll()["avatars"]["amy"]
    assert tv.client.get(url).status_code == 200
    assert tv.pair(amy) == home
    assert tv.client.get(url).status_code == 404
    assert tv.client.get(tv.poll()["avatars"]["amy"]).status_code == 200


def test_a_tvs_photo_name_ends_with_the_person_on_it(tv, home, amy, bob, person, conn):
    tv.pair(bob)
    _photo(conn, "bob")
    url = tv.poll()["avatars"]["bob"]
    assert tv.client.get(url).status_code == 200
    assert person("root", "admin").delete(f"/api/tvs/{home}/people/bob").status_code == 200
    assert tv.client.get(url).status_code == 404


def test_a_tvs_photo_name_ends_as_it_is_unpaired(tv, home, amy, conn):
    _photo(conn, "amy")
    url = tv.poll()["avatars"]["amy"]
    assert tv.post("unpair").status_code == 200
    assert tv.client.get(url).status_code == 404


def test_each_person_paired_with_a_tv_is_listed_with_their_picture(tv, home, amy, bob, conn):
    code, _ = tv.code()
    joined = bob.post("/api/tvs/pair", json={"code": code}).json()["tv"]
    _photo(conn, "amy")
    amys = avatars.avatar_url(conn, "amy")
    assert joined["avatars"]["bob"] == avatars.avatar_url(conn, "bob")
    assert _tv_of(bob, home)["avatars"] == {"amy": amys, "bob": avatars.avatar_url(conn, "bob")}
    assert amys.startswith("/api/avatars/")


def test_the_tv_is_told_who_started_what_plays_not_whose_tv_it_is(tv, home, amy, bob):
    tv.pair(bob)
    _play(bob, home)
    ready = tv.poll()
    assert (ready["owner"], ready["play"]["by"]) == ("bob", "bob")


@pytest.mark.parametrize(
    "how", ["confirmed", "restart", "subtitles", "next", "tv_again", "tv_next"]
)
def test_on_every_way_a_film_goes_on_the_tv_names_who_started_it_not_its_owner(
    tv, shared, amy, bob, how
):
    _play(amy, shared, "501")
    tv.poll("playing", 70)
    assert _play(bob, shared, "502", confirm=True).status_code == 200
    tv.poll("playing", 70)
    if how == "restart":
        assert _command(amy, shared, "quality", quality="low").status_code == 200
    elif how == "subtitles":
        assert _command(amy, shared, "subtitles", subtitle="off").status_code == 200
    elif how == "next":
        assert _command(amy, shared, "next").status_code == 200
    elif how in ("tv_again", "tv_next"):
        assert tv.ask(how[3:]).status_code == 200
    ready = tv.poll()
    assert (ready["owner"], ready["play"]["by"], ready["play"]["paused_by"]) == ("bob", "bob", None)


def test_the_tvs_poll_says_which_version_of_its_page_is_current(app, tv, home):
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    app.state.templates.env.globals["static_v"] = "abc123def456"
    app.include_router(tv_page_routes.router)
    assert 'data-v="abc123def456"' in TestClient(app).get("/tv").text
    assert tv.poll()["v"] == "abc123def456"


def test_the_tv_loads_the_hls_js_and_worker_the_web_player_does(app):
    # One copy of hls.js for both players: a TV left on an older one keeps its bugs, such as the
    # gap 1.5 left at the start of a film, whose seek some TV browsers never finish.
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    app.include_router(tv_page_routes.router)
    page = TestClient(app).get("/tv").text
    watch = (_TEMPLATE_DIR / "watch_player.html").read_text()
    script = re.search(r'data-hls="(/static/[^"?]+)\?v=', page)
    worker = re.search(r'data-hls-worker="(/static/[^"?]+)\?v=', page)
    assert script is not None and worker is not None
    assert f'<script src="{script[1]}?v=' in watch
    assert f'data-hls-worker="{worker[1]}?v=' in watch


def test_the_tvs_hls_worker_is_of_the_hls_js_it_loads(app):
    # A worker of another version drops the messages of the hls.js it serves, and the film hangs.
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    app.include_router(tv_page_routes.router)
    page = TestClient(app).get("/tv").text
    script = re.search(r'data-hls="/(static/[^"?]+)\?v=', page)
    worker = re.search(r'data-hls-worker="/(static/[^"?]+)\?v=', page)
    assert script is not None and worker is not None
    text = (_TEMPLATE_DIR.parent / worker[1]).read_text()
    [version] = set(re.findall(r"hls\.js version (\d+\.\d+\.\d+)", text))
    assert f'"{version}"' in (_TEMPLATE_DIR.parent / script[1]).read_text()
    # From 1.6.18 hls.js leaves the start of a stream where it is, with no gap to seek over.
    assert tuple(map(int, version.split("."))) >= (1, 6, 18)


# A TV page left open from an older mediaman names the poll's owner as who is starting a film.


def test_a_tv_page_left_open_names_who_started_the_film_not_who_paired_the_tv(
    tv, shared, amy, bob, monkeypatch, plex, clock
):
    _play(amy, shared, "501")
    tv.poll("playing", 70)
    assert _play(bob, shared, "502", confirm=True).status_code == 200
    tv.poll("playing", 80)
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["owner"] == "amy"
    assert _play(bob, shared, "503").status_code == 200
    ready = tv.poll()
    assert (ready["owner"], ready["play"]["by"]) == ("bob", "bob")


def test_a_tv_page_left_open_names_who_started_a_film_picked_up_after_a_restart(
    tv, shared, amy, bob, monkeypatch, plex, clock
):
    _play(bob, shared, position_s=200)
    ticket = tv.poll("playing", 300)["resume"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _resume(tv, ticket).status_code == 200
    ready = tv.poll()
    assert (ready["owner"], ready["play"]["by"]) == ("bob", "bob")


# ── Reduce loud sounds ──
# Without a leveller, as here, a levelled stream is one that cannot be levelled: "unavailable".


def _reduce_loud(person, on: bool):
    resp = person.put("/api/account/playback", json={"reduce_loud": on})
    assert resp.status_code == 200, resp.text
    return resp


@pytest.mark.parametrize(("on", "loud"), [(False, "off"), (True, "unavailable")])
def test_the_tvs_play_says_whether_its_stream_reduces_loud_sounds(tv, home, amy, conn, on, loud):
    track_choices.set_reduces_loud(conn, "amy", on)
    _play(amy, home)
    assert tv.poll()["play"]["loud"] == loud


def test_turning_reduce_loud_sounds_on_starts_the_persons_tv_play_again_where_it_was(tv, home, amy):
    _play(amy, home)
    was = tv.poll("paused", 900)["play"]["play_id"]
    _reduce_loud(amy, True)
    play = tv.poll()["play"]
    assert (play["play_id"] != was, play["start_s"], play["paused"]) == (True, 900, True)
    assert play["loud"] == "unavailable"


def test_reduce_loud_sounds_saved_as_it_was_starts_nothing_again(tv, home, amy):
    _play(amy, home)
    was = tv.poll("playing", 900)["play"]["play_id"]
    _reduce_loud(amy, False)
    amy.put("/api/account/playback", json={"auto_skip": False})
    assert tv.poll()["play"]["play_id"] == was


def test_reduce_loud_sounds_of_one_person_leaves_anothers_play_on_a_shared_tv(tv, shared, amy, bob):
    _play(bob, shared)
    was = tv.poll("playing", 900)["play"]
    _reduce_loud(amy, True)
    play = tv.poll()["play"]
    assert (play["play_id"], play["loud"]) == (was["play_id"], "off")


def test_one_of_a_tvs_people_turns_reduce_loud_sounds_on_for_the_others_play_where_it_was(
    tv, shared, amy, bob, conn
):
    _play(amy, shared)
    was = tv.poll("paused", 900)["play"]["play_id"]
    resp = _command(bob, shared, "loud", reduce_loud=True, play_id=was)
    assert resp.status_code == 200, resp.text
    assert (track_choices.reduces_loud(conn, "amy"), track_choices.reduces_loud(conn, "bob")) == (
        True,
        False,
    )
    play = tv.poll()["play"]
    assert (play["play_id"] != was, play["start_s"], play["paused"]) == (True, 900, True)
    assert (play["by"], play["loud"]) == ("amy", "unavailable")
    assert _tv_of(bob, shared)["play"]["started_by"] == "amy"


def test_somebody_not_paired_with_the_tv_changes_no_reduce_loud_sounds_there(
    tv, home, amy, person, conn
):
    _play(amy, home)
    was = tv.poll("playing", 900)["play"]["play_id"]
    stranger = person("carol", "admin")
    resp = _command(stranger, home, "loud", reduce_loud=True, play_id=was)
    assert resp.status_code == 404
    assert track_choices.reduces_loud(conn, "amy") is False
    assert tv.poll()["play"]["play_id"] == was


def test_reduce_loud_sounds_named_for_a_play_no_longer_on_the_tv_changes_nobodys(
    tv, shared, amy, bob, conn
):
    _play(amy, shared)
    first = tv.poll("playing", 900)["play"]["play_id"]
    _play(bob, shared, "102", confirm=True)
    now = tv.poll("playing", 10)["play"]["play_id"]
    resp = _command(bob, shared, "loud", reduce_loud=True, play_id=first)
    assert (resp.status_code, resp.json()["error"]) == (409, "stale")
    assert (track_choices.reduces_loud(conn, "amy"), track_choices.reduces_loud(conn, "bob")) == (
        False,
        False,
    )
    assert tv.poll()["play"]["play_id"] == now


def test_reduce_loud_sounds_whose_restart_fails_is_put_back_and_the_old_play_goes_on_unlevelled(
    tv, shared, amy, bob, conn, plex
):
    _play(amy, shared)
    tv.poll("playing", 900)
    starts = []

    def start() -> None:
        # The levelled start and its one retry fail to read; the start of the old play after reads.
        starts.append(1)
        plex.reads_fail = len(starts) <= 2

    plex.on_start = start
    was = tv.poll()["play"]["play_id"]
    resp = _command(bob, shared, "loud", reduce_loud=True, play_id=was)
    assert (resp.status_code, resp.json()["kept"]) == (502, True)
    assert track_choices.reduces_loud(conn, "amy") is False
    play = tv.poll()["play"]
    assert (play["play_id"], play["loud"]) == (resp.json()["play_id"], "off")


def test_reduce_loud_sounds_a_restart_is_refused_for_is_put_back(tv, shared, amy, bob, conn, plex):
    _play(amy, shared)
    was = tv.poll("playing", 900)["play"]["play_id"]
    plex.refusal = 'generalDecisionCode="2000" transcodeDecisionCode="2003"'
    resp = _command(bob, shared, "loud", reduce_loud=True, play_id=was)
    assert resp.status_code >= 400
    assert track_choices.reduces_loud(conn, "amy") is False


def test_reduce_loud_sounds_asked_as_the_play_already_plays_starts_nothing_again(
    tv, shared, amy, bob, conn
):
    track_choices.set_reduces_loud(conn, "amy", True)
    _play(amy, shared)
    was = tv.poll("playing", 900)["play"]["play_id"]
    resp = _command(bob, shared, "loud", reduce_loud=True, play_id=was)
    assert resp.status_code == 200, resp.text
    assert track_choices.reduces_loud(conn, "amy") is True
    assert tv.poll()["play"]["play_id"] == was


def test_reduce_loud_sounds_changed_on_a_tv_says_who_changed_whose(tv, shared, amy, bob, caplog):
    _play(amy, shared)
    was = tv.poll("playing", 900)["play"]["play_id"]
    with caplog.at_level("INFO", logger="mediaman.web.routes.tv"):
        _command(bob, shared, "loud", reduce_loud=True, play_id=was)
    said = [r.getMessage() for r in caplog.records if "Reduce loud sounds" in r.getMessage()]
    assert any("bob" in s and "amy" in s for s in said), said


@pytest.mark.parametrize(
    "body",
    [{"reduce_loud": True}, {"play_id": "p"}, {"reduce_loud": "yes", "play_id": "p"}],
)
def test_reduce_loud_sounds_from_a_remote_needs_the_play_and_a_true_or_false(
    tv, shared, amy, bob, conn, body
):
    _play(amy, shared)
    tv.poll("playing", 900)
    assert _command(bob, shared, "loud", **body).status_code == 422
    assert track_choices.reduces_loud(conn, "amy") is False


def test_a_tv_started_again_after_a_restart_reduces_loud_sounds_as_its_person_asks(
    tv, home, amy, conn, monkeypatch, plex, clock
):
    track_choices.set_reduces_loud(conn, "amy", True)
    lost = _playing_then_restart(tv, home, amy, monkeypatch, plex, clock)
    play = _still_showing(tv, lost, position_s=905)["play"]
    assert (play["play_id"] != lost, play["start_s"], play["loud"]) == (True, 905, "unavailable")


HEVC = """<Media width="1920" height="1080" bitrate="9000"><Part id="7">
 <Stream id="11" streamType="1" codec="hevc" bitDepth="8"/>
 <Stream id="21" streamType="2" selected="1" displayTitle="English"/>
 <Stream id="31" streamType="3" displayTitle="English"/></Part></Media>"""


@pytest.fixture
def hevc(monkeypatch, plex):
    """The titles are HEVC, which Plex copies where the TV's profile lets it."""
    monkeypatch.setattr(sys.modules[__name__], "MEDIA", HEVC)
    plex.video_decision, plex.subtitle_decision = "copy", ""
    return plex


def _profile(plex) -> tuple[str, str]:
    params = plex.decision()
    return params["directStream"], params["X-Plex-Client-Profile-Extra"]


def test_a_tv_that_says_it_decodes_the_video_is_sent_it_as_it_is(tv, home, amy, hevc):
    tv.poll(decodes={"hevc_ts": True})
    assert _play(amy, home).status_code == 200

    assert tv.poll()["play"]["copied"] == "hevc"
    direct, profile = _profile(hevc)
    assert direct == "1"
    assert "container=mpegts&videoCodec=h264,hevc" in profile
    assert _tv_of(amy, home)["play"]["quality"] == "original"


def test_the_wish_to_level_keeps_nothing_from_the_original_where_the_server_cannot_level(
    tv, home, amy, hevc, conn
):
    track_choices.set_reduces_loud(conn, "amy", True)
    tv.poll(decodes={"hevc_mp4": True})
    assert _play(amy, home).status_code == 200

    assert tv.poll()["play"]["copied"] == "hevc-mp4"


def test_a_tv_that_decodes_hevc_in_both_segment_kinds_is_sent_it_in_mpeg_ts(tv, home, amy, hevc):
    tv.poll(decodes={"hevc_ts": True, "hevc_mp4": True, "ac3": True})
    assert _play(amy, home).status_code == 200

    assert tv.poll()["play"]["copied"] == "hevc"
    assert "container=mpegts&videoCodec=h264,hevc" in _profile(hevc)[1]


def test_a_tv_that_decodes_dolby_sound_is_sent_the_original_with_it_and_its_channels(
    tv, home, amy, hevc
):
    tv.poll(decodes={"hevc_ts": True, "eac3": True, "ac3": True})
    assert _play(amy, home).status_code == 200

    direct, profile = _profile(hevc)
    assert "audioCodec=eac3,ac3,aac" in profile and "audio.channels" not in profile


def test_a_tv_is_told_the_dolby_sound_plex_sends_it_as_the_file_holds_it(tv, home, amy, hevc):
    tv.poll(decodes={"hevc_ts": True, "eac3": True, "ac3": True})
    hevc.audio_decided = 'codec="eac3" decision="copy"'
    assert _play(amy, home).status_code == 200

    assert tv.poll()["play"]["sound_copied"] == "eac3"


def test_a_tv_that_has_not_said_what_it_decodes_is_sent_what_every_tv_plays(tv, home, amy, hevc):
    tv.poll()
    assert _play(amy, home).status_code == 200

    assert tv.poll()["play"]["copied"] is None
    assert _profile(hevc) == ("0", plex_stream._TV_PROFILE)


def test_an_original_the_tv_could_not_play_starts_again_converted_where_it_was(tv, home, amy, hevc):
    tv.poll(decodes={"hevc_ts": True})
    _play(amy, home)
    tv.poll("playing", 40)

    asked = tv.ask("again", decodes={"hevc_ts": True, "failed": ["hevc"]})

    assert asked.status_code == 200
    play = tv.poll()["play"]
    assert (play["copied"], play["start_s"]) == (None, 40)
    assert _profile(hevc) == ("0", plex_stream._TV_PROFILE)


def test_a_quality_chosen_on_a_tv_is_what_that_person_plays_there_next(tv, home, amy, bob, hevc):
    tv.poll(decodes={"hevc_ts": True})
    _play(amy, home)
    tv.poll("playing", 10)
    assert _command(amy, home, "quality", quality="low").status_code == 200

    _play(amy, home, rating_key="102")
    assert _tv_of(amy, home)["play"]["quality"] == "low"
    # Asked for, a quality plays without being kept.
    _play(amy, home, rating_key="101", quality="original")
    assert _tv_of(amy, home)["play"]["quality"] == "original"
    _play(amy, home, rating_key="102")
    assert _tv_of(amy, home)["play"]["quality"] == "low"


def test_picking_original_tries_again_a_sort_that_did_not_play_on_the_tv(tv, home, amy, hevc):
    failed = {"hevc_ts": True, "failed": ["hevc"]}
    tv.poll(decodes=failed)
    _play(amy, home)
    tv.poll("playing", 30)
    assert tv.poll()["play"]["copied"] is None

    assert _command(amy, home, "quality", quality="original").status_code == 200

    assert tv.poll()["play"]["copied"] == "hevc"


def _resumed(tv, play_id, decodes) -> dict:
    report = {"play_id": play_id, "state": "playing", "position_s": 905, "played_s": 60}
    resp = tv.post("poll", {"ack": tv.ack, "report": report, "decodes": decodes})
    assert resp.status_code == 200, resp.text
    return resp.json()["play"]


def test_a_tvs_original_comes_back_as_it_is_after_a_restart(
    tv, home, amy, monkeypatch, hevc, clock
):
    decodes = {"hevc_ts": True}
    tv.poll(decodes=decodes)
    lost = _playing_then_restart(tv, home, amy, monkeypatch, hevc, clock)

    play = _resumed(tv, lost, decodes)

    assert (play["start_s"], play["copied"]) == (905, "hevc")
    assert _tv_of(amy, home)["play"]["quality"] == "original"


def test_a_quality_picked_on_the_tv_comes_back_after_a_restart(
    tv, home, amy, monkeypatch, hevc, clock
):
    decodes = {"hevc_ts": True}
    tv.poll(decodes=decodes)
    _play(amy, home)
    tv.poll("playing", 30)
    assert _command(amy, home, "quality", quality="low").status_code == 200
    play_id = tv.poll("playing", 900)["play"]["play_id"]
    _restart(monkeypatch, hevc, clock)

    play = _resumed(tv, play_id, decodes)

    assert (play["start_s"], play["copied"]) == (905, None)
    assert _tv_of(amy, home)["play"]["quality"] == "low"


def test_original_picked_while_the_tv_is_idle_has_it_forget_the_sorts_it_kept_as_failing(
    tv, home, amy, hevc
):
    failed = {"hevc_ts": True, "failed": ["hevc"]}
    tv.poll(decodes=failed)
    _command(amy, home, "quality", quality="original")

    # Still told until the TV says it forgot; what it says till then is not taken.
    assert tv.poll(decodes=failed)["forget_failed"] is True
    _play(amy, home)
    answer = tv.poll(decodes=failed)
    assert (answer["forget_failed"], answer["play"]["copied"]) == (True, "hevc")
    assert tv.poll(decodes={"hevc_ts": True}, forgot=True)["forget_failed"] is False


def _picked_with_hevc_failing(tv, home, amy, more_failed=()) -> dict:
    """Amy's HEVC title plays converted, the TV having kept HEVC as failing; Original is picked."""
    failed = {"hevc_ts": True, "failed": ["hevc", *more_failed]}
    tv.poll(decodes=failed)
    _play(amy, home)
    tv.poll("playing", 30, decodes=failed)
    assert tv.poll(decodes=failed)["play"]["copied"] is None
    assert _command(amy, home, "quality", quality="original").status_code == 200
    return failed


def test_an_original_picked_that_fails_at_once_plays_converted_and_is_not_tried_again(
    tv, home, amy, hevc
):
    failed = _picked_with_hevc_failing(tv, home, amy)
    assert tv.poll()["play"]["copied"] == "hevc"

    # It fails before the TV has said it forgot: the failure is of now.
    assert tv.ask("again", decodes=failed).status_code == 200

    assert tv.poll(decodes=failed)["play"]["copied"] is None
    assert tv.ask("again", decodes=failed).status_code == 200
    assert tv.poll(decodes=failed)["play"]["copied"] is None


def test_picking_original_has_the_tv_forget_only_the_sort_of_what_plays(tv, home, amy, hevc):
    _picked_with_hevc_failing(tv, home, amy, more_failed=["h264"])

    assert tv.poll(decodes={"hevc_ts": True, "failed": ["hevc", "h264"]})["forget_failed"] == "hevc"
    answer = tv.poll(decodes={"hevc_ts": True, "failed": ["h264"]}, forgot=True)
    assert answer["forget_failed"] is False
    held = players.get_players().decodes(tv_routes.hash_token(tv.token))
    assert held is not None and held.failed == frozenset({"h264"})


@pytest.mark.parametrize("first", ["auto", "medium"])
def test_original_picked_over_another_quality_sends_a_sort_that_failed_there_as_it_is(
    tv, home, amy, hevc, first
):
    failed = {"hevc_ts": True, "failed": ["hevc"]}
    tv.poll(decodes=failed)
    _play(amy, home, quality=first)
    tv.poll("playing", 30, decodes=failed)
    assert tv.poll(decodes=failed)["play"]["copied"] is None

    assert _command(amy, home, "quality", quality="original").status_code == 200

    answer = tv.poll(decodes=failed)
    assert (answer["play"]["copied"], answer["forget_failed"]) == ("hevc", "hevc")
