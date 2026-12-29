"""What the Libraries pane serves, with downloads switched on on the server and off."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE

#: The scripts only a server that downloads has a use for: quality, rules, titles, folders of
#: new ones, copies not taken and finished downloads.
QUALITY = ["effect", "meter", "rules", "folders", "titles", "not_taken", "paths"]


@pytest.fixture
def pane(conn, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")

    def _get(engine: str) -> str:
        monkeypatch.setenv("MEDIAMAN_ENGINE", engine)
        set_connection(conn)
        app = create_app()
        app.state.config = SimpleNamespace(secret_key=secret_key)
        name = f"amy{engine}"
        create_user(conn, name, "Correct-Horse-9-battery", enforce_policy=False, role="admin")
        client = TestClient(app, follow_redirects=False)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return client.get("/pane/libraries").text

    return _get


def _scripts(html: str) -> list[str]:
    named = re.search(r'data-scripts="([^"]*)"', html).group(1)
    return re.findall(r"/static/js/panel/(?:libraries/)?(\w+)\.js", named)


def test_with_downloads_on_the_page_has_its_quality_and_its_places(pane) -> None:
    html = pane("on")

    assert _scripts(html) == ["disks", "places", "core", *QUALITY, "home"]
    assert "_panel_libraries.css" in html
    assert 'data-view="settings/libraries/not-taken"' in html


def test_with_downloads_off_quality_rules_titles_and_copies_not_taken_are_left_out(pane) -> None:
    html = pane("off")

    assert _scripts(html) == ["disks", "places", "core", "home"]
    assert re.findall(r'data-view="([^"]+)"', html) == ["settings/libraries"]
    assert 'data-engine="off"' in html
