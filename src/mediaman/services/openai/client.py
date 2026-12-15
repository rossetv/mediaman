"""Shared OpenAI HTTP client and low-level API call helper.

This module owns the singleton _OPENAI_CLIENT and the
ask_openai function that sends prompts to the Responses API.
All security checks (web-search gating, title validation) live here so
they're applied consistently regardless of which prompt is being sent.

The higher-level prompt construction and result parsing live in
mediaman.services.openai.recommendations.prompts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from time import monotonic
from typing import Any

import requests

from mediaman.services.ai.models import (
    OPENAI_DEFAULT,
    OPENAI_MODELS,
    OPENAI_SEARCH_DEFAULT,
    clamp_effort,
    current_model,
)
from mediaman.services.ai.usage import Usage, log_usage
from mediaman.services.infra import SafeHTTPClient, SafeHTTPError

# Module-level client so the connection pool is shared across calls.
# Connect timeout: 5 s.  Read timeout: 30 s unless a call sets its own.
# Callers that are ``async def`` should wrap calls in ``asyncio.to_thread``
# so this synchronous HTTP call does not stall the event loop.
# A global is required: per-request instantiation would rebuild
# the TCP/TLS connection pool on every call. Single-worker invariant:
# mediaman runs under a single Uvicorn worker; ``SafeHTTPClient`` wraps a
# ``requests.Session`` that is never mutated after construction (no header
# mutation, no auth state, no cookies), so no external lock is needed
# beyond what ``urllib3``'s internal connection pool already provides.
_OPENAI_CLIENT = SafeHTTPClient(
    "https://api.openai.com",
    default_timeout=(5.0, 30.0),
)

# Twenty reasoned picks, some after a web search, take a model longer than a plain answer.
# A call that times out may be billed, so it is never sent again (POST does not retry).
_CALL_TIMEOUT = (5.0, 120.0)
# A person's picks, not streamed, can take a model over three minutes before its first byte.
_MAIN_TIMEOUT = (5.0, 300.0)
# Sixty picks, the most asked for, are about 9,000 tokens; the rest is for what a model thinks
# before them.
_MAX_OUTPUT_TOKENS = 32_000

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = OPENAI_DEFAULT

# Stored as "", search uses the main model.
_DEFAULT_SEARCH_MODEL = OPENAI_SEARCH_DEFAULT

# The jobs of the main model; the others, where a person waits, go to the search model.
MAIN_JOBS = ("picks", "research", "portrait")

# The digest of the key OpenAI last refused, in memory only: a changed key is not refused.
_refused_key: str | None = None
_refused_at = 0.0

# A refusal can be a passing fault; after this long the next call asks again.
_REFUSAL_SECONDS = 3600.0

_MARKDOWN_LINK_RE = re.compile(r"\[.*?\]\(.*?\)")

#: A domain of any ending, as mail programs and pages make links of ("S.W.A.T." is none).
DOMAIN_RE = re.compile(r"\w\.(?:[^\W\d_]{2,}|xn--)")


def get_openai_key(conn: sqlite3.Connection | None, secret_key: str | None = None) -> str:
    """Read the OpenAI API key from settings, decrypting with *secret_key* (if None,
    encrypted values fall back silently).

    Raises ValueError when no key is configured. Plaintext credentials from the
    environment are refused; only MEDIAMAN_SECRET_KEY is read from it.
    """
    if conn is not None:
        # Import via settings_reader so tests that patch
        # ``mediaman.services.infra.settings_reader.get_string_setting`` intercept
        # this call correctly; patching the re-export on the infra package would
        # require a different patch target.
        from mediaman.services.infra.settings_reader import get_string_setting

        val = get_string_setting(conn, "openai_api_key", secret_key=secret_key)
        if val:
            logger.debug("OpenAI API key loaded from database settings")
            return val
    raise ValueError("OpenAI API key is not configured (set it in Settings)")


def get_openai_model(conn: sqlite3.Connection | None) -> str:
    if conn is None:
        return _DEFAULT_MODEL
    from mediaman.services.infra import get_string_setting

    model = current_model(get_string_setting(conn, "openai_model", default=_DEFAULT_MODEL))
    return model if model in OPENAI_MODELS else _DEFAULT_MODEL


def get_search_model(conn: sqlite3.Connection | None) -> str:
    """The model of search's answers and phrases: its own setting, or the main model's."""
    if conn is None:
        return _DEFAULT_SEARCH_MODEL
    # Read as it is stored: the settings reader takes an empty value for one never set.
    row = conn.execute("SELECT value FROM settings WHERE key = 'openai_search_model'").fetchone()
    if row is None:
        return _DEFAULT_SEARCH_MODEL
    if row[0] == "":
        return get_openai_model(conn)
    model = current_model(row[0])
    return model if model in OPENAI_MODELS else _DEFAULT_SEARCH_MODEL


def is_web_search_enabled(conn: sqlite3.Connection | None) -> bool:
    """Return whether openai_web_search_enabled is True. Defaults to False so the
    prompt-injection surface of web search is opt-in.
    """
    if conn is None:
        return False
    from mediaman.services.infra import get_bool_setting

    return get_bool_setting(conn, "openai_web_search_enabled", default=False)


def _title_hostile(title: str) -> bool:
    """Whether *title* holds a character that is neither printable ASCII nor a letter, mark,
    number or punctuation of another script, markdown link syntax ``[text](url)``, or a URL
    scheme (``http://``, ``https://``): what a manipulated web search leaves.
    """
    if not title or not all(
        " " <= c <= "~" or (ord(c) > 0x7F and unicodedata.category(c)[0] in "LMNP") for c in title
    ):
        return True
    return bool(_MARKDOWN_LINK_RE.search(title) or re.search(r"https?://", title, re.IGNORECASE))


def holds_domain(title: str) -> bool:
    """Whether *title* holds an address ("evil.xyz"), as "Mr.Robot" does by its shape."""
    return DOMAIN_RE.search(title) is not None


def _build_request(
    prompt: str,
    model: str,
    api_key: str,
    web_search_active: bool,
    effort: str | None = None,
    *,
    kind: str = "picks",
    instructions: str | None = None,
    schema: dict[str, object] | None = None,
) -> tuple[dict[str, object], dict[str, str]]:
    """Build the Responses-API request body and auth headers.

    ``web_search_active`` controls whether the ``web_search_preview`` tool
    and the instruction to search the web are included. Both the
    directive and the tool must arrive together — or neither — so the model
    is never told to do something it has no way to do. Without *effort* the
    model reasons as long as it does by default.

    *instructions* are the stable part of the prompt and *prompt* the part that changes with
    each call: OpenAI caches the prefix the calls of one *kind* share, and the
    ``prompt_cache_key`` keeps each kind's calls on the same cache. With *schema* the answer
    is held to that JSON schema (strict: every object closed, every property required).
    """
    text_format: dict[str, object] = (
        {"type": "json_schema", "name": kind, "schema": schema, "strict": True}
        if schema is not None
        else {"type": "json_object"}
    )
    body: dict[str, object] = {
        "model": model,
        "input": prompt,
        "text": {"format": text_format},
        "max_output_tokens": _MAX_OUTPUT_TOKENS,
        "prompt_cache_key": f"mediaman-{kind}",
    }
    if effort:
        body["reasoning"] = {"effort": effort}
    if instructions is not None:
        body["instructions"] = (
            f"{instructions}\n\nUse web search for current facts."
            if web_search_active
            else instructions
        )
    elif web_search_active:
        body["instructions"] = (
            "You are a media recommendation engine. Use web search for current facts. "
            "Return only valid JSON."
        )
    else:
        body["instructions"] = "You are a media recommendation engine. Return only valid JSON."
    if web_search_active:
        body["tools"] = [{"type": "web_search_preview"}]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    return body, headers


def _parse_response(data: Any) -> list[dict[str, object]] | None:
    """Extract the list of recommendation dicts from a Responses-API payload.

    The ``/v1/responses`` API rejects a top-level JSON array, so the model
    wraps our requested array inside an object. Our prompt asks for the
    wrapper key ``"items"``, but earlier model revisions chose ``"results"``
    or ``"recommendations"`` — fall back to "first list-valued field" so a
    single rename does not silently nuke every recommendation.

    Returns the list of dict items, or ``None`` if no extractable list was
    found (the caller raises OpenAIUnavailable).
    """
    content = ""
    for item in data.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    content = part.get("text", "")
                    break
    return items_from_text(content)


def items_from_text(content: str) -> list[dict[str, object]] | None:
    """The list of item dicts in a model's JSON answer *content*, None when it holds none.

    Raises ValueError when *content* is not JSON.
    """
    content = content.strip()
    # Defensive fallback: strip markdown code fences if the model ignored
    # the json_object format request and wrapped the output anyway.
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```\s*$", "", content)

    raw: object = json.loads(content)
    raw_items: object
    if isinstance(raw, list):
        raw_items = raw
    elif isinstance(raw, dict):
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raw_items = next(
                (v for v in raw.values() if isinstance(v, list)),
                None,
            )
    else:
        raw_items = None

    if not isinstance(raw_items, list):
        logger.warning(
            "The model's answer had no extractable list — top-level type was %s, "
            "keys=%r. Returning empty batch.",
            type(raw).__name__,
            list(raw.keys()) if isinstance(raw, dict) else None,
        )
        return None

    items = [i for i in raw_items if isinstance(i, dict)]
    if not items:
        logger.info("The model's answer held nothing usable in %d items", len(raw_items))
    return items


class _ItemReader:
    """The objects of the answer's list, each as soon as its closing brace has arrived."""

    def __init__(self) -> None:
        self._text = ""
        self._at = 0
        self._open: list[str] = []
        self._quoted = False
        self._escaped = False
        self._start = -1

    def feed(self, delta: str) -> list[dict[str, object]]:
        self._text += delta
        found: list[dict[str, object]] = []
        while self._at < len(self._text):
            char = self._text[self._at]
            if self._quoted:
                if self._escaped:
                    self._escaped = False
                elif char == "\\":
                    self._escaped = True
                elif char == '"':
                    self._quoted = False
            elif char == '"':
                self._quoted = True
            elif char in "{[":
                if char == "{" and self._in_list():
                    self._start = self._at
                self._open.append(char)
            elif char in "}]" and self._open:
                self._open.pop()
                if char == "}" and self._start >= 0 and self._in_list():
                    try:
                        item = json.loads(self._text[self._start : self._at + 1])
                    except ValueError:
                        item = None
                    if isinstance(item, dict):
                        found.append(item)
                    self._start = -1
            self._at += 1
        return found

    def _in_list(self) -> bool:
        """Whether what is open is the list of the answer: ``{"items": [`` or a bare ``[``."""
        return self._open in (["["], ["{", "["])


class _StreamEnded(ValueError):
    """The stream ended without a completed answer."""


# Characters to a token, low so that an estimate of a call cut off errs high on what it cost.
_CHARS_PER_TOKEN = 3
# Tokens a second a model may write, high so that the thinking of a call cut off, billed but
# never streamed, is not counted low.
_TOKENS_PER_SECOND = 200


class _Heard:
    """What a streamed call heard, for its usage when it ended without a completed answer."""

    def __init__(self) -> None:
        self.began = False
        self.chars = 0
        self.ended: object = None

    def usage(self, body: dict[str, object], seconds: float) -> Usage | None:
        """The usage the response that ended the stream gave, else one estimated from the
        request and the text received, or, where the model may have thought, from what it could
        have written in the *seconds* the call took, whichever is more, up to all it may write;
        None when nothing was heard, so nothing was billed."""
        if not self.began:
            return None
        if isinstance(self.ended, dict) and (
            given := _usage_of(self.ended.get("usage"), self.ended.get("output"))
        ):
            return given
        sent = len(str(body.get("instructions") or "")) + len(str(body.get("input") or ""))
        output = -(-self.chars // _CHARS_PER_TOKEN)
        reasoning = body.get("reasoning")
        if not (isinstance(reasoning, dict) and reasoning.get("effort") == "none"):
            written = int(max(0.0, seconds) * _TOKENS_PER_SECOND)
            output = max(output, min(written, _MAX_OUTPUT_TOKENS))
        return Usage(input=-(-sent // _CHARS_PER_TOKEN), output=output)


def _streamed(
    body: dict[str, object],
    headers: dict[str, str],
    on_item: Callable[[dict[str, object]], None],
    on_event: Callable[[], None] | None,
    so_far: _Heard,
) -> Any:
    """The completed response of a streamed call; *on_item* is given each item of the answer's
    list as soon as it has arrived, and *on_event* told of every event, whatever it holds.
    *so_far* is kept up with what was heard."""
    reader = _ItemReader()
    completed: list[Any] = []

    def heard(data: str) -> None:
        so_far.began = True
        if on_event is not None:
            on_event()
        # What is not an event, such as a closing "[DONE]" line, says nothing of the answer.
        try:
            event = json.loads(data)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "response.output_text.delta":
            delta = str(event.get("delta", ""))
            so_far.chars += len(delta)
            for item in reader.feed(delta):
                on_item(item)
        elif kind == "response.completed":
            completed.append(event.get("response"))
        elif kind in ("response.failed", "response.incomplete", "error"):
            so_far.ended = event.get("response")
            raise _StreamEnded(f"OpenAI ended the answer with {kind}")

    _OPENAI_CLIENT.post(
        "/v1/responses",
        headers=headers,
        json={**body, "stream": True},
        timeout=_CALL_TIMEOUT,
        on_event=heard,
    )
    if not completed:
        raise _StreamEnded("OpenAI's answer ended before it was complete")
    return completed[0]


def _usage_of(usage: object, output: object = None) -> Usage | None:
    """The Responses-API *usage*, its input counted without the tokens read from the cache,
    and the web searches of the answer's *output*."""
    if not isinstance(usage, dict):
        return None
    searches = sum(
        1
        for item in (output if isinstance(output, list) else [])
        if isinstance(item, dict) and item.get("type") == "web_search_call"
    )
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    cached = cached if isinstance(cached, int) else 0
    total = usage.get("input_tokens")
    output = usage.get("output_tokens")
    out_details = usage.get("output_tokens_details")
    reasoning = out_details.get("reasoning_tokens") if isinstance(out_details, dict) else None
    return Usage(
        input=max(0, (total if isinstance(total, int) else 0) - cached),
        output=output if isinstance(output, int) else 0,
        cache_read=cached,
        reasoning=reasoning if isinstance(reasoning, int) else None,
        web_searches=searches,
    )


class OpenAIUnavailable(Exception):
    """No answer came from OpenAI; *refused* when it refused the API key, or none is set."""

    def __init__(self, *, refused: bool = False) -> None:
        super().__init__("OpenAI refused the API key" if refused else "OpenAI gave no answer")
        self.refused = refused


def _digest(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def key_refused(conn: sqlite3.Connection | None, secret_key: str | None = None) -> bool:
    """Whether OpenAI refused the API key now set when it was last sent, within the hour."""
    # The key is read, and so decrypted, only when there is a refusal to match it with.
    if _refused_key is None or monotonic() - _refused_at >= _REFUSAL_SECONDS:
        return False
    try:
        api_key = get_openai_key(conn, secret_key)
    except ValueError:
        return False
    return _refused_key == _digest(api_key)


def clear_refusal(api_key: str) -> None:
    """Forget a refusal of *api_key*, once OpenAI has taken it."""
    global _refused_key
    if _refused_key == _digest(api_key):
        _refused_key = None


def _log_error(exc: Exception) -> None:
    """One plain line for what OpenAI or the network did; a traceback only for the rest."""
    if isinstance(exc, SafeHTTPError):
        if exc.status_code == 401:
            logger.warning("OpenAI API key rejected (401) — check settings")
        else:
            logger.warning("OpenAI API returned HTTP error: %s", exc)
    elif isinstance(exc, requests.Timeout):
        logger.warning("OpenAI API call timed out")
    elif isinstance(exc, requests.RequestException):
        logger.warning("OpenAI API network error: %s", exc)
    elif isinstance(exc, _StreamEnded):
        logger.warning("%s", exc)
    elif isinstance(exc, json.JSONDecodeError):
        logger.warning("OpenAI's answer was not valid JSON: %s", exc)
    else:
        logger.exception("Failed to parse OpenAI response: %s", exc)


def read_timeout(
    kind: str, read_seconds: float | None, seconds: float | None
) -> tuple[float, float]:
    """How long a call not streamed waits: a main job's never less than usual, however little
    *read_seconds* asks for; and none longer than *seconds*, where it is given."""
    connect, read = (
        (_MAIN_TIMEOUT[0], max(_MAIN_TIMEOUT[1], read_seconds or 0.0))
        if kind in MAIN_JOBS
        else _CALL_TIMEOUT
    )
    return (connect, read if seconds is None else min(read, seconds))


def ask_openai(
    prompt: str,
    conn: sqlite3.Connection | None,
    use_web_search: bool = False,
    *,
    secret_key: str | None = None,
    kind: str = "picks",
    effort: str | None = None,
    on_item: Callable[[dict[str, object]], None] | None = None,
    on_event: Callable[[], None] | None = None,
    instructions: str | None = None,
    schema: dict[str, object] | None = None,
    read_seconds: float | None = None,
    seconds: float | None = None,
) -> list[dict[str, object]]:
    """Send a prompt to the Responses API and parse the JSON array response.

    *kind* names the call in the log lines each call leaves; a call for picks or research goes
    to the main model and any other to the search model. *effort*, when given, is brought to
    the nearest level the model takes. *instructions* and *schema* are as ``_build_request``
    takes them. *read_seconds* lets a main job wait longer than usual for an answer not
    streamed, and *seconds* holds any call not streamed to that wait at most. *effort* is the
    model's reasoning
    effort, its default when None. With *on_item* the answer is streamed, and *on_item* is
    given each item as soon as it has arrived, before the whole answer is read, and *on_event* is called at every event of the stream,
    so it may raise to end the call early; with web
    search active nothing is given before the whole answer has been checked.

    The web_search_preview tool is included only when *use_web_search* is True and the
    openai_web_search_enabled setting is on; it is gated because web pages are an
    indirect-prompt-injection surface. *use_web_search* defaults to False so callers
    must opt in alongside the operator setting.

    An empty list is an answer that held nothing. Raises OpenAIUnavailable when no answer
    came: the key was refused or is not set, OpenAI could not be reached or answered in a
    shape that cannot be read, or, with web search active, a title looked adversarial (the
    whole batch is then rejected; a title that holds a domain is left out alone).
    """
    global _refused_key, _refused_at
    try:
        api_key = get_openai_key(conn, secret_key)
    except ValueError:
        logger.info("OpenAI skipped — no API key is set")
        raise OpenAIUnavailable(refused=True) from None

    web_search_active = use_web_search and is_web_search_enabled(conn)
    model = get_openai_model(conn) if kind in MAIN_JOBS else get_search_model(conn)
    if effort:
        effort = clamp_effort(model, effort)

    started = monotonic()
    usage: object = None
    output: object = None
    so_far = _Heard()
    body: dict[str, object] = {}
    try:
        body, headers = _build_request(
            prompt,
            model,
            api_key,
            web_search_active,
            effort,
            kind=kind,
            instructions=instructions,
            schema=schema,
        )
        if on_item is not None and not web_search_active:
            data = _streamed(body, headers, on_item, on_event, so_far)
        else:
            data = _OPENAI_CLIENT.post(
                "/v1/responses",
                headers=headers,
                json=body,
                timeout=read_timeout(kind, read_seconds, seconds),
            ).json()
        _refused_key = None
        usage = data.get("usage")
        output = data.get("output")
        items = _parse_response(data)
    except (
        SafeHTTPError,
        requests.Timeout,
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        _log_error(exc)
        refused = isinstance(exc, SafeHTTPError) and exc.status_code == 401
        if refused:
            _refused_key = _digest(api_key)
            _refused_at = monotonic()
        raise OpenAIUnavailable(refused=refused) from exc
    finally:
        seconds = monotonic() - started
        used = _usage_of(usage, output) or so_far.usage(body, seconds)
        log_usage(kind, "openai", model, seconds, used, conn)
    if items is None:
        raise OpenAIUnavailable

    return screen_web_items(items) if web_search_active else items


def screen_web_items(items: list[dict[str, object]]) -> list[dict[str, object]]:
    """*items* of an answer that searched the web, without the titles that hold a domain.

    Raises OpenAIUnavailable when any title looks adversarial.
    """
    # Conservative security choice: reject the entire batch on any hostile
    # title rather than filtering per-item. A single adversarial title
    # indicates the web-search path may have been manipulated, so the entire
    # result set is untrusted. A title that only has the shape of a domain
    # ("Mr.Robot") is the one that is dropped.
    for item in items:
        title = str(item.get("title", ""))
        if _title_hostile(title):
            logger.error(
                "openai.web_search.batch_rejected title=%r — "
                "title failed safety check; entire batch discarded",
                title,
            )
            raise OpenAIUnavailable
    return [i for i in items if not holds_domain(str(i.get("title", "")))]
