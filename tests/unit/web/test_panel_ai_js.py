"""The AI page of the panel: panel/ai.js and ai_options.js over the pane's own markup."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.node_batch import run_harness
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "panel_ai_harness.js"
_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
_VOID = {"input", "br", "img", "use", "path", "meta", "link", "hr"}


class _Spec(HTMLParser):
    """Markup as [tag, attrs, ...children] arrays, for the fake DOM."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: list = ["div", {}]
        self._open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = [tag, {k: "" if v is None else v for k, v in attrs}]
        self._open[-1].append(node)
        if tag not in _VOID:
            self._open.append(node)

    def handle_startendtag(self, tag, attrs):
        self._open[-1].append([tag, {k: "" if v is None else v for k, v in attrs}])

    def handle_endtag(self, tag):
        if tag not in _VOID:
            while len(self._open) > 1 and self._open.pop()[0] != tag:
                pass

    def handle_data(self, data):
        if data.strip():
            self._open[-1].append(data)


def _markup() -> list:
    parser = _Spec()
    parser.feed(_ENV.get_template("panes/_p_ai.html").render())
    return parser.root


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps({"markup": _markup(), **args}))


KEYS = {"openai_api_key": "x", "anthropic_api_key": "x", "ai_provider": "openai"}
OK = {"ok": True}
REFUSED = {"fail": 200, "error": "auth_failed", "message": "The service rejected the key."}


def test_the_page_opens_with_the_admin_s_picks_and_the_month_s_spend() -> None:
    out = _run("drawn", stored={**KEYS, "ai_monthly_budget": 10})

    assert out["top"] == {
        "title": "Picked for amy this week",
        "dimmed": False,
        "picks": ["Monsoon Hotel", "Moth Season"],
        "spent": "$3.10",
        "of": "of $10",
        "bar": "31%",
        "calls": "412 calls to OpenAI",
    }
    assert (out["prov"], out["keysay"], out["gets"]) == ("OpenAI", "Saved", "What OpenAI gets")
    assert out["picksModel"] == ["gpt-6.2-sol", "medium"]
    assert out["searchModel"] == ["gpt-6.1-terra", "low"]
    assert out["note"] == ""


def test_calls_of_two_providers_name_each_dearest_first() -> None:
    usage = {"openai": {"calls": 5, "cost_usd": 0.12}, "anthropic": {"calls": 9, "cost_usd": 0.96}}

    out = _run("drawn", stored=KEYS, overview={"usage": usage})

    assert out["top"]["calls"] == "14 calls · Claude $0.96, OpenAI $0.12"


def test_every_control_that_changes_something_is_put_out_of_use_when_offline() -> None:
    out = _run("drawn", stored=KEYS)

    # only what folds or opens a sheet to read is left
    assert out["unmarked"] == ["gl-more", "pai-gets"]
    assert out["marked"] > 25


def test_another_provider_with_a_key_is_saved_after_asking_who_is_there() -> None:
    out = _run("provider", stored=KEYS)

    assert out["puts"] == [{"ai_provider": "anthropic"}]
    assert out["reauths"] == ["save these settings"]
    assert out["asked"] is None and out["prov"] == "Claude"
    assert out["menu"] == [["OpenAI", "Connected"], ["Claude", "Key saved"]]


def test_a_shut_password_dialog_keeps_the_provider_that_was_saved() -> None:
    out = _run("provider", stored=KEYS, confirms=False)

    assert out["puts"] == [] and out["prov"] == "OpenAI"


def test_a_provider_with_no_key_is_saved_with_its_key_once_that_passes() -> None:
    out = _run("provider", stored={"openai_api_key": "x"}, test=OK)

    assert out["menu"][1] == ["Claude", "Needs a key"]
    assert out["asked"]["title"] == "Claude API key"
    assert "console.anthropic.com/settings/keys" in out["asked"]["text"]
    assert [sent["anthropic_api_key"] for sent in out["tried"]] == ["sk-ant-new"]
    assert out["puts"] == [{"ai_provider": "anthropic", "anthropic_api_key": "sk-ant-new"}]
    assert out["prov"] == "Claude"


def test_a_refused_key_saves_neither_it_nor_the_provider() -> None:
    out = _run("provider", stored={"openai_api_key": "x"}, test=REFUSED)

    assert out["puts"] == [] and out["prov"] == "OpenAI"


