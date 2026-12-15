"""Templates made in a test, with the globals the app gives its own."""

from __future__ import annotations

from mediaman.services.ai.models import catalogue
from mediaman.services.ai.options import OPTIONS


def with_app_globals[T](templates: T) -> T:
    """*templates* (a Jinja2Templates or a jinja2 Environment) with the AI models the pages list
    and the AI options' defaults and ranges."""
    env = getattr(templates, "env", templates)
    env.globals["ai_models"] = catalogue()  # type: ignore[attr-defined]
    env.globals["ai_options"] = OPTIONS  # type: ignore[attr-defined]
    return templates
