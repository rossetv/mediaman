"""The section list in its groups, every setting in one place of the pane, and Connections."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.settings import router as settings_router
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_GENERAL_JS = (_TEMPLATE_DIR.parent / "static/js/settings/general.js").read_text()

_SECRETS = (
    "plex_token",
    "mailgun_api_key",
    "ses_secret_access_key",
    "smtp_password",
    "openai_api_key",
    "anthropic_api_key",
    "tmdb_read_token",
    "omdb_api_key",
)


def _stored() -> dict[str, str]:
    """A value other than the default for every setting the save bar sends."""
    models = _TEMPLATES.env.globals["ai_models"]
    options = _TEMPLATES.env.globals["ai_options"]
    values = {
        "plex_url": "http://plex.example.com:32400",
        "mail_provider": "ses",
        "mailgun_domain": "mg.example.com",
        "mailgun_from_address": "one@example.com",
        "ses_region": "eu-west-1",
        "ses_access_key_id": "made-up-id",
        "ses_from_address": "two@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": "2525",
        "smtp_security": "tls",
        "smtp_username": "made-up-user",
        "smtp_from_address": "three@example.com",
        "ai_provider": "anthropic",
        "ai_questions_per_day": "7",
        "ai_everyone_per_day": "70",
        "ai_monthly_budget": "12",
        "ai_picks_every_days": "3",
        "base_url": "https://media.example.com",
        "scan_day": "thu",
        "scan_time": "18:30",
        "scan_timezone": "Europe/London",
        "library_sync_interval": "60",
        "eviction_mode": "on",
        "keep_free_gb": "30",
        "daily_limit_gb": "300",
        "daily_limit_on": "false",
        "evict_only_recoverable": "false",
        "suggestions_enabled": "false",
        "google_cast_enabled": "true",
        "keep_signed_in": "off",
    }
    for provider, keys in (
        ("openai", ("openai_model", "openai_search_model")),
        ("anthropic", ("anthropic_model", "anthropic_search_model")),
    ):
        for key in keys:
            values[key] = models[provider]["models"][-1]["id"]
    for key in (
        "ai_picks_effort",
        "ai_search_effort",
        "anthropic_picks_effort",
        "anthropic_search_effort",
    ):
        values[key] = "high"
    for key in (
        "ai_picks_per_person",
        "ai_people_per_scan",
        "ai_refresh_every_days",
        "ai_refreshes_per_day",
        "ai_history_titles",
        "ai_answer_titles",
        "ai_phrases",
    ):
        values[key] = str(options[key][0] + 1)
    return values


class _Fields(HTMLParser):
    """How often each id is on the page, and what each field holds."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: dict[str, int] = {}
        self.values: dict[str, str] = {}
        self._select = ""

    def handle_starttag(self, tag, attrs):
        given = dict(attrs)
        key = given.get("id")
        if key:
            self.seen[key] = self.seen.get(key, 0) + 1
        if tag == "input" and key:
            self.values[key] = given.get("value") or ""
        elif tag == "select":
            self._select = key or ""
        elif tag == "option" and "selected" in given:
            self.values[self._select] = given.get("value") or ""


@pytest.fixture
def pane(app_factory, authed_client, conn, monkeypatch):
    app = app_factory(settings_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)

    def get(engine: str = "off") -> str:
        monkeypatch.setenv("MEDIAMAN_ENGINE", engine)
        return client.get("/settings?pane=1").text

    return get


@pytest.mark.parametrize("engine", ["on", "off"])
def test_every_setting_sent_on_a_save_is_on_the_page_once_holding_its_stored_value(
    pane, conn, engine
) -> None:
    stored = _stored()
    insert_settings(conn, **stored)
    insert_settings(conn, **dict.fromkeys(_SECRETS, "cipher"), encrypted=1)
    sent = set(re.findall(r"\b[vn]\('(\w+)'\)", _GENERAL_JS))

    html = pane(engine)

    page = _Fields()
    page.feed(html)
    assert sent == set(stored) | set(_SECRETS)
    assert {key: page.seen.get(key) for key in sent} == dict.fromkeys(sent, 1)
    assert {key: page.values[key] for key in stored} == stored
    for key in _SECRETS:
        assert re.search(rf'class="inp-wrap inp-secret is-saved">\s*<input[^>]*id="{key}"', html)


