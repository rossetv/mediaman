"""Tests for the Anthropic adapter, with the SDK client faked."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest

from mediaman.db import init_db
from mediaman.services.ai import claude
from mediaman.services.openai.client import OpenAIUnavailable
from tests.helpers.factories import insert_settings

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object"}}},
    "required": ["items"],
    "additionalProperties": False,
}


def _text(text):
    return SimpleNamespace(type="text", text=text)


def _message(*blocks, stop="end_turn", model="claude-sonnet-5-5", **usage):
    used = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        **usage,
    }
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop,
        stop_details=None,
        model=model,
        usage=SimpleNamespace(**used),
    )


def _answer(items, **kwargs):
    return _message(_text(json.dumps({"items": items})), **kwargs)


def _status_error(cls, status):
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://api.test/v1"))
    return cls("failed", response=response, body=None)


@pytest.fixture
def conn(db_path):
    conn = init_db(str(db_path))
    insert_settings(conn, anthropic_api_key="sk-ant-test")
    return conn


@pytest.fixture
def sdk(monkeypatch):
    """The faked SDK client; each test sets what its calls return."""
    client = MagicMock()
    monkeypatch.setattr(claude, "_client_for", lambda api_key: client)
    monkeypatch.setattr(claude, "_refused_key", None)
    return client


def _stream_of(message, events=()):
    """A faked stream, as the SDK's stream manager gives it, of *events* then *message*."""
    manager = MagicMock()
    stream = manager.__enter__.return_value
    stream.__iter__.return_value = iter(list(events))
    stream.get_final_message.return_value = message
    stream.current_message_snapshot = message
    return manager


def _reply(sdk, *outcomes):
    """Each request streams the next of *outcomes*: a message, or an error it raises. One
    message is the answer of every request."""
    if len(outcomes) == 1 and not isinstance(outcomes[0], Exception):
        sdk.beta.messages.stream.side_effect = lambda **params: _stream_of(outcomes[0])
        return
    sdk.beta.messages.stream.side_effect = [
        o if isinstance(o, Exception) else _stream_of(o) for o in outcomes
    ]


def _sent(sdk):
    return sdk.beta.messages.stream.call_args.kwargs


