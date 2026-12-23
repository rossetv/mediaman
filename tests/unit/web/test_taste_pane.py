"""What you like: a person's taste portrait as the check-in reads it, shown to them alone, their
own note to it and the styles they steer; what they answer when mediaman does not know them yet;
and the picks they open."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.config import Config
from mediaman.domain.ai.client import OpenAIUnavailable
from mediaman.domain.ai.picks import personal
from mediaman.domain.ai.picks import taste_portrait as tp
from mediaman.domain.ai.picks.styles import Anchor, read_choices, set_choice
from mediaman.domain.library.catalog import _title_meta
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.shared.time import now_utc
from mediaman.web.routes import taste as taste_route
from mediaman.web.routes.account import router as account_router
from tests.helpers.factories import insert_media_item, insert_settings, insert_user_pick
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_SUMMARY = "You like quiet films about the sea, and stories that take their time."


@pytest.fixture
def app(app_factory, conn, tmp_path):
    return app_factory(
        account_router,
        taste_route.router,
        conn=conn,
        state_extras={"templates": _TEMPLATES, "db_path": str(tmp_path / "unused.db")},
    )


def _give_portrait(conn, username, summary=_SUMMARY):
    portrait = {
        "lanes": [
            {
                "name": "Quiet sea stories",
                "share": 60,
                "anchors": ["Salt Harbour", "Tessera Station"],
                "loves": "Long silences and weather as a character.",
            }
        ],
        "avoid": ["Jump scares"],
        "stretch": {"appetite": "some", "note": "Something set on land, if slow."},
        "summary": summary,
    }
    conn.execute(
        "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint, note)"
        " SELECT id, ?, ?, '2026-12-03T10:00:00+00:00', 'f', 'More documentaries'"
        " FROM admin_users WHERE username = ?",
        (json.dumps(portrait), summary, username),
    )
    conn.commit()


def _portrait_json(client):
    return client.get("/api/account/taste/portrait").json()


def test_a_person_sees_their_portrait_when_it_was_made_and_their_note(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    body = _portrait_json(client)

    portrait = body["portrait"]
    assert portrait["summary"] == _SUMMARY and portrait["made_at"] == "2026-12-03T10:00:00+00:00"
    [lane] = portrait["lanes"]
    assert (lane["name"], lane["share"]) == ("Quiet sea stories", 60)
    assert [a["title"] for a in lane["anchors"]] == ["Salt Harbour", "Tessera Station"]
    assert portrait["avoid"] == ["Jump scares"]
    assert portrait["stretch"]["note"] == "Something set on land, if slow."
    # A lane kept from before lanes had keys is bound by one made of its name, as its style is,
    # so it has its More and Less.
    assert lane["key"] == "quiet-sea-stories" and lane["choice"] == 0
    assert body["note"] == "More documentaries"


@pytest.mark.parametrize("played", [False, True])
def test_someone_without_a_portrait_is_told_whether_mediaman_has_seen_them_play(
    app, authed_client, conn, played
):
    client = authed_client(app, conn, username="amy")
    if played:
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('amy', 'movie', 'Salt Harbour', '2026-12-01T10:00:00+00:00')"
        )
        conn.commit()

    body = _portrait_json(client)

    assert body["portrait"] is None and body["has_history"] is played


def test_no_one_else_sees_a_persons_portrait_not_even_an_admin(app, authed_client, conn):
    viewer = authed_client(app, conn, username="amy")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'amy'")
    _give_portrait(conn, "amy")
    admin = authed_client(app, conn, username="admin")

    assert _portrait_json(viewer)["portrait"]["summary"] == _SUMMARY
    for path in ("/account?pane=1", "/api/account/taste/portrait"):
        assert "Quiet sea stories" not in admin.get(path).text
    # No address names anyone else's.
    assert "Quiet sea stories" not in admin.get("/api/account/taste/portrait?username=amy").text


def test_saving_a_note_keeps_it_and_starts_an_update(app, authed_client, conn, monkeypatch):
    started: list[tuple[str, int]] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, username, run_id: started.append((username, run_id))
    )
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: 7)
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _play(conn, "amy")

    resp = client.put("/api/account/taste/note", json={"note": "I have gone off horror"})

    assert resp.json() == {
        "ok": True,
        "note": "I have gone off horror",
        "updating": True,
        "updating_by": "person",
        "held": None,
    }
    assert started == [("amy", 7)]
    stored = conn.execute("SELECT note FROM taste_portraits").fetchone()
    assert stored["note"] == "I have gone off horror"


def test_a_note_that_waits_for_the_database_holds_up_no_other_request(
    app, authed_client, conn, db_path
):
    @app.get("/ping")
    async def ping() -> str:
        return "pong"

    _give_portrait(conn, "amy")
    writer = sqlite3.connect(db_path, check_same_thread=False)
    with authed_client(app, conn, username="amy") as client, ThreadPoolExecutor(2) as pool:
        client.get("/api/account/taste/portrait")
        writer.execute("BEGIN IMMEDIATE")
        try:
            saved = pool.submit(client.put, "/api/account/taste/note", json={"note": "More noir"})
            with pytest.raises(TimeoutError):
                saved.result(0.3)
            assert pool.submit(client.get, "/ping").result(3).json() == "pong"
        finally:
            writer.rollback()
            writer.close()
        assert saved.result(10).json()["note"] == "More noir"


def test_saving_the_same_note_again_starts_no_update(app, authed_client, conn, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *_a: None)
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: asked.append("ask") or 1)
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _play(conn, "amy")
    client.put("/api/account/taste/note", json={"note": "More comedy"})

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})

    assert (resp.json()["updating"], resp.json()["updating_by"]) == (False, None)
    assert asked == ["ask"]


def test_a_note_saved_when_no_update_may_start_waits_for_the_next(
    app, authed_client, conn, monkeypatch
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *a: started.append(a))
    next_at = now_utc() + timedelta(minutes=40)
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: tp.Held("wait", next_at))
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _play(conn, "amy")

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})

    assert resp.json()["updating"] is False
    # Why it waits, and when the next may begin.
    assert resp.json()["held"] == {"reason": "wait", "next_at": next_at.isoformat()}
    assert started == []


@pytest.mark.parametrize("missing", ["history", "key"])
def test_a_note_no_update_can_be_made_from_is_kept_promises_none_and_holds_no_later_one(
    app, authed_client, conn, monkeypatch, missing
):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(
        taste_route, "key_state", lambda *_a: "no_key" if missing == "key" else "ok"
    )
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *a: started.append(a))
    client = authed_client(app, conn, username="amy")
    if missing == "key":
        _play(conn, "amy")

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"}).json()

    assert (resp["note"], resp["updating"], resp["held"], started) == (
        "More comedy",
        False,
        None,
        [],
    )
    # No ask is noted, so the next note that can be taken in does not wait the hour for it.
    assert tp.read_portrait(conn, "amy").asked_at is None


def test_a_person_opening_their_own_pick_is_recorded_and_no_one_elses(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    authed_client(app, conn, username="bob")
    mine = insert_user_pick(conn, "amy", title="Salt Harbour", tmdb_id=11)
    theirs = insert_user_pick(conn, "bob", title="Tessera Station", tmdb_id=22)

    assert client.post(f"/api/watch/picks/{mine}/opened").status_code == 200
    assert client.post(f"/api/watch/picks/{theirs}/opened").status_code == 404

    opened = [r[0] for r in conn.execute("SELECT pick_id FROM user_pick_opens")]
    assert opened == [mine]


def test_an_update_shows_as_on_its_way_while_it_is_made_and_no_longer(
    app_factory, authed_client, conn, db_path, monkeypatch
):
    app = app_factory(taste_route.router, conn=conn, state_extras={"db_path": str(db_path)})
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    seen: list[bool] = []

    def ask(*_a, **_k):
        seen.append(_portrait_json(client)["updating"])
        raise OpenAIUnavailable

    monkeypatch.setattr(tp, "ask", ask)
    client = authed_client(app, conn, username="amy")
    _play(conn, "amy")

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})
    for thread in threading.enumerate():
        if thread.name == "taste-portrait":
            thread.join(5)

    assert resp.json()["updating"] is True
    assert seen == [True]
    assert _portrait_json(client)["updating"] is False


@pytest.mark.parametrize(
    ("minutes_ago", "by", "updating", "updating_by"),
    [(2, "person", True, "person"), (2, "scan", True, "scan"), (16, "scan", False, None)],
)
def test_a_run_begun_by_another_worker_shows_as_updating_by_whoever_began_it_until_taken_for_dead(
    app, authed_client, conn, minutes_ago, by, updating, updating_by
):
    client = authed_client(app, conn, username="amy")
    conn.execute(
        "INSERT INTO taste_portrait_runs (user_id, requested_by, started_at)"
        " SELECT id, ?, ? FROM admin_users WHERE username = 'amy'",
        (by, (now_utc() - timedelta(minutes=minutes_ago)).isoformat()),
    )
    conn.commit()

    body = _portrait_json(client)

    assert (body["updating"], body["updating_by"]) == (updating, updating_by)


def _play(conn, username):
    conn.execute(
        "INSERT INTO played_titles (username, media_type, title, played_at)"
        " VALUES (?, 'movie', 'Salt Harbour', '2026-12-01T10:00:00+00:00')",
        (username,),
    )
    conn.commit()


def _give_moved_portrait(conn, username):
    """A portrait that replaced one where quiet-sea had 70% and a since-dropped lane 10%,
    looked over once before it was made."""
    found = [
        {"title": "Salt Harbour", "tmdb_id": 11, "media_type": "movie", "poster_path": "/sh.jpg"}
    ]
    portrait = {
        "lanes": [
            {
                "key": "quiet-sea",
                "name": "Quiet sea stories",
                "share": 60,
                "anchors": ["Salt Harbour", "Tessera Station"],
                "loves": "Long silences.",
                "found": found,
            },
            {
                "key": "cosy-crime",
                "name": "Cosy crime",
                "share": 40,
                "anchors": [],
                "loves": "Tea and alibis.",
            },
        ],
        "offers": [{"key": "space-opera", "name": "Space opera", "anchors": ["Far Light"]}],
        "avoid": ["Jump scares"],
        "stretch": {"appetite": "high", "note": "Something set on land."},
        "summary": _SUMMARY,
    }
    conn.execute(
        "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint, note,"
        " note_at, prev_shares, seen_made_at)"
        " SELECT id, ?, ?, '2026-12-03T10:00:00+00:00', 'f', 'More documentaries',"
        " '2026-12-02T10:00:00+00:00', ?, '2026-11-20T10:00:00+00:00'"
        " FROM admin_users WHERE username = ?",
        (json.dumps(portrait), _SUMMARY, json.dumps({"quiet-sea": 70, "gone": 10}), username),
    )
    conn.commit()


def test_a_persons_portrait_comes_as_data_with_what_moved_since_the_last(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _give_moved_portrait(conn, "amy")
    client.put("/api/account/taste/styles/cosy-crime", json={"choice": -1})

    resp = client.get("/api/account/taste/portrait")
    body = resp.json()

    assert resp.headers["cache-control"] == "no-store, private"
    portrait = body.pop("portrait")
    assert body == {
        "ok": True,
        "available": True,
        "filling": False,
        "has_history": True,
        "updating": False,
        "updating_by": None,
        "held": None,
        "seen_made_at": "2026-11-20T10:00:00+00:00",
        "note": "More documentaries",
        "left": body["left"],
        "enough_plays": False,
    }
    assert body["left"] > 0
    assert portrait["made_at"] == "2026-12-03T10:00:00+00:00"
    # Kept from before who made a portrait was recorded: taken as a scan's.
    assert portrait["made_by"] == "scan"
    assert portrait["made"].startswith("3 December")
    assert portrait["summary"] == _SUMMARY
    sea, crime = portrait["lanes"]
    assert (sea["key"], sea["share"], sea["was_share"], sea["new"]) == ("quiet-sea", 60, 70, False)
    assert sea["anchors"] == [
        {"title": "Salt Harbour", "poster": "/api/watch/img/tmdb/w185/sh.jpg"},
        {"title": "Tessera Station", "poster": None},
    ]
    assert sea["loves"] == "Long silences."
    assert (crime["was_share"], crime["new"], crime["choice"]) == (None, True, -1)
    assert portrait["offers"] == [
        {
            "key": "space-opera",
            "name": "Space opera",
            "choice": 0,
            "taken": False,
            "anchors": [{"title": "Far Light", "poster": None}],
        }
    ]
    assert portrait["avoid"] == ["Jump scares"]
    assert portrait["stretch"] == {"note": "Something set on land.", "appetite": "high"}


@pytest.mark.parametrize("by", ["scan", "person"])
def test_a_portrait_says_whether_a_scan_or_the_person_had_it_made(app, authed_client, conn, by):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    conn.execute("UPDATE taste_portraits SET made_by = ?", (by,))
    conn.commit()

    assert _portrait_json(client)["portrait"]["made_by"] == by


def test_a_first_portrait_marks_no_lane_new(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    [lane] = _portrait_json(client)["portrait"]["lanes"]

    assert (lane["was_share"], lane["new"]) == (None, False)


def test_someone_with_no_portrait_has_none_in_the_data(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")

    body = _portrait_json(client)

    assert (body["portrait"], body["has_history"], body["seen_made_at"]) == (None, False, None)


def test_a_note_newer_than_the_portrait_says_why_its_update_waits_and_until_when(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _give_moved_portrait(conn, "amy")
    _play(conn, "amy")
    asked = now_utc() - timedelta(minutes=20)
    conn.execute("UPDATE taste_portraits SET note_at = ?, asked_at = ?", (asked.isoformat(),) * 2)
    conn.commit()

    assert _portrait_json(client)["held"] == {
        "reason": "wait",
        "next_at": (asked + tp.NOTE_WAIT).isoformat(),
    }
    # With the AI off no update can be made, so none is promised.
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")
    assert _portrait_json(client)["held"] is None


def test_a_portrait_is_marked_seen_only_as_it_is_now(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_moved_portrait(conn, "amy")

    old = client.put("/api/account/taste/seen", json={"made_at": "2026-11-20T10:00:00+00:00"})
    now = client.put("/api/account/taste/seen", json={"made_at": "2026-12-03T10:00:00+00:00"})

    assert (old.status_code, old.json()["error"]) == (409, "not_current")
    assert now.json() == {"ok": True, "seen_made_at": "2026-12-03T10:00:00+00:00"}
    assert _portrait_json(client)["seen_made_at"] == "2026-12-03T10:00:00+00:00"


def test_no_one_reaches_or_marks_another_persons_portrait_data(app, authed_client, conn):
    amy = authed_client(app, conn, username="amy")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'amy'")
    _give_moved_portrait(conn, "amy")
    admin = authed_client(app, conn, username="admin")

    assert _portrait_json(admin)["portrait"] is None
    assert "Quiet sea stories" not in admin.get("/api/account/taste/portrait?username=amy").text
    mark = admin.put("/api/account/taste/seen", json={"made_at": "2026-12-03T10:00:00+00:00"})
    assert mark.status_code == 409
    assert _portrait_json(amy)["seen_made_at"] == "2026-11-20T10:00:00+00:00"
    other = amy.put(
        "/api/account/taste/seen",
        json={"made_at": "2026-12-03T10:00:00+00:00"},
        headers={"X-Assist-Account": "not-this-account"},
    )
    assert (other.status_code, other.json()["error"]) == (409, "other_account")
    assert _portrait_json(amy)["seen_made_at"] == "2026-11-20T10:00:00+00:00"


# ── Styles ──


def _give_styles(conn, username):
    """A portrait whose smaller lane is listed first, with an anchor TMDB found, and an offer."""
    found = [
        {"title": "Salt Harbour", "tmdb_id": 11, "media_type": "movie", "poster_path": "/sh.jpg"}
    ]
    portrait = {
        "lanes": [
            {
                "key": "cosy-crime",
                "name": "Cosy crime",
                "share": 20,
                "anchors": [],
                "loves": "Tea and alibis.",
            },
            {
                "key": "quiet-sea",
                "name": "Quiet sea stories",
                "share": 60,
                "anchors": ["Salt Harbour"],
                "loves": "Long silences.",
                "found": found,
            },
        ],
        "offers": [{"key": "space-opera", "name": "Space opera", "anchors": []}],
        "avoid": [],
        "stretch": {"appetite": "some", "note": ""},
        "summary": _SUMMARY,
    }
    conn.execute(
        "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint)"
        " SELECT id, ?, ?, '2026-12-03T10:00:00+00:00', 'f' FROM admin_users WHERE username = ?",
        (json.dumps(portrait), _SUMMARY, username),
    )
    conn.commit()


def _owe_rewrite(conn, username):
    """A history to make a portrait of, and a style chosen that the portrait was not made from."""
    _play(conn, username)
    uid = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]
    set_choice(conn, uid, "quiet-sea", "Quiet sea stories", (), 1, now_utc())


def _chosen(conn, username):
    uid = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]
    return {c.key: c for c in read_choices(conn, uid)}


def test_a_persons_styles_come_with_the_portrait_with_their_posters_and_choices(
    app, authed_client, conn
):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    client.put("/api/account/taste/styles/space-opera", json={"choice": 1})

    portrait = _portrait_json(client)["portrait"]

    assert [(s["key"], s["choice"]) for s in portrait["lanes"]] == [
        ("cosy-crime", 0),
        ("quiet-sea", 0),
    ]
    assert [(s["key"], s["choice"]) for s in portrait["offers"]] == [("space-opera", 1)]
    assert portrait["lanes"][1]["anchors"] == [
        {"title": "Salt Harbour", "poster": "/api/watch/img/tmdb/w185/sh.jpg"}
    ]


def test_a_choice_is_kept_and_outlives_a_portrait_that_drops_its_style(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "make_portrait", lambda *_a, **_k: pytest.fail("rebuilt"))
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")

    resp = client.put("/api/account/taste/styles/quiet-sea", json={"choice": -1})
    conn.execute("DELETE FROM taste_portraits")
    conn.commit()

    assert resp.json() == {"ok": True, "key": "quiet-sea", "choice": -1}
    [kept] = _chosen(conn, "amy").values()
    assert (kept.key, kept.name, kept.choice) == ("quiet-sea", "Quiet sea stories", -1)
    assert kept.anchors[0].poster_path == "/sh.jpg"


def test_choosing_none_clears_the_choice(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    client.put("/api/account/taste/styles/space-opera", json={"choice": 1})

    client.put("/api/account/taste/styles/space-opera", json={"choice": 0})

    assert _portrait_json(client)["portrait"]["offers"][0]["choice"] == 0
    assert conn.execute("SELECT COUNT(*) FROM user_style_choices").fetchone()[0] == 0


@pytest.mark.parametrize("body", [{"choice": 2}, {"choice": True}, {"choice": "1"}, {}])
def test_a_choice_that_is_not_one_is_refused(app, authed_client, conn, body):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")

    assert client.put("/api/account/taste/styles/quiet-sea", json=body).status_code == 422


def test_no_one_reaches_another_persons_styles(app, authed_client, conn):
    amy = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    amy.put("/api/account/taste/styles/quiet-sea", json={"choice": 1})
    bob = authed_client(app, conn, username="bob")

    assert bob.put("/api/account/taste/styles/quiet-sea", json={"choice": -1}).status_code == 404
    assert _portrait_json(bob)["portrait"] is None and _chosen(conn, "bob") == {}
    assert _chosen(conn, "amy")["quiet-sea"].choice == 1


def test_choices_are_limited_to_sixty_a_minute(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")

    codes = [
        client.put("/api/account/taste/styles/quiet-sea", json={"choice": 1}).status_code
        for _ in range(61)
    ]

    assert codes[:60] == [200] * 60 and codes[60] == 429


def test_a_note_or_a_choice_from_the_page_of_another_account_is_refused_and_kept_not(
    app, authed_client, conn
):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    other = {"X-Assist-Account": "not-this-account"}

    note = client.put("/api/account/taste/note", json={"note": "More comedy"}, headers=other)
    choice = client.put("/api/account/taste/styles/quiet-sea", json={"choice": 1}, headers=other)

    assert [(r.status_code, r.json()["error"]) for r in (note, choice)] == [
        (409, "other_account")
    ] * 2
    assert conn.execute("SELECT note FROM taste_portraits").fetchone()[0] in (None, "")
    assert conn.execute("SELECT COUNT(*) FROM user_style_choices").fetchone()[0] == 0


# ── The portrait rewritten from the styles chosen ──


def _join(name):
    for thread in threading.enumerate():
        if thread.name == name:
            thread.join(5)


def _lane(portrait, key):
    return next(s for s in portrait["lanes"] if s["key"] == key)


def test_leaving_the_check_in_with_a_style_chosen_rewrites_the_portrait_from_it(
    app_factory, authed_client, conn, db_path, monkeypatch
):
    app = app_factory(taste_route.router, conn=conn, state_extras={"db_path": str(db_path)})
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    monkeypatch.setattr(taste_route, "_refresh_picks", lambda *_a: None)
    prompts: list[str] = []

    def ask(_job, _instructions, prompt, *_a, **_k):
        prompts.append(prompt)
        lane = {"key": "quiet-sea", "name": "Quiet sea stories", "share": 80, "loves": "Boats."}
        stretch = {"appetite": "some", "note": "Something set on land."}
        return [
            {"lanes": [lane], "avoid": [], "stretch": stretch, "summary": "Mostly the sea now."}
        ]

    monkeypatch.setattr(tp, "ask", ask)
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _play(conn, "amy")
    client.put("/api/account/taste/styles/quiet-sea", json={"choice": 1})
    # Chosen, but no portrait has taken it in yet.
    assert _lane(_portrait_json(client)["portrait"], "quiet-sea")["taken"] is False

    resp = client.post("/api/account/taste/rewrite")
    _join("taste-portrait")

    assert resp.json() == {"ok": True, "updating": True, "updating_by": "person", "held": None}
    [prompt] = prompts
    assert "- More of: Quiet sea stories" in prompt
    after = _portrait_json(client)["portrait"]
    assert after["summary"] == "Mostly the sea now."
    lane = _lane(after, "quiet-sea")
    assert (lane["choice"], lane["taken"], lane["was_share"]) == (1, True, 60)


def test_a_second_rewrite_within_the_hour_is_held_and_says_until_when(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    started: list[str] = []
    runs: list[int] = []
    monkeypatch.setattr(
        taste_route,
        "_run",
        lambda _db, _key, who, run, picks: (started.append(who), runs.append(run)),
    )
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _owe_rewrite(conn, "amy")

    first = client.post("/api/account/taste/rewrite").json()
    _join("taste-portrait")
    tp._finish_run(conn, runs[0], "done")
    second = client.post("/api/account/taste/rewrite").json()

    assert started == ["amy"] and first["updating"] is True
    assert second["updating"] is False and second["held"]["reason"] == "wait"
    assert second["held"]["next_at"] is not None


@pytest.mark.parametrize("missing", ["choice", "history"])
def test_leaving_the_check_in_with_nothing_a_rewrite_could_take_in_starts_none(
    app, authed_client, conn, monkeypatch, missing
):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    started: list[str] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, who, _run, picks: started.append(who)
    )
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _owe_rewrite(conn, "amy")
    if missing == "choice":
        client.put("/api/account/taste/styles/quiet-sea", json={"choice": 0})
    else:
        conn.execute("DELETE FROM played_titles")
        conn.commit()

    resp = client.post("/api/account/taste/rewrite").json()

    assert (resp["updating"], resp["held"], started) == (False, None, [])
    # Nothing waits, so no line says an update is on its way.
    assert _portrait_json(client)["held"] is None
    assert tp.read_portrait(conn, "amy").asked_at is None


def test_leaving_the_check_in_with_the_ai_key_not_working_promises_no_rewrite(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "no_key")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")
    started: list[str] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, who, _run, picks: started.append(who)
    )
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _owe_rewrite(conn, "amy")

    resp = client.post("/api/account/taste/rewrite").json()

    assert (resp["updating"], resp["held"], started) == (False, None, [])


def test_a_viewer_through_the_whole_app_has_their_own_portrait_rewritten(
    conn, db_path, secret_key, viewer_client, monkeypatch
):
    set_connection(conn)
    whole = create_app()
    whole.state.config = Config(secret_key=secret_key)
    whole.state.db = conn
    whole.state.db_path = str(db_path)
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    started: list[str] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, who, _run, picks: started.append(who)
    )
    bob = viewer_client(whole, conn, username="bob")
    _give_styles(conn, "bob")
    _owe_rewrite(conn, "bob")

    resp = bob.post("/api/account/taste/rewrite", headers={"Origin": "http://testserver"})

    assert resp.status_code == 200 and resp.json()["updating"] is True
    assert started == ["bob"]


def test_a_rewrite_reaches_only_the_portrait_of_who_asks(app, authed_client, conn, monkeypatch):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    started: list[str] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, who, _run, picks: started.append(who)
    )
    amy = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    bob = authed_client(app, conn, username="bob")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'bob'")
    conn.commit()

    # bob has no portrait of his own to rewrite, and no address names amy's.
    assert bob.post("/api/account/taste/rewrite").status_code == 404
    assert bob.post("/api/account/taste/rewrite?username=amy").status_code == 404
    other = amy.post("/api/account/taste/rewrite", headers={"X-Assist-Account": "not-this-account"})
    assert (other.status_code, other.json()["error"]) == (409, "other_account")
    assert started == []
    _give_styles(conn, "bob")
    _owe_rewrite(conn, "bob")
    assert bob.post("/api/account/taste/rewrite").json()["updating"] is True
    assert started == ["bob"]


@pytest.mark.parametrize(
    ("made", "enough_plays", "waits", "refreshed"),
    [
        (True, True, False, ["plays"]),
        (True, False, False, ["answers"]),
        (True, True, True, []),  # a refresh of their own was made lately
        (False, True, False, []),  # the model gave no portrait
    ],
)
def test_picks_follow_a_rewrite_that_made_a_portrait_by_the_waits_of_a_refresh(
    app, authed_client, conn, db_path, monkeypatch, made, enough_plays, waits, refreshed
):
    from mediaman.web.routes.recommended import own

    authed_client(app, conn, username="amy")
    monkeypatch.setattr(taste_route, "make_portrait", lambda *_a, **_k: made)
    monkeypatch.setattr(own, "key_state", lambda *_a: "ok")
    monkeypatch.setattr(own, "has_enough_plays", lambda *_a: enough_plays)
    monkeypatch.setattr(personal, "has_enough_plays", lambda *_a: enough_plays)
    got: list[str] = []
    monkeypatch.setattr(taste_route, "_run_own_picks", lambda *_a: got.append("plays"))
    monkeypatch.setattr(
        personal, "own_picks_from_answers", lambda *_a, **_k: got.append("answers") or True
    )
    if waits:
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, started_at, finished_at, status)"
            " VALUES ('amy', 'person', ?, ?, 'done')",
            ((now_utc() - timedelta(days=1)).isoformat(),) * 2,
        )
        conn.commit()

    taste_route._run(str(db_path), "secret", "amy", 1, picks=True)

    assert got == refreshed


def test_a_note_rewrite_leaves_the_picks_to_their_own_time(
    app, authed_client, conn, db_path, monkeypatch
):
    authed_client(app, conn, username="amy")
    monkeypatch.setattr(taste_route, "make_portrait", lambda *_a, **_k: True)
    monkeypatch.setattr(taste_route, "_refresh_picks", lambda *_a: pytest.fail("picks"))

    taste_route._run(str(db_path), "secret", "amy", 1)


def test_a_choice_newer_than_the_portrait_says_why_its_update_waits(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _play(conn, "amy")
    asked = now_utc() - timedelta(minutes=20)
    conn.execute("UPDATE taste_portraits SET asked_at = ?", (asked.isoformat(),))
    conn.commit()
    assert _portrait_json(client)["held"] is None

    client.put("/api/account/taste/styles/quiet-sea", json={"choice": -1})

    assert _portrait_json(client)["held"] == {
        "reason": "wait",
        "next_at": (asked + tp.NOTE_WAIT).isoformat(),
    }


def test_a_style_cleared_since_the_portrait_waits_for_an_update_as_a_new_choice_does(
    app_factory, authed_client, conn, db_path, monkeypatch
):
    app = app_factory(taste_route.router, conn=conn, state_extras={"db_path": str(db_path)})
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    monkeypatch.setattr(taste_route, "_refresh_picks", lambda *_a: None)
    lane = {"key": "quiet-sea", "name": "Quiet sea stories", "share": 80, "loves": "Boats."}
    answer = {"lanes": [lane], "avoid": [], "stretch": {}, "summary": "Mostly the sea now."}
    monkeypatch.setattr(tp, "ask", lambda *_a, **_k: [answer])
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    _play(conn, "amy")
    client.put("/api/account/taste/styles/quiet-sea", json={"choice": 1})
    client.post("/api/account/taste/rewrite")
    _join("taste-portrait")
    assert _portrait_json(client)["held"] is None

    client.put("/api/account/taste/styles/quiet-sea", json={"choice": 0})

    # Back to About right leaves no choice behind, but the portrait was made from one.
    assert _portrait_json(client)["held"]["reason"] == "wait"


def test_reading_a_portrait_kept_without_posters_looks_them_up_once_away_from_the_request(
    app, authed_client, conn, monkeypatch
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_FILLING", set())
    monkeypatch.setattr(taste_route, "_fill", lambda _db, _key, username: started.append(username))
    monkeypatch.setattr(taste_route.TmdbClient, "from_db", classmethod(lambda *_a, **_k: object()))
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    for _ in range(3):
        assert client.get("/api/account/taste/portrait").status_code == 200
    for thread in threading.enumerate():
        if thread.name == "taste-anchors":
            thread.join(5)

    assert started == ["amy"]


def _old_portrait_tried(conn, minutes_ago):
    """amy's portrait kept without posters, whose anchors were last looked up *minutes_ago*."""
    _give_portrait(conn, "amy")
    row = conn.execute("SELECT portrait FROM taste_portraits").fetchone()
    raw = json.loads(row["portrait"])
    raw["lookup_at"] = (now_utc() - timedelta(minutes=minutes_ago)).isoformat()
    conn.execute("UPDATE taste_portraits SET portrait = ?", (json.dumps(raw),))
    conn.commit()