def test_a_model_and_its_thinking_are_saved_as_they_are_picked() -> None:
    out = _run("models", stored=KEYS)

    assert out["puts"] == [
        {"openai_model": "gpt-6-luna"},
        {"ai_picks_effort": "high"},
        {"openai_search_model": "gpt-6-luna"},
    ]
    assert out["said"][0] == "Picks now uses GPT-6 Luna"
    assert out["picks"] == ["gpt-6-luna", "high"]


def test_every_number_and_choice_is_saved_as_it_is_changed() -> None:
    out = _run("numbers", stored=KEYS)

    assert out["puts"] == [
        {"ai_questions_per_day": 21},
        {"ai_picks_per_person": 15},
        {"ai_picks_per_person": 14},
        {"suggestions_enabled": False},
        {"ai_picks_every_days": 7},
        {"ai_monthly_budget": 35},
    ]
    # the reset shows only off the default
    assert out["shown"] is True and out["hidden"] is True
    assert out["top"]["title"] == "Picks are off" and out["top"]["dimmed"]
    assert out["costs"]["picks"] == "" and out["top"]["of"] == "of $35"


def test_the_estimate_follows_the_settings_and_the_people() -> None:
    one = _run("estimate", stored=KEYS)
    assert one["picks"] == "About $4.96 a month"
    assert one["search"] == "About $0.58 a month, at most $4.23"
    assert one["limit"] == "About $5.54 a month with these settings. New work pauses at the limit."

    weekly = _run("estimate", stored={**KEYS, "ai_picks_every_days": 7})
    assert weekly["picks"] == "About $0.99 a month"

    off = _run("estimate", stored={**KEYS, "ai_questions_per_day": 0, "ai_monthly_budget": 0})
    assert off["search"] == "Off" and off["limit"].endswith("0 means no limit.")

    three = _run(
        "estimate", stored=KEYS, overview={"people": 3, "picks_people": 1, "active_people": 1}
    )
    assert three["picks"].endswith(", for 1 of 3 people")


def test_removing_the_key_sends_the_clearing_mark_and_asks_for_a_new_one() -> None:
    out = _run("key", stored=KEYS)

    [question] = out["asked"]
    assert question["danger"] is True and "for everybody" in question["text"]
    assert out["puts"] == [{"openai_api_key": "__CLEAR__"}]
    assert out["said"] == ["Key removed"]
    assert out["keysay"] == "None"
    assert out["note"].startswith("AI is waiting for a key|Add an OpenAI key")


def test_a_key_stays_where_the_question_about_removing_it_is_turned_down() -> None:
    out = _run("key", stored=KEYS, yes=False)

    assert (out["puts"], out["keysay"]) == ([], "Saved")


@pytest.mark.parametrize(
    ("stored", "overview", "test", "start"),
    [
        ({}, {}, OK, "AI is waiting for a key|"),
        (KEYS, {}, REFUSED, "OpenAI refused the key|"),
        (
            {**KEYS, "ai_monthly_budget": 3},
            {},
            OK,
            "Monthly limit reached|New picks and AI search stop until 1 January.|Change limit",
        ),
        ({**KEYS, "ai_monthly_budget": 3.5}, {}, OK, "This month’s AI spending is near its limit|"),
        ({**KEYS, "ai_monthly_budget": 100}, {}, OK, ""),
    ],
)
def test_one_line_says_what_is_wrong(stored, overview, test, start) -> None:
    out = _run("note", stored=stored, overview=overview, test=test)

    assert out.startswith(start) and bool(out) == bool(start)


def test_a_number_being_typed_is_kept_when_the_page_is_read_again() -> None:
    out = _run("typing", stored={**KEYS, "ai_monthly_budget": 10})

    assert out == {"value": "3", "puts": []}


def test_stored_numbers_and_choices_off_their_defaults_are_shown_as_stored() -> None:
    stored = {
        "ai_questions_per_day": 7,
        "ai_picks_per_person": 18,
        "ai_people_per_scan": 12,
        "ai_history_titles": 60,
        "ai_refresh_every_days": 9,
        "ai_refreshes_per_day": 4,
        "ai_everyone_per_day": 250,
        "ai_answer_titles": 30,
        "ai_phrases": 0,
        "ai_monthly_budget": 35,
    }

    out = _run("drawn", stored={**KEYS, **stored, "ai_picks_every_days": 3})

    assert out["numbers"] == stored
    assert out["every"] == ["Every 3 days"]


def test_a_model_no_longer_offered_reads_as_the_default() -> None:
    stored = {**KEYS, "openai_model": "gpt-5-retired", "openai_search_model": "gpt-5-gone"}

    out = _run("drawn", stored=stored)

    assert (out["picksModel"][0], out["searchModel"][0]) == ("gpt-6.2-sol", "gpt-6.1-terra")


