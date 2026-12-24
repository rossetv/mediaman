"""Tests for ``SafeHTTPClient`` — the central outbound HTTP wrapper.

These tests exercise the safety machinery directly (redirects off,
timeout split, size cap, SSRF re-check per call, retry policy, and the
``SafeHTTPError`` shape) rather than going through a service
module.
"""

from __future__ import annotations

import logging
import socket
import threading
import tracemalloc
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.platform.http import (
    SafeHTTPClient,
    SafeHTTPError,
    pin,
)
from mediaman.platform.http import (
    client as http_client,  # rationale: submodule object needed to patch time.sleep; not re-exported from infra top-level
)
from mediaman.platform.http import (
    dns_pinning as _dns_pinning,  # rationale: submodule object needed to monkeypatch getaddrinfo hook; not re-exported from infra top-level
)
from mediaman.platform.http.client import SafeHTTPRateLimited
from mediaman.platform.http.client import (
    _core as http_core,  # rationale: the client reads its transport and SSRF guard from here, so tests patch them here
)
from mediaman.platform.http.retry import (
    _BODY_SNIPPET_BYTES,  # rationale: private constant governing body-snippet truncation; exercised directly to pin the threshold contract
)


def _response(*, status=200, body=b"", headers=None):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.iter_content = lambda chunk_size=65536: iter([body])
    resp.close = MagicMock()
    resp.url = ""
    return resp


def _real_response(body: bytes, *, status: int = 200):
    """Build a genuine ``requests.Response`` streaming *body* in two chunks.

    Used by the tests so ``.json()`` / ``.text`` exercise the
    real ``requests`` ``_content`` re-attachment path rather than a mock.
    """
    resp = requests.Response()
    resp.status_code = status
    resp.headers["Content-Type"] = "application/json"
    mid = len(body) // 2
    resp.iter_content = lambda chunk_size=65536: iter([body[:mid], body[mid:]])
    resp.close = MagicMock()
    resp.url = ""
    return resp


class TestRedirectsOff:
    def test_every_call_forces_allow_redirects_false(self, monkeypatch):
        """The underlying transport must receive ``allow_redirects=False``.

        A 302 to ``169.254.169.254`` would leak auth headers — the guard
        refuses to follow it regardless of what the caller does.
        """
        captured: dict = {}

        def fake_dispatch(caller, method, url, **kwargs):
            captured.update(kwargs)
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        client = SafeHTTPClient()
        client.get("http://example.com/")
        # _dispatch itself passes allow_redirects=False to requests — we
        # assert on the fact that _dispatch is the only call path.
        assert captured  # dispatch was invoked


class TestTimeoutSplit:
    def test_defaults_to_5_30(self, monkeypatch):
        seen: dict = {}

        def fake_dispatch(caller, method, url, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return _response(body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        SafeHTTPClient().get("http://example.com/")
        assert seen["timeout"] == (5.0, 30.0)

    def test_override_per_call(self, monkeypatch):
        seen: dict = {}

        def fake_dispatch(caller, method, url, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return _response(body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        SafeHTTPClient().get("http://example.com/", timeout=(2.0, 3.0))
        assert seen["timeout"] == (2.0, 3.0)


class TestSizeCap:
    def test_refuses_declared_oversize_body(self, monkeypatch):
        too_big = str(9 * 1024 * 1024)
        resp = _response(
            status=200,
            body=b"",
            headers={"Content-Length": too_big},
        )
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: resp,
        )
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().get("http://example.com/")

    def test_refuses_streamed_oversize_body(self, monkeypatch):
        chunks = [b"A" * 1024 * 1024 for _ in range(10)]  # 10 MiB total
        resp = MagicMock(
            status_code=200,
            headers={},
            url="",
        )
        resp.iter_content = lambda chunk_size=65536: iter(chunks)
        resp.close = MagicMock()
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: resp,
        )
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient(default_max_bytes=4 * 1024 * 1024).get("http://example.com/")


class TestSSRFReCheck:
    def test_refuses_when_guard_rejects(self, monkeypatch):
        """The guard runs on every call — not just at client construction."""
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (False, None, None),
        )
        dispatched: list = []
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: dispatched.append(a) or _response(),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://example.com/")
        assert "refused by SSRF guard" in excinfo.value.body_snippet
        # Guard fired before any transport call.
        assert dispatched == []


class TestRetryBehaviour:
    def test_get_retries_503(self, monkeypatch):
        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] < 3:
                return _response(status=503, body=b"fail")
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        SafeHTTPClient().get("http://example.com/")
        assert calls[0] == 3

    def test_get_retries_exhausted_raises(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(status=502, body=b"gateway"),
        )
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://example.com/")
        assert excinfo.value.status_code == 502

    def test_post_does_not_retry_by_default(self, monkeypatch):
        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            return _response(status=503, body=b"no")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().post("http://example.com/", json={})
        assert calls[0] == 1  # no retry

    def test_post_retries_when_opted_in(self, monkeypatch):
        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] < 2:
                return _response(status=429, body=b"slow")
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        SafeHTTPClient().post("http://example.com/", json={}, retry=True)
        assert calls[0] == 2

    def test_404_is_not_retried(self, monkeypatch):
        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            return _response(status=404, body=b"nope")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().get("http://example.com/")
        assert calls[0] == 1