class TestRequest:
    def test_the_stable_part_is_cached_first_and_the_changing_part_comes_after(self, conn, sdk):
        _reply(sdk, _answer([]))

        claude.ask_claude("picks", "STABLE RULES", "TODAY'S LIBRARY", conn, schema=SCHEMA)

        sent = _sent(sdk)
        assert sent["system"] == [
            {"type": "text", "text": "STABLE RULES", "cache_control": {"type": "ephemeral"}}
        ]
        assert sent["messages"] == [{"role": "user", "content": "TODAY'S LIBRARY"}]
        assert sent["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}

    def test_the_thinking_streams_as_it_goes_so_a_stop_is_heard_while_the_model_thinks(
        self, conn, sdk
    ):
        # Thinking left out of the stream sends no event until the answer starts, and
        # on_event, which ends the call on a stop, is only called at an event.
        _reply(sdk, _answer([]))
        claude.ask_claude("picks", "i", "p", conn)
        assert _sent(sdk)["thinking"] == {"type": "adaptive", "display": "summarized"}

    def test_no_schema_sends_no_format(self, conn, sdk):
        _reply(sdk, _answer([]))
        claude.ask_claude("picks", "i", "p", conn)
        assert "format" not in _sent(sdk)["output_config"]

    @pytest.mark.parametrize(("given", "sent"), [("xhigh", "xhigh"), ("none", "low")])
    def test_the_effort_is_sent_as_the_nearest_level_claude_takes(
        self, conn, sdk, caplog, given, sent
    ):
        _reply(sdk, _answer([]))
        with caplog.at_level(logging.INFO):
            claude.ask_claude("picks", "i", "p", conn, effort=given)
        assert _sent(sdk)["output_config"]["effort"] == sent
        clamped = [r for r in caplog.records if "AI effort" in r.getMessage()]
        assert len(clamped) == (given != sent)

    def test_web_search_adds_the_search_tool_and_no_search_sends_none(self, conn, sdk):
        _reply(sdk, _answer([]))
        claude.ask_claude("research", "i", "p", conn, web_search=True)
        (tool,) = _sent(sdk)["tools"]
        assert (tool["type"], tool["name"]) == ("web_search_20260318", "web_search")
        assert 1 <= tool["max_uses"] <= 20

        claude.ask_claude("research", "i", "p", conn, web_search=False)
        assert "tools" not in _sent(sdk)

    def test_the_main_model_falls_back_on_a_decline(self, conn, sdk):
        _reply(sdk, _answer([]))
        claude.ask_claude("picks", "i", "p", conn)
        sent = _sent(sdk)
        assert sent["model"] == "claude-sonnet-5-5"
        assert sent["fallbacks"] == "default"
        assert sent["betas"] == ["server-side-fallback-2026-07-01"]

    def test_haiku_is_sent_no_fallbacks(self, conn, sdk):
        _reply(sdk, _answer([]))
        claude.ask_claude("phrases", "i", "p", conn)
        sent = _sent(sdk)
        assert sent["model"] == "claude-haiku-5-5"
        assert "fallbacks" not in sent
        assert "betas" not in sent

    def test_a_chosen_model_is_used_and_a_retired_one_is_not(self, conn, sdk):
        insert_settings(conn, anthropic_model="claude-opus-5-5")
        insert_settings(conn, anthropic_search_model="claude-3-retired")
        _reply(sdk, _answer([]))

        claude.ask_claude("picks", "i", "p", conn)
        assert _sent(sdk)["model"] == "claude-opus-5-5"
        claude.ask_claude("answer", "i", "p", conn)
        assert _sent(sdk)["model"] == "claude-haiku-5-5"


class TestAnswer:
    def test_the_items_of_the_answer_are_returned(self, conn, sdk):
        _reply(sdk, _answer([{"title": "Dune"}]))
        assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]

    def test_words_before_a_web_search_are_not_read_as_the_answer(self, conn, sdk):
        _reply(
            sdk,
            _message(
                _text("Let me look that up."),
                SimpleNamespace(type="server_tool_use"),
                SimpleNamespace(type="web_search_tool_result"),
                _text('{"items": [{"title": "Dune"}]}'),
            ),
        )
        items = claude.ask_claude("research", "i", "p", conn, web_search=True)
        assert items == [{"title": "Dune"}]

    def test_a_paused_web_search_is_sent_on_with_what_it_had_done(self, conn, sdk):
        paused = _message(SimpleNamespace(type="server_tool_use"), stop="pause_turn")
        _reply(sdk, paused, _answer([{"title": "Dune"}]))

        items = claude.ask_claude("research", "i", "p", conn, web_search=True)

        assert items == [{"title": "Dune"}]
        resent = sdk.beta.messages.stream.call_args_list[1].kwargs["messages"]
        assert resent[-1] == {"role": "assistant", "content": paused.content}

    def test_a_paused_web_search_is_sent_on_in_the_container_it_ran_in(self, conn, sdk):
        paused = _message(SimpleNamespace(type="server_tool_use"), stop="pause_turn")
        paused.container = SimpleNamespace(id="container_1")
        _reply(sdk, paused, _answer([{"title": "Dune"}]))

        claude.ask_claude("research", "i", "p", conn, web_search=True)

        first, resumed = sdk.beta.messages.stream.call_args_list
        assert "container" not in first.kwargs
        assert resumed.kwargs["container"] == "container_1"

    def test_a_hostile_title_from_a_web_search_rejects_the_whole_answer(self, conn, sdk):
        _reply(sdk, _answer([{"title": "Dune"}, {"title": "[click](https://evil.example)"}]))
        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("research", "i", "p", conn, web_search=True)

    def test_the_answer_job_streams_each_item_as_it_arrives(self, conn, sdk):
        given = []
        text = '{"items": [{"title": "Dune"}, {"title": "Alien"}]}'
        events = [
            SimpleNamespace(type="text", text=text[:30]),
            SimpleNamespace(type="text", text=text[30:]),
        ]

        def heard(item):
            given.append((item, len(seen)))

        seen = []
        stream = sdk.beta.messages.stream.return_value.__enter__.return_value
        stream.__iter__.return_value = iter(events)
        stream.get_final_message.return_value = _message(_text(text))

        items = claude.ask_claude(
            "answer", "i", "p", conn, on_item=heard, on_event=lambda: seen.append(1)
        )

        assert items == [{"title": "Dune"}, {"title": "Alien"}]
        # Dune is whole in the first event, before the second is heard.
        assert given == [({"title": "Dune"}, 1), ({"title": "Alien"}, 2)]

    def test_a_streamed_answer_asks_for_no_fallback_model(self, conn, sdk):
        # Items reach on_item as they arrive, so a declined model's items could not be taken back.
        stream = sdk.beta.messages.stream.return_value.__enter__.return_value
        stream.__iter__.return_value = iter([])
        stream.get_final_message.return_value = _answer([])
        insert_settings(conn, anthropic_search_model="claude-sonnet-5-5")

        claude.ask_claude("answer", "i", "p", conn, on_item=lambda item: None)

        sent = sdk.beta.messages.stream.call_args.kwargs
        assert sent["model"] == "claude-sonnet-5-5"
        assert "fallbacks" not in sent
        assert "betas" not in sent


