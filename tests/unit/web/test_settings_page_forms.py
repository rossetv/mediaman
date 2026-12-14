"""The settings and account pages: account forms, password fields and the section rail."""

from __future__ import annotations

import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.settings import router as settings_router
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))


class _Page(HTMLParser):
    """Record each form's submit buttons, the account password inputs, and the rail links.

    Saved service secrets (autocomplete off) have their own reveal button and are left out.
    """

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, list[str]] = {}
        self._form: str | None = None
        self.passwords: list[dict] = []
        self.rail: dict[str, list[str]] = {}
        self.settings: set[str] = set()
        self._rail_link: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag in ("input", "select") and a.get("id") and not self._form:
            self.settings.add(a["id"])
        if tag == "form":
            self._form = a.get("id")
            self.forms[self._form] = []
        elif tag == "button" and self._form and a.get("type") == "submit":
            self.forms[self._form].append(a.get("id"))
        elif tag == "input" and a.get("type") == "password" and a.get("autocomplete") != "off":
            self.passwords.append(a)
        elif tag == "a" and "stx-link" in classes:
            self._rail_link = a["data-sec"]
            self.rail[self._rail_link] = []
        elif tag == "span" and self._rail_link:
            self.rail[self._rail_link].append(" ".join(classes))

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag == "a":
            self._rail_link = None


def _parse(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    return page


@pytest.fixture
def settings_html(app_factory, authed_client, conn) -> str:
    app = app_factory(settings_router, conn=conn, state_extras={"templates": _TEMPLATES})
    return authed_client(app, conn).get("/settings?pane=1").text


@pytest.fixture
def account_html(app_factory, authed_client, conn) -> str:
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    return authed_client(app, conn).get("/account?pane=1").text


def test_team_form_submits_with_enter(settings_html):
    forms = _parse(settings_html).forms

    assert forms["add-user-form"] == ["btn-submit-add-user"]


@pytest.mark.parametrize("page", ["settings_html", "account_html"])
def test_every_password_field_can_be_shown(page, request):
    html = request.getfixturevalue(page)
    passwords = _parse(html).passwords

    assert passwords
    for field in passwords:
        box = html.split(f'id="{field["id"]}"', 1)[1].split("</div>", 1)[0]
        assert re.search(rf'class="pwd-eye" [^>]*aria-controls="{field["id"]}"', box)
    root = re.search(
        r'<div data-you-group="\w+" data-styles="([^"]*)" data-scripts="([^"]*)"', html
    )
    assert "/static/js/password-form.js?v=" in root[2].split()
    assert "/static/css/_password.css?v=" in root[1].split()


def test_every_setting_on_the_page_is_sent_when_it_is_saved(settings_html):
    harness = Path(__file__).parent / "js" / "settings_harness.js"
    sent = subprocess.run(
        ["node", str(harness), "payloadKeys"], capture_output=True, text=True, check=True
    )

    # the subscriber to add has its own button
    on_page = _parse(settings_html).settings - {"new-subscriber-email"}
    assert "base_url" in on_page
    assert on_page - set(json.loads(sent.stdout)) == set()


def test_the_newsletter_message_is_announced(settings_html):
    tag = re.search(r'<[^>]*\bid="newsletter-send-status"[^>]*>', settings_html)
    assert tag and 'role="status"' in tag[0]


def test_integrations_list_row_carries_no_fixed_count(settings_html):
    rail = _parse(settings_html).rail

    assert "integrations" in rail
    assert [c for c in rail["integrations"] if "stx-badge" in c] == []


def _models_shown(app_factory, authed_client, conn) -> dict[str, str]:
    """The model the AI card holds for each setting, as the page is served."""
    app = app_factory(settings_router, conn=conn, state_extras={"templates": _TEMPLATES})
    html = authed_client(app, conn).get("/settings?pane=1").text
    return dict(re.findall(r'<input type="hidden" id="(\w+_model)"[^>]*value="([^"]*)"', html))


def test_a_stored_model_no_longer_offered_shows_the_one_the_ai_is_called_with(
    app_factory, authed_client, conn
):
    from tests.helpers.factories import insert_settings

    insert_settings(conn, openai_model="gpt-5-retired", anthropic_model="claude-2-retired")
    shown = _models_shown(app_factory, authed_client, conn)
    assert (shown["openai_model"], shown["anthropic_model"]) == ("gpt-6.2-sol", "claude-sonnet-5-5")


@pytest.mark.parametrize(("stored", "shown"), [(None, "gpt-6.1-terra"), ("", "gpt-6.3-astra")])
def test_the_search_model_shows_the_fast_one_until_saved_as_the_main_ones(
    app_factory, authed_client, conn, stored, shown
):
    from tests.helpers.factories import insert_settings

    insert_settings(conn, openai_model="gpt-6.3-astra")
    if stored is not None:
        insert_settings(conn, openai_search_model=stored)
    assert _models_shown(app_factory, authed_client, conn)["openai_search_model"] == shown


@pytest.mark.parametrize("key", ["openai_model", "openai_search_model"])
def test_a_saved_6_2_astra_shows_as_the_6_3_that_replaced_it(app_factory, authed_client, conn, key):
    from tests.helpers.factories import insert_settings

    insert_settings(conn, **{key: "gpt-6.2-astra"})
    assert _models_shown(app_factory, authed_client, conn)[key] == "gpt-6.3-astra"