def _menu(html: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Each group of the section list: its heading, and each row's section and name."""
    nav = html[html.index('class="stx__nav"') : html.index('class="stx__body"')]
    return [
        (
            "".join(re.findall(r'class="stx-group__t">([^<]+)<', group)),
            re.findall(r'data-sec="(\w+)">.*?class="stx-link__name">([^<]+)<', group, re.S),
        )
        for group in nav.split('class="stx-group"')[1:]
    ]


@pytest.mark.parametrize("engine", ["on", "off"])
def test_the_section_list_stands_in_its_groups_and_the_sections_follow_its_order(
    pane, engine
) -> None:
    html = pane(engine)

    downloading = [("downloading", "Downloading")] if engine == "on" else []
    assert _menu(html) == [
        ("", [("overview", "Overview")]),
        ("Your library", [("libraries", "Libraries"), ("cleanup", "Cleanup"), *downloading]),
        (
            "For people",
            [
                ("email", "Email"),
                ("ai", "AI"),
                ("tvs", "TVs &amp; Casting"),
                ("users", "Users &amp; Access"),
            ],
        ),
        ("This server", [("connections", "Connections")]),
    ]
    listed = [sec for _, rows in _menu(html) for sec, _ in rows]
    assert re.findall(r'<section class="stx-sec" data-sec="(\w+)"', html) == listed


@pytest.mark.parametrize(
    ("provider", "name"),
    [("", "Mailgun"), ("ses", "Amazon SES"), ("smtp", "SMTP")],
)
def test_email_is_named_after_the_service_in_use(pane, conn, provider, name) -> None:
    if provider:
        insert_settings(conn, mail_provider=provider)

    html = pane()

    assert f'<span class="stx-link__sub">Weekly email, {name}</span>' in html
    assert f'<span data-used-name="email">{name}</span>' in html


_FINISHED = {"setup_finished": "true"}
_IN_A_FOLDER = {"plex_libraries": '["1"]', "disk_thresholds": '{"1": {"path": "/media/films"}}'}
_PLAIN = "Evict only when a disk needs room"


@pytest.mark.parametrize(
    ("stored", "line"),
    [
        (
            {"eviction_mode": "on", "keep_free_gb": "100", **_FINISHED, **_IN_A_FOLDER},
            "Keeps 100 GB free on each disk",
        ),
        ({"eviction_mode": "on", **_FINISHED, **_IN_A_FOLDER}, "Keeps 20 GB free on each disk"),
        ({"eviction_mode": "on", **_IN_A_FOLDER}, _PLAIN),
        ({"eviction_mode": "on", **_FINISHED}, _PLAIN),
        ({"eviction_mode": "off", "keep_free_gb": "100"}, "Automatic eviction is off"),
    ],
)
def test_cleanup_s_line_is_served_with_what_is_kept_free(pane, conn, stored, line) -> None:
    insert_settings(conn, **stored)

    html = pane()

    served = re.search(
        r'data-sec="cleanup">.*?<span class="stx-link__sub[^>]*>([^<]*)<', html, re.S
    )
    assert served[1] == line


@pytest.mark.parametrize(
    ("level", "words"), [("warn", "Near its monthly limit"), ("cap", "Monthly limit reached")]
)
def test_the_ai_budget_is_told_once_on_the_list_s_ai_line(pane, monkeypatch, level, words) -> None:
    monkeypatch.setitem(_TEMPLATES.env.globals, "ai_budget_alert", {"level": level})

    html = pane()

    line = re.search(r'data-sec="ai">.*?(<span class="stx-link__sub.*?)</a>', html, re.S)[1]
    assert re.match(rf'<span class="stx-link__sub is-warn"[^>]*>{words}</span>', line)
    assert "ai-dot" not in line


def _render(**context: object) -> str:
    env = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR))).env
    return env.get_template("settings/_sec_connections.html").render(**context)


def test_connections_holds_the_web_address_and_the_services_set_up_nowhere_else() -> None:
    html = _render(settings={})

    assert 'id="base_url"' in html
    assert re.findall(r'class="intg-card is-collapsed" id="intg-(\w+)"', html) == [
        "plex",
        "tmdb",
        "omdb",
    ]


def test_the_plex_card_leads_to_signing_in_again_or_another_server() -> None:
    html = _render(settings={})

    start = html.index('id="intg-plex"')
    plex = html[start : html.index('id="intg-tmdb"')]
    assert 'href="/?you=settings/overview/plex"' in plex


@pytest.mark.parametrize("engine", [True, False])
def test_connections_leads_to_the_services_set_up_where_they_are_used(engine) -> None:
    html = _render(settings={}, engine_settings=engine)

    downloading = ["downloading"] if engine else []
    assert re.findall(r'href="#setg-(\w+)"', html) == ["email", "ai", *downloading]
