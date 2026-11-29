"""The sign-in page reached on the way back to a page: it says the session ended."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router

_WEB = Path(mediaman.web.__file__).parent
_EXPIRED = "You were signed out. Sign in again to carry on."
_SAFETY = "You were signed out for safety."


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(_WEB / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    return TestClient(app)


def test_the_way_back_to_a_page_says_the_session_ended(client):
    assert _EXPIRED in client.get("/login?next=/watch/movie/9001").text


@pytest.mark.parametrize("query", ["", "?next=", "?next=//evil.example", "?out=1&next=/history"])
def test_no_page_to_go_back_to_or_a_log_out_says_nothing_of_it(client, query):
    assert _EXPIRED not in client.get("/login" + query).text


def test_a_session_dropped_for_safety_says_only_why(client):
    html = client.get("/login?out=safety&next=/history").text
    assert _SAFETY in html and _EXPIRED not in html
