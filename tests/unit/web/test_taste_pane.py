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
