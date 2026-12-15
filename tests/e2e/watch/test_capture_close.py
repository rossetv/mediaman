"""Closing a watch capture after the browser has already closed its context."""

from __future__ import annotations

import pytest
from playwright.sync_api import Error as PlaywrightError

from tests.e2e.watch import capture

pytestmark = pytest.mark.e2e


class _ClosedContext:
    """A context the browser has already closed: every call on it raises, as Playwright's do."""

    def __init__(self) -> None:
        self.closed = False

    def set_offline(self, offline: bool) -> None:
        raise PlaywrightError("Target page, context or browser has been closed")

    def unroute_all(self, behavior: str) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _Page:
    def __init__(self, context: _ClosedContext) -> None:
        self.context = context

    def unroute_all(self, behavior: str) -> None:
        pass


def test_closing_the_capture_of_a_context_already_closed_still_closes_it() -> None:
    context = _ClosedContext()

    capture.close(_Page(context))

    assert context.closed