@pytest.mark.parametrize(("minutes_ago", "looked_up"), [(1, False), (10, True)])
def test_anchors_are_looked_up_again_only_minutes_after_the_last_try(
    app, authed_client, conn, monkeypatch, minutes_ago, looked_up
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_FILLING", set())
    monkeypatch.setattr(taste_route, "_fill", lambda _db, _key, username: started.append(username))
    monkeypatch.setattr(taste_route.TmdbClient, "from_db", classmethod(lambda *_a, **_k: object()))
    client = authed_client(app, conn, username="amy")
    _old_portrait_tried(conn, minutes_ago)

    body = client.get("/api/account/taste/portrait").json()

    assert body["filling"] is looked_up
    for thread in threading.enumerate():
        if thread.name == "taste-anchors":
            thread.join(5)
    assert started == (["amy"] if looked_up else [])


def test_a_lookup_that_cannot_open_the_database_lets_the_next_read_try(monkeypatch):
    monkeypatch.setattr(taste_route, "_FILLING", {"amy"})

    def cannot_open(_path):
        raise OSError("no database")

    monkeypatch.setattr(taste_route, "open_thread_connection", cannot_open)

    taste_route._fill("x.db", "k", "amy")

    assert not taste_route._FILLING


def test_a_lookup_that_cannot_start_lets_the_read_answer_and_the_next_try(
    app, authed_client, conn, monkeypatch
):
    class NoThread:
        def __init__(self, **_kw):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(taste_route, "_FILLING", set())
    monkeypatch.setattr(taste_route.threading, "Thread", NoThread)
    monkeypatch.setattr(taste_route.TmdbClient, "from_db", classmethod(lambda *_a, **_k: object()))
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    resp = client.get("/api/account/taste/portrait")

    assert resp.status_code == 200 and resp.json()["filling"] is False
    assert not taste_route._FILLING


def test_a_choice_saved_with_no_posters_keeps_the_ones_already_kept(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    uid = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()["id"]
    kept = (Anchor("Salt Harbour", 11, "movie", "/p11.jpg"),)
    set_choice(conn, uid, "quiet-sea-stories", "Quiet sea stories", kept, 1, now_utc())

    resp = client.put("/api/account/taste/styles/quiet-sea-stories", json={"choice": -1})

    assert resp.status_code == 200
    (choice,) = read_choices(conn, uid)
    assert (choice.choice, choice.anchors) == (-1, kept)


def test_a_lookup_that_ended_while_the_read_checked_starts_no_second_one(
    app, authed_client, conn, monkeypatch
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_FILLING", set())
    monkeypatch.setattr(taste_route, "_fill", lambda _db, _key, username: started.append(username))
    monkeypatch.setattr(taste_route.TmdbClient, "from_db", classmethod(lambda *_a, **_k: object()))
    authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    owed = tp.read_portrait(conn, "amy")
    done = tp.Stored(portrait=tp.replace(owed.portrait, looked_up=True), made_at=owed.made_at)
    # The first read sees anchors still owed; a lookup then ends and keeps them.
    reads = iter([owed])
    monkeypatch.setattr(taste_route, "read_portrait", lambda *_a: next(reads, done))

    request = type("R", (), {"app": app})()
    assert taste_route._fill_owed(request, conn, "amy") is False
    assert started == []


# ── Getting to know someone ──


def _uid(conn, username):
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


def _plays(conn, username, n):
    at = (now_utc() - timedelta(days=1)).isoformat()
    for i in range(n):
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES (?, 'movie', ?, ?)",
            (username, f"Played film {i}", at),
        )
    conn.commit()


def test_someone_with_no_portrait_is_invited_and_it_opens_by_itself_once(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    client = authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")

    assert taste_route.taste_invite(conn, uid) == {"state": "unknown", "auto_open": True}

    resp = client.put("/api/account/taste/invite", json={"did": "opened"})

    assert resp.json() == {"ok": True, "state": "unknown", "auto_open": False}
    assert taste_route.taste_invite(conn, uid) == {"state": "unknown", "auto_open": False}


def test_not_now_puts_the_invitation_aside_for_two_weeks(app, authed_client, conn, freezer):
    client = authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")

    client.put("/api/account/taste/invite", json={"did": "later"})

    assert taste_route.taste_invite(conn, uid) == {"state": None, "auto_open": False}
    freezer.tick(timedelta(days=15))
    assert taste_route.taste_invite(conn, uid) == {"state": "unknown", "auto_open": False}


def test_a_portrait_made_from_too_few_plays_is_still_invited_but_never_opens_by_itself(
    app, authed_client, conn
):
    authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    _plays(conn, "amy", 4)

    assert taste_route.taste_invite(conn, _uid(conn, "amy")) == {
        "state": "unknown",
        "auto_open": False,
    }


@pytest.mark.parametrize(
    ("made_by", "seen", "state"),
    [("scan", None, "moved"), ("person", None, None), ("scan", "2026-12-03T10:00:00+00:00", None)],
)
def test_a_portrait_a_scan_rewrote_since_it_was_looked_over_is_news(
    app, authed_client, conn, made_by, seen, state
):
    authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    _plays(conn, "amy", 5)
    conn.execute("UPDATE taste_portraits SET made_by = ?, seen_made_at = ?", (made_by, seen))
    conn.commit()

    assert taste_route.taste_invite(conn, _uid(conn, "amy")) == {
        "state": state,
        "auto_open": False,
    }


@pytest.mark.parametrize("why", ["switched_off", "no_key", "budget"])
def test_with_no_ai_to_answer_nobody_is_invited(app, authed_client, conn, monkeypatch, why):
    authed_client(app, conn, username="amy")
    if why == "switched_off":
        monkeypatch.setattr(taste_route.assist, "switched_off", lambda _c: True)
    elif why == "no_key":
        monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")
    else:
        monkeypatch.setattr(taste_route, "resumes", lambda *_a: now_utc())

    invite = taste_route.taste_invite(conn, _uid(conn, "amy"), "secret")

    assert invite == {"state": None, "auto_open": False}


@pytest.mark.parametrize(
    ("portrait", "answer"),
    [(False, "kind"), (False, "loved"), (False, "words"), (True, "kind"), (True, "loved")],
)
def test_someone_who_answered_the_cards_is_not_invited_again(
    app, authed_client, conn, portrait, answer
):
    authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")
    insert_user_pick(conn, "amy", title="Salt Harbour", tmdb_id=11)
    if portrait:
        _give_portrait(conn, "amy")
    _plays(conn, "amy", 2)
    if answer == "kind":
        set_choice(conn, uid, "comedy", "Comedy", (), 1, now_utc())
    elif answer == "loved":
        set_choice(conn, uid, "loved-movie-3", "Like Film 3", (), 1, now_utc())
    else:
        conn.execute(
            "INSERT INTO taste_portraits (user_id, note) VALUES (?, 'Anything set at sea')",
            (uid,),
        )
        conn.commit()

    assert taste_route.taste_invite(conn, uid) == {"state": None, "auto_open": False}


@pytest.mark.parametrize(
    ("settings", "earlier", "reason", "until"),
    [
        ({"suggestions_enabled": "false"}, False, "disabled", False),
        ({"ai_refreshes_per_day": "0"}, False, "off", False),
        ({}, True, "wait", True),
    ],
)
def test_someone_whose_picks_from_their_answers_were_held_is_told_so_not_invited(
    app, authed_client, conn, settings, earlier, reason, until
):
    authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")
    if settings:
        insert_settings(conn, **settings)
    if earlier:
        at = (now_utc() - timedelta(hours=1)).isoformat()
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, started_at, finished_at, status)"
            " VALUES ('amy', 'person', ?, ?, 'done')",
            (at, at),
        )
    set_choice(conn, uid, "comedy", "Comedy", (), 1, now_utc())

    invite = taste_route.taste_invite(conn, uid)

    assert (invite["state"], invite["auto_open"], invite["held"]["reason"]) == (
        "held",
        False,
        reason,
    )
    assert (invite["held"]["until"] is not None) is until


def test_a_way_of_saying_what_the_invitation_did_that_is_not_one_is_refused(
    app, authed_client, conn
):
    client = authed_client(app, conn, username="amy")

    assert client.put("/api/account/taste/invite", json={"did": "never"}).status_code == 422
    seen = conn.execute("SELECT taste_invite_seen_at FROM admin_users WHERE username = 'amy'")
    assert seen.fetchone()[0] is None


@pytest.fixture
def library(conn, monkeypatch):
    """Four films of the library with their details kept, two of them comedies."""
    monkeypatch.setattr(_title_meta, "_library", {})
    insert_settings(conn, plex_libraries='["1"]')
    for tmdb_id, genre in ((1, "comedy"), (2, "comedy"), (3, "drama"), (4, "horror")):
        insert_media_item(
            conn, id=str(tmdb_id), plex_rating_key=str(tmdb_id), title=f"Film {tmdb_id}",
            media_type="movie", plex_library_id=1,
        )  # fmt: skip
        conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, str(tmdb_id)))
        details = {
            "title": f"Film {tmdb_id}", "released": "2020-01-01", "poster": f"/p{tmdb_id}.jpg",
            "rating": 7.0, "votes": 100, "popularity": 10.0 - tmdb_id, "genres": [genre],
        }  # fmt: skip
        conn.execute(
            "INSERT INTO title_meta (id_type, id, tmdb_id, details, cast_json, fetched_at)"
            " VALUES ('movie', ?, ?, ?, '[]', '2026-01-01')",
            (tmdb_id, tmdb_id, json.dumps(details)),
        )
    conn.commit()