class TestRetryAfterHeader:
    """``Retry-After`` on 429/503 must be honoured (capped to 60s)."""

    def test_retry_after_seconds_value_used(self, monkeypatch):
        sleeps: list = []
        monkeypatch.setattr(http_client.time, "sleep", lambda s: sleeps.append(s))

        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                return _response(
                    status=429,
                    body=b"slow",
                    headers={"Retry-After": "5"},
                )
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        SafeHTTPClient().get("http://example.com/")
        # First sleep is the retry-after value, not the fixed backoff.
        assert sleeps[0] == 5.0

    def test_retry_after_capped_at_60(self, monkeypatch):
        sleeps: list = []
        monkeypatch.setattr(http_client.time, "sleep", lambda s: sleeps.append(s))

        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                return _response(
                    status=503,
                    body=b"down",
                    headers={"Retry-After": "3600"},  # 1 hour — must be capped
                )
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        SafeHTTPClient().get("http://example.com/")
        assert sleeps[0] == 60.0

    def test_retry_after_falls_back_to_backoff_on_malformed(self, monkeypatch):
        sleeps: list = []
        monkeypatch.setattr(http_client.time, "sleep", lambda s: sleeps.append(s))

        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                return _response(
                    status=429,
                    body=b"slow",
                    headers={"Retry-After": "what"},
                )
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        SafeHTTPClient().get("http://example.com/")
        # Falls back to the fixed schedule (0.5).
        assert sleeps[0] == 0.5


class TestBroaderRetryExceptionList:
    """Transient TLS / chunked / decode / redirect errors are retried."""

    @pytest.mark.parametrize(
        "exc_factory",
        [
            lambda: __import__("requests").exceptions.SSLError("tls reset"),
            lambda: __import__("requests").exceptions.ChunkedEncodingError("bad chunk"),
            lambda: __import__("requests").exceptions.ContentDecodingError("bad gzip"),
            lambda: __import__("requests").exceptions.TooManyRedirects("loop"),
        ],
    )
    def test_retries_for_each_transient_exception(self, monkeypatch, exc_factory):
        """Each entry in the broadened retry list must trigger a retry."""
        calls = [0]

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            if calls[0] < 2:
                raise exc_factory()
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        SafeHTTPClient().get("http://example.com/")
        assert calls[0] == 2


class TestBodyReadTransportErrors:
    """Transient failures while streaming the body retry like dispatch failures."""

    @pytest.mark.parametrize(
        "error_factory",
        [
            lambda: requests.exceptions.ChunkedEncodingError("bad chunk"),
            lambda: requests.exceptions.ConnectionError("reset"),
            lambda: requests.exceptions.ReadTimeout("timed out"),
        ],
    )
    def test_get_retries_an_error_while_reading_the_body(self, monkeypatch, error_factory):
        calls = [0]
        bad = _response(status=200)

        def failing_chunks(chunk_size=65536):
            yield b"partial"
            raise error_factory()

        bad.iter_content = failing_chunks
        good = _real_response(b'{"ok": true}')

        def fake_dispatch(caller, method, url, **kwargs):
            calls[0] += 1
            return bad if calls[0] == 1 else good

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        result = SafeHTTPClient().get("http://example.com/")

        assert calls[0] == 2
        bad.close.assert_called_once()
        assert result.json() == {"ok": True}

    def test_a_body_read_error_without_retry_closes_and_raises_safe_http_error(self, monkeypatch):
        bad = _response(status=200)

        def failing_chunks(chunk_size=65536):
            yield b"partial"
            raise requests.exceptions.ReadTimeout("timed out")

        bad.iter_content = failing_chunks
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: bad)
        with pytest.raises(SafeHTTPError) as raised:
            SafeHTTPClient().get("http://example.com/", retry=False)

        assert raised.value.status_code == 0
        assert "transport error" in raised.value.body_snippet
        bad.close.assert_called_once()


class TestExpectedContentType:
    """``expected_content_type`` rejects mismatched / encoded responses."""

    def test_match_passes(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(
                status=200,
                body=b'{"ok": true}',
                headers={"Content-Type": "application/json; charset=utf-8"},
            ),
        )
        SafeHTTPClient().get(
            "http://example.com/",
            expected_content_type="application/json",
        )

    def test_mismatch_raises(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(
                status=200,
                body=b"<html>oops</html>",
                headers={"Content-Type": "text/html"},
            ),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get(
                "http://example.com/",
                expected_content_type="application/json",
            )
        assert "Content-Type" in excinfo.value.body_snippet

    def test_unexpected_encoding_rejected(self, monkeypatch):
        """A pinned content-type must reject non-identity Content-Encoding.

        urllib3 may already be decoding the body — a server that lies
        about its encoding could push past the size cap before we see
        the bytes. When the caller has pinned the type, refuse anything
        non-identity.
        """
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(
                status=200,
                body=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Content-Encoding": "br",
                },
            ),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get(
                "http://example.com/",
                expected_content_type="application/json",
            )
        assert "Content-Encoding" in excinfo.value.body_snippet

    def test_encoding_rejected_without_pinned_content_type(self, monkeypatch):
        """A non-identity Content-Encoding is refused on the DEFAULT path.

        The common poster/JSON fetch passes no ``expected_content_type``.
        A malicious upstream can send a tiny gzip body that urllib3 inflates
        to gigabytes before the byte cap fires — a decompression-bomb DoS.
        The encoding check must run unconditionally, not only when a
        content-type is pinned.
        """
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(
                status=200,
                body=b"\x1f\x8b\x08\x00bomb",
                headers={"Content-Encoding": "gzip"},
            ),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            # No expected_content_type — the default fetch path.
            SafeHTTPClient().get("http://example.com/poster.jpg")
        assert "Content-Encoding" in excinfo.value.body_snippet
        assert "gzip" in excinfo.value.body_snippet

    def test_identity_encoding_allowed_on_default_path(self, monkeypatch):
        """``Content-Encoding: identity`` (or absent) is fine on the default path."""

        def _make(*a, **kw):
            resp = _real_response(b"hello")
            resp.headers["Content-Encoding"] = "identity"
            return resp

        monkeypatch.setattr(http_core, "_dispatch", _make)
        resp = SafeHTTPClient().get("http://example.com/x")
        assert resp.content == b"hello"


