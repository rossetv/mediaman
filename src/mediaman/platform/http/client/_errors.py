"""Error type for ``SafeHTTPClient``.

Holds the ``SafeHTTPError`` type, the helper that scrubs credentials
from the URL it reports, and ``no_answer``, which tells a server that never answered from one
that answered with an error. Re-exported from the package and from ``mediaman.platform.http``, which
most callers import it from.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote

import requests

from mediaman.platform.http.retry import _safe_path
from mediaman.shared.format import log_snippet

_URL = re.compile(r"https?://[^\s'\"<>]+")
_KEY_PARAM = re.compile(r"\b(apikey|api_key|r)=[^&\s'\"]+", re.IGNORECASE)


def scrub_urls(text: str) -> str:
    """Return *text* with each URL cut down to ``host/path`` (no query, no ``&r=<key>`` tail)
    and any other ``apikey=``, ``api_key=`` or ``r=`` value blanked, for error text that
    may quote a URL."""
    cut = _URL.sub(lambda m: _safe_path(m.group()), text)
    return _KEY_PARAM.sub(r"\1=***", unquote(cut))


class SafeHTTPError(Exception):
    """Raised when a ``SafeHTTPClient`` call returns a non-2xx.

    Carries the final status code, a truncated body snippet, and the
    query-stripped URL that failed.  The snippet is UTF-8 best-effort —
    binary bodies are replaced rather than raising a secondary decode error.

    ``url`` is stored as ``host/path`` only — the query string and any ``&``-tail of the
    path are dropped so a logged exception cannot leak an ``?apikey=...`` credential.
    """

    def __init__(
        self, status_code: int, body_snippet: str, url: str, secrets: Iterable[str] = ()
    ) -> None:
        self.status_code = status_code
        self.body_snippet = body_snippet
        self.url = _safe_path(url, secrets)
        #: The status in words: a request that got no response has none, and is given as 0.
        self.status_words = f"HTTP {status_code}" if status_code else "no answer"
        super().__init__(f"{self.status_words} from {self.url}: {log_snippet(body_snippet, 120)}")


class SafeHTTPRateLimited(SafeHTTPError):
    """A 429 answer that outlasted the client's retries (or came with none allowed).

    ``retry_after`` is the server's ``Retry-After`` in seconds (delta-seconds or HTTP-date),
    as the server sent it and not capped, or ``None`` when absent or unparseable.
    """

    def __init__(
        self,
        status_code: int,
        body_snippet: str,
        url: str,
        retry_after: float | None,
        secrets: Iterable[str] = (),
    ) -> None:
        super().__init__(status_code, body_snippet, url, secrets)
        self.retry_after = retry_after


# The retry loop reports a transport failure as a status-0 SafeHTTPError whose snippet names
# the requests exception it gave up on.
_NO_ANSWER_SNIPPET = re.compile(
    r"transport error: (ConnectionError|ConnectTimeout|ReadTimeout|Timeout)$"
)


def no_answer(exc: BaseException) -> bool:
    """True when *exc* means the server never answered, or not in time: the connection failed
    or timed out, or no reply came before the read timeout. Takes a requests exception or the
    ``SafeHTTPError`` the client reports one as."""
    if isinstance(exc, SafeHTTPError):
        return exc.status_code == 0 and _NO_ANSWER_SNIPPET.match(exc.body_snippet) is not None
    return isinstance(exc, requests.ConnectionError | requests.Timeout)