def test_the_cards_offer_the_kinds_and_well_known_titles_of_each_genre_of_the_library(
    app, authed_client, conn, library
):
    client = authed_client(app, conn, username="amy")

    body = client.get("/api/account/taste/know").json()

    assert body["kinds"] == list(taste_route.KINDS)
    # The most popular title of each genre first, then the next of each.
    assert [t["title"] for t in body["titles"]] == ["Film 3", "Film 1", "Film 4", "Film 2"]
    assert body["titles"][0] == {
        "ref": "movie:3",
        "title": "Film 3",
        "poster": "/api/watch/img/tmdb/w185/p3.jpg",
    }
    assert body["plays"] == 0


@pytest.fixture
def made(monkeypatch):
    """Whose picks were made from their answers, in place of the background job."""
    started: list[int] = []
    monkeypatch.setattr(taste_route, "_make_own_picks", lambda _db, _key, uid: started.append(uid))
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    return started


def _wait_for_picks():
    for thread in threading.enumerate():
        if thread.name == "taste-own-picks":
            thread.join(5)


def test_answers_are_kept_as_styles_and_picks_are_made_from_them(
    app, authed_client, conn, library, made
):
    client = authed_client(app, conn, username="amy")

    resp = client.post(
        "/api/account/taste/answers",
        json={"kinds": ["Comedy", "Anime"], "nope": ["Horror"], "loved": ["movie:3"]},
    )
    _wait_for_picks()

    assert resp.json() == {"ok": True, "answered": True, "picks": True, "held": None}
    kept = {c.key: c for c in read_choices(conn, _uid(conn, "amy"))}
    assert {k: (c.name, c.choice) for k, c in kept.items()} == {
        "comedy": ("Comedy", 1),
        "anime": ("Anime", 1),
        "horror": ("Horror", -1),
        "loved-movie-3": ("Like Film 3", 1),
    }
    assert kept["loved-movie-3"].anchors == (Anchor("Film 3", 3, "movie", "/p3.jpg"),)
    assert made == [_uid(conn, "amy")]


