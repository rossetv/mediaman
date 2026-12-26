"""Integration: Claude connects to the real app and calls tools over /mcp.

Drives the published protocol the way Claude does, through ``create_app`` with the real
middleware and routes: discovery, dynamic registration, authorize with PKCE, a signed-in
person approving, the token exchange, then MCP calls, refresh, and the ways a connection ends.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth import passkeys, second_step
from mediaman.domain.auth.oauth.store import open_window
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.mcp.server import start as start_mcp
from mediaman.web.routes import auth as auth_routes
from mediaman.web.routes import oauth as oauth_routes
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator

BASE = "https://media.example.test"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
PASSWORD = "Tr0ub4dor&3-horse-battery"
NEW_PASSWORD = "Correct-Horse-9-Battery-Staple"
ORIGIN = {"origin": BASE}
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-06-18",
}


@dataclass(frozen=True)
class Connection:
    client_id: str
    access: str
    refresh: str


@dataclass(frozen=True)
class World:
    claude: TestClient  # Claude's servers: no cookies, only the protocol
    app: FastAPI
    conn: object
    passkey: Authenticator  # sam's: an admin on an https address signs in and allows with it

    def browser(self) -> TestClient:
        return TestClient(self.app, base_url=BASE, follow_redirects=False)


@pytest.fixture
def world(conn, secret_key, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    for limiter in (
        oauth_routes._register_limiter,
        oauth_routes._token_client_limiter,
        oauth_routes._token_ip_limiter,
        oauth_routes._authorize_limiter,
        auth_routes._limiter,
        auth_routes._success_limiter,
    ):
        limiter.reset()
    set_connection(conn)
    insert_settings(conn, base_url=BASE)
    create_user(conn, "sam", PASSWORD, enforce_policy=False, role="admin")
    create_user(conn, "jo", PASSWORD, enforce_policy=False, role="viewer")
    passkey = _make_passkey(conn, "sam")

    from mediaman.main import create_app

    app = create_app()
    app.state.config = Config(secret_key=secret_key)

    @contextlib.asynccontextmanager
    async def only_mcp(app):
        stack = await start_mcp(app)
        yield
        await stack.aclose()

    # The real startup would bootstrap a database and the schedulers; only /mcp needs running.
    app.router.lifespan_context = only_mcp
    with TestClient(app, base_url=BASE, follow_redirects=False) as claude:
        yield World(claude, app, conn, passkey)


def _make_passkey(conn, username: str) -> Authenticator:
    device = Authenticator(origin=BASE)
    session = create_session(conn, username)
    challenge_id, options = passkeys.register_options(conn, username, session_token=session)
    passkeys.register(
        conn,
        username,
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=session,
        name="Phone",
    )
    # Without saved recovery codes a sign-in stops to ask for them.
    made = second_step.make_codes(conn, username, "0123456789abcdef" * 4)
    second_step.mark_saved(conn, username, made.id)
    return device


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def sign_in(world: World, browser: TestClient, username: str, next_path: str = "/") -> None:
    if username != "sam":
        resp = browser.post(
            "/login",
            params={"next": next_path},
            data={"username": username, "password": PASSWORD},
            headers=ORIGIN,
        )
        assert resp.headers["location"] == next_path, resp.text[:200]
        return
    asked = browser.post("/api/auth/passkey/options", headers=ORIGIN).json()
    resp = browser.post(
        "/api/auth/passkey",
        json={
            "id": asked["id"],
            "credential": world.passkey.use(asked["publicKey"]),
            "next": next_path,
        },
        headers=ORIGIN,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["next"] == next_path


def register(world: World) -> str:
    resp = world.claude.post(
        "/oauth/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [CALLBACK],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["client_id"]


def authorize_url(client_id: str, challenge: str, state: str = "st-1") -> str:
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": f"{BASE}/mcp",
    }
    return "/oauth/authorize?" + urlencode(query)


def approve(world: World, browser: TestClient, url: str, username: str) -> str:
    """Follow Claude's authorize link as a person: sign in if asked, press Allow. Returns the code."""
    user_id = world.conn.execute(
        "SELECT id FROM admin_users WHERE username = ?", (username,)
    ).fetchone()[0]
    open_window(world.conn, user_id)
    resp = browser.get(url)
    assert resp.status_code == 303
    consent = resp.headers["location"]
    assert consent.startswith("/oauth/consent?req=")
    resp = browser.get(consent)
    if resp.status_code in (302, 303):  # not signed in: the sign-in page, then back
        login = urlsplit(resp.headers["location"])
        assert login.path == "/login"
        sign_in(world, browser, username, parse_qs(login.query)["next"][0])
        resp = browser.get(consent)
    assert resp.status_code == 200
    assert "Allow Claude to use your library?" in resp.text
    req = parse_qs(urlsplit(consent).query)["req"][0]
    form = {"req": req, "decision": "allow"}
    if username == "sam":
        asked = browser.post("/oauth/consent/options", json={"req": req}, headers=ORIGIN).json()
        credential = world.passkey.use(asked["publicKey"])
        form["passkey"] = json.dumps({"id": asked["id"], "credential": credential})
    else:
        form["password"] = PASSWORD
    resp = browser.post("/oauth/consent", data=form, headers=ORIGIN)
    assert resp.status_code == 303
    target = urlsplit(resp.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
    params = parse_qs(target.query)
    assert params["state"] == ["st-1"]
    return params["code"][0]


def exchange(world: World, client_id: str, code: str, verifier: str):
    return world.claude.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
            "resource": f"{BASE}/mcp",
        },
    )


