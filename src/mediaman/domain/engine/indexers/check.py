"""Try an indexer the way the engine will use it, and say in plain words how it went.

One capability call and one small search. Nothing here logs or returns the api key or a
URL that carries it: the messages are written here, not taken from the request.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from mediaman.platform.http import SafeHTTPError
from mediaman.platform.http.client import SafeHTTPRateLimited

from .newznab import (
    NewznabClient,
    NewznabConfig,
    NewznabCredentialsError,
    NewznabError,
    NewznabIndexerError,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
    SearchKind,
    plain_failure,
)

logger = logging.getLogger(__name__)

#: The longest to wait on each of the two calls.
_TIMEOUT_S = 10.0
#: What a check searches for.
QUERY = "test"

_UNREACHABLE = (
    "mediaman could not reach the indexer. Check the address, and that the indexer is running "
    "and is an address mediaman may connect to."
)
_REFUSED = "The indexer refused the API key. Check the key and try again."
_LIMITED = "The indexer says its request limit is reached. Try again later."
_SILENT = "The indexer’s site is not answering. If you changed the address, check it."


@dataclass(frozen=True)
class IndexerCheck:
    ok: bool
    message: str


def search_kind(categories: list[int]) -> SearchKind:
    """Movies when every category is a movie one, otherwise TV."""
    if categories and all(2000 <= c < 3000 for c in categories):
        return SearchKind.MOVIE
    return SearchKind.TV


def _words(exc: NewznabIndexerError, worked: bool) -> str:
    """What a failed test says, each kind of failure in its own words."""
    said = str(exc)
    # An indexer's own error code reads like an HTTP status (501 is a download limit), so only
    # a status the message says was one is read as one.
    status = re.search(r"HTTP (\d+) from", said)
    code = int(status.group(1)) if status else None
    if code in (401, 403):
        return _REFUSED
    if "(name not found)" in said:
        return "mediaman couldn’t find the indexer’s address. Check the address."
    if "(address refused)" in said:
        return "mediaman may not connect to that address. Check the address."
    if "no answer from" in said:
        return _SILENT if worked else _UNREACHABLE
    if code is not None and 500 <= code <= 599:
        return f"The indexer’s site is down or not answering (HTTP {code}). Try again later."
    if code == 404:
        return "There is no indexer at that address (HTTP 404). Check the address and the API path."
    return f"The indexer can’t be used: {plain_failure(said)[:200]}."


def check_indexer(
    config: NewznabConfig,
    categories: list[int],
    client: NewznabClient | None = None,
    *,
    worked: bool = False,
) -> IndexerCheck:
    """Ask *config*'s indexer for its capabilities, then for one small search. *worked* says it
    has answered before, so silence from it now is its site's doing, not a wrong address."""
    client = client or NewznabClient(config)
    try:
        client.caps(timeout=_TIMEOUT_S)
        client.search(
            search_kind(categories),
            query=QUERY,
            categories=categories or None,
            limit=1,
            timeout=_TIMEOUT_S,
        )
    except NewznabCredentialsError:
        return IndexerCheck(False, _REFUSED)
    except (NewznabRateLimitedError, SafeHTTPRateLimited):
        return IndexerCheck(False, _LIMITED)
    except NewznabUnsupportedSearchError:
        return IndexerCheck(False, "The indexer supports no search mediaman can use.")
    except NewznabIndexerError as exc:
        return IndexerCheck(False, _words(exc, worked))
    except (NewznabError, SafeHTTPError):
        return IndexerCheck(False, _UNREACHABLE)
    except Exception as exc:
        # The text of an unexpected error may hold the request's address: log its kind only.
        logger.warning("indexer test failed unexpectedly: %s", type(exc).__name__)
        return IndexerCheck(False, "The test failed unexpectedly. Check the address and the key.")
    return IndexerCheck(True, "The indexer answered a test search and accepted the key.")
