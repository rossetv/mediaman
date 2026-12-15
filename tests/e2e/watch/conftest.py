"""Fixtures for replaying the screens: the stand-in app with the made-up library, put in a state
with one fixture parameter, and where frames go. The browsers are tests/e2e/conftest.py's."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.watch.app import WatchApp, running
from tests.e2e.watch.capture import frames_dir


@pytest.fixture(scope="session")
def watch_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[WatchApp]:
    """The app, started once per worker; nothing it did may have left this machine."""
    with running(tmp_path_factory.mktemp("watch")) as app:
        yield app
        escaped = app.escaped()
        assert escaped == [], "Left this machine:\n" + "\n".join(escaped)


@pytest.fixture(autouse=True)
def _named_to_the_app(request: pytest.FixtureRequest) -> None:
    """Tell the app which test runs, so that what tries to leave the machine names it."""
    if "watch_app" in request.fixturenames:
        app: WatchApp = request.getfixturevalue("watch_app")
        target = app.data / "test"
        scratch = target.with_name("test.tmp")
        scratch.write_text(request.node.nodeid)
        os.replace(scratch, target)


@pytest.fixture
def watch_state(request: pytest.FixtureRequest, watch_app: WatchApp) -> WatchApp:
    """The app put in a state from nothing: ``@pytest.mark.parametrize("watch_state",
    ["usual", "trial"], indirect=True)``; "usual" when not given."""
    watch_app.state(getattr(request, "param", "usual"))
    return watch_app


@pytest.fixture
def frames(tmp_path: Path) -> Path:
    """Where a test's frames go: ``$WATCH_FRAMES_DIR`` if set, else the test's tmp path."""
    return frames_dir(tmp_path)