def test_answers_with_words_keep_them_as_the_note(
    app, authed_client, conn, library, made, monkeypatch
):
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: tp.Held("off"))
    client = authed_client(app, conn, username="amy")

    client.post("/api/account/taste/answers", json={"note": "  Anything set at sea  "})

    assert tp.read_portrait(conn, "amy").note == "Anything set at sea"


def test_answers_with_words_from_someone_with_no_history_hold_no_later_rewrite(
    app, authed_client, conn, library, made, monkeypatch
):
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *a: started.append(a))
    client = authed_client(app, conn, username="amy")

    client.post("/api/account/taste/answers", json={"note": "Anything set at sea"})
    _wait_for_picks()

    assert started == []
    assert tp.read_portrait(conn, "amy").asked_at is None


@pytest.mark.parametrize(
    "body",
    [{"kinds": ["Comedy", "Westerns of 1952"]}, {"nope": ["<script>"]}, {"loved": ["movie:99"]}],
)
def test_an_answer_the_cards_did_not_offer_is_refused_and_nothing_is_kept(
    app, authed_client, conn, library, made, body
):
    client = authed_client(app, conn, username="amy")

    resp = client.post("/api/account/taste/answers", json=body)

    assert (resp.status_code, resp.json()["error"]) == (400, "not_offered")
    assert read_choices(conn, _uid(conn, "amy")) == [] and made == []