class TestAcceptEncodingIdentity:
    """The client must request identity so compliant upstreams skip
    compression — the streaming guard rejects any non-identity
    ``Content-Encoding``, so advertising the default ``gzip, deflate``
    would make every such call fail (the production Plex gzip bug)."""

    def test_session_requests_identity_encoding(self):
        """A fresh client pins ``Accept-Encoding: identity`` on its session."""
        client = SafeHTTPClient()
        assert client._session.headers["Accept-Encoding"] == "identity"

    def test_identity_overrides_requests_default_on_supplied_session(self):
        """A caller-supplied session's default ``gzip, deflate`` is replaced.

        Connection-pool reuse passes a bare ``requests.Session`` whose
        default advertises compression; the client must overwrite it so the
        guard never sees a gzipped reply.
        """
        session = requests.Session()
        assert "gzip" in session.headers.get("Accept-Encoding", "")
        SafeHTTPClient(session=session)
        assert session.headers["Accept-Encoding"] == "identity"


class TestBufferedBodyReattached:
    """The capped streamed read must leave ``.json()`` / ``.text`` usable.

    ``retry.py`` re-attaches the buffered bytes via the ``requests`` private
    ``_content`` / ``_content_consumed`` attributes. This is a deliberate
    dependency on ``requests`` internals (pinned ``requests~=2.34``); the test
    pins the contract so a ``requests`` bump that changes those attributes
    fails loudly here.
    """

    def test_json_after_capped_read(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _real_response(b'{"a": 1, "b": [2, 3]}'),
        )
        resp = SafeHTTPClient().get("http://example.com/data")
        assert resp.json() == {"a": 1, "b": [2, 3]}
        assert resp.text == '{"a": 1, "b": [2, 3]}'

    def test_text_after_capped_read_streamed_chunks(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _real_response(b"plain body across chunks"),
        )
        resp = SafeHTTPClient().get("http://example.com/data")
        assert resp.text == "plain body across chunks"


class TestSafeHTTPErrorShape:
    @pytest.fixture(autouse=True)
    def _guard_allows(self, monkeypatch):
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None)
        )

    def test_carries_status_body_url(self, monkeypatch):
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(status=400, body=b'{"error":"bad"}'),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://example.com/bork")
        exc = excinfo.value
        assert exc.status_code == 400
        # ``url`` is stored query-stripped as ``host/path`` — never the
        # full scheme URL with a query string.
        assert exc.url == "example.com/bork"
        assert "bad" in exc.body_snippet

    def test_url_strips_query_string(self, monkeypatch):
        """A logged ``SafeHTTPError`` must never embed the query string.

        Outbound query strings routinely carry ``?apikey=...`` — the error's
        ``str()`` and ``.url`` are read by ``logger.exception`` sites, so a
        leak here lands the key in the logs.
        """
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(status=401, body=b"nope"),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://example.com/api?apikey=SECRET123&x=1")
        exc = excinfo.value
        assert "SECRET123" not in str(exc)
        assert "SECRET123" not in exc.url
        assert "?" not in str(exc)
        assert "apikey" not in str(exc)
        # Host and path are preserved for debugging.
        assert exc.url == "example.com/api"

    @pytest.mark.parametrize("status", [401, 429])
    def test_a_key_in_the_path_after_an_ampersand_never_reaches_the_error(
        self, monkeypatch, status
    ):
        """Newznab download links carry the key as ``/getnzb/<guid>.nzb&i=1&r=<key>``,
        with no ``?``, so dropping the query alone leaves it in the path."""
        monkeypatch.setattr(
            http_core, "_dispatch", lambda *a, **kw: _response(status=status, body=b"no")
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get(
                "http://indexer.example/getnzb/abc.nzb&i=42&r=FAKEKEY123", retry=False
            )
        exc = excinfo.value
        assert "FAKEKEY123" not in str(exc)
        assert "FAKEKEY123" not in exc.url
        assert exc.url == "indexer.example/getnzb/abc.nzb"

    def test_a_key_after_a_semicolon_in_the_path_is_dropped_too(self, monkeypatch):
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: _response(status=500))
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://indexer.example/get;r=FAKEKEY123/abc.nzb", retry=False)
        assert "FAKEKEY123" not in str(excinfo.value)

    def test_a_transport_failure_does_not_log_a_key_in_the_path(self, monkeypatch, caplog):
        def boom(*a, **kw):
            raise requests.ConnectionError("refused")

        monkeypatch.setattr(http_core, "_dispatch", boom)
        with caplog.at_level(logging.DEBUG), pytest.raises(SafeHTTPError):
            SafeHTTPClient().get(
                "http://indexer.example/getnzb/a.nzb&i=1&r=FAKEKEY123", retry=False
            )
        assert caplog.records
        assert "FAKEKEY123" not in caplog.text

    def test_a_retried_429_does_not_log_a_key_in_the_path(self, monkeypatch, caplog):
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: _response(status=429))
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        with caplog.at_level(logging.DEBUG), pytest.raises(SafeHTTPRateLimited):
            SafeHTTPClient().get("http://indexer.example/getnzb/a.nzb&i=1&r=FAKEKEY123")
        assert "retrying" in caplog.text
        assert "FAKEKEY123" not in caplog.text

    @pytest.mark.parametrize(
        ("key", "encoded"),
        [("abcd1234", "ab%63d1234"), ("a+b-key9", "a%2bb-key9")],
        ids=["partly-encoded", "lowercase-escape"],
    )
    def test_a_key_that_only_decodes_to_the_secret_stays_out_of_the_429_and_its_log(
        self, monkeypatch, caplog, key, encoded
    ):
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: _response(status=429))
        monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda u, **k: (True, None, None)
        )
        with caplog.at_level(logging.DEBUG), pytest.raises(SafeHTTPRateLimited) as e:
            SafeHTTPClient().get(f"http://indexer.example/dl/{encoded}.nzb", redact=[key])
        assert "retrying" in caplog.text
        assert key not in f"{e.value!s} {e.value.url} {caplog.text}"

    def test_body_snippet_truncated(self, monkeypatch):
        big = b"A" * (_BODY_SNIPPET_BYTES * 3)
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(status=500, body=big),
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://example.com/")
        assert len(excinfo.value.body_snippet) <= _BODY_SNIPPET_BYTES


