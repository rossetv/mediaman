"""Tests for what the OpenAI client sends and logs for the jobs of the AI door."""

from __future__ import annotations

import json
import logging

import pytest

from mediaman.db import init_db
from mediaman.services.openai import client as client_mod
from mediaman.services.openai.client import ask_openai
from tests.helpers.factories import insert_settings


class _Reply:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def _reply(items, usage=None):
    text = json.dumps({"items": items})
    output = [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
    return {"output": output, "usage": usage or {}}


@pytest.fixture
def conn(db_path):
    conn = init_db(str(db_path))
    insert_settings(conn, openai_api_key="sk-test")
    return conn


@pytest.fixture
def posted(monkeypatch):
    """The bodies posted, and the replies queued for them (an empty answer when none is)."""
    bodies: list[dict] = []
    replies: list[dict] = []

    def post(path, **kwargs):
        bodies.append(kwargs["json"])
        return _Reply(replies.pop(0) if replies else _reply([]))

    monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", post)
    return bodies, replies


def test_instructions_lead_and_each_job_keeps_its_own_cache(conn, posted):
    sent, _ = posted
    ask_openai("library", conn, kind="picks", instructions="rules")
    ask_openai("question", conn, kind="answer", instructions="rules")

    assert sent[0]["instructions"] == "rules"
    assert sent[0]["input"] == "library"
    assert [b["prompt_cache_key"] for b in sent] == ["mediaman-picks", "mediaman-answer"]


def test_a_schema_holds_the_answer_to_it(conn, posted):
    sent, _ = posted
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    ask_openai("p", conn, kind="phrases", schema=schema)
    assert sent[0]["text"]["format"] == {
        "type": "json_schema",
        "name": "phrases",
        "schema": schema,
        "strict": True,
    }


@pytest.mark.parametrize(
    ("model", "given", "sent_effort"),
    [("gpt-6.2-sol", "none", "low"), ("gpt-6-luna", "none", "none"), ("gpt-6.2-sol", "max", "max")],
)
def test_the_effort_is_sent_as_the_nearest_level_the_model_takes(
    conn, posted, model, given, sent_effort
):
    sent, _ = posted
    insert_settings(conn, openai_model=model)
    ask_openai("p", conn, kind="picks", effort=given)
    assert sent[0]["reasoning"] == {"effort": sent_effort}


def test_research_goes_to_the_main_model(conn, posted):
    sent, _ = posted
    insert_settings(conn, openai_model="gpt-6.3-astra", openai_search_model="gpt-6-luna")
    ask_openai("p", conn, kind="research")
    ask_openai("p", conn, kind="answer")
    assert [b["model"] for b in sent] == ["gpt-6.3-astra", "gpt-6-luna"]


def test_web_search_is_told_after_the_given_instructions(conn, posted):
    sent, _ = posted
    insert_settings(conn, openai_web_search_enabled="true")
    ask_openai("p", conn, True, kind="research", instructions="rules")
    assert sent[0]["instructions"].startswith("rules")
    assert "web search" in sent[0]["instructions"]
    assert sent[0]["tools"] == [{"type": "web_search_preview"}]


def test_each_call_logs_its_usage_with_cached_tokens_apart(conn, posted, caplog):
    _, replies = posted
    replies.append(
        _reply(
            [],
            {
                "input_tokens": 3_000_000,
                "input_tokens_details": {"cached_tokens": 2_000_000},
                "output_tokens": 100_000,
            },
        )
    )
    with caplog.at_level(logging.INFO):
        ask_openai("SECRET PROMPT", conn, kind="picks")

    line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
    # gpt-6.2-sol: 1M fresh x $2 + 2M cached x $0.10 + 0.1M out x $10.
    for part in (
        "provider=openai",
        "model=gpt-6.2-sol",
        "input=1000000",
        "cache_read=2000000",
        "output=100000",
        "cache_write=0",
        "cost_usd=3.200000",
    ):
        assert part in line
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "sk-test" not in logged
    assert "SECRET" not in logged


def test_each_call_logs_one_line_that_holds_its_reasoning_tokens(conn, posted, caplog):
    _, replies = posted
    replies.append(
        _reply(
            [],
            {
                "input_tokens": 10,
                "output_tokens": 500,
                "output_tokens_details": {"reasoning_tokens": 400},
            },
        )
    )
    with caplog.at_level(logging.INFO):
        ask_openai("p", conn, kind="picks")

    lines = [r.getMessage() for r in caplog.records if "model=gpt-6.2-sol" in r.getMessage()]
    assert len(lines) == 1
    assert "reasoning=400" in lines[0]


def test_each_web_search_the_answer_made_is_logged_and_priced(conn, posted, caplog):
    _, replies = posted
    insert_settings(conn, openai_web_search_enabled="true")
    reply = _reply([])
    reply["output"] = [
        {"type": "web_search_call", "status": "completed"},
        {"type": "web_search_call", "status": "completed"},
        *reply["output"],
    ]
    replies.append(reply)
    with caplog.at_level(logging.INFO):
        ask_openai("p", conn, True, kind="research")

    line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
    assert "web_searches=2" in line
    assert "cost_usd=0.020000" in line
