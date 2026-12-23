"""What templates are given about the signed-in person."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.email_change import start_email_change
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.mail.choices import mark_email_prompt_done
from mediaman.platform.db import set_connection
from mediaman.web import template_context
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository.avatars import avatar_url
from mediaman.web.template_context import signed_in_avatar
from tests.helpers.assets import loaded_files
from tests.helpers.factories import insert_admin_user, insert_settings


def _request(username: str | None, path: str = "/", token: str | None = None) -> Request:
    state = {} if username is None else {"username": username}
    headers = [(b"cookie", f"{HOST_SESSION_COOKIE}={token}".encode())] if token else []
    app = SimpleNamespace(state=SimpleNamespace(config=SimpleNamespace(secret_key="k")))
    path, _, query = path.partition("?")
    scope = {"type": "http", "path": path, "query_string": query.encode(), "headers": headers}
    return Request({**scope, "state": state, "app": app})


def test_the_signed_in_person_s_picture_is_theirs(conn):
    insert_admin_user(conn, username="robin")
    insert_admin_user(conn, username="sam")
    set_connection(conn)

    given = {name: signed_in_avatar(_request(name))["avatar_url"] for name in ("robin", "sam")}

    assert given == {name: avatar_url(conn, name) for name in ("robin", "sam")}
    assert all(given.values())


def test_a_page_for_nobody_reads_no_database(monkeypatch):
    monkeypatch.setattr(template_context, "get_db", lambda: pytest.fail("read the database"))

    assert signed_in_avatar(_request(None)) == {"avatar_url": None, "email_prompt": None}


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("locked"), RuntimeError("no db")])
def test_a_page_is_still_drawn_when_the_picture_cannot_be_read(monkeypatch, failure):
    def fail():
        raise failure

    monkeypatch.setattr(template_context, "get_db", fail)

    assert signed_in_avatar(_request("robin")) == {"avatar_url": None, "email_prompt": None}


def test_the_app_gives_it_to_every_template():
    templates = create_app().state.templates

    assert signed_in_avatar in templates.context_processors


@pytest.fixture
def mail_set_up(conn, monkeypatch):
    """Whether the server can send mail; it can unless the test says otherwise."""
    insert_settings(conn, base_url="https://watch.example.org")
    state = {"on": True}
    monkeypatch.setattr(
        template_context, "load_mailer", lambda conn, key: object() if state["on"] else None
    )
    return state


@pytest.fixture
def robin(conn):
    """robin, with no email, signed in: their session's token."""
    insert_admin_user(conn, username="robin")
    set_connection(conn)
    return create_session(conn, "robin")


def _prompt(username: str, path: str = "/", token: str | None = None) -> str | None:
    return signed_in_avatar(_request(username, path, token))["email_prompt"]


@pytest.mark.parametrize(
    "path", ["/", "/movie/dune-2021-12", "/show/severance-7", "/show/severance-7/season-2"]
)
def test_someone_with_no_email_is_asked_for_one_on_watch(robin, mail_set_up, path):
    assert _prompt("robin", path, robin) == "ask"


def test_a_session_that_answered_is_not_asked_again_and_carries_no_prompt(conn, robin, mail_set_up):
    mark_email_prompt_done(conn, hash_token(robin))

    assert _prompt("robin", "/", robin) is None
    assert _prompt("robin", "/", create_session(conn, "robin")) == "ask"


def test_someone_with_an_email_is_never_asked(conn, robin, mail_set_up):
    conn.execute("UPDATE admin_users SET email = 'robin@example.com' WHERE username = 'robin'")

    assert _prompt("robin", "/", robin) is None


def test_someone_waiting_to_confirm_a_new_address_is_not_asked(conn, robin, mail_set_up):
    start_email_change(conn, "robin", "robin@example.com")

    assert _prompt("robin", "/", robin) is None


def test_nobody_is_asked_where_the_server_cannot_send_mail(robin, mail_set_up):
    mail_set_up["on"] = False

    assert _prompt("robin", "/", robin) is None


def test_nobody_is_asked_while_no_link_could_be_mailed_for_want_of_a_web_address(
    conn, robin, mail_set_up
):
    conn.execute("DELETE FROM settings WHERE key = 'base_url'")

    assert _prompt("robin", "/", robin) is None


@pytest.mark.parametrize(
    "path", ["/watch/play/12", "/tv", "/keep/abc", "/download/abc", "/unsubscribe", "/pair"]
)
def test_no_other_page_asks(robin, mail_set_up, path):
    assert _prompt("robin", path, robin) is None


@pytest.mark.parametrize("you", ["profile/notifications", "profile/email"])
def test_nobody_is_asked_over_the_profile_view_that_adds_an_email(robin, mail_set_up, you):
    assert _prompt("robin", f"/?you={you}", robin) is None


def test_the_watch_page_draws_the_prompt_with_its_files_only_while_it_is_due(
    conn, secret_key, mail_set_up
):
    set_connection(conn)
    insert_admin_user(conn, username="robin")
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    app.state.db = conn
    browser = TestClient(app)
    browser.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "robin"))

    asked = browser.get("/").text
    conn.execute("UPDATE admin_users SET email = 'robin@example.com' WHERE username = 'robin'")
    conn.commit()
    unasked = browser.get("/").text

    assert 'id="email-prompt"' in asked
    assert {"js/core/reauth.js", "js/email-prompt.js", "css/_email_prompt.css"} <= set(
        loaded_files(asked)
    )
    assert 'id="email-prompt"' not in unasked
    assert "js/email-prompt.js" not in loaded_files(unasked)


def test_the_watch_page_draws_no_prompt_once_the_session_has_answered(
    conn, secret_key, mail_set_up
):
    set_connection(conn)
    insert_admin_user(conn, username="robin")
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    app.state.db = conn
    token = create_session(conn, "robin")
    browser = TestClient(app)
    browser.cookies.set(HOST_SESSION_COOKIE, token)
    mark_email_prompt_done(conn, hash_token(token))

    page = browser.get("/").text

    assert 'id="email-prompt"' not in page
    assert not {"js/email-prompt.js", "css/_email_prompt.css"} & set(loaded_files(page))
