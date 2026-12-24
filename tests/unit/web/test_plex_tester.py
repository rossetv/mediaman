"""Tests for the test_plex tester structured error response.

Verifies that test_plex returns a structured JSONResponse on transport and
auth failures rather than raising unhandled exceptions.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
import requests
from defusedxml.ElementTree import ParseError
from plexapi.exceptions import BadRequest, NotFound, Unauthorized

from mediaman.domain.setup import plex_server
from mediaman.platform.http import SafeHTTPError
from mediaman.web.routes.settings.testers import test_plex as _test_plex
from tests.helpers.plexapi_errors import raised_by_plexapi


@pytest.fixture(autouse=True)
def _plex_says_who_it_is(monkeypatch):
    """What refuses or fails here is Plex: it gives its identity without a token."""
    monkeypatch.setattr(plex_server, "server_at", lambda url: "made-up-id")


class TestTestPlexStructuredResponse:
    """test_plex must return a structured response on every failure path."""

    def _settings(self, url: str = "http://plex:32400", token: str = "abc") -> dict:
        return {"plex_url": url, "plex_token": token}

    def test_missing_url_returns_error(self):
        resp = _test_plex({"plex_url": "", "plex_token": "token"})
        data = resp.body
        import json

        body = json.loads(data)
        assert body["ok"] is False
        assert "required" in body["error"].lower()

    def test_missing_token_returns_error(self):
        resp = _test_plex({"plex_url": "http://plex:32400", "plex_token": ""})
        import json

        body = json.loads(resp.body)
        assert body["ok"] is False

    def test_safe_http_error_401_returns_auth_failed(self):
        # test_plex imports PlexClient lazily from mediaman.domain.library.metadata.plex,
        # so the patch must target that module's namespace, not the testers module.
        with patch(
            "mediaman.domain.library.metadata.plex.PlexClient",
            side_effect=SafeHTTPError(401, "Unauthorized", b""),
        ):
            resp = _test_plex(self._settings())
        import json

        body = json.loads(resp.body)
        assert body["ok"] is False
        assert body["error"] == "auth_failed"

    def test_requests_connection_error_returns_connection_refused(self):
        """requests.ConnectionError must return a structured error, not propagate."""
        with patch(
            "mediaman.domain.library.metadata.plex.PlexClient",
            side_effect=requests.ConnectionError("Connection refused"),
        ):
            resp = _test_plex(self._settings())
        import json

        body = json.loads(resp.body)
        assert body["ok"] is False
        assert body["error"] in ("connection_refused", "timeout")

    def test_requests_timeout_returns_timeout(self):
        """requests.Timeout must return error=timeout, not propagate."""
        with patch(
            "mediaman.domain.library.metadata.plex.PlexClient",
            side_effect=requests.Timeout("timed out"),
        ):
            resp = _test_plex(self._settings())
        import json

        body = json.loads(resp.body)
        assert body["ok"] is False
        assert body["error"] == "timeout"

    def test_successful_connection_returns_ok(self):
        """A successful PlexClient.get_libraries() call returns ok=True."""
        server = type("FakeServer", (), {"friendlyName": "Plex", "version": "1.41.0"})()
        mock_client = type("FakePlex", (), {"get_libraries": lambda self: [], "server": server})()
        with patch(
            "mediaman.domain.library.metadata.plex.PlexClient",
            return_value=mock_client,
        ):
            resp = _test_plex(self._settings())
        import json

        body = json.loads(resp.body)
        assert body["ok"] is True


@pytest.mark.parametrize(
    ("exc", "code", "message"),
    [
        (Unauthorized("401 secret-token"), "auth_failed", "Plex refused the token."),
        (NotFound("404"), "not_plex", "No Plex server answered at this address."),
        (BadRequest("400"), "not_plex", "No Plex server answered at this address."),
    ],
)
def test_plex_refusals_say_which_it_was_and_log_one_line(exc, code, message, caplog):
    import json
    import logging

    with (
        caplog.at_level(logging.INFO),
        patch("mediaman.domain.library.metadata.plex.PlexClient", side_effect=exc),
    ):
        resp = _test_plex({"plex_url": "http://u:p@plex:32400", "plex_token": "secret-token"})
    body = json.loads(resp.body)
    assert (body["ok"], body["error"], body["message"]) == (False, code, message)
    assert len(caplog.records) == 1
    assert caplog.records[0].exc_info is None
    assert "secret-token" not in caplog.text and "u:p@" not in caplog.text


_NOT_PLEX = ("not_plex", "No Plex server answered at this address.")
_PLEX_ERROR = ("plex_error", "Plex answered with an error. Try again in a moment.")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # an HTML page answering 200 is not XML
        (ParseError("syntax error: line 1, column 0"), _NOT_PLEX),
        # well-formed XML that is not Plex's has no machine identifier
        (
            raised_by_plexapi(AttributeError("'NoneType' object has no attribute 'attrib'")),
            _NOT_PLEX,
        ),
        # an empty 200 body parses to None
        (raised_by_plexapi(TypeError("'NoneType' object is not subscriptable")), _NOT_PLEX),
        (BadRequest("(400) bad_request; http://plex:32400/ nope"), _NOT_PLEX),
        (BadRequest("(500) internal_server_error; http://plex:32400/ boom"), _PLEX_ERROR),
        (BadRequest("(503) service_unavailable; http://plex:32400/ later"), _PLEX_ERROR),
        (BadRequest("something with no status"), _NOT_PLEX),
    ],
)
def test_plex_replies_that_are_not_a_plex_answer_are_told_apart(exc, expected, caplog):
    import json
    import logging

    with (
        caplog.at_level(logging.INFO),
        patch("mediaman.domain.library.metadata.plex.PlexClient", side_effect=exc),
    ):
        resp = _test_plex({"plex_url": "http://u:p@plex:32400", "plex_token": "secret-token"})
    body = json.loads(resp.body)
    assert (body["ok"], body["error"], body["message"]) == (False, *expected)
    assert len(caplog.records) == 1
    assert caplog.records[0].exc_info is None
    assert "secret-token" not in caplog.text and "u:p@" not in caplog.text
    assert "http://" not in caplog.text


def test_a_bug_in_the_library_call_is_not_called_a_foreign_server():
    with patch("mediaman.domain.library.metadata.plex.PlexClient") as client:
        client.return_value.get_libraries.side_effect = AttributeError("a real bug")
        with pytest.raises(AttributeError):
            _test_plex({"plex_url": "http://plex:32400", "plex_token": "t"})


def test_a_none_error_raised_in_our_own_code_is_not_called_a_foreign_server():
    with patch("mediaman.domain.library.metadata.plex.PlexClient") as client:
        client.return_value.get_libraries.side_effect = AttributeError(
            "'NoneType' object has no attribute 'key'"
        )
        with pytest.raises(AttributeError):
            _test_plex({"plex_url": "http://plex:32400", "plex_token": "t"})


def test_an_empty_reply_met_while_listing_the_libraries_is_not_plex(caplog):
    import json
    import logging

    with (
        caplog.at_level(logging.INFO),
        patch("mediaman.domain.library.metadata.plex.PlexClient") as client,
    ):
        client.return_value.get_libraries.side_effect = raised_by_plexapi(
            TypeError("'NoneType' object is not iterable")
        )
        resp = _test_plex({"plex_url": "http://plex:32400", "plex_token": "t"})
    body = json.loads(resp.body)
    assert (body["error"], body["message"]) == (
        "not_plex",
        "No Plex server answered at this address.",
    )
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert caplog.records[0].exc_info is None


def test_a_good_check_names_the_server_and_its_version_but_never_the_token():
    import json
    from unittest.mock import MagicMock

    client = MagicMock()
    client.server.friendlyName = "Living room"
    client.server.version = "1.41.0.8992-8463ad060"
    client.get_libraries.return_value = []
    with patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=client):
        resp = _test_plex({"plex_url": "http://plex:32400", "plex_token": "tok-secret"})

    body = json.loads(resp.body)
    assert body == {"ok": True, "name": "Living room", "version": "1.41.0.8992-8463ad060"}
    assert "tok-secret" not in resp.body.decode()