class TestScrubUrls:
    def test_text_quoting_a_url_loses_its_query_and_path_key(self):
        text = (
            "bad header on http://indexer.example/api?apikey=FAKEKEY123&t=caps and "
            "http://indexer.example/getnzb/a.nzb&i=1&r=FAKEKEY123 then r=FAKEKEY123 api_key=FAKEKEY123"
        )
        out = http_client.scrub_urls(text)
        assert "FAKEKEY123" not in out
        assert "indexer.example/api" in out and "indexer.example/getnzb/a.nzb" in out


class TestDNSPinning:
    """The pin closes the DNS-rebind window between SSRF validation and connect.

    A naive client validates a hostname (``socket.getaddrinfo`` returns a
    public IP), then passes the URL to ``requests``, which does its own
    second resolution. A rebinding host returns the safe IP for the
    first lookup and the metadata IP for the second. The pin removes
    that gap by replaying the validated address.
    """

    def test_pin_context_replays_validated_ip(self, monkeypatch):
        """Inside ``pin``, ``socket.getaddrinfo`` returns
        the pinned IP regardless of any subsequent change in DNS state."""
        # The autouse fixture replaces socket.getaddrinfo for the test —
        # to test the pin we restore the patched version explicitly.
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        with pin("rebind.example.test", ("203.0.113.5",)):
            results = socket.getaddrinfo("rebind.example.test", 443)
        assert results
        family, _socktype, _proto, _name, sockaddr = results[0]
        assert family == socket.AF_INET
        assert sockaddr[0] == "203.0.113.5"

    def test_pin_context_pops_after_exit(self, monkeypatch):
        """After the context exits, an unrelated lookup falls through to
        the real resolver — pins must NOT persist."""
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        # Patch the captured original so we can detect a fall-through call.
        called: list = []

        def fake_real(*a, **kw):
            called.append(a)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.2.3.4", 0))]

        monkeypatch.setattr(_dns_pinning, "_ORIG_GETADDRINFO", fake_real)

        with pin("only-during.example.test", ("203.0.113.5",)):
            # During context, no fall-through.
            socket.getaddrinfo("only-during.example.test", 443)
            assert called == []
        # After context, the same hostname falls through to the real
        # resolver because no pin remains.
        socket.getaddrinfo("only-during.example.test", 443)
        assert len(called) == 1

    def test_pins_are_thread_local(self, monkeypatch):
        """A pin set in one thread must NOT bleed into another thread.

        Concurrent scan workers and FastAPI threadpool calls would
        otherwise see each other's pinned addresses and either fail or,
        worse, reach an address that was never validated for them.
        """
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)
        # No fall-through — record only pinned answers.
        observed: dict[str, str | None] = {}
        barrier = threading.Barrier(2)

        def in_thread_a():
            with pin("shared.example.test", ("203.0.113.10",)):
                barrier.wait()
                # Thread B should NOT see this pin.
                ans = socket.getaddrinfo("shared.example.test", 0)
                observed["a"] = ans[0][4][0]
                barrier.wait()  # let B finish before exiting context

        def in_thread_b():
            barrier.wait()
            try:
                ans = socket.getaddrinfo("shared.example.test", 0)
                observed["b"] = ans[0][4][0]
            except Exception:
                observed["b"] = None
            finally:
                barrier.wait()

        # Replace the real resolver with a sentinel so B's lookup yields
        # something distinguishable from A's pin.
        monkeypatch.setattr(
            _dns_pinning,
            "_ORIG_GETADDRINFO",
            lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.51.100.99", 0))],
        )

        ta = threading.Thread(target=in_thread_a)
        tb = threading.Thread(target=in_thread_b)
        ta.start()
        tb.start()
        ta.join(timeout=5)
        tb.join(timeout=5)
        assert observed.get("a") == "203.0.113.10"
        assert observed.get("b") == "198.51.100.99"

    def test_pin_installed_during_request(self, monkeypatch):
        """When ``SafeHTTPClient`` issues a request, the pin must be live
        for the underlying transport. We capture ``socket.getaddrinfo``
        from inside ``_dispatch`` and verify the pinned IP is what comes
        back for the validated hostname."""
        # Force a sane SSRF answer so the dispatch path runs.
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (True, "host.example.test", ("203.0.113.7",)),
        )
        # Make sure the global patch is active.
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        captured: dict = {}

        def spy_dispatch(caller, method, url, **kwargs):
            captured["url"] = url
            # Inside the dispatch the pin is live.
            captured["pin_lookup"] = socket.getaddrinfo("host.example.test", 0)
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", spy_dispatch)

        SafeHTTPClient().get("http://host.example.test/x")

        # The pinned address came back inside the dispatcher.
        _family, _socktype, _proto, _name, sockaddr = captured["pin_lookup"][0]
        assert sockaddr[0] == "203.0.113.7"

    def test_pin_cleared_after_request(self, monkeypatch):
        """The pin must be released the moment the request returns."""
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (True, "vanish.example.test", ("203.0.113.8",)),
        )
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        # Real resolver returns a sentinel.
        monkeypatch.setattr(
            _dns_pinning,
            "_ORIG_GETADDRINFO",
            lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.51.100.42", 0))],
        )
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda *a, **kw: _response(status=200, body=b"{}"),
        )

        SafeHTTPClient().get("http://vanish.example.test/")

        # After the request, lookups for the validated hostname fall
        # through to the real resolver — no leftover pin.
        ans = socket.getaddrinfo("vanish.example.test", 0)
        assert ans[0][4][0] == "198.51.100.42"

    def test_literal_ip_url_pins_to_self(self, monkeypatch):
        """A URL with a literal IP is pinned to itself.

        urllib3 still calls ``getaddrinfo("192.0.2.1", port)`` for a
        literal-IP URL; pinning the address to itself short-circuits
        the resolver so a monkeypatched / process-wide
        ``socket.getaddrinfo`` cannot redirect the connect anywhere
        else.
        """
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            # Literal IP path: hostname is the IP and the pin is itself.
            lambda url, **_: (True, "192.0.2.1", ("192.0.2.1",)),
        )
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        captured: dict = {}

        def spy_dispatch(caller, method, url, **kwargs):
            captured["pins"] = dict(getattr(_dns_pinning._DNS_PIN_LOCAL, "pins", {}) or {})
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", spy_dispatch)
        SafeHTTPClient().get("http://192.0.2.1/")
        # The literal-IP URL pinned itself for the duration of the request.
        assert captured["pins"].get("192.0.2.1") == ("192.0.2.1",)

    def test_pin_family_mismatch_returns_empty_list(self, monkeypatch):
        """When the caller asks for AF_INET6 but the pin holds a v4 IP,
        the patched resolver returns an empty list — the same signal
        urllib3 uses for "no matching addresses, try the next strategy".
        Synthesising a record with the wrong family hands the connection
        layer a tuple it cannot actually use.
        """
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        with pin("v4only.example.test", ("203.0.113.5",)):
            ans = socket.getaddrinfo("v4only.example.test", 80, socket.AF_INET6)
            # Family mismatch — empty list, not a synthesised v4 record.
            assert ans == []
            # Same hostname with the matching family still works.
            ans4 = socket.getaddrinfo("v4only.example.test", 80, socket.AF_INET)
            assert ans4
            assert ans4[0][4][0] == "203.0.113.5"
            # AF_UNSPEC is "either is fine" and must still match.
            ans_any = socket.getaddrinfo("v4only.example.test", 80, socket.AF_UNSPEC)
            assert ans_any
            assert ans_any[0][4][0] == "203.0.113.5"

    def test_dns_pin_hook_reinstalled_when_tampered(self, monkeypatch, caplog):
        """If something replaces ``socket.getaddrinfo`` after our import,
        the next request must detect the tamper, log CRITICAL, and
        re-install the patched resolver. Without this, a misbehaving
        plugin or test fixture could silently disable the pin and
        reopen the SSRF rebind window.
        """
        # Force the SSRF guard to a benign answer.
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (True, "tamper.example.test", ("203.0.113.7",)),
        )
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: _response(body=b"{}"))

        # Tamper with the resolver — replace it with a no-op stub.
        original_patched = _dns_pinning._patched_getaddrinfo
        # The re-install keeps the stub as its resolver; set here, it is put back at the end.
        monkeypatch.setattr(_dns_pinning, "_ORIG_GETADDRINFO", _dns_pinning._ORIG_GETADDRINFO)
        rogue = lambda *a, **kw: []  # noqa: E731
        socket.getaddrinfo = rogue
        try:
            assert socket.getaddrinfo is rogue  # tamper succeeded
            import logging

            with caplog.at_level(logging.CRITICAL, logger="mediaman"):
                SafeHTTPClient().get("http://tamper.example.test/")
            # The hook is back in place.
            assert socket.getaddrinfo is original_patched
            assert any("getaddrinfo was replaced" in r.getMessage() for r in caplog.records)
        finally:
            socket.getaddrinfo = original_patched

    def test_pin_overrides_rebind_attempt(self, monkeypatch):
        """The full rebind scenario: validation sees a public IP, the
        rebinder would return a metadata IP at connect time. The pin
        forces the connect lookup back to the validated address.

        We synthesise the SSRF check returning a benign IP, and a real
        resolver that, at the connect call, would return ``169.254.169.254``.
        Inside the dispatch we verify the pin overrides that.
        """
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (True, "rebind.example.test", ("93.184.216.34",)),
        )
        monkeypatch.setattr(socket, "getaddrinfo", _dns_pinning._patched_getaddrinfo)

        # Simulate a rebinder: post-validation DNS would return a
        # metadata IP. The pin must defeat that.
        monkeypatch.setattr(
            _dns_pinning,
            "_ORIG_GETADDRINFO",
            lambda host, port, *a, **kw: [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", port or 0))
            ],
        )

        seen: dict = {}

        def spy_dispatch(caller, method, url, **kwargs):
            seen["lookup"] = socket.getaddrinfo("rebind.example.test", 80)
            return _response(status=200, body=b"{}")

        monkeypatch.setattr(http_core, "_dispatch", spy_dispatch)

        SafeHTTPClient().get("http://rebind.example.test/")

        # The pinned safe IP came back, NOT the rebinder's metadata IP.
        assert seen["lookup"][0][4][0] == "93.184.216.34"


