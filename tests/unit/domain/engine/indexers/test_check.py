"""The indexer test says in plain words how an indexer answered, and never echoes its key."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.indexers.check import check_indexer
from mediaman.domain.engine.indexers.newznab import (
    NewznabConfig,
    NewznabCredentialsError,
    NewznabIndexerError,
    NewznabRateLimitedError,
)

KEY = "secret-key-value"
CONFIG = NewznabConfig(base_url="https://idx.example", api_key=KEY, name="Example", id=1)


class FakeClient:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = []

    def caps(self, **kw):
        self.calls.append("caps")

    def search(self, kind, **kw):
        self.calls.append(("search", kind.value, kw["categories"], kw["limit"]))
        if self.fail:
            raise self.fail
        return []


def test_a_working_indexer_is_asked_its_caps_then_one_small_search():
    client = FakeClient()
    result = check_indexer(CONFIG, [2000, 2040], client)
    assert result.ok
    assert client.calls == ["caps", ("search", "movie", [2000, 2040], 1)]


def test_tv_categories_search_tv_and_no_categories_use_the_default():
    client = FakeClient()
    check_indexer(CONFIG, [], client)
    assert client.calls[1][1:] == ("tv", None, 1)


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (NewznabCredentialsError(f"Example: indexer error 100: bad {KEY}"), "refused the API key"),
        (NewznabRateLimitedError("Example: limit"), "request limit"),
        (NewznabIndexerError("Example: no answer from the indexer", 0), "could not reach"),
        (NewznabIndexerError("Example: HTTP 403 from the indexer", 403), "refused the API key"),
    ],
)
def test_a_failure_becomes_a_plain_sentence_without_the_key(error, words):
    result = check_indexer(CONFIG, [], FakeClient(fail=error))
    assert not result.ok
    assert words in result.message
    assert KEY not in result.message


@pytest.mark.parametrize(
    ("message", "code", "worked", "words"),
    [
        ("Example: HTTP 522 from the indexer", 522, False, "site is down"),
        (
            "Example: no answer from the indexer (timed out)",
            0,
            True,
            "changed the address, check it",
        ),
        ("Example: no answer from the indexer (no connection)", 0, True, "changed the address"),
        ("Example: indexer error 501: Download limit reached", 501, True, "limit reached"),
        ("Example: no answer from the indexer (timed out)", 0, False, "Check the address"),
        ("Example: no answer from the indexer (name not found)", 0, True, "find the indexer"),
        ("Example: no answer from the indexer (address refused)", 0, True, "may not connect"),
        ("Example: HTTP 404 from the indexer", 404, True, "no indexer at that address"),
    ],
)
def test_a_down_site_and_a_wrong_address_are_told_apart(message, code, worked, words):
    client = FakeClient(fail=NewznabIndexerError(message, code))

    result = check_indexer(CONFIG, [], client, worked=worked)

    assert words in result.message
    assert "Error" not in result.message


def test_an_unexpected_error_is_not_echoed():
    result = check_indexer(CONFIG, [], FakeClient(fail=RuntimeError(f"https://x?apikey={KEY}")))
    assert not result.ok
    assert KEY not in result.message
