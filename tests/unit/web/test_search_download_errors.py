"""A failed ask must not block an immediate retry, and a bad one never reaches the engine."""

# ruff: noqa: F811

from __future__ import annotations

from unittest.mock import patch

import pytest

from mediaman.domain.engine.api import EngineUnavailable
from tests.unit.web.test_search_download_rate_limit import (  # noqa: F401
    _setup_limiters,
    _valid_body,
    app,
    authed_client,
    engine,
)


@pytest.fixture(autouse=True)
def _reset():
    _setup_limiters()


def _ask(client, tmdb_id: int, **body):
    return client.post("/api/search/download", json=_valid_body(tmdb_id=tmdb_id) | body)


def test_a_refused_add_does_not_block_an_immediate_retry(authed_client, engine, monkeypatch):
    def down(*_a, **_k):
        raise EngineUnavailable("an indexer is not answering")

    with monkeypatch.context() as patched:
        patched.setattr(engine, "add_title", down)
        assert _ask(authed_client, 7).status_code == 503
    assert _ask(authed_client, 7).status_code == 200


@pytest.mark.parametrize("broken", ["add_title", "get_user_email"])
def test_a_raising_ask_releases_the_dedup_key(authed_client, engine, monkeypatch, broken):
    target = engine if broken == "add_title" else "mediaman.domain.media_actions.requests"
    with monkeypatch.context() as patched:
        if broken == "add_title":
            patched.setattr(target, broken, _explode)
        else:
            patched.setattr(f"{target}.{broken}", _explode)
        with pytest.raises(RuntimeError):
            _ask(authed_client, 8)
    assert _ask(authed_client, 8).status_code == 200


def _explode(*_a, **_k):
    raise RuntimeError("boom")


@pytest.mark.parametrize("title", ["Dune\nBcc: x", "Dune\x00"])
def test_a_title_with_a_control_character_is_refused_before_anything_is_added(
    authed_client, engine, title
):
    with patch.object(engine, "add_title") as add:
        assert _ask(authed_client, 9, title=title).status_code == 422
    add.assert_not_called()
