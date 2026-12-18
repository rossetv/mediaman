"""Profile › What you like: talking with mediaman of one's taste, one AI answer a message,
counted with search's answers for the day, kept in the person's note and styles."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mediaman.core.time import now_utc
from mediaman.services.openai.client import OpenAIUnavailable
from mediaman.services.openai.recommendations import taste_chat
from mediaman.services.openai.recommendations import taste_portrait as tp
from mediaman.services.openai.recommendations.styles import read_choices
from mediaman.web.repository import search_assist as assist
from mediaman.web.routes import taste as taste_route
from tests.helpers.factories import insert_settings

_PORTRAIT = {
    "lanes": [
        {
            "key": "quiet-sea",
            "name": "Quiet sea stories",
            "share": 60,
            "anchors": [],
            "loves": "Long silences.",
        }
    ],
    "offers": [{"key": "space-opera", "name": "Space opera", "anchors": []}],
    "avoid": [],
    "stretch": {"appetite": "some", "note": ""},
    "summary": "You like quiet films about the sea.",
}


@pytest.fixture
def app(app_factory, conn, tmp_path):
    return app_factory(
        taste_route.router, conn=conn, state_extras={"db_path": str(tmp_path / "unused.db")}
    )


@pytest.fixture
def model(monkeypatch):
    """The model answers with ``answer``, or raises it; ``sent`` holds each prompt."""

    class Fake:
        answer: object = {
            "reply": "Got it: more space opera from now on.",
            "note": "Less horror. More space opera.",
            "choices": [
                {"key": "space-opera", "name": "Space opera", "choice": 1},
                {"key": "not-theirs", "name": "Someone else's", "choice": -1},
            ],
        }
        sent: list[str]

    fake = Fake()
    fake.sent = []

    def ask(job, instructions, prompt, conn, **_):
        fake.sent.append(prompt)
        if isinstance(fake.answer, Exception):
            raise fake.answer
        return [fake.answer]

    monkeypatch.setattr(taste_chat, "ask", ask)
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "ok")
    monkeypatch.setattr(taste_route, "ask_update", lambda *_a: tp.Held("busy"))
    return fake


def _give_portrait(conn, username, note="Less horror."):
    """A portrait of *username*, and a play, so a new one can be made from what they say."""
    conn.execute(
        "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint, note)"
        " SELECT id, ?, 's', '2026-12-03T10:00:00+00:00', 'f', ? FROM admin_users"
        " WHERE username = ?",
        (json.dumps(_PORTRAIT), note, username),
    )
    conn.execute(
        "INSERT INTO played_titles (username, media_type, title, played_at)"
        " VALUES (?, 'movie', 'Salt Harbour', '2026-12-01T10:00:00+00:00')",
        (username,),
    )
    conn.commit()


def _send(client, message="More space opera, please"):
    return client.post("/api/account/taste/chat", json={"message": message})


def _uid(conn, username):
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


def _said(conn, username):
    return taste_chat.read_chat(conn, _uid(conn, username))


def test_a_message_is_answered_and_kept_in_the_note_the_styles_and_the_chat(
    app, authed_client, conn, model
):
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    left = client.get("/api/account/taste/portrait").json()["left"]

    body = _send(client).json()

    assert body == {
        "ok": True,
        "status": "done",
        "reply": "Got it: more space opera from now on.",
        "note": "Less horror. More space opera.",
        "choices": [{"key": "space-opera", "name": "Space opera", "choice": 1}],
        "left": left - 1,
        # The note changed, but a portrait was being made, so no update began from it.
        "updating": False,
        "updating_by": None,
        "held": {"reason": "busy", "next_at": None},
    }
    [prompt] = model.sent
    assert "Quiet sea stories" in prompt and "space-opera: Space opera" in prompt
    assert "Their own note: Less horror." in prompt
    assert "Their message: More space opera, please" in prompt
    assert [(m.role, m.text) for m in _said(conn, "amy")] == [
        ("person", "More space opera, please"),
        ("mediaman", "Got it: more space opera from now on."),
    ]
    # Only the style the answer chose is kept as chosen.
    assert {c.key: c.choice for c in read_choices(conn, _uid(conn, "amy"))} == {"space-opera": 1}


def test_a_changed_note_asks_for_a_new_portrait_as_saving_it_does(
    app, authed_client, conn, model, monkeypatch
):
    asked: list[str] = []
    started: list[int] = []
    monkeypatch.setattr(taste_route, "ask_update", lambda _c, name, *_a: asked.append(name) or 9)
    monkeypatch.setattr(taste_route, "_run", lambda *a: started.append(a[-1]))
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    body = _send(client).json()

    note_at = conn.execute("SELECT note_at FROM taste_portraits").fetchone()[0]
    assert asked == ["amy"] and note_at is not None
    assert (body["updating"], body["updating_by"], body["held"], started) == (
        True,
        "person",
        None,
        [9],
    )


def test_the_earlier_messages_are_sent_with_the_new_one(app, authed_client, conn, model):
    client = authed_client(app, conn, username="amy")
    _send(client, "First thing")

    _send(client, "Second thing")

    assert "- They: First thing" in model.sent[1]
    assert "Their message: Second thing" in model.sent[1]


def test_a_chat_counts_against_the_same_daily_answers_as_search(app, authed_client, conn, model):
    insert_settings(conn, ai_questions_per_day="1")
    client = authed_client(app, conn, username="amy")
    _send(client)

    body = _send(client).json()

    assert body == {"ok": True, "status": "limit", "left": 0}
    assert len(model.sent) == 1


def test_with_the_ai_off_nothing_is_asked(app, authed_client, conn, model, monkeypatch):
    monkeypatch.setattr(taste_route, "key_state", lambda *_a: "no_key")
    client = authed_client(app, conn, username="amy")

    assert _send(client).json() == {"ok": True, "status": "off"}
    assert client.get("/api/account/taste/portrait").json()["available"] is False
    assert model.sent == []


def test_when_no_answer_comes_nothing_is_kept(app, authed_client, conn, model):
    model.answer = OpenAIUnavailable()
    client = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")

    resp = _send(client)

    assert resp.status_code == 502
    assert _said(conn, "amy") == []
    assert conn.execute("SELECT note FROM taste_portraits").fetchone()[0] == "Less horror."


def test_no_one_sees_or_steers_another_persons_chat(app, authed_client, conn, model):
    amy = authed_client(app, conn, username="amy")
    _give_portrait(conn, "amy")
    _send(amy)
    bob = authed_client(app, conn, username="bob")

    assert _said(conn, "bob") == []
    # Bob has no styles: the model's choice of amy's is not his to make.
    assert _send(bob).json()["choices"] == []
    assert "space-opera" not in model.sent[1]
    assert conn.execute("SELECT COUNT(*) FROM user_style_choices").fetchone()[0] == 1


@pytest.mark.parametrize(("message", "status"), [("x" * 501, 422), ("   \n ", 400), ("", 422)])
def test_a_message_that_is_not_one_is_refused(app, authed_client, conn, model, message, status):
    client = authed_client(app, conn, username="amy")

    assert _send(client, message).status_code == status
    assert model.sent == []


def test_only_the_last_forty_messages_are_kept(conn):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('amy', 'h', '2020')"
    )
    user_id = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
    at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    for n in range(25):
        taste_chat.add_exchange(conn, user_id, f"message {n}", f"reply {n}", at)

    kept = taste_chat.read_chat(conn, user_id)

    assert len(kept) == 40
    assert (kept[0].text, kept[-1].text) == ("message 5", "reply 24")


def test_a_message_from_the_page_of_another_account_is_refused_and_asks_nothing(
    app, authed_client, conn, model
):
    client = authed_client(app, conn, username="amy")

    resp = client.post(
        "/api/account/taste/chat",
        json={"message": "More space opera"},
        headers={"X-Assist-Account": "not-this-account"},
    )

    assert (resp.status_code, resp.json()["error"]) == (409, "other_account")
    assert model.sent == []
    assert conn.execute("SELECT COUNT(*) FROM user_ai_runs").fetchone()[0] == 0


def test_a_chat_that_is_busy_gives_search_no_run_to_adopt(app, authed_client, conn, model):
    client = authed_client(app, conn, username="amy")
    user_id = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
    assist.start_run(conn, user_id, assist.CHAT, now_utc())

    resp = _send(client)

    assert (resp.status_code, resp.json()["error"]) == (409, "chatting")
    assert model.sent == []


def test_an_answer_whose_run_was_closed_meanwhile_is_not_kept(
    app, authed_client, conn, model, monkeypatch
):
    client = authed_client(app, conn, username="amy")
    answered = taste_chat.ask

    def stopped_while_asking(*args, **kwargs):
        args[3].execute("UPDATE user_ai_runs SET status = 'cancelled'")
        args[3].commit()
        return answered(*args, **kwargs)

    monkeypatch.setattr(taste_chat, "ask", stopped_while_asking)

    resp = _send(client)

    assert resp.status_code == 502
    assert _said(conn, "amy") == []