class TestFailures:
    @pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
    def test_an_answer_that_stopped_short_is_no_answer(self, conn, sdk, stop):
        _reply(sdk, _message(_text('{"items": []}'), stop=stop))
        with pytest.raises(OpenAIUnavailable) as raised:
            claude.ask_claude("picks", "i", "p", conn)
        assert raised.value.refused is False

    def test_no_key_is_a_refusal_and_sends_nothing(self, db_path, sdk):
        with pytest.raises(OpenAIUnavailable) as raised:
            claude.ask_claude("picks", "i", "p", init_db(str(db_path)))
        assert raised.value.refused is True
        sdk.beta.messages.stream.assert_not_called()

    def test_a_refused_key_is_remembered_for_the_hour(self, conn, sdk):
        _reply(sdk, _status_error(anthropic.AuthenticationError, 401))
        with pytest.raises(OpenAIUnavailable) as raised:
            claude.ask_claude("picks", "i", "p", conn)
        assert raised.value.refused is True
        assert claude.key_refused(conn) is True

        claude.clear_refusal("sk-ant-test")
        assert claude.key_refused(conn) is False

    @pytest.mark.parametrize(
        "error",
        [
            _status_error(anthropic.RateLimitError, 429),
            _status_error(anthropic.InternalServerError, 500),
            anthropic.APITimeoutError(httpx2.Request("POST", "https://api.test/v1")),
        ],
    )
    def test_any_other_failure_is_no_answer_and_no_refusal(self, conn, sdk, error):
        _reply(sdk, error)
        with pytest.raises(OpenAIUnavailable) as raised:
            claude.ask_claude("picks", "i", "p", conn)
        assert raised.value.refused is False
        assert claude.key_refused(conn) is False

    def test_an_answer_that_is_not_json_is_no_answer(self, conn, sdk):
        _reply(sdk, _message(_text("Here are some films")))
        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("picks", "i", "p", conn)


