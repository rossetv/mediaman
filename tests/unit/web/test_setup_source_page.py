"""The setup page's step for bringing a library in: where it sits, and what it holds."""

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
from tests.helpers.factories import insert_settings

_TEMPLATES = Path(mediaman.web.__file__).parent / "templates"


class _Page(HTMLParser):
    """The page's forms in order, and what sits inside the source step."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[str] = []
        self.in_source = False
        self.inputs: list[dict[str, str | None]] = []
        self.labels_for: set[str] = set()
        self.cards: list[str] = []
        self.by_id: dict[str, dict[str, str | None]] = {}
        self.bar: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "form" and a.get("data-step"):
            self.forms.append(str(a["data-step"]))
            self.in_source = a["data-step"] == "source"
        if tag == "li" and a.get("data-for"):
            self.bar.append(str(a["data-for"]))
        if a.get("id"):
            self.by_id[str(a["id"])] = a
        if not self.in_source:
            return
        if tag in ("input", "select"):
            self.inputs.append(a)
        if tag == "label" and a.get("for"):
            self.labels_for.add(str(a["for"]))
        if tag == "button" and a.get("data-src"):
            self.cards.append(str(a["data-src"]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.in_source = False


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


def test_the_step_comes_after_libraries_and_before_the_download_apps(page: _Page) -> None:
    steps = [s for s in page.forms if s != "stop"]
    assert steps.index("libraries") + 1 == steps.index("source") == steps.index("apps") - 1
    assert page.bar.index("source") == page.bar.index("libraries") + 1


def test_the_step_offers_exactly_the_three_ways_in(page: _Page) -> None:
    assert page.cards == ["arr", "plex", "empty"]


def test_the_typed_keys_have_no_data_key_so_no_saved_setting_can_fill_them(page: _Page) -> None:
    # Every field with a data-key is filled from the saved settings, and a key typed here is
    # used once and never kept.
    assert page.inputs
    assert not [i for i in page.inputs if i.get("data-key")]
    for field in ("src-sonarr-key", "src-radarr-key"):
        assert page.by_id[field]["type"] == "password"
        assert page.by_id[field]["autocomplete"] == "off"


def test_every_field_of_the_step_has_its_label(page: _Page) -> None:
    for i in page.inputs:
        assert i["id"] in page.labels_for, i


def test_progress_is_a_labelled_bar_and_a_failure_is_announced(page: _Page) -> None:
    bar = page.by_id["src-prog-bar"]
    assert bar["role"] == "progressbar"
    assert bar["aria-labelledby"] in page.by_id
    assert page.by_id["src-fail"]["role"] == "alert"


def test_once_setup_is_finished_the_step_offers_only_the_move_from_the_apps(
    app_factory: Any, authed_client: Any, conn: Any
) -> None:
    templates = Jinja2Templates(directory=str(_TEMPLATES))
    app = app_factory(setup_routes.router, conn=conn, state_extras={"templates": templates})
    client = authed_client(app, conn)
    insert_settings(conn, setup_finished="true")

    resp = client.get("/setup/source?single=1")

    parsed = _Page()
    parsed.feed(resp.text)
    assert parsed.cards == ["arr"]
    assert "data-src-other" not in resp.text.split('id="src-arr"')[1].split("</section>")[0]
