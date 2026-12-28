"""Email and AI each hold all of their own settings."""

from __future__ import annotations

import re

from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.templates import with_app_globals

_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))


def _section(name: str, **settings: str) -> str:
    return _ENV.get_template(f"settings/_sec_{name}.html").render(settings=settings, timezones=[])


def test_email_holds_the_weekly_email_and_the_service_that_sends_it() -> None:
    html = _section("email")

    for held in ("btn-send-newsletter", "scan_day", "scan_time", "scan_timezone", "intg-email"):
        assert f'id="{held}"' in html
    assert 'href="#setg-connections"' in html
    assert "in General" not in html


def test_the_from_address_on_the_mail_card_is_shown_as_text() -> None:
    html = _section("email", mailgun_from_address="<img src=x>")

    assert "From &lt;img src=x&gt;." in html
    assert "From <img" not in html


def test_ai_holds_the_switch_the_numbers_and_the_provider() -> None:
    html = _section("ai")

    assert re.findall(r'id="(setg-ai-need|aio|intg-ai)"', html) == [
        "setg-ai-need",
        "aio",
        "intg-ai",
    ]
