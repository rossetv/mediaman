"""AI in Settings: what the server renders, and settings/ai.js run over it under node."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.node_batch import run_harness
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "settings_ai_harness.js"
_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
_VOID = {"input", "br", "img", "use", "path", "meta", "link", "hr"}


def _card(settings: dict, **context) -> str:
    return _ENV.get_template("settings/_sec_ai.html").render(
        settings=settings, timezones=[], **context
    )


class _Spec(HTMLParser):
    """The section's markup as [tag, attrs, ...children] arrays, for the fake DOM."""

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
    parser.feed(_card(settings, ai_people=1, ai_picks_people=1, ai_active_people=1))
    return run_harness(HARNESS, scenario, input=json.dumps(parser.root))


OPENAI_IN_USE = {"openai_api_key": "****", "ai_provider": "openai"}


def test_choosing_a_provider_with_no_key_keeps_the_one_saved_until_a_key_is_typed() -> None:
    out = _run("switching", OPENAI_IN_USE)
    assert out["first"]["provider"] == "openai"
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


def test_the_picks_row_names_no_cost_of_picks_while_recommendations_are_off() -> None:
    out = _run("switched", OPENAI_IN_USE)
    assert out["off"] == ["GPT-6.2 Sol · Medium thinking", ""]
    assert out["on"][1] == "about $4.96 a month"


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


def test_ai_offers_no_shared_picks_and_no_web_search() -> None:
    html = _card({})
    for gone in (
        "btn-refresh-picks",
        "Shared picks",
        "openai_web_search_enabled",
        "new and popular",
    ):
        assert gone not in html


def test_the_ai_switch_and_its_numbers_speak_only_of_each_persons_own_picks() -> None:
    html = _card({}, ai_people=2, ai_picks_people=2)
    picks = html[html.index(">Picks</h3>") : html.index(">Search</h3>")]
    for gone in ("for everyone", "New and popular", "new and popular", "both kinds"):
        assert gone not in picks
    assert "each person their own picks" in picks


def test_with_no_key_the_card_asks_for_one_and_names_no_provider_in_use() -> None:
    out = _run("none", {})
    assert out["provider"] == "openai"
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
    assert _usage(_card({}, ai_usage=one)) == "· 14 calls"
    assert "about $0.40 this month" in _card({}, ai_usage=one)
    assert _usage(_card({}, ai_usage=both)) == "· 14 calls (Claude $0.96, OpenAI $0.12)"
    other = _card({"ai_provider": "anthropic"}, ai_usage=one)
    assert _usage(other) == "· 14 calls, all on OpenAI"
    assert _usage(_card({})) == ""


def test_with_a_cap_the_month_s_spend_is_said_once_by_the_budget_line() -> None:
    cap = {"ai_monthly_budget": 200}
    one = {"openai": {"calls": 14, "cost_usd": 12.3}}
    html = _card(cap, ai_usage=one, ai_spent=12.3)
    assert _usage(html) == "· 14 calls"
    assert "about $12" not in html
    assert "$12 of $200 this month" in html
    both = {"openai": {"calls": 5, "cost_usd": 0.12}, "anthropic": {"calls": 9, "cost_usd": 0.96}}
    assert "$1.08" not in _usage(_card(cap, ai_usage=both, ai_spent=1.08))


def _budget(html: str) -> str:
    line = re.search(
        r'<div class="ai-spent (ai2-budget[^"]*)" id="ai2-budget">(.*?)</p>', html, re.S
    )
    if not line:
        return ""
    return line.group(1) + "|" + re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", line.group(2))).strip()


def test_the_month_s_spend_shows_against_the_budget_and_warns_from_80_percent() -> None:
    cap = {"ai_monthly_budget": 200}
    assert _budget(_card(cap, ai_spent=12.3, ai_budget_warns=False)) == (
        "ai2-budget|$12 of $200 this month"
    )
    near = _budget(_card(cap, ai_spent=170, ai_budget_warns=True, ai_resumes="1 January"))
    assert near == "ai2-budget is-near|$170 of $200 this month"
    over = _budget(_card(cap, ai_spent=210, ai_budget_warns=True, ai_resumes="1 January"))
    assert over == "ai2-budget is-over|$210 of $200 this month"


def test_no_budget_shows_no_bar() -> None:
    assert _budget(_card({"ai_monthly_budget": 0}, ai_spent=900)) == ""


