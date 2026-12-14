"""What each call to the model sends: a job, a strict schema, and instructions that are the
same on every call, so the provider can cache them, with what changes left to the prompt."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.services.openai.recommendations import mix, prompts
from mediaman.services.openai.search_assist import answers, phrases
from mediaman.services.openai.search_assist.answers import Question
from mediaman.services.openai.search_assist.taste import Taste

SCHEMAS = {
    "shared picks": prompts._SHARED_SCHEMA,
    "personal picks": prompts._PERSONAL_SCHEMA,
    "shared mix": mix.SHARED_SCHEMA,
    "personal mix": mix.PERSONAL_SCHEMA,
    "answer": answers.SCHEMA,
    "phrases": phrases.SCHEMA,
}


def _strict_faults(schema: object, at: str = "$") -> list[str]:
    """Where *schema* is not strict: an object not closed, or a property not required."""
    if isinstance(schema, list):
        return [f for n, s in enumerate(schema) for f in _strict_faults(s, f"{at}[{n}]")]
    if not isinstance(schema, dict):
        return []
    faults = []
    if schema.get("type") == "object":
        if schema.get("additionalProperties") is not False:
            faults.append(f"{at} is open")
        if set(schema.get("required", [])) != set(schema.get("properties", {})):
            faults.append(f"{at} leaves a property optional")
    return faults + [f for k, v in schema.items() for f in _strict_faults(v, f"{at}.{k}")]


@pytest.mark.parametrize("schema", SCHEMAS.values(), ids=SCHEMAS.keys())
def test_every_schema_is_strict(schema):
    assert _strict_faults(schema) == []
    assert schema["properties"]["items"]["type"] == "array"


@pytest.fixture
def calls(monkeypatch):
    """Every call to the model, as the arguments it was given; each is answered with nothing."""
    sent: list[dict] = []

    def ask(job, instructions, prompt, conn, **kwargs):
        sent.append({"job": job, "instructions": instructions, "prompt": prompt, **kwargs})
        return []

    for module in (prompts, mix, answers, phrases):
        monkeypatch.setattr(module, "ask", ask)
    return sent


def _person(*titles):
    return prompts.make_portrait(
        [{"title": t, "type": "movie", "note": "finished"} for t in titles],
        [{"title": titles[0], "type": "movie", "stars": 5}],
        [f"Earlier {titles[0]}"],
        searches=[f"films like {titles[0]}"],
    )


def _trending(monkeypatch, day, previous, web):
    monkeypatch.setattr(prompts, "is_web_search_enabled", lambda _conn: web)
    monkeypatch.setattr(prompts, "now_utc", lambda: datetime(2026, 11, day, 12, tzinfo=UTC))
    prompts.generate_trending(None, previous)


def _picks(*titles):
    return [
        {"title": t, "media_type": "movie", "reason": "", "because_of": [], "year": 2001}
        for t in titles
    ]


def _answer(text, liked):
    answers.make_answer(
        None,
        None,
        Question(text=text),
        lambda: Taste(liked=[liked], played=[liked]),
        secret_key="k",
        stopped=lambda: False,
    )


CALLS = {
    "shared picks, web": (
        "research",
        prompts._SHARED_SCHEMA,
        lambda mp: _trending(mp, 3, ["Quillon Bay"], True),
        lambda mp: _trending(mp, 25, ["Marrow Lane"], True),
    ),
    "shared picks, no web": (
        "research",
        prompts._SHARED_SCHEMA,
        lambda mp: _trending(mp, 3, ["Quillon Bay"], False),
        lambda mp: _trending(mp, 25, ["Marrow Lane"], False),
    ),
    "personal picks": (
        "picks",
        prompts._PERSONAL_SCHEMA,
        lambda mp: prompts.generate_personal(None, _person("Quillon Bay", "Fenwick")),
        lambda mp: prompts.generate_personal(None, _person("Marrow Lane")),
    ),
    "shared mix": (
        "picks",
        mix.SHARED_SCHEMA,
        lambda mp: mix.choose_mix(_picks("Quillon Bay", "Fenwick", "Osk"), 2, None),
        lambda mp: mix.choose_mix(_picks("Marrow Lane", "Tidewell"), 1, None),
    ),
    "personal mix": (
        "picks",
        mix.PERSONAL_SCHEMA,
        lambda mp: mix.choose_mix(
            _picks("Osk", "Tidewell", "Brack"), 2, None, portrait=_person("Quillon Bay")
        ),
        lambda mp: mix.choose_mix(
            _picks("Hesper", "Lune"), 1, None, portrait=_person("Marrow Lane")
        ),
    ),
    "answer": (
        "answer",
        answers.SCHEMA,
        lambda mp: _answer("a heist like Quillon Bay", "Quillon Bay"),
        lambda mp: _answer("something quiet for us", "Marrow Lane"),
    ),
    "phrases": (
        "phrases",
        phrases.SCHEMA,
        lambda mp: phrases.make_phrases(
            None, Taste(searches=["Quillon Bay"], liked=["Osk"]), secret_key="k"
        ),
        lambda mp: phrases.make_phrases(None, Taste(played=["Marrow Lane"]), secret_key="k"),
    ),
}


@pytest.mark.parametrize(("job", "schema", "first", "second"), CALLS.values(), ids=CALLS.keys())
def test_each_call_sends_its_job_and_schema_and_instructions_that_never_change(
    calls, monkeypatch, job, schema, first, second
):
    first(monkeypatch)
    second(monkeypatch)

    one, two = calls
    assert (one["job"], one["schema"], two["job"], two["schema"]) == (job, schema, job, schema)
    assert one["instructions"] == two["instructions"]
    for volatile in ("Quillon Bay", "Marrow Lane", "2026", "November"):
        assert volatile not in one["instructions"]
    assert "Quillon Bay" in one["prompt"] and "Marrow Lane" in two["prompt"]
    assert one["instructions"].startswith(prompts.ROLE)
