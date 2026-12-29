"""Settings service-connection testers: the @register decorator and TESTERS registry, the
SERVICE_TESTER_KEYS allow-list that limits _load_settings to the keys each tester needs, the
last answer kept of each service, one tester per service and shared helpers. No routes live here;
the endpoint in .api invokes the registered functions.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import smtplib
import sqlite3
import ssl
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Protocol

import requests as _requests
from defusedxml.ElementTree import ParseError
from fastapi.responses import JSONResponse
from plexapi.exceptions import BadRequest, NotFound, Unauthorized

from mediaman.domain.ai.claude import clear_refusal as clear_claude_refusal
from mediaman.domain.ai.client import clear_refusal as clear_openai_refusal
from mediaman.domain.library.metadata.omdb import clear_refusal
from mediaman.domain.mail.provider import (
    MAIL_SETTING_KEYS,
    build_mailer,
    chosen_provider,
    missing_settings,
)
from mediaman.domain.mail.sending import MailTransportError
from mediaman.domain.mail.ses import SesCheckError
from mediaman.domain.setup import plex_server
from mediaman.platform.db import note_in_passing
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.models import _API_KEY_RE
from mediaman.web.responses import respond_failure

logger = logging.getLogger(__name__)


class _ConnectionTestable(Protocol):
    def check_reachable(self) -> None: ...


#: OpenAI models endpoint used by the connectivity test.
_OPENAI_MODELS_URL = "https://api.openai.com/v1/models"

#: TMDB configuration endpoint used by the connectivity test.
_TMDB_CONFIG_URL = "https://api.themoviedb.org/3/configuration"

#: OMDb root endpoint used by the connectivity test.
_OMDB_TEST_URL = "https://www.omdbapi.com/"

#: Per-tester upper bound on time spent in a single tester() call.  An
#: unreachable Plex or mail server must not pin the request thread
#: indefinitely — without this cap, a 35 s underlying timeout was
#: observable when chained with retries and reverse-proxy buffering.
TESTER_TIMEOUT_SECONDS = 15.0

#: After this long a service is tested again, once an admin looks at Settings; one that failed
#: sooner, so that a fault put right shows soon.
_DUE = timedelta(hours=1)
_FAILED_DUE = timedelta(seconds=30)

#: Registry mapping service name → test callable.
TESTERS: dict[str, Callable[[dict[str, object]], JSONResponse]] = {}

#: Per-tester key allow-list.  Each tester only needs a small subset of
#: settings — restricting ``_load_settings`` to that subset means
#: triggering one tester does NOT decrypt every other secret in the DB.
SERVICE_TESTER_KEYS: dict[str, set[str]] = {
    "plex": {"plex_url", "plex_token"},
    "email": set(MAIL_SETTING_KEYS),
    "openai": {"openai_api_key"},
    "anthropic": {"anthropic_api_key"},
    "tmdb": {"tmdb_read_token"},
    "omdb": {"omdb_api_key"},
}


_TesterFn = Callable[[dict[str, object]], JSONResponse]


def _register(name: str) -> Callable[[_TesterFn], _TesterFn]:

    def decorator(fn: _TesterFn) -> _TesterFn:
        TESTERS[name] = fn
        return fn

    return decorator


def _failure(code: str, message: str) -> JSONResponse:
    """A failed test: ``error`` is the machine code, ``message`` the sentence the page shows."""
    return JSONResponse({"ok": False, "error": code, "message": message})


_REJECTED = "The service rejected the credentials."
_TIMED_OUT = "The service didn’t answer in time."
_UNREACHABLE = "Couldn’t reach the service."
_BAD_KEY_CHARS = "The key contains characters that aren’t allowed."


def _safe_http_error_to_response(exc: SafeHTTPError) -> JSONResponse:
    """Convert a SafeHTTPError to a test-result JSONResponse, covering SSRF refusal, transport
    errors (timeout, connection refused) and HTTP auth failures; other status codes get a
    generic message.
    """
    if exc.status_code == 0:
        snippet = exc.body_snippet
        if "refused by SSRF" in snippet:
            return _failure("ssrf_refused", "That address isn’t allowed.")
        if "Timeout" in snippet or "deadline" in snippet:
            return _failure("timeout", _TIMED_OUT)
        return _failure("connection_refused", _UNREACHABLE)
    if exc.status_code in (401, 403):
        return _failure("auth_failed", _REJECTED)
    return _failure(
        f"other: HTTP {exc.status_code}",
        f"The service answered with an error (HTTP {exc.status_code}).",
    )


def _test_bearer_api(url: str, api_key: str) -> JSONResponse:
    """Test a Bearer-token-authenticated API endpoint, shared by the OpenAI and TMDB tests.
    Returns a JSONResponse and never raises.
    """
    try:
        # Tester validates an admin-typed bearer URL pre-save; no conn-derived allowlist applies.
        SafeHTTPClient().get(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=(5.0, 15.0),
        )
        return JSONResponse({"ok": True})
    except SafeHTTPError as exc:
        return _safe_http_error_to_response(exc)


def _test_connection_service(
    settings: dict[str, object],
    *,
    required_keys: dict[str, str],
    required_msg: str,
    optional_keys: dict[str, str] | None = None,
    make_client: Callable[[dict[str, str]], _ConnectionTestable],
) -> JSONResponse:
    resolved: dict[str, str] = {}
    for arg_name, setting_name in required_keys.items():
        value = str(settings.get(setting_name) or "")
        if not value:
            return respond_failure(required_msg, status=200)
        resolved[arg_name] = value
    for arg_name, setting_name in (optional_keys or {}).items():
        resolved[arg_name] = str(settings.get(setting_name) or "")
    try:
        make_client(resolved).check_reachable()
    except SafeHTTPError as exc:
        return _safe_http_error_to_response(exc)
    except _requests.RequestException as exc:
        if isinstance(exc, _requests.Timeout):
            return _failure("timeout", _TIMED_OUT)
        return _failure("connection_refused", _UNREACHABLE)
    return JSONResponse({"ok": True})


def plain_text(value: object, limit: int) -> str:
    """*value* as one line of printable text at most *limit* long; empty when it is not text."""
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c.isprintable()).strip()[:limit]


@_register("plex")
def test_plex(settings: dict[str, object]) -> JSONResponse:
    """Test connectivity to Plex."""
    from mediaman.domain.library.metadata.plex import PlexClient

    url = str(settings.get("plex_url") or "")
    token = str(settings.get("plex_token") or "")
    if not url or not token:
        return respond_failure("Plex URL and token are required", status=200)
    try:
        client = PlexClient(url, token)
        client.get_libraries()
        # Read with the root on connecting, so naming the server costs no request.
        return JSONResponse(
            {
                "ok": True,
                "name": plain_text(client.server.friendlyName, 80),
                "version": plain_text(client.server.version, 40),
            }
        )
    except Exception as exc:
        failure = plex_failure(exc)
        if failure is None:
            raise
        return _unless_a_stranger(failure, url)


def _unless_a_stranger(failure: JSONResponse, url: str) -> JSONResponse:
    """*failure*, unless it blames Plex for what something else answered: any program may refuse
    a token or fail, while Plex says who it is without one."""
    code = json.loads(bytes(failure.body))["error"]
    if code not in ("auth_failed", "plex_error") or plex_server.server_at(url):
        return failure
    if code == "auth_failed":
        return _failure("not_plex", "No Plex server answered at this address.")
    return _failure(
        "server_error",
        "Check the address, or try again in a moment: what answers there has trouble of its own.",
    )


def plex_failure(exc: Exception) -> JSONResponse | None:
    """What a read of Plex that raised *exc* says of the service; None for a fault of our own."""
    if isinstance(exc, SafeHTTPError):
        return _safe_http_error_to_response(exc)
    if isinstance(exc, _requests.RequestException):
        # rationale: PlexClient uses plexapi which issues its own requests
        # session (not always routed through SafeHTTPClient), so bare
        # RequestException can escape the SafeHTTPError wrapper.
        # Use isinstance rather than string-matching: requests.Timeout messages
        # say "timed out" not "timeout", so the string check silently mis-maps
        # Timeout → connection_refused.
        if isinstance(exc, _requests.Timeout):
            return _failure("timeout", _TIMED_OUT)
        return _failure("connection_refused", _UNREACHABLE)
    if isinstance(exc, Unauthorized):
        logger.warning("settings.test_plex token refused by Plex")
        return _failure("auth_failed", "Plex refused the token.")
    if isinstance(exc, BadRequest):
        # plexapi raises BadRequest for every status but 401 and 404 and carries the
        # status only in the message, as "(503) service_unavailable; ...".
        status = re.match(r"\((\d{3})\)", str(exc))
        if status and int(status.group(1)) >= 500:
            logger.warning("settings.test_plex Plex answered with an error: status %s", status[1])
            return _failure("plex_error", "Plex answered with an error. Try again in a moment.")
        return _not_plex(exc)
    if isinstance(exc, NotFound) or is_not_plex_reply(exc):
        return _not_plex(exc)
    return None


def is_not_plex_reply(exc: Exception) -> bool:
    """Whether ``exc`` is what plexapi raises on a 200 that is not a Plex server's answer.

    A web page or another service's JSON does not parse as XML; an empty body, or XML
    that is not Plex's, parses to nothing and plexapi then fails on that ``None``. A
    TypeError or AttributeError counts only when it was raised inside plexapi, so one
    from our own code is a programming error and keeps its traceback.
    """
    if isinstance(exc, ParseError):
        return True
    if not isinstance(exc, (TypeError, AttributeError)):
        return False
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    module = str(tb.tb_frame.f_globals.get("__name__", "")) if tb else ""
    return module == "plexapi" or module.startswith("plexapi.")


def _not_plex(exc: Exception) -> JSONResponse:
    logger.warning("settings.test_plex not a Plex server: %s", type(exc).__name__)
    return _failure("not_plex", "No Plex server answered at this address.")


_SES_PASSED = (
    "Amazon SES took the keys and the region. Whether they may send from this address, and "
    "whether it is verified, shows only when the first email goes out."
)

_MAIL_REQUIRED_MSG = {
    "ses": "Amazon SES region, access key ID, secret access key and from address are required",
    "smtp": "SMTP host and from address are required",
}


def _smtp_failure(exc: MailTransportError) -> JSONResponse:
    cause = exc.__cause__
    if str(exc) == "refused by SSRF guard":
        return _failure("ssrf_refused", "That address isn’t allowed.")
    if str(exc) == "host not found":
        return _failure("host_not_found", "That server name could not be found.")
    if isinstance(cause, smtplib.SMTPAuthenticationError):
        return _failure("auth_failed", "The server refused the user name or password.")
    if isinstance(cause, TimeoutError):
        return _failure("timeout", _TIMED_OUT)
    if isinstance(cause, ssl.SSLError):
        return _failure("tls_failed", "Couldn’t make a secure connection to the server.")
    if isinstance(cause, smtplib.SMTPNotSupportedError):
        return _failure("not_supported", "The server doesn’t offer STARTTLS, or a login.")
    return _failure("connection_refused", _UNREACHABLE)


@_register("email")
def test_email(settings: dict[str, object]) -> JSONResponse:
    """Check the provider chosen for email. Amazon SES's check confirms only the keys and the
    region: SES says whether the key may send from the address only to a real email.
    """
    provider = chosen_provider(settings.get("mail_provider"))
    if provider == "mailgun":
        from mediaman.domain.mail.mailgun import MailgunClient

        return _test_connection_service(
            settings,
            required_keys={"domain": "mailgun_domain", "api_key": "mailgun_api_key"},
            required_msg="Mailgun domain and API key are required",
            optional_keys={"from_address": "mailgun_from_address"},
            make_client=lambda v: MailgunClient(v["domain"], v["api_key"], v["from_address"]),
        )
    if missing_settings(provider, settings):
        return respond_failure(_MAIL_REQUIRED_MSG[provider], status=200)
    try:
        mailer = build_mailer(provider, settings)
    except ValueError:
        return _failure("invalid_settings", "A saved email setting can’t be used. Check it.")
    try:
        mailer.check_reachable()
    except SafeHTTPError as exc:
        return _safe_http_error_to_response(exc)
    except _requests.RequestException as exc:
        if isinstance(exc, _requests.Timeout):
            return _failure("timeout", _TIMED_OUT)
        return _failure("connection_refused", _UNREACHABLE)
    except SesCheckError as exc:
        return _failure(exc.code, str(exc))
    except MailTransportError as exc:
        return _smtp_failure(exc)
    if provider == "ses":
        return JSONResponse({"ok": True, "message": _SES_PASSED})
    return JSONResponse({"ok": True})


@_register("openai")
def test_openai(settings: dict[str, object]) -> JSONResponse:
    api_key = str(settings.get("openai_api_key") or "")
    if not api_key:
        return respond_failure("OpenAI API key is required", status=200)
    if not _API_KEY_RE.match(api_key):
        return _failure("auth_failed: API key contains invalid characters", _BAD_KEY_CHARS)
    response = _test_bearer_api(_OPENAI_MODELS_URL, api_key)
    if json.loads(bytes(response.body)).get("ok") is True:
        clear_openai_refusal(api_key)
    return response


@_register("anthropic")
def test_anthropic(settings: dict[str, object]) -> JSONResponse:
    api_key = str(settings.get("anthropic_api_key") or "")
    if not api_key:
        return respond_failure("Anthropic API key is required", status=200)
    if not _API_KEY_RE.match(api_key):
        return _failure("auth_failed: API key contains invalid characters", _BAD_KEY_CHARS)
    import anthropic

    try:
        with anthropic.Anthropic(
            api_key=api_key, max_retries=0, timeout=anthropic.Timeout(15.0, connect=5.0)
        ) as client:
            client.models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return _failure("auth_failed", _REJECTED)
    except anthropic.APITimeoutError:
        return _failure("timeout", _TIMED_OUT)
    except anthropic.APIConnectionError:
        return _failure("connection_refused", _UNREACHABLE)
    except anthropic.APIStatusError as exc:
        return _failure(
            f"other: HTTP {exc.status_code}",
            f"The service answered with an error (HTTP {exc.status_code}).",
        )
    clear_claude_refusal(api_key)
    return JSONResponse({"ok": True})


@_register("tmdb")
def test_tmdb(settings: dict[str, object]) -> JSONResponse:
    read_token = str(settings.get("tmdb_read_token") or "")
    if not read_token:
        return respond_failure("TMDB Read Token is required", status=200)
    if not _API_KEY_RE.match(read_token):
        return _failure("auth_failed: token contains invalid characters", _BAD_KEY_CHARS)
    return _test_bearer_api(_TMDB_CONFIG_URL, read_token)


@_register("omdb")
def test_omdb(settings: dict[str, object]) -> JSONResponse:
    api_key = str(settings.get("omdb_api_key") or "")
    if not api_key:
        return respond_failure("OMDB API key is required", status=200)
    if not _API_KEY_RE.match(api_key):
        return _failure("auth_failed: API key contains invalid characters", _BAD_KEY_CHARS)
    try:
        # Tester hits a pinned host (www.omdbapi.com); no conn-derived allowlist applies.
        resp = SafeHTTPClient().get(
            _OMDB_TEST_URL,
            params={"apikey": api_key, "i": "tt0111161"},
            timeout=(5.0, 15.0),
        )
        data = resp.json()
        if data.get("Response") == "True":
            clear_refusal(api_key)
            return JSONResponse({"ok": True})
        # In our own words: what is kept of a test holds no text a service sent.
        if "limit" in str(data.get("Error")).lower():
            return _failure("spent", "The key has used up its requests for today.")
        return _failure("auth_failed", _REJECTED)
    except SafeHTTPError as exc:
        return _safe_http_error_to_response(exc)


def settings_mark(conn: sqlite3.Connection, service: str, secret_key: str) -> str:
    """Stands for the settings *service* is tested with, as saved: another address or key gives
    another mark. Keyed with the app's own secret, over secrets still sealed, so it tells
    nothing of them."""
    keys = set(SERVICE_TESTER_KEYS[service])
    if service == "plex":
        keys.add("plex_libraries")  # its answer names those that are on
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE key IN ({','.join('?' * len(keys))}) ORDER BY key",  # nosec B608 - placeholders alone
        sorted(keys),
    )
    saved = json.dumps([list(row) for row in rows]).encode()
    return hmac.new(secret_key.encode(), saved, "sha256").hexdigest()


def keep_answer(
    conn: sqlite3.Connection, service: str, answer: dict[str, Any], *, mark: str
) -> None:
    """Keep how *service* answered, a restart included; *mark* is its ``settings_mark`` read
    before the settings it was asked with, so an answer of settings since replaced is void.
    Nothing but ``fields`` is written, as more could hold what a service sent."""
    kept: dict[str, Any] = {"mark": mark, "at": now_utc().isoformat()}
    before = _kept(conn, service)
    if before.get("mark") == mark and "libraries" in before:
        kept["libraries"] = before["libraries"]  # a test alone names none
    fields = ("ok", "error", "message", "name", "libraries")
    kept |= {field: answer[field] for field in fields if field in answer}
    note_in_passing(conn, f"service_answer:{service}", json.dumps(kept))
    if service == "plex" and answer.get("ok"):
        plex_server.note_answered(conn)


def asked_at(conn: sqlite3.Connection, service: str, secret_key: str) -> str | None:
    """When *service* was last asked with the settings now saved, or None."""
    answer = _kept(conn, service)
    if answer.get("mark") != settings_mark(conn, service, secret_key):
        return None
    return str(answer["at"])


def _kept(conn: sqlite3.Connection, service: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"service_answer:{service}",)
    ).fetchone()
    kept: dict[str, Any] = json.loads(row[0]) if row else {}
    return kept


def kept_answer(conn: sqlite3.Connection, service: str, secret_key: str) -> dict[str, Any] | None:
    """How *service* last answered with the settings now saved, or None: ``days`` is how many
    whole days ago, and ``due`` whether it is to be tested again."""
    answer = _kept(conn, service)
    at = parse_iso_utc(answer.pop("at", None))
    if at is None or answer.pop("mark") != settings_mark(conn, service, secret_key):
        return None
    age = now_utc() - at
    # A clock set back leaves an answer of the future: it is asked for again.
    due = not timedelta(0) <= age < (_DUE if answer["ok"] else _FAILED_DUE)
    return {**answer, "days": max(age.days, 0), "due": due}
