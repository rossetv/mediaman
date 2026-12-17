"""Profile › What mediaman thinks you like: a person's taste portrait, shown to them alone, and
their own note to it; and the picks they open."""

from __future__ import annotations

import json
import threading
from datetime import timedelta

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.core.time import now_utc
from mediaman.services.openai.client import OpenAIUnavailable
from mediaman.services.openai.recommendations import taste_portrait as tp
from mediaman.services.openai.recommendations.styles import Anchor, read_choices, set_choice
from mediaman.web.routes import taste as taste_route
from mediaman.web.routes.account import router as account_router
from tests.helpers.factories import insert_user_pick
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


def _view(html: str) -> str:
    return html.split('data-view="profile/taste"', 1)[1].split('data-view="profile/plex"', 1)[0]


def test_a_person_sees_their_portrait_when_it_was_made_and_their_note(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    view = _view(client.get("/account?pane=1").text)

    assert _SUMMARY in view
    assert "Quiet sea stories" in view and "<small>about</small>60<" in view
    assert "Like Salt Harbour, Tessera Station" in view
    assert "Jump scares" in view and "Something set on land, if slow." in view
    # A lane kept from before lanes had keys is bound by one made of its name, as its style is,
    # so it has its More and Less.
    assert 'data-style="quiet-sea-stories"' in view
    assert 'data-steer="quiet-sea-stories" data-want="1"' in view
    assert 'datetime="2026-12-03T10:00:00+00:00"' in view
    assert ">More documentaries</textarea>" in view


@pytest.mark.parametrize(
    ("played", "says"),
    [(False, "Play a few things"), (True, "after the next library scan")],
)
def test_someone_without_a_portrait_is_told_when_they_will_have_one(
    app, authed_client, conn, played, says
):
    client = authed_client(app, conn, username="amy")
    if played:
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('amy', 'movie', 'Salt Harbour', '2026-12-01T10:00:00+00:00')"
        )
        conn.commit()

    view = _view(client.get("/account?pane=1").text)

    assert "Nothing yet" in view and says in view


def test_no_one_else_sees_a_persons_portrait_not_even_an_admin(app, authed_client, conn):
    viewer = authed_client(app, conn, username="amy")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'amy'")
    _give_portrait(conn, "amy")
    admin = authed_client(app, conn, username="admin")

    assert _SUMMARY in viewer.get("/api/account/taste").text
    for path in ("/account?pane=1", "/api/account/taste"):
        assert "Quiet sea stories" not in admin.get(path).text
    # No address names anyone else's.
    assert admin.get("/api/account/taste?username=amy").text.count("Quiet sea stories") == 0


def test_saving_a_note_keeps_it_and_starts_an_update(app, authed_client, conn, monkeypatch):
    started: list[tuple[str, int]] = []
    monkeypatch.setattr(
        taste_route, "_run", lambda _db, _key, username, run_id: started.append((username, run_id))
    )
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: 7)
    client = authed_client(app, conn, username="amy")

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


def test_saving_the_same_note_again_starts_no_update(app, authed_client, conn, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *_a: None)
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: asked.append("ask") or 1)
    client = authed_client(app, conn, username="amy")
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
    client = authed_client(app, conn, username="amy")

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})

    assert resp.json()["updating"] is False
    # Why it waits, and when the next may begin.
    assert resp.json()["held"] == {"reason": "wait", "next_at": next_at.isoformat()}
    assert started == []


def test_a_person_opening_their_own_pick_is_recorded_and_no_one_elses(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    authed_client(app, conn, username="bob")
    mine = insert_user_pick(conn, "amy", title="Salt Harbour", tmdb_id=11)
    theirs = insert_user_pick(conn, "bob", title="Tessera Station", tmdb_id=22)

    assert client.post(f"/api/watch/picks/{mine}/opened").status_code == 200
    assert client.post(f"/api/watch/picks/{theirs}/opened").status_code == 404

    opened = [r[0] for r in conn.execute("SELECT pick_id FROM user_pick_opens")]
    assert opened == [mine]


def _portrait_json(client):
    return client.get("/api/account/taste/portrait").json()


def test_an_update_shows_as_on_its_way_while_it_is_made_and_no_longer(
    app_factory, authed_client, conn, db_path, monkeypatch
):
    app = app_factory(taste_route.router, conn=conn, state_extras={"db_path": str(db_path)})
    monkeypatch.setattr(tp, "key_state", lambda *_a, **_k: "ok")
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
    asked = now_utc() - timedelta(minutes=20)
    conn.execute("UPDATE taste_portraits SET note_at = ?, asked_at = ?", (asked.isoformat(),) * 2)
    conn.commit()

    assert _portrait_json(client)["held"] == {
        "reason": "wait",
        "next_at": (asked + tp.NOTE_WAIT).isoformat(),
    }
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")
    assert _portrait_json(client)["held"] == {"reason": "off", "next_at": None}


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


def _styles(client):
    return client.get("/api/account/taste/styles").json()


def test_a_persons_styles_list_their_lanes_by_share_then_the_offers(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")

    body = _styles(client)

    assert [(s["key"], s["source"], s["choice"]) for s in body["styles"]] == [
        ("quiet-sea", "lane", 0),
        ("cosy-crime", "lane", 0),
        ("space-opera", "offer", 0),
    ]
    assert body["styles"][0]["anchors"] == [
        {"title": "Salt Harbour", "poster": "/api/watch/img/tmdb/w185/sh.jpg"}
    ]
    assert body["portrait_at"] == "2026-12-03T10:00:00+00:00"
    assert body["thin"] is False


def test_someone_with_no_history_has_a_thin_empty_list(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")

    assert _styles(client) == {"ok": True, "styles": [], "portrait_at": None, "thin": True}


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
    [kept] = _styles(client)["styles"]
    assert (kept["key"], kept["name"], kept["choice"], kept["source"]) == (
        "quiet-sea",
        "Quiet sea stories",
        -1,
        "chosen",
    )
    assert kept["anchors"][0]["poster"] == "/api/watch/img/tmdb/w185/sh.jpg"


def test_choosing_none_clears_the_choice(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    _give_styles(conn, "amy")
    client.put("/api/account/taste/styles/space-opera", json={"choice": 1})

    client.put("/api/account/taste/styles/space-opera", json={"choice": 0})

    assert all(s["choice"] == 0 for s in _styles(client)["styles"])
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
    assert _styles(bob)["styles"] == []
    assert _styles(amy)["styles"][0]["choice"] == 1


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


def test_reading_a_portrait_kept_without_posters_looks_them_up_once_away_from_the_request(
    app, authed_client, conn, monkeypatch
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_FILLING", set())
    monkeypatch.setattr(taste_route, "_fill", lambda _db, _key, username: started.append(username))
    monkeypatch.setattr(taste_route.TmdbClient, "from_db", classmethod(lambda *_a, **_k: object()))
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    for path in ("/api/account/taste/portrait", "/api/account/taste/styles", "/api/account/taste"):
        assert client.get(path).status_code == 200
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
