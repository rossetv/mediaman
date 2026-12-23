"""A person's own email choices, and the add-your-email prompt of their session."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.mail.choices import email_prompt_done, user_choices
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.users import notifications
from mediaman.web.routes.users import router as users_router
from mediaman.web.routes.watch import catalog_api
from tests.helpers.factories import insert_settings

_ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_factory, authed_client, conn):
    return authed_client(app_factory(users_router, conn=conn), conn, username="amy")


def test_a_person_reads_their_choices_and_email(client, conn):
    conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    conn.commit()

    body = client.get("/api/users/me/notifications").json()

    assert body == {
        "ok": True,
        "weekly": True,
        "ready": True,
        "updates": True,
        "email": "amy@example.com",
        "mail_ready": False,
        "mail": None,
    }


def test_the_answer_says_whether_the_server_can_send_mail(client, monkeypatch):
    monkeypatch.setattr(notifications, "load_mailer", lambda conn, key: object())

    assert client.get("/api/users/me/notifications").json()["mail_ready"] is True


@pytest.mark.parametrize(("site", "mail"), [("", None), ("https://media.example.com", "none")])
def test_someone_with_no_email_is_told_of_it_only_where_one_can_be_saved(
    client, conn, monkeypatch, site, mail
):
    monkeypatch.setattr(catalog_api, "load_mailer", lambda conn, key: object())
    insert_settings(conn, base_url=site)

    assert client.get("/api/users/me/notifications").json()["mail"] == mail


def test_a_switch_flipped_is_stored_alone_and_answered(client, conn):
    resp = client.patch("/api/users/me/notifications", json={"updates": False})

    assert resp.json()["updates"] is False
    assert user_choices(conn, "amy") == {"weekly": True, "ready": True, "updates": False}


@pytest.mark.parametrize("body", [{"weekly": "no"}, {"weekly": 0}, {"other": True}])
def test_anything_but_a_known_switch_set_to_true_or_false_is_refused(client, conn, body):
    assert client.patch("/api/users/me/notifications", json=body).status_code == 422
    assert user_choices(conn, "amy") == {"weekly": True, "ready": True, "updates": True}


def test_signed_out_gets_nothing(app_factory, conn):
    client = TestClient(app_factory(users_router, conn=conn))
    assert client.get("/api/users/me/notifications").status_code == 401
    assert client.post("/api/users/me/email-prompt").status_code == 401


def test_the_email_prompt_answered_is_marked_for_this_session_only(client, conn):
    from mediaman.domain.auth.session_store import create_session

    other = create_session(conn, "amy")

    assert client.post("/api/users/me/email-prompt").status_code == 200

    this = client.cookies.get(HOST_SESSION_COOKIE)
    assert email_prompt_done(conn, hash_token(this)) is True
    assert email_prompt_done(conn, hash_token(other)) is False


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/users/me/notifications", None),
        ("PATCH", "/api/users/me/notifications", {"weekly": False}),
        ("POST", "/api/users/me/email-prompt", None),
    ],
)
def test_a_viewer_reaches_their_own_choices(guarded_app, conn, viewer_client, method, path, body):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.request(method, path, json=body, headers=_ORIGIN)

    assert resp.status_code == 204
    assert [(m, p) for m, p, _ in reached] == [(method, path)]


def test_an_admin_sees_each_users_choices_in_the_user_list(client, conn):
    from mediaman.domain.mail.choices import set_choices

    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('vic', 'h', '2026', 'viewer')"
    )
    conn.commit()
    set_choices(conn, "vic", weekly=False, updates=False)

    users = {u["username"]: u for u in client.get("/api/users").json()["users"]}

    assert {k: users["vic"][k] for k in ("notify_weekly", "notify_ready", "notify_updates")} == {
        "notify_weekly": False,
        "notify_ready": True,
        "notify_updates": False,
    }
    assert users["amy"]["notify_weekly"] is True