def connect(world: World, username: str) -> Connection:
    """The whole connect flow for *username*, in a fresh browser."""
    client_id = register(world)
    verifier, challenge = _pkce()
    code = approve(world, world.browser(), authorize_url(client_id, challenge), username)
    resp = exchange(world, client_id, code, verifier)
    assert resp.status_code == 200, resp.text
    tokens = resp.json()
    assert tokens["token_type"] == "Bearer"
    return Connection(client_id, tokens["access_token"], tokens["refresh_token"])


def refresh(world: World, connection: Connection, token: str | None = None):
    return world.claude.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": connection.client_id,
            "refresh_token": token or connection.refresh,
        },
    )


def rpc(client: TestClient, access: str, method: str, params: dict | None = None):
    return client.post(
        "/mcp",
        headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
    )


def call(client: TestClient, access: str, name: str, **arguments):
    resp = rpc(client, access, "tools/call", {"name": name, "arguments": arguments})
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def tool_names(client: TestClient, access: str) -> set[str]:
    resp = rpc(client, access, "tools/list")
    assert resp.status_code == 200, resp.text
    return {t["name"] for t in resp.json()["result"]["tools"]}


def rate(conn, username: str, tmdb_id: int, title: str) -> None:
    uid = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]
    conn.execute(
        "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, year, updated_at)"
        " VALUES (?, 'movie', ?, 2, ?, 2001, 'x')",
        (uid, tmdb_id, title),
    )
    conn.commit()


def test_claude_discovers_registers_is_approved_and_calls_a_tool(world):
    anonymous = world.claude.post("/mcp", headers=MCP_HEADERS, json={})
    assert anonymous.status_code == 401
    challenge = anonymous.headers["www-authenticate"]
    assert (
        challenge == f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"'
    )

    resource = world.claude.get(urlsplit(challenge.split('"')[1]).path).json()
    assert resource["resource"] == f"{BASE}/mcp"
    server_url = urlsplit(resource["authorization_servers"][0])
    meta = world.claude.get(f"/.well-known/oauth-authorization-server{server_url.path.rstrip('/')}")
    meta = meta.json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    for endpoint in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        assert meta[endpoint].startswith(BASE + "/oauth/")

    connection = connect(world, "sam")

    init = rpc(
        world.claude,
        connection.access,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "claude-ai", "version": "0"},
        },
    )
    assert init.status_code == 200, init.text
    assert init.json()["result"]["serverInfo"]["name"] == "mediaman"
    assert "my_taste" in tool_names(world.claude, connection.access)

    rate(world.conn, "sam", 10, "Sam Film")
    result = call(world.claude, connection.access, "my_taste")
    assert [r["title"] for r in result["structuredContent"]["ratings"]] == ["Sam Film"]


def test_a_code_cannot_be_used_without_its_verifier_or_twice(world):
    client_id = register(world)
    verifier, challenge = _pkce()
    code = approve(world, world.browser(), authorize_url(client_id, challenge), "sam")

    assert exchange(world, client_id, code, "w" * 50).status_code == 400
    # The wrong try spent it: even the right verifier is now refused.
    assert exchange(world, client_id, code, verifier).status_code == 400


