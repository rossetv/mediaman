"""Calls to Anthropic's Claude models, on the official ``anthropic`` SDK.

The stable instructions go first, as the system prompt with a cache breakpoint, and the
part that changes with each call last, so calls of one job read the instructions from the
cache. Every failure raises the same ``OpenAIUnavailable`` the OpenAI client raises, so a
caller behaves the same whichever provider answered.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING, Any

import httpx2

from mediaman.domain.ai.client import (
    MAIN_JOBS,
    OpenAIUnavailable,
    _ItemReader,
    items_from_text,
)
from mediaman.domain.ai.models import (
    ANTHROPIC,
    ANTHROPIC_DEFAULT,
    ANTHROPIC_MODELS,
    ANTHROPIC_SEARCH_DEFAULT,
    clamp_effort,
)
from mediaman.domain.ai.usage import Usage, log_usage

if TYPE_CHECKING:
    import anthropic

logger = logging.getLogger(__name__)

# Every call is streamed, so the read timeout is the longest wait between two events, not
# for the whole answer; the stream sends pings while the model thinks.
_READ_TIMEOUT = 120.0
_CONNECT_TIMEOUT = 5.0
_MAX_RETRIES = 2
# A whole call ends after this long, however it streams.
DEADLINE_SECONDS = 600.0
# The events that end an answer: one whole by the deadline is kept, however late they come.
_ENDS = ("message_delta", "message_stop")
# Sixty picks, the most asked for, are about 9,000 tokens; the rest is for what the model thinks before them,
# which at the highest efforts runs to tens of thousands.
_MAX_TOKENS = 64_000

_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# The digest of the key Anthropic last refused, in memory only: a changed key is not refused.
_refused_key: str | None = None
_refused_at = 0.0
# A refusal can be a passing fault; after this long the next call asks again.
_REFUSAL_SECONDS = 3600.0

# One client per key, so calls share its connection pool.
_client: anthropic.Anthropic | None = None
_client_key: str | None = None


class _NoAnswer(ValueError):
    """Anthropic answered without an answer that can be read."""


class _TooSlow(_NoAnswer):
    """The call took too long; raised in place of a timeout, which the SDK would send again."""


def _no_resend_on_timeout(request: Any, call_next: Any) -> Any:
    """Client middleware: a request that timed out once sent is not sent again, since
    Anthropic may have answered it, and billed it, all the same. One that timed out
    before it was sent, waiting for a connection, is left to the SDK to send again."""
    import anthropic

    try:
        return call_next(request)
    except anthropic.APITimeoutError as exc:
        if isinstance(exc.__cause__, (httpx2.ConnectTimeout, httpx2.PoolTimeout)):
            raise
        # From None: the SDK retries an error caused by a timeout too.
        raise _TooSlow("Anthropic took too long to answer") from None


def get_anthropic_key(conn: sqlite3.Connection | None, secret_key: str | None = None) -> str:
    """The Anthropic API key from settings, decrypted with *secret_key*.

    Raises ValueError when no key is set.
    """
    if conn is not None:
        from mediaman.shared.settings_reader import get_string_setting

        val = get_string_setting(conn, "anthropic_api_key", secret_key=secret_key)
        if val:
            return val
    raise ValueError("Anthropic API key is not configured (set it in Settings)")


def get_model(conn: sqlite3.Connection | None, job: str) -> str:
    """The model for *job*: the main model for picks and portrait, the search model else."""
    key, default = (
        ("anthropic_model", ANTHROPIC_DEFAULT)
        if job in MAIN_JOBS
        else ("anthropic_search_model", ANTHROPIC_SEARCH_DEFAULT)
    )
    if conn is None:
        return default
    from mediaman.shared.settings_reader import get_string_setting

    model = get_string_setting(conn, key, default=default)
    return model if model in ANTHROPIC_MODELS else default


def _digest(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def key_refused(conn: sqlite3.Connection | None, secret_key: str | None = None) -> bool:
    """Whether Anthropic refused the API key now set when it was last sent, within the hour."""
    if _refused_key is None or monotonic() - _refused_at >= _REFUSAL_SECONDS:
        return False
    try:
        api_key = get_anthropic_key(conn, secret_key)
    except ValueError:
        return False
    return _refused_key == _digest(api_key)


def clear_refusal(api_key: str) -> None:
    """Forget a refusal of *api_key*, once Anthropic has taken it."""
    global _refused_key
    if _refused_key == _digest(api_key):
        _refused_key = None


def _client_for(api_key: str) -> anthropic.Anthropic:
    global _client, _client_key
    if _client is None or _client_key != api_key:
        # Imported here: the SDK is heavy, and most processes never make a Claude call.
        import anthropic

        _client = anthropic.Anthropic(
            api_key=api_key,
            max_retries=_MAX_RETRIES,
            timeout=anthropic.Timeout(_READ_TIMEOUT, connect=_CONNECT_TIMEOUT),
            middleware=[_no_resend_on_timeout],
        )
        _client_key = api_key
    return _client


def build_params(
    model: str,
    effort: str,
    instructions: str,
    prompt: str,
    *,
    schema: dict[str, object] | None,
    live_items: bool = False,
) -> dict[str, Any]:
    """The Messages-API request of one call."""
    output_config: dict[str, object] = {"effort": effort}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": _MAX_TOKENS,
        "system": [{"type": "text", "text": instructions, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": prompt}],
        # Summarised, the thinking streams as it goes, so the deadline and *on_event* are
        # heard while the model thinks; left out, nothing arrives until the answer starts.
        "thinking": {"type": "adaptive", "display": "summarized"},
        "output_config": output_config,
    }
    # With *live_items* the answer's items are given out as they arrive, so the items of a
    # model that then declined could not be taken back: that call gets no fallback model.
    if not live_items and any(m.id == model and m.fallbacks for m in ANTHROPIC):
        params["betas"] = [_FALLBACK_BETA]
        params["fallbacks"] = "default"
    return params


def _answer_text(message: Any) -> str:
    """The text of the answer: what follows the last block that is not text."""
    blocks = list(message.content)
    tail: list[str] = []
    for block in reversed(blocks):
        if block.type != "text":
            break
        tail.append(block.text)
    return "".join(reversed(tail))


def _usage_of(messages: list[Any], requested: str) -> dict[str, Usage] | None:
    """The tokens of every request of one call, summed for each model that spent them."""
    parts: dict[str, Usage] = {}

    def add(model: str, used: Usage) -> None:
        parts[model] = parts.get(model, Usage()) + used

    for message in messages:
        used = getattr(message, "usage", None)
        if used is None:
            continue
        served = getattr(message, "model", None) or requested
        # Each attempt of a request is counted on its own when it is listed: the top-level
        # count is only the attempt that answered, after a fallback to another model.
        steps = getattr(used, "iterations", None) or []
        fell_back = any(step.type == "fallback_message" for step in steps)
        for step in steps or [used]:
            # An attempt with no model named, in a request that fell back, is the declined one.
            model = getattr(step, "model", None) or (requested if fell_back else served)
            add(model, _tokens(step))
    return parts or None


def _tokens(used: Any) -> Usage:
    return Usage(
        input=used.input_tokens or 0,
        output=used.output_tokens or 0,
        cache_read=used.cache_read_input_tokens or 0,
        cache_write=used.cache_creation_input_tokens or 0,
    )


def _check_stop(message: Any) -> None:
    """Raise _NoAnswer for an answer that stopped before it was whole."""
    reason = message.stop_reason
    if reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None) if details is not None else None
        raise _NoAnswer(f"Anthropic declined to answer (category {category})")
    if reason == "max_tokens":
        raise _NoAnswer("Anthropic's answer was cut off at its token limit")


def _log_error(exc: Exception) -> None:
    """One plain line for what Anthropic or the network did; a traceback only for the rest."""
    import anthropic

    if isinstance(exc, anthropic.AuthenticationError):
        logger.warning("Anthropic API key rejected (401) — check settings")
    elif isinstance(exc, anthropic.APIStatusError):
        logger.warning("Anthropic API returned HTTP %s", exc.status_code)
    elif isinstance(exc, anthropic.APITimeoutError):
        logger.warning("Anthropic API call timed out")
    elif isinstance(exc, anthropic.APIConnectionError):
        logger.warning("Anthropic API network error")
    elif isinstance(exc, _NoAnswer):
        logger.warning("%s", exc)
    elif isinstance(exc, json.JSONDecodeError):
        logger.warning("Anthropic's answer was not valid JSON: %s", exc)
    else:
        logger.exception("Failed to read Anthropic's answer: %s", exc)


def _streamed(
    client: anthropic.Anthropic,
    params: dict[str, Any],
    sent: list[Any],
    deadline: float,
    on_text: Callable[[str], None] | None,
    on_event: Callable[[], None] | None,
) -> Any:
    """The final message of one streamed request, also given to *sent*; *on_text* is given
    the answer's text as it arrives, and *on_event* told of every event. A request cut short
    gives *sent* what had arrived of its message, since Anthropic bills it all the same."""
    with client.beta.messages.stream(**params) as stream:
        message = None
        try:
            for event in stream:
                if monotonic() > deadline and event.type not in _ENDS:
                    raise _TooSlow("Anthropic took too long to answer")
                if on_event is not None:
                    on_event()
                if on_text is not None and event.type == "text":
                    on_text(event.text)
            message = stream.get_final_message()
        finally:
            part = message if message is not None else _snapshot(stream)
            if part is not None:
                sent.append(part)
        return message


def _snapshot(stream: Any) -> Any:
    """What has arrived of the stream's message; None before its start."""
    try:
        return stream.current_message_snapshot
    except AssertionError:
        return None


