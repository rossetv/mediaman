"""Tests for mediaman.services.openai.client."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
import requests

from mediaman.core.time import now_utc
from mediaman.db import init_db
from mediaman.services.ai.usage import month_usage
from mediaman.services.infra import SafeHTTPError
from mediaman.services.openai import client as client_mod
from mediaman.services.openai.client import (
    _DEFAULT_MODEL,
    OpenAIUnavailable,
    ask_openai,
    get_openai_key,
    get_openai_model,
    is_web_search_enabled,
    key_refused,
)
from tests.helpers.factories import insert_settings


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


def _put(conn, key, value):
    insert_settings(conn, **{key: value}, updated_at="2026-01-01")


class TestGetOpenAiKey:
    def test_raises_when_no_db_and_no_key(self, monkeypatch):
        """Environment variables are no longer accepted; ValueError is raised."""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with pytest.raises(ValueError, match="OpenAI API key is not configured"):
            get_openai_key(None)

    def test_returns_db_key_when_available(self, monkeypatch, conn):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key")
        with patch(
            "mediaman.services.infra.settings_reader.get_string_setting", return_value="sk-db-key"
        ):
            result = get_openai_key(conn, secret_key="x" * 32)
        assert result == "sk-db-key"

    def test_raises_when_db_key_missing(self, monkeypatch, conn):
        """When DB has no key and env var is not consulted, ValueError is raised."""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with (
            patch("mediaman.services.infra.settings_reader.get_string_setting", return_value=None),
            pytest.raises(ValueError, match="OpenAI API key is not configured"),
        ):
            get_openai_key(conn, secret_key="x" * 32)


class TestGetOpenAiModel:
    def test_default_model_returned_when_conn_is_none(self):
        assert get_openai_model(None) == _DEFAULT_MODEL

    def test_default_model_returned_when_no_setting(self, conn):
        assert get_openai_model(conn) == _DEFAULT_MODEL

    def test_custom_model_returned_when_setting_stored(self, conn):
        _put(conn, "openai_model", "gpt-6-luna")
        assert get_openai_model(conn) == "gpt-6-luna"

    def test_retired_model_falls_back_to_default(self, conn):
        _put(conn, "openai_model", "gpt-5.5")
        assert get_openai_model(conn) == _DEFAULT_MODEL


class TestIsWebSearchEnabled:
    def test_defaults_false_when_conn_is_none(self):
        assert is_web_search_enabled(None) is False

    def test_defaults_false_when_setting_absent(self, conn):
        assert is_web_search_enabled(conn) is False

    def test_returns_true_when_enabled(self, conn):
        _put(conn, "openai_web_search_enabled", "true")
        assert is_web_search_enabled(conn) is True


class TestAskOpenAiAnswers:
    def test_no_answer_when_no_api_key(self, conn):
        with (
            patch("mediaman.services.openai.client._OPENAI_CLIENT") as client,
            pytest.raises(OpenAIUnavailable),
        ):
            ask_openai("some prompt", conn)
        client.post.assert_not_called()

    def test_parses_valid_json_response(self, conn, fake_http, fake_response):
        payload = [{"title": "Dune", "media_type": "movie", "reason": "Great film"}]
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"):
            result = ask_openai("some prompt", conn, use_web_search=False)
        assert result == payload

    def test_no_answer_on_non_list_json(self, conn, fake_http, fake_response):
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"title": "Dune"}'}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
            pytest.raises(OpenAIUnavailable),
        ):
            ask_openai("some prompt", conn, use_web_search=False)

    @pytest.mark.parametrize("items", [[], ["no object"]])
    def test_an_answer_that_holds_nothing_usable_is_logged(
        self, conn, fake_http, fake_response, caplog, items
    ):
        text = json.dumps({"items": items})
        answer = {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
        }
        fake_http.queue("POST", fake_response(json_data=answer))

        with (
            caplog.at_level(logging.INFO, logger=client_mod.__name__),
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
        ):
            assert ask_openai("hello", conn) == []

        usable = [r for r in caplog.records if "held nothing usable" in r.msg]
        assert [(r.levelno, r.args) for r in usable] == [(logging.INFO, (len(items),))]

    def test_a_call_waits_two_minutes_and_is_sent_once(self, conn, monkeypatch):
        sent = []

        def time_out(path, **kwargs):
            sent.append((kwargs["timeout"], kwargs.get("retry", False)))
            raise requests.Timeout("slow")

        insert_settings(conn, openai_api_key="sk-test")
        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", time_out)
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, kind="answer")
        assert sent == [((5.0, 120.0), False)]

    def test_a_persons_picks_wait_five_minutes_and_are_sent_once(self, conn, monkeypatch):
        sent = []

        def time_out(path, **kwargs):
            sent.append((kwargs["timeout"], kwargs.get("retry", False)))
            raise requests.Timeout("slow")

        insert_settings(conn, openai_api_key="sk-test")
        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", time_out)
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, kind="picks")
        assert sent == [((5.0, 300.0), False)]

    def test_a_main_call_waits_no_longer_than_the_seconds_it_has(self, conn, monkeypatch):
        sent = []

        def time_out(path, **kwargs):
            sent.append(kwargs["timeout"])
            raise requests.Timeout("slow")

        insert_settings(conn, openai_api_key="sk-test")
        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", time_out)
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, kind="picks", read_seconds=480.0, seconds=100.0)
        assert sent == [(5.0, 100.0)]

    @pytest.mark.parametrize(
        "payload", [{"output": None}, [], {"output": [None]}, "text", {"output": "[" * 5}]
    )
    def test_no_answer_on_an_answer_of_another_shape(self, conn, fake_http, fake_response, payload):
        insert_settings(conn, openai_api_key="sk-test")
        fake_http.queue("POST", fake_response(json_data=payload))
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)

    def test_no_answer_on_json_nested_too_deep(self, conn, fake_http, fake_response):
        insert_settings(conn, openai_api_key="sk-test")
        text = "[" * 200_000
        output = [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
        fake_http.queue("POST", fake_response(json_data={"output": output}))
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)

    def test_how_much_a_model_may_write_is_bounded(self, conn, fake_http, fake_response):
        insert_settings(conn, openai_api_key="sk-test")
        fake_http.queue("POST", fake_response(json_data={"output": []}))
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)
        assert 8_000 <= fake_http.calls[0][2]["json"]["max_output_tokens"] <= 32_000

    def test_no_answer_on_http_error(self, conn, fake_http, fake_response):
        fake_http.queue("POST", fake_response(status=401, text="Unauthorised"))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-bad"),
            pytest.raises(OpenAIUnavailable),
        ):
            ask_openai("some prompt", conn, use_web_search=False)

    def test_web_search_tool_included_when_enabled(self, conn, fake_http, fake_response):
        payload = [{"title": "Severance", "media_type": "tv", "reason": "Great show"}]
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
            patch("mediaman.services.openai.client.is_web_search_enabled", return_value=True),
        ):
            result = ask_openai("some prompt", conn, use_web_search=True)
        _, _, kwargs = fake_http.calls[0]
        assert "tools" in kwargs["json"]
        assert result == payload

    @pytest.mark.parametrize(
        "title",
        [
            "Bad\x00Title",
            "",
            "A\u202etitle",
            "A\u200btitle",
            "A\u00a0title",
            "A\ue000",
            "[click me](http://evil.com)",
            "[Foo](evil)",
            "Dune https://evil.com",
            "Dune http://evil.com",
        ],
    )
    def test_web_search_batch_rejected_on_unsafe_title(self, conn, fake_http, fake_response, title):
        """If a title fails safety check, the entire batch is rejected."""
        payload = [
            {"title": "Dune", "media_type": "movie", "reason": "y"},
            {"title": title, "media_type": "movie", "reason": "x"},
        ]
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
            patch("mediaman.services.openai.client.is_web_search_enabled", return_value=True),
            pytest.raises(OpenAIUnavailable),
        ):
            ask_openai("some prompt", conn, use_web_search=True)

    @pytest.mark.parametrize("title", ["Mr.Robot", "Dune at evil.xyz", "Dune (evil.co.uk)"])
    def test_a_title_shaped_like_a_domain_is_left_out_and_the_batch_kept(
        self, conn, fake_http, fake_response, title
    ):
        payload = [
            {"title": title, "media_type": "tv", "reason": "x"},
            {"title": "Dune", "media_type": "movie", "reason": "y"},
        ]
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
            patch("mediaman.services.openai.client.is_web_search_enabled", return_value=True),
        ):
            result = ask_openai("some prompt", conn, use_web_search=True)
        assert [i["title"] for i in result] == ["Dune"]

    @pytest.mark.parametrize(
        "title",
        [
            "The Dark Knight (2008)",
            "S.W.A.T.",
            "Vol.2",
            "君の名は。",
            "Mr. Robot",
            "Monsters, Inc.",
            "Amélie",
            "アニメ",
            "Ocean’s – Eight",
        ],
    )
    def test_a_web_search_title_without_a_hostile_character_or_domain_is_kept(
        self, conn, fake_http, fake_response, title
    ):
        payload = [{"title": title, "media_type": "movie", "reason": "x"}]
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with (
            patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"),
            patch("mediaman.services.openai.client.is_web_search_enabled", return_value=True),
        ):
            result = ask_openai("some prompt", conn, use_web_search=True)
        assert [i["title"] for i in result] == [title]

    def test_strips_markdown_code_fence_from_response(self, conn, fake_http, fake_response):
        """Model sometimes wraps JSON in ```json fences despite instructions."""
        payload = [{"title": "Dune", "media_type": "movie", "reason": "Epic"}]
        raw = "```json\n" + json.dumps(payload) + "\n```"
        openai_resp = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": raw}],
                }
            ]
        }
        fake_http.queue("POST", fake_response(json_data=openai_resp))
        with patch("mediaman.services.openai.client.get_openai_key", return_value="sk-test"):
            result = ask_openai("some prompt", conn, use_web_search=False)
        assert result == payload


def _answer(items) -> dict:
    text = json.dumps({"items": items})
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def _fail_with(monkeypatch, exc):
    def post(*_a, **_k):
        raise exc

    monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", post)


class TestAskOpenAi:
    @pytest.fixture(autouse=True)
    def _nothing_refused(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_refused_key", None)

    def test_an_answer_of_no_items_is_an_empty_list(self, conn, fake_http, fake_response):
        insert_settings(conn, openai_api_key="sk-test")
        fake_http.queue("POST", fake_response(json_data=_answer([])))
        assert ask_openai("p", conn) == []

    @pytest.mark.parametrize(
        ("exc", "refused"),
        [
            (SafeHTTPError(401, "", "https://api.openai.com"), True),
            (SafeHTTPError(429, "", "https://api.openai.com"), False),
            (requests.Timeout("slow"), False),
            (requests.ConnectionError("down"), False),
        ],
    )
    def test_no_answer_says_whether_the_key_was_refused(self, conn, monkeypatch, exc, refused):
        insert_settings(conn, openai_api_key="sk-test")
        _fail_with(monkeypatch, exc)
        with pytest.raises(OpenAIUnavailable) as raised:
            ask_openai("p", conn)
        assert raised.value.refused is refused
        assert key_refused(conn) is refused

    def test_an_answer_that_cannot_be_read_is_no_answer(self, conn, fake_http, fake_response):
        insert_settings(conn, openai_api_key="sk-test")
        fake_http.queue("POST", fake_response(json_data={"output": "nothing"}))
        with pytest.raises(OpenAIUnavailable) as raised:
            ask_openai("p", conn)
        assert raised.value.refused is False

    def test_no_key_set_is_unavailable(self, conn):
        with pytest.raises(OpenAIUnavailable) as raised:
            ask_openai("p", conn)
        assert raised.value.refused is True
        assert key_refused(conn) is False


class TestKeyRefused:
    @pytest.fixture(autouse=True)
    def _nothing_refused(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_refused_key", None)

    def _set_key(self, conn, key):
        conn.execute("DELETE FROM settings WHERE key = 'openai_api_key'")
        insert_settings(conn, openai_api_key=key)

    def test_a_refused_key_stays_refused_until_it_is_changed(self, conn, monkeypatch):
        self._set_key(conn, "sk-old")
        _fail_with(monkeypatch, SafeHTTPError(401, "", "https://api.openai.com"))
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)
        assert key_refused(conn) is True
        _fail_with(monkeypatch, requests.Timeout("slow"))
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)
        assert key_refused(conn) is True

        self._set_key(conn, "sk-new")
        assert key_refused(conn) is False

    def test_a_good_answer_clears_the_refusal(self, conn, monkeypatch, fake_response):
        self._set_key(conn, "sk-test")
        answers = [
            SafeHTTPError(401, "", "https://api.openai.com"),
            fake_response(json_data=_answer([])),
        ]

        def post(*_a, **_k):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", post)
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn)
        assert key_refused(conn) is True
        assert ask_openai("p", conn) == []
        assert key_refused(conn) is False


def test_an_answer_that_is_not_json_is_one_plain_warning(conn, fake_http, fake_response, caplog):
    insert_settings(conn, openai_api_key="sk-test")
    output = [{"type": "message", "content": [{"type": "output_text", "text": "{not json"}]}]
    fake_http.queue("POST", fake_response(json_data={"output": output}))
    with (
        caplog.at_level(logging.INFO, logger=client_mod.__name__),
        pytest.raises(OpenAIUnavailable),
    ):
        ask_openai("p", conn)
    [record] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert (record.levelno, record.exc_info) == (logging.WARNING, None)


ITEMS = [
    {"kind": "heading", "text": 'Heists {with} "quotes"'},
    {"kind": "title", "title": "Heat", "year": 1995, "media_type": "movie", "reason": "A } brace"},
    {"kind": "title", "title": "Thief", "year": 1981, "media_type": "movie", "reason": "Cool"},
]
USAGE = {
    "input_tokens": 1200,
    "output_tokens": 900,
    "output_tokens_details": {"reasoning_tokens": 300},
}


def _streamed(text, *, end="response.completed"):
    """The events of an answer whose text arrives a few characters at a time."""
    deltas = [
        {"type": "response.output_text.delta", "delta": text[at : at + 7]}
        for at in range(0, len(text), 7)
    ]
    done = {**_answer([]), "usage": USAGE}
    done["output"][0]["content"][0]["text"] = text
    return [{"type": "response.created", "response": {}}, *deltas, {"type": end, "response": done}]


class TestStreamedAnswer:
    @pytest.fixture(autouse=True)
    def _nothing_refused(self, monkeypatch, conn):
        monkeypatch.setattr(client_mod, "_refused_key", None)
        insert_settings(conn, openai_api_key="sk-test")

    @staticmethod
    def _serve(monkeypatch, events, heard):
        sent: dict = {}

        def post(_path, *, on_event=None, **kw):
            sent.update(kw["json"])
            for event in events:
                on_event(json.dumps(event))
                heard.append(("event", event["type"]))

        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", post)
        return sent

    def test_every_event_is_told_to_on_event_so_it_can_end_the_call(self, conn, monkeypatch):
        heard: list = []
        self._serve(monkeypatch, _streamed(json.dumps({"items": ITEMS})), heard)
        events: list = []

        def stop_after_three():
            events.append(1)
            if len(events) == 3:
                raise RuntimeError("stop")

        with pytest.raises(RuntimeError):
            ask_openai("p", conn, on_item=lambda _item: None, on_event=stop_after_three)
        # The stop came before any title: three events in, not at the first item.
        assert len(events) == 3
        assert not [h for h in heard if h[1] == "response.completed"]

    def test_each_item_is_given_as_soon_as_its_object_ends(self, conn, monkeypatch):
        heard: list = []
        sent = self._serve(monkeypatch, _streamed(json.dumps({"items": ITEMS})), heard)
        found = ask_openai("p", conn, on_item=lambda item: heard.append(("item", item)))

        assert sent["stream"] is True
        assert found == ITEMS
        assert [h[1] for h in heard if h[0] == "item"] == ITEMS
        # Every item came before the stream ended, the last one before its final events.
        assert heard.index(("item", ITEMS[-1])) < heard.index(("event", "response.completed")) - 1

    @pytest.mark.parametrize("end", ["response.failed", "response.incomplete", "error"])
    def test_a_stream_that_ends_without_an_answer_is_no_answer(self, conn, monkeypatch, end):
        events = _streamed(json.dumps({"items": ITEMS})[:40], end=end)
        self._serve(monkeypatch, events, [])
        with pytest.raises(OpenAIUnavailable) as raised:
            ask_openai("p", conn, on_item=lambda _item: None)
        assert raised.value.refused is False

    def test_a_line_after_the_answer_that_is_not_an_event_does_not_lose_it(self, conn, monkeypatch):
        events = _streamed(json.dumps({"items": ITEMS}))

        def post(_path, *, on_event=None, **_kw):
            for event in events:
                on_event(json.dumps(event))
            on_event("[DONE]")

        monkeypatch.setattr(client_mod._OPENAI_CLIENT, "post", post)
        assert ask_openai("p", conn, on_item=lambda _item: None) == ITEMS

    def test_a_stream_cut_off_before_its_end_is_no_answer(self, conn, monkeypatch):
        self._serve(monkeypatch, _streamed(json.dumps({"items": ITEMS}))[:-1], [])
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, on_item=lambda _item: None)

    @pytest.mark.parametrize("cut", ["on_event", "no_end"])
    def test_a_stream_cut_off_counts_an_estimate_toward_the_months_spending(
        self, conn, monkeypatch, freezer, caplog, cut
    ):
        freezer.move_to("2026-05-20 12:00:00")
        events = _streamed(json.dumps({"items": ITEMS}))[:-1]
        self._serve(monkeypatch, events, [])
        heard: list = []

        def stop_late():
            heard.append(1)
            if cut == "on_event" and len(heard) == len(events):
                raise RuntimeError("too late")

        with caplog.at_level(logging.INFO), pytest.raises((OpenAIUnavailable, RuntimeError)):
            ask_openai("p " * 400, conn, on_item=lambda _item: None, on_event=stop_late)

        [line] = [r.getMessage() for r in caplog.records if "AI usage" in r.getMessage()]
        tokens = dict(part.split("=") for part in line.split() if part.count("=") == 1)
        assert int(tokens["input"]) > 0 and int(tokens["output"]) > 0
        assert month_usage(conn, now_utc())["openai"]["cost_usd"] > 0

    def test_a_stream_ended_incomplete_counts_the_usage_it_was_sent(
        self, conn, monkeypatch, caplog
    ):
        self._serve(monkeypatch, _streamed('{"items": [', end="response.incomplete"), [])
        with caplog.at_level(logging.INFO), pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, on_item=lambda _item: None)
        [line] = [r.getMessage() for r in caplog.records if "AI usage" in r.getMessage()]
        assert "input=1200" in line and "output=900" in line

    @staticmethod
    def _clock(monkeypatch, seconds):
        """The call's clock: it starts at noon and reads *seconds* later from then on."""
        reads = iter([43_200.0])
        monkeypatch.setattr(client_mod, "monotonic", lambda: next(reads, 43_200.0 + seconds))

    @staticmethod
    def _logged_output(caplog):
        [line] = [r.getMessage() for r in caplog.records if "AI usage" in r.getMessage()]
        return int(dict(p.split("=") for p in line.split() if p.count("=") == 1)["output"])

    @pytest.mark.parametrize(("seconds", "low", "high"), [(60, 1, 32_000), (3_600, 32_000, 32_000)])
    def test_a_stream_cut_off_while_the_model_still_thinks_counts_its_thinking(
        self, conn, monkeypatch, caplog, seconds, low, high
    ):
        # Thinking is billed but never streamed as text: the cut comes before any.
        events = [
            {"type": "response.created", "response": {}},
            {"type": "response.output_item.added", "item": {"type": "reasoning"}},
        ]
        self._serve(monkeypatch, events, [])
        self._clock(monkeypatch, seconds)
        with caplog.at_level(logging.INFO), pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, on_item=lambda _item: None)
        assert low <= self._logged_output(caplog) <= high

    def test_a_stream_cut_off_with_no_thinking_counts_only_the_text_it_sent(
        self, conn, monkeypatch, caplog
    ):
        text = json.dumps({"items": ITEMS})
        self._serve(monkeypatch, _streamed(text)[:-1], [])
        self._clock(monkeypatch, 60)
        with caplog.at_level(logging.INFO), pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, kind="answer", effort="none", on_item=lambda _item: None)
        assert self._logged_output(caplog) == -(-len(text) // 3)

    def test_with_web_search_on_nothing_is_given_before_the_whole_answer_is_checked(
        self, conn, monkeypatch, fake_http, fake_response
    ):
        insert_settings(conn, openai_web_search_enabled="true")
        hostile = [*ITEMS, {"kind": "title", "title": "[x](https://evil.test)"}]
        fake_http.queue("POST", fake_response(json_data=_answer(hostile)))
        heard: list = []
        with pytest.raises(OpenAIUnavailable):
            ask_openai("p", conn, use_web_search=True, on_item=heard.append)
        assert heard == []


class TestReasoningEffort:
    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch, conn):
        monkeypatch.setattr(client_mod, "_refused_key", None)
        insert_settings(conn, openai_api_key="sk-test")

    def test_an_effort_asked_for_is_sent_and_none_is_sent_otherwise(
        self, conn, fake_http, fake_response
    ):
        fake_http.queue("POST", fake_response(json_data=_answer([])))
        fake_http.queue("POST", fake_response(json_data=_answer([])))
        ask_openai("p", conn, effort="low")
        ask_openai("p", conn)
        first, second = (kw["json"] for _method, _url, kw in fake_http.calls)
        assert first["reasoning"] == {"effort": "low"}
        assert "reasoning" not in second


class TestSearchModel:
    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch, conn):
        monkeypatch.setattr(client_mod, "_refused_key", None)
        insert_settings(conn, openai_api_key="sk-test", openai_model="gpt-6.3-astra")

    def _models(self, conn, fake_http, fake_response, setting):
        """The model each kind of call is sent to, with the search model set to *setting*."""
        if setting is not None:
            _put(conn, "openai_search_model", setting)
        kinds = ("picks", "answer", "phrases")
        for _ in kinds:
            fake_http.queue("POST", fake_response(json_data=_answer([])))
        for kind in kinds:
            ask_openai("p", conn, kind=kind, effort=None if kind == "picks" else "low")
        return dict(
            zip(kinds, (kw["json"]["model"] for _m, _u, kw in fake_http.calls), strict=True)
        )

    @pytest.mark.parametrize(
        ("setting", "search"),
        [
            (None, "gpt-6.1-terra"),
            ("gpt-6-luna", "gpt-6-luna"),
            ("", "gpt-6.3-astra"),
            ("gpt-5.5", "gpt-6.1-terra"),
        ],
    )
    def test_search_calls_use_the_search_model_and_picks_the_main_one(
        self, conn, fake_http, fake_response, setting, search
    ):
        assert self._models(conn, fake_http, fake_response, setting) == {
            "picks": "gpt-6.3-astra",
            "answer": search,
            "phrases": search,
        }


@pytest.mark.parametrize("key", ["openai_model", "openai_search_model"])
def test_a_saved_gpt_6_2_astra_reads_as_6_3(conn, key):
    insert_settings(conn, **{key: "gpt-6.2-astra"})
    read = client_mod.get_openai_model if key == "openai_model" else client_mod.get_search_model
    assert read(conn) == "gpt-6.3-astra"


def test_each_call_logs_its_kind_model_time_and_tokens_but_not_the_prompt(
    conn, monkeypatch, caplog
):
    monkeypatch.setattr(client_mod, "_refused_key", None)
    insert_settings(conn, openai_api_key="sk-test")
    TestStreamedAnswer._serve(monkeypatch, _streamed(json.dumps({"items": ITEMS})), [])
    with caplog.at_level(logging.INFO):
        ask_openai("a secret question", conn, kind="answer", on_item=lambda _item: None)

    [line] = [r.getMessage() for r in caplog.records if "job=answer" in r.getMessage()]
    for fact in (
        "model=gpt-6.1-terra",
        "seconds=",
        "input=1200",
        "output=900",
        "reasoning=300",
    ):
        assert fact in line
    assert "secret" not in caplog.text
