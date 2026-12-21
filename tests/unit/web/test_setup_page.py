"""The setup page as served: its steps, its styles and scripts, and the fields its checks send."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.setup import code, guard
from mediaman.web.routes import setup as setup_routes
from mediaman.web.routes.settings.testers import SERVICE_TESTER_KEYS

_TEMPLATES = Path(mediaman.web.__file__).parent / "templates"


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[dict[str, str | None]] = []
        self.styles: list[str] = []
        self.ids: list[str] = []
        self.keys: set[str] = set()
        self.steps: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "script":
            self.scripts.append(a)
        if tag == "link" and a.get("rel") == "stylesheet":
            self.styles.append(str(a["href"]).split("?")[0])
        if a.get("id"):
            self.ids.append(str(a["id"]))
        if a.get("data-key"):
            self.keys.add(str(a["data-key"]))
        if tag == "form" and a.get("data-step"):
            self.steps.append(str(a["data-step"]))


@pytest.fixture(autouse=True)
def _fresh_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "_opened_at", None)
    monkeypatch.setattr(code, "_code", None)


@pytest.fixture
def page(app_factory: Any, conn: Any) -> _Page:
    templates = Jinja2Templates(directory=str(_TEMPLATES))
    app = app_factory(setup_routes.router, conn=conn, state_extras={"templates": templates})
    resp = TestClient(
        app, base_url="http://10.0.0.2:8282", follow_redirects=False, client=("10.0.0.5", 50000)
    ).get("/setup")
    assert resp.status_code == 200
    parsed = _Page()
    parsed.feed(resp.text)
    return parsed


def test_the_page_holds_every_step_and_the_refusal_in_place_of_them(page: _Page) -> None:
    assert page.steps == [*setup_routes.PAGE_STEPS[:1], "stop", *setup_routes.PAGE_STEPS[1:]]


def test_bringing_a_library_in_comes_after_the_libraries_and_is_not_counted_as_progress() -> None:
    from mediaman.domain.setup.progress import STEPS

    steps = setup_routes.PAGE_STEPS
    assert steps.index("source") == steps.index("libraries") + 1 == steps.index("apps") - 1
    assert "source" not in STEPS


def test_every_id_on_the_page_is_its_own(page: _Page) -> None:
    assert len(page.ids) == len(set(page.ids))


def test_the_page_runs_no_inline_script_and_loads_the_settings_styles(page: _Page) -> None:
    # The CSP allows no inline script: every script has a source.
    assert all(s.get("src") for s in page.scripts), page.scripts
    sources = [str(s["src"]).split("?")[0] for s in page.scripts]
    assert "/static/js/setup.js" in sources
    assert sources.index("/static/js/core/reauth.js") < sources.index("/static/js/setup.js")
    assert sources.index("/static/js/password-form.js") < sources.index("/static/js/setup.js")
    for sheet in ("/static/bundle/app.css", "/static/css/_password.css", "/static/css/_setup.css"):
        assert sheet in page.styles


def test_each_check_on_the_page_can_send_every_key_its_tester_reads(page: _Page) -> None:
    for service in ("plex", "radarr", "sonarr", "nzbget", "email"):
        missing = SERVICE_TESTER_KEYS[service] - page.keys
        assert not missing, (service, missing)
