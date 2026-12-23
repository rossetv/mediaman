"""The pages a mail's link opens to stop a mail or to confirm an address: what each state says, what
it offers to press, and that nothing in them is read as markup."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.templating import Jinja2Templates

import mediaman.web
from tests.unit.web._css import contrast, rgb, style, token

_TEMPLATES = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))


def _page(name: str, method: str = "GET", **context: object) -> str:
    request = SimpleNamespace(method=method, state=None)
    return _TEMPLATES.get_template(name).render(request=request, **context)


def _stop(state: str, what: str = "weekly", **more: object) -> str:
    context = {"email": "mia@example.com", "token": "t0k", "back": "b4ck", **more}
    return _page("subscribers/unsubscribe.html", state=state, what=what, **context)


def _heading(html: str) -> str:
    (heading,) = re.findall(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    return heading.strip()


def _forms(html: str) -> list[tuple[str, dict[str, str], str]]:
    """Each form: where it posts, its fields and the words of its button."""
    return [
        (
            action,
            dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', inside)),
            re.sub(r"<[^>]+>", "", re.search(r"<button.*?</button>", inside, re.S)[0]).strip(),
        )
        for action, inside in re.findall(
            r'<form method="POST" action="([^"]*)"[^>]*>(.*?)</form>', html, re.S
        )
    ]


_STOP = {"token": "t0k", "do": "stop"}
_ON = {"token": "t0k", "do": "on", "back": "b4ck"}


@pytest.mark.parametrize(
    ("state", "more", "heading", "forms"),
    [
        ("ask", {}, "Stop the weekly mail?", [(_STOP, "Stop")]),
        ("done", {}, "The weekly mail is off", [(_ON, "Turn it back on")]),
        ("on", {}, "The weekly mail is on", []),
        ("already", {}, "The weekly mail is already off", []),
        ("unused", {"token": "", "back": ""}, "That address isn’t used any more", []),
        ("failed", {"do": "stop"}, "Stop the weekly mail?", [(_STOP, "Try again")]),
        ("failed", {"do": "on"}, "Turn the weekly mail back on?", [(_ON, "Try again")]),
        ("old", {"email": "", "token": "", "back": ""}, "This link is too old", []),
        ("many", {"email": "", "token": "", "back": ""}, "Too many tries", []),
    ],
)
def test_each_state_of_stopping_says_what_is_so_and_offers_what_can_be_done(
    state: str, more: dict[str, object], heading: str, forms: list[tuple[dict[str, str], str]]
) -> None:
    html = _stop(state, **more)

    assert _heading(html) == heading
    assert f"<title>{heading} · mediaman</title>" in html
    assert _forms(html) == [("/unsubscribe", *form) for form in forms]


def test_stopping_the_mails_about_requests_names_those() -> None:
    assert _heading(_stop("ask", "asked")) == "Stop mails about what you ask for?"
    assert _heading(_stop("done", "asked")) == "Mails about what you ask for are off"
    assert "still come" in _stop("ask") and "still come" not in _stop("ask", "asked")


@pytest.mark.parametrize("state", ["old", "already"])
def test_where_nothing_is_pressed_the_mail_settings_are_after_a_sign_in(state: str) -> None:
    html = _stop(state, back="")

    assert 'href="/login?next=%2F%3Fyou%3Dprofile%2Fnotifications"' in html


@pytest.mark.parametrize(
    ("state", "heading", "forms"),
    [
        ("ask", "Use this address?", [("/email/confirm", {"token": "t0k"}, "Use this address")]),
        ("changed", "Your address is changed", []),
        ("taken", "That address is taken", []),
        ("gone", "This link doesn’t work any more", []),
        ("limited", "Too many tries", []),
    ],
)
def test_each_state_of_confirming_says_what_is_so_and_offers_what_can_be_done(
    state: str, heading: str, forms: list[tuple[str, dict[str, str], str]]
) -> None:
    html = _page("email_confirm.html", state=state, email="new@example.com", token="t0k")

    assert _heading(html) == heading
    assert _forms(html) == forms
    assert ("<b>new@example.com</b>" in html) is (state in ("ask", "changed", "taken"))


@pytest.mark.parametrize("state", ["ask", "done", "on", "already", "unused"])
def test_an_address_is_never_read_as_markup(state: str) -> None:
    html = _stop(state, email='"><img src=x>', token='"><b>', back='"><b>')

    assert "<img src=x" not in html and '"><b>' not in html
    assert "&lt;img src=x&gt;" in html


def test_what_is_done_is_no_button_and_the_bar_does_not_say_the_pill_again() -> None:
    assert re.search(r'<div class="share-pill"[^>]*>.*?Stopped', _stop("done"), re.S)
    assert "data-opens" in _stop("already") and "data-opens" not in _stop("ask")
    hidden = style(".share-bar:has(~ main [data-opens]) .btn", "_link.css")
    assert hidden["visibility"] == "hidden"


def test_the_quiet_press_reads_on_the_page() -> None:
    colour = style(".link-page__quiet", "_link.css")["color"]

    assert contrast(rgb(token(colour[4:-1])), rgb(token("--bg"))) >= 4.5
