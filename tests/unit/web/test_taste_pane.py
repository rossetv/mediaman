"""Profile › What mediaman thinks you like: a person's taste portrait, shown to them alone, and
their own note to it; and the picks they open."""

from __future__ import annotations

import json
import threading
from unittest.mock import MagicMock

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.web.routes import taste as taste_route
from mediaman.web.routes.account import router as account_router
from tests.helpers.factories import insert_user_pick
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
conn_wrapper = MagicMock()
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
    assert "Quiet sea stories" in view and "About 60%" in view
    assert "Like Salt Harbour, Tessera Station" in view
    # A lane kept from before lanes had keys is bound by one made of its name, as its style is.
    assert '<li class="tp-lane" data-key="quiet-sea-stories">' in view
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
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda _db, _key, username: started.append(username))
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: True)
    client = authed_client(app, conn, username="amy")

    resp = client.put("/api/account/taste/note", json={"note": "I have gone off horror"})

    assert resp.json() == {"ok": True, "note": "I have gone off horror", "updating": True}
    assert started == ["amy"]
    stored = conn.execute("SELECT note FROM taste_portraits").fetchone()
    assert stored["note"] == "I have gone off horror"


def test_saving_the_same_note_again_starts_no_update(app, authed_client, conn, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *_a: None)
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: asked.append("ask") or True)
    client = authed_client(app, conn, username="amy")
    client.put("/api/account/taste/note", json={"note": "More comedy"})

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})

    assert resp.json()["updating"] is False
    assert asked == ["ask"]


def test_a_note_saved_when_no_update_may_start_waits_for_the_next(
    app, authed_client, conn, monkeypatch
):
    started: list[str] = []
    monkeypatch.setattr(taste_route, "_run", lambda *a: started.append(a))
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: False)
    client = authed_client(app, conn, username="amy")

    resp = client.put("/api/account/taste/note", json={"note": "More comedy"})

    assert resp.json()["updating"] is False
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


def test_an_update_shows_as_on_its_way_while_it_is_made_and_no_longer(
    app, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: True)
    seen: list[str] = []

    def make(conn, username, now, *, secret_key, **_):
        seen.append(client.get("/api/account/taste").text)
        raise RuntimeError("no answer")

    monkeypatch.setattr(taste_route, "make_portrait", make)
    monkeypatch.setattr(taste_route, "open_thread_connection", lambda _p: conn_wrapper)
    client = authed_client(app, conn, username="amy")

    client.put("/api/account/taste/note", json={"note": "More comedy"})
    for thread in threading.enumerate():
        if thread.name == "taste-portrait":
            thread.join(5)

    assert "Working it out" in seen[0]
    assert "data-updating" not in client.get("/api/account/taste").text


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