class TestUsageLog:
    def test_each_call_logs_its_tokens_and_cost_and_never_the_key_or_prompt(
        self, conn, sdk, caplog
    ):
        _reply(
            sdk,
            _answer(
                [],
                input_tokens=1_000,
                output_tokens=2_000,
                cache_read_input_tokens=10_000,
                cache_creation_input_tokens=4_000,
            ),
        )
        with caplog.at_level(logging.INFO):
            claude.ask_claude("picks", "SECRET RULES", "SECRET LIBRARY", conn)

        line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
        # Sonnet: 1k x $2 + 2k x $10 + 10k x $0.10 + 4k x $2.50, per million.
        for part in (
            "job=picks",
            "provider=anthropic",
            "model=claude-sonnet-5-5",
            "input=1000",
            "output=2000",
            "cache_read=10000",
            "cache_write=4000",
            "cost_usd=0.033000",
        ):
            assert part in line
        logged = " ".join(r.getMessage() for r in caplog.records)
        assert "sk-ant-test" not in logged
        assert "SECRET" not in logged

    def test_a_resumed_web_search_logs_the_tokens_of_every_request(self, conn, sdk, caplog):
        paused = _message(
            SimpleNamespace(type="server_tool_use"),
            stop="pause_turn",
            input_tokens=100,
            output_tokens=20,
            cache_read_input_tokens=1_000,
            cache_creation_input_tokens=50,
        )
        done = _answer(
            [],
            input_tokens=200,
            output_tokens=30,
            cache_read_input_tokens=2_000,
            cache_creation_input_tokens=0,
        )
        _reply(sdk, paused, done)
        with caplog.at_level(logging.INFO):
            claude.ask_claude("research", "i", "p", conn, web_search=True)

        line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
        for part in ("input=300", "output=50", "cache_read=3000", "cache_write=50"):
            assert part in line

    def test_a_failed_call_still_logs_a_line(self, conn, sdk, caplog):
        _reply(sdk, _status_error(anthropic.InternalServerError, 500))
        with caplog.at_level(logging.INFO), pytest.raises(OpenAIUnavailable):
            claude.ask_claude("phrases", "i", "p", conn)
        assert any("AI usage job=phrases" in r.getMessage() for r in caplog.records)


def test_the_web_searches_of_every_request_are_logged_and_priced(conn, sdk, caplog):
    def searched(count, **kwargs):
        message = _answer([], **kwargs)
        message.usage.server_tool_use = SimpleNamespace(web_search_requests=count)
        return message

    paused = searched(2, stop="pause_turn")
    _reply(sdk, paused, searched(1))
    with caplog.at_level(logging.INFO):
        claude.ask_claude("research", "i", "p", conn, web_search=True)

    line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
    assert "web_searches=3" in line
    assert "cost_usd=0.030000" in line


def _searched(count, **kwargs):
    message = _answer([], **kwargs)
    message.usage.server_tool_use = SimpleNamespace(web_search_requests=count)
    return message


def test_the_search_cap_holds_for_the_whole_call_across_resumed_requests(conn, sdk):
    cap = claude._WEB_SEARCH_TOOL["max_uses"]
    _reply(
        sdk,
        _searched(4, stop="pause_turn"),
        _searched(cap - 4, stop="pause_turn"),
        _searched(0),
    )
    # with none left the call is not resumed: it ends as one whose search did not finish
    with pytest.raises(OpenAIUnavailable):
        claude.ask_claude("research", "i", "p", conn, web_search=True)

    calls = sdk.beta.messages.stream.call_args_list
    assert [c.kwargs["tools"][0]["max_uses"] for c in calls] == [cap, cap - 4]


