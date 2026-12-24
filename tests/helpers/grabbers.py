"""A ``Grabber`` for tests, sending to one client of their own."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES


def grabber_for(
    client: Any,
    indexers: Any,
    status: Any,
    *,
    client_id: int | None = None,
    categories: Any = DEFAULT_CATEGORIES,
    send_to: Any = None,
    look_in: Any = None,
    grabber_class: type[Grabber] = Grabber,
    **options: Any,
) -> Grabber:
    """Sends to *client* and looks there, unless *send_to* or *look_in* say otherwise."""
    if send_to is None:
        fixed = SimpleNamespace(client=client, client_id=client_id, categories=categories)

        def send_to() -> Any:
            return fixed

    return grabber_class(
        indexers,
        status,
        send_to=send_to,
        look_in=look_in or (lambda: send_to().client),
        **options,
    )
