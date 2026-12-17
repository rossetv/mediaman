"""The AI card in Settings: what the server renders, and settings/ai.js run over it under node."""

from __future__ import annotations

import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _TEMPLATE_DIR
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "settings_ai_harness.js"
_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
_VOID = {"input", "br", "img", "use", "path", "meta", "link", "hr"}


def _card(settings: dict, **context) -> str:
    html = _ENV.get_template("settings/_sec_integrations.html").render(settings=settings, **context)
    start = html.index('<div class="intg-card is-collapsed" id="intg-ai">')
    return html[start : html.index('id="intg-tmdb"', start)]


class _Spec(HTMLParser):
    """The AI card's markup as [tag, attrs, ...children] arrays, for the fake DOM."""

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
        if tag in _VOID:
            return
        while len(self._open) > 1 and self._open.pop()[0] != tag:
            pass

    def handle_data(self, data):
        if data.strip():
            self._open[-1].append(data)


def _run(scenario: str, settings: dict) -> dict:
    parser = _Spec()
    parser.feed(_card(settings))
    result = subprocess.run(
        ["node", str(HARNESS), scenario],
        input=json.dumps(parser.root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


OPENAI_IN_USE = {"openai_api_key": "****", "ai_provider": "openai"}


def test_choosing_a_provider_with_no_key_keeps_the_one_saved_until_a_key_is_typed() -> None:
    out = _run("switching", OPENAI_IN_USE)
    assert out["first"]["provider"] == "openai" and out["first"]["chip"] == "OpenAI"
    chosen = out["chosen"]
    assert chosen["provider"] == "openai" and chosen["dirty"] == 0
    assert chosen["anthropic"]["shown"] and not chosen["openai"]["shown"]
    assert chosen["anthropic"]["note"].startswith(
        "Paste a key to switch to Claude. OpenAI keeps answering until it is saved."
    )
    assert (chosen["anthropic"]["button"], chosen["anthropic"]["off"]) == ("Save key", True)
    typed = out["typed"]
    assert typed["provider"] == "anthropic" and typed["dirty"] == 1
    assert (typed["anthropic"]["button"], typed["anthropic"]["off"]) == ("Save key", False)
    assert typed["anthropic"]["note"].startswith("Save the key to switch to Claude.")
    # An emptied field is no key: OpenAI stays the one sent.
    assert out["emptied"]["provider"] == "openai"
    assert out["back"]["provider"] == "openai" and out["back"]["openai"]["shown"]


def test_each_job_s_row_names_its_model_effort_and_a_month_s_estimate() -> None:
    out = _run("switching", OPENAI_IN_USE)
    assert out["first"]["rows"] == {
        "picks": ["GPT-6.2 Sol · Medium thinking", "about $4.96 a month"],
        "search": ["GPT-6.1 Terra · Low thinking", "about $0.58 a month, at most $4.23"],
    }
    # The rows follow the provider chosen, with its own defaults.
    assert out["chosen"]["rows"]["picks"][0] == "Claude Sonnet 5.5 · Medium thinking"
    assert out["chosen"]["rows"]["search"][0] == "Claude Haiku 5.5 · Low thinking"


def test_the_estimate_follows_the_ai_options_and_the_people() -> None:
    out = _run("estimate", OPENAI_IN_USE)
    # One person with new picks each day, as the page holds none of them.
    assert out["before"]["picks"][1] == "about $4.96 a month"
    # Three people with new picks each day, 20 kept of 40 asked, 100 titles
    # of history, and each asking for new picks every other week; search off.
    assert out["more"] == {
        "picks": ["GPT-6.2 Sol · Medium thinking", "about $18 a month"],
        "search": ["GPT-6.1 Terra · Low thinking", "off"],
    }
    # With no refreshes a day, only the picks made on their own.
    assert out["noAsking"] == "about $17 a month"
    # New picks once a week cost about a seventh of daily ones.
    assert out["weekly"] == "about $2.36 a month"
    # 75 questions a person a month, 30 titles each, and no phrases; at most, every question
    # three people may ask a day.
    assert out["search"] == "about $1.93 a month, at most $15"
    assert round(out["estimate"]["searchMost"], 2) == 15.42


def test_at_the_most_of_each_number_the_estimate_grows_with_what_is_asked() -> None:
    out = _run("most", OPENAI_IN_USE)
    before, picks, most = out["before"], out["picks"], out["most"]
    # Forty kept is sixty picks asked for, where twenty kept is forty: each run writes more.
    assert picks["picks"] > before["picks"] * 1.1
    assert picks["search"] == before["search"]
    # Twice the people a day and more refreshes; twice the titles in an answer, more phrases.
    assert most["picks"] > picks["picks"] and most["picksMost"] > picks["picksMost"]
    assert most["search"] > before["search"] * 1.5
    assert most["searchMost"] > before["searchMost"] * 1.5


def test_picks_are_priced_for_those_they_are_made_for_and_search_for_everyone() -> None:
    out = _run("people", OPENAI_IN_USE)
    all_, one = out["all"], out["one"]
    assert one["picks"] < all_["picks"] * 0.6 and one["picksMost"] < all_["picksMost"]
    assert (one["search"], one["searchMost"]) == (all_["search"], all_["searchMost"])


def test_search_as_usual_is_priced_for_the_active_people_and_at_most_for_everyone() -> None:
    out = _run("active", OPENAI_IN_USE)
    all_, one, none = out["all"], out["one"], out["none"]
    assert round(one["search"] * 3, 6) == round(all_["search"], 6)
    assert one["searchMost"] == all_["searchMost"] == none["searchMost"]
    # No one active runs no searches, but search is still on, with its most.
    assert none["search"] == 0
    assert out["row"].startswith("under 1¢ a month, at most $")


def test_the_card_offers_no_shared_picks_and_no_web_search() -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_integrations.html").render(settings={})
    ai = html.split('id="intg-ai"')[1].split('id="intg-tmdb"')[0]
    assert 'id="intg-ai' in html and "ai2-more" in ai
    for gone in (
        "btn-refresh-picks",
        "Shared picks",
        "openai_web_search_enabled",
        "new and popular",
    ):
        assert gone not in ai


def test_the_ai_switch_and_its_numbers_speak_only_of_each_persons_own_picks() -> None:
    general = _ENV.get_template("settings/_sec_general.html").render(
        settings={}, timezones=[], ai_people=2, ai_picks_people=2
    )
    for gone in ("for everyone", "New and popular", "new and popular", "both kinds"):
        assert gone not in general
    assert "each person their own picks" in general


def test_with_no_key_the_card_asks_for_one_and_names_no_provider_in_use() -> None:
    out = _run("none", {})
    assert out["provider"] == "openai" and out["chip"] == ""
    assert out["openai"]["note"].startswith("Paste a key to turn the AI on.")
    assert (out["openai"]["button"], out["openai"]["off"]) == ("Save key", True)


def test_a_failed_check_says_why_under_the_key_until_one_passes() -> None:
    out = _run("checked", OPENAI_IN_USE)
    assert out["failed"]["note"] == "OpenAI did not answer in time."
    assert out["failed"]["state"] == "OpenAI: Not answering"
    assert out["passed"].startswith("Saved. Replace it with a new key")


def test_a_saved_key_is_tested_and_one_typed_over_it_is_saved_by_its_button() -> None:
    out = _run("keyButton", OPENAI_IN_USE)
    assert (out["typed"]["button"], out["typed"]["off"]) == ("Save key", False)
    assert (out["saving"]["button"], out["saving"]["off"]) == ("Saving…", True)
    assert out["saves"] == [False]


def test_a_removed_key_is_removed_by_its_button_and_the_note_says_so_on_save() -> None:
    out = _run("removing", OPENAI_IN_USE)
    assert (out["removing"]["button"], out["removing"]["off"]) == ("Remove key", False)
    assert "removed when you save" in out["removing"]["note"]
    assert out["removing"]["noteRole"] == "status"
    assert out["undone"]["button"] == "Test"
    assert out["saves"] == [False]


def test_a_model_no_longer_offered_reads_as_the_default_and_an_empty_search_as_picks() -> None:
    html = _card(
        {
            "openai_model": "gpt-5-retired",
            "anthropic_model": "claude-opus-5-5",
            "openai_search_model": "",
        }
    )
    value = dict(re.findall(r'<input type="hidden" id="(\w+)"[^>]*value="([^"]*)"', html))
    assert value["openai_model"] == "gpt-6.2-sol"
    assert value["openai_search_model"] == "gpt-6.2-sol"
    assert value["anthropic_model"] == "claude-opus-5-5"
    assert value["anthropic_search_model"] == "claude-haiku-5-5"


def _usage(html: str) -> str:
    line = re.search(r'<p class="ai2-usage" id="ai2-usage">(.*?)</p>', html, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", line.group(1))).strip() if line else ""


def test_the_month_s_use_is_one_line_naming_each_provider_dearest_first() -> None:
    one = {"openai": {"calls": 14, "cost_usd": 0.4}}
    both = {"openai": {"calls": 5, "cost_usd": 0.12}, "anthropic": {"calls": 9, "cost_usd": 0.96}}
    assert _usage(_card({}, ai_usage=one)) == "This month · 14 calls · about $0.40, all on OpenAI"
    assert _usage(_card({}, ai_usage=both)) == (
        "This month · 14 calls · about $1.08 (Claude $0.96, OpenAI $0.12)"
    )
    assert _usage(_card({})) == ""


def test_with_a_cap_the_month_s_spend_is_said_once_by_the_budget_line() -> None:
    cap = {"ai_monthly_budget": 200}
    one = {"openai": {"calls": 14, "cost_usd": 12.3}}
    html = _card(cap, ai_usage=one, ai_spent=12.3)
    assert _usage(html) == "This month · 14 calls, all on OpenAI"
    assert "$12 of $200 this month" in html
    both = {"openai": {"calls": 5, "cost_usd": 0.12}, "anthropic": {"calls": 9, "cost_usd": 0.96}}
    assert "$1.08" not in _usage(_card(cap, ai_usage=both, ai_spent=1.08))


def _budget(html: str) -> str:
    line = re.search(r'<div class="(ai2-budget[^"]*)" id="ai2-budget">(.*?)</p>', html, re.S)
    if not line:
        return ""
    return line.group(1) + "|" + re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", line.group(2))).strip()


def test_the_month_s_spend_shows_against_the_budget_and_warns_from_80_percent() -> None:
    cap = {"ai_monthly_budget": 200}
    assert _budget(_card(cap, ai_spent=12.3, ai_budget_warns=False)) == (
        "ai2-budget|$12 of $200 this month"
    )
    near = _budget(_card(cap, ai_spent=170, ai_budget_warns=True, ai_resumes="1 January"))
    assert near.startswith("ai2-budget is-near|$170 of $200 this month. Close to the limit")
    over = _budget(_card(cap, ai_spent=210, ai_budget_warns=True, ai_resumes="1 January"))
    assert over.startswith("ai2-budget is-over|$210 of $200 this month.")
    assert over.endswith("New AI work is paused until 1 January.")


def test_no_budget_shows_no_bar() -> None:
    assert _budget(_card({"ai_monthly_budget": 0}, ai_spent=900)) == ""