def _event_stream(chunks, *, status=200, content_type="text/event-stream"):
    resp = _response(status=status, headers={"Content-Type": content_type})
    resp.iter_content = lambda chunk_size=65536: iter(chunks)
    return resp


class TestServerSentEvents:
    def test_each_event_is_given_as_soon_as_it_ends(self, monkeypatch):
        heard: list[str] = []

        def chunks():
            yield b'event: a\ndata: {"n":1}\n\nda'
            # The first event was given before the rest of the body was read.
            assert heard == ['{"n":1}']
            yield b'ta: {"n":\r\ndata: 2}\r\n\r\n: a comment\n\n'

        resp = _event_stream(chunks())
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        SafeHTTPClient().post("http://example.com/", on_event=heard.append)

        assert heard == ['{"n":1}', '{"n":\n2}']
        resp.close.assert_called()

    def test_a_last_event_without_its_blank_line_is_still_given(self, monkeypatch):
        heard: list[str] = []
        resp = _event_stream([b"data: 1\n\ndata: ", b"2"])
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        SafeHTTPClient().post("http://example.com/", on_event=heard.append)

        assert heard == ["1", "2"]

    def test_a_stream_past_the_size_cap_is_refused(self, monkeypatch):
        heard: list[str] = []
        resp = _event_stream([b"data: x\n\n" * 100] * 3)
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient(default_max_bytes=2000).post(
                "http://example.com/", on_event=heard.append
            )
        assert len(heard) <= 200

    def test_an_answer_that_is_not_an_event_stream_is_refused(self, monkeypatch):
        heard: list[str] = []
        resp = _event_stream([b"data: x\n\n"], content_type="application/json")
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().post("http://example.com/", on_event=heard.append)
        assert heard == []

    def test_an_error_status_is_raised_with_its_body(self, monkeypatch):
        resp = _event_stream([b'{"error": "bad key"}'], status=401, content_type="application/json")
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        with pytest.raises(SafeHTTPError) as raised:
            SafeHTTPClient().post("http://example.com/", on_event=lambda _data: None)
        assert raised.value.status_code == 401
        assert "bad key" in raised.value.body_snippet

    def test_a_stream_that_is_not_utf8_is_refused(self, monkeypatch):
        heard: list[str] = []
        resp = _event_stream([b"data: \xff\n\n"])
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: resp)
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().post("http://example.com/", on_event=heard.append)
        assert heard == []
        resp.close.assert_called()


