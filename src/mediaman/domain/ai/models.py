"""The models each AI provider offers, most capable first, as the settings page shows them
and the cost estimate prices them.

Everything here is as the providers publish it, but for ``picks_output``, measured or scaled on
this server; a value they do not publish is None. Prices are standard-tier US dollars per million
tokens, for prompts of ordinary length.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass

logger = logging.getLogger(__name__)

#: Every level of thinking effort either provider takes, least first.
EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")

_LOW_TO_MAX = EFFORT_LEVELS[1:]


@dataclass(frozen=True)
class Model:
    """A model the settings offer."""

    id: str
    label: str
    best_for: str
    # The provider's own words for how fast it answers, next to its other models.
    speed: str | None
    reasoning: str | None
    context_window: int
    web_search: bool
    input: float | None
    output: float | None
    cache_read: float | None
    # The levels of thinking effort it takes, least first.
    efforts: tuple[str, ...]
    # The tokens the first call of a run of picks writes at medium effort with 30 asked for, thinking
    # and all, for the cost estimate: Claude Opus 5.5's as measured, the others' in proportion to it.
    picks_output: int
    # Anthropic re-runs a declined request on another model only for these.
    fallbacks: bool = False


OPENAI: tuple[Model, ...] = (
    Model(
        id="gpt-6.3-astra",
        label="GPT-6.3 Astra",
        best_for="The flagship, for the hardest work",
        speed=None,
        reasoning="State-of-the-art",
        context_window=1_050_000,
        web_search=True,
        input=8.00,
        output=40.00,
        cache_read=0.40,
        efforts=_LOW_TO_MAX,
        picks_output=24_000,
    ),
    Model(
        id="gpt-6.2-sol",
        label="GPT-6.2 Sol",
        best_for="Everyday work, balancing intelligence and cost",
        speed=None,
        reasoning=None,
        context_window=1_050_000,
        web_search=True,
        input=2.00,
        output=10.00,
        cache_read=0.10,
        efforts=_LOW_TO_MAX,
        picks_output=8_100,
    ),
    Model(
        id="gpt-6.1-terra",
        label="GPT-6.1 Terra",
        best_for="Fast, efficient work and clear, natural writing",
        speed="Fast",
        reasoning=None,
        context_window=1_050_000,
        web_search=True,
        input=1.00,
        output=5.00,
        cache_read=0.05,
        efforts=EFFORT_LEVELS,
        picks_output=6_950,
    ),
    Model(
        id="gpt-6-luna",
        label="GPT-6 Luna",
        best_for="Focused, high-volume tasks at the lowest cost",
        speed=None,
        reasoning=None,
        context_window=1_050_000,
        web_search=True,
        input=0.10,
        output=0.50,
        cache_read=0.01,
        efforts=EFFORT_LEVELS,
        picks_output=6_200,
    ),
)

ANTHROPIC: tuple[Model, ...] = (
    Model(
        id="claude-fable-5-2",
        label="Claude Fable 5.2",
        best_for="Demanding reasoning and long, many-step work",
        speed="Moderate",
        reasoning=None,
        context_window=1_000_000,
        web_search=True,
        input=8.00,
        output=40.00,
        cache_read=0.20,
        efforts=_LOW_TO_MAX,
        picks_output=24_000,
        fallbacks=True,
    ),
    Model(
        id="claude-opus-5-5",
        label="Claude Opus 5.5",
        best_for="Long-running coding and knowledge work",
        speed="Moderate",
        reasoning=None,
        context_window=1_000_000,
        web_search=True,
        input=4.00,
        output=20.00,
        cache_read=0.20,
        efforts=_LOW_TO_MAX,
        picks_output=20_000,
        fallbacks=True,
    ),
    Model(
        id="claude-sonnet-5-5",
        label="Claude Sonnet 5.5",
        best_for="The best mix of speed and intelligence",
        speed="Fast",
        reasoning=None,
        context_window=1_000_000,
        web_search=True,
        input=2.00,
        output=10.00,
        cache_read=0.10,
        efforts=_LOW_TO_MAX,
        picks_output=8_100,
        fallbacks=True,
    ),
    Model(
        id="claude-haiku-5-5",
        label="Claude Haiku 5.5",
        best_for="High-volume tasks where speed matters most",
        speed="Fastest",
        reasoning=None,
        context_window=1_000_000,
        web_search=True,
        input=0.10,
        output=0.50,
        cache_read=0.01,
        efforts=_LOW_TO_MAX,
        picks_output=6_200,
    ),
)

#: The ids the settings accept, in the order they are offered.
OPENAI_MODELS: tuple[str, ...] = tuple(m.id for m in OPENAI)
ANTHROPIC_MODELS: tuple[str, ...] = tuple(m.id for m in ANTHROPIC)


# Models a provider has since replaced under the same name; a saved choice reads as its successor.
_SUCCEEDED = {"gpt-6.2-astra": "gpt-6.3-astra"}


def current_model(model: str) -> str:
    """*model*, or the model that replaced it when a saved choice is an old one."""
    return _SUCCEEDED.get(model, model)


def _model(models: tuple[Model, ...], model_id: str) -> str:
    """*model_id*, checked to be in *models*, so a default cannot name a model not offered."""
    return next(m.id for m in models if m.id == model_id)


# Also used when a stored choice is no longer offered, so an install that saved a retired
# model keeps working instead of sending a model its provider has dropped.
OPENAI_DEFAULT = _model(OPENAI, "gpt-6.2-sol")
# The fast model, for search, where a person waits on the answer.
OPENAI_SEARCH_DEFAULT = _model(OPENAI, "gpt-6.1-terra")
ANTHROPIC_DEFAULT = _model(ANTHROPIC, "claude-sonnet-5-5")
ANTHROPIC_SEARCH_DEFAULT = _model(ANTHROPIC, "claude-haiku-5-5")

#: The thinking effort of each pair of jobs when none is saved: recommendations (picks and
#: portrait) are worth thinking over; a person waits on search (answer and phrases).
EFFORT_DEFAULTS = {"picks": "medium", "search": "low"}

# A five-minute cache write costs a quarter more than the same tokens read fresh.
CACHE_WRITE_FACTOR = 1.25


def clamp_effort(model_id: str, level: str) -> str:
    """*level*, or the nearest level the model takes when it does not take *level*; the
    lower of two as near. A model not offered gets *level* as it is."""
    model = find(model_id)
    if model is None or level in model.efforts or level not in EFFORT_LEVELS:
        return level
    wanted = EFFORT_LEVELS.index(level)
    # min keeps the first of two as near, and the levels run least first.
    clamped = min(model.efforts, key=lambda e: abs(EFFORT_LEVELS.index(e) - wanted))
    logger.info("AI effort %s is not taken by %s; using %s", level, model_id, clamped)
    return clamped


def find(model_id: str) -> Model | None:
    """The model of *model_id* from either list, None for one neither offers."""
    return next((m for m in OPENAI + ANTHROPIC if m.id == model_id), None)


def catalogue() -> dict[str, dict[str, object]]:
    """Each provider's models as the settings page lists them, most capable first, with the
    model and effort each pair of jobs takes when none is saved. A model is recommended for
    the jobs it is the default of."""
    defaults = {
        "openai": {"picks": OPENAI_DEFAULT, "search": OPENAI_SEARCH_DEFAULT},
        "anthropic": {"picks": ANTHROPIC_DEFAULT, "search": ANTHROPIC_SEARCH_DEFAULT},
    }
    out: dict[str, dict[str, object]] = {}
    for provider, models in (("openai", OPENAI), ("anthropic", ANTHROPIC)):
        chosen = defaults[provider]
        out[provider] = {
            "defaults": {
                job: {"model": model, "effort": EFFORT_DEFAULTS[job]}
                for job, model in chosen.items()
            },
            "models": [
                {
                    **asdict(m),
                    "efforts": list(m.efforts),
                    "recommended_for": [job for job, model in chosen.items() if model == m.id],
                }
                for m in models
            ],
        }
    return out