def test_a_search_model_saved_empty_reads_as_the_picks_one() -> None:
    stored = {**KEYS, "openai_model": "gpt-6-luna", "openai_search_model": ""}

    out = _run("drawn", stored=stored, overview={"search_follows_picks": True})

    assert out["searchModel"][0] == "gpt-6-luna"


@pytest.mark.parametrize("press", ["test", "key"])
def test_a_refused_key_stops_being_said_once_one_passes(press) -> None:
    out = _run("again", stored=KEYS, test=REFUSED, then=OK, press=press)

    assert out["before"].startswith("OpenAI refused the key|") and out["after"] == ""


def test_a_key_the_server_remembers_as_refused_is_said_before_it_is_tested_again() -> None:
    out = _run("note", stored=KEYS, overview={"refused": {"openai": True}}, test={"hang": True})

    assert out.startswith("OpenAI refused the key|")


@pytest.mark.parametrize(
    ("stored", "test", "line"),
    [
        (
            KEYS,
            {"fail": 502, "error": "unreachable", "message": "It did not answer in time."},
            "OpenAI isn’t answering|It did not answer in time.|Test",
        ),
        (
            {**KEYS, "ai_provider": "anthropic"},
            {"fail": 429, "error": "rate_limited", "message": "Too many requests."},
            "Claude is rate limiting|Too many requests.|Test",
        ),
    ],
)
def test_a_provider_down_or_limiting_is_named_with_why_and_tested_again_from_the_line(
    stored, test, line
) -> None:
    out = _run("again", stored=stored, test=test, then=OK, press="line")

    assert out == {"before": line, "after": "", "asked": 1}


def _dollars(said: str) -> list[float]:
    return [float(n) for n in re.findall(r"\$([\d.]+)", said)]


def test_the_estimate_grows_with_the_highest_numbers() -> None:
    highest = {
        "ai_picks_per_person": 40,
        "ai_people_per_scan": 50,
        "ai_history_titles": 100,
        "ai_refresh_every_days": 1,
        "ai_refreshes_per_day": 50,
        "ai_questions_per_day": 200,
        "ai_everyone_per_day": 500,
        "ai_answer_titles": 60,
        "ai_phrases": 12,
    }

    usual = _run("estimate", stored=KEYS)
    most = _run("estimate", stored={**KEYS, **highest})

    assert _dollars(most["picks"])[0] > _dollars(usual["picks"])[0]
    assert all(
        high > low
        for high, low in zip(_dollars(most["search"]), _dollars(usual["search"]), strict=True)
    )


def test_search_is_priced_for_the_active_people_and_at_most_for_everyone() -> None:
    one, everyone = (
        _dollars(
            _run("estimate", stored=KEYS, overview={"people": 3, "active_people": n})["search"]
        )
        for n in (1, 3)
    )

    assert one[0] < everyone[0] and one[1] == everyone[1]


BOTH = {"openai_api_key": "x", "anthropic_api_key": "x", "ai_provider": "openai"}


def test_the_key_not_in_use_can_be_tested_where_one_is_saved() -> None:
    out = _run("other", stored=BOTH, press="test-other")
    assert out["items"] == ["Replace", "Remove", "Test the Claude key", "Remove the Claude key"]
    assert out["tested"] == ["/api/settings/test/anthropic"]
    assert out["said"] == ["The Claude key works."]
    assert out["prov"] == "OpenAI" and out["puts"] == []

    refused = _run("other", stored=BOTH, press="test-other", fails=True)
    assert refused["errors"] == ["Claude refused its key."]


def test_the_key_not_in_use_is_removed_after_the_same_question() -> None:
    out = _run("other", stored=BOTH, press="no-other")
    [question] = out["asked"]
    assert question["title"] == "Remove the Claude API key?"
    # The one in use stays, so nothing is said to stop.
    assert "stop" not in question["text"]
    assert out["puts"] == [{"anthropic_api_key": "__CLEAR__"}]
    assert _run("other", stored=BOTH, press="no-other", yes=False)["puts"] == []


def test_without_another_key_the_menu_holds_only_the_key_in_use() -> None:
    assert _run("other")["items"] == ["Replace", "Remove"]


def test_with_no_key_in_use_the_other_one_is_still_within_reach() -> None:
    out = _run("other", stored={"anthropic_api_key": "x", "ai_provider": "openai"})
    assert out["items"] == ["Add key", "Test the Claude key", "Remove the Claude key"]
    assert out["chevron"] is True