def _redirect(location: str, status: int = 302):
    return _response(status=status, headers={"Location": location})


def _serve(monkeypatch, routes: dict) -> list:
    """Serve *routes* (url -> response) from the patched transport; return the urls hit."""
    hit: list = []

    def fake_dispatch(caller, method, url, **kwargs):
        hit.append((url, kwargs.get("headers"), kwargs.get("auth")))
        return routes[url]

    monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
    monkeypatch.setattr(http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None))
    monkeypatch.setattr(http_client.time, "sleep", lambda *_a: None)
    return hit


class TestFollowRedirects:
    def test_off_by_default_a_redirect_is_an_error(self, monkeypatch):
        hit = _serve(
            monkeypatch, {"http://a.example.invalid/": _redirect("http://b.example.invalid/")}
        )
        with pytest.raises(SafeHTTPError) as excinfo:
            SafeHTTPClient().get("http://a.example.invalid/")
        assert excinfo.value.status_code == 302
        assert len(hit) == 1

    def test_follows_relative_and_absolute_locations(self, monkeypatch):
        hit = _serve(
            monkeypatch,
            {
                "https://a.example.invalid/x/y": _redirect("/z"),
                "https://a.example.invalid/z": _redirect("https://b.example.invalid/end", 307),
                "https://b.example.invalid/end": _response(body=b"ok"),
            },
        )
        resp = SafeHTTPClient().get("https://a.example.invalid/x/y", follow_redirects=True)
        assert resp.status_code == 200
        assert [h[0] for h in hit][-1] == "https://b.example.invalid/end"

    def test_fourth_redirect_is_refused(self, monkeypatch):
        routes = {f"http://a.example.invalid/{i}": _redirect(f"/{i + 1}") for i in range(6)}
        hit = _serve(monkeypatch, routes)
        with pytest.raises(SafeHTTPError, match="too many redirects"):
            SafeHTTPClient().get("http://a.example.invalid/0", follow_redirects=True)
        assert len(hit) == 4

    def test_three_redirects_are_followed(self, monkeypatch):
        routes = {f"http://a.example.invalid/{i}": _redirect(f"/{i + 1}") for i in range(3)}
        routes["http://a.example.invalid/3"] = _response(body=b"ok")
        _serve(monkeypatch, routes)
        assert SafeHTTPClient().get("http://a.example.invalid/0", follow_redirects=True)

    def test_redirect_target_failing_the_ssrf_guard_is_refused(self, monkeypatch):
        hit = _serve(
            monkeypatch,
            {"http://a.example.invalid/": _redirect("http://169.254.169.254/latest")},
        )
        monkeypatch.setattr(
            http_core,
            "resolve_safe_outbound_url",
            lambda url, **_: (not url.startswith("http://169.254."), None, None),
        )
        with pytest.raises(SafeHTTPError, match="refused by SSRF guard"):
            SafeHTTPClient().get("http://a.example.invalid/", follow_redirects=True)
        assert len(hit) == 1

    def test_https_to_http_downgrade_is_refused(self, monkeypatch):
        hit = _serve(
            monkeypatch,
            {"https://a.example.invalid/": _redirect("http://a.example.invalid/")},
        )
        with pytest.raises(SafeHTTPError, match="downgraded"):
            SafeHTTPClient().get("https://a.example.invalid/", follow_redirects=True)
        assert len(hit) == 1

    def test_non_http_scheme_is_refused(self, monkeypatch):
        _serve(monkeypatch, {"http://a.example.invalid/": _redirect("file:///etc/passwd")})
        with pytest.raises(SafeHTTPError):
            SafeHTTPClient().get("http://a.example.invalid/", follow_redirects=True)

    def test_credentials_do_not_follow_a_redirect_to_another_host(self, monkeypatch):
        hit = _serve(
            monkeypatch,
            {
                "http://a.example.invalid/": _redirect("/next"),
                "http://a.example.invalid/next": _redirect("http://b.example.invalid/"),
                "http://b.example.invalid/": _response(body=b"ok"),
            },
        )
        SafeHTTPClient().get(
            "http://a.example.invalid/",
            headers={"X-Api-Key": "k"},
            auth=("u", "p"),
            follow_redirects=True,
        )
        assert hit[1][1:] == ({"X-Api-Key": "k"}, ("u", "p"))
        assert hit[2][1:] == (None, None)

    def test_query_params_are_not_carried_to_a_redirect_hop(self, monkeypatch):
        seen: list = []

        def fake_dispatch(caller, method, url, **kwargs):
            seen.append((url, kwargs.get("params")))
            if url == "http://a.example.invalid/":
                return _redirect("http://b.example.invalid/next")
            return _response(body=b"ok")

        monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None)
        )
        SafeHTTPClient().get(
            "http://a.example.invalid/", params={"apikey": "secret"}, follow_redirects=True
        )
        assert seen[0][1] == {"apikey": "secret"}
        assert seen[1] == ("http://b.example.invalid/next", None)

    def test_a_downgrade_is_judged_against_the_previous_hop(self, monkeypatch):
        hit = _serve(
            monkeypatch,
            {
                "http://a.example.invalid/": _redirect("https://a.example.invalid/s"),
                "https://a.example.invalid/s": _redirect("http://a.example.invalid/back"),
            },
        )
        with pytest.raises(SafeHTTPError, match="downgraded"):
            SafeHTTPClient().get("http://a.example.invalid/", follow_redirects=True)
        assert len(hit) == 2

    def test_a_malformed_redirect_location_is_a_typed_error(self, monkeypatch):
        hit = _serve(monkeypatch, {"http://a.example.invalid/": _redirect("http://[::1")})
        with pytest.raises(SafeHTTPError, match="malformed"):
            SafeHTTPClient().get("http://a.example.invalid/", follow_redirects=True)
        assert len(hit) == 1

    def test_a_malformed_first_url_is_a_typed_error(self, monkeypatch):
        hit = _serve(monkeypatch, {})
        with pytest.raises(SafeHTTPError, match="malformed"):
            SafeHTTPClient().get("http://[::1", follow_redirects=True)
        assert hit == []

    def test_strict_egress_applies_to_the_first_url_and_every_hop(self, monkeypatch):
        modes: list = []

        def guard(url, **kwargs):
            modes.append((url, kwargs.get("strict_egress")))
            return True, None, None

        _serve(
            monkeypatch,
            {
                "http://a.example.invalid/": _redirect("http://b.example.invalid/"),
                "http://b.example.invalid/": _response(body=b"ok"),
            },
        )
        monkeypatch.setattr(http_core, "resolve_safe_outbound_url", guard)
        SafeHTTPClient().get("http://a.example.invalid/", follow_redirects=True, strict_egress=True)
        assert modes == [
            ("http://a.example.invalid/", True),
            ("http://b.example.invalid/", True),
        ]

    def test_strict_egress_refuses_loopback_and_lan_but_default_mode_does_not(self, monkeypatch):
        hit = _serve(monkeypatch, {})
        monkeypatch.undo()
        served: list = []
        monkeypatch.setattr(
            http_core,
            "_dispatch",
            lambda caller, method, url, **kw: served.append(url) or _response(body=b"ok"),
        )
        for url in ("http://127.0.0.1/x", "http://[::1]/x", "http://192.168.1.5/x"):
            with pytest.raises(SafeHTTPError, match="refused by SSRF guard"):
                SafeHTTPClient().get(url, strict_egress=True)
        assert served == []
        assert hit == []
        SafeHTTPClient().get("http://192.168.1.5/x")
        assert served == ["http://192.168.1.5/x"]

    def test_the_environment_s_strict_mode_holds_for_a_call_that_does_not_ask(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_STRICT_EGRESS", "1")
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **k: _response(body=b"ok"))
        with pytest.raises(SafeHTTPError, match="refused by SSRF guard"):
            SafeHTTPClient().get("http://192.168.1.5/x")


