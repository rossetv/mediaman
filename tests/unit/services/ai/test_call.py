"""Tests for the one door to the AI, with both providers' adapters faked."""

from __future__ import annotations

from time import monotonic

import pytest

from mediaman.db import init_db
from mediaman.services.ai import call, claude
from mediaman.services.ai.models import catalogue
from mediaman.services.openai import client as openai_client
from tests.helpers.factories import insert_settings


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def adapters(monkeypatch):
    """What each provider's adapter was asked, by provider."""
    asked: dict[str, list[dict]] = {"openai": [], "anthropic": []}

    def openai(prompt, conn, use_web_search, **kwargs):
        asked["openai"].append({"prompt": prompt, "web_search": use_web_search, **kwargs})
        return [{"from": "openai"}]

    def anthropic(job, instructions, prompt, conn, **kwargs):
        asked["anthropic"].append(
            {"job": job, "instructions": instructions, "prompt": prompt, **kwargs}
        )
        return [{"from": "anthropic"}]

    monkeypatch.setattr(call, "ask_openai", openai)
    monkeypatch.setattr(call, "ask_claude", anthropic)
    return asked


def test_openai_answers_when_no_provider_is_chosen(conn, adapters):
    assert call.ask("picks", "rules", "library", conn) == [{"from": "openai"}]
    sent = adapters["openai"][0]
    assert (sent["prompt"], sent["instructions"], sent["kind"]) == ("library", "rules", "picks")


def test_anthropic_answers_when_it_is_chosen(conn, adapters):
    insert_settings(conn, ai_provider="anthropic")
    schema = {"type": "object"}

    assert call.ask("answer", "rules", "question", conn, schema=schema) == [{"from": "anthropic"}]

    sent = adapters["anthropic"][0]
    assert (sent["job"], sent["instructions"], sent["prompt"]) == ("answer", "rules", "question")
    assert sent["schema"] is schema
    assert adapters["openai"] == []


def test_a_provider_not_offered_falls_back_to_openai(conn, adapters):
    insert_settings(conn, ai_provider="gemini")
    assert call.ask("picks", "i", "p", conn) == [{"from": "openai"}]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_web_search_is_used_only_when_the_setting_allows_it(conn, adapters, provider):
    insert_settings(conn, ai_provider=provider)
    call.ask("research", "i", "p", conn, web_search=True)
    insert_settings(conn, openai_web_search_enabled="true")
    call.ask("research", "i", "p", conn, web_search=True)
    call.ask("picks", "i", "p", conn, web_search=False)

    assert [a["web_search"] for a in adapters[provider]] == [False, True, False]


@pytest.mark.parametrize(
    ("provider", "picks", "search"),
    [
        ("openai", "ai_picks_effort", "ai_search_effort"),
        ("anthropic", "anthropic_picks_effort", "anthropic_search_effort"),
    ],
)
def test_each_job_sends_the_effort_of_its_providers_setting(
    conn, adapters, provider, picks, search
):
    insert_settings(conn, ai_provider=provider)
    jobs = ("picks", "research", "answer", "phrases")
    for job in jobs:
        call.ask(job, "i", "p", conn)
    insert_settings(conn, **{picks: "high", search: "max"})
    for job in jobs:
        call.ask(job, "i", "p", conn)

    efforts = [a["effort"] for a in adapters[provider]]
    assert efforts == ["medium", "medium", "low", "low", "high", "high", "max", "max"]


def test_a_switch_of_provider_does_not_carry_one_providers_effort_to_the_other(conn, adapters):
    insert_settings(conn, ai_picks_effort="high", anthropic_picks_effort="low")
    call.ask("picks", "i", "p", conn)
    insert_settings(conn, ai_provider="anthropic")
    call.ask("picks", "i", "p", conn)
    assert (adapters["openai"][0]["effort"], adapters["anthropic"][0]["effort"]) == ("high", "low")


def test_an_effort_not_known_is_the_jobs_default(conn, adapters):
    insert_settings(conn, ai_picks_effort="extreme")
    call.ask("picks", "i", "p", conn)
    assert adapters["openai"][0]["effort"] == "medium"


@pytest.fixture
def no_refusals(monkeypatch):
    for module in (claude, openai_client):
        monkeypatch.setattr(module, "_refused_key", None)
        monkeypatch.setattr(module, "_refused_at", 0.0)


def _refuse(monkeypatch, module, api_key):
    monkeypatch.setattr(module, "_refused_key", module._digest(api_key))
    monkeypatch.setattr(module, "_refused_at", monotonic())


@pytest.mark.usefixtures("no_refusals")
class TestKeyState:
    def test_the_chosen_providers_key_alone_counts(self, conn):
        insert_settings(conn, openai_api_key="sk-openai")
        assert call.key_state(conn) == "ok"
        insert_settings(conn, ai_provider="anthropic")
        assert call.key_state(conn) == "no_key"
        insert_settings(conn, anthropic_api_key="sk-ant")
        assert call.key_state(conn) == "ok"

    def test_a_refusal_counts_only_for_the_provider_that_refused(self, conn, monkeypatch):
        insert_settings(conn, openai_api_key="sk-openai", anthropic_api_key="sk-ant")
        _refuse(monkeypatch, claude, "sk-ant")
        assert call.key_state(conn) == "ok"
        insert_settings(conn, ai_provider="anthropic")
        assert call.key_state(conn) == "refused"

    def test_a_new_anthropic_key_is_not_held_by_the_old_ones_refusal(self, conn, monkeypatch):
        insert_settings(conn, ai_provider="anthropic", anthropic_api_key="sk-ant")
        _refuse(monkeypatch, claude, "sk-ant")
        conn.execute("UPDATE settings SET value = 'sk-ant-new' WHERE key = 'anthropic_api_key'")
        assert call.key_state(conn) == "ok"


def test_the_provider_is_named_as_people_know_it(conn):
    assert call.provider_name(conn) == "OpenAI"
    insert_settings(conn, ai_provider="anthropic")
    assert call.provider_name(conn) == "Claude"


@pytest.mark.parametrize(("ui_job", "job"), [("picks", "picks"), ("search", "answer")])
def test_the_settings_list_recommends_what_a_call_takes_when_nothing_is_saved(ui_job, job):
    listed = catalogue()
    assert listed["anthropic"]["defaults"][ui_job] == {
        "model": claude.get_model(None, job),
        "effort": call.get_effort(None, job, "anthropic"),
    }
    assert listed["openai"]["defaults"][ui_job]["model"] == (
        openai_client.get_openai_model(None)
        if ui_job == "picks"
        else openai_client.get_search_model(None)
    )
    for provider in ("openai", "anthropic"):
        recommended = [
            m["id"] for m in listed[provider]["models"] if ui_job in m["recommended_for"]
        ]
        assert recommended == [listed[provider]["defaults"][ui_job]["model"]]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_call_with_too_little_of_its_time_left_is_not_sent(conn, adapters, provider):
    insert_settings(conn, ai_provider=provider)
    with pytest.raises(call.AIUnavailable):
        call.ask("picks", "rules", "library", conn, time_left=lambda: 20.0)
    assert adapters == {"openai": [], "anthropic": []}


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_call_may_take_no_longer_than_the_time_left(conn, adapters, provider):
    insert_settings(conn, ai_provider=provider)
    call.ask("picks", "rules", "library", conn, time_left=lambda: 100.0)
    assert adapters[provider][0]["seconds"] == 100.0
