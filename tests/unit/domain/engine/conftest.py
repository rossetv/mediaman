from __future__ import annotations

import pytest

from mediaman.domain.engine.library import presence
from tests.unit.domain.engine.search.everyday_home import Home


@pytest.fixture(autouse=True)
def _made_up_libraries_are_there(monkeypatch):
    """Library folders under /media, which tests only name, are taken for ones that hold titles."""
    look = presence.look

    def made_up(folder):
        return presence.Look(folder, True, True) if folder.startswith("/media/") else look(folder)

    monkeypatch.setattr(presence, "look", made_up)


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()