def test_a_saved_monthly_limit_redraws_the_month_s_spend_its_bar_and_the_lead() -> None:
    parser = _Spec()
    parser.feed(_card({**OPENAI_IN_USE, "ai_monthly_budget": 100}, ai_spent=12.3))
    out = run_harness(HARNESS, "limit", input=json.dumps(parser.root))
    assert out["under"] == {
        "line": "$12 of $10 this month",
        "hidden": False,
        "classes": "ai-spent ai2-budget is-over",
        "bar": ["100", "100%"],
        "lead": "Monthly limit reached",
    }
    assert out["above"]["line"] == "$12 of $200 this month"
    assert (out["above"]["classes"], out["above"]["lead"]) == ("ai-spent ai2-budget", "Working")
    assert out["above"]["bar"][0] == "6"
    # No limit and no calls listed: nothing to say.
    assert out["none"]["hidden"] is True and out["none"]["bar"] is None


def _now(html: str) -> tuple[str, str]:
    """The first card's lead words and title."""
    lead = re.search(r'data-now="lead">(.*?)</span>', html).group(1)
    return lead, re.search(r'data-now="title">(.*?)</h3>', html).group(1)


def test_the_first_card_is_served_saying_who_answers_and_how_it_stands() -> None:
    near = {"ai_budget_warns": True, "ai_spent": 9, "ai_resumes": "1 January"}
    capped = {"ai_monthly_budget": 10, "ai_provider": "anthropic"}
    assert _now(_card({}, ai_key_state="no_key")) == ("Not set up", "AI is waiting for a key")
    assert _now(_card(capped, ai_key_state="refused", ai_provider_name="Claude"))[0] == (
        "Key refused"
    )
    assert _now(_card(capped, ai_provider_name="Claude", **near)) == (
        "Near its monthly limit",
        "Claude makes the picks and answers in search",
    )
    assert _now(_card(capped, **{**near, "ai_spent": 12})) == (
        "Monthly limit reached",
        "New AI work is paused",
    )
    off = _card({"suggestions_enabled": "false"}, ai_key_state="ok")
    assert _now(off) == ("Checking…", "OpenAI answers in search")


def test_the_provider_comes_first_only_with_no_key_or_one_refused() -> None:
    def first(state: str) -> bool:
        html = _card({}, ai_key_state=state)
        return html.index('id="intg-ai"') < html.index('id="aio"')

    assert [first(s) for s in ("no_key", "refused", "ok")] == [True, True, False]


def test_every_ai_setting_is_there_once_holding_its_stored_value() -> None:
    stored = {
        "suggestions_enabled": "false",
        "ai_picks_every_days": "3",
        "ai_picks_per_person": "18",
        "ai_people_per_scan": "12",
        "ai_history_titles": "60",
        "ai_refresh_every_days": "9",
        "ai_refreshes_per_day": "4",
        "ai_questions_per_day": "7",
        "ai_everyone_per_day": "250",
        "ai_answer_titles": "30",
        "ai_phrases": "0",
        "ai_monthly_budget": 35,
        "ai_provider": "anthropic",
        "openai_model": "gpt-6.2-sol",
        "openai_search_model": "gpt-6.2-sol",
        "anthropic_model": "claude-opus-5-5",
        "anthropic_search_model": "claude-opus-5-5",
        "ai_picks_effort": "high",
        "ai_search_effort": "high",
        "anthropic_picks_effort": "high",
        "anthropic_search_effort": "high",
    }
    html = _card(stored)
    for key, value in stored.items():
        tags = re.findall(rf'<input [^>]*id="{key}"[^>]*>', html)
        assert len(tags) == 1, key
        assert f'value="{value}"' in tags[0], key


def test_the_first_card_follows_the_check_of_the_key() -> None:
    out = _run("now", OPENAI_IN_USE)
    assert out["waiting"] == ["Checking…", "OpenAI makes the picks and answers in search"]
    assert out["ok"][0] == "Working"
    assert out["down"] == ["Not answering", "OpenAI can’t answer"]
    assert out["refused"] == ["Key refused", "OpenAI can’t answer"]
    assert "OpenAI refused the key" in out["why"] and out["to"] == "#intg-ai"


def test_with_picks_and_search_off_a_passing_key_is_connected_and_not_working() -> None:
    lead, say = _run("off", OPENAI_IN_USE)
    assert lead == "Connected"
    assert "both off" in say


def test_a_provider_link_pressed_inside_ai_does_not_jump_there_on_a_later_visit() -> None:
    assert _run("provider", OPENAI_IN_USE)["again"] == 0


def test_a_link_of_the_first_card_steps_to_the_field_it_names() -> None:
    assert _run("linked", OPENAI_IN_USE) == {"spending": "ai_monthly_budget", "prevented": True}


def test_the_provider_s_old_address_and_links_to_it_focus_the_provider_chosen() -> None:
    out = _run("provider", OPENAI_IN_USE)
    assert out["plain"][1] == 0
    assert out["oldAddress"] == ["openai", 1]
    assert out["link"] == ["openai", 1]