@pytest.mark.parametrize("why", ["plays", "ai_off", "nothing"])
def test_picks_are_made_from_answers_only_for_someone_who_played_too_little_while_ai_answers(
    app, authed_client, conn, library, made, monkeypatch, why
):
    client = authed_client(app, conn, username="amy")
    if why == "plays":
        _plays(conn, "amy", personal.MIN_TITLES)
    elif why == "ai_off":
        monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")

    body = {} if why == "nothing" else {"kinds": ["Comedy"]}
    resp = client.post("/api/account/taste/answers", json=body)
    _wait_for_picks()

    assert resp.json()["picks"] is False and made == []


def test_making_picks_from_answers_runs_with_its_own_connection_and_survives_a_failure(
    monkeypatch, tmp_path, caplog
):
    asked: list[tuple[int, str]] = []

    def fails(conn, user_id, *, secret_key):
        asked.append((user_id, secret_key))
        raise RuntimeError("model broke")

    monkeypatch.setattr(personal, "own_picks_from_answers", fails, raising=False)
    from mediaman.platform.db import init_db

    init_db(str(tmp_path / "x.db")).close()

    taste_route._make_own_picks(str(tmp_path / "x.db"), "secret", 7)

    assert asked == [(7, "secret")]
    assert "Making a person's picks from their answers failed" in caplog.text


