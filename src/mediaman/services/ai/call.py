"""The one door to the AI: ``ask`` sends a job to the provider the settings choose."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from typing import Literal

from mediaman.core.time import now_utc
from mediaman.services.ai import claude
from mediaman.services.ai.budget import AIPaused, paused_until
from mediaman.services.ai.claude import ask_claude
from mediaman.services.ai.models import EFFORT_DEFAULTS, EFFORT_LEVELS
from mediaman.services.openai import client as openai_client
from mediaman.services.openai.client import OpenAIUnavailable, ask_openai, is_web_search_enabled

#: What a call is for. picks: recommendations; research: recommendations from a web search;
#: answer: search's answer in a person's own words, streamed; phrases: search's suggestions;
#: portrait: what one person's taste is, from their whole history.
Job = Literal["picks", "research", "answer", "phrases", "portrait"]

#: Whether the chosen provider's key can be sent: "ok", "no_key" when none is set, or
#: "refused" when the provider refused the key now set.
KeyState = Literal["ok", "no_key", "refused"]

logger = logging.getLogger(__name__)

# A call is not begun with less time than this left, as no answer could come in it.
_LEAST_CALL_SECONDS = 30.0

#: Raised when no answer came, whichever provider was asked; *refused* when the key was
#: refused or none is set.
AIUnavailable = OpenAIUnavailable

PROVIDERS = ("openai", "anthropic")
#: Each provider as people know it, for what they are told.
PROVIDER_NAMES = {"openai": "OpenAI", "anthropic": "Claude"}
DEFAULT_PROVIDER = "openai"

# Each provider's setting of each job's thinking effort, so a switch of provider keeps the
# effort chosen for each; the OpenAI ones were the only ones once and keep their names.
_EFFORT_SETTINGS: dict[str, dict[str, str]] = {
    "openai": {"picks": "ai_picks_effort", "search": "ai_search_effort"},
    "anthropic": {"picks": "anthropic_picks_effort", "search": "anthropic_search_effort"},
}


def get_provider(conn: sqlite3.Connection | None) -> str:
    """The provider the settings choose; OpenAI when none, or one not offered, is stored."""
    if conn is None:
        return DEFAULT_PROVIDER
    from mediaman.services.infra import get_string_setting

    provider = get_string_setting(conn, "ai_provider", default=DEFAULT_PROVIDER)
    return provider if provider in PROVIDERS else DEFAULT_PROVIDER


def provider_name(conn: sqlite3.Connection | None) -> str:
    """The chosen provider as people know it, for what they are told."""
    return PROVIDER_NAMES[get_provider(conn)]


def longest_wait(conn: sqlite3.Connection | None, job: Job, read_seconds: float | None) -> float:
    """The longest a call for *job*, asked with *read_seconds*, may go on with the provider the
    settings choose: a Claude call streams until its deadline, an OpenAI one waits its read
    timeout."""
    if get_provider(conn) == "anthropic":
        return claude.DEADLINE_SECONDS
    return openai_client.read_timeout(job, read_seconds, None)[1]


def key_state(conn: sqlite3.Connection | None, secret_key: str | None = None) -> KeyState:
    """Whether the chosen provider's key can be sent. A refusal is of the key it was given
    for, within the hour, so a new key saved is sent again."""
    if get_provider(conn) == "anthropic":
        get_key, refused = claude.get_anthropic_key, claude.key_refused
    else:
        get_key, refused = openai_client.get_openai_key, openai_client.key_refused
    try:
        get_key(conn, secret_key)
    except ValueError:
        return "no_key"
    return "refused" if refused(conn, secret_key) else "ok"


def get_effort(conn: sqlite3.Connection | None, job: str, provider: str = DEFAULT_PROVIDER) -> str:
    """The thinking effort *provider* has saved for *job*; the job's default when none, or
    one not known, is. Picks, research and portrait share a setting, as do answer and phrases."""
    pair = "picks" if job in openai_client.MAIN_JOBS else "search"
    default = EFFORT_DEFAULTS[pair]
    if conn is None:
        return default
    from mediaman.services.infra import get_string_setting

    level = get_string_setting(conn, _EFFORT_SETTINGS[provider][pair], default=default)
    return level if level in EFFORT_LEVELS else default


def ask(
    job: Job,
    instructions: str,
    prompt: str,
    conn: sqlite3.Connection | None,
    *,
    secret_key: str | None = None,
    schema: dict[str, object] | None = None,
    web_search: bool = False,
    on_item: Callable[[dict[str, object]], None] | None = None,
    on_event: Callable[[], None] | None = None,
    read_seconds: float | None = None,
    time_left: Callable[[], float] | None = None,
) -> list[dict[str, object]]:
    """Ask the chosen provider's model for *job* and return the items of its JSON answer.

    *instructions* is the part of the prompt that is the same on every call of the job, sent
    first so the provider caches it; keep anything that changes out of it. *prompt* is the
    part that changes with each call. With *schema* the answer is held to that JSON schema,
    which must be strict: every object closes with ``"additionalProperties": false`` and
    lists all its properties as required. The answer is an object whose ``items`` list is
    returned.

    *web_search* asks for the web-search tool; it is used only when the web-search setting
    is on too, since web pages can carry instructions to the model. With *on_item* and no
    web search the answer is streamed: *on_item* is given each item as soon as it arrives,
    and *on_event* is called at every event of the stream, so it may raise to end the call.

    *read_seconds* lets a call that is not streamed wait longer than usual for its answer; a
    streamed one waits on its events, so it needs no more. *time_left* says how many seconds
    the work this call is part of has left: the call takes no longer, and is not sent with
    under half a minute left.

    The model thinks as hard as the job's effort setting says, brought to the nearest level
    the model takes.

    Raises AIPaused, a kind of AIUnavailable, without asking, once the month's spending cap
    is reached; otherwise AIUnavailable when no answer came: see ``ask_openai`` and
    ``ask_claude``.
    """
    if conn is not None and (until := paused_until(conn, now_utc())):
        raise AIPaused(until)
    seconds = time_left() if time_left is not None else None
    if seconds is not None and seconds < _LEAST_CALL_SECONDS:
        logger.info("No call made for %s: %.0f s were left for it", job, max(seconds, 0.0))
        raise AIUnavailable
    web_search_active = web_search and is_web_search_enabled(conn)
    provider = get_provider(conn)
    effort = get_effort(conn, job, provider)
    if provider == "anthropic":
        return ask_claude(
            job,
            instructions,
            prompt,
            conn,
            secret_key=secret_key,
            effort=effort,
            schema=schema,
            web_search=web_search_active,
            on_item=on_item,
            on_event=on_event,
            seconds=seconds,
        )
    return ask_openai(
        prompt,
        conn,
        web_search_active,
        secret_key=secret_key,
        kind=job,
        effort=effort,
        on_item=on_item,
        on_event=on_event,
        instructions=instructions,
        schema=schema,
        read_seconds=read_seconds,
        seconds=seconds,
    )