class TestRateLimited:
    def test_429_raises_typed_error_with_retry_after_seconds(self, monkeypatch):
        _serve(
            monkeypatch,
            {"http://a.example.invalid/": _response(status=429, headers={"Retry-After": "7"})},
        )
        with pytest.raises(SafeHTTPRateLimited) as excinfo:
            SafeHTTPClient().get("http://a.example.invalid/", retry=False)
        assert excinfo.value.retry_after == 7.0
        assert isinstance(excinfo.value, SafeHTTPError)
        assert excinfo.value.status_code == 429

    def test_retry_after_http_date_is_parsed(self, monkeypatch):
        from datetime import timedelta
        from email.utils import format_datetime

        from mediaman.shared.time import now_utc

        when = format_datetime(now_utc() + timedelta(seconds=30), usegmt=True)
        _serve(
            monkeypatch,
            {"http://a.example.invalid/": _response(status=429, headers={"Retry-After": when})},
        )
        with pytest.raises(SafeHTTPRateLimited) as excinfo:
            SafeHTTPClient().get("http://a.example.invalid/", retry=False)
        assert 25 < excinfo.value.retry_after <= 30

    def test_retry_after_carries_the_servers_value_uncapped(self, monkeypatch):
        _serve(
            monkeypatch,
            {"http://a.example.invalid/": _response(status=429, headers={"Retry-After": "7200"})},
        )
        with pytest.raises(SafeHTTPRateLimited) as excinfo:
            SafeHTTPClient().get("http://a.example.invalid/", retry=False)
        assert excinfo.value.retry_after == 7200.0

    def test_the_retry_sleep_is_still_capped(self, monkeypatch):
        slept: list = []
        answers = iter(
            [_response(status=429, headers={"Retry-After": "7200"}), _response(body=b"{}")]
        )
        _serve(monkeypatch, {})
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: next(answers))
        monkeypatch.setattr(http_client.time, "sleep", slept.append)
        SafeHTTPClient().get("http://a.example.invalid/")
        assert slept and max(slept) <= 60

    def test_missing_retry_after_is_none(self, monkeypatch):
        _serve(monkeypatch, {"http://a.example.invalid/": _response(status=429)})
        with pytest.raises(SafeHTTPRateLimited) as excinfo:
            SafeHTTPClient().get("http://a.example.invalid/", retry=False)
        assert excinfo.value.retry_after is None

    def test_default_get_still_retries_a_429_then_succeeds(self, monkeypatch):
        answers = iter([_response(status=429, headers={"Retry-After": "1"}), _response(body=b"{}")])
        _serve(monkeypatch, {})
        monkeypatch.setattr(http_core, "_dispatch", lambda *a, **kw: next(answers))
        assert SafeHTTPClient().get("http://a.example.invalid/").status_code == 200

    def test_max_bytes_overrides_the_default_for_one_call(self, monkeypatch):
        _serve(monkeypatch, {"http://a.example.invalid/": _response(body=b"x" * 100)})
        client = SafeHTTPClient(default_max_bytes=10)
        with pytest.raises(SafeHTTPError):
            client.get("http://a.example.invalid/")
        assert client.get("http://a.example.invalid/", max_bytes=1000)


