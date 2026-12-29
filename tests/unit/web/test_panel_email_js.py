"""The Email page of the panel: when the next weekly email goes and what it says, who gets it,
Send now and the service that sends it.

The real scripts run under node on the pane's own markup, at Saturday 12 December 2026.
"""

from __future__ import annotations

import json
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.node_batch import run_harness
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "panel_email_harness.js"
_VOID = {"input", "img", "br", "hr", "meta", "link", "use", "path"}


class _Spec(HTMLParser):
    """The markup as the [tag, attributes, *children] lists the fake DOM builds from."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[list[Any]] = [["div", {}]]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = [tag, {name: value or "" for name, value in attrs}]
        self.open[-1].append(node)
        if tag not in _VOID:
            self.open.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.open[-1].append([tag, {name: value or "" for name, value in attrs}])

    def handle_endtag(self, tag: str) -> None:
        if tag not in _VOID:
            self.open.pop()

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.open[-1].append(data)


@cache
def _markup() -> list[Any]:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    env.globals["asset_v"] = lambda path: "0"
    request = SimpleNamespace(state=SimpleNamespace(timezones=["Europe/London"]))
    spec = _Spec()
    spec.feed(env.get_template("panes/_p_email.html").render(request=request))
    return spec.open[0]


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps({"spec": _markup(), **args}))


def test_the_head_says_when_the_next_one_goes_and_where_its_links_lead() -> None:
    out = _run("head")

    assert out["when"] == "Monday 14 December, 09:00"
    assert out["who"] == "Goes to amy, when something is new."
    assert out["address"] == "https://mediaman.example.com"
    assert out["fold"] == "Mailgun" and out["open"] is False
    assert out["sub"].startswith("From mediaman@mg.example.com.")


def test_the_sending_card_works_once_a_later_read_of_the_settings_succeeds() -> None:
    out = _run("late")

    assert (out["before"], out["after"]) == (False, True)


def test_the_day_is_the_one_of_the_saved_timezone_and_several_days_are_named_short() -> None:
    # 10:00 UTC on Saturday is already Sunday 00:00 in Auckland
    out = _run(
        "head",
        stored={"scan_day": "sun", "scan_time": "00:30", "scan_timezone": "Pacific/Auckland"},
    )
    assert out["when"] == "Sunday 13 December, 00:30"
    assert _run("head", stored={"scan_day": "mon,thu"})["when"] == "Mon, Thu, 09:00"
    assert _run("head", stored={"scan_day": ""})["when"] == "Not scheduled"


def test_an_email_that_cannot_be_sent_yet_links_to_what_it_lacks() -> None:
    unset = _run("head", stored={"mailgun_domain": None, "base_url": None})
    assert unset["when"] == "Not set up" and unset["who"] is None
    assert unset["lacks"] == ["Set up email", "#intg-email"]
    assert unset["open"] is True

    address = _run("head", stored={"base_url": None})
    assert address["lacks"] == ["Add a Web address", "/?you=settings/connections"]
    assert address["address"] == "No web address yet"


def test_who_gets_it_lists_every_person_and_why_one_does_not() -> None:
    out = _run("people")

    assert out["people"] == [
        ["AamyGets it", False],
        ["BbobTurned off", True],
        ["CcyNo address", True],
        ["DdeeShares amy’s address", False],
    ]


def test_a_list_of_people_that_could_not_load_says_so_and_loads_on_try_again() -> None:
    out = _run("people", down=True)

    assert out["failed"] == "Couldn’t load who gets it."
    assert len(out["people"]) == 4 and out["who"] == "Goes to amy, when something is new."


def test_day_time_and_timezone_are_saved_as_chosen_the_time_after_a_pause() -> None:
    out = _run("schedule")

    assert out["puts"] == [
        {"scan_day": "thu"},
        {"scan_time": "10:30"},
        {"scan_timezone": "Europe/London"},
    ]
    assert out["day"] == "Thursday 17 December, 09:00"
    assert out["early"] == 1
    assert out["said"][0] == "Weekly email goes on Thursday"


def test_sender_server_and_keys_wait_for_their_save_and_each_is_sent() -> None:
    out = _run("fields")

    assert out["typed"] == 0
    # a provider not set up is only shown, until the Save that completes it
    assert out["chosen"]["puts"] == 1
    assert out["chosen"]["note"].startswith("Mail still goes with Mailgun.")
    assert out["completed"] == {"ses_secret_access_key": "made-up", "mail_provider": "ses"}
    assert set(out["keys"]) == {
        "mail_provider",
        "mailgun_domain",
        "mailgun_api_key",
        "mailgun_from_address",
        "ses_region",
        "ses_access_key_id",
        "ses_secret_access_key",
        "ses_from_address",
        "smtp_host",
        "smtp_from_address",
        "smtp_port",
        "smtp_security",
        "smtp_username",
        "smtp_password",
    }
    # one already set up takes over as it is chosen
    assert out["switched"] == {"mail_provider": "ses"}


def test_send_now_asks_to_whom_and_says_how_the_send_went() -> None:
    out = _run(
        "send",
        answers={
            "POST /api/newsletter/send": {"status": "started", "send_id": "a"},
            "GET /api/newsletter/send/status": {
                "status": "done",
                "result": {"ok": True, "sent_to": 1},
            },
        },
    )

    assert out["title"] == "Send the weekly email now"
    assert out["boxes"] == [["amy@example.com", True, False], ["bob@example.com", False, True]]
    assert out["posts"] == [{"recipients": ["amy@example.com"]}]
    assert out["said"] == ["Sent to 1 person"] and out["button"] == "Sent to 1"


def test_a_send_with_nothing_new_says_so() -> None:
    nothing = {"ok": True, "sent_to": 0, "message": "Nothing to send right now"}
    out = _run("send", answers={"POST /api/newsletter/send": nothing})

    assert out["said"] == ["Nothing to send right now"]


def test_a_send_whose_outcome_is_lost_is_never_put_as_try_again() -> None:
    out = _run(
        "send",
        answers={
            "POST /api/newsletter/send": {"status": "started", "send_id": "a"},
            "GET /api/newsletter/send/status": {"status": "idle"},
        },
    )

    assert out["errors"] == ["This started at 10:00 and may already have gone out."]


def test_send_now_without_a_way_to_send_says_what_is_missing() -> None:
    out = _run("send", stored={"base_url": None})

    assert out["posts"] == [] and out["errors"] == ["Set a Web address under Connections first"]


def test_the_next_email_is_drawn_small_and_whole_and_looking_sends_nothing() -> None:
    letter = {"subject": "New this week", "html": "<p>x</p>"}
    out = _run("letter", answers={"GET /api/newsletter/next": {"letter": letter}})

    assert out["drawn"] == ["em-preview", "em-full"]
    assert out["subject"] == "New this week"
    assert out["label"] == "Read the next email: New this week"
    assert out["posts"] == 0


def test_with_nothing_new_the_page_says_so() -> None:
    out = _run("letter")

    assert out["none"] == "Nothing new to send yet." and out["box"] is True and out["drawn"] == []


def test_everything_that_changes_something_is_marked_as_doing_so() -> None:
    # the rest only looks: the fold, the preview and a key's Show, Cancel and Replace
    out = _run("changing")

    looking = ("Show ", "Keep the saved ", "Replace the saved ")
    assert [name for name in out["unmarked"] if not name.startswith(looking)] == [
        "",
        "Mailgun",
    ]


def test_a_stored_day_or_zone_the_lists_do_not_offer_is_still_the_one_chosen() -> None:
    out = _run("head", stored={"scan_day": "mon,thu", "scan_timezone": "Asia/Kolkata"})

    assert out["chosen"] == [["mon,thu"], ["Asia/Kolkata"]]


def test_select_all_and_none_never_tick_somebody_who_turned_it_off() -> None:
    out = _run("quick")

    assert out["none"] == {"ticked": [], "send": False}
    assert out["all"] == {"ticked": ["amy@example.com"], "send": True}


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            {"fail": 429, "error": "rate_limited", "message": "Three sends a day."},
            "Three sends a day.",
        ),
        ({"ok": True, "sent_to": 1, "failed": 2}, "Sent to 1 of 3 (2 failed)"),
    ],
)
def test_a_send_refused_or_partly_failed_is_said_as_an_error(answer, said) -> None:
    out = _run("send", answers={"POST /api/newsletter/send": answer})

    assert (out["errors"], out["said"]) == ([said], [])


@pytest.mark.parametrize(("to", "people"), [(1, "1 person"), (3, "3 people")])
def test_the_head_says_when_the_last_one_went_and_to_how_many(to, people) -> None:
    last = {"at": "2026-12-07T09:00:00+00:00", "to": to}

    out = _run("head", answers={"GET /api/newsletter/last": {"last": last}})

    assert out["last"].startswith("Last sent ") and out["last"].endswith(f" to {people}.")


def test_a_web_address_that_is_not_http_blocks_the_send_and_says_why() -> None:
    out = _run("send", stored={"base_url": "mediaman.example.com"})

    assert out["posts"] == []
    assert out["errors"] == ["Make the Web address start with http:// or https:// first"]


def test_markup_in_the_from_address_stays_text() -> None:
    hostile = "<img src=x onerror=a()>"

    out = _run("head", stored={"mailgun_from_address": hostile})

    assert hostile in out["sub"] and out["made"] == 0


_REFUSED = {
    "POST /api/settings/test/email": {"fail": 200, "error": "auth_failed", "message": "No."}
}


@pytest.mark.parametrize(
    ("provider", "label", "key", "refusal"),
    [
        (None, "Mailgun API key", "mailgun_api_key", "Mailgun refused this key."),
        ("smtp", "SMTP password", "smtp_password", "SMTP refused this login."),
    ],
)
def test_a_refused_mail_secret_is_said_under_its_field_and_not_saved(
    provider, label, key, refusal
) -> None:
    out = _run(
        "secret",
        stored={"smtp_host": "smtp.example.com", "smtp_from_address": "amy@example.com"},
        provider=provider,
        type=[[label, "made-up"]],
        save=label,
        answers=_REFUSED,
    )

    # one already set up takes over as its card is chosen
    assert out["puts"] == []
    assert out["under"] == f"{refusal} Nothing is saved."
    assert out["held"] == "made-up"
    assert out["tests"][-1][key] == "made-up"


def test_a_mail_secret_that_passes_its_test_is_saved_once() -> None:
    out = _run("secret", type=[["Mailgun API key", "made-up"]], save="Mailgun API key")

    assert out["tests"] == [{"mailgun_api_key": "made-up"}]
    assert out["puts"] == [{"mailgun_api_key": "made-up"}]
    assert out["said"] == ["Mailgun API key saved"]
    assert out["held"] == ""


_SES = {"ses_region": "eu-west-1", "ses_from_address": "amy@example.com"}


def test_the_secret_that_completes_a_provider_is_tried_there_before_it_takes_over() -> None:
    args: dict[str, Any] = {
        "stored": {**_SES, "ses_access_key_id": "AKIAEXAMPLE"},
        "provider": "ses",
        "type": [["Amazon SES secret access key", "made-up"]],
        "save": "Amazon SES secret access key",
    }
    out = _run("secret", **args)
    saved = {"ses_secret_access_key": "made-up", "mail_provider": "ses"}
    assert out["tests"] == [saved] and out["puts"] == [saved]

    refused = _run("secret", **args, answers=_REFUSED)
    assert refused["puts"] == [] and refused["under"].startswith("Amazon SES refused this key.")


def test_a_secret_of_a_provider_that_still_lacks_something_is_saved_untried() -> None:
    out = _run(
        "secret",
        stored=_SES,
        provider="ses",
        type=[["Amazon SES secret access key", "made-up"]],
        save="Amazon SES secret access key",
    )

    assert out["tests"] == []
    assert out["puts"] == [{"ses_secret_access_key": "made-up"}]


def test_what_is_typed_beside_a_secret_is_tried_and_saved_with_it() -> None:
    out = _run(
        "secret",
        stored={**_SES, "mail_provider": "ses", "ses_access_key_id": "AKIAOLD"},
        type=[
            ["Amazon SES access key ID", "AKIAEXAMPLE"],
            ["Amazon SES secret access key", "made-up"],
        ],
        save="Amazon SES secret access key",
    )

    pair = {"ses_access_key_id": "AKIAEXAMPLE", "ses_secret_access_key": "made-up"}
    assert out["tests"] == [pair] and out["puts"] == [pair]