class TestStreaming:
    def test_a_call_with_no_live_items_is_streamed_with_room_to_think_at_length(self, conn, sdk):
        _reply(sdk, _answer([{"title": "Dune"}]))

        assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]

        assert _sent(sdk)["max_tokens"] >= 32_000
        assert _sent(sdk)["fallbacks"] == "default"

    @pytest.mark.parametrize("timeout", [httpx2.ReadTimeout, httpx2.WriteTimeout])
    def test_a_request_that_timed_out_once_sent_is_not_sent_again(self, conn, monkeypatch, timeout):
        sent = _over_http(monkeypatch, lambda request, n: _raise(timeout, request))

        with pytest.raises(OpenAIUnavailable) as raised:
            claude.ask_claude("picks", "i", "p", conn)

        assert len(sent) == 1
        assert raised.value.refused is False

    @pytest.mark.parametrize("timeout", [httpx2.ConnectTimeout, httpx2.PoolTimeout])
    def test_a_request_that_timed_out_before_it_was_sent_is_sent_again(
        self, conn, monkeypatch, timeout
    ):
        sent = _over_http(
            monkeypatch, lambda request, n: _raise(timeout, request) if n == 1 else _ok(request)
        )

        assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]
        assert len(sent) == 2

    @pytest.mark.parametrize(
        "failure",
        [
            lambda request: _error_response(request, 429, "rate_limit_error"),
            lambda request: _error_response(request, 500, "api_error"),
            lambda request: _error_response(request, 529, "overloaded_error"),
            lambda request: _raise(httpx2.ConnectError, request),
        ],
        ids=["429", "500", "529", "connect-error"],
    )
    def test_a_busy_server_or_a_failed_connection_is_tried_again(self, conn, monkeypatch, failure):
        sent = _over_http(
            monkeypatch, lambda request, n: failure(request) if n == 1 else _ok(request)
        )

        assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]
        assert len(sent) == 2

    def test_a_complete_answer_that_ends_just_past_the_deadline_is_kept(
        self, conn, sdk, monkeypatch
    ):
        # The call starts at 0; the text comes at 100 and the end of the answer at 700.
        readings = iter([0, 100])
        monkeypatch.setattr(claude, "monotonic", lambda: next(readings, 700))
        events = [
            SimpleNamespace(type="text", text=""),
            SimpleNamespace(type="message_delta"),
            SimpleNamespace(type="message_stop"),
        ]
        sdk.beta.messages.stream.side_effect = [_stream_of(_answer([{"title": "Dune"}]), events)]

        assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]

    def test_a_paused_search_is_not_sent_on_once_past_the_deadline(self, conn, sdk, monkeypatch):
        readings = iter([0])
        monkeypatch.setattr(claude, "monotonic", lambda: next(readings, 700))
        paused = _message(SimpleNamespace(type="server_tool_use"), stop="pause_turn")
        _reply(sdk, paused)

        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("research", "i", "p", conn, web_search=True)

        assert sdk.beta.messages.stream.call_count == 1

    def test_a_stream_that_runs_past_the_deadline_ends_with_no_answer(self, conn, sdk, monkeypatch):
        # Each reading of the clock is 400 s after the last: the call starts at 0, the first
        # event comes at 400 and the second at 800, past the 600 s the call may take.
        clock = iter(range(0, 10_000, 400))
        monkeypatch.setattr(claude, "monotonic", lambda: next(clock))
        events = [SimpleNamespace(type="text", text="") for _ in range(3)]
        sdk.beta.messages.stream.side_effect = [_stream_of(_answer([]), events)]
        heard = []

        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("picks", "i", "p", conn, on_event=lambda: heard.append(1))

        assert heard == [1]

    def test_a_stream_ends_once_the_seconds_it_was_given_are_past(self, conn, sdk, monkeypatch):
        # The call starts at 0 and its first event comes at 250, inside its usual 600 s but
        # past the 200 it was given.
        clock = iter(range(0, 10_000, 250))
        monkeypatch.setattr(claude, "monotonic", lambda: next(clock))
        events = [SimpleNamespace(type="text", text="") for _ in range(3)]
        sdk.beta.messages.stream.side_effect = [_stream_of(_answer([]), events)]

        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("picks", "i", "p", conn, seconds=200.0)

    def test_a_paused_search_that_never_finishes_is_no_answer(self, conn, sdk):
        paused = _message(SimpleNamespace(type="server_tool_use"), stop="pause_turn")
        _reply(sdk, paused)

        with pytest.raises(OpenAIUnavailable):
            claude.ask_claude("research", "i", "p", conn, web_search=True)

        assert sdk.beta.messages.stream.call_count == 4


def test_a_fallback_model_with_no_price_is_priced_as_the_model_asked(conn, sdk, caplog):
    _reply(sdk, _answer([], model="claude-future-9", input_tokens=1_000_000))
    with caplog.at_level(logging.INFO):
        claude.ask_claude("picks", "i", "p", conn)

    line = next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())
    # Sonnet 5.5, the model asked: a million fresh input tokens at $2.
    for part in ("model=claude-future-9", "requested=claude-sonnet-5-5", "cost_usd=2.000000"):
        assert part in line


def _sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _start(model="claude-sonnet-5-5", input_tokens=100):
    return {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": 1,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
        },
    }


