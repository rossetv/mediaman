"""The keep page while its link is pressed too often."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.config import Config
from mediaman.platform.db import set_connection
from mediaman.web.routes.keep import _KEEP_GET_LIMITER
from mediaman.web.routes.keep import router as keep_router
from tests.unit.web.test_keep_route import SECRET

_TEMPLATE_DIR = Path(mediaman.web.__file__).parent / "templates"


def _client(conn: sqlite3.Connection) -> TestClient:
    app = FastAPI()
    app.include_router(keep_router)
    app.state.config = Config(secret_key=SECRET)
    app.state.db = conn
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
    set_connection(conn)
    return TestClient(app, raise_server_exceptions=True)


def test_too_many_opens_show_the_page_that_says_so_with_a_way_to_try_again(conn):
    with patch.object(_KEEP_GET_LIMITER, "check", return_value=False):
        resp = _client(conn).get("/keep/badtoken")

    assert resp.status_code == 429 and resp.headers["Retry-After"] == "60"
    assert "Too many tries" in resp.text and '<a class="share-pill is-get" href="">' in resp.text
