"""``@rate_limit`` decorator for FastAPI route handlers.

Lives in ``web/`` because the decorator
is inherently FastAPI-coupled: it extracts the ``Request`` object from the
handler's arguments and calls ``mediaman.web.responses.respond_err`` to
return a 429 JSON response.  Placing it in ``platform/`` would break the
rule that platform may not import from ``web/``.

The non-FastAPI building blocks (``RateLimiter``,
``get_client_ip``) remain in `mediaman.platform.rate_limit` where they
can be used without any web-layer dependency.

Wraps an endpoint function so that a limiter check runs before the
handler body, returning a 429 response immediately when throttled.  This
eliminates the repetitive boilerplate:

    if not _SOME_LIMITER.check(actor):
        logger.warning(...)
        return respond_err("too_many_requests", status=429, ...)

Usage
-----
::

    @router.post("/api/something")
    @rate_limit(_MY_LIMITER)
    def my_handler(request: Request, admin: str = Depends(get_current_admin)) -> Response:
        ...

The wrapped function takes a ``request: Request`` and the signed-in person as
``username`` or ``admin``; the limit is keyed on that person.

Logging
-------
Throttle events are logged at WARNING level as::

    rate_limit.throttled scope=actor actor=<actor>

Every throttle uses this one canonical shape, so log aggregators can
filter on it uniformly.
"""

from __future__ import annotations

import functools
import inspect
import logging
import math
from collections.abc import Callable
from typing import Any

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.platform.rate_limit.limiters import RateLimiter
from mediaman.web.responses import respond_err

logger = logging.getLogger(__name__)


def _wait(seconds: int) -> str:
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return "a minute" if minutes <= 1 else f"{minutes} minutes"
    hours = math.ceil(minutes / 60)
    return "an hour" if hours == 1 else f"{hours} hours"


def refusal(limiter: RateLimiter, key: str) -> str:
    """What *key*, refused by *limiter*, is told: how long to wait, and whether it is the day's
    limit or a burst that was too much."""
    wait = _wait(limiter.retry_after(key))
    if limiter.day_spent(key):
        return f"That’s the most for one day. Try again in {wait}."
    return f"That’s a lot at once. Wait {wait}, then try again."


# rationale: every ``Any`` in this decorator is intentional structural
# typing.  ``rate_limit`` wraps arbitrary FastAPI route handlers whose
# signatures vary per route — kwargs include the Depends-resolved
# ``username`` or ``admin`` (str), the ``request`` (Request), the handler's pydantic
# body, path parameters, and so on.  A tighter type for ``*args``,
# ``**kwargs``, or the wrapped function would force every decorated
# handler to share one signature, which would in turn force every route
# to thread its true arguments through a ``**kwargs`` bag — strictly
# worse than the current ``Any`` boundary.  The return value of the
# wrapped function is also handler-dependent (JSONResponse, Response,
# HTMLResponse, ...), so the outer return type stays ``Any`` for the
# same reason.
def rate_limit(limiter: RateLimiter) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorate a FastAPI route handler with an inline rate-limit check.

    The limit is keyed on the signed-in person: the ``username`` parameter
    (``Depends(get_current_user)``) or, on admin-only routes, the ``admin``
    parameter (``Depends(get_current_admin)``).

    Raises:
        ValueError: At decoration time if the handler lacks ``request``, or has
                    neither or both of ``username`` and ``admin``.
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(fn)
        params = set(sig.parameters)

        if {"username", "admin"} <= params:
            raise ValueError(
                f"rate_limit is ambiguous: {fn.__qualname__} has both"
                " 'username' and 'admin' parameters"
            )
        actor_param = "username" if "username" in params else "admin"
        if actor_param not in params:
            raise ValueError(
                f"rate_limit requires a 'username' or 'admin' parameter on {fn.__qualname__}"
            )
        if "request" not in params:
            raise ValueError(f"rate_limit requires a 'request' parameter on {fn.__qualname__}")

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            # FastAPI passes Depends-resolved values as keyword arguments.
            bound = sig.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            actor: str = bound.arguments[actor_param]

            if not limiter.check(actor):
                logger.warning(
                    "rate_limit.throttled scope=actor actor=%s",
                    _sanitise_log_field(actor),
                )
                return respond_err(
                    "too_many_requests",
                    status=429,
                    message=refusal(limiter, actor),
                )

            return fn(*args, **kwargs)

        return wrapper

    return decorator
