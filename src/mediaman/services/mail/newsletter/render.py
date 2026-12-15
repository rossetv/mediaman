"""Jinja2 environment, size fitting and subject-line rendering for the newsletter."""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from ._types import ComingItem, EvictedNewsletterItem, NewsletterRecItem, NewTitleItem

if TYPE_CHECKING:
    from jinja2 import Template

logger = logging.getLogger(__name__)

# Lazy Jinja2 environment — built once on the first call to send_newsletter,
# not at module import time.  This avoids touching the filesystem during
# import (beneficial for tests and CLI subcommands that never send mail) while
# still sharing the compiled environment across all subsequent calls.
_TEMPLATE_DIR = Path(__file__).parent / "templates"

try:
    from jinja2 import Environment, FileSystemLoader
    from jinja2 import TemplateError as _TemplateError
except ImportError:  # pragma: no cover
    Environment = None  # type: ignore[assignment,misc]
    FileSystemLoader = None  # type: ignore[assignment,misc]
    _TemplateError = Exception  # type: ignore[assignment,misc]

# Shared environment rebuilt only once per process lifetime.
# The lock prevents a data race when the scheduler and FastAPI thread-pool
# both call send_newsletter concurrently and each see _JINJA_ENV is None.
_JINJA_ENV: Environment | None = None
_JINJA_ENV_LOCK = threading.Lock()


def _get_jinja_env() -> Environment | None:
    """Return the shared Jinja2 environment, built on first call, or None when Jinja2 or
    the template directory is unavailable so callers can degrade.
    """
    global _JINJA_ENV
    # Fast path — no lock needed for the read once the env is built.
    if _JINJA_ENV is not None:
        return _JINJA_ENV
    with _JINJA_ENV_LOCK:
        # Re-check inside the lock to avoid double-init if two threads
        # raced past the fast-path check above.
        if _JINJA_ENV is not None:
            return _JINJA_ENV
        if Environment is None:  # pragma: no cover
            return None
        try:
            _JINJA_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATE_DIR)), autoescape=True)
        except (FileNotFoundError, _TemplateError):  # pragma: no cover
            logger.exception("Jinja2 environment could not be initialised")
            return None
    return _JINJA_ENV


# Gmail cuts a mail at 102 KB, and the unsubscribe link is at its end.
_MAX_BYTES = 102_000
# What a provider that tracks clicks (Mailgun, SES) adds to each link.
_TRACKING_BYTES = 300

_MAX_TITLE = 200


def _shown_title(title: str) -> str:
    return title if len(title) <= _MAX_TITLE else title[: _MAX_TITLE - 1].rstrip() + "…"


def _fits(html: str) -> bool:
    return len(html.encode()) + html.count("<a ") * _TRACKING_BYTES <= _MAX_BYTES


def render_to_fit(
    template: Template,
    *,
    new_items: list[NewTitleItem],
    evicted_items: list[EvictedNewsletterItem],
    this_week_items: list[NewsletterRecItem],
    coming_items: list[ComingItem],
    **context: object,
) -> str:
    """Render the mail small enough that no client cuts it short.

    When it is too long the picks go first, then the coming titles, then the evicted ones from
    the oldest, each given up as a count with a link on to mediaman. A title too long to read
    is cut, so that it takes no other's place.
    """
    new_items = [{**i, "title": _shown_title(i["title"])} for i in new_items]
    evicted_items = [{**i, "title": _shown_title(i["title"])} for i in evicted_items]
    this_week_items = [{**i, "title": _shown_title(i["title"])} for i in this_week_items]
    coming_items = [{**i, "title": _shown_title(i["title"])} for i in coming_items]

    def render(picks: int, coming: int, gone: int) -> str:
        by_category: dict[str, int] = {}
        shown_picks = []
        for pick in this_week_items:
            by_category[pick["category"]] = by_category.get(pick["category"], 0) + 1
            if by_category[pick["category"]] <= picks:
                shown_picks.append(pick)
        return template.render(
            new_items=new_items,
            this_week_items=shown_picks,
            unlisted_picks=len(this_week_items) - len(shown_picks),
            coming_items=coming_items[:coming],
            evicted_items=evicted_items[:gone],
            unlisted_evicted=len(evicted_items[gone:]),
            **context,
        )

    every = max(len(this_week_items), len(evicted_items), len(coming_items))
    html = ""
    for picks, coming, gone in (
        (every, every, every),
        (3, every, every),
        (0, every, every),
        (0, 0, every),
        (0, 0, 12),
        (0, 0, 6),
        (0, 0, 3),
        (0, 0, 0),
    ):
        html = render(picks, coming, gone)
        if _fits(html):
            break
    return html


_CONTROL_RUN = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def _build_subject(new_items: list[NewTitleItem], more_new: int) -> str:
    """Names what is new: the first title, then how many more; the plain name when nothing is."""
    if not new_items:
        return "This week on mediaman"
    rest = len(new_items) + more_new - 1
    # A line break or other control character in a title would make the header unsendable.
    title = " ".join(_CONTROL_RUN.sub(" ", new_items[0]["title"]).split())
    return f"New this week: {title}" + (f" and {rest} more" if rest else "")