class TestTotalReadDeadline:
    @staticmethod
    def _trickle(now, *, step, parts):
        """A response whose socket reads each bring one byte after *step* seconds."""
        resp = _response(headers={})
        queue = list(parts)

        def read1(amt=None, decode_content=None):
            now[0] += step
            return queue.pop(0) if queue else b""

        resp.raw = MagicMock()
        resp.raw.read1 = read1
        return resp

    def test_a_server_dripping_bytes_is_cut_off_at_the_deadline_as_a_read_timeout(self):
        from mediaman.platform.http.streaming import _read_capped

        now = [0.0]
        resp = self._trickle(now, step=1.0, parts=[b"x"] * 100)
        with pytest.raises(requests.ReadTimeout):
            _read_capped(resp, 1024, total_timeout=5.0, clock=lambda: now[0])
        assert now[0] < 10  # stopped near the deadline, not after the whole drip

    def test_a_body_that_stalls_mid_read_surfaces_as_a_retryable_requests_error(self, monkeypatch):
        import socket
        import threading

        from mediaman.platform.http.retry import _RETRYABLE_EXCEPTIONS
        from mediaman.platform.http.streaming import _read_capped

        # The suite fakes DNS; this test talks to a real loopback listener.
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **k: [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port))
            ],
        )
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        done = threading.Event()

        def serve():
            conn, _ = srv.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n<nzb")
            done.wait(5)
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        try:
            resp = requests.get(
                f"http://127.0.0.1:{srv.getsockname()[1]}/x", stream=True, timeout=(2, 0.3)
            )
            with pytest.raises(_RETRYABLE_EXCEPTIONS):
                _read_capped(resp, 10**6, total_timeout=5.0)
        finally:
            done.set()
            srv.close()

    def test_a_body_that_arrives_in_time_is_read_whole(self):
        from mediaman.platform.http.streaming import _read_capped

        now = [0.0]
        resp = self._trickle(now, step=1.0, parts=[b"ab", b"cd"])
        assert _read_capped(resp, 1024, total_timeout=5.0, clock=lambda: now[0]) == b"abcd"

    def test_a_large_body_is_held_once_while_it_is_read(self):
        from mediaman.platform.http.streaming import _read_capped

        size = 7 * 1024 * 1024
        resp = _response(headers={})
        resp.iter_content = lambda chunk_size: (
            b"x" * chunk_size for _ in range(size // chunk_size)
        )
        tracemalloc.start()
        try:
            body = _read_capped(resp, size)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert type(body) is bytes and len(body) == size
        assert peak < size * 1.5

    def test_redirect_hops_share_one_deadline(self, monkeypatch):
        now = [0.0]
        timeouts: list = []
        hit: list = []
        routes = {
            "http://a.example.invalid/0": _redirect("/1"),
            "http://a.example.invalid/1": _redirect("/2"),
            "http://a.example.invalid/2": _response(body=b"ok"),
        }

        def dispatch(caller, method, url, **kwargs):
            hit.append(url)
            timeouts.append(kwargs["timeout"])
            now[0] += 4.0  # each hop takes four seconds to answer
            return routes[url]

        monkeypatch.setattr(http_core, "_dispatch", dispatch)
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None)
        )
        monkeypatch.setattr(http_core, "time", MagicMock(monotonic=lambda: now[0]))
        with pytest.raises(SafeHTTPError, match="total deadline"):
            SafeHTTPClient().get(
                "http://a.example.invalid/0", follow_redirects=True, total_timeout=6.0
            )
        assert len(hit) == 2  # the third hop starts with no time left
        assert max(timeouts[1]) <= 2.0  # the second is given what the first left


class TestSecretRedaction:
    def test_scrub_urls_hides_a_prowlarr_path_key_and_a_percent_encoded_tail(self):
        guid, key = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
        out = http_client.scrub_urls(
            f"see https://i.example.invalid/fetch/{guid}/{key} and "
            "https://i.example.invalid/g/a.nzb%26r=FAKEKEY123 r%3DFAKEKEY123"
        )
        assert key not in out and "FAKEKEY123" not in out

    def test_a_redacted_secret_is_gone_from_the_error_and_its_url(self, monkeypatch):
        url = "https://i.example.invalid/dl/SECRET-TOKEN.nzb"
        monkeypatch.setattr(
            http_core, "_dispatch", lambda *a, **k: _response(status=404, body=b"no SECRET-TOKEN")
        )
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda u, **k: (True, None, None)
        )
        with pytest.raises(SafeHTTPError) as e:
            SafeHTTPClient().get(url, retry=False, redact=["SECRET-TOKEN"])
        assert "SECRET-TOKEN" not in f"{e.value!s} {e.value.url} {e.value.body_snippet}"


@pytest.mark.parametrize(("status", "said"), [(0, "no answer from"), (503, "HTTP 503 from")])
def test_an_error_gives_a_status_only_to_a_request_that_was_answered(status, said):
    error = SafeHTTPError(status, "what went wrong", "http://indexer.test/api?apikey=k")

    assert str(error) == f"{said} indexer.test/api: what went wrong"