def test_answers_from_the_page_of_another_account_are_refused_and_kept_not(
    app, authed_client, conn, library, made
):
    client = authed_client(app, conn, username="amy")

    resp = client.post(
        "/api/account/taste/answers",
        json={"kinds": ["Comedy"]},
        headers={"X-Assist-Account": "not-this-account"},
    )

    assert (resp.status_code, resp.json()["error"]) == (409, "other_account")
    assert read_choices(conn, _uid(conn, "amy")) == [] and made == []


def test_someone_with_no_portrait_but_plays_enough_for_picks_is_invited_but_never_opens_by_itself(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    authed_client(app, conn, username="amy")
    _plays(conn, "amy", personal.MIN_TITLES)

    assert taste_route.taste_invite(conn, _uid(conn, "amy")) == {
        "state": "unknown",
        "auto_open": False,
    }


@pytest.mark.parametrize(
    ("plays", "enough"), [(0, False), (personal.MIN_TITLES - 1, False), (personal.MIN_TITLES, True)]
)
def test_the_portrait_says_whether_the_person_played_enough_for_picks_of_their_own(
    app, authed_client, conn, plays, enough
):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    _plays(conn, "amy", plays)

    assert _portrait_json(client)["enough_plays"] is enough


@pytest.mark.parametrize(
    ("settings", "earlier", "held"),
    [
        ({"suggestions_enabled": "false"}, [], "disabled"),
        ({"ai_refreshes_per_day": "0"}, [], "off"),
        ({}, ["done"], "wait"),
        ({}, ["failed"] * 3, "daily_limit"),
    ],
)
def test_answers_say_no_picks_come_when_picks_are_off_or_the_person_may_not_refresh_yet(
    app, authed_client, conn, library, made, settings, earlier, held
):
    client = authed_client(app, conn, username="amy")
    if settings:
        insert_settings(conn, **settings)
    for n, status in enumerate(earlier):
        at = (now_utc() - timedelta(hours=n + 1)).isoformat()
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, started_at, finished_at, status)"
            " VALUES ('amy', 'person', ?, ?, ?)",
            (at, at, status),
        )
    conn.commit()

    resp = client.post("/api/account/taste/answers", json={"kinds": ["Comedy"]})
    _wait_for_picks()

    body = resp.json()
    assert (body["picks"], body["held"]["reason"], made) == (False, held, [])