def test_denying_sends_the_browser_back_to_claude_with_a_refusal(world):
    client_id = register(world)
    _, challenge = _pkce()
    browser = world.browser()
    sign_in(world, browser, "sam")
    consent = browser.get(authorize_url(client_id, challenge)).headers["location"]
    req = parse_qs(urlsplit(consent).query)["req"][0]

    resp = browser.post("/oauth/consent", data={"req": req, "decision": "deny"}, headers=ORIGIN)

    query = parse_qs(urlsplit(resp.headers["location"]).query)
    assert query["error"] == ["access_denied"] and "code" not in query
    assert world.conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 0


def test_a_viewer_is_not_offered_admin_tools_and_cannot_call_one(world):
    admin = connect(world, "sam")
    viewer = connect(world, "jo")

    admin_tools = tool_names(world.claude, admin.access)
    viewer_tools = tool_names(world.claude, viewer.access)

    assert "library_list" in admin_tools
    assert "library_list" not in viewer_tools
    assert viewer_tools < admin_tools
    refused = call(world.claude, viewer.access, "library_list")
    assert refused["isError"] is True
    assert "not allowed" in refused["content"][0]["text"]
    assert call(world.claude, admin.access, "library_list").get("isError") is not True


def test_two_users_calling_at_once_each_see_only_their_own_data(world):
    sam, jo = connect(world, "sam"), connect(world, "jo")
    rate(world.conn, "sam", 10, "Sam Film")
    rate(world.conn, "jo", 20, "Jo Film")
    start = threading.Barrier(2)

    def calls(access: str) -> list[list[str]]:
        start.wait()
        results = [call(world.claude, access, "my_taste") for _ in range(8)]
        return [[r["title"] for r in x["structuredContent"]["ratings"]] for x in results]

    with ThreadPoolExecutor(2) as pool:
        sam_seen, jo_seen = pool.map(calls, [sam.access, jo.access])

    assert sam_seen == [["Sam Film"]] * 8
    assert jo_seen == [["Jo Film"]] * 8


def test_refreshing_rotates_the_token_and_the_new_pair_works(world):
    connection = connect(world, "sam")

    resp = refresh(world, connection)

    assert resp.status_code == 200, resp.text
    renewed = resp.json()
    assert renewed["refresh_token"] != connection.refresh
    assert tool_names(world.claude, renewed["access_token"])
    assert refresh(world, connection, renewed["refresh_token"]).status_code == 200


def test_a_spent_refresh_token_replayed_later_ends_the_connection(world):
    connection = connect(world, "sam")
    second = refresh(world, connection).json()
    third = refresh(world, connection, second["refresh_token"]).json()
    assert rpc(world.claude, third["access_token"], "tools/list").status_code == 200

    replay = refresh(world, connection)

    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"
    # The thief's replay also ends the honest chain.
    assert rpc(world.claude, third["access_token"], "tools/list").status_code == 401
    assert refresh(world, connection, third["refresh_token"]).status_code == 400


def test_two_refreshes_with_the_same_token_at_once_leave_one_chain(world):
    connection = connect(world, "sam")
    start = threading.Barrier(2)

    def go(_):
        start.wait()
        return refresh(world, connection)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(go, range(2))

    answers = [r for r in (first, second) if r.status_code == 200]
    assert answers, (first.text, second.text)
    for refused in (r for r in (first, second) if r.status_code != 200):
        assert refused.json()["error"] == "invalid_grant"
    # Whoever won, there is one refresh token in play and one connection behind it.
    assert len({r.json()["refresh_token"] for r in answers}) == 1
    assert world.conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 1
    for r in answers:
        assert tool_names(world.claude, r.json()["access_token"])
    assert refresh(world, connection, answers[0].json()["refresh_token"]).status_code == 200


def test_changing_the_password_ends_the_connection_on_its_next_call(world):
    connection = connect(world, "sam")
    other = connect(world, "jo")
    assert tool_names(world.claude, connection.access)

    browser = world.browser()
    sign_in(world, browser, "sam")
    changed = browser.post(
        "/api/users/change-password",
        json={"old_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=ORIGIN,
    )
    assert changed.status_code == 200, changed.text

    assert rpc(world.claude, connection.access, "tools/list").status_code == 401
    assert refresh(world, connection).status_code == 400
    assert rpc(world.claude, other.access, "tools/list").status_code == 200
