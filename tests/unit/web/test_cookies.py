"""Tests for `mediaman.web.cookies`.

Covers the public surface of the cookies module:
  - ``SESSION_COOKIE_MAX_AGE`` — constant sanity
  - ``set_session_cookie`` — name and attributes, Secure and not
  - ``read_session_token`` — which name counts, Secure and not
  - ``clear_session_cookie`` — both names cleared
  - no module outside ``web/cookies.py`` spells the cookie's name

``is_request_secure`` and ``_secure_cookie_override`` are exercised by
`tests.unit.web.test_auth_routes` which still owns the broader
secure-cookie scheme behaviour suite.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.testclient import TestClient
from starlette.responses import Response

import mediaman
from mediaman.web.cookies import (
    HOST_SESSION_COOKIE,
    PLAIN_SESSION_COOKIE,
    SESSION_COOKIE_MAX_AGE,
    clear_session_cookie,
    is_request_secure,
    read_session_token,
    session_cookie_name,
    set_session_cookie,
)


@pytest.fixture
def secure(monkeypatch):
    """Cookies Secure: the default, with nothing set."""
    monkeypatch.delenv("MEDIAMAN_FORCE_SECURE_COOKIES", raising=False)


@pytest.fixture
def insecure(monkeypatch):
    """The operator's opt-out for plain http."""
    monkeypatch.setenv("MEDIAMAN_FORCE_SECURE_COOKIES", "false")


def _attributes(header: str) -> tuple[str, str, dict[str, str]]:
    """Split one Set-Cookie value into its name, its value and its lower-cased attributes."""
    first, *rest = [part.strip() for part in header.split(";")]
    name, _, value = first.partition("=")
    attrs = {}
    for part in rest:
        key, _, val = part.partition("=")
        attrs[key.lower()] = val
    return name, value, attrs


def _set_cookies(resp) -> dict[str, tuple[str, dict[str, str]]]:
    """Every Set-Cookie on *resp*, by cookie name."""
    found = {}
    for header in resp.headers.get_list("set-cookie"):
        name, value, attrs = _attributes(header)
        found[name] = (value, attrs)
    return found


def test_session_cookie_max_age_is_24_hours():
    assert SESSION_COOKIE_MAX_AGE == 86400


def test_the_cookie_is_host_prefixed_exactly_while_it_is_secure():
    assert session_cookie_name(secure=True) == "__Host-session_token" == HOST_SESSION_COOKIE
    assert session_cookie_name(secure=False) == "session_token" == PLAIN_SESSION_COOKIE


class TestSetSessionCookie:
    def _set(self, *, secure: bool, token: str = "tok") -> tuple[str, str, dict[str, str]]:
        resp = JSONResponse({"ok": True})
        set_session_cookie(resp, token, secure=secure)
        return _attributes(resp.headers["set-cookie"])

    def test_a_secure_cookie_meets_what_browsers_ask_of_a_host_cookie(self):
        """``__Host-`` is refused unless Secure, Path=/ and without Domain."""
        name, value, attrs = self._set(secure=True, token="abc123")
        assert (name, value) == (HOST_SESSION_COOKIE, "abc123")
        assert "secure" in attrs
        assert attrs["path"] == "/"
        assert "domain" not in attrs

    def test_a_cookie_that_is_not_secure_keeps_the_plain_name(self):
        name, value, attrs = self._set(secure=False, token="abc123")
        assert (name, value) == (PLAIN_SESSION_COOKIE, "abc123")
        assert "secure" not in attrs
        assert attrs["path"] == "/"
        assert "domain" not in attrs

    @pytest.mark.parametrize("secure", [True, False])
    def test_cookie_is_httponly_samesite_lax_for_24_hours(self, secure):
        """Lax, not Strict: a Strict cookie is left out of a page opened from a link outside
        the site, which would show the person signed in the sign-in page."""
        _, _, attrs = self._set(secure=secure)
        assert "httponly" in attrs
        assert attrs["samesite"].lower() == "lax"
        assert attrs["max-age"] == "86400"


def _app() -> FastAPI:
    """A bare app that says which token it was given."""
    app = FastAPI()

    @app.get("/token")
    def token(session_token: str | None = Depends(read_session_token)) -> PlainTextResponse:
        return PlainTextResponse(session_token or "none")

    @app.post("/out")
    def out(request: Request) -> Response:
        resp = Response(status_code=204)
        clear_session_cookie(resp, secure=is_request_secure())
        return resp

    return app


def _client(cookies: dict[str, str]) -> TestClient:
    client = TestClient(_app(), base_url="https://testserver")
    for name, value in cookies.items():
        client.cookies.set(name, value)
    return client


