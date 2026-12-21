"""Try an indexer the way the engine will use it, and say in plain words how it went.

One capability call and one small search. Nothing here logs or returns the api key or a
URL that carries it: the messages are written here, not taken from the request.
"""

from __future__ import annotations

import logging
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
)

logger = logging.getLogger(__name__)

#: The longest to wait on each of the two calls.
_TIMEOUT_S = 10.0
_QUERY = "test"

_UNREACHABLE = (
    "mediaman could not reach the indexer. Check the address, and that the indexer is running "
    "and is an address mediaman may connect to."
)
_REFUSED = "The indexer refused the API key. Check the key and try again."
_LIMITED = "The indexer says its request limit is reached. Try again later."


@dataclass(frozen=True)
class IndexerCheck:
    ok: bool
    message: str


def _kind(categories: list[int]) -> SearchKind:
    """Movies when every category is a movie one, otherwise TV."""
    if categories and all(2000 <= c < 3000 for c in categories):
        return SearchKind.MOVIE
    return SearchKind.TV


def check_indexer(
    config: NewznabConfig, categories: list[int], client: NewznabClient | None = None
) -> IndexerCheck:
    """Ask *config*'s indexer for its capabilities, then for one small search."""
    client = client or NewznabClient(config)
    try:
        client.caps(timeout=_TIMEOUT_S)
        client.search(
            _kind(categories),
            query=_QUERY,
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
        if exc.code == 0:
            return IndexerCheck(False, _UNREACHABLE)
        if exc.code in (401, 403):
            return IndexerCheck(False, _REFUSED)
        return IndexerCheck(False, f"The indexer reported a problem: {str(exc)[:200]}")
    except (NewznabError, SafeHTTPError):
        return IndexerCheck(False, _UNREACHABLE)
    except Exception as exc:
        # The text of an unexpected error may hold the request's address: log its kind only.
        logger.warning("indexer test failed unexpectedly: %s", type(exc).__name__)
        return IndexerCheck(False, "The test failed unexpectedly. Check the address and the key.")
    return IndexerCheck(True, "The indexer answered a test search and accepted the key.")