def test_answers_while_a_run_for_the_person_goes_start_no_second_one_and_picks_still_come(
    app, authed_client, conn, library, made
):
    from mediaman.domain.ai.picks import user_picks

    client = authed_client(app, conn, username="amy")
    user_picks.start_run(conn, "amy", "person", now_utc() - timedelta(minutes=1))

    resp = client.post("/api/account/taste/answers", json={"kinds": ["Comedy"]})
    _wait_for_picks()

    assert (resp.json()["picks"], made) == (True, [])


def test_answers_whose_hold_has_passed_with_no_picks_yet_are_owed_picks(app, authed_client, conn):
    authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")
    _plays(conn, "amy", 2)
    set_choice(conn, uid, "comedy", "Comedy", (), 1, now_utc())

    assert taste_route.taste_invite(conn, uid) == {"state": "owed", "auto_open": False}


def test_picks_owed_from_earlier_answers_are_made_by_the_answers_rules(
    app, authed_client, conn, made
):
    client = authed_client(app, conn, username="amy")
    uid = _uid(conn, "amy")

    refused = client.post("/api/account/taste/picks")
    assert (refused.status_code, made) == (409, [])

    set_choice(conn, uid, "comedy", "Comedy", (), 1, now_utc())
    resp = client.post("/api/account/taste/picks")
    _wait_for_picks()

    assert resp.json() == {"ok": True, "picks": True, "held": None}
    assert made == [uid]


def test_picks_owed_while_a_hold_stands_again_start_nothing_and_say_until_when(
    app, authed_client, conn, made
):
    client = authed_client(app, conn, username="amy")
    set_choice(conn, _uid(conn, "amy"), "comedy", "Comedy", (), 1, now_utc())
    at = (now_utc() - timedelta(hours=1)).isoformat()
    conn.execute(
        "INSERT INTO user_pick_runs (username, requested_by, started_at, finished_at, status)"
        " VALUES ('amy', 'person', ?, ?, 'done')",
        (at, at),
    )
    conn.commit()

    body = client.post("/api/account/taste/picks").json()
    _wait_for_picks()

    assert (body["picks"], body["held"]["reason"], made) == (False, "wait", [])