@pytest.mark.usefixtures("secure")
class TestWhileSecure:
    def test_the_host_cookie_is_read(self):
        assert _client({HOST_SESSION_COOKIE: "good"}).get("/token").text == "good"

    def test_a_plain_cookie_is_not_taken_as_the_session(self):
        """Taking it would let a planted cookie sign the victim into the planter's account."""
        resp = _client({PLAIN_SESSION_COOKIE: "planted"}).get("/token")
        assert resp.text == "none"

    def test_a_plain_cookie_beside_the_host_cookie_does_not_win(self):
        resp = _client({HOST_SESSION_COOKIE: "good", PLAIN_SESSION_COOKIE: "planted"}).get("/token")
        assert resp.text == "good"

    def test_signing_out_clears_both_names_once_each(self):
        resp = _client({HOST_SESSION_COOKIE: "good", PLAIN_SESSION_COOKIE: "old"}).post("/out")
        headers = resp.headers.get_list("set-cookie")
        assert len(headers) == 2
        cleared = _set_cookies(resp)
        assert set(cleared) == {HOST_SESSION_COOKIE, PLAIN_SESSION_COOKIE}
        for _, attrs in cleared.values():
            assert attrs["max-age"] == "0"
            assert attrs["path"] == "/"
            assert "secure" in attrs

    @pytest.mark.parametrize(
        ("base_url", "headers", "proxies"),
        [
            ("http://testserver", {}, ""),
            ("https://testserver", {}, ""),
            ("http://testserver", {"x-forwarded-proto": "http"}, "0.0.0.0/0"),
            ("http://testserver", {"x-forwarded-proto": "https"}, ""),
        ],
    )
    def test_nothing_a_request_carries_changes_the_name(
        self, monkeypatch, base_url, headers, proxies
    ):
        """One name for every request, or a cookie set by one would be missed by the next and
        the person signed out on every page."""
        monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", proxies)
        client = TestClient(_app(), base_url=base_url)
        client.cookies.set(HOST_SESSION_COOKIE, "good")
        assert client.get("/token", headers=headers).text == "good"


@pytest.mark.usefixtures("insecure")
class TestWhileNotSecure:
    def test_the_plain_cookie_is_read(self):
        assert _client({PLAIN_SESSION_COOKIE: "good"}).get("/token").text == "good"

    def test_a_host_cookie_is_not_read(self):
        assert _client({HOST_SESSION_COOKIE: "other"}).get("/token").text == "none"

    def test_signing_out_clears_both_names(self):
        resp = _client({PLAIN_SESSION_COOKIE: "good"}).post("/out")
        cleared = _set_cookies(resp)
        assert set(cleared) == {HOST_SESSION_COOKIE, PLAIN_SESSION_COOKIE}
        assert "secure" not in cleared[PLAIN_SESSION_COOKIE][1]
        # A browser ignores a __Host- deletion that is not Secure.
        assert "secure" in cleared[HOST_SESSION_COOKIE][1]


_SOURCE = Path(mediaman.__file__).parent
_COOKIES_MODULE = _SOURCE / "web" / "cookies.py"
_NAME = re.compile(r"""["'](?:__Host-)?session_token["']|session_token=|["']__Host-""")
# The same, of what a Python string holds, where the string's own quotes are gone.
_NAME_HELD = re.compile(rf"\A(?:__Host-)?session_token\Z|\A__Host-|{_NAME.pattern}")


def _spellings(suffix: str, source: str) -> list[int]:
    """The lines of *source* that spell the cookie's name. Python is parsed, because
    ``session_token=`` outside a string is only a keyword argument there."""
    if suffix != ".py":
        return [n for n, line in enumerate(source.splitlines(), 1) if _NAME.search(line)]
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value
            if _NAME_HELD.search(value.decode("latin-1") if isinstance(value, bytes) else value):
                found.add(node.lineno)
    return sorted(found)


def test_no_module_but_cookies_spells_the_cookie_name():
    """Reading, setting and clearing must all take the name from ``web/cookies.py``."""
    offenders = []
    for path in sorted(_SOURCE.rglob("*")):
        if path.suffix not in (".py", ".js", ".html") or path == _COOKIES_MODULE:
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for number in _spellings(path.suffix, source):
            offenders.append(f"{path.relative_to(_SOURCE)}:{number}: {lines[number - 1].strip()}")
    assert offenders == []


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        (".py", 'request.cookies.get("session_token")'),
        (".py", 'response.set_cookie("__Host-session_token", t)'),
        (".py", 'header = f"session_token={token}; Path=/"'),
        (".py", 'headers = {"Set-Cookie": "session_token=; Max-Age=0"}'),
        (".py", 'name = f"__Host-{suffix}"'),
        (".py", 'scope = [(b"cookie", b"session_token=abc")]'),
        (".js", "document.cookie = 'session_token=' + token;"),
    ],
)
def test_the_name_check_would_see_a_spelled_name(suffix, source):
    assert _spellings(suffix, source) == [1]


def test_the_name_check_passes_over_an_argument_of_that_name():
    source = (
        "def f(session_token: str | None = Depends(read_session_token)):\n"
        '    check("touch", session_token=session_token)\n'
    )
    assert _spellings(".py", source) == []


# FastAPI's ``Cookie()`` takes the cookie's name from the parameter's, so
# ``session_token: str | None = Cookie(default=None)`` reads the plain cookie without spelling it.
_COOKIE_PARAM = re.compile(r"\bCookie\(")


def test_no_module_reads_a_cookie_through_a_fastapi_cookie_parameter():
    offenders = []
    for path in sorted(_SOURCE.rglob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _COOKIE_PARAM.search(line):
                offenders.append(f"{path.relative_to(_SOURCE)}:{number}: {line.strip()}")
    assert offenders == [], (
        "read the session cookie with Depends(read_session_token) from mediaman.web.cookies, "
        "not a FastAPI Cookie() parameter, which would read it under the parameter's name"
    )


def test_the_cookie_parameter_check_would_see_one():
    assert _COOKIE_PARAM.search("session_token: str | None = Cookie(default=None)")
    assert _COOKIE_PARAM.search("token: str = Cookie(alias='x')")
    assert not _COOKIE_PARAM.search("session_token: str | None = Depends(read_session_token)")
