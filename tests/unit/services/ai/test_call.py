"""Tests for the one door to the AI, with both providers' adapters faked."""

from __future__ import annotations

import pytest

from mediaman.db import init_db
from mediaman.services.ai import call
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


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_each_job_sends_the_effort_of_its_setting(conn, adapters, provider):
    insert_settings(conn, ai_provider=provider)
    jobs = ("picks", "research", "answer", "phrases")
    for job in jobs:
        call.ask(job, "i", "p", conn)
    insert_settings(conn, ai_picks_effort="high", ai_search_effort="none")
    for job in jobs:
        call.ask(job, "i", "p", conn)

    efforts = [a["effort"] for a in adapters[provider]]
    assert efforts == ["medium", "medium", "low", "low", "high", "high", "none", "none"]


def test_an_effort_not_known_is_the_jobs_default(conn, adapters):
    insert_settings(conn, ai_picks_effort="extreme")
    call.ask("picks", "i", "p", conn)
    assert adapters["openai"][0]["effort"] == "medium"
