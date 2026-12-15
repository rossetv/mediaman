"""The search phrases made for one person, as many as an admin set."""

from __future__ import annotations

import sqlite3

from mediaman.services.ai.call import AIUnavailable, ask
from mediaman.services.ai.options import option
from mediaman.services.openai.recommendations.prompts import ROLE, STRING, closed, items_schema

from .taste import Taste, checked_line, data_block

#: Shown to someone without phrases of their own.
FIXED_PHRASES = ("popular action movies", "popular comedy movies", "top rated sci-fi")
# Fewer good ones than this is no better than the fixed ones, unless fewer were wanted.
_MIN_PHRASES = 3
_MAX_LEN = 60


def instructions(wanted: int) -> str:
    """What every call for *wanted* phrases is told; the person's taste comes after it."""
    return f"""{ROLE}

Write {wanted + 2} short search phrases this person might like to try next.
- Each is 2 to 8 words, lower case but for names, with no quotes and no full stop.
- Each is a different idea: a mood, a maker, a premise, a length, a place, a twist on a genre.
- Build on what they played, liked and searched for. Never repeat a search word for word.
- Nothing like what is under "disliked".
- Never mention age, sex, family, beliefs or health. No adult themes.
Return one JSON object and nothing else: {{"items":[{{"phrase":"..."}}]}}"""


SCHEMA = items_schema(closed({"phrase": STRING}))


def make_phrases(conn: sqlite3.Connection, taste: Taste, *, secret_key: str) -> list[str]:
    """As many phrases from *taste* as an admin set; [] when the model gave too few that may be
    shown, and with none set, without asking it."""
    wanted = option(conn, "ai_phrases")
    if not wanted:
        return []
    prompt = data_block({**taste.fields()})
    try:
        items = ask(
            "phrases", instructions(wanted), prompt, conn, secret_key=secret_key, schema=SCHEMA
        )
    except AIUnavailable:
        items = []
    searched = {s.casefold() for s in taste.searches}
    found: dict[str, str] = {}
    for item in items:
        phrase = checked_line(item.get("phrase"), _MAX_LEN)
        if phrase and len(phrase.split()) >= 2 and phrase.casefold() not in searched:
            found.setdefault(phrase.casefold(), phrase)
    return list(found.values())[:wanted] if len(found) >= min(wanted, _MIN_PHRASES) else []
