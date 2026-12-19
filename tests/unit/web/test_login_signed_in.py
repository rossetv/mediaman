"""The sign-in page opened by somebody who is signed in, and the cookie a session keeps.

A person signed in goes on from the sign-in page to the app; where the page is drawn for them
all the same, it is drawn as for nobody, with no remote over its form. A session whose browser
holds a ``SameSite=Strict`` cookie is given a ``Lax`` one by the pages it opens.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.auth import _limiter

_ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def app(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    _limiter.reset()
    set_connection(conn)
    create_user(conn, "person", "Correct-Horse-9-battery", enforce_policy=False, role="viewer")
    return create_app()


@pytest.fixture
def token(conn, app):
    return create_session(conn, "person", remember=True)


@pytest.fixture
def signed_in(app, token):
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client


def _session_cookies(resp) -> list[str]:
    return [
        header
        for header in resp.headers.get_list("set-cookie")
        if header.startswith(f"{HOST_SESSION_COOKIE}=")
    ]


@pytest.mark.parametrize(
    ("address", "goes_to"),
    [
        ("/login", "/"),
        ("/login?next=%2Fwatch%2Fshow%2F6316%3Fseason%3D4", "/watch/show/6316?season=4"),
        ("/login?next=%2F%2Fevil.example%2F", "/"),
        ("/login?next=https%3A%2F%2Fevil.example%2F", "/"),
    ],
)
def test_the_sign_in_page_sends_a_person_signed_in_on_to_the_app(signed_in, address, goes_to):
    resp = signed_in.get(address)

    assert resp.status_code == 302
    assert resp.headers["location"] == goes_to


@pytest.mark.parametrize("why", ["expired", "safety", "1"])
def test_a_person_sent_to_sign_in_for_a_reason_is_not_sent_back(signed_in, why):
    """A page sends its person here when a call of its own is refused: sent back to that page,
    they would go round for ever."""
    resp = signed_in.get(f"/login?out={why}&next=%2Fsettings")

    assert resp.status_code == 200
    assert 'name="password"' in resp.text


def test_the_sign_in_page_opens_for_nobody_signed_in(app):
    resp = TestClient(app, follow_redirects=False).get("/login?next=%2Fsettings")

    assert resp.status_code == 200
    assert 'name="password"' in resp.text
    assert "data-signed-in" not in resp.text


def _refused(client: TestClient):
    return client.post("/login", data={"username": "person", "password": "wrong"}, headers=_ORIGIN)


@pytest.mark.parametrize(
    "page", [lambda client: client.get("/login?out=expired"), _refused], ids=["sent", "refused"]
)
def test_the_sign_in_page_never_holds_the_remote_of_whoever_is_signed_in(signed_in, page):
    resp = page(signed_in)

    assert resp.status_code == 200
    assert 'id="tv-remote"' not in resp.text
    assert 'id="tv-mini"' not in resp.text
    assert "/static/bundle/app" not in resp.text
    assert "/static/bundle/site.js" in resp.text
    # What tells signed-out.js that somebody is signed in, now that the remote does not.
    assert "data-signed-in" in resp.text


def _lax(header: str) -> bool:
    return "samesite=lax" in header.lower()


def test_a_page_sets_a_strict_cookie_again_as_lax_with_its_token_and_end(signed_in, conn, token):
    conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.commit()
    ends = datetime.fromisoformat(
        conn.execute("SELECT expires_at FROM admin_sessions").fetchone()["expires_at"]
    )

    [header] = _session_cookies(signed_in.get("/login?out=expired"))

    assert header.startswith(f"{HOST_SESSION_COOKIE}={token};")
    assert _lax(header)
    assert "httponly" in header.lower()
    assert "secure" in header.lower()
    max_age = int(header.lower().split("max-age=")[1].split(";")[0])
    left = (ends - datetime.now(ends.tzinfo)).total_seconds()
    assert left - 60 <= max_age <= left


def test_a_session_issued_a_lax_cookie_is_sent_none_again(signed_in):
    assert _session_cookies(signed_in.get("/login?out=expired")) == []


def test_only_a_page_carries_the_cookie_again(signed_in, conn):
    conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.commit()

    called = signed_in.get("/api/tvs")
    moved = signed_in.get("/login")
    refused = _refused(signed_in)

    assert called.status_code == 200
    assert _session_cookies(called) == []
    assert moved.status_code == 302
    assert _session_cookies(moved) == []
    assert _session_cookies(refused) == []


def test_signing_in_leaves_one_cookie_the_new_session_s(signed_in, conn, token):
    conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.commit()

    resp = signed_in.post(
        "/login",
        data={"username": "person", "password": "Correct-Horse-9-battery"},
        headers=_ORIGIN,
    )

    [header] = _session_cookies(resp)
    assert not header.startswith(f"{HOST_SESSION_COOKIE}={token};")
    assert _lax(header)
    assert [row["lax_cookie"] for row in conn.execute("SELECT * FROM admin_sessions")] == [1]


def test_nobody_signed_in_is_sent_no_cookie(app, conn):
    conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.commit()
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, "0" * 64)

    assert _session_cookies(client.get("/login?out=expired")) == []


def test_a_page_a_cache_may_keep_is_sent_no_cookie(conn, token):
    """The cookie goes only on an answer no cache keeps: one with a cache time of its own
    would hand it to whoever is served the copy."""
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from mediaman.web.middleware.strict_session_cookie import StrictSessionCookieMiddleware

    conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.commit()
    page = FastAPI()

    @page.get("/kept")
    def kept(request: Request) -> HTMLResponse:
        request.state.username = "person"
        return HTMLResponse("<p>kept</p>", headers={"Cache-Control": "private, max-age=60"})

    @page.get("/fresh")
    def fresh(request: Request) -> HTMLResponse:
        request.state.username = "person"
        return HTMLResponse("<p>fresh</p>")

    page.add_middleware(StrictSessionCookieMiddleware)
    client = TestClient(page, base_url="https://testserver")
    client.cookies.set(HOST_SESSION_COOKIE, token)

    assert _session_cookies(client.get("/kept")) == []
    assert len(_session_cookies(client.get("/fresh"))) == 1