def _text_block(index, text):
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": index},
    ]


def _end(**usage):
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 50, **usage},
        },
        {"type": "message_stop"},
    ]


_DUNE = json.dumps({"items": [{"title": "Dune"}]})


def _ok(request, events=None):
    body = _sse(*(events or [_start(), *_text_block(0, _DUNE), *_end()]))
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body, request=request
    )


def _error_response(request, status, kind):
    body = {"type": "error", "error": {"type": kind, "message": "x"}}
    return httpx2.Response(status, json=body, request=request)


def _raise(error, request):
    raise error("failed", request=request)


class _Stalls(httpx2.SyncByteStream):
    """A body that sends *first* and then times out waiting for more."""

    def __init__(self, request, first):
        self.request, self.first = request, first

    def __iter__(self):
        yield self.first
        raise httpx2.ReadTimeout("stalled", request=self.request)


def _over_http(monkeypatch, answer):
    """Every request goes through the real SDK client to *answer*(request, n), the nth;
    the requests sent are returned as they are made."""
    sent = []

    def handler(request):
        sent.append(request)
        return answer(request, len(sent))

    monkeypatch.setattr(claude, "_client", None)
    monkeypatch.setattr(claude, "_refused_key", None)
    client = claude._client_for("sk-ant-test").with_options(
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler))
    )
    monkeypatch.setattr(client, "_calculate_retry_timeout", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(claude, "_client_for", lambda api_key: client)
    return sent


def _usage_line(caplog):
    return next(r.getMessage() for r in caplog.records if "AI usage" in r.getMessage())


class TestBilledUsage:
    def _stalled(self, request, n):
        first = _sse(_start(input_tokens=5_000), *_text_block(0, '{"items": [')[:2])
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_Stalls(request, first),
            request=request,
        )

    def test_a_call_cut_short_mid_stream_logs_the_tokens_it_was_billed(
        self, conn, monkeypatch, caplog
    ):
        _over_http(monkeypatch, self._stalled)
        with caplog.at_level(logging.INFO), pytest.raises(OpenAIUnavailable):
            claude.ask_claude("picks", "i", "p", conn)
        assert "input=5000" in _usage_line(caplog)

    def test_a_call_stopped_mid_stream_logs_the_tokens_it_was_billed(
        self, conn, monkeypatch, caplog
    ):
        class Stopped(Exception):
            pass

        heard = []

        def listening():
            heard.append(1)
            if len(heard) == 2:
                raise Stopped

        _over_http(monkeypatch, lambda request, n: _ok(request))
        with caplog.at_level(logging.INFO), pytest.raises(Stopped):
            claude.ask_claude("picks", "i", "p", conn, on_event=listening)
        assert "input=100" in _usage_line(caplog)

    def test_a_fallback_mid_answer_logs_both_attempts_each_at_its_models_price(
        self, conn, monkeypatch, caplog
    ):
        def attempt(kind, input_tokens, output_tokens, **model):
            return {
                "type": kind,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                **model,
            }

        events = [
            _start(),
            *_text_block(0, '{"items": [{"title": "Half'),
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {
                    "type": "fallback",
                    "from": {"model": "claude-sonnet-5-5"},
                    "to": {"model": "claude-sonnet-5"},
                },
            },
            {"type": "content_block_stop", "index": 1},
            *_text_block(2, _DUNE),
            *_end(
                output_tokens=80,
                input_tokens=120,
                iterations=[
                    attempt("message", 100, 40),
                    attempt("fallback_message", 120, 80, model="claude-sonnet-5"),
                ],
            ),
        ]
        _over_http(monkeypatch, lambda request, n: _ok(request, events))
        with caplog.at_level(logging.INFO):
            assert claude.ask_claude("picks", "i", "p", conn) == [{"title": "Dune"}]

        line = _usage_line(caplog)
        # Sonnet 5.5 declined: 100 x $2 + 40 x $10; Sonnet 5 answered: 120 x $2 + 80 x $10.
        for part in ("input=220", "output=120", "cost_usd=0.001640"):
            assert part in line