def _answered(
    client: anthropic.Anthropic,
    params: dict[str, Any],
    sent: list[Any],
    deadline: float,
    on_item: Callable[[dict[str, object]], None] | None,
    on_event: Callable[[], None] | None,
) -> Any:
    """The message of a call; *sent* is given what arrived of it, and *on_item* each item of
    the answer's list once whole."""
    on_text: Callable[[str], None] | None = None
    if on_item is not None:
        reader = _ItemReader()

        def on_text(text: str) -> None:
            for item in reader.feed(text):
                on_item(item)

    return _streamed(client, params, sent, deadline, on_text, on_event)


def ask_claude(
    job: str,
    instructions: str,
    prompt: str,
    conn: sqlite3.Connection | None,
    *,
    secret_key: str | None = None,
    effort: str = "medium",
    schema: dict[str, object] | None = None,
    on_item: Callable[[dict[str, object]], None] | None = None,
    on_event: Callable[[], None] | None = None,
    seconds: float | None = None,
) -> list[dict[str, object]]:
    """Ask Claude for *job* and parse the JSON list of its answer.

    *effort* is how hard the model thinks, brought to the nearest level the model takes.
    Every call is streamed; with *on_item* each item is given as soon as it has arrived.
    *on_event* is called at every event, so it may raise to end the call early.
    *seconds*, where it is given, is the most the call may take, if under its usual limit.

    Raises OpenAIUnavailable when no answer came: no key is set or Anthropic refused it
    (*refused* then), Anthropic could not be reached, declined, was cut off, or answered in a
    shape that cannot be read.
    """
    global _refused_key, _refused_at
    import anthropic

    try:
        api_key = get_anthropic_key(conn, secret_key)
    except ValueError:
        logger.info("Anthropic skipped — no API key is set")
        raise OpenAIUnavailable(refused=True) from None

    model = get_model(conn, job)
    params = build_params(
        model,
        clamp_effort(model, effort),
        instructions,
        prompt,
        schema=schema,
        live_items=on_item is not None,
    )
    started = monotonic()
    sent: list[Any] = []
    try:
        client = _client_for(api_key)
        deadline = started + min(DEADLINE_SECONDS, seconds or DEADLINE_SECONDS)
        message = _answered(client, params, sent, deadline, on_item, on_event)
        _refused_key = None
        _check_stop(message)
        items = items_from_text(_answer_text(message))
    except (anthropic.APIError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        _log_error(exc)
        refused = isinstance(exc, anthropic.APIStatusError) and exc.status_code == 401
        if refused:
            _refused_key = _digest(api_key)
            _refused_at = monotonic()
        raise OpenAIUnavailable(refused=refused) from exc
    finally:
        served = getattr(sent[-1], "model", None) if sent else None
        log_usage(
            job,
            "anthropic",
            served or model,
            monotonic() - started,
            _usage_of(sent, model),
            conn,
            requested=model,
        )
    if items is None:
        raise OpenAIUnavailable
    return items
